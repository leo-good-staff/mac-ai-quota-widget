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


def test_runway_ratio_pacing_badges():
    payload = make_full_ao_payload()
    payload["rotation"]["candidates"] = [
        {
            "model": "codebuddy/worker",
            "provider": "codebuddy",
            "pacing": {
                "state": "neutral",
                "surplus_pct": -43.0,
                "deficit_guard_disabled": True,
                "rho": 0.57,
                "mult": 1.0,
                "burst_mult": 0.8,
            },
        },
        {
            "model": "codex/sol",
            "provider": "codex",
            "pacing": {
                "state": "surplus_urgent",
                "surplus_pct": 10.0,
                "days_left": 1.5,
                "score_delta": 1.5,
                "boost_preview": "astra",
                "rho": 1.65,
                "mult": 1.0,
                "burst_mult": 1.0,
            },
        },
        {
            "model": "kimi-code/k3",
            "provider": "kimi-code",
            "pacing": {
                "state": "surplus",
                "surplus_pct": 12.9,
                "days_left": 2.9,
                "boost_preview": None,
                "rho": 1.33,
                "mult": 1.0,
                "burst_mult": 1.0,
            },
        },
        {
            "model": "codex/boost",
            "provider": "codex",
            "pacing": {
                "state": "surplus",
                "surplus_pct": 14.0,
                "boost_preview": "xhigh",
                "rho": 1.33,
                "mult": 1.0,
            },
        },
        {
            "model": "bailian/qwen4-max",
            "provider": "bailian",
            "pacing": {
                "state": "deficit_severe",
                "surplus_pct": -59.0,
                "rho": 0.41,
                "mult": 0.41,
                "burst_mult": 0.5,
            },
        },
        {
            "model": "codex/deficit",
            "provider": "codex",
            "pacing": {"state": "deficit", "surplus_pct": -43.0, "rho": 0.57, "mult": 0.57},
        },
        {
            "model": "codex/neutral",
            "provider": "codex",
            "pacing": {"state": "neutral", "surplus_pct": 1.0, "rho": 1.01, "mult": 1.0},
        },
        {
            "model": "codex/zero",
            "provider": "codex",
            "pacing": {"state": "deficit_severe", "surplus_pct": -100.0, "rho": 0.0, "mult": 0.25},
        },
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert len(ao.candidates) == 8
    guard_pacing = ao.candidates[0].pacing
    assert guard_pacing is not None
    assert guard_pacing.rho == 0.57 and guard_pacing.mult == 1.0
    assert guard_pacing.burst_mult == 0.8 and guard_pacing.deficit_guard_disabled is True
    assert ao.candidates[7].pacing is not None
    assert ao.candidates[7].pacing.rho is not None and ao.candidates[7].pacing.rho == 0.0

    expected = [
        ("ρ=0.57 免保护", "bright_black"),
        ("ρ=1.65 ↑astra", "bold #2DD4BF"),
        ("ρ=1.33 盈余", "bright_black"),
        ("ρ=1.33 ↑xhigh", "#2DD4BF"),
        ("ρ=0.41 ↓保护", "#F56157"),
        ("ρ=0.57 ↓保护", "#F2A626"),
        ("ρ=1.01 均衡", "bright_black"),
        ("ρ=0.00 ↓保护", "#F56157"),
    ]
    for entry, pair in zip(ao.candidates, expected):
        assert tui._translate_candidate_pacing(entry.pacing) == pair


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


def account_channel(cid, values=(0, 80)):
    accounts = [
        dict(account_key=f"acc_{i}", alias=f"团队{i}", is_default=i == 0, identity_verified=True,
             status="ok", gauges=[dict(period="周", remaining_pct=pct)])
        for i, pct in enumerate(values)
    ]
    return dict(id=cid, name=cid, detected=True, accounts=accounts,
                account_key="acc_0", gauges=accounts[0]["gauges"])


@pytest.fixture
def account_view(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / "config"))
    snapshot = tmp_path / "quota-snapshot.json"

    def create(*channels):
        snapshot.write_text(json.dumps(dict(schema_version=2, channels=channels)))
        return tui.TUIController(snapshot, "http://127.0.0.1:1", 2, False)
    return create, tmp_path / "config/view-selection/local"


def test_shared_channel_views(account_view):
    create, views = account_view
    codex = account_channel("codex")
    codex["accounts"][1]["credits"] = {"remaining": 0, "total": 452}
    c = create(codex, account_channel("agy-gemini", (31, 62)), account_channel("agy-claude", (70, 4)))
    assert not views.exists()
    assert "[a] 账号" in render_to_str(c.snapshot_renderable(80), 80)
    for key in ("a", "DOWN", "\r", "a", "]", "DOWN", "\r"):
        assert c.handle_key(key)
    assert [ch.gauges[0].remaining for ch in c.widget.channels] == [80, 62, 70]
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "团队1" in out and "452" in out
    assert {p.name for p in views.iterdir()} == {"codex.json", "agy-gemini.json"}
    assert views.stat().st_mode & 0o777 == 0o700
    assert views.parent.stat().st_mode & 0o777 == 0o700
    path = views / "codex.json"
    assert path.stat().st_mode & 0o777 == 0o600
    doc = json.loads(path.read_text())
    assert datetime.fromisoformat(doc.pop("updated_at")).utcoffset() == timedelta(0)
    assert doc == {"version": 1, "account_key": "acc_1"}
    path.write_text(json.dumps(dict(version=1, account_key="acc_0", updated_at=iso_at())))
    c.refresh_data()
    assert [ch.gauges[0].remaining for ch in c.widget.channels] == [0, 62, 70]
    assert not (views.parent.parent / "daemon-config.json").exists()


def test_selected_refresh_is_targeted_and_does_not_switch(account_view, tmp_path):
    create, views = account_view
    channel = account_channel("agy-claude", (70, 0))
    c = create(channel)
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text("""#!/bin/sh
echo "$*" >> "$HOME/calls"
cat "$HOME/response"
""")
    tool.chmod(0o700)
    channel["accounts"][1].update(gauges=[], status="error", error_code="auth_blocked")
    response = tmp_path / "response"
    response.write_text(json.dumps(dict(schema_version=2, channels=[channel])))
    for key in ("a", "DOWN", "r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert (tmp_path / "calls").read_text().splitlines() == [
        "refresh-now --provider agy-claude --account acc_1 --json"]
    assert "认证异常" in render_to_str(c.snapshot_renderable(80), 80)
    assert not views.exists()
    assert c.widget.channels[0].gauges[0].remaining == 70
    response.write_text("not-json")
    c.handle_key("r")
    _wait_probe_done(c)
    assert "失败" in render_to_str(c.snapshot_renderable(80), 80)
    assert len((tmp_path / "calls").read_text().splitlines()) == 2


def test_missing_corrupt_single_and_many_accounts(account_view):
    create, views = account_view
    single = account_channel("codex", [50])
    c = create(single)
    c.handle_key("a")
    assert "账号" not in render_to_str(c.snapshot_renderable(80), 80)
    assert not views.exists()
    large = account_channel("codex", list(range(61)))
    large["accounts"][60].update(alias="name" + "@example.test", org_name="a" * 24,
                                 external_ref="private-value", gauges=[], error_code="limits_missing")
    c = create(large)
    for key in ("a", "UP"):
        c.handle_key(key)
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "acc_60" in out and "余量未知" in out
    assert all(secret not in out for secret in ("@", "a" * 16, "private-value"))
    c.handle_key("\r")
    assert not c.widget.channels[0].gauges
    c = create(account_channel("codex"))
    assert "所选账号已移除" in render_to_str(c.snapshot_renderable(80), 80)
    assert not c.widget.channels[0].gauges
    assert create(single).widget.channels[0].gauges[0].remaining == 50
    path = views / "codex.json"
    for bad in ("{", "[]", '{"version":1,"account_key":"acc_1","updated_at":"bad"}'):
        path.write_text(bad)
        c = create(account_channel("codex"))
        assert not c.widget.channels[0].gauges and not c.widget.channels[0].credits_text
        assert path.read_text() == bad


def test_ambiguous_accounts_never_show_another_reading(account_view):
    create, views = account_view
    channel = account_channel("codex")
    for row in channel["accounts"]:
        row["alias"] = "同名"
        row["org_name"] = "团队"
    c = create(channel)
    for key in ("a", "DOWN", "\r"):
        c.handle_key(key)
    assert "acc_1" in render_to_str(c.snapshot_renderable(80), 80)
    channel["accounts"].append(dict(channel["accounts"][1], gauges=channel["gauges"]))
    c = create(channel)
    assert not c.widget.channels[0].gauges
    assert "异常" in render_to_str(c.snapshot_renderable(80), 80)


def test_narrow_account_footer_and_default_root(account_view, tmp_path, monkeypatch):
    create, _ = account_view
    monkeypatch.delenv("AI_QUOTA_HOME")
    c = create(account_channel("codex"))
    assert "[q] 退出" in render_to_str(c.snapshot_renderable(80), 80).splitlines()[-1]
    for key in ("a", "j", "\r"):
        c.handle_key(key)
    path = tmp_path / ".config/ai-quota-hud/view-selection/local/codex.json"
    assert json.loads(path.read_text())["account_key"] == "acc_1"
    path.unlink()
    c.refresh_data()
    assert c.widget.channels[0].gauges[0].remaining == 0


@pytest.mark.parametrize("count,remaining", [(2, [0]), (3, [0, 2]), (2, [])])
def test_refresh_keeps_removed_rows_out_of_view(account_view, tmp_path, count, remaining):
    create, views = account_view
    channel = account_channel("codex", (75, 18, 42)[:count])
    other = account_channel("agy-gemini", (63, 90))
    c = create(channel, other)
    for key in ("a", "DOWN", "\r", "a"):
        c.handle_key(key)
    path = views / "codex.json"
    saved = path.read_bytes(), path.stat().st_ino
    assert c.widget.channels[0].selected_key == "acc_1"
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\n')
    tool.chmod(0o700)

    for i, row in enumerate(channel["accounts"]):
        if i not in remaining:
            row.update(status="unknown", error_code="account_missing", identity_verified=False,
                       is_default=False, gauges=[], credits=None)
    c.snapshot_path.write_text(json.dumps(dict(schema_version=2, channels=[channel, other])))
    c.refresh_data()
    card, sibling = c.widget.channels
    assert [row.key for row in card.accounts] == [f"acc_{i}" for i in remaining]
    assert sibling.selected_key == "acc_0" and sibling.gauges[0].remaining == 63
    panel = render_to_str(c.snapshot_renderable(80), 80)
    assert "acc_1" not in panel and "团队1" not in panel
    assert f"{len(remaining)} 项" in panel and "0/" not in panel
    for key in ("r", "\r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert not (tmp_path / "calls").exists()
    c.handle_key("ESC")
    out = render_to_str(c.snapshot_renderable(80), 80)
    if len(remaining) == 1:
        assert card.selected_key == "acc_0" and card.gauges[0].remaining == 75 and "75%" in out
    else:
        assert not card.selected_key and not card.gauges and not card.credits_text
        assert "所选账号已移除" in out and "75%" not in out and "18%" not in out
        c.handle_key("a")
        for key in ("UP", "DOWN", "DOWN", "UP"):
            c.handle_key(key)
            panel = render_to_str(c.snapshot_renderable(80), 80)
            assert "acc_1" not in panel
            if remaining:
                assert "acc_0" in panel and "acc_2" in panel
                assert "1/2" in panel or "2/2" in panel
            else:
                assert "acc_0" not in panel and "acc_2" not in panel
    assert (path.read_bytes(), path.stat().st_ino) == saved
    assert list(views.iterdir()) == [path]


def test_targeted_refresh_observes_removed_status(account_view, tmp_path):
    create, views = account_view
    channel = account_channel("codex", (75, 18, 42))
    c = create(channel)
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\ncat "$HOME/response"\n')
    tool.chmod(0o700)
    channel["accounts"][1].update(status="account_missing")
    (tmp_path / "response").write_text(json.dumps(dict(schema_version=2, channels=[channel])))
    for key in ("a", "DOWN", "\r", "a", "r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert not c.widget.channels[0].selected_key
    assert "所选账号已移除" in render_to_str(c.snapshot_renderable(80), 80)
    c.handle_key("r")
    _wait_probe_done(c)
    assert (tmp_path / "calls").read_text().splitlines() == [
        "refresh-now --provider codex --account acc_1 --json"]
    assert json.loads((views / "codex.json").read_text())["account_key"] == "acc_1"


def test_removed_duplicate_does_not_mask_ambiguous_key_or_drop_errors(account_view):
    create, _ = account_view
    channel = account_channel("codex", (75, 18, 42))
    a, b, c = channel["accounts"]
    channel["accounts"].insert(0, dict(a, status="unknown", error_code="account_missing"))
    b.update(status="timeout", error_code="timeout", gauges=[])
    c.update(status="auth_required", error_code="auth_blocked", gauges=[])
    card = create(channel).widget.channels[0]
    assert "异常" in card.account_label and not card.selected_key
    assert [(row.key, row.badge) for row in card.accounts] == [
        ("acc_1", "刷新超时"), ("acc_2", "认证异常")]


def test_legacy_single_with_historical_view_keeps_top_level_reading(account_view):
    create, views = account_view
    c = create(account_channel("codex"))
    for key in ("a", "DOWN", "ENTER"):
        c.handle_key(key)
    path = views / "codex.json"
    saved = path.read_bytes(), path.stat().st_ino
    single = dict(id="codex", name="Codex", provider="codex", detected=True, status="ok",
                  error_code=None, updated_at=iso_at(), gauges=[dict(period="周", remaining_pct=75)],
                  credits=dict(remaining=0, total=452))
    c.snapshot_path.write_text(json.dumps(dict(schema_version=2, channels=[single])))
    c.refresh_data()
    card = c.widget.channels[0]
    assert not card.selected_key and not card.account_label and not card.accounts
    assert [g.remaining for g in card.gauges] == [75] and "452" in card.credits_text
    c.handle_key("a")
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "75%" in out and "账号" not in out and c.account_panel is None
    assert (path.read_bytes(), path.stat().st_ino) == saved
    assert create(account_channel("codex")).widget.channels[0].selected_key == "acc_1"


@pytest.mark.parametrize("fields", [
    {"accounts": []}, {"accounts": None}, {"account_key": "acc_other"},
    {"account_fp8": "12345678"}, {"error_code": "account_missing"}, {"status": "account_missing"},
    {"accounts_error": "source_missing"},
    {"accounts": [{"account_key": "acc_0"}], "accounts_error": "source_missing"},
    {"accounts": [{"account_key": "acc_0"}, {"account_key": "acc_1"}, {"account_key": "acc_1"}]},
])
def test_bad_directory_or_ambiguous_identity_never_falls_back(account_view, fields):
    create, views = account_view
    views.mkdir(parents=True)
    path = views / "codex.json"
    channel = dict(id="codex", detected=True, gauges=[dict(period="周", remaining_pct=75)],
                   credits=dict(remaining=7, total=452), **fields)
    for row in channel.get("accounts") or []:
        row.update(gauges=[dict(period="周", remaining_pct=24)], credits=channel["credits"])
    doc = json.dumps(dict(version=1, account_key="acc_0", updated_at=iso_at()))
    path.write_text(doc)
    card = create(channel).widget.channels[0]
    assert not card.gauges and not card.credits_text and not card.selected_key
    assert path.read_text() == doc


@pytest.mark.parametrize("legacy", [True, False])
def test_corrupt_view_cannot_auto_select_only_member(account_view, legacy):
    create, views = account_view
    views.mkdir(parents=True)
    path = views / "codex.json"
    path.write_text("{")
    channel = account_channel("codex", [75])
    if legacy:
        channel.pop("accounts")
        channel.pop("account_key")
    card = create(channel).widget.channels[0]
    assert not card.selected_key and not card.gauges and card.account_label == "选择文件损坏"
    assert path.read_text() == "{"


def _make_claim(suffix: str = "11111111") -> str:
    return f"v1:{suffix}-22222222-33333333-44444444"


def test_view_selection_separation_upgrade_rollback_reupgrade(account_view, tmp_path):
    create, local_views = account_view
    legacy_views = local_views.parent
    legacy_views.mkdir(parents=True, mode=0o700)
    legacy_codex = legacy_views / "codex.json"
    legacy_doc = json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()})
    legacy_codex.write_text(legacy_doc, encoding="utf-8")
    legacy_codex.chmod(0o600)
    legacy_saved = (legacy_codex.read_bytes(), legacy_codex.stat().st_ino)

    # Independent multi-account mode does not inherit legacy view-selection/codex.json; default acc_0 wins initially.
    channel = account_channel("codex", (10, 50, 90))
    ctrl = create(channel)
    assert ctrl.widget.channels[0].selected_key == "acc_0"
    assert not local_views.exists()

    # Switching to acc_2 writes only view-selection/local/codex.json (0600).
    for key in ("a", "DOWN", "DOWN", "\r"):
        assert ctrl.handle_key(key)
    assert ctrl.widget.channels[0].selected_key == "acc_2"
    assert ctrl.widget.channels[0].gauges[0].remaining == 90

    local_codex = local_views / "codex.json"
    assert local_codex.stat().st_mode & 0o777 == 0o600
    assert local_views.stat().st_mode & 0o777 == 0o700
    local_doc = json.loads(local_codex.read_text(encoding="utf-8"))
    assert datetime.fromisoformat(local_doc.pop("updated_at")).utcoffset() == timedelta(0)
    assert local_doc == {"version": 1, "account_key": "acc_2"}

    # Legacy file untouched byte-for-byte and same inode (legacy rollback reads acc_1 cleanly).
    assert (legacy_codex.read_bytes(), legacy_codex.stat().st_ino) == legacy_saved
    rolled_back = json.loads(legacy_codex.read_text(encoding="utf-8"))
    assert rolled_back["account_key"] == "acc_1"

    # Re-upgrade to independent multi-account mode restores acc_2 losslessly.
    reupgraded = create(channel)
    assert reupgraded.widget.channels[0].selected_key == "acc_2"
    assert reupgraded.widget.channels[0].gauges[0].remaining == 90

    # No side-effect writes to global/AO/Codex files.
    for forbidden in (
        tmp_path / ".ao",
        tmp_path / ".codex" / "auth.json",
        tmp_path / "MODEL-POOLS.json",
        local_views.parent.parent / "daemon-config.json",
    ):
        assert not forbidden.exists()


def test_agy_anonymous_dual_bucket_unshadowed_by_legacy_views(account_view, tmp_path):
    create, local_views = account_view
    legacy_views = local_views.parent
    legacy_views.mkdir(parents=True, mode=0o700)
    legacy_gemini = legacy_views / "agy-gemini.json"
    legacy_claude = legacy_views / "agy-claude.json"
    legacy_gemini.write_text(json.dumps({"version": 1, "account_key": "acc_9", "updated_at": iso_at()}), encoding="utf-8")
    legacy_claude.write_text("{corrupt-legacy-json", encoding="utf-8")
    gemini_saved = (legacy_gemini.read_bytes(), legacy_gemini.stat().st_ino)
    claude_saved = (legacy_claude.read_bytes(), legacy_claude.stat().st_ino)

    legacy_reg_dir = local_views.parent.parent / "accounts" / "antigravity"
    legacy_reg_dir.mkdir(parents=True, mode=0o700)
    legacy_reg = legacy_reg_dir / "registry.json"
    legacy_reg.write_text(json.dumps({"version": 1, "members": []}), encoding="utf-8")
    reg_saved = (legacy_reg.read_bytes(), legacy_reg.stat().st_ino)

    payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "antigravity",
                "display_name": "Antigravity",
                "channel_ids": ["agy-gemini", "agy-claude"],
                "default_lane": "slow",
                "default_timeout": 45,
                "default_retries": 1,
                "detected": True,
                "quota_scope": "single_only",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": False,
                "exec_scope": "inspect_only",
                "runtime_lock_basis": "none",
                "runtime_lock_verified": False,
                "exec_verified": False,
            }
        ],
        "channels": [
            {
                "id": "agy-gemini",
                "provider": "antigravity",
                "name": "Gemini",
                "detected": True,
                "status": "ok",
                "error_code": None,
                "updated_at": iso_at(),
                "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 81}],
            },
            {
                "id": "agy-claude",
                "provider": "antigravity",
                "name": "Claude",
                "detected": True,
                "status": "ok",
                "error_code": None,
                "updated_at": iso_at(),
                "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 34}],
            },
        ],
    }
    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(payload), encoding="utf-8")
    ctrl = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)

    gem, cla = ctrl.widget.channels
    for ch, expected_pct in ((gem, 81), (cla, 34)):
        assert ch.account_mode == "anonymous_single"
        assert ch.identity_verified is False
        assert ch.claim_digest is None
        assert ch.selected_key == ""
        assert ch.account_label == ""
        assert ch.accounts == ()
        assert ch.quota_scope == "single_only"
        assert ch.manage_mode == "local_registry"
        assert ch.isolation_verified is False
        assert ch.supports_add_remove is False
        assert ch.badge is None
        assert [(g.period, g.remaining) for g in ch.gauges] == [("周", expected_pct)]

    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "81%" in out and "34%" in out
    assert "当前单号（匿名/未证多号）" in out
    assert "选择文件损坏" not in out
    assert "隔离未证" not in out
    assert "5h" not in out

    # Legacy files remain intact.
    assert (legacy_gemini.read_bytes(), legacy_gemini.stat().st_ino) == gemini_saved
    assert (legacy_claude.read_bytes(), legacy_claude.stat().st_ino) == claude_saved
    assert (legacy_reg.read_bytes(), legacy_reg.stat().st_ino) == reg_saved
    assert not local_views.exists()


def test_provider_registry_claim_digest_modes_and_isolation_badge(account_view, tmp_path):
    create, _ = account_view
    valid_digest = _make_claim("abcdef12")
    payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": True,
                "supports_add_remove": True,
                "exec_scope": "inspect_only",
                "runtime_lock_basis": "none",
                "runtime_lock_verified": False,
                "exec_verified": False,
            },
            {
                "id": "antigravity",
                "display_name": "Antigravity",
                "channel_ids": ["agy-gemini", "agy-claude"],
                "default_lane": "slow",
                "default_timeout": 45,
                "default_retries": 1,
                "detected": True,
                "quota_scope": "single_only",
                "manage_mode": "ao_desktop_managed",
                "isolation_verified": True,
                "supports_add_remove": True,
            },
            {
                "id": "kimi",
                "display_name": "Kimi",
                "channel_ids": ["kimi"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
            },
        ],
        "channels": [
            {
                "id": "codex",
                "provider": "codex",
                "name": "Codex",
                "detected": True,
                "status": "ok",
                "account_key": "acc_0",
                "gauges": [{"period": "周", "remaining_pct": 72}],
                "accounts": [
                    {
                        "account_key": "acc_0",
                        "alias": "同名",
                        "org_name": "团队",
                        "is_default": True,
                        "identity_verified": True,
                        "claim_digest": valid_digest,
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 72}],
                    },
                    {
                        "account_key": "acc_1",
                        "alias": "同名",
                        "org_name": "团队",
                        "is_default": False,
                        "identity_verified": False,
                        "claim_digest": valid_digest,
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 40}],
                        "credits": {"remaining": 135, "total": 452},
                    },
                    {
                        "account_key": "acc_2",
                        "alias": "坏摘要",
                        "is_default": False,
                        "identity_verified": True,
                        "claim_digest": "v1:0123456789abcdef0123456789abcdef",
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 20}],
                    },
                ],
            },
            {
                "id": "kimi",
                "provider": "kimi",
                "name": "Kimi",
                "detected": True,
                "status": "ok",
                "gauges": [{"period": "月", "remaining_pct": 55}],
            },
        ],
    }

    parsed_reg = {m.id: m for m in tui.parse_provider_registry(payload)}
    assert parsed_reg["codex"].quota_scope == "multi_isolated"
    assert parsed_reg["codex"].manage_mode == "local_registry"
    assert parsed_reg["codex"].isolation_verified is True
    assert parsed_reg["codex"].supports_add_remove is True

    # Untrusted ao_desktop_managed rejected and single_only clamps isolation/add_remove to False.
    assert parsed_reg["antigravity"].manage_mode != "ao_desktop_managed"
    assert parsed_reg["antigravity"].quota_scope == "single_only"
    assert parsed_reg["antigravity"].isolation_verified is False
    assert parsed_reg["antigravity"].supports_add_remove is False

    # Legacy entry without new fields stays backward compatible.
    assert parsed_reg["kimi"].quota_scope == "single_only"
    assert parsed_reg["kimi"].manage_mode == "local_registry"
    assert parsed_reg["kimi"].isolation_verified is False
    assert parsed_reg["kimi"].supports_add_remove is False

    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(payload), encoding="utf-8")
    ctrl = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    codex, kimi = ctrl.widget.channels

    assert codex.account_mode == "verified_multi"
    assert codex.identity_verified is True
    assert codex.claim_digest == valid_digest
    assert codex.accounts[0].claim_digest == valid_digest
    assert codex.accounts[1].claim_digest is None
    assert codex.accounts[1].gauges == []
    assert codex.accounts[1].credits is None
    assert codex.accounts[1].badge == "未证"
    assert codex.accounts[2].claim_digest is None
    assert kimi.account_mode == "anonymous_single"

    # Switching to unverified acc_1 must fail-closed on both dashboard card and AccountPanel.
    for key in ("a", "DOWN", "\r"):
        assert ctrl.handle_key(key)
    unver = ctrl.widget.channels[0]
    assert unver.selected_key == "acc_1"
    assert unver.account_mode == "unverified_multi"
    assert unver.identity_verified is False
    assert unver.claim_digest is None
    assert unver.gauges == []
    assert unver.credits_text is None
    assert unver.badge == "未证"
    unver_card = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "未证" in unver_card and "40%" not in unver_card and "452" not in unver_card
    ctrl.handle_key("a")
    unver_panel = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "未证" in unver_panel and "40%" not in unver_panel and "452" not in unver_panel
    ctrl.handle_key("ESC")
    # Reset local preference back to acc_0 for subsequent assertions.
    for key in ("a", "UP", "\r"):
        assert ctrl.handle_key(key)

    # Long ambiguous label still renders 逐号已证 without truncating it away at width 108.
    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "逐号已证" in out
    assert "当前单号（匿名/未证多号）" in out
    assert "acc_0" in out

    # Single verified registered account also displays 逐号已证 (not anonymous_single).
    single_verified = account_channel("codex", [64])
    single_verified["accounts"][0]["claim_digest"] = valid_digest
    c_single = create(single_verified)
    assert c_single.widget.channels[0].account_mode == "verified_multi"
    assert c_single.widget.channels[0].claim_digest == valid_digest
    assert "逐号已证" in render_to_str(c_single.snapshot_renderable(108), width=108)

    # Channel-level accounts_error=isolation_unverified fails closed with badge.
    iso_ch = account_channel("codex", (75, 40))
    iso_ch["accounts_error"] = "isolation_unverified"
    for row in iso_ch["accounts"]:
        row.update(identity_verified=False, error_code="isolation_unverified", gauges=[])
    c_iso = create(iso_ch)
    card_iso = c_iso.widget.channels[0]
    assert card_iso.badge == "隔离未证"
    assert card_iso.gauges == []
    assert card_iso.identity_verified is False
    assert card_iso.account_mode == "unverified_multi"
    assert "隔离未证" in render_to_str(c_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in render_to_str(c_iso.snapshot_renderable(108), width=108)

    # Row-level isolation_unverified strips stale gauges/credits fail-closed and shows badge.
    row_iso = account_channel("codex", (75, 40))
    row_iso["accounts"][0].update(
        error_code="isolation_unverified",
        identity_verified=True,
        claim_digest=valid_digest,
        credits={"remaining": 50, "total": 100},
    )
    c_row_iso = create(row_iso)
    card_row_iso = c_row_iso.widget.channels[0]
    assert card_row_iso.badge == "隔离未证"
    assert card_row_iso.gauges == []
    assert card_row_iso.credits_text is None
    assert card_row_iso.identity_verified is False
    assert card_row_iso.claim_digest is None
    assert card_row_iso.account_mode == "unverified_multi"
    assert "隔离未证" in render_to_str(c_row_iso.snapshot_renderable(108), width=108)

    # Registry-level multi_isolated + isolation_verified=False marks unverified_multi with badge.
    reg_iso_payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": True,
            }
        ],
        "channels": [account_channel("codex", (75, 40))],
    }
    snap.write_text(json.dumps(reg_iso_payload), encoding="utf-8")
    c_reg_iso = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    card_reg_iso = c_reg_iso.widget.channels[0]
    assert card_reg_iso.badge == "隔离未证"
    assert card_reg_iso.account_mode == "unverified_multi"
    assert card_reg_iso.identity_verified is False
    assert card_reg_iso.claim_digest is None
    assert "隔离未证" in render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    c_reg_iso.handle_key("a")
    panel_out = render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    assert "隔离未证" in panel_out and "逐号已证" not in panel_out and "75%" not in panel_out


def test_isolation_failure_scope_row_vs_channel_and_provider(account_view, tmp_path):
    create, local_views = account_view

    # Direction 1: Only row acc_0 has isolation_unverified; healthy verified acc_1 must NOT be masked.
    row_only = account_channel("codex", (12, 36, 79))
    row_only["accounts"][0].update(
        error_code="isolation_unverified",
        identity_verified=False,
        credits={"remaining": 50, "total": 100},
    )
    row_only["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    c_row = create(row_only)
    card_row = c_row.widget.channels[0]
    assert card_row.channel_isolation_unverified is False
    assert card_row.badge == "隔离未证" and card_row.gauges == [] and card_row.credits_text is None
    c_row.handle_key("a")
    panel_row = render_to_str(c_row.snapshot_renderable(108), width=108)
    lines_row = panel_row.splitlines()
    line_0 = next(ln for ln in lines_row if "acc_0" in ln)
    line_1 = next(ln for ln in lines_row if "acc_1" in ln)
    line_2 = next(ln for ln in lines_row if "acc_2" in ln)
    assert "隔离未证" in line_0 and "12%" not in line_0 and "100" not in line_0
    assert "逐号已证" in line_1 and "36%" in line_1 and "452" in line_1
    assert "逐号已证" in line_2 and "79%" in line_2
    # Switching directly to healthy acc_1 restores its reading cleanly.
    for key in ("DOWN", "\r"):
        assert c_row.handle_key(key)
    assert c_row.widget.channels[0].selected_key == "acc_1"
    assert c_row.widget.channels[0].account_mode == "verified_multi"
    assert [g.remaining for g in c_row.widget.channels[0].gauges] == [36]

    # Direction 2a: Provider-level isolation_verified=False with selected acc_0 auth_blocked
    # must NOT let sibling acc_1/acc_2 display 逐号已证 or leak stale quota/credits.
    (local_views / "codex.json").unlink()
    prov_ch = account_channel("codex", (12, 36, 79))
    prov_ch["accounts"][0].update(status="error", error_code="auth_blocked", identity_verified=False, gauges=[])
    prov_ch["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    prov_payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": True,
            }
        ],
        "channels": [prov_ch],
    }
    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(prov_payload), encoding="utf-8")
    c_prov = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    card_prov = c_prov.widget.channels[0]
    assert card_prov.selected_key == "acc_0"
    assert card_prov.channel_isolation_unverified is True
    assert card_prov.badge == "认证异常"
    assert card_prov.gauges == [] and card_prov.credits_text is None
    assert card_prov.account_mode == "unverified_multi" and card_prov.identity_verified is False
    c_prov.handle_key("a")
    panel_prov = render_to_str(c_prov.snapshot_renderable(108), width=108)
    assert "逐号已证" not in panel_prov
    assert "36%" not in panel_prov and "79%" not in panel_prov and "452" not in panel_prov
    p_lines = panel_prov.splitlines()
    assert "认证异常" in next(ln for ln in p_lines if "acc_0" in ln)
    assert "隔离未证" in next(ln for ln in p_lines if "acc_1" in ln)
    assert "隔离未证" in next(ln for ln in p_lines if "acc_2" in ln)

    # Direction 2b: Channel accounts_error=isolation_unverified with selected acc_0 auth_blocked
    # also blocks every row from showing 逐号已证 or stale quota/credits.
    ch_iso = account_channel("codex", (12, 36, 79))
    ch_iso["accounts_error"] = "isolation_unverified"
    ch_iso["accounts"][0].update(status="error", error_code="auth_blocked", identity_verified=False, gauges=[])
    ch_iso["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    c_ch_iso = create(ch_iso)
    card_ch_iso = c_ch_iso.widget.channels[0]
    assert card_ch_iso.channel_isolation_unverified is True
    assert card_ch_iso.gauges == [] and card_ch_iso.credits_text is None
    c_ch_iso.handle_key("a")
    panel_ch_iso = render_to_str(c_ch_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in panel_ch_iso
    assert "36%" not in panel_ch_iso and "79%" not in panel_ch_iso and "452" not in panel_ch_iso
    c_lines = panel_ch_iso.splitlines()
    assert "认证异常" in next(ln for ln in c_lines if "acc_0" in ln)
    assert "隔离未证" in next(ln for ln in c_lines if "acc_1" in ln)
    assert "隔离未证" in next(ln for ln in c_lines if "acc_2" in ln)


def test_removed_selection_in_local_store_and_zero_ao_account_copy(account_view):
    create, local_views = account_view
    local_views.mkdir(parents=True, mode=0o700)
    local_file = local_views / "codex.json"
    local_file.write_text(json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()}), encoding="utf-8")

    # Legacy file pointing to acc_0 must NOT hijack or silently switch removed acc_1.
    legacy_file = local_views.parent / "codex.json"
    legacy_file.write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    legacy_saved = legacy_file.read_bytes()

    channel = account_channel("codex", (75, 18, 42))
    channel["accounts"][1].update(status="unknown", error_code="account_missing", identity_verified=False, gauges=[])
    ctrl = create(channel)
    card = ctrl.widget.channels[0]
    assert card.account_label == "所选账号已移除"
    assert card.selected_key == ""
    assert card.gauges == []
    assert card.credits_text is None
    assert "所选账号已移除" in render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert legacy_file.read_bytes() == legacy_saved

    # Verify zero AO-managed account hard-binding wording or API refs in TUI source.
    src = (TUI_DIR / "ai_quota_tui.py").read_text(encoding="utf-8")
    for forbidden in (
        "ao_desktop_managed",
        "ao_managed",
        "由 Orchestrator",
        "桌面托管",
        "桌面端管理",
        "find_ao_api_base",
        "AO_API_BASE",
        "/api/v1/agents/",
    ):
        assert forbidden not in src, f"unexpected AO coupling text {forbidden!r} in ai_quota_tui.py"
