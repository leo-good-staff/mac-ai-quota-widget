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

    def pool(*args):
        if args[0] == "rotation":
            row = {
                "model": model,
                "provider": "codex",
                "quota_pct": 65,
                "quota_state": "measured",
                "eligible": True,
                "email": "private",
                "pacing": {"state": "neutral", "boost_preview": "private@invalid"},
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
