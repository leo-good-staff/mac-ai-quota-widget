from __future__ import annotations

import json
import os
from pathlib import Path
import random
import signal
import stat
import subprocess

import pytest

from ai_quota_daemon import runner as runner_mod
from ai_quota_daemon.base import ChannelResult, ProviderPlugin
from ai_quota_daemon.cli import main as cli_main
from ai_quota_daemon.config import (
    DEFAULT_PROVIDER_LANES,
    DEFAULT_PROVIDER_RETRIES,
    DEFAULT_PROVIDER_TIMEOUTS,
    DaemonConfigError,
    config_lock_path,
    config_path,
    default_config,
    load_daemon_config,
    normalize_provider,
    read_config_document,
    reset_daemon_config,
    save_daemon_config,
    update_daemon_config,
)
from ai_quota_daemon.providers import antigravity as antigravity_mod, builtin_plugins
from ai_quota_daemon.runner import PluginRunStats, run_daemon, run_refresh
from ai_quota_daemon.schema import GaugeWindow, SnapshotV2


class _DummyProvider(ProviderPlugin):
    def __init__(
        self,
        provider_id: str,
        channel_ids: tuple[str, ...],
        *,
        slow: bool = False,
        timeouts_first: int = 0,
    ) -> None:
        self.provider_id = provider_id
        self.channel_ids = channel_ids
        self.slow = slow
        self.default_timeout = 5.0
        self.calls = 0
        self.seen_timeouts: list[float] = []
        self._timeouts_first = timeouts_first

    def detect(self, home: Path) -> bool:
        return True

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        self.calls += 1
        self.seen_timeouts.append(timeout)
        if self.calls <= self._timeouts_first:
            return [
                ChannelResult.failure(cid, "timeout", "timeout", detected=True)
                for cid in self.channel_ids
            ]
        return [
            ChannelResult.ok(cid, [GaugeWindow("周", 10080, 55.0, "2026-12-22T00:00:00Z")])
            for cid in self.channel_ids
        ]


# ---------------------------------------------------------------------------
# Config file layer
# ---------------------------------------------------------------------------


def test_defaults_when_file_missing(tmp_path: Path) -> None:
    cfg = load_daemon_config(tmp_path)
    assert cfg.fast_interval_sec == 300.0
    assert cfg.slow_interval_sec == 600.0
    assert cfg.provider_timeouts == DEFAULT_PROVIDER_TIMEOUTS
    assert cfg.provider_retries == DEFAULT_PROVIDER_RETRIES
    assert cfg.timeout_for("agy") == 75.0
    assert cfg.retries_for("agy") == 1
    assert cfg.timeout_for("bailian") == 30.0
    assert cfg.retries_for("codebuddy") == 0
    assert cfg.timeout_for("kimi-code") == 15.0
    assert not config_path(tmp_path).exists()


def test_default_provider_timeouts_mirror_builtin_plugins() -> None:
    """Config defaults derive from the plugin classes instead of a separate hard-coded table."""
    for plugin in builtin_plugins():
        assert DEFAULT_PROVIDER_TIMEOUTS[plugin.provider_id] == plugin.default_timeout
        assert DEFAULT_PROVIDER_RETRIES[plugin.provider_id] == plugin.default_retries
    assert DEFAULT_PROVIDER_TIMEOUTS["codex"] == 30.0
    assert DEFAULT_PROVIDER_RETRIES["codex"] == 1
    assert DEFAULT_PROVIDER_TIMEOUTS["antigravity"] == 75.0
    assert DEFAULT_PROVIDER_RETRIES["antigravity"] == 1


@pytest.mark.parametrize("codex_timeout", [60.0, 12.0])
def test_user_provider_timeouts_override_defaults(tmp_path: Path, codex_timeout: float) -> None:
    """An explicit daemon-config.json value wins over the built-in default, both up and down."""
    config_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    config_path(tmp_path).write_text(
        json.dumps(
            {
                "version": 1,
                "provider_timeouts": {"codex": codex_timeout},
                "provider_retries": {"codex": 2},
            }
        ),
        encoding="utf-8",
    )

    cfg = load_daemon_config(tmp_path)
    assert cfg.timeout_for("codex") == codex_timeout
    assert cfg.retries_for("codex") == 2
    assert cfg.timeout_for("antigravity") == 75.0

    plugin = _DummyProvider("codex", ("codex",), timeouts_first=99)
    stats: dict[str, str] = {}
    run_refresh(
        tmp_path,
        plugins=[plugin],
        lock_checker=lambda: False,
        sleep_fn=lambda _s: None,
        stats_out=stats,
    )
    assert plugin.seen_timeouts == [codex_timeout, codex_timeout, codex_timeout]
    assert stats["codex"] == f"codex=timeout({codex_timeout:.1f}s,retry=2)"


def test_partial_and_aliased_document_merges_over_defaults(tmp_path: Path) -> None:
    config_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    config_path(tmp_path).write_text(
        json.dumps({"version": 1, "fast_interval_sec": 120, "provider_timeouts": {"agy": 90}}),
        encoding="utf-8",
    )
    cfg = load_daemon_config(tmp_path)
    assert cfg.fast_interval_sec == 120.0
    assert cfg.slow_interval_sec == 600.0
    assert cfg.timeout_for("antigravity") == 90.0
    assert cfg.timeout_for("codex") == 30.0
    assert cfg.retries_for("antigravity") == 1


def test_out_of_range_values_rejected_on_write(tmp_path: Path) -> None:
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, fast_interval_sec=59.0)
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, fast_interval_sec=7201.0)
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, slow_interval_sec=7201.0)
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_timeouts={"codex": 4.9})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_timeouts={"codex": 180.5})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_retries={"kimi": 4})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_retries={"kimi": -1})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_retries={"kimi": 1.5})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_timeouts={"bad id!": 10.0})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_timeouts={"../etc": 10.0})
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, provider_lanes={"codex": "turbo"})
    assert not config_path(tmp_path).exists()


def test_boundary_values_accepted(tmp_path: Path) -> None:
    cfg = update_daemon_config(
        tmp_path,
        fast_interval_sec=60.0,
        slow_interval_sec=7200.0,
        provider_timeouts={"codex": 5.0, "kimi": 180.0},
        provider_retries={"codex": 3, "kimi": 0},
    )
    assert cfg.fast_interval_sec == 60.0
    assert cfg.slow_interval_sec == 7200.0
    assert cfg.timeout_for("codex") == 5.0
    assert cfg.timeout_for("kimi") == 180.0
    assert cfg.retries_for("codex") == 3


def test_corrupt_file_reads_default_but_refuses_overwrite(tmp_path: Path) -> None:
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    cfg = load_daemon_config(tmp_path)
    assert cfg == default_config()

    with pytest.raises(DaemonConfigError):
        read_config_document(tmp_path)
    with pytest.raises(DaemonConfigError):
        update_daemon_config(tmp_path, fast_interval_sec=120.0)
    with pytest.raises(DaemonConfigError):
        reset_daemon_config(tmp_path)
    assert path.read_text(encoding="utf-8") == "{not json"

    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(DaemonConfigError):
        read_config_document(tmp_path)


def test_unknown_keys_are_preserved(tmp_path: Path) -> None:
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "future_flag": {"keep": True},
                "provider_timeouts": {"codex": 20.0, "future-provider": 12.0},
                "provider_retries": {"codex": 2, "future-provider": 1},
            }
        ),
        encoding="utf-8",
    )

    update_daemon_config(tmp_path, fast_interval_sec=180.0)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["future_flag"] == {"keep": True}
    assert doc["provider_timeouts"]["future-provider"] == 12.0
    assert doc["provider_retries"]["future-provider"] == 1
    assert doc["provider_timeouts"]["codex"] == 20.0
    assert doc["fast_interval_sec"] == 180.0

    reset_daemon_config(tmp_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["future_flag"] == {"keep": True}
    assert doc["provider_timeouts"]["future-provider"] == 12.0
    assert doc["fast_interval_sec"] == 300.0
    assert doc["provider_timeouts"]["codex"] == 30.0
    assert doc["provider_retries"]["codex"] == 1


def test_save_writes_private_file_and_lock(tmp_path: Path) -> None:
    save_daemon_config(default_config(), tmp_path)
    path = config_path(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(config_lock_path(tmp_path).stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


def test_invalid_stored_values_fall_back_on_read(tmp_path: Path) -> None:
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "fast_interval_sec": 5,
                "slow_interval_sec": "soon",
                "provider_timeouts": {"codex": 9999, "kimi": "x"},
                "provider_retries": {"codex": 99},
            }
        ),
        encoding="utf-8",
    )
    cfg = load_daemon_config(tmp_path)
    assert cfg.fast_interval_sec == 300.0
    assert cfg.slow_interval_sec == 600.0
    assert cfg.timeout_for("codex") == 30.0
    assert cfg.timeout_for("kimi") == 15.0
    assert cfg.retries_for("codex") == 1


# ---------------------------------------------------------------------------
# Refresh: per-provider timeout, timeout retry and backoff
# ---------------------------------------------------------------------------


def test_refresh_uses_configured_timeout_and_retries_timeout(tmp_path: Path) -> None:
    update_daemon_config(
        tmp_path,
        provider_timeouts={"antigravity": 50.0},
        provider_retries={"antigravity": 2},
    )
    plugin = _DummyProvider("antigravity", ("agy-gemini", "agy-claude"), slow=True, timeouts_first=2)
    delays: list[float] = []
    stats: dict[str, str] = {}

    snap = run_refresh(
        tmp_path,
        plugins=[plugin],
        lock_checker=lambda: False,
        sleep_fn=delays.append,
        stats_out=stats,
    )

    assert plugin.calls == 3
    assert plugin.seen_timeouts == [50.0, 50.0, 50.0]
    assert delays == [3.0, 3.0]
    assert stats["antigravity"].startswith("antigravity=")
    assert "retry=" not in stats["antigravity"]
    assert next(c for c in snap.channels if c.id == "agy-gemini").status == "ok"


def test_refresh_retry_budget_exhausted_reports_timeout(tmp_path: Path) -> None:
    update_daemon_config(tmp_path, provider_retries={"antigravity": 1})
    plugin = _DummyProvider("antigravity", ("agy-gemini", "agy-claude"), slow=True, timeouts_first=99)
    delays: list[float] = []
    stats: dict[str, str] = {}

    run_refresh(
        tmp_path,
        plugins=[plugin],
        lock_checker=lambda: False,
        sleep_fn=delays.append,
        stats_out=stats,
    )

    assert plugin.calls == 2
    assert delays == [3.0]
    assert stats["antigravity"] == "antigravity=timeout(75.0s,retry=1)"


def test_refresh_does_not_retry_non_timeout_failures(tmp_path: Path) -> None:
    class _Failing(_DummyProvider):
        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            self.calls += 1
            return [ChannelResult.failure(cid, "error", "network", detected=True) for cid in self.channel_ids]

    update_daemon_config(tmp_path, provider_retries={"codex": 3})
    plugin = _Failing("codex", ("codex",))
    delays: list[float] = []
    run_refresh(tmp_path, plugins=[plugin], lock_checker=lambda: False, sleep_fn=delays.append)
    assert plugin.calls == 1
    assert delays == []


def test_refresh_without_config_file_uses_defaults(tmp_path: Path) -> None:
    plugin = _DummyProvider("antigravity", ("agy-gemini", "agy-claude"), slow=True)
    run_refresh(tmp_path, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _s: None)
    assert plugin.seen_timeouts == [75.0]


def test_plugin_run_stats_summary() -> None:
    ok = PluginRunStats("codex", 15.0, 6.84, 0, False)
    assert ok.summary() == "codex=6.8s"
    timed_out = PluginRunStats("antigravity", 45.0, 91.2, 1, True)
    assert timed_out.summary() == "antigravity=timeout(45.0s,retry=1)"


# ---------------------------------------------------------------------------
# Daemon loop: hot reload without restart
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Stopper:
    """Stand-in for threading.Event that also advances the fake clock while waiting."""

    def __init__(self, clock: _Clock, max_waits: int) -> None:
        self._clock = clock
        self._max_waits = max_waits
        self.waits = 0

    def is_set(self) -> bool:
        return self.waits >= self._max_waits

    def wait(self, timeout: float | None = None) -> bool:
        self.waits += 1
        self._clock.now += float(timeout or 0.0)
        return self.is_set()


def test_shortened_interval_hot_reloads_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    update_daemon_config(tmp_path, fast_interval_sec=3600.0)
    clock = _Clock()
    monkeypatch.setattr(runner_mod, "time", clock)
    stopper = _Stopper(clock, max_waits=40)

    class _Rewriting(_DummyProvider):
        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            results = super().fetch(home, timeout)
            if self.calls == 1:
                clock.now += 100.0
                update_daemon_config(tmp_path, fast_interval_sec=60.0)
            return results

    plugin = _Rewriting("codex", ("codex",))
    assert (
        run_daemon(
            tmp_path,
            plugins=[plugin],
            rng=random.Random(7),
            lock_checker=lambda: False,
            stop_event=stopper,  # type: ignore[arg-type]
        )
        == 0
    )

    log_text = (tmp_path / ".config" / "ai-quota-hud" / "daemon.log").read_text(encoding="utf-8")
    assert "hot reload: intervals={'fast': 60.0}" in log_text
    assert plugin.calls >= 2, "shortened interval must trigger a new poll without a daemon restart"


def test_daemon_poll_log_records_timing(tmp_path: Path) -> None:
    plugin = _DummyProvider("codex", ("codex",))
    run_daemon(tmp_path, plugins=[plugin], rng=random.Random(3), lock_checker=lambda: False, once=True)
    log_text = (tmp_path / ".config" / "ai-quota-hud" / "daemon.log").read_text(encoding="utf-8")
    assert "poll complete:" in log_text
    assert "timing=[codex=" in log_text


# ---------------------------------------------------------------------------
# Antigravity process-group reaping
# ---------------------------------------------------------------------------


def test_antigravity_timeout_kills_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGY_BIN", raising=False)
    fake_agy = tmp_path / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_agy.chmod(0o755)

    killed: list[tuple[int, int]] = []

    class _FakeProc:
        pid = 4242

        def __init__(self) -> None:
            self.returncode = None
            self.waited = False

        def communicate(self, timeout: float = 45.0):
            raise subprocess.TimeoutExpired(["agy"], timeout)

        def kill(self) -> None:  # pragma: no cover - group kill must win
            raise AssertionError("fallback proc.kill() used instead of killpg")

        def wait(self) -> int:
            self.waited = True
            return -9

        def poll(self):
            return None

    proc = _FakeProc()
    captured: dict[str, object] = {}

    def _popen(*args, **kwargs):
        captured.update(kwargs)
        return proc

    monkeypatch.setattr(subprocess, "Popen", _popen)
    monkeypatch.setattr(antigravity_mod.os, "killpg", lambda pid, sig: killed.append((pid, sig)))

    prov = antigravity_mod.AntigravityProvider()
    assert prov.default_timeout == 75.0
    results = prov.fetch(tmp_path, 1.0)

    assert all(r.status == "timeout" for r in results)
    assert killed == [(4242, signal.SIGKILL)]
    assert proc.waited is True
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["start_new_session"] is True


def test_antigravity_falls_back_to_kill_without_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGY_BIN", raising=False)
    fake_agy = tmp_path / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_agy.chmod(0o755)

    class _FakeProc:
        def __init__(self) -> None:
            self.returncode = None
            self.killed = False

        def communicate(self, timeout: float = 45.0):
            raise subprocess.TimeoutExpired(["agy"], timeout)

        def kill(self) -> None:
            self.killed = True

        def wait(self) -> int:
            return -9

        def poll(self):
            return None

    proc = _FakeProc()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    results = antigravity_mod.AntigravityProvider().fetch(tmp_path, 1.0)
    assert all(r.status == "timeout" for r in results)
    assert proc.killed is True


# ---------------------------------------------------------------------------
# CLI: config get / set / reset
# ---------------------------------------------------------------------------


def test_cli_config_get_set_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    hud_dir = tmp_path / "hud"
    monkeypatch.setenv("AI_QUOTA_HOME", str(hud_dir))

    assert cli_main(["config", "get", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["path"] == str(hud_dir / "daemon-config.json")
    assert payload["fast_interval_sec"] == 300.0
    assert payload["provider_timeouts"]["antigravity"] == 75.0
    assert payload["provider_retries"]["antigravity"] == 1

    assert (
        cli_main(
            [
                "config",
                "set",
                "--fast-interval",
                "240",
                "--slow-interval",
                "900",
                "--timeout",
                "antigravity=50",
                "--timeout",
                "agy=55",
                "--retry",
                "kimi=2",
            ]
        )
        == 0
    )
    capsys.readouterr()
    path = hud_dir / "daemon-config.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 240.0
    assert doc["slow_interval_sec"] == 900.0
    assert doc["provider_timeouts"]["antigravity"] == 55.0
    assert doc["provider_retries"]["kimi"] == 2

    assert cli_main(["config", "get"]) == 0
    text = capsys.readouterr().out
    assert "fast_interval_sec: 240" in text
    assert "antigravity: 55" in text

    assert cli_main(["config", "reset"]) == 0
    capsys.readouterr()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 300.0
    assert doc["slow_interval_sec"] == 600.0
    assert doc["provider_timeouts"]["antigravity"] == 75.0
    assert doc["provider_retries"]["antigravity"] == 1
    assert doc["provider_retries"]["kimi"] == 0
    assert doc["provider_lanes"]["antigravity"] == "slow"
    assert doc["provider_lanes"]["codex"] == "fast"

    assert cli_main(["config", "set", "--lane", "bailian=slow", "--lane", "agy=fast"]) == 0
    capsys.readouterr()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["provider_lanes"]["alibabatokenplan"] == "slow"
    assert doc["provider_lanes"]["antigravity"] == "fast"

    assert cli_main(["config", "get"]) == 0
    text = capsys.readouterr().out
    assert "provider_lanes:" in text
    assert "alibabatokenplan: slow" in text

    assert cli_main(["config", "reset"]) == 0
    capsys.readouterr()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["provider_lanes"]["alibabatokenplan"] == "fast"
    assert doc["provider_lanes"]["antigravity"] == "slow"


def test_cli_config_rejects_invalid_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / "hud"))

    assert cli_main(["config", "set", "--fast-interval", "10"]) == 2
    assert "error:" in capsys.readouterr().err
    assert cli_main(["config", "set", "--timeout", "codex=1000"]) == 2
    capsys.readouterr()
    assert cli_main(["config", "set", "--retry", "codex=9"]) == 2
    capsys.readouterr()
    assert cli_main(["config", "set", "--lane", "codex=turbo"]) == 2
    capsys.readouterr()
    assert cli_main(["config", "set", "--timeout", "bogus"]) == 2
    capsys.readouterr()
    assert cli_main(["config", "set"]) == 2
    capsys.readouterr()
    assert not (tmp_path / "hud" / "daemon-config.json").exists()


def test_cli_config_refuses_to_overwrite_corrupt_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    hud_dir = tmp_path / "hud"
    hud_dir.mkdir(parents=True)
    monkeypatch.setenv("AI_QUOTA_HOME", str(hud_dir))
    (hud_dir / "daemon-config.json").write_text("{oops", encoding="utf-8")

    assert cli_main(["config", "set", "--fast-interval", "120"]) == 2
    assert "error:" in capsys.readouterr().err
    assert (hud_dir / "daemon-config.json").read_text(encoding="utf-8") == "{oops"
    assert cli_main(["config", "reset"]) == 2
    capsys.readouterr()
    assert (hud_dir / "daemon-config.json").read_text(encoding="utf-8") == "{oops"


def test_config_lock_is_exclusive(tmp_path: Path) -> None:
    from ai_quota_daemon.config import config_lock

    with config_lock(tmp_path):
        fd = os.open(config_lock_path(tmp_path), os.O_RDWR)
        try:
            import fcntl

            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------
# Dynamic plugin discovery & provider_lanes hot-reload
# ---------------------------------------------------------------------------


def test_builtin_plugin_metadata_and_legacy_snapshot_compat() -> None:
    plugins = builtin_plugins()
    by_id = {p.provider_id: p for p in plugins}
    assert by_id["codex"].display_name == "Codex"
    assert by_id["antigravity"].display_name == "Antigravity"
    assert by_id["antigravity"].default_retries == 1
    assert by_id["antigravity"].default_lane == "slow"
    assert by_id["kimi"].display_name == "Kimi"
    assert by_id["alibabatokenplan"].display_name == "百炼"
    assert by_id["minimax"].display_name == "MiniMax"
    assert by_id["workbuddy"].display_name == "WorkBuddy"
    assert DEFAULT_PROVIDER_LANES["antigravity"] == "slow"
    assert DEFAULT_PROVIDER_LANES["codex"] == "fast"

    entry = by_id["antigravity"].to_registry_entry(detected=True)
    assert entry.pop("aliases") == ["agy"]
    assert entry.pop("order") == 20
    assert [c["name"] for c in entry.pop("channels")] == ["Gemini", "Claude"]
    assert entry == {
        "id": "antigravity",
        "display_name": "Antigravity",
        "channel_ids": ["agy-gemini", "agy-claude"],
        "default_lane": "slow",
        "default_timeout": 75.0,
        "default_retries": 1,
        "detected": True,
    }

    # Legacy snapshots lacking provider_registry deserialize cleanly with []
    legacy = SnapshotV2.from_dict(
        {
            "schema_version": 2,
            "generated_at": "2026-12-17T00:00:00Z",
            "auto_refresh": {"enabled": True, "screen_locked": False},
            "channels": [],
        }
    )
    assert legacy.provider_registry == []


def test_dynamic_seventh_plugin_registry_and_config(tmp_path: Path) -> None:
    class _CursorPlugin(ProviderPlugin):
        provider_id = "cursor"
        channel_ids = ("cursor",)
        slow = False
        default_timeout = 22.0
        default_retries = 2

        def detect(self, home: Path) -> bool:
            return True

        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            return [
                ChannelResult.ok(
                    "cursor",
                    [GaugeWindow("月", 43200, 77.0, "2026-12-30T00:00:00Z")],
                    provider=self.provider_id,
                    name=str(self.display_name),
                )
            ]

    cursor = _CursorPlugin()
    assert cursor.display_name == "Cursor"
    assert cursor.default_lane == "fast"

    assert normalize_provider("cursor") == "cursor"
    assert normalize_provider("new-plugin_1") == "new-plugin_1"
    with pytest.raises(DaemonConfigError):
        normalize_provider("")
    with pytest.raises(DaemonConfigError):
        normalize_provider("_invalid")

    plugins = [*builtin_plugins(), cursor]
    cfg = default_config(plugins=plugins)
    assert cfg.timeout_for("cursor") == 22.0
    assert cfg.retries_for("cursor") == 2
    assert cfg.lane_for("cursor") == "fast"

    updated = update_daemon_config(
        tmp_path,
        provider_timeouts={"cursor": 35.0},
        provider_retries={"cursor": 1},
        provider_lanes={"cursor": "slow"},
        plugins=plugins,
    )
    assert updated.timeout_for("cursor") == 35.0
    assert updated.retries_for("cursor") == 1
    assert updated.lane_for("cursor") == "slow"

    reloaded = load_daemon_config(tmp_path, plugins=plugins)
    assert reloaded.timeout_for("cursor") == 35.0
    assert reloaded.lane_for("cursor") == "slow"

    # run_refresh writes cursor into both channels and provider_registry
    snap = run_refresh(
        tmp_path,
        plugins=[_DummyProvider("codex", ("codex",)), cursor],
        lock_checker=lambda: False,
    )
    reg_ids = [item["id"] for item in snap.provider_registry]
    assert reg_ids == ["codex", "cursor"]
    cursor_reg = next(item for item in snap.provider_registry if item["id"] == "cursor")
    assert cursor_reg == {
        "id": "cursor",
        "display_name": "Cursor",
        "channel_ids": ["cursor"],
        "default_lane": "fast",
        "default_timeout": 22.0,
        "default_retries": 2,
        "detected": True,
    }
    assert any(ch.id == "cursor" and ch.status == "ok" for ch in snap.channels)


def test_provider_lanes_hot_reload_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    update_daemon_config(
        tmp_path,
        fast_interval_sec=60.0,
        slow_interval_sec=3600.0,
        provider_lanes={"codex": "fast", "antigravity": "slow"},
    )
    clock = _Clock()
    monkeypatch.setattr(runner_mod, "time", clock)
    stopper = _Stopper(clock, max_waits=25)

    class _LaneFlipProvider(_DummyProvider):
        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            res = super().fetch(home, timeout)
            if self.provider_id == "codex" and self.calls == 1:
                clock.now += 5.0
                update_daemon_config(
                    tmp_path,
                    provider_lanes={"codex": "slow", "antigravity": "fast"},
                )
            return res

    codex = _LaneFlipProvider("codex", ("codex",), slow=False)
    agy = _LaneFlipProvider("antigravity", ("agy-gemini", "agy-claude"), slow=True)

    assert (
        run_daemon(
            tmp_path,
            plugins=[codex, agy],
            rng=random.Random(5),
            lock_checker=lambda: False,
            stop_event=stopper,  # type: ignore[arg-type]
        )
        == 0
    )

    log_text = (tmp_path / ".config" / "ai-quota-hud" / "daemon.log").read_text(encoding="utf-8")
    assert "providers={'codex': 'slow', 'antigravity': 'fast'}" in log_text
    # Pass 1 polled both; after flip, fast lane (60s) polls agy again while codex stays on slow (3600s)
    assert agy.calls >= 2
    assert codex.calls == 1

    # Also verify provider_registry in the saved snapshot stays complete even on a fast-only tick
    snap_data = json.loads(
        (tmp_path / ".config" / "ai-quota-hud" / "quota-snapshot.json").read_text(encoding="utf-8")
    )
    assert [item["id"] for item in snap_data["provider_registry"]] == ["codex", "antigravity"]


@pytest.mark.parametrize("reverse", [True, False])
def test_custom_cli_roundtrip_and_explicit_reset(tmp_path, monkeypatch, capsys, reverse):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    path = config_path()
    rows = [dict(id=f"n{i}", name="分钟", interval_sec=61.5+i, extra=i) for i in range(20)]
    def pair(v, other):
        items = [("alibabatokenplan", v), ("bailian", other)]
        return dict(reversed(items) if reverse else items)
    path.write_text(json.dumps(dict(
        polling_lanes=rows, future=True, slow_interval_sec=300,
        provider_lanes=dict(pair("n9", "n0"), offline="n7", gone="slow"),
        provider_timeouts=dict(pair(33, 10), offline=123),
        provider_retries=pair(2, 0))))
    assert cli_main(["config", "get", "--json"]) == 0
    cfg = json.loads(capsys.readouterr().out)
    assert len(cfg["polling_lanes"]) == 20 and "slow_interval_sec" not in cfg
    assert cfg["provider_lanes"]["alibabatokenplan"] == "n9"
    assert cfg["provider_lanes"]["antigravity"] == "n0"
    before = path.read_bytes()
    for args in (["--fast-interval", "90"], ["--lane", "codex=slow"]):
        assert cli_main(["config", "set", *args]) == 2
        assert path.read_bytes() == before
    assert cli_main(["config", "set", "--lane", "bailian=N19"]) == 0
    doc = json.loads(path.read_bytes())
    assert doc["polling_lanes"] == rows and doc["future"]
    for field, expected in (("lanes", "n19"), ("timeouts", 33), ("retries", 2)):
        values = doc["provider_" + field]
        assert "bailian" not in values and values["alibabatokenplan"] == expected
    assert cli_main(["config", "reset"]) == 0
    doc = json.loads(path.read_bytes())
    assert [r["interval_sec"] for r in doc["polling_lanes"]] == [300, 600]
    assert doc["provider_lanes"]["offline"] == "fast" and doc["provider_lanes"]["gone"] == "slow"
    assert doc["provider_timeouts"]["offline"] == 123


def test_registered_alias_and_tolerant_lanes(tmp_path):
    orbit = _DummyProvider("orbit", ("north", "south"))
    orbit.aliases = ("legacy",)
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True)
    row = dict(id=" Local ", name=" 自定义 ", interval_sec=7200)
    path.write_text(json.dumps(dict(polling_lanes=[dict(row, interval_sec=True),
        dict(row, name="a\nb"), row, dict(row, interval_sec=60)],
        provider_timeouts={"legacy": 77})))
    cfg = update_daemon_config(tmp_path, plugins=[orbit], provider_retries={"legacy": 2})
    assert cfg.timeout_for("orbit") == 77 and cfg.retries_for("orbit") == 2
    assert cfg.lane_for("orbit") == "local"
    assert read_config_document(tmp_path)["polling_lanes"] == [dict(row, id="local", name="自定义")]


def test_cli_merges_concurrent_edit_at_lock(tmp_path, monkeypatch):
    import contextlib
    from ai_quota_daemon import config
    path = config_path(tmp_path)
    real = config.config_lock

    @contextlib.contextmanager
    def edited(home):
        with real(home):
            path.write_text('{"polling_lanes":[{"id":"x","name":"X","interval_sec":120}],"provider_retries":{"codex":3}}')
            yield
    monkeypatch.setattr(config, "config_lock", edited)
    cfg = update_daemon_config(tmp_path, provider_timeouts={"codex": 88})
    assert cfg.retries_for("codex") == 3 and cfg.lane_for("codex") == "x"


def test_joint_due_reanchor_and_catch_up(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ai_quota_daemon.store import RefreshLockedError
    clock = _Clock(0)
    monkeypatch.setattr(runner_mod, "time", clock)
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True)
    def write(intervals, assignments):
        path.write_text(json.dumps(dict(polling_lanes=[
            dict(id=k, name=k, interval_sec=v) for k, v in intervals.items()],
            provider_lanes=dict(zip(("codex", "kimi", "workbuddy"), assignments)))))
    write(dict(a=60, b=120, c=180), "bac")
    polls = []
    def refresh(home, *, plugins, **kwargs):
        polls.append((clock.now, [p.provider_id for p in plugins]))
        if clock.now == 60:
            raise RefreshLockedError("busy")
        if clock.now == 70:
            clock.sleep(65)
        elif clock.now == 135:
            # Delete b and c. The new lane is anchored on the older member at t=0.
            write(dict(a=60, d=170), "dad")
        return SimpleNamespace(channels=[])
    monkeypatch.setattr(runner_mod, "run_refresh", refresh)
    providers = [_DummyProvider(k, (k,)) for k in ("codex", "kimi", "workbuddy")]
    run_daemon(tmp_path, plugins=providers, stop_event=_Stopper(clock, 25),
               rng=SimpleNamespace(uniform=lambda *_: 1), lock_checker=lambda: False)
    assert polls == [(0, ["codex", "kimi", "workbuddy"]), (60, ["kimi"]),
                     (70, ["kimi"]), (135, ["codex"]), (170, ["codex", "workbuddy"])]


@pytest.mark.parametrize("interval", [360, 120])
def test_retime_keeps_cycle_jitter(tmp_path, monkeypatch, interval):
    from types import SimpleNamespace
    clock = _Clock(0)
    monkeypatch.setattr(runner_mod, "time", clock)
    polls = []
    def refresh(home, **kwargs):
        polls.append(clock.now)
        if len(polls) == 1:
            update_daemon_config(home, fast_interval_sec=interval)
        return SimpleNamespace(channels=[])
    monkeypatch.setattr(runner_mod, "run_refresh", refresh)
    factors = iter([1.2, 0.8, 1, 1, 1, 1])
    run_daemon(tmp_path, plugins=[_DummyProvider("codex", ("codex",))],
               stop_event=_Stopper(clock, 90), rng=SimpleNamespace(uniform=lambda *_: next(factors)),
               lock_checker=lambda: False)
    assert polls[:2] == [0, interval * 1.2]
