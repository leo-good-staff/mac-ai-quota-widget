"""G6 R2 收口回归：5 个 P0 与 6 个 P1 的可重放反例。"""
from __future__ import annotations

import json
import os
import pathlib
import time
import urllib.error
import urllib.request

import pytest

from conftest import write_json
from helpers_quota import (
    FakeAOAPI,
    fake_agy,
    fake_security,
    mk_obs,
    run_pool_cli,
    seed_v2,
    write_minimax_toml,
    write_probes,
    write_workbuddy_billing,
)

NOW = 1796400000.0
_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "ao-pool.py"


def _codex_info(pool, fp_full, sig, auth, active, rev, cap):
    return {"fp": pool.fp.Fingerprint("codex", fp_full, "ok", "ao/agents/codex/accounts", (), None, time.time()),
            "evidence_sig": sig, "auth_state": auth, "active_account_id": active, "account_revision": rev, "capacity": cap}


# ---------- P0-01 ----------

def test_codex_same_account_revoked_second_response_retries(pool, iso_home, monkeypatch):
    fpA = pool.fp.fp_from_material("codex", "acct-A")
    seq = [
        _codex_info(pool, fpA, "s1", "authorized", "acct-A", 1, {"remainingPercent": 80.0}),
        _codex_info(pool, fpA, "s2", "unauthorized", "acct-A", 1, {"remainingPercent": 80.0}),
    ]
    monkeypatch.setattr(pool.fp, "codex_account_info", lambda **kw: seq.pop(0))
    assert pool._fetch_quota_codex(timeout=2.0) is None  # 证据改变 → 重抓


def test_codex_top_empty_with_legacy_active_entry_is_no_account(fp, iso_home):
    accounts = [{"id": "acct-A", "active": True, "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 80.0}}]
    with FakeAOAPI(accounts=accounts, active_account_id="", account_revision=5) as srv:
        # 顶层 activeAccountId 明确为空（has_top）→ 绝不借用旧活动条目
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["active_account_id"] is None
    assert info["fp"].fp_full == fp.fp_from_material("codex", "<no-active-account>")
    assert info["capacity"] is None


def test_codex_top_b_active_entry_a_capacity_not_borrowed(fp, iso_home):
    accounts = [{"id": "acct-A", "active": True, "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 80.0}}]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-B", account_revision=7) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["active_account_id"] == "acct-B"
    assert info["fp"].fp_full == fp.fp_from_material("codex", "acct-B")
    assert info["capacity"] is None  # 无 B 匹配条目 → 容量未知，绝不绑 A 的 80%
    assert info["auth_state"] is None


def test_codex_capacity_only_from_id_matched_entry(fp, iso_home):
    accounts = [
        {"id": "acct-A", "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 10.0}},
        {"id": "acct-B", "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 90.0}},
    ]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-B", account_revision=2) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["capacity"]["remainingPercent"] == 90.0


# ---------- P0-03 ----------

def test_unbound_older_timeout_does_not_wipe_newer_success(pool, iso_home):
    # agy S1 未过 → 两桶 fp 均空。乙成功（发起晚）已写入；甲超时（发起早）迟到 → 丢弃
    success = mk_obs("agy-gemini", account_fp=None, now=NOW, remaining_pct=47.0)
    success["obs_started_at"] = NOW - 1
    success["last_ok"]["account_fp"] = None
    timeout = mk_obs("agy-gemini", account_fp=None, now=NOW + 5, status="timeout", status_class="transient", remaining_pct=None, last_ok=None)
    timeout["obs_started_at"] = NOW - 10
    assert pool._merge_record(success, timeout, NOW + 5) is None


def test_unbound_later_transient_keeps_last_ok_display(pool, iso_home):
    success = mk_obs("agy-gemini", account_fp=None, now=NOW - 10, remaining_pct=47.0)
    success["last_ok"]["account_fp"] = None
    transient = mk_obs("agy-gemini", account_fp=None, now=NOW, status="timeout", status_class="transient", remaining_pct=None)
    transient["obs_started_at"] = NOW - 1
    merged = pool._merge_record(success, transient, NOW)
    assert merged["last_ok"] is not None  # 保留有效 last_ok
    assert merged["last_ok"]["remaining_pct"] == 47.0
    v = pool._effective_view("agy-gemini", merged, cur=None, cur_exec_minimax=None, cur_sig=None,
                             ovr=None, monitor_fp_now=None, now=NOW)
    assert v["quota_state"] == "unverified"
    assert v["display_pct"] == 47.0


def test_agy_two_fetch_barrier_newer_generation_wins(pool, iso_home):
    now = time.time()
    # 乙成功先提交（新代）
    ok_pair = {p: mk_obs(p, account_fp=None, now=now, remaining_pct=60.0, generation="n" * 12) for p in ("agy-gemini", "agy-claude")}
    for o in ok_pair.values():
        o["last_ok"]["account_fp"] = None
        o["obs_started_at"] = now - 1
    assert pool._observe_and_commit_agy(lambda **kw: ok_pair) is True
    # 甲超时迟到（发起更早，旧代）→ 整对丢弃，新代不回退
    late_pair = {p: mk_obs(p, account_fp=None, now=now + 5, status="timeout", status_class="transient", remaining_pct=None, last_ok=None, generation="o" * 12) for p in ("agy-gemini", "agy-claude")}
    for o in late_pair.values():
        o["obs_started_at"] = now - 10
    pool._observe_and_commit_agy(lambda **kw: late_pair)
    data = pool._read_v2_cache()
    for p in ("agy-gemini", "agy-claude"):
        assert data["providers"][p]["generation"] == "n" * 12
        assert data["providers"][p]["remaining_pct"] == 60.0


# ---------- P0-04 ----------

def test_confirm_cas_aborts_after_concurrent_set(pool, iso_home):
    write_workbuddy_billing(iso_home, "cookie-A")
    fpA = pool.fp.fp_from_material("workbuddy_billing", "cookie-A\x00")
    # 初始绑定 A 的校准
    seed_path = pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"])
    write_json(seed_path, {"schema": 2, "overrides": {"codebuddy": {
        "remaining_pct": 40.0, "set_at": NOW - 100, "until": NOW + 3600, "account_fp": fpA,
        "monitor_fp": None, "bound": True, "state": "active", "reason": None}}})
    # 进程1 confirm 锁外读到 A 快照
    snap = pool._load_overrides_v2()["codebuddy"]
    snap_ver = (snap["set_at"], snap["remaining_pct"], snap.get("account_fp"), snap.get("until"))
    # 进程2 切到 B 并 set(B) 完成提交
    write_workbuddy_billing(iso_home, "cookie-B")
    fpB = pool.fp.fp_from_material("workbuddy_billing", "cookie-B\x00")
    pool._overrides_transaction(lambda o: o.__setitem__("codebuddy", {
        "remaining_pct": 77.0, "set_at": NOW, "until": NOW + 3600, "account_fp": fpB,
        "monitor_fp": None, "bound": True, "state": "active", "reason": None}))
    # 进程1 获锁后 CAS 校验：条目已被替换 → 放弃旧确认
    def mutate(overrides):
        entry = overrides["codebuddy"]
        cur_ver = (entry.get("set_at"), entry.get("remaining_pct"), entry.get("account_fp"), entry.get("until"))
        if cur_ver != snap_ver:
            return (1, {"error": "override changed concurrently, re-run confirm"})
        entry.update({"account_fp": fpA, "bound": True})
        return (0, {})
    rc, _ = pool._overrides_transaction(mutate)
    assert rc == 1
    final = pool._load_overrides_v2()["codebuddy"]
    assert final["account_fp"] == fpB  # 最终绑定仍为 B
    assert final["remaining_pct"] == 77.0


# ---------- P0-05 ----------

def test_agy_mixed_success_and_parse_failure_rejects_pair(pool, iso_home):
    now = time.time()
    # 已有两桶同代 G 阻断（同证据）
    seed_v2(iso_home, {p: mk_obs(p, account_fp="a" * 16, now=now - 10, status="auth_required", status_class="auth_exec",
                                 remaining_pct=None, last_ok=None, evidence_sig="e" * 12, generation="g" * 12)
                       for p in ("agy-gemini", "agy-claude")})
    # 新代 H：gemini 成功、claude 解析失败（同证据 transient → 合并保留旧 G）
    pair = {
        "agy-gemini": mk_obs("agy-gemini", account_fp="a" * 16, now=now, remaining_pct=60.0, evidence_sig="e" * 12, generation="h" * 12),
        "agy-claude": mk_obs("agy-claude", account_fp="a" * 16, now=now, status="parse_error", status_class="transient",
                             remaining_pct=None, last_ok=None, evidence_sig="e" * 12, generation="h" * 12, error_class="parse"),
    }
    pool._observe_and_commit_agy(lambda **kw: pair)
    data = pool._read_v2_cache()
    # 整对拒绝：两桶仍同属 G，绝不出现 H/G 分代
    assert data["providers"]["agy-gemini"]["generation"] == "g" * 12
    assert data["providers"]["agy-claude"]["generation"] == "g" * 12
    assert data["providers"]["agy-gemini"]["status_class"] == "auth_exec"  # 阻断不误清


def test_agy_timeout_branch_post_verify(pool, iso_home, monkeypatch):
    write_probes(iso_home)
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    fake_agy(bin_dir, "{}", sleep_s=30.0)
    orig = pool.fp.antigravity_attributes
    state = {"n": 0}

    def changing(home=None, **kw):
        state["n"] += 1
        if state["n"] >= 2:
            return {"acct": "u@example.com", "cdat": "cdat-2", "mdat": "mdat-1"}
        return orig(home, **kw)

    monkeypatch.setattr(pool.fp, "antigravity_attributes", changing)
    assert pool._fetch_quota_agy(timeout=0.5) is None  # 超时分支也身份后验失配 → 重抓


# ---------- P0-06 ----------

def test_suspend_reason_cookie_not_persisted(iso_home):
    write_workbuddy_billing(iso_home, "cookie-1")
    run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    p = run_pool_cli(["quota", "override", "suspend", "--provider", "codebuddy", "--reason", "sess=abc123; token=xyz789"])
    assert p.returncode == 0
    ov = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    reason = ov["overrides"]["codebuddy"]["reason"]
    assert reason == "manual"  # 受控枚举
    assert "abc123" not in reason and "xyz789" not in reason
    assert "abc123" not in p.stdout


def test_cooldown_reason_sha_redacted_in_list(iso_home, pools_file):
    sha = "0123456789" * 4
    cd_path = pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"])
    write_json(cd_path, {"gpt-test-sol": {"until": time.time() + 600, "reason": f"rate_limit {sha}", "minutes": 10}})
    p = run_pool_cli(["list", "--pools", str(pools_file), "--no-quota", "--json"])
    assert p.returncode == 0
    assert sha not in p.stdout


def test_unknown_provider_arg_not_echoed_raw(iso_home):
    evil = "0123456789abcdef0123"
    p = run_pool_cli(["quota", "set", evil, "40", "--hours", "2"])
    assert p.returncode == 2
    assert evil not in p.stderr


def test_spawn_http_error_body_not_passed_through(iso_home, pools_file, monkeypatch):
    # 断言源码出口不含 err_body 透传与整体响应对象输出（与 cwd 无关）
    src = _SCRIPT.read_text()
    assert '"detail": err_body' not in src
    assert '"detail": fp.redact_error(err_body)' not in src
    assert '"response": body' not in src


# ---------- P1-03 ----------

def test_statusline_natural_exit_is_error(pool, iso_home, monkeypatch):
    monkeypatch.setenv("AO_POOL_AGY_PROBE", "statusline")
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    p = bin_dir / "agy"
    p.write_text("#!/usr/bin/env python3\nimport sys\nsys.stderr.write('internal failure')\nsys.exit(3)\n")
    p.chmod(0o755)
    pair = pool._fetch_quota_agy(timeout=3.0)
    for v in pair.values():
        assert v["status"] == "error"
        assert v["status_class"] == "transient"


def test_statusline_hang_is_timeout(pool, iso_home, monkeypatch):
    monkeypatch.setenv("AO_POOL_AGY_PROBE", "statusline")
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "", sleep_s=30.0)
    pair = pool._fetch_quota_agy(timeout=0.5)
    for v in pair.values():
        assert v["status"] == "timeout"


# ---------- P1-07 ----------

def test_nested_corrupt_last_ok_isolated(pool, iso_home):
    v2 = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    bad = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    bad["last_ok"] = {"account_fp": "a" * 16}  # 缺 observed_at/remaining_pct/generation
    good = mk_obs("kimi-code", account_fp="b" * 16, now=NOW)
    write_json(v2, {"schema": 2, "providers": {"minimax": bad, "kimi-code": good}})
    views = pool.load_quotas(cache_only=True)  # 不抛 KeyError
    assert views["minimax"]["routing_effect"] == "unknown"  # 坏渠道隔离
    assert views["kimi-code"]["provider"] == "kimi-code"  # 其余保留


# ---------- P1-09 ----------

def test_m1_new_cache_dir_0700(iso_home, tmp_path, fp):
    fresh = tmp_path / "fresh-state"
    os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"] = str(fresh / "q.v2.json")
    os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"] = str(fresh / "o.v2.json")
    import importlib.util
    spec = importlib.util.spec_from_file_location("ao_pool_dir", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.load_quotas(cache_only=True)
    assert (fresh.stat().st_mode & 0o777) == 0o700


# ---------- R2-01 ----------

def test_toml_non_table_minimax_degrades(pool, iso_home, pools_file):
    cfg = iso_home / ".ao/data/kimi/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[providers]\nminimax = "not-a-table"\n')
    f = pool.fp.identity("minimax")
    assert f.fp_full is None  # 优雅降级
    # pick 仍可选其他渠道，不抛 AttributeError
    pools = pool.load_pools(pools_file)
    chosen, _, _, _, _ = pool.select_candidate(pools, "worker", set(), set(), {}, quotas={}, use_quota=False, use_rotation=False)
    assert chosen["model"]


def test_toml_providers_non_table_degrades(fp, iso_home):
    cfg = iso_home / ".ao/data/kimi/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('providers = "oops"\n')
    assert fp.minimax_exec_key() is None