"""G04：C2.4 提交协议——同指纹/异指纹合并、修订号排序与重置、无归属失败丢弃、重试耗尽、锁内复核。"""
from __future__ import annotations

import json
import os
import pathlib
import time

import pytest

from helpers_quota import mk_obs, write_minimax_toml

NOW = 1796400000.0


def test_same_fp_newer_ok_overwrites(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 100, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW, remaining_pct=55.0)
    merged = pool._merge_record(old, new, NOW)
    assert merged["remaining_pct"] == 55.0
    assert merged["last_ok"]["remaining_pct"] == 55.0
    assert merged["last_ok"]["observed_at"] == NOW


def test_same_fp_older_observation_discarded(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW - 50, remaining_pct=10.0)
    new["obs_started_at"] = NOW - 60
    assert pool._merge_record(old, new, NOW) is None


def test_transient_does_not_clear_fresh_auth_exec(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 10, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None, evidence_sig="b" * 12)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW, status="timeout", status_class="transient", remaining_pct=None, last_ok=None, evidence_sig="b" * 12, error_class="timeout")
    merged = pool._merge_record(old, new, NOW)
    assert merged["status_class"] == "auth_exec"
    assert merged["status"] == "auth_invalid"
    assert merged["observed_at"] == NOW - 10  # 不续期
    assert merged["consecutive_errors"] == 1
    assert merged["error_class"] == "timeout"


def test_transient_with_changed_sig_updates(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 10, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None, evidence_sig="b" * 12)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW, status="timeout", status_class="transient", remaining_pct=None, last_ok=None, evidence_sig="f" * 12, error_class="timeout")
    merged = pool._merge_record(old, new, NOW)
    assert merged["status_class"] == "transient"


def test_same_fp_failure_keeps_old_last_ok(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 100, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW, status="http_500", status_class="transient", remaining_pct=None, error_class="http")
    merged = pool._merge_record(old, new, NOW)
    assert merged["status_class"] == "transient"
    assert merged["last_ok"]["remaining_pct"] == 80.0
    assert merged["last_ok"]["observed_at"] == NOW - 100  # 不续期


def test_codex_late_lower_revision_discarded(pool, iso_home):
    old = mk_obs("codex", account_fp="b" * 16, now=NOW, account_revision=11)
    # 迟到旧响应：返回晚（NOW+5）但发起早于 old.observed_at（NOW-10），不判重置
    late = mk_obs("codex", account_fp="a" * 16, now=NOW + 5, account_revision=10, remaining_pct=99.0)
    late["obs_started_at"] = NOW - 10
    late["identity_verified_at"] = NOW - 9
    assert pool._merge_record(old, late, NOW + 5) is None


def test_codex_revision_missing_falls_back_to_verified_at(pool, iso_home):
    old = mk_obs("codex", account_fp="b" * 16, now=NOW, account_revision=None)
    old["identity_verified_at"] = NOW
    new = mk_obs("codex", account_fp="a" * 16, now=NOW + 1, account_revision=None)
    new["identity_verified_at"] = NOW + 1
    merged = pool._merge_record(old, new, NOW + 1)
    assert merged["account_fp"] == "a" * 16
    late = mk_obs("codex", account_fp="c" * 16, now=NOW + 2, account_revision=None)
    late["identity_verified_at"] = NOW - 5
    assert pool._merge_record(old, late, NOW + 2) is None


def test_codex_revision_reset_clears_old_revision(pool, iso_home):
    old = mk_obs("codex", account_fp="a" * 16, now=NOW - 100, account_revision=50)
    new = mk_obs("codex", account_fp="a" * 16, now=NOW, account_revision=3, remaining_pct=77.0)
    new["obs_started_at"] = NOW - 1  # > old.observed_at → 判定重置
    merged = pool._merge_record(old, new, NOW)
    assert merged["account_fp"] == "a" * 16
    assert merged["remaining_pct"] == 77.0
    assert merged["account_revision"] == 3


def test_codex_revision_reset_requires_fresh_start(pool, iso_home):
    old = mk_obs("codex", account_fp="a" * 16, now=NOW, account_revision=50)
    late = mk_obs("codex", account_fp="a" * 16, now=NOW + 1, account_revision=3)
    late["obs_started_at"] = NOW - 10  # 旧响应迟到，不判重置
    late["identity_verified_at"] = NOW - 10
    assert pool._merge_record(old, late, NOW + 1) is None


def test_current_new_account_attributed_failure_overwrites_old(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 100, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp="b" * 16, now=NOW, status="auth_invalid", status_class="auth_exec", remaining_pct=None, last_ok=None, probe_is_exec=True, exec_fp="b" * 16)
    new["identity_verified_at"] = NOW
    merged = pool._merge_record(old, new, NOW)
    assert merged["account_fp"] == "b" * 16
    assert merged["status_class"] == "auth_exec"
    assert merged["last_ok"] is None  # 绝不把 A 的 last_ok 挂到 B


def test_current_new_account_success_overwrites_old(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 100, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp="b" * 16, now=NOW, remaining_pct=42.0)
    merged = pool._merge_record(old, new, NOW)
    assert merged["account_fp"] == "b" * 16
    assert merged["last_ok"]["account_fp"] == "b" * 16
    assert merged["last_ok"]["remaining_pct"] == 42.0


def test_late_other_account_failure_discarded(pool, iso_home):
    old = mk_obs("minimax", account_fp="b" * 16, now=NOW, remaining_pct=60.0)
    late = mk_obs("minimax", account_fp="a" * 16, now=NOW + 5, status="timeout", status_class="transient", remaining_pct=None)
    late["identity_verified_at"] = NOW - 50
    assert pool._merge_record(old, late, NOW + 5) is None


def test_unbound_failure_over_known_fresh_record_discarded(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 10, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp=None, now=NOW, status="timeout", status_class="transient", remaining_pct=None, last_ok=None)
    assert pool._merge_record(old, new, NOW) is None


def test_unbound_failure_without_old_record_accepted(pool, iso_home):
    new = mk_obs("minimax", account_fp=None, now=NOW, status="timeout", status_class="transient", remaining_pct=None, last_ok=None)
    merged = pool._merge_record(None, new, NOW)
    assert merged["status_class"] == "transient"


def test_unbound_failure_over_expired_record_accepted(pool, iso_home):
    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 901, remaining_pct=80.0)
    new = mk_obs("minimax", account_fp=None, now=NOW, status="timeout", status_class="transient", remaining_pct=None, last_ok=None)
    merged = pool._merge_record(old, new, NOW)
    assert merged["account_fp"] is None


def test_observe_commit_retry_exhausted_race_count(pool, iso_home, monkeypatch):
    now = time.time()
    old = mk_obs("minimax", account_fp="a" * 16, now=now - 10)
    pool._write_v2_cache({"schema": 2, "migrated_from_v1_at": None, "providers": {"minimax": old}})
    calls = []

    def fetch(**kw):
        calls.append(1)
        return None  # 归属复核两次失败

    ok = pool._observe_and_commit("minimax", fetch)
    assert ok is False
    data = pool._read_v2_cache()
    rec = data["providers"]["minimax"]
    assert rec["race_count"] == 1
    assert rec["last_race_at"] is not None
    assert rec["remaining_pct"] == 80.0  # 状态字段不变
    assert rec["observed_at"] == old["observed_at"]


def test_observe_commit_lock_stat_recheck_retries(pool, iso_home, monkeypatch):
    fp = pool.fp
    p = write_minimax_toml(iso_home, "k1")
    sig1 = fp.watch_signature("minimax")
    calls = []

    def fetch(**kw):
        calls.append(1)
        if len(calls) == 1:
            # 模拟 fp_after 之后、拿锁之前文件被改写
            p.write_text('[providers.minimax]\napi_key = "k2"\n')
            return mk_obs("minimax", account_fp="a" * 16, now=time.time(), _watch_sig=sig1)
        return mk_obs("minimax", account_fp="e" * 16, now=time.time(), remaining_pct=33.0, _watch_sig=fp.watch_signature("minimax"))

    ok = pool._observe_and_commit("minimax", fetch)
    assert ok is True
    assert len(calls) == 2
    rec = pool._read_v2_cache()["providers"]["minimax"]
    assert rec["account_fp"] == "e" * 16
    assert "_watch_sig" not in rec  # 私有校验键不落盘


def test_observe_commit_agy_pair_together(pool, iso_home, monkeypatch):
    now = time.time()
    g = "c" * 12
    pair = {
        "agy-gemini": mk_obs("agy-gemini", account_fp="a" * 16, now=now, generation=g),
        "agy-claude": mk_obs("agy-claude", account_fp="a" * 16, now=now, generation=g),
    }
    ok = pool._observe_and_commit_agy(lambda **kw: pair)
    assert ok is True
    data = pool._read_v2_cache()
    assert data["providers"]["agy-gemini"]["generation"] == g
    assert data["providers"]["agy-claude"]["generation"] == g
    # 中途换号 → 两桶一起丢弃，只计 race
    ok2 = pool._observe_and_commit_agy(lambda **kw: None)
    assert ok2 is False
    data2 = pool._read_v2_cache()
    assert data2["providers"]["agy-gemini"]["race_count"] == 1
    assert data2["providers"]["agy-claude"]["race_count"] == 1
    assert data2["providers"]["agy-gemini"]["generation"] == g


def test_merge_result_schema_valid(pool, iso_home):
    import jsonschema

    old = mk_obs("minimax", account_fp="a" * 16, now=NOW - 100)
    new = mk_obs("minimax", account_fp="a" * 16, now=NOW, remaining_pct=55.0)
    merged = pool._merge_record(old, new, NOW)
    schema = pool.V2_CACHE_SCHEMA
    jsonschema.validate({"schema": 2, "providers": {"minimax": merged}}, schema)

def test_never_carry_burst_expired_or_partial_long_windows(pool):
    for provider in ("kimi-code", "bailian"):
        for remaining, delta in ((40, 0), (40, -1), (None, 1), (40, 1)):
            common = dict(account_fp="a" * 16, source="test", remaining_pct=10)
            old = pool._base_obs(provider, "ok", "ok", now=NOW-10, **common,
                                 burst_remaining_pct=10, weekly_remaining_pct=remaining,
                                 weekly_reset_at=NOW+delta, monthly_remaining_pct=remaining,
                                 monthly_reset_at=NOW+delta, cycle_period="monthly",
                                 cycle_remaining_pct=remaining, cycle_reset_at=NOW+delta)
            new = pool._base_obs(provider, "ok", "ok", now=NOW, **common)
            merged = pool._merge_record(old, new, NOW)
            inherit = provider != "kimi-code" and remaining is not None and delta > 0
            for row in (merged, merged["last_ok"]):
                assert row["burst_remaining_pct"] is None
                for prefix in ("weekly", "monthly", "cycle"):
                    assert row[prefix+"_remaining_pct"] == (40 if inherit else None)
                    assert row[prefix+"_reset_at"] == (NOW+delta if inherit else None)
