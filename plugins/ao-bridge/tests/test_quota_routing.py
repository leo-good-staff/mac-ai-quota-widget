"""G02：阻断要件逐项正反例、auth_blocked 路由门位置、全阻断硬失败无副作用。"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import time

import pytest

from conftest import write_json
from helpers_quota import mk_obs

NOW = 1796400000.0
FP_A = "a" * 16
FP_B = "b" * 16
SIG = "c" * 12


def view(pool, prov, rec, *, cur=FP_A, cur_exec=None, cur_sig=SIG, ovr=None, monitor_now=None, now=NOW):
    return pool._effective_view(
        prov, rec, cur=cur, cur_exec_minimax=cur_exec, cur_sig=cur_sig,
        ovr=ovr, monitor_fp_now=monitor_now, now=now,
    )


def minimax_auth_rec(**kw):
    base = dict(
        account_fp=FP_A, exec_fp=FP_A, probe_is_exec=True, evidence_sig=SIG,
        status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None,
        now=NOW - 10,
    )
    base.update(kw)
    return mk_obs("minimax", **base)


def test_minimax_shared_source_401_blocks(pool, iso_home):
    rec = minimax_auth_rec()
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A)
    assert v["routing_effect"] == "blocked"
    assert v["quota_state"] == "blocked"
    assert v["remaining_pct"] is None


def test_minimax_401_not_exec_does_not_block(pool, iso_home):
    rec = minimax_auth_rec(probe_is_exec=False, exec_fp=FP_B)
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_B)
    assert v["routing_effect"] != "blocked"


def test_minimax_401_exec_fp_mismatch_current_exec(pool, iso_home):
    rec = minimax_auth_rec()
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_B)
    assert v["routing_effect"] != "blocked"


def test_minimax_403_probe_denied(pool, iso_home):
    rec = minimax_auth_rec(status="probe_denied", status_class="probe_denied")
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A)
    assert v["routing_effect"] == "unknown"


def test_auth_exec_identity_changed_not_blocked(pool, iso_home):
    rec = minimax_auth_rec()
    v = view(pool, "minimax", rec, cur=FP_B, cur_exec=FP_B)
    assert v["routing_effect"] != "blocked"


def test_auth_exec_expired_not_blocked(pool, iso_home):
    rec = minimax_auth_rec(now=NOW - 301)
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A)
    assert v["routing_effect"] != "blocked"
    rec2 = mk_obs("agy-gemini", account_fp=FP_A, now=NOW - 901, status="auth_required", status_class="auth_exec", remaining_pct=None, last_ok=None, evidence_sig=SIG)
    v2 = view(pool, "agy-gemini", rec2, cur=FP_A)
    assert v2["routing_effect"] != "blocked"


def test_auth_exec_evidence_sig_changed_not_blocked(pool, iso_home):
    rec = minimax_auth_rec()
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A, cur_sig="f" * 12)
    assert v["routing_effect"] != "blocked"


def test_auth_exec_missing_sig_not_blocked(pool, iso_home):
    rec = minimax_auth_rec(evidence_sig=None)
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A)
    assert v["routing_effect"] != "blocked"


def test_codex_no_active_account_blocks(pool, iso_home):
    no_acct_fp = "d" * 16
    rec = mk_obs("codex", account_fp=no_acct_fp, now=NOW - 10, status="no_active_account", status_class="auth_exec", remaining_pct=None, last_ok=None, evidence_sig=SIG)
    v = view(pool, "codex", rec, cur=no_acct_fp)
    assert v["routing_effect"] == "blocked"


def test_codex_capacity_unknown_not_blocked(pool, iso_home):
    rec = mk_obs("codex", account_fp=FP_A, now=NOW - 10, status="capacity_unknown", status_class="capacity_unknown", remaining_pct=None, last_ok=None, evidence_sig=SIG)
    v = view(pool, "codex", rec, cur=FP_A)
    assert v["routing_effect"] == "unknown"


def test_codex_auth_not_authorized_probe_denied(pool, iso_home):
    rec = mk_obs("codex", account_fp=FP_A, now=NOW - 10, status="auth_not_authorized", status_class="probe_denied", remaining_pct=None, last_ok=None, evidence_sig=SIG)
    v = view(pool, "codex", rec, cur=FP_A)
    assert v["routing_effect"] == "unknown"


def test_agy_auth_required_blocks_when_probes_pass(pool, iso_home):
    rec = mk_obs("agy-gemini", account_fp=FP_A, now=NOW - 10, status="auth_required", status_class="auth_exec", remaining_pct=None, last_ok=None, evidence_sig=SIG)
    v = view(pool, "agy-gemini", rec, cur=FP_A)
    assert v["routing_effect"] == "blocked"


def test_kimi_bailian_codebuddy_never_block(pool, iso_home):
    for prov, st in (("kimi-code", "token_expired"), ("bailian", "auth_required"), ("codebuddy", "session_expired")):
        rec = mk_obs(prov, account_fp=FP_A, now=NOW - 10, status=st, status_class="probe_denied", remaining_pct=None, last_ok=None, evidence_sig=SIG)
        v = view(pool, prov, rec, cur=FP_A)
        assert v["routing_effect"] == "unknown"


def test_override_does_not_lift_block(pool, iso_home):
    rec = minimax_auth_rec()
    ovr = {"remaining_pct": 90.0, "set_at": NOW - 10, "until": 0.0, "account_fp": FP_A, "monitor_fp": None, "bound": True, "state": "active", "reason": None}
    v = view(pool, "minimax", rec, cur=FP_A, cur_exec=FP_A, ovr=ovr)
    assert v["routing_effect"] == "blocked"
    assert v["effective_source"] == "probe"


def test_bound_override_routable(pool, iso_home):
    rec = mk_obs("codebuddy", account_fp=FP_A, now=NOW - 10, remaining_pct=20.0)
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": NOW + 3600, "account_fp": FP_A, "monitor_fp": None, "bound": True, "state": "active", "reason": None}
    v = view(pool, "codebuddy", rec, cur=FP_A, ovr=ovr)
    assert v["routing_effect"] == "normal"
    assert v["quota_state"] == "override"
    assert v["remaining_pct"] == 40.0
    assert v["effective_source"] == "override"
    assert v["override"]["state"] == "active"


def test_bound_override_mismatch(pool, iso_home):
    rec = mk_obs("codebuddy", account_fp=FP_B, now=NOW - 10, remaining_pct=20.0)
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": 0.0, "account_fp": FP_A, "monitor_fp": None, "bound": True, "state": "active", "reason": None}
    v = view(pool, "codebuddy", rec, cur=FP_B, ovr=ovr)
    assert v["override"]["state"] == "mismatch"
    assert v["remaining_pct"] == 20.0  # 校准失配，不覆盖与当前身份绑定的探针值
    assert v["effective_source"] == "probe"


def test_unbound_override_displayable_only_when_cur_null_and_monitor_match(pool, iso_home):
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": NOW + 3600, "account_fp": None, "monitor_fp": "f" * 16, "bound": False, "state": "active", "reason": None}
    v = view(pool, "codebuddy", None, cur=None, ovr=ovr, monitor_now="f" * 16)
    assert v["routing_effect"] == "unknown"
    assert v["remaining_pct"] is None
    assert v["display_pct"] == 40.0
    assert v["quota_state"] == "override_unbound"
    # 监视信号变化 → 即时 suspended（不依赖桥）
    v2 = view(pool, "codebuddy", None, cur=None, ovr=ovr, monitor_now="e" * 16)
    assert v2["quota_state"] == "unknown"
    assert v2["display_pct"] is None
    assert v2["override"]["state"] == "suspended"
    # 当前身份可证 → 未绑定校准不展示
    v3 = view(pool, "codebuddy", None, cur=FP_A, ovr=ovr, monitor_now="f" * 16)
    assert v3["display_pct"] is None


def test_unbound_override_null_monitor_requires_null_now(pool, iso_home):
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": NOW + 3600, "account_fp": None, "monitor_fp": None, "bound": False, "state": "active", "reason": None}
    v = view(pool, "codebuddy", None, cur=None, ovr=ovr, monitor_now=None)
    assert v["quota_state"] == "override_unbound"
    v2 = view(pool, "codebuddy", None, cur=None, ovr=ovr, monitor_now="f" * 16)
    assert v2["quota_state"] == "unknown"


def test_override_expired(pool, iso_home):
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 7200, "until": NOW - 3600, "account_fp": FP_A, "monitor_fp": None, "bound": True, "state": "active", "reason": None}
    rec = mk_obs("codebuddy", account_fp=FP_A, now=NOW - 10, remaining_pct=20.0)
    v = view(pool, "codebuddy", rec, cur=FP_A, ovr=ovr)
    assert v["override"]["state"] == "expired"
    assert v["remaining_pct"] == 20.0


def test_override_needs_reconfirm_inert(pool, iso_home):
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": 0.0, "account_fp": None, "monitor_fp": None, "bound": False, "state": "needs_reconfirm", "reason": None}
    v = view(pool, "codebuddy", None, cur=None, ovr=ovr, monitor_now=None)
    assert v["display_pct"] is None
    assert v["routing_effect"] == "unknown"
    assert v["override"]["state"] == "needs_reconfirm"


def _blocked_view(prov):
    return {"provider": prov, "routing_effect": "blocked", "quota_state": "blocked", "remaining_pct": None}


def _normal_view(prov, pct):
    return {"provider": prov, "routing_effect": "normal", "quota_state": "measured", "remaining_pct": pct}


def test_gate_all_blocked_hard_fail(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    quotas = {
        "codex": _blocked_view("codex"),
        "minimax": _blocked_view("minimax"),
        "kimi-code": _blocked_view("kimi-code"),
        "codebuddy": _blocked_view("codebuddy"),
        "agy-gemini": _blocked_view("agy-gemini"),
    }
    with pytest.raises(RuntimeError) as ei:
        pool.select_candidate(pools, "worker", set(), set(), {}, quotas=quotas, use_rotation=False)
    err = json.loads(str(ei.value))
    assert err["error"] == "NO_AVAILABLE_MODEL"
    assert err["reason"] == "all_auth_blocked"
    assert len(err["blocked"]) == 5


def test_gate_partial_blocked_filters(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    quotas = {
        "codex": _blocked_view("codex"),
        "minimax": _normal_view("minimax", 80.0),
        "kimi-code": _normal_view("kimi-code", 80.0),
        "codebuddy": _normal_view("codebuddy", 80.0),
        "agy-gemini": _normal_view("agy-gemini", 80.0),
    }
    chosen, cand, _, _, meta = pool.select_candidate(pools, "worker", set(), set(), {}, quotas=quotas, use_rotation=False)
    assert chosen["model"] != "gpt-test-sol"
    assert meta["auth_gate"] == "enabled"
    assert {"model": "gpt-test-sol", "provider": "codex"} in meta["auth_blocked"]
    assert all(e["model"] != "gpt-test-sol" for e in cand)


def test_gate_relaxation_does_not_reintroduce_blocked(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    quotas = {
        "codex": _blocked_view("codex"),
        "minimax": _normal_view("minimax", 80.0),
        "kimi-code": _normal_view("kimi-code", 80.0),
        "codebuddy": _normal_view("codebuddy", 80.0),
        "agy-gemini": _normal_view("agy-gemini", 80.0),
    }
    # 排除全部非阻断模型 → 放宽回落到基础候选集，但绝不重新引入被阻断的 codex
    chosen, cand, _, mod_rel, meta = pool.select_candidate(
        pools, "worker",
        {"minimax/minimax-m4", "kimi-code/k3.1-pro", "kimi-k3.1-pro", "gemini-4-hydrogen-high"},
        set(), {}, quotas=quotas, use_rotation=False,
    )
    assert chosen["model"] != "gpt-test-sol"
    assert all(e["model"] != "gpt-test-sol" for e in cand)
    assert mod_rel is True
    assert {"model": "gpt-test-sol", "provider": "codex"} in meta["auth_blocked"]


def test_gate_before_low_quota_guard(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    # codex 被阻断但余量高；minimax 余量 0 触发低余量跳过；其余健康
    quotas = {
        "codex": _blocked_view("codex"),
        "minimax": _normal_view("minimax", 0.0),
        "kimi-code": _normal_view("kimi-code", 90.0),
        "codebuddy": _normal_view("codebuddy", 90.0),
        "agy-gemini": _normal_view("agy-gemini", 90.0),
    }
    chosen, cand, _, _, meta = pool.select_candidate(pools, "worker", set(), set(), {}, quotas=quotas, use_rotation=False)
    assert chosen["model"] not in ("gpt-test-sol", "minimax/minimax-m4")
    assert meta["auth_blocked"] == [{"model": "gpt-test-sol", "provider": "codex"}]
    assert any(s["model"] == "minimax/minimax-m4" for s in meta["low_quota_skipped"])


def test_no_quota_disables_gate(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    chosen, cand, _, _, meta = pool.select_candidate(pools, "worker", set(), set(), {}, quotas={}, use_quota=False, use_rotation=False)
    assert meta["auth_gate"] == "disabled"
    assert meta["auth_blocked"] == []


def test_stale_used_tracked(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    stale = _normal_view("minimax", 80.0)
    stale["quota_state"] = "stale"
    quotas = {
        "codex": _normal_view("codex", 80.0),
        "minimax": stale,
        "kimi-code": _normal_view("kimi-code", 80.0),
        "codebuddy": _normal_view("codebuddy", 80.0),
        "agy-gemini": _normal_view("agy-gemini", 80.0),
    }
    chosen, cand, _, _, meta = pool.select_candidate(pools, "worker", set(), set(), {}, quotas=quotas, use_rotation=False)
    assert any(s["model"] == "minimax/minimax-m4" for s in meta["stale_used"])


def test_unverified_routes_as_unknown_fallback(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    unverified = {"provider": "minimax", "routing_effect": "unknown", "quota_state": "unverified", "remaining_pct": None, "display_pct": 47.0}
    excl = {"gpt-test-sol", "kimi-code/k3.1-pro", "kimi-k3.1-pro", "gemini-4-hydrogen-high"}
    quotas = {"minimax": unverified}
    chosen, _, _, _, meta = pool.select_candidate(pools, "worker", excl, set(), {}, quotas=quotas, use_rotation=True, rotation_state={"roles": {}}, active_counts={})
    assert chosen["model"] == "minimax/minimax-m4"
    assert meta["chosen_effective_pct"] == 50.0  # 未证 → unknown 兜底，而非展示值 47
    chosen2, _, _, _, meta2 = pool.select_candidate(pools, "worker", excl, set(), {}, quotas={}, use_rotation=True, rotation_state={"roles": {}}, active_counts={})
    assert meta2["chosen_effective_pct"] == 50.0  # 与「无该数据」一致
    assert pool.QUOTA_UNKNOWN_FALLBACK_PCT == 50.0