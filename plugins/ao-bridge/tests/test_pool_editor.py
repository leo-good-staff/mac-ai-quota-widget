import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor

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


def check_http(port, config, calls):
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
    status, data = send()
    assert status == 200 and json.loads(data)["roles"]["worker"][0]["effort_mode"] == "none"
    change = dict(role="worker", index=0, enabled=False)
    before = config.read_bytes()
    assert send(change, Origin="https://external.invalid")[0] == 403
    status, data = send(dict(change, effort="high"))
    assert status == 400 and "禁止" in json.loads(data)["error"]
    assert config.read_bytes() == before and not calls
    status, data = send(change)
    assert status == 200 and not json.loads(data)["pools"]["roles"]["worker"][0]["enabled"]
    assert calls == [1]


def test_pool_http(config, monkeypatch):
    import dashboard
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    calls = []
    monkeypatch.setattr(dashboard, "snapshot", lambda: calls.append(1) or {})
    with dashboard.server(0) as server:
        calls.clear()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            check_http(server.server_port, config, calls)
        finally:
            server.shutdown()
            thread.join()


def test_catalog_fallback_and_custom_model(config, pool, monkeypatch):
    class Catalog:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and timeout < 0.5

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
