from __future__ import annotations

import io
import json
from pathlib import Path
import plistlib
import random
import stat
import subprocess
import sys

import pytest

from ai_quota_daemon.base import ChannelResult, ProviderPlugin
from ai_quota_daemon.cli import build_launchd_plist, main as cli_main
from ai_quota_daemon.runner import run_daemon, run_refresh
from ai_quota_daemon.scheduler import (
    FAST_INTERVAL_SEC,
    SLOW_INTERVAL_SEC,
    compute_next_interval,
    is_auto_refresh_enabled,
    set_auto_refresh_enabled,
    should_run_scheduled_poll,
)
from ai_quota_daemon.schema import GaugeWindow
from ai_quota_daemon.store import RefreshLockedError, acquire_refresh_lock, load_snapshot


class _DummyProvider(ProviderPlugin):
    def __init__(self, provider_id: str, channel_ids: tuple[str, ...], *, slow: bool = False) -> None:
        self.provider_id = provider_id
        self.channel_ids = channel_ids
        self.slow = slow
        self.default_timeout = 5.0
        self.calls = 0

    def detect(self, home: Path) -> bool:
        return True

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        self.calls += 1
        return [
            ChannelResult.ok(cid, [GaugeWindow("周", 10080, 55.0, "2026-12-22T00:00:00Z")])
            for cid in self.channel_ids
        ]


def test_jitter_bounds() -> None:
    rng = random.Random(12345)
    for base in (FAST_INTERVAL_SEC, SLOW_INTERVAL_SEC):
        vals = [compute_next_interval(base, rng=rng) for _ in range(200)]
        assert all(base * 0.75 <= v <= base * 1.25 for v in vals)
        assert min(vals) < base < max(vals)


def test_screen_lock_and_auto_refresh_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    assert is_auto_refresh_enabled(tmp_path) is True

    allowed, reason, locked = should_run_scheduled_poll(tmp_path, lock_checker=lambda: True)
    assert (allowed, reason, locked) == (False, "screen_locked", True)

    set_auto_refresh_enabled(tmp_path, False)
    assert is_auto_refresh_enabled(tmp_path) is False
    allowed2, reason2, _ = should_run_scheduled_poll(tmp_path, lock_checker=lambda: False)
    assert (allowed2, reason2) == (False, "auto_refresh_disabled")

    # Daemon skips when screen locked or auto-refresh off, without fetching!
    dummy = _DummyProvider("codex", ("codex",))
    run_daemon(tmp_path, plugins=[dummy], lock_checker=lambda: False, once=True)
    assert dummy.calls == 0

    # Manual refresh-now STILL executes when auto-refresh is off.
    snap = run_refresh(tmp_path, plugins=[dummy], lock_checker=lambda: False)
    assert dummy.calls == 1
    assert next(c for c in snap.channels if c.id == "codex").status == "ok"


def test_stream_ndjson_and_concurrent_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    p1 = _DummyProvider("codex", ("codex",))
    p2 = _DummyProvider("antigravity", ("agy-gemini", "agy-claude"), slow=True)
    buf = io.StringIO()

    snap = run_refresh(tmp_path, stream=True, out_stream=buf, plugins=[p1, p2], lock_checker=lambda: False)
    events = [json.loads(line) for line in buf.getvalue().strip().splitlines()]
    assert events[0]["event"] == "start"
    assert events[-1]["event"] == "done"
    assert [(e["done"], e["total"], len(e["pending"])) for e in events] == [
        (0, 2, 2), (1, 2, 1), (2, 2, 0), (2, 2, 0)]
    assert events[-1]["ok"] is True
    provider_events = [e for e in events if e["event"] == "provider"]
    assert {e["provider"] for e in provider_events} == {"codex", "antigravity"}
    loaded = load_snapshot(tmp_path)
    assert loaded is not None and loaded.to_dict() == snap.to_dict()

    with acquire_refresh_lock(tmp_path):
        with pytest.raises(RefreshLockedError):
            run_refresh(tmp_path, plugins=[p1], lock_timeout=0.0)


def test_cli_auto_refresh_and_launchd_plist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    hud_dir = tmp_path / "hud"
    monkeypatch.setenv("AI_QUOTA_HOME", str(hud_dir))

    assert cli_main(["auto-refresh", "off", "--json"]) == 0
    out_off = json.loads(capsys.readouterr().out)
    assert out_off["enabled"] is False
    ar_file = hud_dir / "auto-refresh.json"
    assert stat.S_IMODE(ar_file.stat().st_mode) == 0o600

    assert cli_main(["auto-refresh", "on", "--json"]) == 0
    out_on = json.loads(capsys.readouterr().out)
    assert out_on["enabled"] is True

    assert cli_main(["install-launchd", "--dry-run"]) == 0
    plist_xml = capsys.readouterr().out.encode("utf-8")
    plist_data = plistlib.loads(plist_xml)
    assert plist_data["Label"] == "tech.luban.ai-quota-daemon"
    assert plist_data["ProcessType"] == "Standard"
    assert plist_data["EnvironmentVariables"]["PATH"].split(":")[0] == str(Path.home() / ".local/bin")
    assert plist_data["KeepAlive"] is True
    assert plist_data["RunAtLoad"] is True
    assert plist_data["Umask"] == 63

    # Also verify build_launchd_plist directly
    raw = build_launchd_plist(executable="/usr/local/bin/ai-quota-daemon", home=tmp_path)
    parsed = plistlib.loads(raw)
    assert parsed["ProgramArguments"] == ["/usr/local/bin/ai-quota-daemon", "run"]


def test_launcher_script_cli_isolated(tmp_path: Path) -> None:
    launcher = Path(__file__).resolve().parent.parent / "ai-quota-daemon"
    hud_dir = tmp_path / "hud"
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(fake_home),
        "AI_QUOTA_HOME": str(hud_dir),
    }
    cp = subprocess.run([sys.executable, str(launcher), "status", "--json"], env=env, capture_output=True, text=True, timeout=10)
    assert cp.returncode == 0, cp.stderr
    data = json.loads(cp.stdout)
    assert data["config_dir"] == str(hud_dir)
    assert all(v is False for v in data["detected_providers"].values())


def test_install_standalone(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    script = Path(__file__).resolve().parents[1] / "install.sh"
    subprocess.run(["bash", str(script)], check=True, capture_output=True)
    link = tmp_path / ".local/bin/ai-quota-daemon"
    assert link.is_symlink()
    assert link.resolve() == tmp_path / ".local/share/ai-quota-daemon/ai-quota-daemon"
    subprocess.run([str(link), "--help"], cwd=tmp_path, check=True, capture_output=True)


def test_toggle_updates_snapshot_immediately(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    run_refresh(plugins=[_DummyProvider("codex", ("codex",))], lock_checker=lambda: False)
    for mode in ("off", "on"):
        assert cli_main(["auto-refresh", mode]) == 0
        assert load_snapshot().auto_refresh["enabled"] == (mode == "on")


def test_reinstall_retries_transient_bootstrap_error(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    attempts = []

    def run(args, **kwargs):
        if args[:2] == ["launchctl", "bootstrap"]:
            attempts.append(args)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(args, 5, "", "busy")
        return subprocess.CompletedProcess(args, 0, "502", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert cli_main(["install-launchd"]) == 0
    assert len(attempts) == 2 and attempts[0] == attempts[1]


@pytest.mark.parametrize("screen", [True, False])
def test_scheduled_rechecks_inside_lock_and_manual_bypasses(tmp_path, screen):
    plugin = _DummyProvider("codex", ("codex",))
    calls = []
    def check():
        calls.append(True)
        return screen and len(calls) == 2
    if screen:
        run_daemon(tmp_path, plugins=[plugin], once=True, lock_checker=check)
    else:
        set_auto_refresh_enabled(tmp_path, False)
        run_refresh(tmp_path, plugins=[plugin], scheduled=True, lock_checker=check)
    assert plugin.calls == 0
    run_refresh(tmp_path, plugins=[plugin], lock_checker=lambda: True)
    assert plugin.calls == 1
