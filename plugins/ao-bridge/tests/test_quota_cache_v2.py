"""G01/G03：v2 隔离缓存、v1 只读种子、生效值推导（C2.3）、未证观测永不 normal。"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

import pytest

from conftest import write_json
from helpers_quota import mk_obs

NOW = 1796400000.0


def view(pool, prov, rec, *, cur=None, cur_exec=None, cur_sig=None, ovr=None, monitor_now=None, now=NOW):
    return pool._effective_view(
        prov, rec, cur=cur, cur_exec_minimax=cur_exec, cur_sig=cur_sig,
        ovr=ovr, monitor_fp_now=monitor_now, now=now,
    )


def test_bound_fresh_ok_is_measured(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    v = view(pool, "minimax", rec, cur="a" * 16, cur_sig="b" * 12)
    assert v["routing_effect"] == "normal"
    assert v["quota_state"] == "measured"
    assert v["remaining_pct"] == 80.0
    assert v["identity_state"] == "bound"
    assert v["fp_match"] is True
    assert v["account_fp8"] == "a" * 8


def test_bound_but_stale_generation_is_stale_normal(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    rec["generation"] = "d" * 12  # 失败后 generation 推进，last_ok 仍属旧代
    rec["status_class"] = "transient"
    rec["status"] = "timeout"
    v = view(pool, "minimax", rec, cur="a" * 16, cur_sig="b" * 12)
    assert v["routing_effect"] == "normal"
    assert v["quota_state"] == "stale"
    assert v["remaining_pct"] == 80.0


def test_identity_changed_invalidates_record(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    v = view(pool, "minimax", rec, cur="e" * 16, cur_sig="b" * 12)
    assert v["routing_effect"] == "unknown"
    assert v["remaining_pct"] is None
    assert v["identity_state"] == "mismatch"
    assert v["fp_match"] is False


def test_current_unknown_record_bound_is_unverified_display_only(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    v = view(pool, "minimax", rec, cur=None)
    assert v["routing_effect"] == "unknown"
    assert v["remaining_pct"] is None
    assert v["identity_state"] == "unknown"


def test_double_empty_is_unknown(pool, iso_home):
    v = view(pool, "minimax", None, cur=None)
    assert v["routing_effect"] == "unknown"
    assert v["remaining_pct"] is None
    assert v["display_pct"] is None
    assert v["quota_state"] == "unknown"


def test_unverified_observation_display_only(pool, iso_home):
    rec = mk_obs("agy-gemini", account_fp=None, now=NOW - 599)
    rec["last_ok"]["account_fp"] = None
    rec["remaining_pct"] = 47.0
    rec["last_ok"]["remaining_pct"] = 47.0
    v = view(pool, "agy-gemini", rec, cur=None)
    assert v["routing_effect"] == "unknown"
    assert v["remaining_pct"] is None
    assert v["display_pct"] == 47.0
    assert v["quota_state"] == "unverified"


def test_unverified_display_expires(pool, iso_home):
    rec = mk_obs("minimax", account_fp=None, now=NOW - 121)
    rec["last_ok"]["account_fp"] = None
    v = view(pool, "minimax", rec, cur=None)
    assert v["quota_state"] == "unknown"
    assert v["display_pct"] is None
    rec2 = mk_obs("agy-gemini", account_fp=None, now=NOW - 601)
    rec2["last_ok"]["account_fp"] = None
    v2 = view(pool, "agy-gemini", rec2, cur=None)
    assert v2["quota_state"] == "unknown"


def test_max_age_expiry_fast_and_agy(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW - 901)
    v = view(pool, "minimax", rec, cur="a" * 16, cur_sig="b" * 12)
    assert v["routing_effect"] == "unknown"
    rec2 = mk_obs("agy-gemini", account_fp="a" * 16, now=NOW - 1799)
    v2 = view(pool, "agy-gemini", rec2, cur="a" * 16, cur_sig="b" * 12)
    assert v2["routing_effect"] == "normal"


def test_config_probe_denied_capacity_unknown_are_unknown(pool, iso_home):
    for st, cls in (("auth_not_authorized", "probe_denied"), ("capacity_unknown", "capacity_unknown"), ("bl_not_installed", "config")):
        rec = mk_obs("codex", account_fp="a" * 16, now=NOW, status=st, status_class=cls, remaining_pct=None, last_ok=None)
        v = view(pool, "codex", rec, cur="a" * 16, cur_sig="b" * 12)
        assert v["routing_effect"] == "unknown"
        assert v["quota_state"] == "unknown"


def test_v1_seed_migration_and_readonly(pool, iso_home, quota_fixtures):
    v1 = json.loads((quota_fixtures / "v1_cache_real.json").read_text())
    v1_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_FILE"])
    write_json(v1_path, v1)
    writes = []
    target = str(v1_path)

    def hook(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and str(args[0]) == target:
            mode = args[1] if len(args) > 1 else None
            if isinstance(mode, str) and any(c in mode for c in "wax+") or (isinstance(mode, int) and mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
                writes.append(args)

    sys.addaudithook(hook)
    views = pool.load_quotas(cache_only=True)
    assert writes == [], "新进程不得写 v1"
    v2_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    data = json.loads(v2_path.read_text())
    assert data["schema"] == 2
    assert data["migrated_from_v1_at"] is not None
    kimi = data["providers"]["kimi-code"]
    assert kimi["status_class"] == "transient"  # ok + last_error → transient
    assert kimi["account_fp"] is None
    assert kimi["identity_source"] == "v1"
    assert kimi["last_ok"] is None  # transient 无 last_ok
    mm = data["providers"]["minimax"]
    assert mm["status_class"] == "ok"
    assert mm["last_ok"]["account_fp"] is None  # v1 种子 last_ok 无身份
    # v1 内容逐字节不变
    assert json.loads(v1_path.read_text()) == v1
    # 种子仅展示（当前身份不可证时）
    assert views["minimax"]["routing_effect"] == "unknown"


def test_v1_seed_display_window(pool, iso_home, quota_fixtures):
    v1 = json.loads((quota_fixtures / "v1_cache_real.json").read_text())
    now = time.time()
    for rec in v1.values():
        rec["fetched_at"] = now - 60
    write_json(pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_FILE"]), v1)
    views = pool.load_quotas(cache_only=True)
    assert views["minimax"]["quota_state"] == "unverified"
    assert views["minimax"]["display_pct"] == 62.5
    assert views["minimax"]["remaining_pct"] is None
    assert views["minimax"]["routing_effect"] == "unknown"


def test_v2_corrupt_isolated(pool, iso_home):
    v2_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    v2_path.write_text("{not json")
    views = pool.load_quotas(cache_only=True)
    assert len(list(v2_path.parent.glob("model-pool-quota.v2.json.corrupt-*"))) == 1
    assert views["minimax"]["routing_effect"] == "unknown"
    data = json.loads(v2_path.read_text())
    assert data["schema"] == 2


def test_v1_overrides_imported_needs_reconfirm(pool, iso_home, quota_fixtures):
    v1o = json.loads((quota_fixtures / "v1_overrides_legacy.json").read_text())
    write_json(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_FILE"]), v1o)
    pool.load_quotas(cache_only=True)
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert v2o["schema"] == 2
    for entry in v2o["overrides"].values():
        assert entry["state"] == "needs_reconfirm"
        assert entry["bound"] is False


def test_needs_refresh_identity_rules(pool, iso_home):
    now = NOW
    rec = mk_obs("minimax", account_fp="a" * 16, now=now - 10)
    assert not pool._needs_refresh("minimax", rec, "a" * 16, "b" * 12, now, False)
    assert pool._needs_refresh("minimax", rec, "e" * 16, "b" * 12, now, False)  # 身份变化
    assert pool._needs_refresh("minimax", rec, None, "b" * 12, now, False)  # 当前未知但记录有身份
    assert pool._needs_refresh("minimax", rec, "a" * 16, "b" * 12, now, True)  # --refresh
    assert pool._needs_refresh("minimax", None, None, None, now, False)  # 无记录
    old = mk_obs("minimax", account_fp="a" * 16, now=now - 121)
    assert pool._needs_refresh("minimax", old, "a" * 16, "b" * 12, now, False)  # 超刷新 TTL


def test_needs_refresh_auth_exec_rules(pool, iso_home):
    now = NOW
    rec = mk_obs("minimax", account_fp="a" * 16, now=now - 4, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None)
    assert pool._needs_refresh("minimax", rec, "a" * 16, "b" * 12, now, False)  # 超 3s
    rec2 = mk_obs("minimax", account_fp="a" * 16, now=now - 1, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None)
    assert not pool._needs_refresh("minimax", rec2, "a" * 16, "b" * 12, now, False)  # 3s 内同签名
    assert pool._needs_refresh("minimax", rec2, "a" * 16, "f" * 12, now, False)  # 签名变化 0s
    rec3 = mk_obs("minimax", account_fp="a" * 16, now=now - 301, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None)
    assert pool._needs_refresh("minimax", rec3, "a" * 16, "b" * 12, now, False)  # 超 AUTH_BLOCK_TTL


def test_load_quotas_end_to_end_bound(pool, iso_home, monkeypatch):
    obs = mk_obs("minimax", account_fp="a" * 16, now=time.time(), source="coding_plan/remains")
    monkeypatch.setattr(pool, "_fetch_quota_minimax", lambda **kw: obs)
    monkeypatch.setattr(pool, "_read_current", lambda **kw: ({"minimax": "a" * 16}, "a" * 16, {"minimax": "b" * 12}))
    views = pool.load_quotas(providers=["minimax"], refresh_fast=True, refresh_agy=False)
    assert views["minimax"]["routing_effect"] == "normal"
    assert views["minimax"]["account_fp8"] == "a" * 8
    v2 = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"]).read_text())
    assert v2["providers"]["minimax"]["account_fp"] == "a" * 16


def test_load_quotas_identity_change_forces_refetch(pool, iso_home, monkeypatch):
    now = time.time()
    old = mk_obs("minimax", account_fp="a" * 16, now=now - 10)
    pool._write_v2_cache({"schema": 2, "migrated_from_v1_at": None, "providers": {"minimax": old}})
    calls = []

    def fake_fetch(**kw):
        calls.append(1)
        return mk_obs("minimax", account_fp="e" * 16, now=time.time(), remaining_pct=33.0)

    monkeypatch.setattr(pool, "_fetch_quota_minimax", fake_fetch)
    monkeypatch.setattr(pool, "_read_current", lambda **kw: ({"minimax": "e" * 16}, "e" * 16, {"minimax": "b" * 12}))
    views = pool.load_quotas(providers=["minimax"], refresh_fast=True, refresh_agy=False)
    assert calls == [1]
    assert views["minimax"]["remaining_pct"] == 33.0
    assert views["minimax"]["account_fp8"] == "e" * 8


def test_lost_and_recovered_identity(pool, iso_home):
    rec = mk_obs("kimi-code", account_fp="a" * 16, now=NOW)
    v_lost = view(pool, "kimi-code", rec, cur=None)
    assert v_lost["routing_effect"] == "unknown"
    v_back = view(pool, "kimi-code", rec, cur="a" * 16, cur_sig="b" * 12)
    assert v_back["routing_effect"] == "normal"


def test_billing_chrome_separation(pool, iso_home):
    # 账单身份不变、Chrome 监视信号变化：路由仍 normal（chrome 不进路由）
    rec = mk_obs("codebuddy", account_fp="a" * 16, now=NOW)
    v = view(pool, "codebuddy", rec, cur="a" * 16, cur_sig="b" * 12, monitor_now="f" * 16)
    assert v["routing_effect"] == "normal"

def test_managed_window_cache_and_legacy(pool):
    import jsonschema
    from ao_widget_snapshot import BucketViews
    cache = {"schema": 2, "providers": {}}
    buckets = BucketViews()
    buckets.managed.add("codex")
    buckets["codex::work"] = dict(paired=True, is_default=True, account_key="work",
                                   status="ok", error_code=None, remaining_pct=10, fetched_at=NOW,
                                   burst_remaining_pct=10, weekly_remaining_pct=40, weekly_reset_at=NOW+1,
                                   monthly_remaining_pct=50, monthly_reset_at=NOW+2)
    pool._mirror_accounts(cache, buckets)
    jsonschema.validate(cache, pool.V2_CACHE_SCHEMA)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(dict(cache, buckets={"codex": cache["providers"]["codex"]}), pool.V2_CACHE_SCHEMA)
    rec = cache["buckets"]["codex::work"]
    assert rec == cache["providers"]["codex"]
    for field in ("burst_remaining_pct", "weekly_remaining_pct", "weekly_reset_at",
                  "monthly_remaining_pct", "monthly_reset_at"):
        assert rec[field] == rec["last_ok"][field] == buckets["codex::work"][field]
    rec["last_ok"]["extra"] = True
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(cache, pool.V2_CACHE_SCHEMA)
    old = mk_obs("codex", account_fp="a" * 16, now=NOW)
    assert view(pool, "codex", old, cur="a" * 16)["burst_remaining_pct"] is None
