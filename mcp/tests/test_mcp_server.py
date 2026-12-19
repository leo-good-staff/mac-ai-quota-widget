import json
import stat
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from ai_quota_mcp import server as api


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_DAEMON_BIN", str(tmp_path / "daemon"))
    data = {
        "channels": [
            {
                "id": "codex",
                "status": "ok",
                "email": "private",
                "gauges": [{"period": "周", "remaining_pct": 76, "token": "private"}],
            },
            {"id": "kimi", "status": "unknown"},
        ]
    }
    (tmp_path / "quota-snapshot.json").write_text(json.dumps(data))
    return tmp_path


def call(name, **args):
    return api.call(name, args)


def test_quota(config):
    data = call("quota_status", channel="codex")
    assert (
        len(data["channels"]) == 1
        and data["channels"][0]["gauges"][0]["remaining_pct"] == 76
    )
    assert "private" not in str(data)
    daemon = config / "daemon"
    daemon.write_text("""#!/bin/sh
test "$AI_QUOTA_HOME" = "$AI_QUOTA_CONFIG_DIR" && test "$*" = 'refresh-now --provider kimi' || exit 1
echo '{"channels":[{"id":"kimi","status":"ok"}]}' > "$AI_QUOTA_HOME/quota-snapshot.json"
""")
    daemon.chmod(0o755)
    assert call("quota_refresh", channel="kimi")["channels"][0]["status"] == "ok"
    with pytest.raises(ValueError):
        call("quota_refresh", channel="codex")
    with pytest.raises(ValueError):
        call("quota_status", channel="../bad")


@pytest.mark.parametrize("runtime", ["command", "web_url", "web_bundle"])
def test_lifecycle(config, runtime):
    path = config / "toolbox.json"
    assert call("toolbox_list") == []
    a = call("toolbox_scaffold", slug="demo", runtime=runtime)
    if runtime == "command":
        assert stat.S_IMODE(Path(a["cmd"][0]).stat().st_mode) == 0o755
    if runtime == "web_url":
        assert not (config / "tools").exists()
    if runtime == "web_bundle":
        assert "window.AIHUD" in (Path(a["bundlePath"]) / "index.html").read_text()
    assert call("toolbox_validate", tool=a)["valid"]
    item = call("toolbox_add", tool=a)
    uid = item["id"]
    assert str(uuid.UUID(uid)).upper() == uid
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    second = call(
        "toolbox_add",
        tool={"name": "two", "runtime": "web_url", "url": "https://example.org"},
    )
    path.chmod(0o644)
    assert call("toolbox_update", id=uid, tool={"name": "after"})["name"] == "after"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["version"] == 1
    call("toolbox_remove", id=uid)
    assert call("toolbox_list") == [second]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    if runtime != "web_url":
        assert (config / "tools/demo").is_dir()
    with pytest.raises(ValueError):
        call("toolbox_remove", id=uid)
    with pytest.raises(ValueError):
        call("toolbox_update", id=uid, tool={"name": "gone"})


@pytest.mark.parametrize(
    "slug", ["", "../bad", "/bad", "a/b", "..", "A", "a" * 49, "a\n"]
)
def test_slug(config, slug):
    with pytest.raises(ValueError):
        call("toolbox_scaffold", slug=slug, runtime="command")


def test_paths(config):
    a = call("toolbox_scaffold", slug="test", runtime="web_bundle")
    with pytest.raises(FileExistsError):
        call("toolbox_scaffold", slug="test", runtime="command")
    (config / "escape.html").touch()
    (config / "tools/test/link.html").symlink_to(config / "escape.html")
    for entry in (
        "../escape.html",
        "link.html",
        "missing.html",
        "/index.html",
        "a\\b.html",
    ):
        with pytest.raises(ValueError):
            call("toolbox_add", tool=dict(a, entryFile=entry))
    (config / "tools").rename(config / "other")
    (config / "tools").symlink_to(config / "other")
    with pytest.raises(ValueError):
        call("toolbox_scaffold", slug="symlink", runtime="command")
    (config / "toolbox.json").symlink_to(config / "quota-snapshot.json")
    with pytest.raises((ValueError, OSError)):
        call("toolbox_list")


def test_invalid_config(config):
    path = config / "toolbox.json"
    for text in ("{", "[]", '{"version":2,"tools":[]}', '{"version":1,"tools":[1]}'):
        path.write_text(text)
        for name in ("toolbox_list", "toolbox_add"):
            with pytest.raises(ValueError):
                call(
                    name,
                    **(
                        {}
                        if name.endswith("list")
                        else {
                            "tool": {
                                "name": "ok",
                                "runtime": "web_url",
                                "url": "https://example.org",
                            }
                        }
                    ),
                )
            assert path.read_text() == text


def test_url_icon_size(config):
    a = {"name": "site", "runtime": "web_url", "url": "http://127.0.0.1:8888"}
    for overrides in (
        {"url": "file:///x"},
        {"url": "http://example.net"},
        {"url": "https://usr@example.net"},
        {"healthUrl": "http://example.org"},
        {"allowInsecureHTTP": "false"},
        {"icon": "bad icon"},
        {"icon": "/missing.png"},
        {"size": "tiny"},
        {"startCmd": "ls"},
        {"autoStart": 1},
        {"cmd": ["x"]},
    ):
        with pytest.raises(ValueError):
            call("toolbox_validate", tool=a | overrides)
    icon = config / "pic.png"
    icon.touch()
    for url, ic in [
        ("https://example.org", "globe"),
        ("http://10.0.0.2", "📱"),
        ("http://[::1]", str(icon)),
        ("http://machine.local", "key.fill"),
    ]:
        assert call("toolbox_validate", tool=dict(a, url=url, icon=ic))["valid"]
    assert call(
        "toolbox_validate",
        tool=dict(a, url="http://example.net", allowInsecureHTTP=True),
    )["valid"]


@pytest.mark.parametrize(
    "script",
    [
        "print('bad')",
        "print('{}')",
        "print('[]')",
        "print('{\"items\":[{}]}')",
        "print('{\"title\":1}')",
        'print(\'{"actions":[{"label":"run","cmd":"sh"}]}\')',
        "exit(3)",
        "import time; time.sleep(20)",
    ],
)
def test_command_failure(config, script):
    with pytest.raises(ValueError):
        call(
            "toolbox_validate",
            tool={
                "runtime": "command",
                "name": "test",
                "cmd": [sys.executable, "-c", script],
                "timeoutSec": 1,
            },
        )


def test_rpc(config):
    requests = [
        ("initialize", {"protocolVersion": "2025-06-18"}),
        ("notifications/initialized", {}),
        ("ping", {}),
        ("tools/list", {}),
        ("tools/call", {"name": "quota_status"}),
        ("tools/call", {"name": "toolbox_validate", "arguments": {"tool": {}}}),
        ("unknown", {}),
    ]
    wire = "bad\n" + "".join(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": method,
                "params": params,
                **({} if i == 1 else {"id": i}),
            }
        )
        + "\n"
        for i, (method, params) in enumerate(requests)
    )
    proc = subprocess.run(
        [Path(__file__).resolve().parents[1] / "ai-quota-mcp"],
        input=wire,
        text=True,
        capture_output=True,
        timeout=5,
        check=True,
    )
    responses = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in responses] == [None, 0, 2, 3, 4, 5, 6]
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["result"]["protocolVersion"] == "2025-06-18"
    assert responses[2]["result"] == {}
    assert len(responses[3]["result"]["tools"]) == 8
    assert (
        "private" not in proc.stdout
        and "codex" in responses[4]["result"]["content"][0]["text"]
    )
    assert responses[5]["result"]["isError"]
    assert responses[6]["error"]["code"] == -32601


@pytest.mark.parametrize(
    "card",
    [
        {"items": [{"label": "x", "value": "y", "progress": 2}]},
        {"actions": [{"label": "unsafe", "openUrl": "file:///tmp/private"}]},
    ],
)
def test_card_rules(config, card):
    script = "print(" + repr(json.dumps(card)) + ")"
    with pytest.raises(ValueError):
        call(
            "toolbox_validate",
            tool={
                "name": "test",
                "runtime": "command",
                "cmd": [sys.executable, "-c", script],
            },
        )


def test_argv_and_failed_update(config):
    marker = config / "marker"
    command = [
        sys.executable,
        "-c",
        'import json,sys;print(json.dumps({"text":sys.argv[1]}))',
        f"$(touch {marker})",
    ]
    tool = {"runtime": "command", "name": "demo", "cmd": command}
    assert call("toolbox_validate", tool=tool)["valid"] and not marker.exists()
    uid = call("toolbox_add", tool=tool)["id"]
    saved = (config / "toolbox.json").read_bytes()
    with pytest.raises(ValueError):
        call("toolbox_update", id=uid, tool={"cmd": "unsafe"})
    with pytest.raises(ValueError):
        call("toolbox_remove", id=uid, delete_files=True)
    assert (config / "toolbox.json").read_bytes() == saved


def test_refresh_timeout(config, monkeypatch):
    def timeout(cmd, **kwargs):
        assert kwargs["timeout"] <= 30
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="timed out"):
        call("quota_refresh")


def test_declared_quota_windows(config):
    data = {
        "provider_registry": [{
            "id": "orbit", "channel_ids": ["north"],
            "channels": [{"id": "north", "icon": "private", "periods": [
                {"id": "quarter", "label": "季"}, {"id": "day", "label": "日"}
            ]}],
        }],
        "channels": [{
            "id": "north", "provider": "orbit", "gauges": [
                {"period_id": "quarter", "period": "季", "remaining_pct": 37},
                {"period_id": "day", "period": "日", "remaining_pct": 85},
                {"period_id": "day", "period": "季", "remaining_pct": 12},
                {"period": "周", "remaining_pct": 14},
                {"period": "日", "remaining_pct": True},
            ]
        }],
    }
    (config / "quota-snapshot.json").write_text(json.dumps(data))
    summary = call("quota_status")
    assert [(g["period"], g["remaining_pct"]) for g in summary["channels"][0]["gauges"]] == [
        ("季", 37), ("日", 85)
    ]
    assert "private" not in str(summary)
