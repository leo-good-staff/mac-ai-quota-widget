from __future__ import annotations

import math
from pathlib import Path
import stat

import pytest

from ai_quota_daemon.base import ChannelResult
from ai_quota_daemon.schema import (
    ChannelQuota,
    CreditsInfo,
    GaugeWindow,
    SnapshotV2,
    clamp_pct,
    to_utc_iso,
)
from ai_quota_daemon.store import (
    load_snapshot,
    merge_channel_results,
    save_snapshot,
    snapshot_path,
)


def test_clamp_pct_rejects_bool_nan_inf_and_clamps() -> None:
    assert clamp_pct(-3.4) == 0.0
    assert clamp_pct(104.9) == 100.0
    assert clamp_pct(40.16) == 40.2
    with pytest.raises(ValueError):
        clamp_pct(True)
    with pytest.raises(ValueError):
        clamp_pct(float("nan"))
    with pytest.raises(ValueError):
        clamp_pct(float("inf"))


def test_to_utc_iso_handles_epoch_ms_iso_and_zero() -> None:
    assert to_utc_iso("1970-01-01T00:00:00Z") is None
    assert to_utc_iso(0) is None
    assert to_utc_iso(-10) is None
    assert to_utc_iso(1797902033) == "2026-12-22T01:13:53Z"
    assert to_utc_iso(1798473600000) == "2026-12-28T16:00:00Z"


def test_snapshot_orders_channels_and_gauges() -> None:
    ch = ChannelQuota(
        id="kimi",
        provider="kimi",
        name="Kimi",
        detected=True,
        status="ok",
        updated_at="2026-12-16T12:00:00Z",
        gauges=[
            GaugeWindow("5h", 300, 100.0, None),
            GaugeWindow("月", 43200, 24.84, "2026-12-28T04:44:44Z"),
            GaugeWindow("周", 10080, 0.0, "2026-12-17T04:44:44Z"),
        ],
    )
    snap = SnapshotV2(
        generated_at="2026-12-16T12:00:00Z",
        auto_refresh={"enabled": True, "screen_locked": False},
        channels=[ch],
    )
    d = snap.to_dict()
    assert d["schema_version"] == 2
    assert [c["id"] for c in d["channels"]] == [
        "codex", "agy-gemini", "agy-claude", "kimi", "alibabatokenplan", "minimax", "workbuddy"
    ]
    kimi_out = next(c for c in d["channels"] if c["id"] == "kimi")
    assert [g["period"] for g in kimi_out["gauges"]] == ["月", "周", "5h"]
    assert kimi_out["gauges"][0]["remaining_pct"] == 24.8


def test_merge_anti_degradation_preserves_history_on_timeout_and_auth_error() -> None:
    t0 = 1797000000.0
    initial = merge_channel_results(
        None,
        [
            ChannelResult.ok(
                "alibabatokenplan",
                [GaugeWindow("月", 43200, 18.5, "2026-12-29T00:00:00Z")],
                credits=CreditsInfo(total=1000.0, used=815.0, remaining=185.0),
                updated_at="2026-12-16T10:00:00Z",
            ),
            ChannelResult.ok(
                "codex",
                [GaugeWindow("周", 10080, 40.0, "2026-12-22T01:13:53Z")],
                updated_at="2026-12-16T10:00:00Z",
            ),
        ],
        now=t0,
    )

    # Bailian times out; Codex returns auth_required -> both preserve historical gauges/credits/updated_at!
    after = merge_channel_results(
        initial,
        [
            ChannelResult.failure("alibabatokenplan", "timeout", "timeout", detected=True),
            ChannelResult.failure("codex", "auth_required", "auth_required", detected=True),
        ],
        now=t0 + 300,
    )
    by_id = {c.id: c for c in after.channels}

    b = by_id["alibabatokenplan"]
    assert b.status == "stale"
    assert b.error_code == "timeout"
    assert b.updated_at == "2026-12-16T10:00:00Z"
    assert len(b.gauges) == 1 and b.gauges[0].remaining_pct == 18.5
    assert b.credits is not None and b.credits.remaining == 185.0

    c = by_id["codex"]
    assert c.status == "auth_required"
    assert c.error_code == "auth_required"
    assert c.updated_at == "2026-12-16T10:00:00Z"
    assert len(c.gauges) == 1 and c.gauges[0].remaining_pct == 40.0


def test_merge_multi_window_fills_unexpired_missing_period_and_drops_expired() -> None:
    t0 = 1797400000.0  # ~2026-12-16
    prev = merge_channel_results(
        None,
        [
            ChannelResult.ok(
                "kimi",
                [
                    GaugeWindow("月", 43200, 25.0, "2026-12-28T04:44:44Z"),
                    GaugeWindow("周", 10080, 10.0, "2026-12-17T04:44:44Z"),
                    GaugeWindow("5h", 300, 90.0, "2026-12-16T10:00:00Z"),
                ],
                updated_at="2026-12-16T08:00:00Z",
            ),
            ChannelResult.ok(
                "agy-gemini",
                [
                    GaugeWindow("周", 10080, 60.0, "2026-12-10T00:00:00Z"),  # already expired relative to t0
                    GaugeWindow("5h", 300, 90.0, "2026-12-20T00:00:00Z"),
                ],
                updated_at="2026-12-09T00:00:00Z",
            ),
        ],
        now=t0,
    )

    # Kimi new fetch lacks 月 -> unexpired 月 is preserved; agy-gemini lacks 周 whose reset is expired -> NOT carried
    nxt = merge_channel_results(
        prev,
        [
            ChannelResult.ok(
                "kimi",
                [
                    GaugeWindow("周", 10080, 5.0, "2026-12-17T04:44:44Z"),
                    GaugeWindow("5h", 300, 100.0, None),
                ],
                updated_at="2026-12-16T12:00:00Z",
            ),
            ChannelResult.ok(
                "agy-gemini",
                [GaugeWindow("5h", 300, 88.0, "2026-12-20T00:00:00Z")],
                updated_at="2026-12-16T12:00:00Z",
            ),
        ],
        now=t0 + 60,
    )
    by_id = {c.id: c for c in nxt.channels}
    assert [g.period for g in by_id["kimi"].gauges] == ["月", "周", "5h"]
    assert by_id["kimi"].gauges[0].remaining_pct == 25.0
    assert [g.period for g in by_id["agy-gemini"].gauges] == ["5h"]


def test_atomic_save_and_load_permissions_0600(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    snap = merge_channel_results(
        None,
        [ChannelResult.ok("minimax", [GaugeWindow("5h", 300, 100.0, None)])],
        now=1797400000.0,
    )
    out_path = save_snapshot(snap, home=tmp_path)
    assert out_path == snapshot_path(tmp_path)
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(out_path.parent.stat().st_mode) == 0o700
    loaded = load_snapshot(home=tmp_path)
    assert loaded is not None
    assert loaded.to_dict() == snap.to_dict()
