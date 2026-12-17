import json
import os
import plistlib
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import dashboard as bridge
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_http(monkeypatch, tmp_path):
    config = ROOT / "MODEL-POOLS.example.json"
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    model = json.loads(config.read_text())["pools"]["worker"][0]["model"]

    disabled = False

    def pool(*args):
        if args[0] == "rotation":
            row = {
                "model": model,
                "provider": "codex",
                "quota_pct": 65,
                "quota_state": "measured",
                "eligible": True,
                "email": "private",
                "score": 3.0 if disabled else 2.5,
                "pacing": {"state": "neutral" if disabled else "deficit",
                           "deficit_guard_disabled": disabled, "boost_preview": "private@invalid",
                           "label": "免保护" if disabled else "private"},
            }
            return {
                "roles": {
                    "worker": {"current": [row], "next_picks": [row]},
                    "planner": {},
                    "reviewer": {},
                }
            }
        return {"running": False}

    monkeypatch.setattr(bridge, "pool", pool)
    monkeypatch.setattr(bridge, "alignment", lambda: "aligned")
    with bridge.server(0) as srv:
        thread = threading.Thread(target=srv.serve_forever)
        thread.start()
        try:
            url = "http://127.0.0.1:" + str(srv.server_port)
            assert json.load(urllib.request.urlopen(url + "/health"))["ok"]
            data = json.load(urllib.request.urlopen(url + "/v1/snapshot"))
            assert data["rotation"]["preview"][0]["model"] == model
            assert data["watchdog"]["state"] == "stopped"
            assert set(data["rotation_roles"]) == {"worker", "planner", "reviewer"}
            assert data["codex"]["alignment"] == "aligned" and "private" not in str(
                data
            )
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(url + "/unknown")
            assert err.value.code == 404
            assert data["rotation"]["candidates"][0]["score"] == 2.5
            refresh = url + "/v1/snapshot/refresh"
            disabled = True
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request(refresh, data=b"", headers={"Origin": "https://foreign.invalid"}))
            assert err.value.code == 403
            refreshed = json.load(urllib.request.urlopen(refresh, data=b""))
            row = refreshed["rotation_roles"]["worker"]["candidates"][0]
            assert row["score"] == 3.0 and row["pacing"]["deficit_guard_disabled"] is True
            assert row["pacing"]["label"] == "免保护"
            assert json.load(urllib.request.urlopen(url + "/v1/snapshot"))["rotation_roles"] == refreshed["rotation_roles"]
        finally:
            srv.shutdown()
            thread.join()


def test_install(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    cmd = [ROOT / "install.sh", "--no-launchd"]
    subprocess.run(cmd + ["--dry-run"], env=env, check=True)
    assert not list(tmp_path.iterdir())
    subprocess.run(cmd, env=env, check=True)
    config = tmp_path / ".config/ai-quota-hud/MODEL-POOLS.json"
    assert "pools" in json.loads(config.read_text())
    config.write_text("{}")
    subprocess.run(cmd, env=env, check=True)
    assert config.read_text() == "{}"
    assert (tmp_path / ".local/bin/ao-quota-bridge").is_symlink()
    plist = next((tmp_path / "Library/LaunchAgents").glob("*.plist"))
    assert Path(plistlib.loads(plist.read_bytes())["ProgramArguments"][0]).exists()
    subprocess.run(cmd + ["--uninstall"], env=env, check=True)
    assert not plist.exists() and config.exists()


def test_input_changes_and_idle_timeout(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(bridge, "snapshot", lambda: calls.append(1) or {})
    with bridge.server(0) as srv:
        srv.service_actions()
        assert len(calls) == 1
        assert 29 < srv.next_refresh - bridge.time.monotonic() <= 30
        for i, name in enumerate((".config/ai-quota-hud/quota-snapshot.json",
                                  ".ao/state/quota-pacing.json",
                                  ".ao/state/watchdogs/_global.json"), 2):
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            srv.service_actions()
            srv.service_actions()
            assert len(calls) == i
        srv.refresh()
        assert len(calls) == 5
