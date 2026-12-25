import http.client
import importlib
import json
import threading
import time
from pathlib import Path

import pytest


MODELS = ["hy4-preview", "hy3", "hy3-x", "deepseek-v4.1-flash", "glm-5.3", "deepseek-v4-pro"]
MODEL_SPEC = (
    "hy4-preview, hy3, hy3-x, deepseek-v4.1-flash, glm-5.3, bad name, "
    "hy3, deepseek-v4-pro, abcdef0123456789, -bad"
)
HELP_OUTPUT = f"""\
Usage: codebuddy [options]

  --other-model <model>                            Noise ... Currently supported: (noise-model)
  --text-to-image-model <model>                    Model for text-to-image generation
  --model <model>                                  Model for the current session. Please provide the model ID. Currently supported: ({MODEL_SPEC})
  --image-to-image-model <model>                   Model for image-to-image editing (other-noise)
  --note                                           Example (not-a-model)
"""


def _write_pool(path, rows):
    path.write_text(json.dumps(dict(version=3, pools=dict(worker=rows, planner=[], reviewer=[]))))


def _fake_codebuddy(tmp_path, body):
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    binary = bin_dir / "codebuddy"
    binary.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    binary.chmod(0o755)
    return binary


def _help_script(output=HELP_OUTPUT):
    return "cat <<'CB_HELP_EOF'\n" + output + "CB_HELP_EOF\n"


def _use_binary(monkeypatch, binary):
    monkeypatch.setenv("PATH", f"{binary.parent}:/usr/bin:/bin:/usr/sbin:/sbin")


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


def _start_http(config, monkeypatch, ao_api_base="http://127.0.0.1:9"):
    editor = importlib.import_module("ao-pool")
    monkeypatch.setattr(editor, "_POOL_CATALOG_CACHE", {})
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setenv("AO_QUOTA_BRIDGE_POOLS_FILE", str(config))
    monkeypatch.setenv("AO_API_BASE", ao_api_base)
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if (scripts / "dashboard.py").is_file():
        dashboard = importlib.import_module("dashboard")
        monkeypatch.setattr(dashboard, "snapshot", lambda: {})
        monkeypatch.setattr(dashboard, "snapshot_inputs", lambda home: ())
        srv = dashboard.server(0)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def stop():
            srv.shutdown()
            thread.join(timeout=2.0)
            srv.server_close()

        return srv.server_port, editor, stop
    bridge = importlib.import_module("ao-quota-bridge")
    runtime = bridge.BridgeRuntime(home=config.parent, ao_api_base=ao_api_base,
                                   http_port=0, enable_threads=False)
    monkeypatch.setattr(runtime, "snapshot_step", lambda: None)
    return runtime.http_port, editor, runtime.stop


def test_fetch_codebuddy_models_parses_and_merges_into_payload(tmp_path, pool, monkeypatch):
    config = tmp_path / "pool.json"
    _write_pool(config, [dict(channel="codebuddy-cli", model="legacy-cb", effort="high")])
    binary = _fake_codebuddy(tmp_path, _help_script())
    _use_binary(monkeypatch, binary)
    assert pool._codebuddy_cli_binary() == str(binary)
    assert pool._fetch_codebuddy_models(timeout=3.0) == MODELS
    payload = pool.pools_payload(config)
    assert _channel_models(payload, "codebuddy-cli") == ["legacy-cb", *MODELS]
    assert payload["model_capabilities"]["codebuddy-cli"]["hy4-preview"]["effort_mode"] == "levels"


@pytest.mark.parametrize("indent", ["", "  "])
def test_fetch_codebuddy_models_folded_option(tmp_path, pool, monkeypatch, indent):
    output = f"""\
{indent}--fallback-model <model>  Currently supported: (wrong-fallback)
{indent}--model <model>           Model for session
                          Currently supported: (folded-one, folded-two, folded-one)
{indent}--text-to-image-model <model>  Currently supported: (wrong-image)
"""
    _use_binary(monkeypatch, _fake_codebuddy(tmp_path, _help_script(output)))
    assert pool._fetch_codebuddy_models(timeout=1.0) == ["folded-one", "folded-two"]


def test_fetch_codebuddy_models_invalid_utf8(tmp_path, pool, monkeypatch):
    _use_binary(monkeypatch, _fake_codebuddy(tmp_path, "printf '\\377\\n'\n"))
    assert pool._fetch_codebuddy_models(timeout=1.0) is None


def test_async_codebuddy_catalog_keeps_pools_responsive(tmp_path, monkeypatch):
    config = tmp_path / "pool.json"
    _write_pool(config, [
        dict(channel="codebuddy-cli", model="legacy-cb", effort="high"),
        dict(channel="ao-agy", model="example"),
    ])
    binary = _fake_codebuddy(tmp_path, "sleep 0.6\n" + _help_script())
    _use_binary(monkeypatch, binary)
    port, editor, stop = _start_http(config, monkeypatch, "http://example.invalid:3001")
    monkeypatch.setattr(editor, "POOL_CATALOG_RETRY_SEC", 1.0)
    calls = []
    fetch = editor._fetch_codebuddy_models

    def spy(*, timeout):
        calls.append(timeout)
        return fetch(timeout=timeout)

    monkeypatch.setattr(editor, "_fetch_codebuddy_models", spy)
    try:
        status, body, dt = _get_json(port)
        assert status == 200 and dt < 0.2
        assert _channel_models(body, "codebuddy-cli") == ["legacy-cb"]
        assert _channel_models(body, "ao-agy") == ["example"]
        assert _wait_until(
            lambda: _channel_models(_get_json(port)[1], "codebuddy-cli") == ["legacy-cb", *MODELS],
            timeout=4.0,
        )
        status, warm, dt = _get_json(port)
        assert status == 200 and dt < 0.2
        assert _channel_models(warm, "codebuddy-cli") == ["legacy-cb", *MODELS]
        assert calls and calls[0] == editor.CODEBUDDY_CATALOG_TIMEOUT_SEC
        entry = editor._POOL_CATALOG_CACHE[(0, "codebuddy-cli")]
        assert entry["models"] == MODELS
        assert entry["next_refresh"] > time.monotonic() + editor.POOL_CATALOG_TTL_SEC

        # Expired refresh failure keeps the last successful list and backs off.
        binary.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        with editor._POOL_CATALOG_LOCK:
            entry["next_refresh"] = 0.0
        status, stale, dt = _get_json(port)
        assert status == 200 and dt < 0.2
        assert _channel_models(stale, "codebuddy-cli") == ["legacy-cb", *MODELS]
        assert _wait_until(lambda: not entry["inflight"], timeout=1.5)
        assert len(calls) == 2
        _, still, _ = _get_json(port)
        assert _channel_models(still, "codebuddy-cli") == ["legacy-cb", *MODELS]
        assert len(calls) == 2
        assert entry["next_refresh"] > time.monotonic()

        # Recovery refreshes models and restores the long success TTL.
        recovered = HELP_OUTPUT.replace("hy4-preview", "recovered-model")
        binary.write_text("#!/bin/sh\n" + _help_script(recovered), encoding="utf-8")
        with editor._POOL_CATALOG_LOCK:
            entry["next_refresh"] = 0.0
        _get_json(port)
        assert _wait_until(
            lambda: _channel_models(_get_json(port)[1], "codebuddy-cli")
            == ["legacy-cb", "recovered-model", *MODELS[1:]],
            timeout=4.0,
        )
        assert _wait_until(lambda: not entry["inflight"], timeout=1.5)
        assert len(calls) == 3
        assert entry["next_refresh"] > time.monotonic() + editor.POOL_CATALOG_TTL_SEC
    finally:
        stop()


@pytest.mark.parametrize("case", ["missing", "nonzero", "timeout", "no_supported", "all_invalid"])
def test_fetch_codebuddy_models_fail_soft(tmp_path, pool, monkeypatch, case):
    config = tmp_path / "pool.json"
    _write_pool(config, [dict(channel="codebuddy-cli", model="legacy-cb", effort="high")])
    timeout = 3.0
    if case == "missing":
        empty = tmp_path / "empty-bin"
        empty.mkdir()
        monkeypatch.setenv("PATH", str(empty))
        assert pool._codebuddy_cli_binary() is None
    elif case == "nonzero":
        binary = _fake_codebuddy(tmp_path, "exit 7\n")
        _use_binary(monkeypatch, binary)
    elif case == "timeout":
        binary = _fake_codebuddy(tmp_path, "exec sleep 2\n")
        _use_binary(monkeypatch, binary)
        monkeypatch.setattr(pool, "CODEBUDDY_CATALOG_TIMEOUT_SEC", 0.15)
        timeout = 0.15
    elif case == "no_supported":
        output = HELP_OUTPUT.replace(f"Currently supported: ({MODEL_SPEC})", "See docs.")
        binary = _fake_codebuddy(tmp_path, _help_script(output))
        _use_binary(monkeypatch, binary)
    else:
        output = HELP_OUTPUT.replace(
            f"Currently supported: ({MODEL_SPEC})",
            "Currently supported: (bad name, -bad, abcdef0123456789)",
        )
        binary = _fake_codebuddy(tmp_path, _help_script(output))
        _use_binary(monkeypatch, binary)
    t0 = time.monotonic()
    assert pool._fetch_codebuddy_models(timeout=timeout) is None
    if case == "timeout":
        assert time.monotonic() - t0 < 1.0
    payload = pool.pools_payload(config)
    assert _channel_models(payload, "codebuddy-cli") == ["legacy-cb"]
