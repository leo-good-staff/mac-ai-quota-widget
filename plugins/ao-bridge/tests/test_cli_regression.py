"""G15（ao-pool 部分）+ C3 CLI 增量 + C3.1 公开 Schema + G14 公开出口零 16hex。

全部经子进程运行真实脚本，环境完全隔离（HOME 与覆盖变量指向 tmp_path）。
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import time

import jsonschema
import pytest

from conftest import write_json
from helpers_quota import (
    FakeAOAPI,
    fake_ao,
    fake_security,
    mk_obs,
    run_pool_cli,
    seed_v2,
    write_bailian_config,
    write_codex_auth,
    write_kimi_creds,
    write_minimax_toml,
    write_probes,
    write_workbuddy_billing,
)

HEX16 = re.compile(r"(?<![0-9a-f])[0-9a-f]{16,}(?![0-9a-f])")


@pytest.fixture()
def schema(quota_fixtures):
    return json.loads((quota_fixtures / "public_view_schema.json").read_text())


def assert_no_16hex(obj):
    def walk(o):
        if isinstance(o, str):
            assert not HEX16.search(o), f"公开层出现 16hex: {o!r}"
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)


def test_list_json_regression(iso_home, pools_file):
    p = run_pool_cli(["list", "--pools", str(pools_file), "--no-quota", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert "roles" in out and "worker" in out["roles"]
    item = out["roles"]["worker"][0]
    for key in ("channel", "provider", "model", "weight", "rotation_score", "enabled", "quota_remaining_pct", "cooldown_remaining_sec"):
        assert key in item


def test_pick_peek_no_quota_regression(iso_home, pools_file):
    p = run_pool_cli(["pick", "--role", "worker", "--pools", str(pools_file), "--peek", "--no-quota", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["model"]
    assert out["quota"]["auth_gate"] == "disabled"
    assert "command_hint" in out


def test_spawn_dry_run_no_side_effects(iso_home, pools_file):
    bin_dir = pathlib.Path(os.environ["AO_BIN"]).parent
    fake_ao(bin_dir)
    rot = pathlib.Path(os.environ["AO_POOL_ROTATION_FILE"])
    p = run_pool_cli(["spawn", "--role", "worker", "--pools", str(pools_file), "--project", "proj-x",
                      "--name", "t", "--prompt", "hello", "--no-quota", "--dry-run"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["dry_run"] is True
    assert not rot.exists()
    assert not (bin_dir / "ao.calls.log").exists()


def test_rotation_json_regression_and_new_fields(iso_home, pools_file):
    p = run_pool_cli(["rotation", "--pools", str(pools_file), "--steps", "3", "--no-quota", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert set(out["roles"]) >= {"worker"}
    role = out["roles"]["worker"]
    assert "current" in role and "next_picks" in role
    for key in ("model", "provider", "channel", "effort", "fast", "weight", "score", "eligible", "skip_reason"):
        assert key in role["current"][0]
    assert isinstance(role["current"][0]["fast"], bool)


def test_rotation_cache_only_no_fetch(iso_home, pools_file):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    from helpers_quota import fake_agy, fake_bl
    fake_agy(bin_dir, "{}")
    fake_bl(bin_dir, "{}")
    p = run_pool_cli(["rotation", "--pools", str(pools_file), "--role", "worker", "--cache-only", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    cur = out["roles"]["worker"]["current"][0]
    assert "quota_state" in cur and "routing_effect" in cur
    assert not (bin_dir / "agy.argv.log").exists()  # cache-only 不抓 agy


def test_quota_json_schema_and_hygiene(iso_home, pools_file, fp, schema):
    now = time.time()
    write_minimax_toml(iso_home, "key-K")
    write_kimi_creds(iso_home, "user-U")
    write_bailian_config(iso_home, "sess-1")
    write_workbuddy_billing(iso_home, "cookie-1")
    write_codex_auth(iso_home, "dev-1")
    write_probes(iso_home)
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    accounts = [{"active": True, "activeAccountId": "acct-A", "accountRevision": 11,
                 "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 88.0}}]
    records = {}
    with FakeAOAPI(accounts=accounts) as srv:
        os.environ["AO_API_BASE"] = srv.base
        fp_mm = fp.fp_from_material("minimax", "key-K")
        fp_kimi = fp.fp_from_material("kimi", "user-U")
        fp_bl = fp.fp_from_material("bailian", "sess-1")
        fp_wb = fp.fp_from_material("workbuddy_billing", "cookie-1\x00")
        fp_ag = fp.fp_from_material("antigravity", "u@example.com\x00cdat-1")
        info = fp.codex_account_info(ao_api_base=srv.base)
        fp_codex = info["fp"].fp_full
        sig_mm = hashlib.sha256(repr(fp.watch_signature("minimax_exec")).encode()).hexdigest()[:12]
        sig_ag = hashlib.sha256(repr(("u@example.com", "cdat-1", "mdat-1")).encode()).hexdigest()[:12]
        records["minimax"] = mk_obs("minimax", account_fp=fp_mm, exec_fp=fp_mm, probe_is_exec=True, evidence_sig=sig_mm, now=now, source="coding_plan/remains")
        records["kimi-code"] = mk_obs("kimi-code", account_fp=fp_kimi, evidence_sig=hashlib.sha256(repr(fp.watch_signature("kimi")).encode()).hexdigest()[:12], now=now, source="api.kimi.com/coding/v1/usages")
        records["kimi-code"]["last_ok"]["kimi_month_total_observed"] = False
        records["bailian"] = mk_obs("bailian", account_fp=fp_bl, evidence_sig=hashlib.sha256(repr(fp.watch_signature("bailian")).encode()).hexdigest()[:12], now=now, source="bl usage token-plan")
        records["codebuddy"] = mk_obs("codebuddy", account_fp=fp_wb, evidence_sig=hashlib.sha256(repr(fp.watch_signature("workbuddy_billing")).encode()).hexdigest()[:12], now=now, source="workbuddy.cn/billing/meter")
        records["codex"] = mk_obs("codex", account_fp=fp_codex, account_revision=11, evidence_sig=info["evidence_sig"], now=now, source="ao/agents/codex/accounts")
        for prov in ("agy-gemini", "agy-claude"):
            records[prov] = mk_obs(prov, account_fp=fp_ag, evidence_sig=sig_ag, now=now, source="agy -p /usage")
        seed_v2(iso_home, records)
        p = run_pool_cli(["quota", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["cache_file"].endswith("model-pool-quota.v2.json")
    assert out["low_threshold_pct"] == 5.0
    assert len(out["providers"]) == 7
    for rec in out["providers"]:
        jsonschema.validate(rec, schema)
        assert rec["routing_effect"] == "normal"
        assert rec["quota_state"] == "measured"
    assert_no_16hex(out)


def test_quota_fingerprint_read_only_no_salt(iso_home):
    seed_v2(iso_home, {"minimax": mk_obs("minimax", account_fp="a" * 16)})
    salt = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    p = run_pool_cli(["quota", "fingerprint", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert not salt.exists()  # read_only 不建盐
    mm = next(r for r in out["providers"] if r["provider"] == "minimax")
    assert mm["current_fp8"] is None
    assert mm["fp_status"] == "no_salt"
    assert mm["cached_fp8"] == "a" * 8
    assert_no_16hex(out)


def test_quota_set_bound_and_unbound(iso_home, fp):
    write_workbuddy_billing(iso_home, "cookie-1")
    p = run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    assert p.returncode == 0, p.stderr
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    entry = v2o["overrides"]["codebuddy"]
    assert entry["bound"] is True
    assert entry["account_fp"] == fp.fp_from_material("workbuddy_billing", "cookie-1\x00")
    assert entry["state"] == "active"


def test_quota_set_unbound_hours_zero_rejected(iso_home):
    p = run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "0"])
    assert p.returncode == 2
    p2 = run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "25"])
    assert p2.returncode == 2
    p3 = run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    assert p3.returncode == 0
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert v2o["overrides"]["codebuddy"]["bound"] is False


def test_quota_set_bound_hours_zero_allowed(iso_home, fp):
    write_workbuddy_billing(iso_home, "cookie-1")
    p = run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "0"])
    assert p.returncode == 0, p.stderr
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert v2o["overrides"]["codebuddy"]["until"] == 0.0
    assert v2o["overrides"]["codebuddy"]["bound"] is True


def test_quota_clear(iso_home, fp):
    write_workbuddy_billing(iso_home, "cookie-1")
    run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    p = run_pool_cli(["quota", "clear", "codebuddy"])
    assert p.returncode == 0
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert "codebuddy" not in v2o["overrides"]


def test_quota_override_suspend_confirm(iso_home, fp):
    write_workbuddy_billing(iso_home, "cookie-1")
    run_pool_cli(["quota", "set", "codebuddy", "40", "--hours", "2"])
    p = run_pool_cli(["quota", "override", "suspend", "--provider", "codebuddy", "--reason", "session_signal"])
    assert p.returncode == 0, p.stderr
    v2o = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert v2o["overrides"]["codebuddy"]["state"] == "suspended"
    assert v2o["overrides"]["codebuddy"]["reason"] == "session_signal"
    p2 = run_pool_cli(["quota", "override", "confirm", "codebuddy"])
    assert p2.returncode == 0, p2.stderr
    v2o2 = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_OVERRIDES_V2_FILE"]).read_text())
    assert v2o2["overrides"]["codebuddy"]["state"] == "active"
    p3 = run_pool_cli(["quota", "override", "suspend", "--provider", "bailian", "--reason", "x"])
    assert p3.returncode == 1  # 无条目


def test_quota_refresh_provider_only(iso_home, pools_file):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    from helpers_quota import fake_agy, fake_bl
    fake_agy(bin_dir, "{}")
    fake_bl(bin_dir, "{}")
    p = run_pool_cli(["quota", "--refresh", "--provider", "minimax", "--json"])
    assert p.returncode == 0, p.stderr
    assert not (bin_dir / "agy.argv.log").exists()
    p2 = run_pool_cli(["quota", "--refresh", "--provider", "nonexistent", "--json"])
    assert p2.returncode == 2


def test_watchdog_daemon_status_regression(iso_home):
    p = run_pool_cli(["watchdog", "daemon", "status", "--json"])
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert isinstance(out, dict)


def _blocked_pool(tmp_path):
    data = {"version": 1, "pools": {"worker": [
        {"channel": "ao-codex", "harness": "codex", "model": "gpt-test-sol", "effort": "high", "family": "openai", "weight": 3, "enabled": True},
        {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-hydrogen-high", "family": "gemini", "weight": 2, "enabled": True},
        {"channel": "ao-agy", "harness": "agy", "model": "claude-sonnet-5-5-high", "family": "claude", "weight": 2, "enabled": True},
    ]}}
    p = tmp_path / "BLOCKED-POOLS.json"
    p.write_text(json.dumps(data))
    return p


def test_all_blocked_hard_fail_no_side_effects(iso_home, tmp_path, fp):
    pools = _blocked_pool(tmp_path)
    bin_dir = pathlib.Path(os.environ["AO_BIN"]).parent
    fake_ao(bin_dir)
    write_probes(iso_home)
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    now = time.time()
    fp_ag = fp.fp_from_material("antigravity", "u@example.com\x00cdat-1")
    sig_ag = hashlib.sha256(repr(("u@example.com", "cdat-1", "mdat-1")).encode()).hexdigest()[:12]
    records = {}
    with FakeAOAPI(accounts=[]) as srv:
        os.environ["AO_API_BASE"] = srv.base
        info = fp.codex_account_info(ao_api_base=srv.base)
        records["codex"] = mk_obs("codex", account_fp=info["fp"].fp_full, evidence_sig=info["evidence_sig"],
                                  now=now - 10, status="no_active_account", status_class="auth_exec", remaining_pct=None, last_ok=None,
                                  source="ao/agents/codex/accounts")
        for prov in ("agy-gemini", "agy-claude"):
            records[prov] = mk_obs(prov, account_fp=fp_ag, evidence_sig=sig_ag, now=now - 10,
                                   status="auth_required", status_class="auth_exec", remaining_pct=None, last_ok=None, source="agy -p /usage")
        seed_v2(iso_home, records)
        rot = pathlib.Path(os.environ["AO_POOL_ROTATION_FILE"])
        write_json(rot, {"version": 1, "roles": {"worker": {"events": [], "last_model": "x"}}})
        rot_sha = hashlib.sha256(rot.read_bytes()).hexdigest()
        p = run_pool_cli(["pick", "--role", "worker", "--pools", str(pools), "--peek", "--json"])
        assert p.returncode == 1
        err = json.loads(p.stderr)
        assert err["error"] == "NO_AVAILABLE_MODEL"
        assert err["reason"] == "all_auth_blocked"
        assert len(err["blocked"]) == 3
        p2 = run_pool_cli(["spawn", "--role", "worker", "--pools", str(pools), "--project", "proj-x",
                           "--name", "t", "--prompt", "hi"])
        assert p2.returncode == 1
        assert hashlib.sha256(rot.read_bytes()).hexdigest() == rot_sha
        assert not (bin_dir / "ao.calls.log").exists()


def test_public_schema_rejects_16hex_and_newline(schema):
    base = {
        "provider": "minimax", "status": "ok", "status_class": "ok", "remaining_pct": 80.0,
        "display_pct": 80.0, "routing_effect": "normal", "quota_state": "measured",
        "identity_state": "bound", "account_fp8": "a" * 8, "fp_match": True, "effective_source": "probe",
    }
    jsonschema.validate(base, schema)
    bad_fp = dict(base, account_fp8="a" * 16)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_fp, schema)
    bad_nl = dict(base, account_fp8="a" * 8 + "\n")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_nl, schema)
    bad_status = dict(base, status="arbitrary free text")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_status, schema)
    bad_detail = dict(base, detail="fp 0123456789abcdef here")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_detail, schema)
    bad_measured_null = dict(base, remaining_pct=None)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad_measured_null, schema)