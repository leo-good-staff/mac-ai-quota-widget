"""Exercise daemon reads through the routing API with isolated local state."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

NOW = 1800000000
CHANNELS = {
    "codex": "codex", "agy-gemini": "agy-gemini", "agy-claude": "agy-claude",
    "kimi": "kimi-code", "alibabatokenplan": "bailian",
    "minimax": "minimax", "workbuddy": "codebuddy",
}


@pytest.fixture
def daemon(pool, iso_home, monkeypatch):
    path = iso_home / "isolated.json"
    monkeypatch.setenv("AI_QUOTA_SNAPSHOT_FILE", str(path))
    monkeypatch.setattr(pool.time, "time", lambda: NOW)
    monkeypatch.setattr(pool, "_read_current", lambda: ({}, None, {}))
    fast, agy = Mock(), Mock()
    monkeypatch.setattr(pool, "_observe_and_commit", fast)
    monkeypatch.setattr(pool, "_observe_and_commit_agy", agy)
    rows = [
        {"id": key, "status": "ok", "updated_at": NOW - 10,
         "gauges": [{"period": "周", "remaining_pct": index, "resets_at": NOW + 500}]}
        for index, key in enumerate(CHANNELS)
    ]
    rows[3]["gauges"].extend([
        {"period": "月", "remaining_pct": 22, "resets_at": NOW + 600},
        {"period": "5h", "remaining_pct": 1.2, "resets_at": NOW + 100},
    ])
    for index in (4, 6):
        rows[index]["gauges"][0]["period"] = "月"
        rows[index]["credits"] = {"total": 1000, "remaining": index * 10, "used": 1000 - index * 10}
    root = {"schema_version": 2, "generated_at": NOW, "channels": rows}
    path.write_text(json.dumps(root))
    return path, root, fast, agy


def test_all_channels_without_probes_or_cache_writes(pool, daemon):
    path, root, fast, agy = daemon
    views = pool.load_quotas(refresh_agy=True)
    fast.assert_not_called()
    agy.assert_not_called()
    assert set(views) == set(CHANNELS.values())
    schema = json.loads((Path(__file__).parent / "fixtures/quota/public_view_schema.json").read_text())
    for i, provider in enumerate(CHANNELS.values()):
        row = views[provider]
        assert row.keys() <= schema["properties"].keys()
        assert row["source"] in schema["properties"]["source"]["enum"]
        assert row["effective_source"] in schema["properties"]["effective_source"]["enum"]
        assert row["remaining_pct"] == (1.2 if i == 3 else i)
        assert row["display_pct"] == row["remaining_pct"]
        assert row["cycle_remaining_pct"] == i
        assert row["cycle_reset_at"] == NOW + 500
        assert row["fetched_at"] == NOW - 10
        if i in (4, 6):
            assert row["credits_remaining"] == i * 10
            assert row["credits_total"] == 1000
            assert row["cycle_period"] == "monthly"
    assert views["kimi-code"]["monthly_remaining_pct"] == 22
    assert views["kimi-code"]["monthly_reset_at"] == NOW + 600
    assert views["kimi-code"]["reset_local"] == pool._format_reset_local(NOW + 100)
    assert not pool._read_v2_cache()["providers"]
    assert pool.load_quotas(cache_only=True)["codex"]["remaining_pct"] == 0
    pool.load_quotas(force_refresh=True, providers=["codex"])
    fast.assert_called_once()


@pytest.mark.parametrize("bad", [True, -1, 101, None, "2", float("nan"), float("inf")])
def test_invalid_gauge_falls_back_per_channel(pool, daemon, bad):
    path, root, fast, agy = daemon
    root["channels"][0]["gauges"][0]["remaining_pct"] = bad
    path.write_text(json.dumps(root))
    views = pool.load_quotas(refresh_agy=True)
    assert [call.args[0] for call in fast.call_args_list] == ["codex"]
    agy.assert_not_called()
    assert views["codex"]["remaining_pct"] is None


@pytest.mark.parametrize("bad", ["old", "future", "expired_channel", "error", "schema", "missing", "broken"])
def test_unavailable_snapshot_falls_back(pool, daemon, bad):
    path, root, fast, _ = daemon
    row = root["channels"][0]
    if bad == "old":
        root["generated_at"] = NOW - 1801
    elif bad == "future":
        root["generated_at"] = NOW + 1
    elif bad == "expired_channel":
        row["updated_at"] = NOW - 1801
    elif bad == "error":
        row["status"] = "stale"
    elif bad == "schema":
        root["schema_version"] = 1
    path.write_text("{" if bad == "broken" else json.dumps(root))
    if bad == "missing":
        path.unlink()
    assert pool.load_quotas(providers=["codex"])["codex"]["remaining_pct"] is None
    fast.assert_called_once()


def test_newest_valid_value_and_override_win(pool, daemon, monkeypatch):
    path, root, fast, _ = daemon
    account = "a" * 64
    monkeypatch.setattr(pool, "_read_current", lambda: ({"codex": account}, None, {}))
    rec = pool._base_obs("codex", "ok", "ok", source="probe", account_fp=account,
                         now=NOW - 5, remaining_pct=88)
    monkeypatch.setattr(pool, "_read_v2_cache", lambda: {"providers": {"codex": rec}})
    assert pool.load_quotas(cache_only=True)["codex"]["remaining_pct"] == 88
    root["channels"][0]["updated_at"] = NOW
    path.write_text(json.dumps(root))
    assert pool.load_quotas(cache_only=True)["codex"]["remaining_pct"] == 0
    monkeypatch.setattr(pool, "_load_overrides_v2", lambda: {
        "codex": {"remaining_pct": 9, "bound": True, "account_fp": account}})
    assert pool.load_quotas(cache_only=True)["codex"]["remaining_pct"] == 9


def test_dashboard_rejects_expired_data_without_probing(pool, daemon):
    path, root, fast, agy = daemon
    assert pool.dashboard_quotas()["kimi-code"]["monthly_remaining_pct"] == 22
    root["generated_at"] = NOW - 1801
    path.write_text(json.dumps(root))
    assert not pool.dashboard_quotas()
    fast.assert_not_called()
    agy.assert_not_called()


def test_daemon_does_not_clear_auth_block(pool, daemon, monkeypatch):
    account, evidence = "a" * 64, "e" * 64
    monkeypatch.setattr(pool, "_read_current", lambda: ({"codex": account}, None, {"codex": evidence}))
    rec = pool._base_obs("codex", "no_active_account", "auth_exec", source="probe",
                         account_fp=account, evidence_sig=evidence, now=NOW - 15)
    monkeypatch.setattr(pool, "_read_v2_cache", lambda: {"providers": {"codex": rec}})
    assert pool.load_quotas(cache_only=True)["codex"]["quota_state"] == "blocked"


def test_default_path_requires_daemon_and_accepts_exact_age_limit(pool, daemon, iso_home, monkeypatch):
    path, root, fast, _ = daemon
    monkeypatch.delenv("AI_QUOTA_SNAPSHOT_FILE")
    root["generated_at"] = root["channels"][0]["updated_at"] = NOW - 1800
    default_path = iso_home / ".config/ai-quota-hud/quota-snapshot.json"
    default_path.parent.mkdir(parents=True, exist_ok=True)
    default_path.write_text(json.dumps(root))
    assert pool.load_quotas(providers=["codex"])["codex"]["remaining_pct"] is None
    fast.assert_called_once()
    binary = iso_home / ".local/bin/ai-quota-daemon"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.touch()
    assert pool.load_quotas(providers=["codex"])["codex"]["remaining_pct"] == 0
    fast.assert_called_once()


@pytest.mark.parametrize("fresh", [True, False])
def test_managed_identity_never_scans_private_sources(pool, fp, iso_home, monkeypatch, fresh):
    for name in (".local/bin/ai-quota-daemon", "Library/LaunchAgents/tech.luban.ai-quota-daemon.plist"):
        path = iso_home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    if fresh:
        snap = iso_home / ".config/ai-quota-hud/quota-snapshot.json"
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(json.dumps({"schema_version": 2, "generated_at": pool.time.time(), "channels": []}))
    fp.probes_path().write_text(json.dumps({"s1_agy_identity": "pass", "s1b_agy_ownership": "pass"}))
    touched = []
    def track(fn):
        def wrapped(path, *args, **kwargs):
            if any(part in path.parts for part in ("Documents", "Chrome", "Group Containers")):
                touched.append(path.name)
            return fn(path, *args, **kwargs)
        return wrapped
    for name in ("stat", "open", "iterdir"):
        monkeypatch.setattr(Path, name, track(getattr(Path, name)))
    run = Mock()
    monkeypatch.setattr(fp.subprocess, "run", run)
    for iid in ("minimax", "minimax_harness", "workbuddy_billing", "workbuddy_chrome", "antigravity"):
        fp.identity(iid)
    pool.load_quotas(cache_only=True)
    pool._load_latest_widget_snapshot()
    assert not touched
    run.assert_not_called()
    monkeypatch.setenv("AO_QUOTA_BRIDGE_FORCE_POLL", "1")
    fp.identity("antigravity")
    assert run.called


def test_three_windows_snapshot(pool):
    from ao_widget_snapshot import _gauge_view
    gauges = [{"window_minutes": 360, "remaining_pct": 13},
              {"period_id": "5h", "remaining_pct": 10},
              {"window_minutes": 361, "period": "8h", "remaining_pct": 9},
              {"period_id": "week", "remaining_pct": 42, "resets_at": 1800010000},
              {"window_minutes": 40320, "remaining_pct": 75, "resets_at": 1800020000}]
    row = _gauge_view({}, "alibabatokenplan", gauges, 1800000000)
    view = pool._daemon_view("bailian", row, 1800000001)
    assert (view["remaining_pct"], view["burst_remaining_pct"]) == (9, 10)
    assert (view["weekly_remaining_pct"], view["weekly_reset_at"]) == (42, 1800010000)
    assert (view["monthly_remaining_pct"], view["monthly_reset_at"]) == (75, 1800020000)
    short = _gauge_view({}, "minimax", [{"period": "4h", "remaining_pct": 0}], 1800000000)
    assert short["burst_remaining_pct"] == 0 and short["cycle_period"] is None
