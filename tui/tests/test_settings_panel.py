from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

import pytest
from rich.console import Console

TUI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUI_DIR))

import ai_quota_tui as tui  # noqa: E402


def render_to_str(renderable, width: int = 108) -> str:
    console = Console(width=width, record=True, force_terminal=False)
    console.print(renderable)
    return console.export_text()


@pytest.fixture()
def hud_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    hud = tmp_path / "hud"
    monkeypatch.setenv("AI_QUOTA_HOME", str(hud))
    monkeypatch.setattr(tui.Path, "home", lambda: tmp_path)
    return hud


def test_defaults_and_rows() -> None:
    settings = tui.DaemonSettings()
    assert settings.fast_interval_sec == 300.0
    assert settings.slow_interval_sec == 600.0
    assert settings.timeouts["antigravity"] == 45.0
    assert settings.retries["antigravity"] == 1
    assert settings.retries["codex"] == 0

    rows = tui.settings_rows()
    assert len(rows) == 14
    assert [r.kind for r in rows[:2]] == ["fast", "slow"]
    assert sum(1 for r in rows if r.kind == "timeout") == 6
    assert sum(1 for r in rows if r.kind == "retry") == 6


def test_render_shows_all_values(hud_home: Path) -> None:
    settings = tui.DaemonSettings()
    settings.fast_interval_sec = 240.0
    out = render_to_str(tui.build_settings_renderable(settings, selected=0, status_msg="已保存"))
    for name in ("Codex", "Antigravity", "Kimi", "百炼", "MiniMax", "WorkBuddy"):
        assert name in out
    assert "快通道周期" in out
    assert "慢通道" in out
    assert "4 分钟（240s）" in out
    assert "45s" in out
    assert "1 次" in out
    assert "已保存" in out
    assert "恢复默认" in out


def test_footer_lists_settings_shortcut() -> None:
    widget = tui.WidgetSnapshot(
        generated_at=None,
        channels=[],
        auto_refresh_enabled=None,
    )
    ao = tui.AOSnapshot(online=False)
    out = render_to_str(tui.build_renderable(widget, ao, compact=True, term_width=108))
    assert "[s]" in out
    assert "采集设置" in out


def test_step_values_and_clamping() -> None:
    settings = tui.DaemonSettings()
    rows = tui.settings_rows()
    by_key = {(r.kind, r.provider): r for r in rows}

    assert tui.step_settings_value(settings, by_key[("fast", None)], 1) is True
    assert settings.fast_interval_sec == 360.0
    assert tui.step_settings_value(settings, by_key[("slow", None)], -1) is True
    assert settings.slow_interval_sec == 540.0
    assert tui.step_settings_value(settings, by_key[("timeout", "antigravity")], 1) is True
    assert settings.timeouts["antigravity"] == 50.0
    assert tui.step_settings_value(settings, by_key[("retry", "antigravity")], -1) is True
    assert settings.retries["antigravity"] == 0

    for _ in range(100):
        tui.step_settings_value(settings, by_key[("fast", None)], -1)
    assert settings.fast_interval_sec == 60.0
    for _ in range(200):
        tui.step_settings_value(settings, by_key[("slow", None)], 1)
    assert settings.slow_interval_sec == 7200.0
    for _ in range(100):
        tui.step_settings_value(settings, by_key[("timeout", "codex")], 1)
    assert settings.timeouts["codex"] == 180.0
    for _ in range(100):
        tui.step_settings_value(settings, by_key[("timeout", "codex")], -1)
    assert settings.timeouts["codex"] == 5.0
    for _ in range(10):
        tui.step_settings_value(settings, by_key[("retry", "kimi")], 1)
    assert settings.retries["kimi"] == 3

    # A clamped step reports "unchanged" so the UI does not rewrite the file.
    assert tui.step_settings_value(settings, by_key[("retry", "kimi")], 1) is False


def test_save_is_atomic_private_and_preserves_unknown_keys(hud_home: Path) -> None:
    path = tui.daemon_config_path()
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

    settings = tui.load_daemon_settings()
    assert settings.timeouts["codex"] == 20.0
    assert settings.retries["codex"] == 2

    settings.fast_interval_sec = 240.0
    tui.save_daemon_settings(settings)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    lock = path.with_name(tui.DAEMON_CONFIG_LOCK_FILENAME)
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    assert not list(path.parent.glob(".*.tmp"))

    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["future_flag"] == {"keep": True}
    assert doc["provider_timeouts"]["future-provider"] == 12.0
    assert doc["provider_retries"]["future-provider"] == 1
    assert doc["fast_interval_sec"] == 240.0
    assert doc["version"] == 1


def test_load_falls_back_on_corrupt_file_and_save_refuses(hud_home: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    settings = tui.load_daemon_settings()
    assert settings == tui.DaemonSettings()

    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_load_tolerates_out_of_range_values(hud_home: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "fast_interval_sec": 5,
                "slow_interval_sec": "soon",
                "provider_timeouts": {"codex": 9999, "agy": 60},
                "provider_retries": {"codex": 99, "kimi": 2},
            }
        ),
        encoding="utf-8",
    )
    settings = tui.load_daemon_settings()
    assert settings.fast_interval_sec == 300.0
    assert settings.slow_interval_sec == 600.0
    assert settings.timeouts["codex"] == 15.0
    assert settings.timeouts["antigravity"] == 60.0
    assert settings.retries["codex"] == 0
    assert settings.retries["kimi"] == 2


def test_save_rejects_out_of_range_values(hud_home: Path) -> None:
    settings = tui.DaemonSettings()
    settings.fast_interval_sec = 10.0
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    settings = tui.DaemonSettings()
    settings.timeouts["codex"] = 1000.0
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    settings = tui.DaemonSettings()
    settings.retries["codex"] = 9
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert not tui.daemon_config_path().exists()


def test_controller_settings_flow(hud_home: Path, tmp_path: Path) -> None:
    ctrl = tui.TUIController(tmp_path / "snap.json", "http://127.0.0.1:1", 2.0, False)
    assert ctrl.settings_open is False

    assert ctrl.handle_key("s") is True
    assert ctrl.settings_open is True
    assert ctrl.handle_key("q") is True  # q closes the panel instead of quitting
    assert ctrl.settings_open is False

    ctrl.handle_key("s")
    assert ctrl.handle_key("DOWN") is True
    assert ctrl.settings_row == 1
    assert ctrl.handle_key("j") is True
    assert ctrl.settings_row == 2
    assert ctrl.handle_key("k") is True
    assert ctrl.settings_row == 1
    assert ctrl.handle_key("UP") is True
    assert ctrl.settings_row == 0

    # fast interval row: +1 minute, saved immediately
    assert ctrl.handle_key("+") is True
    assert ctrl.settings.fast_interval_sec == 360.0
    assert ctrl.settings_status == tui.SETTINGS_SAVED_HINT
    assert ctrl.handle_key("-") is True
    assert ctrl.settings.fast_interval_sec == 300.0

    # move to the antigravity timeout row and step by 5 seconds
    rows = tui.settings_rows()
    target = next(i for i, r in enumerate(rows) if r.kind == "timeout" and r.provider == "antigravity")
    ctrl.settings_row = target
    ctrl.handle_key("]")
    assert ctrl.settings.timeouts["antigravity"] == 50.0
    ctrl.handle_key("[")
    assert ctrl.settings.timeouts["antigravity"] == 45.0

    path = tui.daemon_config_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 300.0
    assert doc["provider_timeouts"]["antigravity"] == 45.0

    # restore defaults with r and 0
    ctrl.settings_row = 0
    ctrl.handle_key("+")
    assert ctrl.settings.fast_interval_sec == 360.0
    ctrl.handle_key("r")
    assert ctrl.settings.fast_interval_sec == 300.0
    assert ctrl.settings.timeouts["antigravity"] == 45.0
    assert ctrl.settings.retries["antigravity"] == 1
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 300.0

    ctrl.handle_key("0")
    assert ctrl.settings == tui.DaemonSettings()

    rendered = render_to_str(ctrl.snapshot_renderable(108))
    assert "采集设置" in rendered

    assert ctrl.handle_key("ESC") is True
    assert ctrl.settings_open is False
    rendered_main = render_to_str(ctrl.snapshot_renderable(108))
    assert "采集设置" in rendered_main  # footer shortcut stays visible


def test_controller_settings_reload_and_corrupt_protection(hud_home: Path, tmp_path: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fast_interval_sec": 120}), encoding="utf-8")

    ctrl = tui.TUIController(tmp_path / "snap.json", "http://127.0.0.1:1", 2.0, False)
    ctrl.handle_key("s")
    assert ctrl.settings.fast_interval_sec == 120.0

    path.write_text("{broken", encoding="utf-8")
    ctrl.handle_key("+")
    assert ctrl.settings_error is not None
    assert path.read_text(encoding="utf-8") == "{broken"

    ctrl.handle_key("s")  # close
    ctrl.handle_key("s")  # reopen reloads from disk and clears the error
    assert ctrl.settings_error is None
    assert ctrl.settings.fast_interval_sec == 300.0
