"""Offline tests for independent multi-account quota core."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap
import time

import pytest

from ai_quota_daemon.base import ChannelResult, ProviderPlugin
from ai_quota_daemon.cli import main
from ai_quota_daemon.providers.antigravity import AntigravityProvider
from ai_quota_daemon.providers.codex import CodexProvider
from ai_quota_daemon.runner import run_daemon, run_refresh
from ai_quota_daemon.schema import AccountQuota, ChannelQuota, GaugeWindow, SnapshotV2, utc_iso
from ai_quota_daemon.store import acquire_refresh_lock, load_snapshot, merge_channel_results, save_snapshot, snapshot_path


def _write_codex_stub(path: Path, state_file: Path) -> Path:
    """Create a real executable `codex app-server` JSON-RPC stdio stub."""
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, sys, time
        from pathlib import Path

        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        CODEX_HOME = os.environ.get("CODEX_HOME", "")

        # Record observed environment keys for isolation verification
        env_log = STATE.get("env_log")
        if env_log:
            with open(env_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{
                    "codex_home": CODEX_HOME,
                    "env_keys": sorted(os.environ.keys()),
                    "sqlite_home": os.environ.get("CODEX_SQLITE_HOME"),
                    "argv": sys.argv[1:],
                }}) + "\\n")

        def send(obj):
            sys.stdout.write(json.dumps(obj) + "\\n")
            sys.stdout.flush()

        def lookup_profile():
            profiles = STATE.get("profiles", {{}})
            if CODEX_HOME in profiles:
                return profiles[CODEX_HOME]
            return STATE.get("canary", {{"signed_in": False}})

        read_count = 0
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            method = msg.get("method")
            req_id = msg.get("id")
            if method == "initialize":
                if STATE.get("sleep_sec"):
                    time.sleep(STATE["sleep_sec"])
                prof = lookup_profile()
                send({{"jsonrpc": "2.0", "id": req_id, "result": {{"userAgent": "codex-stub/0.180.0", "codexHome": prof.get("init_home", CODEX_HOME)}}}})
            elif method == "initialized":
                continue
            elif method == "account/read":
                read_count += 1
                prof = lookup_profile()
                if prof.get("sleep_sec"):
                    time.sleep(prof["sleep_sec"])
                if prof.get("rpc_error"):
                    send({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32000, "message": prof["rpc_error"]}}}})
                    continue
                if not prof.get("signed_in", False):
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{"account": None, "requiresOpenaiAuth": True}}}})
                    continue
                step_key = "pre_account" if read_count == 1 else "post_account"
                acct_info = prof.get(step_key) or prof.get("account") or {{}}
                result = {{
                    "requiresOpenaiAuth": False,
                    "account": {{
                        "type": "chatgpt",
                        "email": acct_info.get("email", "user" + "@example.test"),
                        "planType": "pro",
                        "workspaceName": acct_info.get("org_name"),
                    }},
                }}
                if "account_id" in acct_info and acct_info["account_id"] is not None:
                    result["accountId"] = acct_info["account_id"]
                if "user_id" in acct_info and acct_info["user_id"] is not None:
                    result["userId"] = acct_info["user_id"]
                if "org_id" in acct_info and acct_info["org_id"] is not None:
                    result["orgId"] = acct_info["org_id"]
                if "workspace_id" in acct_info and acct_info["workspace_id"] is not None:
                    result["workspaceId"] = acct_info["workspace_id"]
                # Emit a harmless notification before response to test framing
                send({{"jsonrpc": "2.0", "method": "account/updated", "params": {{}}}})
                send({{"jsonrpc": "2.0", "id": req_id, "result": result}})
            elif method == "account/rateLimits/read":
                prof = lookup_profile()
                rl = prof.get("rate_limits", {{}})
                if rl.get("rpc_error"):
                    send({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32000, "message": rl["rpc_error"]}}}})
                    continue
                res = {{
                    "rateLimits": rl.get("rateLimits", {{"limitId": "codex"}}),
                }}
                if "account_id" in rl:
                    res["accountId"] = rl["account_id"]
                if "org_id" in rl:
                    res["orgId"] = rl["org_id"]
                if "workspace_id" in rl:
                    res["workspaceId"] = rl["workspace_id"]
                if "rateLimitsByLimitId" in rl:
                    res["rateLimitsByLimitId"] = rl["rateLimitsByLimitId"]
                send({{"jsonrpc": "2.0", "id": req_id, "result": res}})
            else:
                send({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": "unknown"}}}})
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_agy_stub(path: Path, args_log: Path, payload: dict) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path
        with open({str(args_log)!r}, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(sys.argv[1:]) + "\\n")
        if any(flag in sys.argv for flag in ("--app-data-dir", "--profile")):
            sys.stderr.write("error: unknown flag\\n")
            raise SystemExit(2)
        sys.stdout.write(json.dumps({payload!r}))
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_agy_multi_stub(path: Path, state_file: Path) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, stat, subprocess, sys, time
        from pathlib import Path
        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        args = sys.argv[1:]
        gemini_dir = next((a.split("=", 1)[1] for a in args if a.startswith("--gemini_dir=")), "")
        profile_dir = gemini_dir or STATE.get("default_dir", "")
        profile = STATE.get("profiles", {{}}).get(profile_dir, STATE.get("canary", {{"returncode": 1}}))
        browser = {{}}
        if STATE.get("try_open"):
            first = Path(os.environ["PATH"].split(os.pathsep)[0])
            browser = {{"browser": os.environ.get("BROWSER"), "first": str(first),
                "modes": [stat.S_IMODE(p.stat().st_mode) for p in (first, first / "open", first / "xdg-open")]}}
            if profile.get("returncode") or "/usage" in args:
                for opener in ("open", "xdg-open"):
                    subprocess.run([opener, "https://accounts.google.com/"], check=True)
        with open(STATE["args_log"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{**browser, "args": args, "gemini_dir": gemini_dir,
                "force_file": os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"),
                "gemini_home": os.environ.get("GEMINI_HOME")}}) + "\\n")
        if STATE.get("legacy") and "usage" in args:
            sys.stderr.write("unknown subcommand: usage\\n")
            raise SystemExit(2)
        for flag in profile.get("unknown_flags", []):
            if flag in args:
                sys.stderr.write("error: unknown flag " + flag + "\\n")
                raise SystemExit(2)
        if "--log-file" in args:
            log_path = Path(args[args.index("--log-file") + 1])
            log_path.write_text(profile.get("log_text", ""), encoding="utf-8")
        if profile.get("sleep_sec"):
            time.sleep(profile["sleep_sec"])
        if profile.get("returncode", 0):
            sys.stderr.write(profile.get("stderr", "not logged in") + "\\n")
            raise SystemExit(profile["returncode"])
        sys.stdout.write(json.dumps(profile["payload"]))
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _agy_payload(weekly: float = 0.8, short: float = 0.6) -> dict:
    return {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": weekly, "reset_time": "2030-01-01T00:00:00Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": short, "reset_time": "2030-01-01T00:00:00Z"},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": weekly / 2, "reset_time": "2030-01-01T00:00:00Z"},
            {"id": "3p-5h", "window": "5h", "disabled": True, "remaining_fraction": 1.0},
        ]},
    ]}}}


def _write_agy_token(directory: Path, email: str, subject: str) -> Path:
    token_dir = directory / "antigravity-acp"
    token_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    token_file = token_dir / "antigravity-oauth-token-unified"
    token_file.write_text(json.dumps({
        "id_token_email": email,
        "id_token": _jwt({"email": email, "sub": subject}),
        "access_token": "secret-" + subject,
    }), encoding="utf-8")
    token_file.chmod(0o600)
    return token_file


def _profile(account_id: str, org_id: str | None = "ws-alpha", *, week_used: int = 20, h5_used: int | None = 10,
             org_name: str | None = "Alpha Team", email: str = "person" + "@example.test") -> dict:
    acct = {"account_id": account_id, "org_id": org_id, "org_name": org_name, "email": email}
    now = int(time.time())
    rl_bucket: dict = {
        "limitId": "codex",
        "secondary": {"usedPercent": week_used, "windowDurationMins": 10080, "resetsAt": now + 86400 * 3},
    }
    if h5_used is not None:
        rl_bucket["primary"] = {"usedPercent": h5_used, "windowDurationMins": 300, "resetsAt": now + 3600 * 2}
    rl = {"account_id": account_id, "rateLimits": rl_bucket, "rateLimitsByLimitId": {"codex": rl_bucket}}
    if org_id is not None:
        rl["org_id"] = org_id
    return {"signed_in": True, "account": acct, "rate_limits": rl}


def _jwt(payload: dict) -> str:
    def enc(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'none'})}.{enc(payload)}.fixture"


def _cli(capsys, *args, code=0, secrets=()):
    rc = main([*args, "--json"])
    out = capsys.readouterr()
    assert rc == code, f"rc={rc} expected={code} out={out.out} err={out.err}"
    for secret in secrets:
        assert secret not in out.out, f"leaked {secret!r}"
    return json.loads(out.out)


def _pct(row: dict) -> float | None:
    return min((g["remaining_pct"] for g in row.get("gauges", [])), default=None)


@pytest.fixture
def codex_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "codex_a"
    dir_b = tmp_path / "codex_b"
    dir_a.mkdir(mode=0o700)
    dir_b.mkdir(mode=0o700)
    state_file = tmp_path / "codex_state.json"
    env_log = tmp_path / "codex_env.log"
    state = {
        "canary": {"signed_in": False},
        "env_log": str(env_log),
        "profiles": {
            str(dir_a.resolve()): _profile("acct-id-alpha-11111111", "ws-alpha", week_used=100, h5_used=None, email="alpha" + "@example.test"),
            str(dir_b.resolve()): _profile("acct-id-beta-22222222", "ws-beta", week_used=20, h5_used=40, email="beta" + "@example.test"),
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.delenv("AO_API_BASE", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "absent-agy"))
    # Poison ambient env to prove stripping
    monkeypatch.setenv("OPENAI_API_KEY", "sk-poison-should-not-leak")
    monkeypatch.setenv("CODEX_PROFILE", "poison-profile")

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {
        "home": home,
        "dir_a": dir_a,
        "dir_b": dir_b,
        "state": state,
        "state_file": state_file,
        "save_state": save_state,
        "env_log": env_log,
        "stub": stub,
    }


@pytest.fixture
def agy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "gemini_a"
    dir_b = tmp_path / "gemini_b"
    dir_a.mkdir(mode=0o700)
    dir_b.mkdir(mode=0o700)
    email_a = "alpha" + "@example.test"
    email_b = "beta" + "@example.test"
    token_a = _write_agy_token(dir_a, email_a, "subject-alpha")
    _write_agy_token(dir_b, email_b, "subject-beta")
    state_file = tmp_path / "agy_state.json"
    args_log = tmp_path / "agy_multi_args.log"
    state = {
        "args_log": str(args_log),
        "canary": {"returncode": 1, "stderr": "not logged in"},
        "profiles": {
            str(dir_a.resolve()): {
                "payload": _agy_payload(0.8, 0.6),
                "log_text": "applyAuthResult: email=" + email_a + "\nauthenticated successfully as " + email_a,
            },
            str(dir_b.resolve()): {
                "payload": _agy_payload(0.4, 0.2),
                "log_text": "applyAuthResult: email=" + email_b + "\nauthenticated successfully as " + email_b,
            },
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_agy_multi_stub(tmp_path / "agy", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("AGY_BIN", str(stub))

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {
        "home": home, "dir_a": dir_a, "dir_b": dir_b, "token_a": token_a,
        "email_a": email_a, "email_b": email_b, "state": state,
        "save_state": save_state, "args_log": args_log,
    }


def _register_ab(codex_env, capsys):
    res_a = _cli(
        capsys, "accounts", "add", "--provider", "codex",
        "--codex-home", str(codex_env["dir_a"]), "--alias", "Alpha",
        secrets=(str(codex_env["dir_a"]), "acct-id-alpha", "alpha" + "@example.test", "sk-poison"),
    )
    key_a = res_a["accounts"][0]["account_key"]
    res_b = _cli(
        capsys, "accounts", "add", "--provider", "codex",
        "--codex-home", str(codex_env["dir_b"]), "--alias", "Beta",
        secrets=(str(codex_env["dir_b"]), "acct-id-beta", "beta" + "@example.test", "sk-poison"),
    )
    key_b = [m["account_key"] for m in res_b["accounts"] if m["account_key"] != key_a][0]
    return key_a, key_b


def test_no_ao_launcher_and_audithook(tmp_path: Path):
    """Scenario 1: empty temp HOME without .ao/ or AO_API_BASE runs daemon with 0 .ao/ content reads or AO HTTP.

    Note: `is_forbidden_ao_path` resolves `HOME/.ao` via `Path.resolve(strict=False)` to block
    symlinked `.ao/` targets; that performs metadata-only `lstat` checks, zero file opens/reads/writes.
    """
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "codex_a"
    dir_a.mkdir(mode=0o700)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "canary": {"signed_in": False},
        "profiles": {str(dir_a.resolve()): _profile("acct-a", "ws-a", week_used=25, h5_used=10)},
    }), encoding="utf-8")
    codex_stub = _write_codex_stub(tmp_path / "codex", state_file)
    agy_log = tmp_path / "agy_args.log"
    agy_stub = _write_agy_stub(tmp_path / "agy", agy_log, {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.7}]},
            {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.4}]},
        ]}},
    })
    (tmp_path / "sitecustomize.py").write_text(textwrap.dedent(f"""\
        import os, sys
        TEMP_AO = {str((home / ".ao").resolve())!r}
        HOME_AO = {str(home / ".ao")!r}
        def audit(event, args):
            if event in ("open", "os.stat", "os.scandir", "os.listdir", "os.mkdir", "os.remove", "os.rename", "os.replace"):
                for arg in args[:2]:
                    s = str(arg)
                    if (
                        s == TEMP_AO or s.startswith(TEMP_AO + "/")
                        or s == HOME_AO or s.startswith(HOME_AO + "/")
                        or "running.json" in s or "MODEL-POOLS.json" in s or "view-selection" in s
                        or "/.ao/state/" in s or "/.ao/data/codex" in s or "/.ao/data/kimi" in s
                    ):
                        os._exit(21)
                    if s.endswith("auth.json"):
                        os._exit(22)
            if event == "socket.connect":
                os._exit(23)
        sys.addaudithook(audit)
    """), encoding="utf-8")
    env = {
        "HOME": str(home),
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(tmp_path),
        "CODEX_BIN": str(codex_stub),
        "AGY_BIN": str(agy_stub),
    }
    launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"

    def run_cli(*args):
        cp = subprocess.run([sys.executable, str(launcher), *args, "--json"], env=env,
                            capture_output=True, text=True, timeout=15, check=False)
        assert cp.returncode == 0, f"rc={cp.returncode} out={cp.stdout} err={cp.stderr}"
        return json.loads(cp.stdout)

    added = run_cli("accounts", "add", "--provider", "codex", "--codex-home", str(dir_a), "--alias", "Main")
    assert added["manage_mode"] == "local_registry"
    assert added["isolation_verified"] is True
    assert added["supports_add_remove"] is True
    key_a = added["accounts"][0]["account_key"]
    assert added["accounts"][0]["claim_digest"].startswith("v1:")
    assert "locator" not in added["accounts"][0]

    snap = run_cli("refresh-now")
    by_id = {c["id"]: c for c in snap["channels"]}
    assert _pct(by_id["codex"]["accounts"][0]) == 75.0
    assert _pct(by_id["agy-gemini"]) == 70.0 and "accounts" not in by_id["agy-gemini"]
    assert _pct(by_id["agy-claude"]) == 40.0 and "accounts" not in by_id["agy-claude"]
    assert run_cli("accounts", "alias", "--provider", "codex", "--account", key_a, "--alias", "主力")["accounts"][0]["alias"] == "主力"

    gemini_dir = tmp_path / "gemini_audit"
    email = "audit" + "@example.test"
    _write_agy_token(gemini_dir, email, "subject-audit")
    multi_state = tmp_path / "agy_audit_state.json"
    multi_state.write_text(json.dumps({
        "args_log": str(tmp_path / "agy_audit_args.log"),
        "canary": {"returncode": 1, "stderr": "not logged in"},
        "profiles": {str(gemini_dir.resolve()): {
            "payload": _agy_payload(0.66, 0.55),
            "log_text": "applyAuthResult: email=" + email,
        }},
    }), encoding="utf-8")
    env["AGY_BIN"] = str(_write_agy_multi_stub(tmp_path / "agy-multi", multi_state))
    added_agy = run_cli("accounts", "add", "--provider", "antigravity", "--gemini-dir", str(gemini_dir))
    agy_key = added_agy["accounts"][0]["account_key"]
    isolated = run_cli("refresh-now", "--provider", "antigravity", "--account", agy_key)
    isolated_channel = next(c for c in isolated["channels"] if c["id"] == "agy-gemini")
    assert _pct(isolated_channel["accounts"][0]) == 55.0


def test_codex_four_way_verification_conflicts_and_canary(codex_env, capsys):
    """Scenario 2: cross refresh, 4-way mismatch/missing clears old readings, canary leak, .ao symlink rejected."""
    key_a, key_b = _register_ab(codex_env, capsys)
    dir_a_res = str(codex_env["dir_a"].resolve())
    dir_b_res = str(codex_env["dir_b"].resolve())

    # First full refresh populates valid readings for both A and B
    snap = _cli(capsys, "refresh-now", "--provider", "codex", secrets=(dir_a_res, dir_b_res, "acct-id-alpha", "sk-poison"))
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["accounts"][0]["account_key"] == key_a and _pct(codex_ch["accounts"][0]) == 0.0
    assert codex_ch["accounts"][1]["account_key"] == key_b and _pct(codex_ch["accounts"][1]) == 60.0
    assert codex_ch["round"] == 1
    assert codex_ch["accounts"][0]["claim_digest"].startswith("v1:")
    assert codex_ch["accounts"][1]["claim_digest"].startswith("v1:")

    # Verify minimal env whitelist stripped OPENAI_* and other CODEX_*
    env_entries = [json.loads(line) for line in codex_env["env_log"].read_text().splitlines()]
    assert env_entries
    for entry in env_entries:
        keys = set(entry["env_keys"])
        assert "CODEX_HOME" in keys
        assert not any(k.startswith("OPENAI_") for k in keys)
        assert not any(k.startswith("CODEX_") and k not in ("CODEX_HOME", "CODEX_SQLITE_HOME") for k in keys)
        assert entry["argv"][0] == "app-server" and "--log-dir" in entry["argv"]
        log_dir = Path(entry["argv"][entry["argv"].index("--log-dir") + 1])
        assert "codex-runtime-" in str(log_dir) and not log_dir.exists()
        assert entry["sqlite_home"]
        if "codex-runtime-" in entry["sqlite_home"]:
            assert not Path(entry["sqlite_home"]).exists()
        else:
            assert "/accounts/codex/sqlite/" in entry["sqlite_home"]
            assert Path(entry["sqlite_home"]).is_dir()

    # Verify local-registry.json permissions and zero secrets/emails/legacy registry untouched
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    legacy_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/registry.json"
    assert reg_path.is_file() and not legacy_path.exists()
    assert stat.S_IMODE(reg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(reg_path.parent.stat().st_mode) == 0o700
    reg_text = reg_path.read_text()
    assert "@" not in reg_text and "sk-poison" not in reg_text and "acct-id-alpha" not in reg_text

    # Cross targeted refresh: B then A; neither alters the other nor advances round
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-beta-22222222", "ws-beta", week_used=10, h5_used=None)
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=50, h5_used=None)
    codex_env["save_state"]()
    after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert after_b["round"] == 1
    assert _pct(after_b["accounts"][0]) == 0.0
    assert _pct(after_b["accounts"][1]) == 90.0
    after_a = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert after_a["round"] == 1
    assert _pct(after_a["accounts"][0]) == 50.0
    assert _pct(after_a["accounts"][1]) == 90.0

    # Real Codex rateLimits responses omit accountId: account/read owns identity and the reading stays valid.
    prof = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=5, h5_used=None)
    prof["rate_limits"].pop("account_id")
    codex_env["state"]["profiles"][dir_a_res] = prof
    codex_env["save_state"]()
    r1 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r1["identity_verified"] is True and _pct(r1) == 95.0
    assert r1["error_code"] is None and r1["claim_digest"].startswith("v1:")

    # Restore A valid reading before next injection
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (2): dir A returns dir B's canonical identity -> conflict, reject & clear A, leave B intact
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-beta-22222222", "ws-beta", week_used=5, h5_used=None)
    codex_env["save_state"]()
    r2 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert r2["accounts"][0]["identity_verified"] is False and r2["accounts"][0]["gauges"] == []
    assert r2["accounts"][0]["updated_at"] is None and r2["accounts"][0]["error_code"] == "identity_unknown"
    assert _pct(r2["accounts"][1]) == 90.0

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (3): same-process pre account/read = A, post account/read = B
    prof3 = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    prof3["pre_account"] = {"account_id": "acct-id-alpha-11111111", "org_id": "ws-alpha"}
    prof3["post_account"] = {"account_id": "acct-id-beta-22222222", "org_id": "ws-beta"}
    codex_env["state"]["profiles"][dir_a_res] = prof3
    codex_env["save_state"]()
    r3 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r3["identity_verified"] is False and r3["gauges"] == [] and r3["updated_at"] is None
    assert r3["error_code"] == "identity_unknown"

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (4): rateLimits workspace/org conflicts with account/read
    prof4 = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    prof4["rate_limits"]["org_id"] = "ws-evil"
    codex_env["state"]["profiles"][dir_a_res] = prof4
    codex_env["save_state"]()
    r4 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r4["identity_verified"] is False and r4["gauges"] == [] and r4["updated_at"] is None
    assert r4["error_code"] == "identity_unknown"

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (5): empty CODEX_HOME canary unexpectedly returns authorized -> all cleared (even on targeted refresh)
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    r5_snap = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)
    r5 = r5_snap["channels"][0]
    assert r5["accounts_error"] == "isolation_unverified"
    assert len(r5["accounts"]) == 2
    assert all(not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "isolation_unverified"
               for a in r5["accounts"])
    codex_meta = {p["id"]: p for p in r5_snap["provider_registry"]}["codex"]
    assert codex_meta["isolation_verified"] is False

    # Inject (6): --codex-home pointing to ~/.ao/ via symlink -> rejected
    codex_env["state"]["canary"] = {"signed_in": False}
    codex_env["save_state"]()
    ao_target = codex_env["home"] / ".ao" / "data" / "codex-secret"
    ao_target.mkdir(parents=True)
    ao_link = codex_env["home"] / "sneaky-link"
    ao_link.symlink_to(ao_target)
    rej = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(ao_link), code=2)
    assert rej["accounts_error"] in ("forbidden_path", "invalid_codex_home")


def test_first_add_registers_default_codex_home_when_distinct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """First explicit add registers ~/.codex as codex_default if present with a distinct verified identity."""
    home = tmp_path / "home"
    default_codex = home / ".codex"
    default_codex.mkdir(parents=True, mode=0o700)
    extra_dir = tmp_path / "extra_codex"
    extra_dir.mkdir(mode=0o700)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "canary": {"signed_in": False},
        "profiles": {
            str(default_codex.resolve()): _profile("acct-default", "ws-def", week_used=50, h5_used=None),
            str(extra_dir.resolve()): _profile("acct-extra", "ws-ext", week_used=10, h5_used=None),
        },
    }), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))
    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(extra_dir))
    assert len(res["accounts"]) == 2
    assert res["accounts"][0]["is_default"] is True
    assert res["accounts"][1]["is_default"] is False
    reg = json.loads((home / ".config/ai-quota-hud/accounts/codex/local-registry.json").read_text())
    assert reg["members"][0]["locator"] == {"kind": "codex_default"}
    assert reg["members"][1]["locator"] == {"kind": "codex_home", "path": str(extra_dir.resolve())}


def test_codex_real_account_shape_uses_own_auth_json_and_strict_session_identity(codex_env, capsys):
    dir_a = codex_env["dir_a"]
    dir_a_res = str(dir_a.resolve())
    profile = _profile("unused", None, week_used=25, h5_used=10)
    profile["account"] = {
        "account_id": None,
        "user_id": "user-alpha",
        "org_id": None,
        "org_name": None,
        "email": "alpha" + "@example.test",
    }
    profile["rate_limits"].pop("account_id")
    profile["rate_limits"]["rateLimits"]["primary"]["resetsAt"] = "2030-01-01T00:00:00Z"
    profile["rate_limits"]["rateLimitsByLimitId"]["codex"]["primary"]["resetsAt"] = "2030-01-01T00:00:00Z"
    codex_env["state"]["profiles"][dir_a_res] = profile
    codex_env["save_state"]()
    auth = {
        "tokens": {
            "id_token": _jwt({
                "sub": "subject-alpha",
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "auth-account-alpha",
                    "chatgpt_user_id": "user-alpha",
                },
            }),
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
        }
    }
    (dir_a / "auth.json").write_text(json.dumps(auth), encoding="utf-8")

    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a),
                 secrets=("secret-access", "secret-refresh", "auth-account-alpha", "alpha" + "@example.test"))
    key_a = added["accounts"][0]["account_key"]
    reading = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a,
                   secrets=("secret-access", "secret-refresh", "auth-account-alpha"))["channels"][0]["accounts"][0]
    assert reading["identity_verified"] is True and _pct(reading) == 75.0
    assert next(g for g in reading["gauges"] if g["period"] == "5h")["resets_at"] == "2030-01-01T00:00:00Z"
    assert reading["claim_digest"].startswith("v1:")
    registry_text = (codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json").read_text()
    assert all(secret not in registry_text for secret in ("secret-access", "secret-refresh", "auth-account-alpha", "@"))

    profile["init_home"] = str(codex_env["dir_b"].resolve())
    codex_env["save_state"]()
    bad_home = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert bad_home["error_code"] == "identity_unknown" and bad_home["gauges"] == []

    profile["init_home"] = dir_a_res
    profile["post_account"] = dict(profile["account"], email="changed" + "@example.test")
    codex_env["save_state"]()
    changed = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert changed["error_code"] is None and changed["identity_verified"] is True and _pct(changed) == 75.0


def test_codex_auth_jwt_can_supply_identity_without_tokens_account_id(codex_env, capsys):
    dir_a = codex_env["dir_a"]
    profile = _profile("unused", None, week_used=40, h5_used=None)
    profile["account"] = {"account_id": None, "user_id": None, "org_id": None, "org_name": None}
    profile["rate_limits"].pop("account_id")
    codex_env["state"]["profiles"][str(dir_a.resolve())] = profile
    codex_env["save_state"]()
    (dir_a / "auth.json").write_text(json.dumps({"tokens": {"id_token": _jwt({
        "sub": "subject-only",
        "https://api.openai.com/auth": {"chatgpt_user_id": "jwt-user"},
    })}}), encoding="utf-8")
    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a),
                 secrets=("subject-only", "jwt-user"))
    key = added["accounts"][0]["account_key"]
    reading = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key)["channels"][0]["accounts"][0]
    assert reading["identity_verified"] is True and _pct(reading) == 60.0


def test_missing_codex_cli_never_falls_back_to_auth_json(codex_env, capsys, monkeypatch):
    """When local-registry.json exists and codex CLI disappears, fail-closed without reading ~/.codex/auth.json."""
    _register_ab(codex_env, capsys)
    auth_file = codex_env["home"] / ".codex" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(json.dumps({"tokens": {"access_token": "tok-local"}}))
    monkeypatch.setenv("CODEX_BIN", str(codex_env["home"] / "no-such-codex"))
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    ch = snap["channels"][0]
    assert ch["accounts_error"] == "source_missing"
    assert all(not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None for a in ch["accounts"])


def test_codex_sqlite_home_reused_across_refresh_and_removed_with_registration(codex_env, capsys):
    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = added["accounts"][0]["account_key"]
    _cli(capsys, "refresh-now", "--provider", "codex")
    _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)

    target = str(codex_env["dir_a"].resolve())
    entries = [json.loads(line) for line in codex_env["env_log"].read_text().splitlines()]
    target_entries = [e for e in entries if e["codex_home"] == target]
    sqlite_homes = {e["sqlite_home"] for e in target_entries}
    assert len(sqlite_homes) == 1
    sqlite_home = Path(next(iter(sqlite_homes)))
    assert sqlite_home.parent.name == "sqlite" and len(sqlite_home.name) == 12
    assert sqlite_home.parent.parent.name == "codex"
    assert stat.S_IMODE(sqlite_home.stat().st_mode) == 0o700
    assert (sqlite_home / ".initialized.json").is_file()
    log_dirs = [Path(e["argv"][e["argv"].index("--log-dir") + 1]) for e in target_entries]
    assert len(set(log_dirs)) == len(log_dirs) and all(not path.exists() for path in log_dirs)

    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)
    assert not sqlite_home.exists()
    assert codex_env["dir_a"].is_dir()


def test_codex_cold_migration_timeout_uses_cache_state_not_custom_value(codex_env):
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]["sleep_sec"] = 1.0
    codex_env["save_state"]()

    cold = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert cold["consistent_identity"] is True and cold["gauges_by_channel"]["codex"]
    warm = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert warm["consistent_identity"] is False and warm["error_code"] == "timeout"


def test_codex_cold_failure_discards_half_migration_and_recovers(codex_env):
    from ai_quota_daemon.providers import codex as codex_mod

    assert codex_mod._COLD_MIGRATION_TIMEOUT == 300.0
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    profile = codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]
    profile["rpc_error"] = "injected-unavailable"
    codex_env["save_state"]()
    failed = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert failed["consistent_identity"] is False and failed["error_code"] == "source_unavailable"
    cache_root = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/sqlite"
    assert not list(cache_root.glob("*"))

    profile.pop("rpc_error")
    codex_env["save_state"]()
    recovered = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert recovered["consistent_identity"] is True
    assert len(list(cache_root.glob("*/.initialized.json"))) == 1
    assert not list(cache_root.glob("*.stale-*"))


def test_codex_warm_failure_invalidates_marker_and_next_probe_recovers(codex_env):
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    profile = codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]
    assert adapter.fetch_account(entry, codex_env["home"], 15.0)["consistent_identity"] is True
    cache_root = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/sqlite"
    assert len(list(cache_root.glob("*/.initialized.json"))) == 1

    profile["rpc_error"] = "injected-unavailable"
    codex_env["save_state"]()
    failed = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert failed["error_code"] == "source_unavailable"
    assert not list(cache_root.glob("*/.initialized.json"))

    profile.pop("rpc_error")
    profile["sleep_sec"] = 1.0
    codex_env["save_state"]()
    recovered = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert recovered["consistent_identity"] is True


def test_codex_add_uses_config_timeout_without_holding_refresh_lock(codex_env, capsys, monkeypatch):
    config_dir = codex_env["home"] / ".config/ai-quota-hud"
    config_dir.mkdir(parents=True)
    (config_dir / "daemon-config.json").write_text(json.dumps({"provider_timeouts": {"codex": 37.0}}))
    adapter = CodexProvider.account_adapter
    original = adapter.prepare_add
    observed = {}
    def wrapped(home, spec, members, timeout):
        observed["timeout"] = timeout
        with acquire_refresh_lock(home, timeout=0.0):
            observed["probe_lock_free"] = True
        return original(home, spec, members, timeout)
    monkeypatch.setattr(adapter, "prepare_add", wrapped)
    _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    assert observed == {"timeout": 37.0, "probe_lock_free": True}


def test_agy_add_uses_config_timeout(agy_env, capsys, monkeypatch):
    config_dir = agy_env["home"] / ".config/ai-quota-hud"
    config_dir.mkdir(parents=True)
    (config_dir / "daemon-config.json").write_text(json.dumps({"provider_timeouts": {"antigravity": 70.0}}))
    adapter = AntigravityProvider.account_adapter
    original = adapter.prepare_add
    observed = []
    def wrapped(home, spec, members, timeout):
        observed.append(timeout)
        return original(home, spec, members, timeout)
    monkeypatch.setattr(adapter, "prepare_add", wrapped)
    _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", str(agy_env["dir_a"]))
    assert observed == [70.0]


def test_revocation_pipeline_fault_modes_and_login_replace(codex_env, capsys, monkeypatch):
    """Scenario 3: (a) normal remove, (b) snapshot fail + quarantine, (c) double fail, (d) registry fail retry, login swap."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    snap0 = _cli(capsys, "refresh-now", "--provider", "codex")
    assert len(snap0["channels"][0]["accounts"]) == 2
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    snap_file = snapshot_path(codex_env["home"])

    # (b) Snapshot replace fails, quarantine succeeds -> local-registry untouched, old snapshot quarantined, no resurrection
    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    reg_before = reg_path.read_bytes()
    res_b = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_b["accounts_error"] == "revocation_snapshot_failed"
    assert reg_path.read_bytes() == reg_before
    assert not snap_file.exists()
    quarantined = list(snap_file.parent.glob("quota-snapshot.corrupt-*.json"))
    assert quarantined
    monkeypatch.setattr(art, "save_snapshot", orig_save)

    # Restore snapshot and verify (c) both snapshot replace and quarantine fail -> hard error revocation_failed
    orig_save(SnapshotV2.from_dict(snap0), codex_env["home"])
    orig_replace = art.os.replace
    orig_unlink = Path.unlink

    def fail_replace(src, dst):
        if "quota-snapshot" in str(src) or "quota-snapshot" in str(dst):
            raise PermissionError("read-only dir")
        return orig_replace(src, dst)

    def fail_unlink(self, missing_ok=False):
        if "quota-snapshot.json" in str(self):
            raise PermissionError("read-only dir")
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    monkeypatch.setattr(art.os, "replace", fail_replace)
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    res_c = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_c["accounts_error"] == "revocation_failed"
    assert reg_path.read_bytes() == reg_before
    assert snap_file.exists()
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    monkeypatch.setattr(art.os, "replace", orig_replace)
    monkeypatch.setattr(Path, "unlink", orig_unlink)

    # (d) Snapshot revocation succeeds, registry commit fails -> snapshot already revoked A; retry succeeds idempotently
    orig_write = art.atomic_write_json

    def fail_reg_write(path, data, mode=0o600):
        if str(path).endswith("local-registry.json"):
            raise OSError("registry write error")
        return orig_write(path, data, mode=mode)

    monkeypatch.setattr(art, "atomic_write_json", fail_reg_write)
    res_d = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_d["accounts_error"] == "revocation_registry_failed"
    snap_after_d = json.loads(snap_file.read_text())
    assert [a["account_key"] for a in snap_after_d["channels"][0]["accounts"]] == [key_b]
    assert reg_path.read_bytes() == reg_before  # A still in registry for idempotent retry
    monkeypatch.setattr(art, "atomic_write_json", orig_write)

    # Retry succeeds cleanly; external CODEX_HOME dir_a MUST NOT be deleted
    res_a_ok = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)
    assert res_a_ok["accounts_error"] is None
    assert [a["account_key"] for a in res_a_ok["accounts"]] == [key_b]
    assert res_a_ok["accounts"][0]["is_default"] is True
    assert codex_env["dir_a"].is_dir()

    # After removal, targeted refresh on B or failing refresh MUST NOT resurrect A
    snap_after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert [a["account_key"] for a in snap_after_b["accounts"]] == [key_b]

    # Login replacement: dir_b switches from Beta to Gamma (brand new identity)
    dir_b_res = str(codex_env["dir_b"].resolve())
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-gamma-33333333", "ws-gamma", week_used=15, h5_used=None)
    codex_env["save_state"]()
    replaced = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    by_key = {a["account_key"]: a for a in replaced["accounts"]}
    assert key_b in by_key
    assert by_key[key_b]["error_code"] == "account_missing"
    assert by_key[key_b]["identity_verified"] is False and by_key[key_b]["gauges"] == []
    assert by_key[key_b]["updated_at"] is None and by_key[key_b]["claim_digest"] is None
    assert by_key[key_b]["gen"] == 2
    new_keys = [k for k in by_key if k != key_b]
    assert len(new_keys) == 1
    gamma = by_key[new_keys[0]]
    assert gamma["alias"] == "" and gamma["identity_verified"] is True and _pct(gamma) == 85.0
    assert gamma["is_default"] is True


def test_upgrade_rollback_reupgrade_preserves_legacy_and_local_files(codex_env, capsys):
    """Scenario 3d: legacy registry.json is never modified; local-registry.json stays separate and lossless."""
    legacy_dir = codex_env["home"] / ".config/ai-quota-hud/accounts/codex"
    legacy_dir.mkdir(parents=True, mode=0o700)
    legacy_reg = legacy_dir / "registry.json"
    legacy_payload = {
        "version": 1,
        "members": [
            {
                "account_key": "acc_112233445566",
                "alias": "OldAO",
                "source_kind": "ao_managed",
                "external_ref": "ao-ref-old-12345",
                "org_id": "old-org",
                "org_name": "Old Org",
                "account_fp8": "deadbeef",
                "identity_verified": True,
                "is_default": True,
                "gen": 1,
                "state": "active",
                "created_at": "2026-12-01T00:00:00Z",
            }
        ],
    }
    legacy_bytes = (json.dumps(legacy_payload, indent=2) + "\n").encode("utf-8")
    legacy_reg.write_bytes(legacy_bytes)
    legacy_reg.chmod(0o600)

    legacy_sel_dir = codex_env["home"] / ".config/ai-quota-hud/view-selection"
    legacy_sel_dir.mkdir(parents=True, mode=0o700)
    legacy_sel = legacy_sel_dir / "codex.json"
    legacy_sel_bytes = json.dumps({"version": 1, "account_key": "acc_112233445566"}).encode("utf-8")
    legacy_sel.write_bytes(legacy_sel_bytes)

    # Upgrade to independent multi-account mode and register native Codex accounts
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")

    # Legacy files remain byte-for-byte identical
    assert legacy_reg.read_bytes() == legacy_bytes
    assert legacy_sel.read_bytes() == legacy_sel_bytes
    assert not (legacy_dir / "registry.lock").exists()

    # Rollback simulation: legacy reader strictly checks source_kind == "ao_managed"
    old_data = json.loads(legacy_reg.read_text())
    assert old_data["version"] == 1
    assert all(m["source_kind"] == "ao_managed" for m in old_data["members"])

    # Re-upgrade: native accounts, aliases, keys still intact
    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert {a["account_key"]: a["alias"] for a in listed["accounts"]} == {key_a: "Alpha", key_b: "Beta"}


def _register_agy_ab(agy_env, capsys):
    added_a = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_a"]), "--alias", "Alpha")
    key_a = added_a["accounts"][0]["account_key"]
    added_b = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_b"]), "--alias", "Beta")
    key_b = next(a["account_key"] for a in added_b["accounts"] if a["account_key"] != key_a)
    return key_a, key_b


def _agy_isolation_verified(home):
    snapshot = json.loads(snapshot_path(home).read_text())
    return next(p["isolation_verified"] for p in snapshot["provider_registry"] if p["id"] == "antigravity")


@pytest.fixture
def verified_agy(agy_env, capsys):
    keys = _register_agy_ab(agy_env, capsys)
    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity")
    assert _agy_isolation_verified(agy_env["home"]) is True
    channels = {c["id"]: c for c in snapshot["channels"] if c["provider"] == "antigravity"}
    assert set(channels) == {"agy-gemini", "agy-claude"}
    for channel in channels.values():
        assert channel["status"] == "ok"
        assert {a["account_key"] for a in channel["accounts"] if a["gauges"]} == set(keys)
    return channels


class _FastCodex(CodexProvider):
    def detect(self, home):
        return True

    def fetch(self, home, timeout):
        time.sleep(0.05)
        return [ChannelResult.ok("codex", [GaugeWindow("周", 10080, 55.0)])]


def test_agy_isolation_survives_fast_poll(agy_env, verified_agy):
    home = agy_env["home"]
    fast = _FastCodex()
    result = run_refresh(home, plugins=[fast], registry_plugins=[fast, AntigravityProvider()],
                         scheduled=True, lock_checker=lambda: False)
    assert next(c for c in result.channels if c.id == "codex").status == "ok"
    assert _agy_isolation_verified(home) is True
    channels = load_snapshot(home).to_dict()["channels"]
    assert {c["id"]: c for c in channels if c["provider"] == "antigravity"} == verified_agy


def test_agy_isolation_survives_stream_while_canary_pending(agy_env, verified_agy):
    import io
    from ai_quota_daemon.providers.kimi import KimiProvider

    home = agy_env["home"]
    agy_env["state"]["canary"]["sleep_sec"] = 0.3
    agy_env["save_state"]()
    observed = []

    class Progress(io.StringIO):
        def write(self, line):
            event = json.loads(line)
            observed.append((event.get("provider", event["event"]), _agy_isolation_verified(home)))
            return super().write(line)

    # Unconfigured Kimi triggers the initial write before either fetch completes.
    run_refresh(home, plugins=[_FastCodex(), AntigravityProvider(), KimiProvider()], stream=True,
                out_stream=Progress(), lock_checker=lambda: False)
    assert observed == [("start", True), ("codex", True), ("antigravity", True), ("done", True)]


def test_agy_isolation_requires_prior_snapshot_verification(agy_env, capsys):
    home = agy_env["home"]
    _register_agy_ab(agy_env, capsys)
    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False


@pytest.mark.parametrize("case", ["corrupt", "empty", "all_missing", "one_unverified"])
def test_agy_isolation_rejects_stale_verification_after_registry_change(agy_env, verified_agy, case):
    from ai_quota_daemon.account_registry import edit_local_members, local_registry_path

    home = agy_env["home"]
    path = local_registry_path(home, "antigravity")
    if case == "corrupt":
        path.write_text("{")
    else:
        with edit_local_members(path, home=home) as members:
            if case == "empty":
                members.clear()
            elif case == "all_missing":
                for member in members:
                    member["state"] = "account_missing"
            else:
                members[0]["state"] = "isolation_unverified"

    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False


def test_agy_isolation_failed_canary_stays_unverified_after_partial_poll(agy_env, verified_agy):
    home = agy_env["home"]
    agy_env["state"]["canary"] = {"returncode": 0, "payload": _agy_payload()}
    agy_env["save_state"]()
    run_refresh(home, provider_filter="antigravity", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False
    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False
    for channel in load_snapshot(home).channels:
        if channel.id in verified_agy:
            assert channel.accounts_error == "isolation_unverified"
            assert not channel.gauges and all(not a.gauges for a in channel.accounts)


@pytest.mark.parametrize("legacy", [False, True])
def test_agy_quota_probes_never_open_browser(agy_env, tmp_path, monkeypatch, capsys, legacy):
    opened = tmp_path / "opened"
    for name in ("open", "xdg-open"):
        opener = tmp_path / name
        opener.write_text(f'#!/bin/sh\necho {name} >> "{opened}"\n')
        opener.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("BROWSER", "open")
    target = str(agy_env["dir_a"].resolve())
    state = agy_env["state"]
    state.update(try_open=True, legacy=legacy, default_dir=target)
    state["canary"]["stderr"] = "Please sign in to view account usage"
    if legacy:
        state["profiles"][target]["unknown_flags"] = ["--vmodule=http_helpers=2"]
    agy_env["save_state"]()

    provider = AntigravityProvider()
    anonymous = provider.fetch(agy_env["home"], 5.0)
    assert [r.gauges[0].remaining_pct for r in anonymous] == [80.0, 40.0]
    added = _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", target)
    assert added["isolation_verified"] is True
    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity")
    channels = {ch["id"]: ch for ch in snapshot["channels"]}
    assert [channels[cid]["accounts"][0]["gauges"][0]["remaining_pct"]
            for cid in ("agy-gemini", "agy-claude")] == [80.0, 40.0]
    assert not opened.exists(), opened.read_text()
    assert os.environ["PATH"] == str(tmp_path) and os.environ["BROWSER"] == "open"

    calls = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    for call in calls:
        assert call["browser"] == "/usr/bin/true"
        assert call["modes"] == [0o700, 0o755, 0o755]
        assert not Path(call["first"]).exists()
    usage = ["usage", "--output-format", "json"]
    anonymous_args = [c["args"] for c in calls if not c["gemini_dir"]]
    assert anonymous_args == ([usage, ["-p", "/usage", "--output-format", "json"]] if legacy else [usage])
    isolated = [c for c in calls if c["gemini_dir"]]
    for is_target in (False, True):
        probes = [c for c in isolated if (c["gemini_dir"] == target) == is_target]
        commands = []
        for call in probes:
            args = call["args"][1:]
            if "--log-file" in args:
                assert args[0] == "--log-file"
                args = ["--log-file", *args[2:]]
            commands.append(args)
        verbose = ["--log-file", "--vmodule=http_helpers=2"]
        expected = [verbose + usage]
        if legacy:
            fallback = ["--print", "/usage", "--output-format", "json"]
            expected.extend([["--log-file", *usage], usage, verbose + fallback])
            if is_target:
                expected.append(fallback)
        assert commands == expected * 2  # Both add and refresh probe the canary and the account.


def test_agy_isolated_multi_account_refresh_and_token_precheck(agy_env, capsys):
    secrets = (agy_env["email_a"], agy_env["email_b"], "subject-alpha", "subject-beta", "secret-subject")
    added_a = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_a"]), "--alias", "Alpha", secrets=secrets)
    assert added_a["quota_scope"] == "multi_isolated" and added_a["supports_add_remove"] is True
    key_a = added_a["accounts"][0]["account_key"]
    added_b = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_b"]), secrets=secrets)
    key_b = next(a["account_key"] for a in added_b["accounts"] if a["account_key"] != key_a)

    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity", secrets=secrets)
    channels = {c["id"]: c for c in snapshot["channels"]}
    for cid, weekly, short in (("agy-gemini", 80.0, 60.0), ("agy-claude", 40.0, None)):
        accounts = {a["account_key"]: a for a in channels[cid]["accounts"]}
        gauges = {g["period"]: g["remaining_pct"] for g in accounts[key_a]["gauges"]}
        assert gauges == ({"周": weekly, "5h": short} if short is not None else {"周": weekly})
        assert accounts[key_a]["identity_verified"] is True
        assert accounts[key_a]["claim_digest"].startswith("v1:")
        assert accounts[key_b]["identity_verified"] is True

    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    target_calls = [i for i in invocations if i["gemini_dir"] == str(agy_env["dir_a"].resolve())]
    assert target_calls
    for call in target_calls:
        args = call["args"]
        assert args[0] == "--gemini_dir=" + str(agy_env["dir_a"].resolve())
        assert "--gemini-dir" not in args and args[-3:] == ["usage", "--output-format", "json"]
        assert call["force_file"] == "true" and call["gemini_home"] == str(agy_env["dir_a"].resolve())
        if "--log-file" in args:
            assert not Path(args[args.index("--log-file") + 1]).exists()

    registry_path = agy_env["home"] / ".config/ai-quota-hud/accounts/antigravity/local-registry.json"
    registry_text = registry_path.read_text()
    assert stat.S_IMODE(registry_path.stat().st_mode) == 0o600
    assert '"locator": {' in registry_text and '"kind": "gemini_dir"' in registry_text
    assert all(secret not in registry_text for secret in secrets)
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity",
                  secrets=("subject-alpha", "subject-beta", "secret-subject"))
    assert all("locator" not in account for account in listed["accounts"])
    assert {a["account_key"]: (a["email"], a["readonly"]) for a in listed["accounts"]} == {
        key_a: (agy_env["email_a"], False), key_b: (agy_env["email_b"], False),
    }

    before = len(invocations)
    agy_env["token_a"].unlink()
    started = time.monotonic()
    blocked = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    elapsed = time.monotonic() - started
    after_invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    assert elapsed < 5.0
    assert len([i for i in after_invocations if i["gemini_dir"] == str(agy_env["dir_a"].resolve())]) == len(target_calls)
    assert "accounts" in blocked, blocked
    account_a = next(a for a in blocked["accounts"] if a["account_key"] == key_a)
    assert account_a["error_code"] == "auth_blocked" and account_a["gauges"] == []
    assert account_a["identity_verified"] is False and account_a["updated_at"] is None
    account_b = next(a for a in blocked["accounts"] if a["account_key"] == key_b)
    assert account_b["identity_verified"] is True and account_b["gauges"]
    assert blocked["round"] == channels["agy-gemini"]["round"]
    assert len(after_invocations) >= before


def test_agy_identity_mismatch_relogin_removal_and_duplicate_rejection(agy_env, capsys):
    key_a, key_b = _register_agy_ab(agy_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "antigravity")
    dir_a = str(agy_env["dir_a"].resolve())

    agy_env["state"]["profiles"][dir_a]["log_text"] = "applyAuthResult: email=" + agy_env["email_b"]
    agy_env["save_state"]()
    mismatch = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    reading_a = next(a for a in mismatch["accounts"] if a["account_key"] == key_a)
    assert reading_a["error_code"] == "identity_unknown" and reading_a["gauges"] == []
    assert reading_a["identity_verified"] is False and reading_a["claim_digest"] is None

    new_email = "gamma" + "@example.test"
    agy_env["state"]["profiles"][dir_a]["log_text"] = "authenticated successfully as " + new_email
    agy_env["save_state"]()
    _write_agy_token(agy_env["dir_a"], new_email, "subject-gamma")
    replaced = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity")["channels"] if c["id"] == "agy-gemini")
    by_key = {a["account_key"]: a for a in replaced["accounts"]}
    assert by_key[key_a]["error_code"] == "account_missing" and by_key[key_a]["gauges"] == []
    assert by_key[key_a]["gen"] == 2 and by_key[key_a]["identity_verified"] is False
    new_key = next(k for k in by_key if k not in (key_a, key_b))
    assert by_key[new_key]["identity_verified"] is True and by_key[new_key]["gauges"]
    assert by_key[key_b]["identity_verified"] is True and by_key[key_b]["gauges"]

    removed = _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", key_b)
    assert key_b not in {a["account_key"] for a in removed["accounts"]}
    disk = next(c for c in load_snapshot(agy_env["home"]).to_dict()["channels"] if c["id"] == "agy-gemini")
    assert key_b not in {a["account_key"] for a in disk["accounts"]}
    assert agy_env["dir_b"].is_dir()

    _write_agy_token(agy_env["dir_b"], new_email, "subject-gamma")
    agy_env["state"]["profiles"][str(agy_env["dir_b"].resolve())] = {
        "payload": _agy_payload(0.4, 0.2),
        "log_text": "applyAuthResult: email=" + new_email,
    }
    agy_env["save_state"]()
    duplicate = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                     "--gemini-dir", str(agy_env["dir_b"]), code=2)
    assert duplicate["accounts_error"] == "identity_conflict"


def test_agy_unknown_flag_fallback_duplicate_group_and_canary_leak(agy_env, capsys):
    key_a, key_b = _register_agy_ab(agy_env, capsys)
    dir_a = str(agy_env["dir_a"].resolve())
    dir_b = str(agy_env["dir_b"].resolve())
    agy_env["state"]["profiles"][dir_a]["unknown_flags"] = ["--vmodule=http_helpers=2", "--log-file"]
    agy_env["save_state"]()
    refreshed = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    assert next(a for a in refreshed["accounts"] if a["account_key"] == key_a)["identity_verified"] is True
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    last_a = [i for i in invocations if i["gemini_dir"] == dir_a][-1]
    assert "--log-file" not in last_a["args"] and "--vmodule=http_helpers=2" not in last_a["args"]

    agy_env["state"]["profiles"][dir_a].pop("unknown_flags")
    agy_env["state"]["profiles"][dir_a]["log_text"] = "applyAuthResult: email=" + agy_env["email_b"]
    agy_env["save_state"]()
    _write_agy_token(agy_env["dir_a"], agy_env["email_b"], "subject-beta")
    duplicate = _cli(capsys, "refresh-now", "--provider", "antigravity")
    duplicate_channel = next(c for c in duplicate["channels"] if c["id"] == "agy-gemini")
    assert all(a["error_code"] == "identity_unknown" and not a["gauges"] for a in duplicate_channel["accounts"])
    assert {p["id"]: p for p in duplicate["provider_registry"]}["antigravity"]["isolation_verified"] is False

    agy_env["state"]["canary"] = {"returncode": 0, "payload": _agy_payload()}
    agy_env["save_state"]()
    leaked = _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_b)
    leaked_channel = next(c for c in leaked["channels"] if c["id"] == "agy-gemini")
    assert leaked_channel["accounts_error"] == "isolation_unverified"
    assert all(a["error_code"] == "isolation_unverified" and not a["gauges"] for a in leaked_channel["accounts"])
    assert leaked_channel["round"] == duplicate_channel["round"]


def test_agy_keychain_only_default_add_refresh_and_first_add_auto_registration(agy_env, capsys):
    default_dir = agy_env["home"] / ".gemini"
    default_dir.mkdir(mode=0o700)
    default_email = "keychain" + "@example.test"
    assert not any(default_dir.rglob("antigravity-oauth-token*"))
    agy_env["state"]["profiles"][str(default_dir.resolve())] = {
        "payload": _agy_payload(0.75, 0.5),
        "log_text": "applyAuthResult: email=" + default_email,
    }
    agy_env["state"]["default_dir"] = str(default_dir.resolve())
    agy_env["save_state"]()

    added = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                 "--gemini-dir", str(default_dir), secrets=(default_email,))
    key = added["accounts"][0]["account_key"]
    refreshed = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity")["channels"] if c["id"] == "agy-gemini")
    reading = next(a for a in refreshed["accounts"] if a["account_key"] == key)
    assert reading["identity_verified"] is True and _pct(reading) == 50.0
    assert reading["claim_digest"].startswith("v1:")
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    default_calls = [i for i in invocations if not i["gemini_dir"]]
    assert default_calls and all(i["force_file"] is None for i in default_calls)

    _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", key)
    auto = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                "--gemini-dir", str(agy_env["dir_a"]), secrets=(default_email,))
    assert len(auto["accounts"]) == 2
    assert auto["accounts"][0]["is_default"] is True


def test_agy_first_add_registers_distinct_default_and_rejects_ao_symlink(agy_env, capsys):
    default_dir = agy_env["home"] / ".gemini"
    default_email = "default" + "@example.test"
    _write_agy_token(default_dir, default_email, "subject-default")
    agy_env["state"]["profiles"][str(default_dir.resolve())] = {
        "payload": _agy_payload(0.9, 0.7),
        "log_text": "applyAuthResult: email=" + default_email,
    }
    agy_env["state"]["default_dir"] = str(default_dir.resolve())
    agy_env["save_state"]()
    added = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                 "--gemini-dir", str(agy_env["dir_a"]), secrets=(default_email, "subject-default"))
    assert len(added["accounts"]) == 2 and added["accounts"][0]["is_default"] is True
    registry_path = agy_env["home"] / ".config/ai-quota-hud/accounts/antigravity/local-registry.json"
    members = json.loads(registry_path.read_text())["members"]
    assert members[0]["locator"] == {"kind": "gemini_default"}
    assert members[1]["locator"] == {"kind": "gemini_dir", "path": str(agy_env["dir_a"].resolve())}
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    default_calls = [i for i in invocations if not i["gemini_dir"]]
    assert default_calls and all(i["force_file"] is None for i in default_calls)
    assert all(not any(a.startswith("--gemini_dir=") for a in i["args"]) for i in default_calls)

    ao_target = agy_env["home"] / ".ao" / "private-gemini"
    ao_target.mkdir(parents=True)
    link = agy_env["home"] / "gemini-link"
    link.symlink_to(ao_target)
    rejected = _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", str(link), code=2)
    assert rejected["accounts_error"] == "forbidden_path"


def test_agy_anonymous_dual_buckets_and_no_history_carry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Without local-registry.json AGY keeps anonymous dual buckets and drops all prior account history."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("AO_API_BASE", "http://127.0.0.1:9999")

    # Pre-seed legacy view-selection, legacy registry.json, and old multi-account snapshot with 5h window
    cfg_dir = home / ".config/ai-quota-hud"
    sel_dir = cfg_dir / "view-selection"
    sel_dir.mkdir(parents=True, mode=0o700)
    sel_gem = sel_dir / "agy-gemini.json"
    sel_cla = sel_dir / "agy-claude.json"
    sel_gem.write_text('{"version":1,"account_key":"acc_old000000001"}')
    sel_cla.write_text('{"version":1,"account_key":"acc_old000000001"}')
    gem_bytes, cla_bytes = sel_gem.read_bytes(), sel_cla.read_bytes()

    leg_reg_dir = cfg_dir / "accounts/antigravity"
    leg_reg_dir.mkdir(parents=True, mode=0o700)
    leg_reg = leg_reg_dir / "registry.json"
    leg_reg.write_text(json.dumps({"version": 1, "members": [{"account_key": "acc_old000000001", "source_kind": "ao_managed"}]}))
    leg_reg_bytes = leg_reg.read_bytes()

    old_acc = AccountQuota(
        account_key="acc_old000000001", alias="Old", source_kind="ao_managed",
        org_id=None, org_name=None, account_fp8="deadbeef", identity_verified=True,
        is_default=True, gen=1, status="ok", error_code=None, updated_at=utc_iso(),
        gauges=[GaugeWindow("周", 10080, 12.0, "2030-01-01T00:00:00Z"),
                GaugeWindow("5h", 300, 34.0, "2030-01-01T00:00:00Z")],
    )
    old_snap = SnapshotV2(
        generated_at=utc_iso(),
        auto_refresh={"enabled": True, "screen_locked": False},
        channels=[
            ChannelQuota(id="agy-gemini", provider="antigravity", name="Gemini", detected=True,
                         status="ok", updated_at=utc_iso(), gauges=list(old_acc.gauges), accounts=[old_acc]),
            ChannelQuota(id="agy-claude", provider="antigravity", name="Claude", detected=True,
                         status="ok", updated_at=utc_iso(), gauges=list(old_acc.gauges), accounts=[old_acc]),
        ],
    )
    save_snapshot(old_snap, home)

    args_log = tmp_path / "agy_args.log"
    agy_stub = _write_agy_stub(tmp_path / "agy", args_log, {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.88}]},
            {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.55}]},
        ]}},
    })
    monkeypatch.setenv("AGY_BIN", str(agy_stub))

    snap = _cli(capsys, "refresh-now", "--provider", "antigravity")
    by_id = {c["id"]: c for c in snap["channels"]}
    for cid, expected_pct in (("agy-gemini", 88.0), ("agy-claude", 55.0)):
        ch = by_id[cid]
        assert "accounts" not in ch and "account_key" not in ch
        assert [(g["period"], g["remaining_pct"]) for g in ch["gauges"]] == [("周", expected_pct)]

    # Verify CLI never passed --app-data-dir or --profile
    invocations = [json.loads(line) for line in args_log.read_text().splitlines()]
    assert invocations == [["usage", "--output-format", "json"]]

    # Legacy files left intact
    assert sel_gem.read_bytes() == gem_bytes
    assert sel_cla.read_bytes() == cla_bytes
    assert leg_reg.read_bytes() == leg_reg_bytes

    # Multi-account capability is declared, but absent registry keeps the anonymous fetch path.
    meta = {p["id"]: p for p in snap["provider_registry"]}["antigravity"]
    assert meta["quota_scope"] == "multi_isolated"
    assert meta["manage_mode"] == "local_registry"
    assert meta["isolation_verified"] is False
    assert meta["supports_add_remove"] is True

    add_res = _cli(capsys, "accounts", "add", "--provider", "antigravity", code=2)
    assert add_res["accounts_error"] == "invalid_gemini_dir"
    assert add_res["quota_scope"] == "multi_isolated"
    assert add_res["isolation_verified"] is False
    rm_res = _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", "acc_old000000001", code=2)
    assert rm_res["accounts_error"] == "account_missing"


def test_store_merge_prunes_removed_accounts_and_rejects_corrupt_local_registry(codex_env, capsys):
    """merge_channel_results prunes removed/replaced accounts against active registry and corrupt registry fails closed."""
    key_a, key_b = _register_ab(codex_env, capsys)
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    active = {"codex": {key_b: {"gen": 1, "state": "active"}}}
    merged = merge_channel_results(
        snap,
        [],
        active_accounts_by_provider=active,
    )
    codex_ch = next(c for c in merged.channels if c.id == "codex")
    assert [a.account_key for a in codex_ch.accounts] == [key_b]

    # Corrupt local-registry.json must fail-closed with registry_invalid and clear gauges
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_path.write_text("{corrupt", encoding="utf-8")
    auth_file = codex_env["home"] / ".codex/auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(json.dumps({"tokens": {"access_token": "tok-should-not-be-used"}}))
    bad = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    assert bad["accounts_error"] == "registry_invalid"
    assert bad["gauges"] == []
    assert all(not a["identity_verified"] and a["gauges"] == [] for a in bad["accounts"])


def test_single_unregistered_codex_keeps_legacy_channel_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Without local-registry.json, Codex direct wham/usage output stays byte-compatible with legacy ChannelQuota."""
    import io

    home = tmp_path / "home"
    auth = home / ".codex/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"tokens": {"access_token": "tok-single"}}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _Resp(json.dumps({
            "rate_limit": {"secondary_window": {"used_percent": 30, "limit_window_seconds": 604800}}
        }).encode()),
    )
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert set(ch) == {
        "id", "name", "provider", "detected", "status", "error_code", "updated_at", "gauges", "credits",
    }
    assert _pct(ch) == 70.0
    assert not (home / ".config/ai-quota-hud/accounts").exists()


def test_accounts_default_updates_snapshot_without_touching_codex_auth(codex_env, capsys):
    """accounts default updates local-registry.json and snapshot projection only, never ~/.codex."""
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    res = _cli(capsys, "accounts", "default", "--provider", "codex", "--account", key_b)
    assert res["accounts_error"] is None
    assert {a["account_key"]: a["is_default"] for a in res["accounts"]} == {key_a: False, key_b: True}
    snap = load_snapshot(codex_env["home"]).to_dict()
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["account_key"] == key_b and _pct(codex_ch) == 60.0
    assert not (codex_env["home"] / ".codex/auth.json").exists()


def test_add_duplicate_identity_and_timeout_and_claim_digest_validation(codex_env, tmp_path: Path, capsys):
    """Reject cross-dir duplicate identity on add, enforce claim_digest format, and clean up timed-out app-server."""
    _register_ab(codex_env, capsys)
    dir_c = tmp_path / "codex_c"
    dir_c.mkdir(mode=0o700)
    codex_env["state"]["profiles"][str(dir_c.resolve())] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    codex_env["save_state"]()
    dup = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), code=2)
    assert dup["accounts_error"] == "identity_conflict"
    assert _cli(capsys, "accounts", "add", "--provider", "codex", code=2)["accounts_error"] == "invalid_codex_home"
    assert _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), "--alias", "bad" + "@mail.test", code=2)["accounts_error"] == "invalid_alias"
    kimi_list = _cli(capsys, "accounts", "list", "--provider", "kimi")
    assert kimi_list["accounts_error"] is None and kimi_list["accounts"] == []
    assert _cli(capsys, "accounts", "add", "--provider", "kimi", code=2)["accounts_error"] == "unsupported"

    # claim_digest must reject >=16 consecutive hex digits
    with pytest.raises(ValueError):
        AccountQuota(
            account_key="acc_001122334455", alias="", source_kind="local_native",
            org_id=None, org_name=None, account_fp8="deadbeef", identity_verified=True,
            is_default=True, gen=1, status="ok", error_code=None, updated_at=utc_iso(),
            gauges=[], claim_digest="v1:0123456789abcdef0123456789abcdef",
        )

    # Timeout cleans up subprocess cleanly and clears readings
    codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]["sleep_sec"] = 5.0
    codex_env["save_state"]()
    adapter = CodexProvider().account_adapter
    res = adapter.fetch_account(
        {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}},
        codex_env["home"],
        0.5,
    )
    assert res["consistent_identity"] is False and res["error_code"] == "timeout"


def test_login_replacement_snapshot_failure_quarantines_and_keeps_registry(codex_env, capsys, monkeypatch):
    """If snapshot replacement fails during login swap, quarantine snapshot and never mutate local-registry.json."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_before = reg_path.read_bytes()
    snap_file = snapshot_path(codex_env["home"])

    dir_b_res = str(codex_env["dir_b"].resolve())
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-delta-44444444", "ws-delta", week_used=10, h5_used=None)
    codex_env["save_state"]()

    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    rc = main(["refresh-now", "--provider", "codex", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["error"] == "revocation_snapshot_failed"
    assert reg_path.read_bytes() == reg_before
    assert not snap_file.exists()
    assert list(snap_file.parent.glob("quota-snapshot.corrupt-*.json"))
    # Subsequent retry completes revocation cleanly and marks old B key account_missing
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    retried = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    by_key = {a["account_key"]: a for a in retried["accounts"]}
    assert key_a in by_key and by_key[key_b]["error_code"] == "account_missing"
    assert by_key[key_b]["gauges"] == [] and by_key[key_b]["identity_verified"] is False


def test_remove_with_auto_refresh_off_and_refresh_error_never_resurrects(codex_env, capsys):
    """After removing A with auto-refresh off, failing refresh and targeted B refresh never resurrect A."""
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    _cli(capsys, "auto-refresh", "off")
    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)

    # Targeted B refresh -> no A
    after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert [a["account_key"] for a in after_b["accounts"]] == [key_b]

    # Failing full refresh (canary leak) -> still no A
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    after_fail = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    assert [a["account_key"] for a in after_fail["accounts"]] == [key_b]
    assert after_fail["accounts"][0]["gauges"] == []
    assert after_fail["accounts"][0]["error_code"] == "isolation_unverified"


def test_stream_race_cannot_resurrect_revoked_account(codex_env, capsys, monkeypatch):
    """Concurrent stream=True AGY write must share write lock with Codex revocation and never resurrect A."""
    import io
    import threading
    import ai_quota_daemon.account_runtime as art
    from ai_quota_daemon.account_runtime import RevocationError

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    snap_file = snapshot_path(codex_env["home"])
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-c", "ws-c", week_used=15, h5_used=None)
    codex_env["save_state"]()

    events: list[str] = []
    events_lock = threading.Lock()
    agy_entered = threading.Event()

    class _SlowAGY(ProviderPlugin):
        provider_id = "antigravity"
        channel_ids = ("agy-gemini", "agy-claude")
        default_timeout = 5.0
        def detect(self, home: Path) -> bool:
            return True
        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            agy_entered.wait(timeout=2.0)
            return [
                ChannelResult.ok("agy-gemini", [GaugeWindow("周", 10080, 66.0)]),
                ChannelResult.ok("agy-claude", [GaugeWindow("周", 10080, 55.0)]),
            ]

    orig_save = art.save_snapshot

    for mode in ("snapshot_fail", "registry_fail"):
        # Re-seed clean A/B snapshot and swap A -> C
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
        codex_env["save_state"]()
        _cli(capsys, "refresh-now", "--provider", "codex")
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-c", "ws-c", week_used=15, h5_used=None)
        codex_env["save_state"]()
        events.clear()
        agy_entered.clear()

        def patched_save(snap, home=None):
            with events_lock:
                events.append("save_attempt")
            if mode == "snapshot_fail":
                agy_entered.set()
                raise OSError("disk full")
            return orig_save(snap, home)

        orig_write = art.atomic_write_json

        def patched_write(path, data, mode=0o600):
            if mode == 0o600 and str(path).endswith("local-registry.json"):
                agy_entered.set()
                raise OSError("reg full")
            return orig_write(path, data, mode=mode)

        monkeypatch.setattr(art, "save_snapshot", patched_save)
        if mode == "registry_fail":
            monkeypatch.setattr(art, "atomic_write_json", patched_write)

        out = io.StringIO()
        with pytest.raises(RevocationError) as exc_info:
            run_refresh(
                codex_env["home"],
                stream=True,
                out_stream=out,
                plugins=[CodexProvider(), _SlowAGY()],
                lock_checker=lambda: False,
            )
        monkeypatch.setattr(art, "save_snapshot", orig_save)
        monkeypatch.setattr(art, "atomic_write_json", orig_write)

        if mode == "snapshot_fail":
            assert exc_info.value.code == "revocation_snapshot_failed"
            assert not snap_file.exists()
        else:
            assert exc_info.value.code == "revocation_registry_failed"
            disk = json.loads(snap_file.read_text())
            codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
            by_key = {a["account_key"]: a for a in codex_ch["accounts"]}
            assert by_key[key_a]["error_code"] == "account_missing"
            assert by_key[key_a]["gauges"] == [] and by_key[key_a]["identity_verified"] is False
            assert key_b in by_key
            # Unregistered C must not appear
            assert set(by_key) == {key_a, key_b}
            # Restore registry-fail snapshot before next loop
            codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
            codex_env["save_state"]()


def test_workspace_missing_and_conflicting_fields_clear_readings(codex_env, capsys):
    """Missing rateLimits identity fields are valid; explicit conflicting fields still clear gauges."""
    key_a, _key_b = _register_ab(codex_env, capsys)
    dir_a_res = str(codex_env["dir_a"].resolve())
    _cli(capsys, "refresh-now", "--provider", "codex")

    # (1) Real responses omit orgId/workspaceId even when account/read knows ws-alpha.
    prof_missing = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=7, h5_used=None)
    prof_missing["rate_limits"].pop("org_id")
    codex_env["state"]["profiles"][dir_a_res] = prof_missing
    codex_env["save_state"]()
    r_miss = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r_miss["error_code"] is None and _pct(r_miss) == 93.0
    assert r_miss["identity_verified"] is True and r_miss["updated_at"] is not None

    # Restore valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 80.0

    # (2) rateLimits returns orgId=ws-alpha AND workspaceId=ws-evil
    prof_conflict = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=7, h5_used=None)
    prof_conflict["rate_limits"]["org_id"] = "ws-alpha"
    prof_conflict["rate_limits"]["workspace_id"] = "ws-evil"
    codex_env["state"]["profiles"][dir_a_res] = prof_conflict
    codex_env["save_state"]()
    r_conf = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r_conf["error_code"] == "identity_unknown" and r_conf["gauges"] == []
    assert r_conf["identity_verified"] is False and r_conf["updated_at"] is None


def test_add_canary_leak_clears_disk_snapshot_and_degrades(codex_env, tmp_path: Path, capsys):
    """accounts add hitting isolation_unverified synchronously clears existing readings and degrades capability."""
    _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_c = tmp_path / "codex_c"
    dir_c.mkdir(mode=0o700)
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()

    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), code=2)
    assert res["accounts_error"] == "isolation_unverified"
    assert res["isolation_verified"] is False

    disk = load_snapshot(codex_env["home"]).to_dict()
    codex_meta = {p["id"]: p for p in disk["provider_registry"]}["codex"]
    assert codex_meta["isolation_verified"] is False
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert codex_ch["accounts_error"] == "isolation_unverified"
    assert codex_ch["gauges"] == [] and codex_ch["updated_at"] is None
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "isolation_unverified"
        for a in codex_ch["accounts"]
    )


def test_relogin_registry_failure_never_publishes_unregistered_c(codex_env, capsys, monkeypatch):
    """When local-registry.json commit fails during swap A->C, disk snapshot only revokes A and omits C."""
    import ai_quota_daemon.account_runtime as art

    res_a = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = res_a["accounts"][0]["account_key"]
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-gamma-99999999", "ws-gamma", week_used=23, h5_used=None)
    codex_env["save_state"]()

    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_before = reg_path.read_bytes()
    orig_write = art.atomic_write_json

    def fail_reg(path, data, mode=0o600):
        if str(path).endswith("local-registry.json"):
            raise OSError("registry write failed")
        return orig_write(path, data, mode=mode)

    monkeypatch.setattr(art, "atomic_write_json", fail_reg)
    rc = main(["refresh-now", "--provider", "codex", "--json"])
    out = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(art, "atomic_write_json", orig_write)

    assert rc == 2 and out["error"] == "revocation_registry_failed"
    assert reg_path.read_bytes() == reg_before
    disk = json.loads(snapshot_path(codex_env["home"]).read_text())
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert "account_key" not in codex_ch
    assert codex_ch["gauges"] == [] and codex_ch["error_code"] == "account_missing"
    assert [a["account_key"] for a in codex_ch["accounts"]] == [key_a]
    assert codex_ch["accounts"][0]["error_code"] == "account_missing"
    assert codex_ch["accounts"][0]["identity_verified"] is False and codex_ch["accounts"][0]["gauges"] == []

    # Retry succeeds and publishes matching key for C
    retried = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    reg_after = json.loads(reg_path.read_text())["members"]
    reg_keys = {m["account_key"] for m in reg_after}
    snap_keys = {a["account_key"] for a in retried["accounts"]}
    assert snap_keys == reg_keys and len(reg_keys) == 2


def test_full_refresh_duplicate_group_and_first_add_default_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Full refresh rejects entire duplicate identity group; first add rejects separate dir matching ~/.codex."""
    home = tmp_path / "home"
    default_codex = home / ".codex"
    dir_a = tmp_path / "codex_a"
    dir_b = tmp_path / "codex_b"
    for d in (default_codex, dir_a, dir_b):
        d.mkdir(parents=True, mode=0o700)
    state_file = tmp_path / "state.json"
    state = {
        "canary": {"signed_in": False},
        "profiles": {
            str(default_codex.resolve()): _profile("acct-shared", "ws-shared", week_used=20, h5_used=None),
            str(dir_a.resolve()): _profile("acct-shared", "ws-shared", week_used=20, h5_used=None),
            str(dir_b.resolve()): _profile("acct-beta", "ws-beta", week_used=20, h5_used=None),
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))

    # First add with distinct dir_a sharing canonical identity with ~/.codex -> rejected
    rej = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a), code=2)
    assert rej["accounts_error"] == "identity_conflict"
    assert rej["isolation_verified"] is False
    assert not (home / ".config/ai-quota-hud/accounts/codex/local-registry.json").exists()

    # Now give default a distinct identity, register A & B, then make both report B on full refresh
    state["profiles"][str(default_codex.resolve())] = _profile("acct-alpha", "ws-alpha", week_used=20, h5_used=None)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_b))
    assert len(res["accounts"]) == 2
    _cli(capsys, "refresh-now", "--provider", "codex")

    state["profiles"][str(default_codex.resolve())] = _profile("acct-beta", "ws-beta", week_used=13, h5_used=None)
    state["profiles"][str(dir_b.resolve())] = _profile("acct-beta", "ws-beta", week_used=13, h5_used=None)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    dup_snap = _cli(capsys, "refresh-now", "--provider", "codex")
    codex_ch = next(c for c in dup_snap["channels"] if c["id"] == "codex")
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "identity_unknown"
        for a in codex_ch["accounts"]
    )
    assert {p["id"]: p for p in dup_snap["provider_registry"]}["codex"]["isolation_verified"] is False


def test_corrupt_registry_targeted_refresh_clears_disk_before_error(codex_env, capsys):
    """Targeted refresh with corrupt local-registry.json clears stale disk readings before exiting 2."""
    _key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_path.write_text("{truncated", encoding="utf-8")

    rc = main(["refresh-now", "--provider", "codex", "--account", key_b, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["error"] == "registry_invalid"

    disk = json.loads(snapshot_path(codex_env["home"]).read_text())
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert codex_ch["accounts_error"] == "registry_invalid"
    assert codex_ch["gauges"] == [] and codex_ch["updated_at"] is None
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["error_code"] == "registry_invalid"
        for a in codex_ch["accounts"]
    )
    assert {p["id"]: p for p in disk["provider_registry"]}["codex"]["isolation_verified"] is False


def test_targeted_relogin_and_canary_preserve_round(codex_env, capsys):
    """Targeted refresh hitting login swap or canary leak must preserve channel and untouched member round."""
    key_a, key_b = _register_ab(codex_env, capsys)
    base_snap = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    base_round = base_snap["round"]
    b_before = next(a for a in base_snap["accounts"] if a["account_key"] == key_b)
    assert base_round == 1 and b_before["round"] == 1

    # (1) Targeted refresh A detects login swap -> C; round stays 1 and untouched B stays identical
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-z", "ws-z", week_used=11, h5_used=None)
    codex_env["save_state"]()
    swapped = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert swapped["round"] == base_round
    b_after = next(a for a in swapped["accounts"] if a["account_key"] == key_b)
    assert b_after == b_before

    # (2) Targeted refresh B hits canary isolation_unverified -> clears all readings, round stays 1
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    leaked = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert leaked["round"] == base_round
    assert leaked["accounts_error"] == "isolation_unverified"
    assert all(a["round"] == base_round and a["gauges"] == [] for a in leaked["accounts"])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", ["normal", "full", "swap", "canary"])
def test_first_refresh_round_without_snapshot(codex_env, capsys, case, stream):
    """First targeted refresh with no prior snapshot keeps round=0 for normal, swap, and canary."""
    res_a = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = res_a["accounts"][0]["account_key"]
    snap_file = snapshot_path(codex_env["home"])
    assert not snap_file.exists()

    dir_a_res = str(codex_env["dir_a"].resolve())
    if case == "swap":
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-first", "ws-first", week_used=23, h5_used=None)
    elif case == "canary":
        codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()

    args = ["refresh-now", "--provider", "codex"]
    if case != "full":
        args.extend(["--account", key_a])
    args.append("--stream" if stream else "--json")
    assert main(args) == 0
    raw_out = capsys.readouterr().out
    if stream:
        events = [json.loads(line) for line in raw_out.splitlines()]
        assert events[-1]["event"] == "done"
        ch = next(c for c in events[-1]["channels"] if c["id"] == "codex")
    else:
        ch = next(c for c in json.loads(raw_out)["channels"] if c["id"] == "codex")

    disk_ch = next(c for c in json.loads(snap_file.read_text())["channels"] if c["id"] == "codex")
    assert ch == disk_ch
    if case == "swap":
        assert ch["accounts"][0]["error_code"] == "account_missing"
        assert ch["accounts"][1]["identity_verified"] is True
    elif case == "canary":
        assert ch["accounts_error"] == "isolation_unverified"
        assert all(not a["gauges"] for a in ch["accounts"])
    expected = 1 if case == "full" else 0
    assert ch["round"] == expected
    assert all(a["round"] == expected for a in ch["accounts"])


@pytest.mark.parametrize("case", ["normal", "swap", "canary"])
def test_targeted_retry_after_quarantine_preserves_zero_round(codex_env, capsys, monkeypatch, case):
    """Targeted retry after snapshot quarantine (prev is None) keeps round=0 and never revives old A."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-q", "ws-q", week_used=19, h5_used=None)
    codex_env["save_state"]()

    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    rc = main(["refresh-now", "--provider", "codex", "--account", key_a, "--json"])
    out = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    assert rc == 2 and out["error"] == "revocation_snapshot_failed"
    snap_file = snapshot_path(codex_env["home"])
    assert not snap_file.exists()

    if case == "normal":
        target = key_b
    elif case == "swap":
        target = key_a
    else:
        target = key_b
        codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
        codex_env["save_state"]()

    retried = _cli(capsys, "refresh-now", "--provider", "codex", "--account", target)["channels"][0]
    assert retried["round"] == 0
    assert all(a["round"] == 0 for a in retried["accounts"])
    if case == "swap":
        by_key = {a["account_key"]: a for a in retried["accounts"]}
        assert by_key[key_a]["error_code"] == "account_missing"
        assert by_key[key_a]["gauges"] == []
    elif case == "canary":
        assert retried["accounts_error"] == "isolation_unverified"
        assert all(not a["gauges"] for a in retried["accounts"])
    else:
        assert key_a not in {a["account_key"] for a in retried["accounts"]}


def test_accounts_list_stays_readable_while_refresh_lock_is_held(codex_env, capsys):
    """Read-only `accounts list` must not contend for refresh-now.lock; writers must still be serialized."""
    key_a, key_b = _register_ab(codex_env, capsys)

    with acquire_refresh_lock(codex_env["home"]):
        codex = _cli(capsys, "accounts", "list", "--provider", "codex")
        assert codex["provider_id"] == "codex"
        assert codex["accounts_error"] != "locked"
        assert [m["account_key"] for m in codex["accounts"]] == [key_a, key_b]
        assert codex["quota_scope"] == "multi_isolated"
        assert codex["manage_mode"] == "local_registry"
        assert codex["supports_add_remove"] is True

        kimi = _cli(capsys, "accounts", "list", "--provider", "kimi")
        assert kimi["provider_id"] == "kimi"
        assert kimi["accounts_error"] != "locked"
        assert kimi["manage_mode"] == "local_registry"
        assert kimi["quota_scope"] == "single_only"
        assert kimi["accounts"] == []

        for action in ("alias", "remove", "default"):
            blocked = _cli(
                capsys, "accounts", action, "--provider", "codex",
                "--account", key_a, "--alias", "Locked", code=2,
            )
            assert blocked["accounts_error"] == "locked", action
