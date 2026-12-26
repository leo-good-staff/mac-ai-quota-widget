"""G6 返工回归：P0-01..07 与 P1-01..10 的可重放反例。"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from conftest import write_json
from helpers_quota import (
    FakeAOAPI,
    fake_agy,
    fake_security,
    make_chrome_cookies,
    mk_obs,
    run_pool_cli,
    seed_v2,
    write_minimax_harness,
    write_minimax_toml,
    write_probes,
    write_workbuddy_billing,
)

NOW = 1796400000.0


class FakeResponse:
    def __init__(self, data):
        self._data = json.dumps(data).encode()

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http_error(code):
    return urllib.error.HTTPError("https://x", code, "err", {}, None)


# ---------- P0-01 Codex 顶层字段 / 同响应容量 / 重启重置 ----------

def test_codex_top_level_identity_and_same_response_capacity(fp, iso_home):
    accounts = [{"id": "acct-A", "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 88.0, "state": "ok"}}]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-A", account_revision=11) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["active_account_id"] == "acct-A"
    assert info["account_revision"] == 11
    assert info["auth_state"] == "authorized"
    assert info["capacity"]["remainingPercent"] == 88.0
    assert info["fp"].fp_full == fp.fp_from_material("codex", "acct-A")
    assert srv.accounts_requests() == 1  # 单次 GET


def test_codex_top_level_missing_entry_not_no_account(fp, iso_home):
    # 顶层有 activeAccountId 但 accounts 无匹配条目 → 仍绑定该身份，容量未知，绝不误判无账号
    with FakeAOAPI(accounts=[], active_account_id="acct-A", account_revision=5) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["active_account_id"] == "acct-A"
    assert info["fp"].fp_full == fp.fp_from_material("codex", "acct-A")
    assert info["capacity"] is None


def test_codex_true_no_account(fp, iso_home):
    with FakeAOAPI(accounts=[], active_account_id=None, account_revision=3) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
    assert info["active_account_id"] is None
    assert info["fp"].fp_full == fp.fp_from_material("codex", "<no-active-account>")


def test_codex_fetcher_uses_same_response_capacity(pool, iso_home, monkeypatch):
    accounts = [{"id": "acct-A", "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 77.0}}]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-A", account_revision=9) as srv:
        monkeypatch.setenv("AO_API_BASE", srv.base)
        obs = pool._fetch_quota_codex(timeout=2.0)
    assert obs["status"] == "ok"
    assert obs["remaining_pct"] == 77.0
    assert obs["account_revision"] == 9
    assert obs["account_fp"] == pool.fp.fp_from_material("codex", "acct-A")


def test_codex_unauthorized_is_probe_denied(pool, iso_home, monkeypatch):
    accounts = [{"id": "acct-A", "authentication": {"state": "unauthorized"}, "capacity": {"remainingPercent": 50.0}}]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-A", account_revision=2) as srv:
        monkeypatch.setenv("AO_API_BASE", srv.base)
        obs = pool._fetch_quota_codex(timeout=2.0)
    assert obs["status"] == "auth_not_authorized"
    assert obs["status_class"] == "probe_denied"


def test_codex_restart_reset_with_account_change(pool, iso_home):
    # AO 重启同时换号：修订号从高变低，新鲜发起 → 清零旧修订号回落时间排序，接受新号
    old = mk_obs("codex", account_fp="a" * 16, now=NOW - 100, account_revision=50)
    new = mk_obs("codex", account_fp="b" * 16, now=NOW, account_revision=3, remaining_pct=66.0)
    new["obs_started_at"] = NOW - 1  # > old.observed_at(NOW-100) → 判重置
    merged = pool._merge_record(old, new, NOW)
    assert merged is not None
    assert merged["account_fp"] == "b" * 16
    assert merged["remaining_pct"] == 66.0


# ---------- P0-02 MiniMax tomllib 精确读表 ----------

def test_minimax_tomllib_wrong_table_not_leaked(fp, iso_home):
    cfg = iso_home / ".ao/data/kimi/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[providers.minimax]\nmodel = "m4"\n\n[providers.bailian]\napi_key = "OTHER-PROVIDER-KEY"\n')
    assert fp.minimax_exec_key() is None
    key, label = fp.resolve_minimax_key()
    assert key is None  # 绝不把 bailian 的 key 当 minimax


def test_minimax_tomllib_comment_not_matched(fp, iso_home):
    cfg = iso_home / ".ao/data/kimi/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('[providers.minimax]\n# api_key = "COMMENTED-KEY"\nmodel = "m4"\n')
    assert fp.minimax_exec_key() is None


def test_minimax_tomllib_valid_quoted(fp, iso_home):
    write_minimax_toml(iso_home, "VALID-KEY")
    assert fp.minimax_exec_key() == "VALID-KEY"
    assert fp.resolve_minimax_key() == ("VALID-KEY", "ao_kimi_toml")


# ---------- P0-03 真实发起时间 / 响应后复核 / 迟到成功不解除阻断 ----------

def test_minimax_fetcher_real_start_time(pool, iso_home, monkeypatch):
    write_minimax_toml(iso_home, "K")

    def slow_urlopen(req, timeout=None):
        time.sleep(0.05)
        return FakeResponse({"model_remains": [{"current_interval_remaining_percent": 80.0,
                                                "current_weekly_remaining_percent": 90.0,
                                                "weekly_end_time": 1800000000000}]})

    monkeypatch.setattr(urllib.request, "urlopen", slow_urlopen)
    obs = pool._fetch_quota_minimax(timeout=2.0)
    assert (obs["remaining_pct"], obs["burst_remaining_pct"], obs["weekly_remaining_pct"]) == (80, 80, 90)
    assert obs["weekly_reset_at"] == 1800000000 and obs["monthly_remaining_pct"] is None
    assert obs["obs_started_at"] < obs["observed_at"]
    assert obs["identity_verified_at"] >= obs["observed_at"]


def test_late_success_does_not_lift_block(pool, iso_home):
    # 新 401（发起 NOW-1）已提交；旧成功响应迟到（发起 NOW-10，返回 NOW+5）→ 丢弃，阻断保留
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW, status="auth_invalid", status_class="auth_exec",
                 remaining_pct=None, last_ok=None, probe_is_exec=True, exec_fp="a" * 16, evidence_sig="c" * 12)
    old["obs_started_at"] = NOW - 1
    late_ok = mk_obs("minimax", account_fp="a" * 16, now=NOW + 5, remaining_pct=99.0, evidence_sig="c" * 12)
    late_ok["obs_started_at"] = NOW - 10
    assert pool._merge_record(old, late_ok, NOW + 5) is None
    v = pool._effective_view("minimax", old, cur="a" * 16, cur_exec_minimax="a" * 16, cur_sig="c" * 12,
                             ovr=None, monitor_fp_now=None, now=NOW + 5)
    assert v["routing_effect"] == "blocked"


def test_minimax_reverify_mismatch_returns_none(pool, iso_home, monkeypatch):
    write_minimax_toml(iso_home, "K")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: FakeResponse(
        {"model_remains": [{"current_interval_remaining_percent": 80.0, "current_weekly_remaining_percent": 90.0}]}))
    # 响应后身份已变（key 文件被改写）→ 复核失配返回 None
    orig_identity = pool.fp.identity

    def changed_identity(iid, **kw):
        if iid == "minimax":
            write_minimax_toml(iso_home, "K2")
        return orig_identity(iid, **kw)

    monkeypatch.setattr(pool.fp, "identity", changed_identity)
    assert pool._fetch_quota_minimax(timeout=2.0) is None


def test_observe_commit_retries_once_on_none(pool, iso_home):
    calls = []

    def fetch(**kw):
        calls.append(1)
        if len(calls) == 1:
            return None  # 首次复核失配
        return mk_obs("minimax", account_fp="a" * 16, now=time.time())

    ok = pool._observe_and_commit("minimax", fetch)
    assert ok is True
    assert len(calls) == 2  # 完整重抓一次


# ---------- P0-04 校准短事务单渠道合并 ----------

def test_concurrent_set_two_providers_both_persist(pool, iso_home):
    write_workbuddy_billing(iso_home, "cookie-1")
    barrier = threading.Barrier(2)

    def setp(prov, pct):
        barrier.wait()
        pool._overrides_transaction(lambda o: o.__setitem__(prov, {"remaining_pct": pct, "set_at": time.time(), "until": 0.0,
                                                                   "account_fp": None, "monitor_fp": None, "bound": False, "state": "active", "reason": None}))

    t1 = threading.Thread(target=setp, args=("codebuddy", 40.0))
    t2 = threading.Thread(target=setp, args=("bailian", 12.0))
    t1.start(); t2.start(); t1.join(); t2.join()
    ov = pool._load_overrides_v2()
    assert "codebuddy" in ov and "bailian" in ov
    assert ov["codebuddy"]["remaining_pct"] == 40.0
    assert ov["bailian"]["remaining_pct"] == 12.0


def test_suspend_preserved_across_other_provider_set(pool, iso_home):
    pool._overrides_transaction(lambda o: o.__setitem__("codebuddy", {"remaining_pct": 40.0, "set_at": time.time(), "until": 0.0,
                                                                      "account_fp": None, "monitor_fp": None, "bound": False, "state": "suspended", "reason": "session_signal"}))
    # 更新另一渠道不得把 codebuddy 的 suspended 覆盖回 active
    pool._overrides_transaction(lambda o: o.__setitem__("bailian", {"remaining_pct": 12.0, "set_at": time.time(), "until": 0.0,
                                                                    "account_fp": None, "monitor_fp": None, "bound": False, "state": "active", "reason": None}))
    ov = pool._load_overrides_v2()
    assert ov["codebuddy"]["state"] == "suspended"


# ---------- P0-05 agy 两桶原子同代 ----------

def test_agy_one_bucket_rejected_discards_pair(pool, iso_home):
    now = time.time()
    # 已有两桶：gemini 较新、claude 较旧
    seed_v2(iso_home, {
        "agy-gemini": mk_obs("agy-gemini", account_fp="a" * 16, now=now, generation="c" * 12),
        "agy-claude": mk_obs("agy-claude", account_fp="a" * 16, now=now - 100, generation="c" * 12),
    })
    # 新 pair 的 identity_verified_at 早于 gemini 但晚于 claude → gemini 拒、claude 受 → 整对丢弃
    pair = {
        "agy-gemini": mk_obs("agy-gemini", account_fp="a" * 16, now=now - 50, generation="d" * 12),
        "agy-claude": mk_obs("agy-claude", account_fp="a" * 16, now=now - 50, generation="d" * 12),
    }
    pair["agy-gemini"]["identity_verified_at"] = now - 50
    pair["agy-claude"]["identity_verified_at"] = now - 50
    ok = pool._observe_and_commit_agy(lambda **kw: pair)
    assert ok is True
    data = pool._read_v2_cache()
    assert data["providers"]["agy-gemini"]["generation"] == "c" * 12  # 未变
    assert data["providers"]["agy-claude"]["generation"] == "c" * 12  # 也未变（原子丢弃）


def test_agy_full_identity_change_retries(pool, iso_home, monkeypatch):
    write_probes(iso_home)
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    good = json.dumps({"quota": {"gemini-5h": {"remaining_fraction": 0.5}, "gemini-weekly": {"remaining_fraction": 0.9},
                                 "3p-5h": {"remaining_fraction": 0.6}, "3p-weekly": {"remaining_fraction": 0.8}}})
    fake_agy(bin_dir, good)
    # 探针返回后钥匙串 acct/cdat 变化（非仅 mdat）→ 完整身份复核失配 → None
    orig = pool.fp.antigravity_attributes
    state = {"n": 0}

    def changing(home=None, **kw):
        state["n"] += 1
        if state["n"] >= 2:
            return {"acct": "u@example.com", "cdat": "cdat-2", "mdat": "mdat-1"}
        return orig(home, **kw)

    monkeypatch.setattr(pool.fp, "antigravity_attributes", changing)
    assert pool._fetch_quota_agy(timeout=5.0) is None


# ---------- P0-06 公开出口 G14 ----------

def test_reset_local_rejects_16_digit(pool, iso_home):
    assert pool._proj_reset_local("1234567890123456") == "-"
    assert pool._proj_reset_local("12-06 00:00") == "12-06 00:00"
    assert pool._proj_reset_local("0123456789abcdef") == "-"


def test_quota_json_no_16hex_raw_text(iso_home):
    import re
    p = run_pool_cli(["quota", "--json"])
    assert p.returncode == 0, p.stderr
    # 严格扫描原始 JSON 文本（含数值字段），任何 ≥16 位十六进制/纯数字串均不得出现
    assert not re.search(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])", p.stdout)


def test_effective_view_ages_rounded(pool, iso_home):
    rec = mk_obs("minimax", account_fp="a" * 16, now=NOW - 0.011921882629394531)
    v = pool._effective_view("minimax", rec, cur="a" * 16, cur_exec_minimax=None, cur_sig="b" * 12,
                             ovr=None, monitor_fp_now=None, now=NOW)
    assert v["observed_age_s"] == round(v["observed_age_s"], 3)
    assert len(str(v["observed_age_s"]).split(".")[-1]) <= 3


def test_override_suspend_reason_redacted(iso_home, fp):
    write_workbuddy_billing(iso_home, "cookie-1")
    run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    p = run_pool_cli(["quota", "override", "suspend", "--provider", "codebuddy", "--reason", " leak 0123456789abcdef token"])
    assert p.returncode == 0
    ov = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    reason = ov["overrides"]["codebuddy"]["reason"]
    assert "0123456789abcdef" not in reason


# ---------- P0-07 假 agy 不序列化完整环境 ----------

def test_fake_agy_env_log_only_switch(iso_home, monkeypatch):
    monkeypatch.setenv("SENTINEL_CLOUD_TOKEN", "SUPER-SECRET-SENTINEL-123")
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "{}")
    import subprocess
    import sys
    subprocess.run([sys.executable, str(bin_dir / "agy")], capture_output=True, env=dict(os.environ))
    log = (bin_dir / "agy.env.log").read_text()
    assert "SUPER-SECRET-SENTINEL-123" not in log
    assert "SENTINEL_CLOUD_TOKEN" not in log
    assert json.loads(log) == {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}


# ---------- P1-01 v1 种子首次强刷 ----------

def test_v1_seed_forces_refresh_when_identity_known(pool, iso_home):
    rec = mk_obs("minimax", account_fp=None, now=time.time() - 10, identity_source="v1")
    rec["last_ok"]["account_fp"] = None
    assert pool._needs_refresh("minimax", rec, "a" * 16, "b" * 12, time.time(), False) is True


# ---------- P1-02 Chrome 不完整轮次 ----------

def test_chrome_one_profile_locked_returns_locked(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", [("workbuddy.cn", "session", "/", 1, 2, 3)])
    db2 = make_chrome_cookies(iso_home, "Profile 1", [("workbuddy.cn", "session", "/", 1, 2, 3)])
    conn = sqlite3.connect(db2)
    conn.execute("BEGIN EXCLUSIVE")
    try:
        f = fp.identity("workbuddy_chrome")
        assert f.status == "locked"
        assert f.fp_full is None
    finally:
        conn.rollback()
        conn.close()
    f2 = fp.identity("workbuddy_chrome")
    assert f2.status == "ok"  # 解锁后恢复


# ---------- P1-03 statusline 分类与来源 ----------

def test_statusline_auth_classification_and_source(pool, iso_home, monkeypatch):
    monkeypatch.setenv("AO_POOL_AGY_PROBE", "statusline")
    write_probes(iso_home)
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    # 替身 agy 在 PTY 输出登录失败文本且不产生 quota 文件
    p = bin_dir / "agy"
    p.write_text("#!/usr/bin/env python3\nimport sys\nsys.stderr.write('Error: not logged in. Please log in.')\nsys.exit(1)\n")
    p.chmod(0o755)
    pair = pool._fetch_quota_agy(timeout=2.0)
    for v in pair.values():
        assert v["source"] == "agy statusLine"
        assert v["status"] == "auth_required"
        assert v["status_class"] == "auth_exec"


# ---------- P1-04 全阻断前移免 /sessions ----------

def test_all_blocked_no_sessions_request(pool, iso_home, pools_file):
    pools = pool.load_pools(pools_file)
    quotas = {p: {"provider": p, "routing_effect": "blocked", "quota_state": "blocked", "remaining_pct": None}
              for p in ("codex", "minimax", "kimi-code", "codebuddy", "agy-gemini")}
    with FakeAOAPI(accounts=[]) as srv:
        os.environ["AO_API_BASE"] = srv.base
        with pytest.raises(RuntimeError) as ei:
            pool.select_candidate(pools, "worker", set(), set(), {}, quotas=quotas, use_rotation=True)
        assert json.loads(str(ei.value))["reason"] == "all_auth_blocked"
        assert srv.sessions_requests() == 0  # 全阻断不请求 /sessions


# ---------- P1-05 缺失/越界校验 ----------

def test_kimi_missing_window_not_measured(pool, iso_home, monkeypatch):
    from helpers_quota import write_kimi_creds
    write_kimi_creds(iso_home, "user-U")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: FakeResponse({"usages": {}}))
    obs = pool._fetch_quota_kimi(timeout=2.0)
    assert obs["status"] == "no_quota_data"
    assert obs["status_class"] == "config"
    assert obs["remaining_pct"] is None


def test_agy_fraction_out_of_range_parse_error(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = json.dumps({"quota": {"gemini-5h": {"remaining_fraction": 1.5}, "gemini-weekly": {"remaining_fraction": 0.9},
                                    "3p-5h": {"remaining_fraction": 0.5}, "3p-weekly": {"remaining_fraction": 0.8}}})
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "parse_error"


# ---------- P1-06 未绑定校准展示与 24h 上限 ----------

def test_unbound_override_displays_with_probe_denied_record(pool, iso_home):
    rec = mk_obs("codebuddy", account_fp=None, now=NOW, status="auth_required", status_class="probe_denied", remaining_pct=None, last_ok=None)
    ovr = {"remaining_pct": 40.0, "set_at": NOW - 10, "until": NOW + 3600, "account_fp": None, "monitor_fp": None,
           "bound": False, "state": "active", "reason": None}
    v = pool._effective_view("codebuddy", rec, cur=None, cur_exec_minimax=None, cur_sig=None, ovr=ovr, monitor_fp_now=None, now=NOW)
    assert v["routing_effect"] == "unknown"
    assert v["display_pct"] == 40.0
    assert v["quota_state"] == "override_unbound"
    assert v["effective_source"] == "override"


def test_confirm_unbound_over_24h_rejected(iso_home, fp):
    # 构造一个长有效期绑定校准，失去身份后 confirm 不得变成 >24h 未绑定
    ov_path = pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"])
    write_json(ov_path, {"schema": 2, "overrides": {"codebuddy": {
        "remaining_pct": 40.0, "set_at": time.time() - 10, "until": time.time() + 48 * 3600,
        "account_fp": "a" * 16, "monitor_fp": None, "bound": True, "state": "active", "reason": None}}})
    p = run_pool_cli(["quota", "override", "confirm", "codebuddy"])
    assert p.returncode == 2  # 无凭据 → 当前身份不可证，48h 超上限拒绝


# ---------- P1-07 只读诊断与记录校验 ----------

def test_fingerprint_no_write(iso_home):
    v2 = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    p = run_pool_cli(["quota", "fingerprint", "--json"])
    assert p.returncode == 0
    assert not v2.exists()  # 只读诊断不建缓存
    assert not pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"]).exists()


def test_corrupt_record_dropped_not_crash(pool, iso_home):
    v2 = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    write_json(v2, {"schema": 2, "providers": {"minimax": {"provider": "minimax", "status": "ok"}}})  # 缺 observed_at 等
    views = pool.load_quotas(cache_only=True)  # 不得 KeyError
    assert views["minimax"]["routing_effect"] == "unknown"


# ---------- P1-08 MiniMax sources_diverged ----------

def test_minimax_sources_diverged(fp, iso_home):
    write_minimax_toml(iso_home, "EXEC-KEY", ao=True)
    write_minimax_harness(iso_home, "HARNESS-KEY")
    f = fp.identity("minimax")
    assert f.status == "sources_diverged"
    assert f.fp_full == fp.fp_from_material("minimax", "EXEC-KEY")  # 执行优先已证指纹


# ---------- P1-09 盐父目录权限 ----------

def test_salt_does_not_chmod_existing_parent(fp, iso_home, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o755)
    salt = shared / "account-fp.salt"
    os.environ["AO_ACCOUNT_FP_SALT_FILE"] = str(salt)
    fp.fp_from_material("kimi", "m")
    assert (shared.stat().st_mode & 0o777) == 0o755  # 既有父目录权限不变
    assert (salt.stat().st_mode & 0o777) == 0o600