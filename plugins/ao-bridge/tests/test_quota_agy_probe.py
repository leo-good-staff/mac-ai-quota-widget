"""G05：agy 新探针（-p /usage）分类、双桶同代、超时回收、statusline 回滚同语义。"""
from __future__ import annotations

import json
import os
import pathlib
import time

import pytest

from helpers_quota import fake_agy, fake_security, write_probes

GOOD_PAYLOAD = json.dumps({
    "quota": {
        "gemini-5h": {"remaining_fraction": 0.47, "reset_time": "2026-12-05T20:00:00Z"},
        "gemini-weekly": {"remaining_fraction": 0.9, "reset_time": "2026-12-08T08:00:00Z"},
        "3p-5h": {"remaining_fraction": 0.6, "reset_time": "2026-12-05T21:00:00Z"},
        "3p-weekly": {"remaining_fraction": 0.8, "reset_time": "2026-12-09T08:00:00Z"},
    }
})


def usage_payload(groups, status="SUCCESS"):
    return json.dumps({
        "status": status,
        "command": {"name": "usage", "data": {"groups": groups}},
    })


def test_agy_probe_usage_command_groups(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = usage_payload([
        {"name": "Gemini", "buckets": [
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.7206,
             "reset_time": "2026-12-05T20:00:00Z"},
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.9,
             "reset_time": "2026-12-08T08:00:00Z"},
        ]},
        {"name": "Claude and GPT", "buckets": [
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.6,
             "reset_time": "2026-12-05T21:00:00Z"},
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.55,
             "reset_time": "2026-12-09T08:00:00Z"},
        ]},
    ], status="success")
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    g, c = pair["agy-gemini"], pair["agy-claude"]
    assert g["status"] == "ok" and c["status"] == "ok"
    assert g["remaining_pct"] == 72.1
    assert c["remaining_pct"] == 55.0
    assert g["reset_local"] == pool._format_reset_local("2026-12-05T20:00:00Z")
    assert c["reset_local"] == pool._format_reset_local("2026-12-09T08:00:00Z")
    assert g["generation"] == c["generation"]


def test_agy_probe_usage_single_window_group_name_fallback(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = usage_payload([
        {"name": "Gemini", "buckets": [
            {"id": "unknown-g", "window": "5h", "remaining_fraction": 0.42},
        ]},
        {"name": "GPT", "buckets": [
            {"id": "unknown-c", "window": "weekly", "remaining_fraction": 0.31},
        ]},
    ])
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "ok"
    assert pair["agy-gemini"]["remaining_pct"] == 42.0
    assert pair["agy-claude"]["status"] == "ok"
    assert pair["agy-claude"]["remaining_pct"] == 31.0


def test_agy_probe_usage_missing_group_no_bucket(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = usage_payload([
        {"name": "Gemini", "buckets": [
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.5},
        ]},
    ])
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "ok"
    assert pair["agy-claude"]["status"] == "no_bucket"
    assert pair["agy-claude"]["status_class"] == "config"


def test_agy_probe_usage_out_of_range_parse_error(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = usage_payload([
        {"name": "Gemini", "buckets": [
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.5},
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 1.01},
        ]},
        {"name": "Claude", "buckets": [
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.8},
        ]},
    ])
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "parse_error"
    assert pair["agy-gemini"]["error"] == "fraction out of range"
    assert pair["agy-claude"]["status"] == "ok"


def test_agy_probe_valid_two_groups_same_generation(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, GOOD_PAYLOAD)
    write_probes(iso_home)
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert set(pair) == {"agy-gemini", "agy-claude"}
    g, c = pair["agy-gemini"], pair["agy-claude"]
    assert g["status"] == "ok" and c["status"] == "ok"
    assert g["remaining_pct"] == 47.0
    assert c["remaining_pct"] == 60.0
    assert g["generation"] == c["generation"]
    assert len(g["generation"]) == 12
    assert g["source"] == "agy -p /usage"
    argv = json.loads((bin_dir / "agy.argv.log").read_text())
    assert argv == ["-p", "/usage", "--output-format", "json"]
    env = json.loads((bin_dir / "agy.env.log").read_text())
    assert env.get("AGY_CLI_DISABLE_AUTO_UPDATE") == "true"


def test_agy_probe_invalid_json_parse_error(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "{not json")
    pair = pool._fetch_quota_agy(timeout=5.0)
    for v in pair.values():
        assert v["status"] == "parse_error"
        assert v["status_class"] == "transient"


def test_agy_probe_missing_group_no_bucket(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = json.dumps({"quota": {"gemini-5h": {"remaining_fraction": 0.5}, "gemini-weekly": {"remaining_fraction": 0.9}}})
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "ok"
    assert pair["agy-claude"]["status"] == "no_bucket"
    assert pair["agy-claude"]["status_class"] == "config"


def test_agy_probe_non_finite_parse_error(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    payload = '{"quota": {"gemini-5h": {"remaining_fraction": NaN}, "gemini-weekly": {"remaining_fraction": 0.9}, "3p-5h": {"remaining_fraction": 0.5}, "3p-weekly": {"remaining_fraction": 0.8}}}'
    fake_agy(bin_dir, payload)
    pair = pool._fetch_quota_agy(timeout=5.0)
    assert pair["agy-gemini"]["status"] == "parse_error"


def test_agy_probe_timeout_kills_and_reaps(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, GOOD_PAYLOAD, sleep_s=30.0)
    t0 = time.time()
    pair = pool._fetch_quota_agy(timeout=0.5)
    elapsed = time.time() - t0
    assert elapsed < 5.0
    for v in pair.values():
        assert v["status"] == "timeout"
        assert v["status_class"] == "transient"


def test_agy_probe_auth_required_with_probes_pass(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "", rc=1, stderr="Error: not logged in. Please log in first.")
    write_probes(iso_home, s1="pass", s1b="pass")
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    pair = pool._fetch_quota_agy(timeout=5.0)
    for v in pair.values():
        assert v["status"] == "auth_required"
        assert v["status_class"] == "auth_exec"


def test_agy_probe_auth_required_probes_fail_probe_denied(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "", rc=1, stderr="not logged in")
    write_probes(iso_home, s1="fail", s1b="pass")
    pair = pool._fetch_quota_agy(timeout=5.0)
    for v in pair.values():
        assert v["status"] == "auth_required"
        assert v["status_class"] == "probe_denied"


def test_agy_probe_other_nonzero_transient(pool, iso_home):
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "", rc=2, stderr="internal error")
    pair = pool._fetch_quota_agy(timeout=5.0)
    for v in pair.values():
        assert v["status_class"] == "transient"


def test_agy_not_installed(pool, iso_home):
    pair = pool._fetch_quota_agy(timeout=5.0)
    for v in pair.values():
        assert v["status"] == "agy_not_installed"
        assert v["status_class"] == "config"


def test_agy_statusline_rollback_same_semantics(pool, iso_home, monkeypatch):
    monkeypatch.setenv("AO_POOL_AGY_PROBE", "statusline")
    # 未安装 → 同分类
    pair = pool._fetch_quota_agy(timeout=2.0)
    for v in pair.values():
        assert v["status"] == "agy_not_installed"
    # 安装但无 quota 输出 → timeout（同退出语义）
    bin_dir = pathlib.Path(os.environ["AGY_BIN"]).parent
    fake_agy(bin_dir, "", sleep_s=10.0)
    pair2 = pool._fetch_quota_agy(timeout=0.5)
    for v in pair2.values():
        assert v["status"] == "timeout"
        assert v["status_class"] == "transient"