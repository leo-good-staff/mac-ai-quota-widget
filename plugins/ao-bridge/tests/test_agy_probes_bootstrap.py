"""Antigravity 身份探针自动自举（bootstrap_agy_probes / probe-agy / ao-pool 提示）单测。"""
from __future__ import annotations

import json
import os
import pathlib
import stat
import time

import jsonschema
from conftest import write_json
from helpers_quota import (
    fake_agy,
    mk_obs,
    run_pool_cli,
    seed_v2,
    write_probes,
)


def test_missing_probes_file_remains_fail_closed(fp, iso_home):
    p = fp.probes_path()
    assert not p.exists()
    assert fp.agy_probes_passed() == (False, False)
    assert fp.agy_probes_passed(home=iso_home) == (False, False)
    assert not p.exists()


def test_probes_path_supports_no_arg_home_and_env_override(fp, tmp_path, monkeypatch):
    # 1. AO_POOL_FP_PROBES_FILE 优先
    env_p = tmp_path / "override" / "probes.json"
    monkeypatch.setenv("AO_POOL_FP_PROBES_FILE", str(env_p))
    other_home = tmp_path / "other-home"
    assert fp.probes_path() == env_p
    assert fp.probes_path(home=other_home) == env_p

    # 2. 未设环境变量时，按 home 或当前 HOME 解析
    monkeypatch.delenv("AO_POOL_FP_PROBES_FILE", raising=False)
    assert fp.probes_path(home=other_home) == other_home / ".ao/state/account-fp-probes.json"
    assert fp.probes_path() == pathlib.Path(os.environ["HOME"]) / ".ao/state/account-fp-probes.json"


def test_bootstrap_writes_0600_atomically_when_both_pass(fp, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "{}")
    p = fp.probes_path()
    assert not p.exists()

    sentinel_acct = "secret-acct@example.com"
    res = fp.bootstrap_agy_probes(
        home=iso_home,
        attrs_fn=lambda: {"acct": sentinel_acct, "cdat": "20261207010000Z", "mdat": "20261207020000Z"},
    )
    assert res["s1_agy_identity"] == "pass"
    assert res["s1b_agy_ownership"] == "pass"
    assert res["passed"] is True
    assert res["wrote"] is True
    assert res["existing"] is False
    assert p.is_file()
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert fp.agy_probes_passed() == (True, True)

    raw = p.read_text(encoding="utf-8")
    assert sentinel_acct not in raw
    data = json.loads(raw)
    assert set(data.keys()) == {"s1_agy_identity", "s1b_agy_ownership", "checked_at", "source"}
    assert data["s1_agy_identity"] == "pass"
    assert data["s1b_agy_ownership"] == "pass"
    assert data["source"] == "auto_probe"
    assert isinstance(data["checked_at"], str) and data["checked_at"].endswith("Z")


def test_bootstrap_preserves_existing_unless_forced(fp, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "{}")
    p = write_probes(iso_home, s1="fail", s1b="pass")
    manual = json.loads(p.read_text(encoding="utf-8"))
    manual["note"] = "manual-override"
    write_json(p, manual)

    res_keep = fp.bootstrap_agy_probes(
        home=iso_home,
        attrs_fn=lambda: {"acct": "u@example.com", "cdat": "c1", "mdat": "m1"},
    )
    assert res_keep["wrote"] is False
    assert res_keep["existing"] is True
    assert res_keep["s1_agy_identity"] == "fail"
    assert res_keep["s1b_agy_ownership"] == "pass"
    assert fp.agy_probes_passed() == (False, True)
    assert json.loads(p.read_text(encoding="utf-8"))["note"] == "manual-override"

    res_force = fp.bootstrap_agy_probes(
        home=iso_home,
        force=True,
        attrs_fn=lambda: {"acct": "u@example.com", "cdat": "c1", "mdat": "m1"},
    )
    assert res_force["wrote"] is True
    assert res_force["existing"] is False
    assert res_force["s1_agy_identity"] == "pass"
    assert res_force["s1b_agy_ownership"] == "pass"
    assert fp.agy_probes_passed() == (True, True)
    updated = json.loads(p.read_text(encoding="utf-8"))
    assert "note" not in updated
    assert updated["source"] == "auto_probe"


def test_bootstrap_transient_failure_does_not_lock_disk_without_force(fp, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    agy_path = fake_agy(bin_dir, "{}")
    p = fp.probes_path()

    # 1. s1=fail (如尚未登录) 且 force=False -> 不落盘
    res1 = fp.bootstrap_agy_probes(home=iso_home, attrs_fn=lambda: None)
    assert res1["s1_agy_identity"] == "fail"
    assert res1["s1b_agy_ownership"] == "pass"
    assert res1["passed"] is False
    assert res1["wrote"] is False
    assert not p.exists()
    assert fp.agy_probes_passed() == (False, False)

    # 2. s1b=fail (world-writable) 且 force=False -> 不落盘
    agy_path.chmod(0o777)
    res2 = fp.bootstrap_agy_probes(
        home=iso_home,
        attrs_fn=lambda: {"acct": "u@example.com", "cdat": "c1", "mdat": "m1"},
    )
    assert res2["s1_agy_identity"] == "pass"
    assert res2["s1b_agy_ownership"] == "fail"
    assert res2["wrote"] is False
    assert not p.exists()

    # 3. 权限恢复后再次自举 -> 自动成功落盘
    agy_path.chmod(0o755)
    res3 = fp.bootstrap_agy_probes(
        home=iso_home,
        attrs_fn=lambda: {"acct": "u@example.com", "cdat": "c1", "mdat": "m1"},
    )
    assert res3["passed"] is True
    assert res3["wrote"] is True
    assert p.is_file()
    assert fp.agy_probes_passed() == (True, True)

    # 4. force=True 时允许将 fail 结果落盘
    res4 = fp.bootstrap_agy_probes(home=iso_home, force=True, attrs_fn=lambda: {"acct": "", "cdat": "c1", "mdat": "m1"})
    assert res4["s1_agy_identity"] == "fail"
    assert res4["wrote"] is True
    assert fp.agy_probes_passed() == (False, True)


def test_ao_pool_quota_prints_hint_on_missing_probes_and_keeps_json_clean(iso_home, quota_fixtures):
    now = time.time()
    records = {
        "agy-gemini": mk_obs("agy-gemini", account_fp=None, evidence_sig=None, now=now, source="agy -p /usage", remaining_pct=77.0),
        "agy-claude": mk_obs("agy-claude", account_fp=None, evidence_sig=None, now=now, source="agy -p /usage", remaining_pct=66.0),
    }
    seed_v2(iso_home, records)

    # 人类可读表格尾部应提示初始化命令
    p_txt = run_pool_cli(["quota", "--no-agy", "--provider", "agy-gemini", "--provider", "agy-claude"])
    assert p_txt.returncode == 0, p_txt.stderr
    assert "unverified" in p_txt.stdout
    assert "ao-quota-bridge probe-agy" in p_txt.stdout

    # --json 输出必须保持纯 JSON 且过 schema 校验
    p_json = run_pool_cli(["quota", "--no-agy", "--provider", "agy-gemini", "--provider", "agy-claude", "--json"])
    assert p_json.returncode == 0, p_json.stderr
    out = json.loads(p_json.stdout)
    schema = json.loads((quota_fixtures / "public_view_schema.json").read_text(encoding="utf-8"))
    agy_recs = [rec for rec in out["providers"] if rec["provider"] in {"agy-gemini", "agy-claude"}]
    assert len(agy_recs) == 2
    for rec in out["providers"]:
        jsonschema.validate(rec, schema)
    for rec in agy_recs:
        assert rec["quota_state"] == "unverified"
