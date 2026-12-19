from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest
from rich.console import Console

TUI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUI_DIR))

import ai_quota_tui as tui  # noqa: E402


FIXED_NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def iso_at(*, days: int = 0, hours: int = 0, minutes: int = 0) -> str:
    dt = FIXED_NOW + timedelta(days=days, hours=hours, minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_full_widget_payload() -> dict:
    now_iso = iso_at()
    return {
        "generatedAt": now_iso,
        "entries": [
            {
                "provider": "codex",
                "updatedAt": now_iso,
                "secondary": {"resetsAt": iso_at(days=4), "usedPercent": 35, "windowMinutes": 10080},
                "usageRows": [{"id": "weekly", "percentLeft": 65}],
            },
            {
                "provider": "antigravity",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(hours=4), "usedPercent": 3, "windowMinutes": 300},
                "secondary": {"resetsAt": iso_at(days=4), "usedPercent": 72, "windowMinutes": 10080},
                "usageRows": [
                    {
                        "id": "antigravity-quota-summary-gemini-weekly",
                        "percentLeft": 88,
                        "window": {"resetsAt": iso_at(days=6), "usedPercent": 12, "windowMinutes": 10080},
                    },
                    {
                        "id": "antigravity-quota-summary-gemini-5h",
                        "percentLeft": 97,
                        "window": {"resetsAt": iso_at(hours=4), "usedPercent": 3, "windowMinutes": 300},
                    },
                    {
                        "id": "antigravity-quota-summary-3p-weekly",
                        "percentLeft": 28,
                        "window": {"resetsAt": iso_at(days=4), "usedPercent": 72, "windowMinutes": 10080},
                    },
                    {
                        "id": "antigravity-quota-summary-3p-5h",
                        "percentLeft": 100,
                        "window": {"resetsAt": "1970-01-01T00:00:00Z", "usedPercent": 0, "windowMinutes": 300},
                    },
                ],
            },
            {
                "provider": "kimi",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(days=3), "usedPercent": 57, "windowMinutes": 10080},
                "secondary": {"resetsAt": iso_at(hours=5), "usedPercent": 0.05, "windowMinutes": 300},
                "usageRows": [
                    {"id": "kimi-monthly", "percentLeft": 58.7},
                    {"id": "primary", "percentLeft": 42.8},
                    {"id": "secondary", "percentLeft": 99.95},
                ],
            },
            {
                "provider": "alibabatokenplan",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(days=21), "usedPercent": 56.4, "windowMinutes": 43200},
                "usageRows": [{"id": "primary", "percentLeft": 43.6}],
            },
            {
                "provider": "minimax",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(hours=5), "usedPercent": 0, "windowMinutes": 300},
                "secondary": {"resetsAt": iso_at(days=6), "usedPercent": 41, "windowMinutes": 10080},
                "usageRows": [
                    {"id": "primary", "percentLeft": 100},
                    {"id": "secondary", "percentLeft": 59},
                ],
            },
            {
                "provider": "workbuddy",
                "updatedAt": now_iso,
                "primary": {
                    "resetDescription": "1,050.43 / 52,100 credits left",
                    "resetsAt": iso_at(days=17),
                    "usedPercent": 97.98,
                },
                "usageRows": [{"id": "primary", "percentLeft": 2.02}],
            },
        ],
    }


def make_full_ao_payload() -> dict:
    return {
        "api_version": 1,
        "generated_at": iso_at(),
        "rotation": {
            "role": "worker",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "bailian/qwen4-max", "provider": "bailian", "score": 2.0, "quota_pct": 43.6, "quota_state": "measured"},
                {"step": 2, "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "score": 2.0, "quota_pct": 42.8, "quota_state": "measured"},
                {"step": 3, "model": "gpt-6.2-sol", "provider": "codex", "score": 1.0, "quota_pct": 65.0, "quota_state": "measured"},
            ],
            "candidates": [
                {"model": "bailian/qwen4-max", "provider": "bailian", "weight": 3.0, "used": 0, "active": 1, "score": 2.0, "quota_pct": 43.6, "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None},
                {"model": "gpt-6.2-sol", "provider": "codex", "weight": 3.0, "used": 2, "active": 0, "score": 1.0, "quota_pct": 65.0, "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None},
                {"model": "glm-5.4", "provider": "codebuddy", "weight": 2.0, "used": 1, "active": 0, "score": 1.0, "quota_pct": None, "quota_state": "unknown", "eligible": True, "routing_effect": "unknown", "skip_reason": None},
            ],
            "omitted_count": 0,
        },
        "watchdog": {"state": "healthy"},
        "codex": {"alignment": "aligned", "active_fp8": "da446d82", "device_fp8": "a1d6801f", "plan": "pro"},
        "channels": [
            {"identity_id": "codex", "kind": "routing", "fp8": "da446d82", "fp_status": "ok", "last_change_age_s": 120.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
            {"identity_id": "bailian", "kind": "routing", "fp8": "5b54a326", "fp_status": "ok", "last_change_age_s": 300.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
            {"identity_id": "workbuddy_billing", "kind": "routing", "fp8": None, "fp_status": "missing", "last_change_age_s": 600.0, "last_action": None, "last_action_state": None},
            {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp8": "7345fb17", "fp_status": "unreachable", "last_change_age_s": 900.0, "needs_app_refresh": True},
        ],
        "auto_refresh": {"enabled": True},
        "provider_credits": {
            "bailian": {"remaining": 74786.151906, "used": 96448.848094, "total": 171235, "unit": "credits"},
        },
        "provider_resets": {
            "kimi_monthly": "2026-12-28T04:44:44Z",
        },
    }


def make_health_payload() -> dict:
    return {
        "ok": True,
        "units": {
            "fast_watcher": "alive",
            "slow_watcher": "alive",
            "lane_pool": "alive",
            "lane_cb": "alive",
            "snapshot": "alive",
            "scheduler": "alive",
            "http": "alive",
        },
        "snapshot_age_s": 2.1,
        "pid": 12345,
    }


def render_to_str(renderable, width: int = 108) -> str:
    buf = StringIO()
    console = Console(file=buf, width=width, force_terminal=False, color_system=None)
    console.print(renderable)
    return buf.getvalue()


def test_parse_all_7_channels_periods_and_epoch0():
    snap = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    assert [c.id for c in snap.channels] == [
        "codex",
        "agy-gemini",
        "agy-claude",
        "kimi",
        "alibabatokenplan",
        "minimax",
        "workbuddy",
    ]
    by_id = {c.id: c for c in snap.channels}

    assert [g.period for g in by_id["codex"].gauges] == ["周"]
    assert by_id["codex"].gauges[0].remaining == pytest.approx(65.0)

    assert [g.period for g in by_id["agy-gemini"].gauges] == ["周", "5h"]
    assert by_id["agy-gemini"].gauges[1].reset_style == "hourly"

    assert [g.period for g in by_id["agy-claude"].gauges] == ["周", "5h"]
    assert by_id["agy-claude"].gauges[1].reset_text == "满额"
    assert by_id["agy-claude"].gauges[1].reset_style == "muted"

    assert [g.period for g in by_id["kimi"].gauges] == ["月", "周", "5h"]
    assert by_id["kimi"].gauges[0].reset_text == "—"

    assert [g.period for g in by_id["alibabatokenplan"].gauges] == ["月"]
    assert [g.period for g in by_id["minimax"].gauges] == ["周", "5h"]
    assert [g.period for g in by_id["workbuddy"].gauges] == ["月"]
    assert by_id["workbuddy"].credits_text == "余 1,050 / 52,100 积分"
    assert all(not c.is_stale for c in snap.channels)


def test_epoch0_and_reset_label_edge_cases():
    lbl_full, style_full = tui.reset_label("5h", None, 99.95, now=FIXED_NOW)
    assert (lbl_full, style_full) == ("满额", "muted")

    lbl_partial, style_partial = tui.reset_label("5h", None, 99.94, now=FIXED_NOW)
    assert (lbl_partial, style_partial) == ("—", "muted")

    epoch0 = tui.parse_iso("1970-01-01T00:00:00Z")
    assert tui.valid_reset_date(epoch0) is None
    assert tui.reset_label("周", epoch0, 100.0, now=FIXED_NOW) == ("—", "muted")

    far_dt = FIXED_NOW + timedelta(days=1, hours=2)
    lbl_far, style_far = tui.reset_label("5h", far_dt, 50.0, now=FIXED_NOW)
    assert style_far == "normal"
    assert re.fullmatch(r"\d{2}-\d{2}", lbl_far)

    near_dt = FIXED_NOW + timedelta(hours=3)
    lbl_near, style_near = tui.reset_label("5h", near_dt, 50.0, now=FIXED_NOW)
    assert style_near == "hourly"
    assert re.fullmatch(r"\d{2}:\d{2}", lbl_near)


def test_bailian_and_workbuddy_credits_and_entries_dict():
    payload = make_full_widget_payload()
    payload["entries"] = {e["provider"]: e for e in payload["entries"]}
    widget = tui.parse_widget_snapshot(payload, now=FIXED_NOW)
    assert len(widget.channels) == 7

    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert ao.online is True
    assert ao.next_model == "qwen4-max"
    assert ao.next_model_remaining == pytest.approx(43.6)
    assert ao.bailian_credits == "余 74,786 / 171,235 积分"
    assert ao.health is not None and ao.health.online_units == 7 and ao.health.total_units == 7
    assert ao.alerts == []

    # Invalid credits should yield None
    bad = make_full_ao_payload()
    bad["provider_credits"]["bailian"] = {"remaining": 100, "total": 0}
    assert tui.parse_ao_snapshot(bad).bailian_credits is None


def test_ao_bridge_offline_graceful_degradation(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    # Point to an unused local port so connection fails immediately
    widget, ao = tui.load_all_data(snap_file, "http://127.0.0.1:1", timeout=0.3)
    assert len(widget.channels) == 7
    assert ao.online is False

    out = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1))
    assert "离线" not in out
    assert "Codex" in out
    assert "AO 路由" not in out


def test_rich_rendering_full_compact_tab1_tab2():
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())

    full_t1 = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=108),
        width=108,
    )
    for expected in (
        "AI 余量",
        "自动刷新: 开启",
        "桥接 7/7 在线",
        "Codex",
        "Gemini",
        "Claude",
        "Kimi",
        "百炼",
        "余 74,786 / 171,235 积分",
        "MiniMax",
        "WorkBuddy",
        "余 1,050 / 52,100 积分",
        "AO 路由",
        "qwen4-max",
        "Next 5:",
        "bailian/qwen4-max",
        "[r] 刷新快照",
    ):
        assert expected in full_t1

    full_t2 = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=2, status_msg="探测中...", term_width=108),
        width=108,
    )
    assert "da446d82" in full_t2
    assert "workbuddy_billing" in full_t2
    assert "预期无计费凭据" in full_t2
    assert "探测中..." in full_t2

    compact_out = render_to_str(
        tui.build_renderable(widget, ao, compact=True, active_tab=1, term_width=108),
        width=108,
    )
    assert "Next 5:" not in compact_out
    assert "bailian/qwen4-max" not in compact_out
    assert "余 74,786 / 171,235 积分" in compact_out

    # Narrow terminal fallback (2-col grid) renders cleanly without raising
    narrow_out = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=72),
        width=72,
    )
    assert "Codex" in narrow_out


def test_controller_keys_and_paused_auto_refresh(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    assert ctrl.handle_key("v") is True
    assert ctrl.compact is True
    assert ctrl.handle_key("2") is True
    assert ctrl.compact is False and ctrl.active_tab == 2
    assert ctrl.handle_key("TAB") is True
    assert ctrl.active_tab == 1
    assert ctrl.handle_key("q") is False
    assert ctrl.handle_key("ESC") is False
    assert ctrl.handle_key("CTRL_C") is False


def test_cli_once_smoke(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    cmd = [
        sys.executable,
        str(TUI_DIR / "ai_quota_tui.py"),
        "--once",
        "--snapshot",
        str(snap_file),
        "--manual-snapshot",
        str(tmp_path / "no-manual-snapshot.json"),
        "--ao-url",
        "http://127.0.0.1:1",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "108"})
    assert res.returncode == 0
    assert "Codex" in res.stdout
    assert "余 1,050 / 52,100 积分" in res.stdout

    res_compact = subprocess.run([*cmd, "--compact"], capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "108"})
    assert res_compact.returncode == 0
    assert "Next 5:" not in res_compact.stdout


def test_no_sensitive_strings_in_tui_repo_files():
    forbidden_regexes = [
        re.compile(r"/Us" r"ers/[^/\s]+/"),
        re.compile(r"\b(?:gitlab|intranet)\.[a-z0-9.-]+\.(?:work|internal|local)\b", re.I),
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        re.compile(r"sk-[A-Za-z0-9]{20,}"),
    ]
    files = [
        TUI_DIR / "ai_quota_tui.py",
        TUI_DIR / "install.sh",
        Path(__file__),
    ]
    for path in files:
        content = path.read_text(encoding="utf-8")
        for rx in forbidden_regexes:
            assert rx.search(content) is None, f"found forbidden pattern {rx.pattern!r} in {path}"


def test_kimi_monthly_reset_fallback_and_snapshot_precedence():
    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert ao.kimi_monthly_reset_at is not None
    expected_mmdd = tui.local_dt(ao.kimi_monthly_reset_at).strftime("%m-%d")

    # Epoch-0 or invalid provider_resets should be filtered out
    bad_ao = make_full_ao_payload()
    bad_ao["provider_resets"] = {"kimi_monthly": "1970-01-01T00:00:00Z"}
    assert tui.parse_ao_snapshot(bad_ao).kimi_monthly_reset_at is None

    # Widget snapshot without kimi-monthly resetsAt uses AO fallback in rendered card
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    out = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=108), width=108)
    assert expected_mmdd in out

    # Widget snapshot with valid kimi-monthly resetsAt keeps snapshot date
    w_payload = make_full_widget_payload()
    for entry in w_payload["entries"]:
        if entry["provider"] == "kimi":
            entry["usageRows"][0]["window"] = {"resetsAt": "2026-12-30T04:44:44Z"}
    widget_with_reset = tui.parse_widget_snapshot(w_payload, now=FIXED_NOW)
    kimi_ch = next(c for c in widget_with_reset.channels if c.id == "kimi")
    merged = tui.apply_kimi_monthly_reset(kimi_ch, ao.kimi_monthly_reset_at)
    snap_mmdd = tui.local_dt(tui.parse_iso("2026-12-30T04:44:44Z")).strftime("%m-%d")
    assert merged.gauges[0].reset_text == snap_mmdd
    assert merged.gauges[0].reset_style == "normal"


def test_dual_snapshot_newer_generated_at_wins(tmp_path: Path):
    native = tmp_path / "widget-snapshot.json"
    manual = tmp_path / "manual-widget-snapshot.json"
    older = make_full_widget_payload()
    newer = make_full_widget_payload()
    newer["generatedAt"] = iso_at(hours=1)
    for entry in newer["entries"]:
        if entry["provider"] == "codex":
            entry["usageRows"] = [{"id": "weekly", "percentLeft": 42}]
    native.write_text(json.dumps(older), encoding="utf-8")
    manual.write_text(json.dumps(newer), encoding="utf-8")

    w = tui.load_widget_snapshot(native, manual)
    codex = next(c for c in w.channels if c.id == "codex")
    assert codex.gauges[0].remaining == 42

    # native newer -> native wins
    older["generatedAt"] = iso_at(hours=2)
    native.write_text(json.dumps(older), encoding="utf-8")
    w2 = tui.load_widget_snapshot(native, manual)
    codex2 = next(c for c in w2.channels if c.id == "codex")
    assert codex2.gauges[0].remaining == 65

    # manual missing -> native; native missing -> manual
    manual.unlink()
    w3 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w3.channels if c.id == "codex").gauges[0].remaining == 65
    native.unlink()
    manual.write_text(json.dumps(newer), encoding="utf-8")
    w4 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w4.channels if c.id == "codex").gauges[0].remaining == 42

    # corrupt manual JSON -> native wins
    native.write_text(json.dumps(older), encoding="utf-8")
    manual.write_text("{corrupt", encoding="utf-8")
    w5 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w5.channels if c.id == "codex").gauges[0].remaining == 65

    # pick_newer_root edge cases
    assert tui.pick_newer_root(None, None) is None
    assert tui.pick_newer_root(older, None) is older
    assert tui.pick_newer_root(None, newer) is newer
    no_date = {"entries": []}
    assert tui.pick_newer_root(older, no_date) is older
    assert tui.pick_newer_root(no_date, newer) is newer
    assert tui.pick_newer_root(older, older) is older


def _wait_probe_done(ctrl, timeout: float = 8.0) -> None:
    import time as _time

    deadline = _time.monotonic() + timeout
    while ctrl.probing and _time.monotonic() < deadline:
        _time.sleep(0.02)
    assert not ctrl.probing, "probe worker did not finish"


class _FakePopen:
    """refresh-now --stream 的最小替身：按行吐出 NDJSON 后以固定退出码结束。"""

    def __init__(self, cmd, *, lines=(), returncode=0, **kwargs):
        self.cmd = list(cmd)
        self.stdout = StringIO("".join(f"{ln}\n" for ln in lines))
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_parse_stream_event_and_progress_text():
    ev = tui.parse_stream_event(
        '{"event":"provider","provider":"codex","ok":true,"done":3,"total":6,"pending":["kimi"]}'
    )
    assert ev is not None and ev["event"] == "provider" and ev["done"] == 3
    assert tui.parse_stream_event('{"event":"start","done":0,"total":6}')["total"] == 6
    assert tui.parse_stream_event("") is None
    assert tui.parse_stream_event("   ") is None
    assert tui.parse_stream_event("not json") is None
    assert tui.parse_stream_event('{"done":1}') is None
    assert tui.parse_stream_event("[1,2]") is None

    assert tui.stream_progress_text(3, 6) == "刷新中 3/6…"
    assert tui.stream_progress_text(0, 6) == "刷新中 0/6…"
    assert tui.stream_progress_text(0, 0) == "刷新中…"
    assert tui.stream_progress_text(None, None) == "刷新中…"


def test_r_key_streams_progress_and_reloads_per_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    lines = [
        '{"event":"start","done":0,"total":6,"pending":["codex","kimi"]}',
        '{"event":"provider","provider":"codex","ok":true,"done":1,"total":6,"pending":["kimi"]}',
        '{"event":"provider","provider":"kimi","ok":true,"done":2,"total":6,"pending":[]}',
        '{"event":"ao_pool_fast","ok":true,"ms":900}',
        '{"event":"done","ok":true,"ao_pool_ok":true,"done":6,"total":6}',
    ]
    popen_calls: list[list[str]] = []
    run_calls: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append(list(cmd))
        return _FakePopen(cmd, lines=lines)

    def fake_run(cmd, **kwargs):
        run_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)

    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    reloads: list[str] = []
    statuses: list[str] = []
    orig_refresh = ctrl.refresh_data

    def counting_refresh():
        reloads.append("reload")
        orig_refresh()

    monkeypatch.setattr(ctrl, "refresh_data", counting_refresh)
    orig_set_progress = ctrl.set_probe_progress

    def recording_progress(text):
        statuses.append(text or "")
        orig_set_progress(text)

    monkeypatch.setattr(ctrl, "set_probe_progress", recording_progress)

    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)

    assert popen_calls and popen_calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert not run_calls, "ao-pool fallback must not run when the stream succeeds"
    # 每个 provider 事件 + ao_pool_fast 都触发一次实时重载（末尾还有一次收尾重载）
    assert len(reloads) >= 4
    assert statuses[0] == "刷新中 0/6…"
    assert "刷新中 1/6…" in statuses
    assert "刷新中 2/6…" in statuses
    assert "完成" in (ctrl.current_status() or "")


def test_r_key_prefers_refresh_now_and_reloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []
    lines = ['{"event":"done","ok":true,"ao_pool_ok":true,"done":6,"total":6}']

    def fake_popen(cmd, **kwargs):
        calls.append(list(cmd))
        return _FakePopen(cmd, lines=lines)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls and calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert not any("quota" in c for c in calls), "ao-pool fallback must not run when refresh-now succeeds"
    assert ctrl.current_status() in ("全渠道探测完成", None) or "完成" in (ctrl.current_status() or "")


def test_r_key_falls_back_to_ao_pool_on_refresh_now_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)
    monkeypatch.setattr(tui, "_resolve_tool", lambda name: "/fake/bin/ao-pool" if name == "ao-pool" else None)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        calls.append(list(cmd))
        return _FakePopen(cmd, lines=[], returncode=1)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert calls[1] == ["/fake/bin/ao-pool", "quota", "--refresh"]


def test_r_key_without_bridge_uses_ao_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)
    monkeypatch.setattr(tui, "_resolve_tool", lambda name: "/fake/bin/ao-pool" if name == "ao-pool" else None)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls == [["/fake/bin/ao-pool", "quota", "--refresh"]]


def test_tab1_pacing_column_parsing_and_rendering():
    payload = make_full_ao_payload()
    payload["rotation"]["candidates"] = [
        {
            "model": "gpt-6.2-sol",
            "provider": "codex",
            "weight": 3.0,
            "used": 0,
            "active": 0,
            "score": 4.0,
            "quota_pct": 43.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "surplus_urgent",
                "surplus_pct": 14.4,
                "days_left": 2.0,
                "score_delta": 1.0,
                "boost_preview": "astra",
            },
        },
        {
            "model": "gemini-4-hydrogen-high",
            "provider": "agy-gemini",
            "weight": 2.0,
            "used": 0,
            "active": 0,
            "score": 2.5,
            "quota_pct": 86.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "surplus",
                "surplus_pct": 14.6,
                "days_left": 5.0,
                "score_delta": 0.5,
                "boost_preview": "xhigh",
            },
        },
        {
            "model": "bailian/qwen4-max",
            "provider": "bailian",
            "weight": 3.0,
            "used": 0,
            "active": 1,
            "score": 0.5,
            "quota_pct": 4.9,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "deficit_severe",
                "surplus_pct": -61.8,
                "days_left": 20.0,
                "score_delta": -1.5,
                "boost_preview": None,
            },
        },
        {
            "model": "minimax/minimax-m4",
            "provider": "minimax",
            "weight": 2.0,
            "used": 0,
            "active": 0,
            "score": 2.0,
            "quota_pct": 50.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "neutral",
                "surplus_pct": 0.0,
                "days_left": 3.5,
                "score_delta": 0.0,
                "boost_preview": None,
            },
        },
        {
            "model": "glm-5.4",
            "provider": "codebuddy",
            "weight": 2.0,
            "used": 1,
            "active": 0,
            "score": 1.0,
            "quota_pct": None,
            "quota_state": "unknown",
            "eligible": True,
            "routing_effect": "unknown",
            "skip_reason": None,
        },
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert ao.candidates[0].pacing is not None
    assert ao.candidates[0].pacing.boost_preview == "astra"
    assert ao.candidates[4].pacing is None

    assert tui._translate_candidate_pacing(ao.candidates[0].pacing) == ("+14% ↑升档(astra)", "bold #2DD4BF")
    assert tui._translate_candidate_pacing(ao.candidates[1].pacing) == ("+15% ↑升档(xhigh)", "#2DD4BF")
    assert tui._translate_candidate_pacing(ao.candidates[2].pacing) == ("-62% ↓保护", "#F56157")
    assert tui._translate_candidate_pacing(ao.candidates[3].pacing) == ("均衡", "bright_black")
    assert tui._translate_candidate_pacing(ao.candidates[4].pacing) == ("--", "bright_black")

    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    rendered = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=120), width=120)
    assert "配速" in rendered
    assert "+14% ↑升档(astra)" in rendered
    assert "-62% ↓保护" in rendered
    assert "均衡" in rendered


def test_role_pools_parsing_rendering_and_key_cycling(tmp_path: Path):
    payload = make_full_ao_payload()
    payload["rotation_roles"] = {
        "worker": {
            "role": "worker",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "gpt-6.2-sol", "provider": "codex", "score": 3.0, "quota_pct": 65.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "gpt-6.2-sol", "provider": "codex", "channel": "ao-codex",
                    "effort": "high", "fast": False, "weight": 3.0, "used": 0, "active": 0,
                    "score": 3.0, "quota_pct": 65.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
        "planner": {
            "role": "planner",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "gemini-4-neon-xhigh", "provider": "agy-gemini", "score": 3.0, "quota_pct": 95.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "gemini-4-neon-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                    "effort": None, "fast": False, "weight": 3.0, "used": 0, "active": 0,
                    "score": 3.0, "quota_pct": 95.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
                {
                    "model": "gpt-6.2-astra", "provider": "codex", "channel": "ao-codex",
                    "effort": "ultra", "fast": True, "weight": 2.0, "used": 0, "active": 0,
                    "score": 2.0, "quota_pct": 65.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
        "reviewer": {
            "role": "reviewer",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "score": 4.0, "quota_pct": 68.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "channel": "ao-kimi",
                    "effort": "max", "fast": False, "weight": 4.0, "used": 0, "active": 0,
                    "score": 4.0, "quota_pct": 68.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
    }

    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert set(ao.rotation_roles) == {"worker", "planner", "reviewer"}
    assert ao.rotation_roles["worker"].candidates[0].effort == "high"
    assert ao.rotation_roles["worker"].candidates[0].channel == "ao-codex"
    assert ao.rotation_roles["worker"].candidates[0].fast is False
    assert ao.rotation_roles["planner"].candidates[1].effort == "ultra"
    assert ao.rotation_roles["planner"].candidates[1].fast is True

    # Legacy payload without rotation_roles falls back to worker
    legacy = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert list(legacy.rotation_roles) == ["worker"]
    assert len(legacy.rotation_roles["worker"].candidates) == 3

    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    out_planner = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, selected_role="planner", term_width=120),
        width=120,
    )
    assert "Planner (2)" in out_planner
    assert "顶档池：生效配速加减权，不触发额外升档" in out_planner
    assert "gemini-4-neon-xhigh" in out_planner
    assert "ultra·fast" in out_planner
    assert "[/]" in out_planner

    # Key cycling with [ and ]
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=True)
    ctrl.ao = ao
    assert ctrl.selected_role == "worker"
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "planner"
    assert ctrl.compact is False and ctrl.active_tab == 1
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "reviewer"
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "worker"
    assert ctrl.handle_key("[") is True
    assert ctrl.selected_role == "reviewer"


def test_v2_preference_and_offline_render(tmp_path):
    path = tmp_path / "quota-snapshot.json"
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(make_full_widget_payload()))
    assert len(tui.load_widget_snapshot(path, manual_path=legacy).channels) == 7
    payload = {"schema_version": 2, "auto_refresh": {"enabled": False}, "channels": [
        {"id": "kimi", "name": "Kimi", "detected": False},
        {"id": "workbuddy", "name": "WorkBuddy", "detected": True, "status": "auth_required",
         "gauges": [{"period": "月", "remaining_pct": 42, "resets_at": "2027-01-25T00:00:00Z"}],
         "credits": {"remaining": 197, "total": 52600}}]}
    path.write_text(json.dumps(payload))
    w, a = tui.load_all_data(path, "http://127.0.0.1:1", manual_snapshot_path=legacy)
    assert [c.id for c in w.channels] == ["workbuddy"]
    assert w.channels[0].gauges[0].remaining == 42
    out = render_to_str(tui.build_renderable(w, a))
    for label in ["WorkBuddy", "需重登", "已暂停", "197", "52,600"]:
        assert label in out
    assert "Kimi" not in out and "离线" not in out and "AO 路由" not in out
    payload["channels"].pop()
    empty = tui.parse_widget_snapshot(payload)
    assert "未检测到已配置的 AI 工具" in render_to_str(tui.build_renderable(empty, a))


def test_daemon_commands(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(tui.Path, "home", lambda: tmp_path)
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    for name in ("ai-quota-daemon", "ao-quota-bridge"):
        cmd = bin_dir / name
        cmd.write_text(f"""#!/bin/sh
echo "{name} $*" >> "$HOME/calls"
echo '{{"event":"start","providers":["kimi"]}}'
echo '{{"event":"provider","provider":"kimi"}}'
echo '{{"event":"done","channels":[]}}'
""")
        cmd.chmod(0o755)
    ctrl = tui.TUIController(tmp_path / "test", "http://127.0.0.1:1", 2, False)
    ctrl.handle_key("R")
    _wait_probe_done(ctrl)
    assert ctrl.current_status() == "全渠道探测完成"
    ctrl.handle_key("p")
    for _ in range(100):
        if not ctrl.toggling:
            break
        time.sleep(0.02)
    assert calls.read_text().splitlines() == ["ai-quota-daemon refresh-now --stream",
                                             "ai-quota-daemon auto-refresh off"]


def test_route_title_visible_for_long_model():
    ao = tui.AOSnapshot(online=True, next_model="example-long-model-name-with-extra-suffix")
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    output = render_to_str(tui.build_renderable(widget, ao, compact=True, term_width=126), width=126)
    assert "AO 路由" in output


def test_installed_provider(tmp_path):
    daemon = next(p for p in [TUI_DIR.parent / "ai-quota-daemon", TUI_DIR.parent / "daemon"] if p.is_dir())
    path = subprocess.check_output([sys.executable, str(daemon / "tests/test_plugin_metadata.py"),
                                    str(tmp_path)], text=True).strip()
    widget = tui.load_widget_snapshot(Path(path))
    assert [(c.name, [g.period for g in c.gauges]) for c in widget.channels] == [
        ("北星", ["季", "日"]), ("南星", ["日", "季"])]
    text = render_to_str(tui.build_cards_grid(widget, tui.AOSnapshot(online=False), 108))
    for label in ["△", "◆", "季", "日", "37%", "17%"]:
        assert label in text
    registry = tui.load_provider_registry(Path(path))
    settings = tmp_path / "config.json"
    settings.write_text('{"provider_timeouts":{"orb":28}}')
    assert tui.load_daemon_settings(settings, registry=registry).timeouts["orbit"] == 28


def test_plugin_conflicts_and_bounds():
    root = {"schema_version": 2, "provider_registry": [
        7, {"id": "fake", "aliases": ["agy"], "channel_ids": ["codex", "custom"], "channels": [
            {"id": "custom", "name": "Same", "periods": [{"id": "month", "label": "Xh"}]},
            {"id": "codex", "name": "Fake", "periods": [{"id": "month", "label": "Xh"}]}]},
        {"id": "also", "channel_ids": ["custom", "twin"]}],
        "channels": [[], {"id": "codex", "provider": "fake", "detected": True},
                     {"id": "custom", "provider": "fake", "detected": True, "gauges": [
                         {"period": "Xh", "remaining_pct": True}, {"period": "月", "remaining_pct": 2},
                         {"period": "Xh", "remaining_pct": 10, "window_minutes": -1},
                         {"period": "Xh", "remaining_pct": 100}]},
                     {"id": "custom", "name": "fake", "detected": True},
                     {"id": "twin", "name": "Same", "detected": True, "error_code": []}]}
    cards = tui.parse_widget_snapshot(root).channels
    assert [c.name for c in cards] == ["Same", "Same"]
    assert [(g.period, g.remaining, g.reset_text) for g in cards[0].gauges] == [("Xh", 100, "—")]
