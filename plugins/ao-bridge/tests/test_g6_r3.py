"""G6 R3 最终收口回归：P0-04/P0-06 入口级、P1-07 类型校验。"""
from __future__ import annotations

import json
import os
import pathlib
import time
from argparse import Namespace

import pytest

from conftest import write_json
from helpers_quota import mk_obs, run_pool_cli, write_workbuddy_billing

NOW = 1796400000.0


def test_confirm_entry_snapshot_before_identity_rejects_concurrent_set(pool, iso_home, monkeypatch):
    write_workbuddy_billing(iso_home, "cookie-A")
    fpA = pool.fp.fp_from_material("workbuddy_billing", "cookie-A\x00")
    fpB = pool.fp.fp_from_material("workbuddy_billing", "cookie-B\x00")
    ov_path = pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"])
    write_json(ov_path, {"schema": 2, "overrides": {"codebuddy": {
        "remaining_pct": 40.0, "set_at": NOW - 100, "until": NOW + 3600, "account_fp": fpA,
        "monitor_fp": None, "bound": True, "state": "active", "reason": None}}})

    # 实际 confirm 入口：先取条目快照（A），再读身份；身份读取期间并发 set(B) 落盘
    def fake_read_current(**kw):
        write_workbuddy_billing(iso_home, "cookie-B")
        pool._overrides_transaction(lambda o: o.__setitem__("codebuddy", {
            "remaining_pct": 77.0, "set_at": NOW, "until": NOW + 3600, "account_fp": fpB,
            "monitor_fp": None, "bound": True, "state": "active", "reason": None}))
        return ({"codebuddy": fpA}, fpA, {"codebuddy": "s" * 12})  # 仍返回旧 A 身份

    monkeypatch.setattr(pool, "_read_current", fake_read_current)
    args = Namespace(quota_cmd="override", override_cmd="confirm", provider="codebuddy")
    rc = pool.cmd_quota(args)
    assert rc == 1  # 锁内 CAS 拒写
    final = pool._load_overrides_v2()["codebuddy"]
    assert final["account_fp"] == fpB
    assert final["remaining_pct"] == 77.0


def test_cooldown_reason_sha_redacted_at_write_and_output(iso_home):
    sha = "0123456789" * 4
    p = run_pool_cli(["cooldown", "--model", "gpt-test-sol", "--minutes", "10", "--reason", f"rate_limit {sha}"])
    assert p.returncode == 0
    assert sha not in p.stdout  # 立即输出脱敏
    cd = json.loads(pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"]).read_text())
    assert sha not in cd["gpt-test-sol"]["reason"]  # 落盘脱敏


def test_cooldown_reason_cookie_redacted(iso_home):
    p = run_pool_cli(["cooldown", "--model", "gpt-test-sol", "--minutes", "10", "--reason", "sess=abc123def456; token=xyz789uvw000"])
    assert p.returncode == 0
    assert "abc123def456" not in p.stdout
    cd = json.loads(pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"]).read_text())
    assert "abc123def456" not in cd["gpt-test-sol"]["reason"]
    assert "xyz789uvw000" not in cd["gpt-test-sol"]["reason"]


def test_quota_clear_illegal_provider_rejected(iso_home):
    evil = "0123456789abcdef0123"
    p = run_pool_cli(["quota", "clear", evil])
    assert p.returncode == 2
    assert evil not in p.stderr
    assert evil not in p.stdout


def test_last_ok_account_fp_integer_isolated(pool, iso_home):
    v2 = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    bad = mk_obs("minimax", account_fp="a" * 16, now=NOW)
    bad["last_ok"]["account_fp"] = 12345  # 非字符串 → 切片会 TypeError
    good = mk_obs("kimi-code", account_fp="b" * 16, now=NOW)
    write_json(v2, {"schema": 2, "providers": {"minimax": bad, "kimi-code": good}})
    views = pool.load_quotas(cache_only=True)  # 不抛 TypeError
    assert views["minimax"]["routing_effect"] == "unknown"  # 坏渠道隔离
    assert views["kimi-code"]["account_fp8"] == "b" * 8  # 正常渠道保留


def test_cooldown_single_key_short_cookie_redacted(iso_home):
    # 单键短值 / 含 % 的 Cookie 片段不得穿过落盘与立即输出
    for reason, secret in (("sid=abc123", "abc123"), ("pct=80%", "80%"), ("tok=x9", "x9")):
        p = run_pool_cli(["cooldown", "--model", "m1", "--minutes", "5", "--reason", reason])
        assert p.returncode == 0
        assert secret not in p.stdout
        cd = json.loads(pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"]).read_text())
        assert secret not in cd["m1"]["reason"]


def test_quota_clear_stderr_fixed_message(iso_home):
    evil = "sess=abc123def456"
    p = run_pool_cli(["quota", "clear", evil])
    assert p.returncode == 2
    assert p.stderr.strip() == "error: unknown provider"  # 固定文案，绝不回显实参
    assert "abc123def456" not in p.stderr


def test_cooldown_quoted_single_key_cookie_redacted(iso_home):
    for reason, secret in (('sid="abc"', "abc"), ("sid='xyz'", "xyz")):
        p = run_pool_cli(["cooldown", "--model", "m1", "--minutes", "5", "--reason", reason])
        assert p.returncode == 0
        assert secret not in p.stdout
        cd = json.loads(pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"]).read_text())
        assert secret not in cd["m1"]["reason"]
        assert "[redacted]" in cd["m1"]["reason"]