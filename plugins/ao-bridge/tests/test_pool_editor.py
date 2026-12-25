import http.client
import importlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture
def config(iso_home, monkeypatch):
    path = iso_home / "pool.json"
    row = dict(channel="ao-agy", model="example", tier="top", note="备注", extra=[1])
    path.write_text(json.dumps(dict(version=3, description="demo", other=9,
                                    pools=dict(worker=[row], planner=[], reviewer=[]))))
    return path


@pytest.mark.parametrize("channel,model,mode,good,bad,harness", [
    ("ao-agy", "example", "none", "", "high", "agy"),
    ("ao-codex", "test", "levels", "ultra", "max", "codex"),
    ("ao-kimi", "kimi-code/k3", "levels", "xhigh", "on", "kimi"),
    ("ao-kimi", "minimax/m4", "levels", "max", "ultra", "kimi"),
    ("ao-kimi", "bailian/glm-5.4", "levels", "high", "on", "kimi"),
    ("ao-kimi", "bailian/glm-5.3", "binary", "on", "high", "kimi"),
    ("ao-kimi", "bailian/qwen4-max", "binary", "off", "max", "kimi"),
    ("ao-kimi", "bailian/deepseek-x", "binary", "on", "max", "kimi"),
    ("ao-kimi", "bailian/new", "binary", "off", "high", "kimi"),
    ("codebuddy-cli", "test", "levels", "max", "ultra", None),
])
def test_protocol(pool, config, channel, model, mode, good, bad, harness):
    cap = pool.model_capability(channel, model)
    assert cap["effort_mode"] == mode
    assert cap["supports_fast"] == (channel == "ao-codex")
    if mode == "binary":
        assert cap["allowed_efforts"] == ["off", "on"]
    if mode == "none":
        assert cap["allowed_efforts"] == [] and cap["effort_hint"]
    change = dict(role="worker", index=0, channel=channel, model=model, fast=cap["supports_fast"])
    before = config.read_bytes()
    with pytest.raises(ValueError):
        pool.update_pool_entry(config, **change, effort=bad)
    assert before == config.read_bytes()
    pool.update_pool_entry(config, **change, effort=good)
    root = json.loads(config.read_text())
    row = root["pools"]["worker"][0]
    assert root["version"] == 3 and root["description"] == "demo" and root["other"] == 9
    assert row["tier"] == "top" and row["note"] == "备注" and row["extra"] == [1]
    assert row.get("harness") == harness and row.get("effort", "") == good
    assert row.get("fast", False) == cap["supports_fast"]


@pytest.mark.parametrize("invalid", [dict(weight=True), dict(weight=0.4), dict(weight=11),
    dict(weight=float("nan")), dict(fast=True), dict(enabled=0), dict(fast=1), dict(index=True),
    dict(role="unknown"), dict(channel="unknown"), dict(model=""), dict(model="--bad"),
    dict(index=-1), dict(effort=False), dict(action="replace"), dict(binary="bad")])
def test_invalid(pool, config, invalid):
    before = config.read_bytes()
    with pytest.raises(ValueError):
        pool.update_pool_entry(config, **(dict(role="worker", index=0) | invalid))
    assert config.read_bytes() == before


def test_serialized_changes(pool, config, monkeypatch):
    monkeypatch.setattr(pool, "discover_pool_models", lambda: {"ao-kimi": ["bailian/qwen4-max"]})
    data = pool.pools_payload(config)
    assert data["model_capabilities"]["ao-kimi"]["bailian/qwen4-max"]["effort_mode"] == "binary"
    assert data["roles"]["worker"][0]["model"] == "example"
    def add(i):
        pool.update_pool_entry(config, action="add", role="planner", model=f"x{i}", channel="ao-agy")
    with ThreadPoolExecutor(4) as executor:
        list(executor.map(add, range(12)))
    assert config.with_name(config.name + ".lock").exists()
    with pytest.raises(ValueError, match="刷新"):
        pool.update_pool_entry(config, role="worker", index=0, enabled=False, revision=data["revision"])
    pool.update_pool_entry(config, action="delete", role="planner", index=0)
    assert len(pool.pools_payload(config)["roles"]["planner"]) == 11
    before = config.read_bytes()
    def fail(*args):
        raise OSError("replace")
    monkeypatch.setattr(pool.os, "replace", fail)
    with pytest.raises(OSError):
        add(13)
    assert config.read_bytes() == before and not list(config.parent.glob("*.tmp"))


@pytest.fixture
def pool_client(iso_home, monkeypatch):
    import dashboard

    def send(body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            if body is None:
                c.request("GET", "/v1/pools")
            else:
                c.request("POST", "/v1/pools/update", json.dumps(body),
                          {"Content-Type": "application/json", **headers})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()
    calls = []
    # Count POST refreshes only, independent of the periodic watcher when switching pools.
    monkeypatch.setattr(dashboard, "snapshot_inputs", lambda home: ())
    monkeypatch.setattr(dashboard, "snapshot", lambda: calls.append(1) or {})
    with dashboard.server(0) as server:
        calls.clear()
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield send, calls
        finally:
            server.shutdown()
            thread.join()


def source(data):
    return {key: data[key] for key in ("pools_path", "revision")}


def test_pool_http(config, monkeypatch, pool_client):
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    send, calls = pool_client
    status, data = send()
    assert status == 200 and json.loads(data)["roles"]["worker"][0]["effort_mode"] == "none"
    change = dict(role="worker", index=0, enabled=False, **source(json.loads(data)))
    before = config.read_bytes()
    assert send(change, Origin="https://external.invalid")[0] == 403
    status, data = send(dict(change, effort="high"))
    assert status == 400 and "禁止" in json.loads(data)["error"]
    assert config.read_bytes() == before and not calls
    status, data = send(change)
    assert status == 200 and not json.loads(data)["pools"]["roles"]["worker"][0]["enabled"]
    assert calls == [1]


@pytest.mark.parametrize("edit", [
    dict(action="update", index=0, weight=1.5),
    dict(action="add", channel="ao-agy", model="new"),
    dict(action="delete", index=0),
])
def test_integrated_source_and_revision(config, monkeypatch, pool_client, edit):
    send, calls = pool_client
    original = config.read_bytes()
    other = config.with_name("other.json")
    other.write_bytes(original)
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    cached = source(json.loads(send()[1]))
    monkeypatch.setenv("AI_QUOTA_POOLS", str(other))
    change = dict(role="worker", **edit)

    def reject(proof, mismatch=True):
        status, body = send(dict(change, **proof))
        assert status == 400 and not calls
        assert config.read_bytes() == other.read_bytes() == original
        error = json.loads(body)
        if mismatch:
            assert error["error"] == "POOLS_SOURCE_MISMATCH"
            assert "升级" in error["message"] and "重读" in error["message"]
        else:
            assert "刷新" in error["error"]

    reject(dict(revision=cached["revision"].replace("-", "")))
    reject(dict(revision=cached["revision"]))
    current = source(json.loads(send()[1]))
    assert cached["revision"] == current["revision"] and current["pools_path"] == str(other.resolve())
    reject(dict(revision=current["revision"]))
    reject(cached)
    reject(dict(current, pools_path=f"{other.parent.resolve()}/./{other.name}"))
    reject({})
    reject(dict(pools_path=current["pools_path"]), False)
    reject(dict(current, revision=current["revision"].replace("-", "")), False)
    status, body = send(dict(change, **current))
    assert status == 200 and calls == [1]
    saved = json.loads(send()[1])
    assert source(json.loads(body)) == source(saved)
    assert saved["revision"] != current["revision"]
    rows = saved["roles"]["worker"]
    if edit["action"] == "update":
        assert rows[0]["weight"] == 1.5
    elif edit["action"] == "add":
        assert [row["model"] for row in rows] == ["example", "new"]
    else:
        assert rows == []
    after = other.read_bytes()
    status, body = send(dict(change, **current))
    assert status == 400 and "刷新" in json.loads(body)["error"]
    assert other.read_bytes() == after and config.read_bytes() == original and calls == [1]
    assert json.loads(after)["other"] == 9


def test_default_pool_legacy_and_account_mode(iso_home, config, pool_client, monkeypatch):
    send, _ = pool_client
    path = iso_home / ".config/ai-quota-hud/MODEL-POOLS.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(config.read_bytes())
    change = dict(role="worker", index=0, weight=2)
    assert send(change)[0] == 200
    assert json.loads(path.read_bytes())["pools"]["worker"][0]["weight"] == 2
    revision = json.loads(send()[1])["revision"]
    assert send(dict(change, weight=2.5, revision=revision))[0] == 200
    plain = path.read_bytes()
    change["weight"] = 3

    def require_source(**fields):
        before = path.read_bytes()
        proof = source(json.loads(send()[1]))
        assert send(dict(change, revision=proof["revision"], **fields))[0] == 400
        assert send(dict(change, pools_path=proof["pools_path"], **fields))[0] == 400
        assert path.read_bytes() == before
        assert send(dict(change, **proof, **fields))[0] == 200

    monkeypatch.setenv("AI_QUOTA_POOLS", str(path))
    require_source()
    monkeypatch.delenv("AI_QUOTA_POOLS")
    path.write_bytes(plain)
    require_source(account="default")
    data = json.loads(plain)
    data["pools"]["reviewer"] = [dict(channel="ao-codex", model="test", account="acc_a")]
    path.write_text(json.dumps(data))
    require_source()
    path.write_bytes(plain)
    registry = iso_home / ".ao/state/ao-accounts.json"
    registry.write_text(json.dumps(dict(version=1, members=[
        dict(channel="ao-codex", ao_account_key="aoa_123456789abc", external_ref="private", gen=1)])))
    require_source()


def test_catalog_fallback_and_custom_model(config, pool, monkeypatch):
    class Catalog:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and 0 < timeout <= 10

        def request(self, method, path):
            assert method == "GET"
            if "/kimi/" not in path:
                raise TimeoutError

        def getresponse(self):
            return self

        status = 200

        def read(self, size):
            return b'{"models":[{"id":"example"},{"id":"example"},{"id":"bad name"}]}'

        def close(self):
            pass

    monkeypatch.setattr(pool.http.client, "HTTPConnection", Catalog)
    data = pool.pools_payload(config, channel="ao-kimi", model="minimax/test")
    models = {row["channel"]: row["models"] for row in data["channels"]}
    assert models["ao-agy"] == models["ao-kimi"] == ["example"]
    assert data["model_capabilities"]["ao-kimi"]["minimax/test"]["effort_mode"] == "levels"


def _get_json(port, path="/v1/pools", timeout=1.5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        t0 = time.monotonic()
        conn.request("GET", path)
        resp = conn.getresponse()
        body = json.loads(resp.read())
        return resp.status, body, time.monotonic() - t0
    finally:
        conn.close()


def _channel_models(payload, channel):
    return next(row["models"] for row in payload["channels"] if row["channel"] == channel)


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return predicate()


def _make_mock_ao(state):
    class MockAO(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parts = self.path.split("/")
            agent = parts[4] if len(parts) >= 6 and parts[5] == "models" else ""
            with state["lock"]:
                state["counts"][agent] = state["counts"].get(agent, 0) + 1
                cfg = dict(state["agents"].get(agent, {"status": 200, "models": [], "delay": 0.0}))
            delay = cfg.get("delay", 0.0)
            if delay > 0:
                state["stop"].wait(delay)
            gate = cfg.get("gate")
            if gate is not None:
                gate.wait(2.0)
            if cfg.get("drop"):
                return
            status = cfg.get("status", 200)
            raw = cfg.get("raw")
            if raw is None:
                raw = json.dumps({"models": [{"id": m} for m in cfg.get("models", [])]}).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except OSError:
                pass

    return MockAO


def test_pools_async_catalog_cold_warm_recovery_and_dedup(config, pool, monkeypatch):
    import dashboard
    editor = importlib.import_module("ao-pool")
    monkeypatch.setattr(editor, "_POOL_CATALOG_CACHE", {})

    row = dict(channel="ao-kimi", model="kimi-code/k3.1-pro", effort="high", weight=2, enabled=True)
    config.write_text(json.dumps(dict(
        version=3,
        pools=dict(worker=[row], planner=[], reviewer=[]),
    )))
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setattr(dashboard, "snapshot", lambda: {})

    kimi_gate = threading.Event()
    agy_gate = threading.Event()
    state = {
        "lock": threading.Lock(),
        "counts": {},
        "stop": threading.Event(),
        "agents": {
            "kimi": {
                "delay": 0.35,
                "gate": kimi_gate,
                "models": ["kimi-code/k3.1-pro", "kimi-code/k3", "bailian/qwen4-max", "bad name"],
            },
            "codex": {"delay": 0.0, "models": ["gpt-test-a"]},
            "agy": {"delay": 0.0, "gate": agy_gate, "models": ["gemini-slow"]},
        },
    }
    mock_ao = ThreadingHTTPServer(("127.0.0.1", 0), _make_mock_ao(state))
    mock_thread = threading.Thread(target=mock_ao.serve_forever, daemon=True)
    mock_thread.start()
    monkeypatch.setenv("AO_API_BASE", f"http://127.0.0.1:{mock_ao.server_port}")

    with dashboard.server(0) as srv:
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            # Cold start with concurrent burst: must return promptly without waiting for slow kimi/agy.
            with ThreadPoolExecutor(6) as ex:
                results = list(ex.map(lambda _: _get_json(srv.server_port, timeout=1.5), range(6)))
            for status, body, dt in results:
                assert status == 200 and dt < 0.25
                assert "kimi-code/k3.1-pro" in _channel_models(body, "ao-kimi")

            # Wait for slow kimi (>150ms) to finish while agy is still blocked on agy_gate.
            kimi_gate.set()
            assert _wait_until(
                lambda: "kimi-code/k3" in _channel_models(_get_json(srv.server_port)[1], "ao-kimi"),
                timeout=2.0,
            ), "slow kimi catalog did not populate in background"
            assert _wait_until(
                lambda: "gpt-test-a" in _channel_models(_get_json(srv.server_port)[1], "ao-codex"),
                timeout=1.5,
            )
            assert _wait_until(lambda: state["counts"].get("agy", 0) == 1, timeout=1.0)

            status, warm, dt = _get_json(srv.server_port)
            assert status == 200 and dt < 0.2
            kimi_models = _channel_models(warm, "ao-kimi")
            assert kimi_models == ["kimi-code/k3.1-pro", "kimi-code/k3", "bailian/qwen4-max"]
            assert warm["model_capabilities"]["ao-kimi"]["kimi-code/k3"]["effort_mode"] == "levels"
            assert _channel_models(warm, "ao-codex") == ["gpt-test-a"]
            with state["lock"]:
                assert state["counts"].get("kimi") == 1
                assert state["counts"].get("codex") == 1
                assert state["counts"].get("agy") == 1

            # Warm cache must not re-hit upstream.
            _get_json(srv.server_port)
            with state["lock"]:
                assert state["counts"]["kimi"] == 1

            kimi_entry = editor._POOL_CATALOG_CACHE[(mock_ao.server_port, "ao-kimi")]

            def expire_kimi():
                with editor._POOL_CATALOG_LOCK:
                    kimi_entry["next_refresh"] = 0.0

            def wait_kimi_idle():
                assert _wait_until(lambda: not kimi_entry["inflight"], timeout=1.5)

            # Force expiry + failure: last successful result must be retained and backed off.
            monkeypatch.setattr(editor, "POOL_CATALOG_RETRY_SEC", 0.2)
            with state["lock"]:
                state["agents"]["kimi"] = {"status": 500, "raw": b"boom"}
            expire_kimi()
            status, stale, dt = _get_json(srv.server_port)
            assert status == 200 and dt < 0.2
            assert _channel_models(stale, "ao-kimi") == ["kimi-code/k3.1-pro", "kimi-code/k3", "bailian/qwen4-max"]
            assert _wait_until(lambda: state["counts"]["kimi"] == 2, timeout=1.0)
            wait_kimi_idle()
            # Inside retry backoff: no duplicate request.
            _, still_stale, _ = _get_json(srv.server_port)
            assert _channel_models(still_stale, "ao-kimi") == ["kimi-code/k3.1-pro", "kimi-code/k3", "bailian/qwen4-max"]
            with state["lock"]:
                assert state["counts"]["kimi"] == 2

            # Recovery after backoff: new catalog appears automatically.
            with state["lock"]:
                state["agents"]["kimi"] = {
                    "delay": 0.0,
                    "models": ["kimi-code/k3.1-pro", "kimi-code/k3", "kimi-code/k3-256k"],
                }
            time.sleep(0.25)
            _get_json(srv.server_port)
            assert _wait_until(
                lambda: "kimi-code/k3-256k" in _channel_models(_get_json(srv.server_port)[1], "ao-kimi"),
                timeout=1.5,
            )
            wait_kimi_idle()
            # Configured model still preserved even if omitted from upstream response.
            with state["lock"]:
                state["agents"]["kimi"] = {"delay": 0.0, "models": ["kimi-code/k3-256k"]}
            expire_kimi()
            _get_json(srv.server_port)
            assert _wait_until(
                lambda: _channel_models(_get_json(srv.server_port)[1], "ao-kimi") == ["kimi-code/k3.1-pro", "kimi-code/k3-256k"],
                timeout=1.5,
            )
            wait_kimi_idle()
            # Empty valid response does not wipe the last successful catalog.
            with state["lock"]:
                prev_kimi_count = state["counts"]["kimi"]
                state["agents"]["kimi"] = {"delay": 0.0, "models": []}
            expire_kimi()
            _get_json(srv.server_port)
            assert _wait_until(lambda: state["counts"]["kimi"] == prev_kimi_count + 1, timeout=1.5)
            wait_kimi_idle()
            _, after_empty, _ = _get_json(srv.server_port)
            assert _channel_models(after_empty, "ao-kimi") == ["kimi-code/k3.1-pro", "kimi-code/k3-256k"]
            # POST /v1/pools/update also returns promptly without waiting on slow upstream.
            agy_conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=1.5)
            try:
                t_post = time.monotonic()
                agy_conn.request(
                    "POST",
                    "/v1/pools/update",
                    json.dumps(dict(role="worker", index=0, weight=2.5, **source(after_empty))),
                    {"Content-Type": "application/json"},
                )
                post_resp = agy_conn.getresponse()
                post_body = json.loads(post_resp.read())
                assert post_resp.status == 200 and post_body["ok"] is True
                assert time.monotonic() - t_post < 0.25
                assert _channel_models(post_body["pools"], "ao-kimi") == ["kimi-code/k3.1-pro", "kimi-code/k3-256k"]
            finally:
                agy_conn.close()
            # Release agy cleanly before teardown.
            agy_gate.set()
            assert _wait_until(
                lambda: "gemini-slow" in _channel_models(_get_json(srv.server_port)[1], "ao-agy"),
                timeout=1.5,
            )
        finally:
            kimi_gate.set()
            agy_gate.set()
            state["stop"].set()
            srv.shutdown()
            srv_thread.join(timeout=2.0)
            mock_ao.shutdown()
            mock_ao.server_close()


def test_pools_async_cold_failure_timeout_and_recovery(config, pool, monkeypatch):
    import dashboard
    editor = importlib.import_module("ao-pool")
    monkeypatch.setattr(editor, "_POOL_CATALOG_CACHE", {})

    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setattr(dashboard, "snapshot", lambda: {})
    monkeypatch.setattr(editor, "POOL_CATALOG_TIMEOUT_SEC", 0.15)
    monkeypatch.setattr(editor, "POOL_CATALOG_RETRY_SEC", 0.2)

    state = {
        "lock": threading.Lock(),
        "counts": {},
        "stop": threading.Event(),
        "agents": {
            "kimi": {"delay": 0.6, "models": ["kimi-code/too-late"]},
            "codex": {"status": 200, "raw": b"{bad json"},
            "agy": {"status": 200, "models": []},
        },
    }
    mock_ao = ThreadingHTTPServer(("127.0.0.1", 0), _make_mock_ao(state))
    threading.Thread(target=mock_ao.serve_forever, daemon=True).start()
    monkeypatch.setenv("AO_API_BASE", f"http://127.0.0.1:{mock_ao.server_port}")

    with dashboard.server(0) as srv:
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            status, body, dt = _get_json(srv.server_port, timeout=1.5)
            assert status == 200 and dt < 0.2
            assert _channel_models(body, "ao-agy") == ["example"]
            assert _channel_models(body, "ao-kimi") == []
            assert _wait_until(lambda: state["counts"].get("kimi", 0) == 1, timeout=1.0)
            kimi_entry = editor._POOL_CATALOG_CACHE[(mock_ao.server_port, "ao-kimi")]
            assert _wait_until(lambda: not kimi_entry["inflight"], timeout=1.0)
            # Wait past retry backoff, then recover kimi.
            time.sleep(0.25)
            with state["lock"]:
                state["agents"]["kimi"] = {"delay": 0.0, "models": ["kimi-code/recovered"]}
            _get_json(srv.server_port)
            assert _wait_until(
                lambda: "kimi-code/recovered" in _channel_models(_get_json(srv.server_port)[1], "ao-kimi"),
                timeout=1.5,
            )
            # Existing CLI schema behavior remains intact.
            assert _channel_models(pool.pools_payload(config), "ao-kimi") == ["kimi-code/recovered"]
        finally:
            state["stop"].set()
            srv.shutdown()
            srv_thread.join(timeout=2.0)
            mock_ao.shutdown()
            mock_ao.server_close()


def test_pools_async_exit_not_blocked_by_hung_endpoint(config, pool, monkeypatch):
    import dashboard
    editor = importlib.import_module("ao-pool")
    monkeypatch.setattr(editor, "_POOL_CATALOG_CACHE", {})

    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setattr(dashboard, "snapshot", lambda: {})
    monkeypatch.setattr(editor, "POOL_CATALOG_TIMEOUT_SEC", 5.0)
    hang = threading.Event()
    state = {
        "lock": threading.Lock(),
        "counts": {},
        "stop": hang,
        "agents": {
            "kimi": {"delay": 5.0, "models": ["kimi-code/hung"]},
            "codex": {"delay": 5.0, "models": []},
            "agy": {"delay": 5.0, "models": []},
        },
    }
    mock_ao = ThreadingHTTPServer(("127.0.0.1", 0), _make_mock_ao(state))
    threading.Thread(target=mock_ao.serve_forever, daemon=True).start()
    monkeypatch.setenv("AO_API_BASE", f"http://127.0.0.1:{mock_ao.server_port}")

    with dashboard.server(0) as srv:
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            t0 = time.monotonic()
            status, body, dt = _get_json(srv.server_port, timeout=1.5)
            assert status == 200 and dt < 0.25
            assert _channel_models(body, "ao-agy") == ["example"]
            srv.shutdown()
            srv_thread.join(timeout=1.0)
            assert not srv_thread.is_alive()
            assert time.monotonic() - t0 < 1.0
        finally:
            hang.set()
            srv.shutdown()
            srv_thread.join(timeout=2.0)
            mock_ao.shutdown()
            mock_ao.server_close()


def test_pools_async_invalid_base_rejected(config, pool, monkeypatch):
    import dashboard
    editor = importlib.import_module("ao-pool")
    monkeypatch.setattr(editor, "_POOL_CATALOG_CACHE", {})

    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setattr(dashboard, "snapshot", lambda: {})
    monkeypatch.setenv("AO_API_BASE", "http://example.invalid:3001")
    with dashboard.server(0) as srv:
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()
        try:
            status, body, dt = _get_json(srv.server_port, timeout=1.5)
            assert status == 200 and dt < 0.2
            assert _channel_models(body, "ao-agy") == ["example"]
            assert _channel_models(body, "ao-kimi") == []
        finally:
            srv.shutdown()
            srv_thread.join(timeout=2.0)
