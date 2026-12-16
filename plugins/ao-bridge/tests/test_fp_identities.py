"""C1.2/C1.3 六渠道路由/执行/监视身份与 watch_signature。"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

import pytest

from helpers_quota import (
    FakeAOAPI,
    fake_security,
    write_bailian_config,
    write_codex_auth,
    write_kimi_creds,
    write_minimax_harness,
    write_minimax_toml,
    write_probes,
    write_workbuddy_billing,
)


def test_constants_contract(fp):
    assert fp.ROUTING_IDS == ("codex", "antigravity", "kimi", "bailian", "minimax", "workbuddy_billing")
    assert fp.EXEC_IDS == ("minimax_exec",)
    assert fp.MONITOR_IDS == ("codex_device", "minimax_harness", "workbuddy_chrome")
    assert fp.PROVIDER_IDENTITY["agy-gemini"] == "antigravity"
    assert fp.PROVIDER_IDENTITY["agy-claude"] == "antigravity"
    assert fp.PROVIDER_IDENTITY["codebuddy"] == "workbuddy_billing"
    assert fp.PROVIDER_MONITOR["codebuddy"] == "workbuddy_chrome"


def test_resolve_minimax_key_exec_first(fp, iso_home):
    write_minimax_toml(iso_home, "key-ao", ao=True)
    write_minimax_toml(iso_home, "key-kimi-code", ao=False)
    write_minimax_harness(iso_home, "key-harness")
    key, label = fp.resolve_minimax_key()
    assert key == "key-ao"
    assert label == "ao_kimi_toml"


def test_resolve_minimax_key_fallback_order(fp, iso_home):
    write_minimax_toml(iso_home, "key-kimi-code", ao=False)
    write_minimax_harness(iso_home, "key-harness")
    key, label = fp.resolve_minimax_key()
    assert key == "key-kimi-code"
    assert label == "kimi_code_toml"
    os.unlink(iso_home / ".kimi-code/config.toml")
    key, label = fp.resolve_minimax_key()
    assert key == "key-harness"
    assert label == "harness_yaml"


def test_resolve_minimax_key_ignores_cwd_credentials(fp, iso_home, tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    (cwd / ".credentials").mkdir(parents=True)
    (cwd / ".credentials/minimax-coding-plan.yaml").write_text("api_key: key-cwd-should-be-ignored\n")
    monkeypatch.chdir(cwd)
    key, label = fp.resolve_minimax_key()
    assert key is None


def test_minimax_exec_only_ao_toml(fp, iso_home):
    write_minimax_toml(iso_home, "key-kimi-code", ao=False)
    f = fp.identity("minimax_exec")
    assert f.fp_full is None
    assert f.status == "missing"
    write_minimax_toml(iso_home, "key-ao", ao=True)
    f = fp.identity("minimax_exec")
    assert f.fp_full == fp.fp_from_material("minimax", "key-ao")
    assert f.status == "ok"


def test_minimax_harness_monitor(fp, iso_home):
    write_minimax_harness(iso_home, "key-h")
    f = fp.identity("minimax_harness")
    assert f.fp_full == fp.fp_from_material("minimax", "key-h")


def test_kimi_jwt_user_id_and_sub_fallback(fp, iso_home):
    write_kimi_creds(iso_home, "user-123")
    f = fp.identity("kimi")
    assert f.fp_full == fp.fp_from_material("kimi", "user-123")
    assert f.status == "ok"
    # sub 兜底
    import base64
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "sub-456"}).encode()).decode().rstrip("=")
    tok = f"eyJhbGciOiJub25lIn0.{payload}.sig"
    p = iso_home / ".ao/data/kimi/credentials/kimi-code.json"
    p.write_text(json.dumps({"access_token": tok}))
    f = fp.identity("kimi")
    assert f.fp_full == fp.fp_from_material("kimi", "sub-456")


def test_kimi_dual_path_same_inode(fp, iso_home):
    p1 = write_kimi_creds(iso_home, "user-same")
    p2 = iso_home / ".kimi-code/credentials/kimi-code.json"
    p2.parent.mkdir(parents=True, exist_ok=True)
    os.link(p1, p2)
    f = fp.identity("kimi")
    assert f.status == "ok"
    assert f.fp_full == fp.fp_from_material("kimi", "user-same")


def test_kimi_dual_path_diverged(fp, iso_home):
    write_kimi_creds(iso_home, "user-A", ao=True)
    write_kimi_creds(iso_home, "user-B", ao=False)
    f = fp.identity("kimi")
    assert f.status == "paths_diverged"
    assert f.fp_full == fp.fp_from_material("kimi", "user-A")


def test_kimi_missing(fp, iso_home):
    f = fp.identity("kimi")
    assert f.fp_full is None
    assert f.status == "missing"


def test_bailian_session_ref(fp, iso_home):
    write_bailian_config(iso_home, "sess-ref-1")
    f = fp.identity("bailian")
    assert f.fp_full == fp.fp_from_material("bailian", "sess-ref-1")
    assert f.status == "ok"
    assert f.watch_sig  # config.json + oauth/ stat


def test_workbuddy_billing_material(fp, iso_home):
    write_workbuddy_billing(iso_home, "cookie-1", "bearer-1")
    f = fp.identity("workbuddy_billing")
    assert f.status == "ok"
    assert f.fp_full is not None
    write_workbuddy_billing(iso_home, "cookie-2", "bearer-1")
    f2 = fp.identity("workbuddy_billing")
    assert f2.fp_full != f.fp_full


def test_codex_identity_from_ao_response(fp, iso_home):
    accounts = [{"active": True, "activeAccountId": "acct-A", "accountRevision": 11,
                 "authentication": {"state": "authorized"}, "capacity": {"remainingPercent": 88.0}}]
    with FakeAOAPI(accounts=accounts) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
        assert info["fp"].fp_full == fp.fp_from_material("codex", "acct-A")
        assert info["account_revision"] == 11
        assert info["auth_state"] == "authorized"
        assert info["evidence_sig"] and len(info["evidence_sig"]) == 12


def test_codex_no_active_account_is_bindable_constant(fp, iso_home):
    with FakeAOAPI(accounts=[]) as srv:
        info = fp.codex_account_info(ao_api_base=srv.base)
        assert info["fp"].fp_full == fp.fp_from_material("codex", "<no-active-account>")
        assert info["fp"].status == "ok"


def test_codex_ao_unreachable(fp, iso_home):
    f = fp.identity("codex", ao_api_base="http://127.0.0.1:9", timeout=0.5)
    assert f.fp_full is None
    assert f.status == "unreachable"


def test_codex_device_reads_auth_json_readonly(fp, iso_home):
    p = write_codex_auth(iso_home, "device-acct-1")
    before = p.read_bytes()
    f = fp.identity("codex_device")
    assert f.fp_full == fp.fp_from_material("codex_device", "device-acct-1")
    assert p.read_bytes() == before


def test_codex_auth_json_zero_write_audit(fp, iso_home):
    write_codex_auth(iso_home, "device-acct-1")
    target = str(iso_home / ".codex/auth.json")
    writes = []

    def hook(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and str(args[0]) == target:
            mode = args[1] if len(args) > 1 else None
            if isinstance(mode, str) and any(c in mode for c in "wax+") or (isinstance(mode, int) and mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
                writes.append(args)
        if event in ("os.rename", "os.remove", "os.unlink") and target in [str(a) for a in args if isinstance(a, (str, bytes))]:
            writes.append(args)

    sys.addaudithook(hook)
    try:
        fp.identity("codex_device")
        fp.watch_signature("codex_device")
    finally:
        pass  # audit hook 不可移除；仅本用例内记录
    assert writes == []


def test_antigravity_s1_not_passed_is_unsupported(fp, iso_home, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("security must not run")))
    f = fp.identity("antigravity")
    assert f.fp_full is None
    assert f.status == "unsupported"
    assert calls == []


def test_antigravity_attributes_only(fp, iso_home):
    write_probes(iso_home, s1="pass", s1b="pass")
    fake_security(pathlib.Path(os.environ["AO_BIN"]).parent, "user@example.com", "20261205080000Z", "20261205090000Z")
    f = fp.identity("antigravity")
    assert f.status == "ok"
    assert f.fp_full == fp.fp_from_material("antigravity", "user@example.com\x0020261205080000Z")
    assert f.soft_sig == "20261205090000Z"
    argv = json.loads((pathlib.Path(os.environ["AO_BIN"]).parent / "security.argv.log").read_text())
    assert "-g" not in argv and "-w" not in argv
    assert "find-generic-password" in argv


def test_antigravity_cdat_change_changes_fp(fp, iso_home):
    write_probes(iso_home)
    bin_dir = pathlib.Path(os.environ["AO_BIN"]).parent
    fake_security(bin_dir, "u@example.com", "cdat-1", "mdat-1")
    f1 = fp.identity("antigravity")
    fake_security(bin_dir, "u@example.com", "cdat-2", "mdat-2")
    f2 = fp.identity("antigravity")
    assert f1.fp_full != f2.fp_full
    assert f1.soft_sig != f2.soft_sig


def test_watch_signature_stat_only(fp, iso_home, monkeypatch):
    write_minimax_toml(iso_home, "k")
    write_kimi_creds(iso_home, "u")
    write_bailian_config(iso_home, "s")
    write_workbuddy_billing(iso_home, "c")
    write_codex_auth(iso_home, "d")

    def boom(*a, **k):
        raise AssertionError("watch_signature 禁止网络/子进程")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    for iid in ("codex", "codex_device", "kimi", "bailian", "minimax", "minimax_exec", "minimax_harness", "workbuddy_billing", "workbuddy_chrome"):
        sig = fp.watch_signature(iid)
        assert isinstance(sig, tuple)
        for item in sig:
            assert len(item) == 4  # (path_label, ino, size, mtime_ns)
    assert fp.watch_signature("antigravity") == ()


def test_watch_signature_changes_on_rewrite(fp, iso_home):
    p = write_minimax_toml(iso_home, "k1")
    s1 = fp.watch_signature("minimax_exec")
    time.sleep(0.01)
    p.write_text('[providers.minimax]\napi_key = "k2"\n')
    s2 = fp.watch_signature("minimax_exec")
    assert s1 != s2


def test_redact_error(fp):
    cases = [
        ("token " + ".".join(["eyJhbGciOiJIUzI1NiJ9","eyJzdWIiOiIxMjM0NTY3ODkwIn0","abc123"]) + " expired", "eyJ"),
        ("key sk-" + "abcdefgh12345678 leaked", "sk-abcdefgh"),
        ("Authorization: Bearer " + "abcdef123456", "Bearer"),
        ("contact user@example.com now", "user@example.com"),
        ("fp 0123456789abcdef0123 here", "0123456789abcdef"),
        ("blob QWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXoxMjM0NTY= end", "QWJjZGVmZ2hpamts"),
        ("line1\nline2\r\nline3", "\n"),
    ]
    for raw, secret in cases:
        out = fp.redact_error(raw)
        assert secret not in out, out
    assert len(fp.redact_error("x" * 500)) <= 120
    assert fp.redact_error("") == ""