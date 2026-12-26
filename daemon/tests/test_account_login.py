"""Offline tests for managed browser and terminal account login flows."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import time

import pytest

from ai_quota_daemon.account_login import (
    build_terminal_login_script,
    complete_login,
    login_browser,
    share_agy_signin_with_acp,
)
from ai_quota_daemon.account_registry import (
    create_login_slot,
    edit_local_members,
    fingerprint,
    is_managed_slot_path,
    local_registry_path,
    make_claim_digest,
    managed_homes_dir,
    managed_tmp_dir,
    read_local_members,
)
from ai_quota_daemon.cli import main
from ai_quota_daemon.providers.antigravity import AntigravityProvider
from ai_quota_daemon.providers.codex import CodexProvider
from ai_quota_daemon.store import load_snapshot


def _jwt(payload: dict) -> str:
    def enc(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc(payload)}.fixture"


def _codex_profile(account_id: str, org_id: str, *, week_used: int = 25, h5_used: int = 10) -> dict:
    now = int(time.time())
    bucket = {
        "limitId": "codex",
        "primary": {"usedPercent": h5_used, "windowDurationMins": 300, "resetsAt": now + 3600},
        "secondary": {"usedPercent": week_used, "windowDurationMins": 10080, "resetsAt": now + 86400 * 3},
    }
    return {
        "signed_in": True,
        "account": {"account_id": account_id, "org_id": org_id, "org_name": "Team Lab"},
        "rate_limits": {
            "account_id": account_id,
            "org_id": org_id,
            "rateLimits": bucket,
            "rateLimitsByLimitId": {"codex": bucket},
        },
    }


def _agy_payload(weekly: float = 0.8, short: float = 0.6) -> dict:
    return {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": weekly, "reset_time": "2030-01-01T00:00:00Z"},
                            {"id": "gemini-5h", "window": "5h", "remaining_fraction": short, "reset_time": "2030-01-01T00:00:00Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": weekly / 2, "reset_time": "2030-01-01T00:00:00Z"},
                            {"id": "3p-5h", "window": "5h", "remaining_fraction": short / 2, "reset_time": "2030-01-01T00:00:00Z"},
                        ],
                    },
                ]
            },
        },
    }


def _write_codex_login_stub(path: Path, state_file: Path) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, signal, subprocess, sys, time
        from pathlib import Path

        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        args = sys.argv[1:]
        codex_home = os.environ.get("CODEX_HOME", "")

        def log_event(event):
            log_path = STATE.get("login_log")
            if log_path:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event) + "\\n")

        if args and args[0] == "login":
            log_event({{
                "args": args,
                "codex_home": codex_home,
                "env": {{
                    k: os.environ.get(k)
                    for k in ("HOME", "PATH", "USER", "TMPDIR", "LANG",
                              "OPENAI_API_KEY", "OPENAI_BASE_URL",
                              "CODEX_API_KEY", "CODEX_ACCESS_TOKEN",
                              "CODEX_PROFILE", "CODEX_SQLITE_HOME")
                }},
            }})
            mode = STATE.get("login_mode", "ok")
            if mode == "fail":
                raise SystemExit(1)
            if mode == "sleep":
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                pid_file = STATE.get("grandchild_pid_file")
                if pid_file:
                    Path(pid_file).write_text(f"{{os.getpid()}},{{child.pid}}", encoding="utf-8")
                def _term(_sig, _frame):
                    child.terminate()
                    raise SystemExit(143)
                signal.signal(signal.SIGTERM, _term)
                time.sleep(30)
                raise SystemExit(1)
            target_profile = STATE["login_profile"]
            STATE["profiles"][str(Path(codex_home).resolve())] = target_profile
            Path({str(state_file)!r}).write_text(json.dumps(STATE), encoding="utf-8")
            (Path(codex_home) / "auth.json").write_text(json.dumps({{"tokens": {{"account_id": target_profile["account"]["account_id"]}}}}), encoding="utf-8")
            raise SystemExit(0)

        def send(obj):
            sys.stdout.write(json.dumps(obj) + "\\n")
            sys.stdout.flush()

        def lookup():
            return STATE.get("profiles", {{}}).get(str(Path(codex_home).resolve()), STATE.get("canary", {{"signed_in": False}}))

        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            method = msg.get("method")
            req_id = msg.get("id")
            if method == "initialize":
                send({{"jsonrpc": "2.0", "id": req_id, "result": {{"codexHome": codex_home}}}})
            elif method == "account/read":
                prof = lookup()
                if not prof.get("signed_in"):
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{"account": None, "requiresOpenaiAuth": True}}}})
                else:
                    acct = prof["account"]
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{
                        "requiresOpenaiAuth": False,
                        "accountId": acct["account_id"],
                        "orgId": acct["org_id"],
                        "account": {{"type": "chatgpt", "workspaceName": acct.get("org_name")}},
                    }}}})
            elif method == "account/rateLimits/read":
                send({{"jsonrpc": "2.0", "id": req_id, "result": lookup()["rate_limits"]}})
            elif method != "initialized":
                send({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": "unknown"}}}})
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_agy_login_stub(path: Path, state_file: Path) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import base64, json, os, signal, subprocess, sys, time
        from pathlib import Path

        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        args = sys.argv[1:]
        gemini_dir = next((a.split("=", 1)[1] for a in args if a.startswith("--gemini_dir=")), "")

        def log_event(event):
            log_path = STATE.get("login_log")
            if log_path:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event) + "\\n")

        if "login" in args:
            log_event({{
                "args": args,
                "gemini_dir": gemini_dir,
                "force_file": os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"),
                "gemini_cli_home": os.environ.get("GEMINI_CLI_HOME"),
                "gemini_home": os.environ.get("GEMINI_HOME"),
                "home": os.environ.get("HOME"),
                "path": os.environ.get("PATH"),
                "user": os.environ.get("USER"),
                "tmpdir": os.environ.get("TMPDIR"),
                "lang": os.environ.get("LANG"),
            }})
            # Enforce real agy CLI grammar: --gemini_dir must precede `login`.
            if not args or not args[0].startswith("--gemini_dir=") or args.index("login") < 1:
                sys.stderr.write("error: --gemini_dir must precede login\\n")
                raise SystemExit(2)
            mode = STATE.get("login_mode", "ok")
            if mode == "fail":
                raise SystemExit(1)
            if mode == "sleep":
                child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                if STATE.get("grandchild_pid_file"):
                    Path(STATE["grandchild_pid_file"]).write_text(f"{{os.getpid()}},{{child.pid}}", encoding="utf-8")
                time.sleep(30)
                raise SystemExit(1)
            prof = STATE["login_profile"]
            token_dir = Path(gemini_dir) / "antigravity-acp"
            token_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            def enc(v):
                return base64.urlsafe_b64encode(json.dumps(v).encode()).decode().rstrip("=")
            jwt = enc({{"alg": "none"}}) + "." + enc({{"email": prof["email"], "sub": prof["subject"]}}) + ".stub"
            (token_dir / "antigravity-oauth-token-unified").write_text(json.dumps({{
                "id_token_email": prof["email"],
                "id_token": jwt,
            }}), encoding="utf-8")
            STATE["profiles"][str(Path(gemini_dir).resolve())] = prof
            Path({str(state_file)!r}).write_text(json.dumps(STATE), encoding="utf-8")
            raise SystemExit(0)

        profile_key = str(Path(gemini_dir).resolve()) if gemini_dir else STATE.get("default_dir", "")
        prof = STATE.get("profiles", {{}}).get(profile_key)
        if "--log-file" in args and prof is not None:
            Path(args[args.index("--log-file") + 1]).write_text("applyAuthResult: email=" + prof["email"], encoding="utf-8")
        if prof is None:
            sys.stderr.write("not logged in\\n")
            raise SystemExit(1)
        sys.stdout.write(json.dumps(prof["payload"]))
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_open_stub(bin_dir: Path, log_file: Path, *, rc: int = 0) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    open_stub = bin_dir / "open"
    open_stub.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json, sys
            with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(sys.argv[1:]) + "\\n")
            raise SystemExit({rc})
            """
        ),
        encoding="utf-8",
    )
    open_stub.chmod(0o755)
    return open_stub


def _cli(capsys, *args, code: int = 0) -> dict:
    rc = main([*args, "--json"])
    out = capsys.readouterr()
    assert rc == code, f"rc={rc} expected={code} out={out.out} err={out.err}"
    return json.loads(out.out)


def _setup_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, default_profile: dict | None = None):
    home = tmp_path / "home"
    home.mkdir(parents=True, mode=0o700)
    profiles: dict[str, dict] = {}
    if default_profile is not None:
        default_dir = home / ".codex"
        default_dir.mkdir(mode=0o700)
        profiles[str(default_dir.resolve())] = default_profile
    state_file = tmp_path / "codex_state.json"
    login_log = tmp_path / "codex_login.log"
    state = {
        "canary": {"signed_in": False},
        "profiles": profiles,
        "login_profile": _codex_profile("acct-new-2222", "ws-new", week_used=20, h5_used=30),
        "login_log": str(login_log),
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_codex_login_stub(tmp_path / "codex", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-ambient-should-strip")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example.invalid")
    monkeypatch.setenv("CODEX_API_KEY", "codex-ambient-should-strip")
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "access-ambient-should-strip")
    monkeypatch.setenv("CODEX_PROFILE", "ambient-profile")
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(tmp_path / "ambient-sqlite"))

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {"home": home, "state": state, "save_state": save_state, "login_log": login_log, "stub": stub, "state_file": state_file}


def _setup_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, default_profile: dict | None = None):
    home = tmp_path / "home"
    home.mkdir(parents=True, mode=0o700)
    default_dir = home / ".gemini"
    profiles: dict[str, dict] = {}
    if default_profile is not None:
        default_dir.mkdir(mode=0o700)
        token_dir = default_dir / "antigravity-acp"
        token_dir.mkdir(parents=True, mode=0o700)
        (token_dir / "antigravity-oauth-token-unified").write_text(
            json.dumps({
                "id_token_email": default_profile["email"],
                "id_token": _jwt({"email": default_profile["email"], "sub": default_profile["subject"]}),
            }),
            encoding="utf-8",
        )
        profiles[str(default_dir.resolve())] = default_profile
    state_file = tmp_path / "agy_state.json"
    login_log = tmp_path / "agy_login.log"
    state = {
        "default_dir": str(default_dir.resolve()),
        "profiles": profiles,
        "login_profile": {
            "email": "second" + "@example.test",
            "subject": "subj-second",
            "payload": _agy_payload(0.75, 0.55),
        },
        "login_log": str(login_log),
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_agy_login_stub(tmp_path / "agy", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("AGY_BIN", str(stub))

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {"home": home, "state": state, "save_state": save_state, "login_log": login_log, "stub": stub, "state_file": state_file}


def _slot_dirs(home: Path, provider: str) -> list[Path]:
    homes = managed_homes_dir(home, provider)
    if not homes.exists():
        return []
    return sorted(homes.iterdir())


def _provider_profile(provider: str, label: str) -> dict:
    if provider == "codex":
        return _codex_profile(f"acct-{label}", f"ws-{label}", week_used=35, h5_used=15)
    return {
        "email": label + "@example.test",
        "subject": f"subj-{label}",
        "payload": _agy_payload(0.7, 0.5),
    }


def _daemon_env(provider: str, ctx: dict, tmp_path: Path, stub: Path) -> dict[str, str]:
    env = {
        "HOME": str(ctx["home"]),
        "USER": "tester",
        "TMPDIR": str(tmp_path),
        "LANG": "en_US.UTF-8",
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env["CODEX_BIN" if provider == "codex" else "AGY_BIN"] = str(stub)
    return env


def _set_login_profile(ctx: dict, profile: dict) -> None:
    current = json.loads(ctx["state_file"].read_text(encoding="utf-8"))
    ctx["state"]["profiles"] = current["profiles"]
    ctx["state"]["login_profile"] = profile
    ctx["save_state"]()


def _setup_default_and_slot(provider: str, tmp_path: Path, monkeypatch, capsys) -> tuple[dict, dict, dict]:
    default_profile = _provider_profile(provider, "default")
    setup = _setup_codex if provider == "codex" else _setup_agy
    ctx = setup(tmp_path, monkeypatch, default_profile=default_profile)
    first = _cli(capsys, "accounts", "login", "--provider", provider, "--alias", "Second")
    assert len(first["accounts"]) == 2
    members, err = read_local_members(ctx["home"], provider)
    assert err is None and members is not None
    default_kind = "codex_default" if provider == "codex" else "gemini_default"
    original = next(m for m in members if m["locator"]["kind"] == default_kind)
    return ctx, default_profile, original


def _seed_slot_login(provider: str, ctx: dict, tmp_path: Path, slot: Path, profile: dict) -> None:
    _set_login_profile(ctx, profile)
    env = _daemon_env(provider, ctx, tmp_path, ctx["stub"])
    if provider == "codex":
        env["CODEX_HOME"] = str(slot)
        command = [str(ctx["stub"]), "login"]
    else:
        command = [str(ctx["stub"]), f"--gemini_dir={slot}", "login"]
    cp = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10, check=False)
    assert cp.returncode == 0, f"stdout={cp.stdout} stderr={cp.stderr}"


def _write_probe_gate(
    provider: str,
    path: Path,
    original: Path,
    *,
    log_file: Path,
    counter_file: Path,
    pause_slot: Path,
    pause_at: int,
    ready_file: Path,
    release_file: Path,
) -> Path:
    target_expr = (
        'os.environ.get("CODEX_HOME", "")'
        if provider == "codex"
        else 'next((a.split("=", 1)[1] for a in args if a.startswith("--gemini_dir=")), "")'
    )
    probe_expr = 'bool(args) and args[0] == "app-server"' if provider == "codex" else '"login" not in args'
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, sys, time
        from pathlib import Path

        args = sys.argv[1:]
        target = {target_expr}
        if {probe_expr}:
            with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{"target": target}}) + "\\n")
            if target == {str(pause_slot.resolve())!r}:
                counter = Path({str(counter_file)!r})
                count = int(counter.read_text(encoding="utf-8")) + 1 if counter.exists() else 1
                counter.write_text(str(count), encoding="utf-8")
                if count == {pause_at}:
                    Path({str(ready_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
                    while not Path({str(release_file)!r}).exists():
                        time.sleep(0.02)
        os.execv({str(original)!r}, [{str(original)!r}, *args])
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _complete_login_process(provider: str, slot: Path, env: dict[str, str]) -> subprocess.Popen:
    launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"
    return subprocess.Popen(
        [sys.executable, str(launcher), "accounts", "complete-login", "--provider", provider,
         "--slot", str(slot), "--json"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_file(path: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists(), f"timed out waiting for {path}"


def _finish_json_process(proc: subprocess.Popen, expected_rc: int) -> dict:
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == expected_rc, f"rc={proc.returncode} stdout={out} stderr={err}"
    return json.loads(out)


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_codex_browser_login_registers_isolated_slot_and_refreshes_snapshot(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--method", "browser", "--alias", "Work")
    assert res["accounts_error"] is None
    assert res["quota_refreshed"] is True
    assert res["used_default"] is False
    assert len(res["accounts"]) == 1
    assert res["accounts"][0]["alias"] == "Work"

    slots = _slot_dirs(ctx["home"], "codex")
    assert len(slots) == 1
    assert is_managed_slot_path(slots[0], ctx["home"], "codex")
    assert stat.S_IMODE(slots[0].stat().st_mode) == 0o700
    assert stat.S_IMODE(managed_homes_dir(ctx["home"], "codex").stat().st_mode) == 0o700

    logged = json.loads(ctx["login_log"].read_text(encoding="utf-8"))
    assert logged["args"] == ["login"]
    assert Path(logged["codex_home"]).resolve() == slots[0].resolve()
    env = logged["env"]
    for stripped in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_PROFILE", "CODEX_SQLITE_HOME"):
        assert env[stripped] is None
    assert env["HOME"] == str(ctx["home"])
    assert env["USER"] == "tester"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PATH"]
    assert env["TMPDIR"] == str(tmp_path)

    snap = load_snapshot(ctx["home"]).to_dict()
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["accounts"][0]["account_key"] == res["accounts"][0]["account_key"]
    assert {g["period"]: g["remaining_pct"] for g in codex_ch["accounts"][0]["gauges"]} == {"周": 80.0, "5h": 70.0}


def test_antigravity_browser_login_flag_order_and_snapshot_refresh(tmp_path, monkeypatch, capsys):
    ctx = _setup_agy(tmp_path, monkeypatch)
    res = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--alias", "Alt")
    assert res["accounts_error"] is None
    assert res["quota_refreshed"] is True
    assert res["used_default"] is False
    assert len(res["accounts"]) == 1

    slots = _slot_dirs(ctx["home"], "antigravity")
    assert len(slots) == 1
    assert stat.S_IMODE(slots[0].stat().st_mode) == 0o700

    logged = json.loads(ctx["login_log"].read_text(encoding="utf-8"))
    assert logged["args"] == [f"--gemini_dir={slots[0]}", "login"]
    assert logged["force_file"] == "true"
    assert Path(logged["gemini_cli_home"]).resolve() == slots[0].resolve()
    assert Path(logged["gemini_home"]).resolve() == slots[0].resolve()
    for subdir in ("antigravity", "antigravity-cli", "antigravity-acp"):
        sub = slots[0] / subdir
        assert sub.is_dir() and stat.S_IMODE(sub.stat().st_mode) == 0o700

    snap = load_snapshot(ctx["home"]).to_dict()
    gem = next(c for c in snap["channels"] if c["id"] == "agy-gemini")
    cla = next(c for c in snap["channels"] if c["id"] == "agy-claude")
    assert {g["period"]: g["remaining_pct"] for g in gem["accounts"][0]["gauges"]} == {"周": 75.0, "5h": 55.0}
    assert {g["period"]: g["remaining_pct"] for g in cla["accounts"][0]["gauges"]} == {"周": 37.5, "5h": 27.5}


def test_first_codex_login_matching_default_adopts_slot_and_survives_default_removal(tmp_path, monkeypatch, capsys):
    default_prof = _codex_profile("acct-shared-1111", "ws-shared", week_used=40, h5_used=20)
    ctx = _setup_codex(tmp_path, monkeypatch, default_profile=default_prof)
    ctx["state"]["login_profile"] = default_prof
    ctx["save_state"]()

    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--alias", "Primary")
    assert res["accounts_error"] is None
    assert res["used_default"] is False
    assert res["quota_refreshed"] is True
    assert res["message"] == "账号登录并登记成功"
    assert len(res["accounts"]) == 1
    assert res["accounts"][0]["alias"] == "Primary"
    assert res["accounts"][0]["is_default"] is True

    slots = _slot_dirs(ctx["home"], "codex")
    assert len(slots) == 1
    members, err = read_local_members(ctx["home"], "codex")
    assert err is None and members is not None and len(members) == 1
    assert members[0]["locator"] == {"kind": "codex_home", "path": str(slots[0].resolve())}

    auth_path = slots[0] / "auth.json"
    auth = json.loads(auth_path.read_text(encoding="utf-8"))
    auth["tokens"]["id_token"] = _jwt({
        "email": "shared" + "@example.test",
        "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"},
    })
    auth_path.write_text(json.dumps(auth), encoding="utf-8")
    shutil.rmtree(ctx["home"] / ".codex")

    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["accounts"][0]["status"] == "ok"
    assert {g["period"]: g["remaining_pct"] for g in codex_ch["accounts"][0]["gauges"]} == {"周": 60.0, "5h": 80.0}
    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert len(listed["accounts"]) == 1
    assert listed["accounts"][0]["email"] == "shared" + "@example.test"
    assert listed["accounts"][0]["plan"] == "Plus"
    assert listed["accounts"][0]["source_label"] == f"隔离槽位 ({slots[0].name})"

    dup = _cli(capsys, "accounts", "login", "--provider", "codex", "--alias", "Dup", code=2)
    assert dup["accounts_error"] == "identity_conflict"
    assert dup["message"] == "该账号已独立登记，无需重复添加"
    assert _slot_dirs(ctx["home"], "codex") == slots


def test_first_antigravity_login_matching_default_adopts_slot_and_survives_default_removal(tmp_path, monkeypatch, capsys):
    shared = {"email": "same" + "@example.test", "subject": "subj-same", "payload": _agy_payload(0.6, 0.4)}
    ctx = _setup_agy(tmp_path, monkeypatch, default_profile=shared)
    ctx["state"]["login_profile"] = shared
    ctx["save_state"]()

    res = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--alias", "Main")
    assert res["accounts_error"] is None
    assert res["used_default"] is False
    assert res["quota_refreshed"] is True
    assert len(res["accounts"]) == 1
    slots = _slot_dirs(ctx["home"], "antigravity")
    assert len(slots) == 1
    members, err = read_local_members(ctx["home"], "antigravity")
    assert err is None and members is not None and len(members) == 1
    assert members[0]["locator"] == {"kind": "gemini_dir", "path": str(slots[0].resolve())}

    shutil.rmtree(ctx["home"] / ".gemini")
    snap = _cli(capsys, "refresh-now", "--provider", "antigravity")
    for channel_id in ("agy-gemini", "agy-claude"):
        channel = next(c for c in snap["channels"] if c["id"] == channel_id)
        assert len(channel["accounts"]) == 1
        assert channel["accounts"][0]["status"] == "ok"
        assert channel["accounts"][0]["gauges"]
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert listed["accounts"][0]["email"] == "same" + "@example.test"
    assert listed["accounts"][0]["source_label"] == f"隔离槽位 ({slots[0].name})"

    dup = _cli(capsys, "accounts", "login", "--provider", "antigravity", code=2)
    assert dup["accounts_error"] == "identity_conflict"
    assert dup["message"] == "该账号已独立登记，无需重复添加"
    assert _slot_dirs(ctx["home"], "antigravity") == slots


def test_codex_default_member_upgrades_in_place_and_both_survive_default_removal(tmp_path, monkeypatch, capsys):
    default_prof = _codex_profile("acct-default-1111", "ws-default", week_used=50, h5_used=10)
    ctx = _setup_codex(tmp_path, monkeypatch, default_profile=default_prof)
    first = _cli(capsys, "accounts", "login", "--provider", "codex", "--alias", "Second")
    assert len(first["accounts"]) == 2

    members, err = read_local_members(ctx["home"], "codex")
    assert err is None and members is not None
    original = next(m for m in members if m["locator"]["kind"] == "codex_default")
    other = next(m for m in members if m["locator"]["kind"] == "codex_home")
    _cli(capsys, "accounts", "alias", "--provider", "codex", "--account", original["account_key"], "--alias", "Primary")

    ctx["state"]["profiles"] = json.loads(ctx["state_file"].read_text(encoding="utf-8"))["profiles"]
    ctx["state"]["login_profile"] = default_prof
    ctx["save_state"]()
    upgraded = _cli(capsys, "accounts", "login", "--provider", "codex")
    assert upgraded["accounts_error"] is None
    assert upgraded["used_default"] is False
    assert upgraded["quota_refreshed"] is True
    assert upgraded["message"] == "账号已切换为独立登录凭证，桌面端退出不再影响小窗"
    assert len(upgraded["accounts"]) == 2

    members, err = read_local_members(ctx["home"], "codex")
    assert err is None and members is not None and len(members) == 2
    adopted = next(m for m in members if m["account_key"] == original["account_key"])
    assert adopted["locator"]["kind"] == "codex_home"
    assert adopted["locator"]["path"] != other["locator"]["path"]
    assert adopted["created_at"] == original["created_at"]
    assert adopted["gen"] == original["gen"]
    assert adopted["is_default"] == original["is_default"]
    assert adopted["alias"] == "Primary"
    assert len(_slot_dirs(ctx["home"], "codex")) == 2

    shutil.rmtree(ctx["home"] / ".codex")
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    channel = next(c for c in snap["channels"] if c["id"] == "codex")
    assert len(channel["accounts"]) == 2
    assert {a["account_key"]: a["status"] for a in channel["accounts"]} == {
        original["account_key"]: "ok",
        other["account_key"]: "ok",
    }
    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert len(listed["accounts"]) == 2
    assert all(a["source_label"].startswith("隔离槽位 (slot-") for a in listed["accounts"])


def test_antigravity_default_member_upgrades_in_place_and_both_survive_default_removal(tmp_path, monkeypatch, capsys):
    shared = {"email": "same" + "@example.test", "subject": "subj-same", "payload": _agy_payload(0.6, 0.4)}
    ctx = _setup_agy(tmp_path, monkeypatch, default_profile=shared)
    first = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--alias", "Second")
    assert len(first["accounts"]) == 2

    members, err = read_local_members(ctx["home"], "antigravity")
    assert err is None and members is not None
    original = next(m for m in members if m["locator"]["kind"] == "gemini_default")
    other = next(m for m in members if m["locator"]["kind"] == "gemini_dir")
    _cli(capsys, "accounts", "alias", "--provider", "antigravity", "--account", original["account_key"], "--alias", "Primary")

    ctx["state"]["profiles"] = json.loads(ctx["state_file"].read_text(encoding="utf-8"))["profiles"]
    ctx["state"]["login_profile"] = shared
    ctx["save_state"]()
    upgraded = _cli(capsys, "accounts", "login", "--provider", "antigravity")
    assert upgraded["accounts_error"] is None
    assert upgraded["used_default"] is False
    assert upgraded["quota_refreshed"] is True
    assert upgraded["message"] == "账号已切换为独立登录凭证，桌面端退出不再影响小窗"
    assert len(upgraded["accounts"]) == 2

    members, err = read_local_members(ctx["home"], "antigravity")
    assert err is None and members is not None and len(members) == 2
    adopted = next(m for m in members if m["account_key"] == original["account_key"])
    assert adopted["locator"]["kind"] == "gemini_dir"
    assert adopted["locator"]["path"] != other["locator"]["path"]
    assert adopted["created_at"] == original["created_at"]
    assert adopted["gen"] == original["gen"]
    assert adopted["is_default"] == original["is_default"]
    assert adopted["alias"] == "Primary"
    assert len(_slot_dirs(ctx["home"], "antigravity")) == 2

    shutil.rmtree(ctx["home"] / ".gemini")
    snap = _cli(capsys, "refresh-now", "--provider", "antigravity")
    for channel_id in ("agy-gemini", "agy-claude"):
        channel = next(c for c in snap["channels"] if c["id"] == channel_id)
        assert len(channel["accounts"]) == 2
        assert {a["account_key"]: a["status"] for a in channel["accounts"]} == {
            original["account_key"]: "ok",
            other["account_key"]: "ok",
        }
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert len(listed["accounts"]) == 2
    assert {a["email"] for a in listed["accounts"]} == {"same" + "@example.test", "second" + "@example.test"}
    assert all(a["source_label"].startswith("隔离槽位 (slot-") for a in listed["accounts"])


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
@pytest.mark.parametrize("race_mode", ["removed", "changed"])
def test_concurrent_default_change_during_takeover_never_recreates_account(provider, race_mode, tmp_path, monkeypatch, capsys):
    ctx, default_profile, original = _setup_default_and_slot(provider, tmp_path, monkeypatch, capsys)
    before_members, _ = read_local_members(ctx["home"], provider)
    before_keys = {m["account_key"] for m in before_members}
    slot = create_login_slot(ctx["home"], provider)
    _seed_slot_login(provider, ctx, tmp_path, slot, default_profile)
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    gate = _write_probe_gate(
        provider, tmp_path / f"{provider}-gate", ctx["stub"],
        log_file=tmp_path / "probes.log", counter_file=tmp_path / "probe-count",
        pause_slot=slot, pause_at=1, ready_file=ready, release_file=release,
    )
    proc = _complete_login_process(provider, slot, _daemon_env(provider, ctx, tmp_path, gate))
    try:
        _wait_for_file(ready)
        if race_mode == "removed":
            launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"
            removed = subprocess.run(
                [sys.executable, str(launcher), "accounts", "remove", "--provider", provider,
                 "--account", original["account_key"], "--json"],
                env=_daemon_env(provider, ctx, tmp_path, ctx["stub"]),
                capture_output=True, text=True, timeout=15, check=False,
            )
            assert removed.returncode == 0, removed.stderr
        else:
            changed_profile = _provider_profile(provider, "changed")
            if provider == "codex":
                account_id = changed_profile["account"]["account_id"]
                org_id = changed_profile["account"]["org_id"]
                default_dir = ctx["home"] / ".codex"
            else:
                account_id = changed_profile["subject"]
                org_id = changed_profile["email"]
                default_dir = ctx["home"] / ".gemini"
                token_dir = default_dir / "antigravity-acp"
                token_dir.mkdir(parents=True, exist_ok=True)
                (token_dir / "antigravity-oauth-token-unified").write_text(json.dumps({
                    "id_token_email": changed_profile["email"],
                    "id_token": _jwt({"email": changed_profile["email"], "sub": changed_profile["subject"]}),
                }), encoding="utf-8")
            with edit_local_members(local_registry_path(ctx["home"], provider), home=ctx["home"]) as members:
                target = next(m for m in members if m["account_key"] == original["account_key"])
                target["claim_digest"] = make_claim_digest(provider, account_id, org_id)
                target["account_fp8"] = fingerprint(provider, account_id, org_id)
            current = json.loads(ctx["state_file"].read_text(encoding="utf-8"))
            ctx["state"]["profiles"] = current["profiles"]
            ctx["state"]["profiles"][str(default_dir.resolve())] = changed_profile
            ctx["save_state"]()
    finally:
        release.touch()
    result = _finish_json_process(proc, 2)
    assert result["accounts_error"] == ("account_missing" if race_mode == "removed" else "identity_conflict")
    assert not slot.exists()
    members, err = read_local_members(ctx["home"], provider)
    assert err is None and members is not None
    expected_keys = before_keys - {original["account_key"]} if race_mode == "removed" else before_keys
    assert {m["account_key"] for m in members} == expected_keys
    assert sum(m["is_default"] for m in members if m.get("state") != "account_missing") == 1
    refreshed = _cli(capsys, "refresh-now", "--provider", provider, "--account", "default")
    for channel in refreshed["channels"]:
        if channel["provider"] == provider:
            assert channel["status"] == "ok"


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_concurrent_first_login_skips_stale_implicit_default(provider, tmp_path, monkeypatch, capsys):
    default_profile = _provider_profile(provider, "default")
    setup = _setup_codex if provider == "codex" else _setup_agy
    ctx = setup(tmp_path, monkeypatch, default_profile=default_profile)
    slot = create_login_slot(ctx["home"], provider)
    _seed_slot_login(provider, ctx, tmp_path, slot, _provider_profile(provider, "third"))
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    gate = _write_probe_gate(
        provider, tmp_path / f"{provider}-gate", ctx["stub"],
        log_file=tmp_path / "probes.log", counter_file=tmp_path / "probe-count",
        pause_slot=slot, pause_at=1, ready_file=ready, release_file=release,
    )
    proc = _complete_login_process(provider, slot, _daemon_env(provider, ctx, tmp_path, gate))
    try:
        _wait_for_file(ready)
        _set_login_profile(ctx, _provider_profile(provider, "second"))
        other = _cli(capsys, "accounts", "login", "--provider", provider, "--alias", "Second")
        assert len(other["accounts"]) == 2
    finally:
        release.touch()
    result = _finish_json_process(proc, 0)
    assert result["message"] == "账号登录并登记成功"
    assert len(result["accounts"]) == 3
    assert sum(m["is_default"] for m in result["accounts"] if m["state"] != "account_missing") == 1
    added = next(m for m in result["accounts"] if m["account_key"] not in {a["account_key"] for a in other["accounts"]})
    assert added["is_default"] is False
    assert slot.is_dir()


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_concurrent_same_slot_failure_preserves_registered_slot(provider, tmp_path, monkeypatch, capsys):
    ctx, default_profile, original = _setup_default_and_slot(provider, tmp_path, monkeypatch, capsys)
    slot = create_login_slot(ctx["home"], provider)
    _seed_slot_login(provider, ctx, tmp_path, slot, default_profile)
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    gate = _write_probe_gate(
        provider, tmp_path / f"{provider}-gate", ctx["stub"],
        log_file=tmp_path / "probes.log", counter_file=tmp_path / "probe-count",
        pause_slot=slot, pause_at=1, ready_file=ready, release_file=release,
    )
    first = _complete_login_process(provider, slot, _daemon_env(provider, ctx, tmp_path, gate))
    try:
        _wait_for_file(ready)
        second_proc = _complete_login_process(provider, slot, _daemon_env(provider, ctx, tmp_path, ctx["stub"]))
        second = _finish_json_process(second_proc, 0)
        assert second["message"] == "账号已切换为独立登录凭证，桌面端退出不再影响小窗"
    finally:
        release.touch()
    first_result = _finish_json_process(first, 2)
    assert first_result["accounts_error"] == "identity_conflict"
    assert slot.is_dir()
    members, err = read_local_members(ctx["home"], provider)
    assert err is None and members is not None
    adopted = next(m for m in members if m["account_key"] == original["account_key"])
    assert adopted["locator"]["path"] == str(slot.resolve())
    refreshed = _cli(capsys, "refresh-now", "--provider", provider, "--account", original["account_key"])
    for channel in refreshed["channels"]:
        if channel["provider"] == provider:
            assert channel["accounts"][0]["status"] == "ok"


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_concurrent_add_does_not_claim_peer_adoption(provider, tmp_path, monkeypatch, capsys):
    ctx, default_profile, original = _setup_default_and_slot(provider, tmp_path, monkeypatch, capsys)
    new_slot = create_login_slot(ctx["home"], provider)
    _seed_slot_login(provider, ctx, tmp_path, new_slot, _provider_profile(provider, "third"))
    peer_slot = create_login_slot(ctx["home"], provider)
    _seed_slot_login(provider, ctx, tmp_path, peer_slot, default_profile)
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    probe_log = tmp_path / "probes.log"
    gate = _write_probe_gate(
        provider, tmp_path / f"{provider}-gate", ctx["stub"],
        log_file=probe_log, counter_file=tmp_path / "probe-count",
        pause_slot=new_slot, pause_at=1, ready_file=ready, release_file=release,
    )
    proc = _complete_login_process(provider, new_slot, _daemon_env(provider, ctx, tmp_path, gate))
    try:
        _wait_for_file(ready)
        peer = _finish_json_process(
            _complete_login_process(provider, peer_slot, _daemon_env(provider, ctx, tmp_path, ctx["stub"])),
            0,
        )
        assert peer["message"] == "账号已切换为独立登录凭证，桌面端退出不再影响小窗"
    finally:
        release.touch()
    result = _finish_json_process(proc, 0)
    assert result["message"] == "账号登录并登记成功"
    assert "adopt_target" not in json.dumps(result)
    homes = managed_homes_dir(ctx["home"], provider).resolve()
    probes = [
        Path(event["target"]).resolve()
        for line in probe_log.read_text(encoding="utf-8").splitlines()
        if (event := json.loads(line))["target"]
        and Path(event["target"]).resolve().parent == homes
    ]
    assert probes == [new_slot.resolve(), new_slot.resolve()]
    registry_text = local_registry_path(ctx["home"], provider).read_text(encoding="utf-8")
    assert "_adopt_target_key" not in registry_text
    assert "_implicit_default_backfill" not in registry_text


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_terminal_sighup_after_commit_preserves_slot(provider, tmp_path, monkeypatch, capsys):
    ctx, default_profile, original = _setup_default_and_slot(provider, tmp_path, monkeypatch, capsys)
    _set_login_profile(ctx, default_profile)
    slot = create_login_slot(ctx["home"], provider)
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    gate = _write_probe_gate(
        provider, tmp_path / f"{provider}-gate", ctx["stub"],
        log_file=tmp_path / "probes.log", counter_file=tmp_path / "probe-count",
        pause_slot=slot, pause_at=2, ready_file=ready, release_file=release,
    )
    launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"
    script = tmp_path / f"login-{provider}.command"
    script.write_text(
        build_terminal_login_script(provider, slot, gate, str(launcher)),
        encoding="utf-8",
    )
    script.chmod(0o700)
    proc = subprocess.Popen(
        ["/bin/sh", str(script)],
        env=_daemon_env(provider, ctx, tmp_path, gate),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        _wait_for_file(ready)
        members, err = read_local_members(ctx["home"], provider)
        assert err is None and members is not None
        adopted = next(m for m in members if m["account_key"] == original["account_key"])
        assert adopted["locator"]["path"] == str(slot.resolve())
        proc.send_signal(signal.SIGHUP)
    finally:
        release.touch()
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 130, f"stdout={out} stderr={err}"
    assert slot.is_dir()

    deadline = time.monotonic() + 15
    while True:
        rc = main(["refresh-now", "--provider", provider, "--account", original["account_key"], "--json"])
        captured = capsys.readouterr()
        if rc == 0:
            refreshed = json.loads(captured.out)
            break
        assert json.loads(captured.out)["error"] == "locked"
        assert time.monotonic() < deadline
        time.sleep(0.05)
    for channel in refreshed["channels"]:
        if channel["provider"] == provider:
            account = next(a for a in channel["accounts"] if a["account_key"] == original["account_key"])
            assert account["status"] == "ok"


def test_codex_browser_login_different_from_default_registers_both_with_quota(tmp_path, monkeypatch, capsys):
    default_prof = _codex_profile("acct-default-1111", "ws-default", week_used=50, h5_used=10)
    ctx = _setup_codex(tmp_path, monkeypatch, default_profile=default_prof)
    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--alias", "Second")
    assert res["accounts_error"] is None
    assert res["used_default"] is False
    assert res["quota_refreshed"] is True
    assert len(res["accounts"]) == 2
    assert len(_slot_dirs(ctx["home"], "codex")) == 1

    snap = load_snapshot(ctx["home"]).to_dict()
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert len(codex_ch["accounts"]) == 2
    assert all(a["gauges"] for a in codex_ch["accounts"])


def test_browser_login_failure_and_timeout_cleanup_process_group(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    ctx["state"]["login_mode"] = "fail"
    ctx["save_state"]()
    fail_res = _cli(capsys, "accounts", "login", "--provider", "codex", code=2)
    assert fail_res["accounts_error"] == "login_failed"
    assert _slot_dirs(ctx["home"], "codex") == []

    pid_file = tmp_path / "pids.txt"
    ctx["state"]["login_mode"] = "sleep"
    ctx["state"]["grandchild_pid_file"] = str(pid_file)
    ctx["save_state"]()
    timeout_res = login_browser(CodexProvider(), ctx["home"], timeout=0.6)
    assert timeout_res["accounts_error"] == "timeout"
    assert _slot_dirs(ctx["home"], "codex") == []
    parent_pid, child_pid = [int(x) for x in pid_file.read_text().strip().split(",")]
    time.sleep(0.15)
    assert not _is_alive(parent_pid)
    assert not _is_alive(child_pid)


def test_browser_login_sigterm_kills_process_group_and_cleans_slot(tmp_path, monkeypatch):
    ctx = _setup_agy(tmp_path, monkeypatch)
    pid_file = tmp_path / "agy_pids.txt"
    ctx["state"]["login_mode"] = "sleep"
    ctx["state"]["grandchild_pid_file"] = str(pid_file)
    ctx["save_state"]()

    launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"
    env = {
        "HOME": str(ctx["home"]),
        "USER": "tester",
        "TMPDIR": str(tmp_path),
        "LANG": "en_US.UTF-8",
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "AGY_BIN": str(ctx["stub"]),
    }
    proc = subprocess.Popen(
        [sys.executable, str(launcher), "accounts", "login", "--provider", "antigravity", "--method", "browser", "--json"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 5.0
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists(), "stub never started"
    parent_pid, child_pid = [int(x) for x in pid_file.read_text().strip().split(",")]

    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=5)
    assert proc.returncode == 2
    payload = json.loads(out)
    assert payload["accounts_error"] == "login_cancelled"
    assert _slot_dirs(ctx["home"], "antigravity") == []
    time.sleep(0.15)
    assert not _is_alive(parent_pid)
    assert not _is_alive(child_pid)


def test_terminal_login_generates_quoted_script_and_launches_open(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    open_log = tmp_path / "open.log"
    open_dir = tmp_path / "bin"
    _write_open_stub(open_dir, open_log, rc=0)
    monkeypatch.setenv("PATH", f"{open_dir}:/usr/bin:/bin")

    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--method", "terminal", "--alias", "Dev 2")
    assert res["accounts_error"] is None
    assert res["launched"] is True
    assert res["method"] == "terminal"
    assert "slot_path" not in res

    open_calls = [json.loads(line) for line in open_log.read_text().splitlines()]
    assert len(open_calls) == 1
    assert open_calls[0][:2] == ["-a", "Terminal"]
    script_path = Path(open_calls[0][2])
    assert script_path.parent == managed_tmp_dir(ctx["home"], "codex")
    assert stat.S_IMODE(script_path.stat().st_mode) == 0o700
    body = script_path.read_text(encoding="utf-8")
    assert "login --device-auth" in body
    assert "-u OPENAI_API_KEY" in body
    assert "-u CODEX_API_KEY" in body
    assert "-u CODEX_ACCESS_TOKEN" in body
    assert "accounts complete-login" in body
    assert "Dev 2" in body
    assert "sk-ambient-should-strip" not in body

    # Antigravity terminal script keeps --gemini_dir before login --no-browser and forces file storage.
    agy_ctx = _setup_agy(tmp_path / "agy_case", monkeypatch)
    agy_open_log = tmp_path / "agy_open.log"
    _write_open_stub(tmp_path / "agy_bin_dir", agy_open_log, rc=0)
    monkeypatch.setenv("PATH", f"{tmp_path / 'agy_bin_dir'}:/usr/bin:/bin")
    agy_res = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--method", "terminal", "--alias", "Alt")
    assert agy_res["launched"] is True
    agy_script = Path(json.loads(agy_open_log.read_text().splitlines()[0])[2])
    assert stat.S_IMODE(agy_script.stat().st_mode) == 0o700
    agy_body = agy_script.read_text(encoding="utf-8")
    assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true" in agy_body
    assert 'GEMINI_CLI_HOME="$SLOT"' in agy_body
    slot = _slot_dirs(agy_ctx["home"], "antigravity")[0]
    assert f"--gemini_dir={slot} login --no-browser" in agy_body
    for subdir in ("antigravity", "antigravity-cli", "antigravity-acp"):
        sub = slot / subdir
        assert sub.is_dir() and stat.S_IMODE(sub.stat().st_mode) == 0o700

    # Alias shell injection is both rejected at CLI and safely quoted by the script renderer.
    inj = _cli(capsys, "accounts", "login", "--provider", "codex", "--method", "terminal", "--alias", "a'; touch /tmp/x; '", code=2)
    assert inj["accounts_error"] == "invalid_alias"
    evil_alias = "a'; touch /tmp/should-not-exist; '"
    rendered = build_terminal_login_script("codex", slot, Path("/bin/echo"), "/bin/echo", alias=evil_alias)
    assert f"--alias {shlex.quote(evil_alias)}" in rendered


def test_terminal_login_open_failure_cleans_script_and_slot(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    open_log = tmp_path / "open_fail.log"
    open_dir = tmp_path / "bin_fail"
    _write_open_stub(open_dir, open_log, rc=1)
    monkeypatch.setenv("PATH", f"{open_dir}:/usr/bin:/bin")

    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--method", "terminal", code=2)
    assert res["accounts_error"] == "launch_failed"
    assert _slot_dirs(ctx["home"], "codex") == []
    tmp_dir = managed_tmp_dir(ctx["home"], "codex")
    assert not tmp_dir.exists() or list(tmp_dir.iterdir()) == []


def test_terminal_script_execution_registers_and_cleans_up(tmp_path, monkeypatch):
    ctx = _setup_codex(tmp_path, monkeypatch)
    slot = create_login_slot(ctx["home"], "codex")
    tmp_dir = managed_tmp_dir(ctx["home"], "codex")
    tmp_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    daemon_exe = Path(__file__).resolve().parents[1] / "ai-quota-daemon"
    script_path = tmp_dir / "login-codex-test.command"
    script_path.write_text(
        build_terminal_login_script("codex", slot, ctx["stub"], str(daemon_exe), alias="Term"),
        encoding="utf-8",
    )
    script_path.chmod(0o700)

    env = {
        "HOME": str(ctx["home"]),
        "USER": "tester",
        "TMPDIR": str(tmp_path),
        "LANG": "en_US.UTF-8",
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "CODEX_BIN": str(ctx["stub"]),
        "OPENAI_API_KEY": "sk-must-not-pass",
    }
    cp = subprocess.run(["/bin/sh", str(script_path)], env=env, capture_output=True, text=True, timeout=20, check=False)
    assert cp.returncode == 0, f"stdout={cp.stdout} stderr={cp.stderr}"
    assert "账号登录并添加成功" in cp.stdout
    assert not script_path.exists()
    assert slot.is_dir()
    members, err = read_local_members(ctx["home"], "codex")
    assert err is None and len(members) == 1 and members[0]["alias"] == "Term"

    # Failure during CLI login cleans both slot and script.
    fail_slot = create_login_slot(ctx["home"], "codex")
    fail_script = tmp_dir / "login-codex-fail.command"
    fail_script.write_text(
        build_terminal_login_script("codex", fail_slot, ctx["stub"], str(daemon_exe)),
        encoding="utf-8",
    )
    fail_script.chmod(0o700)
    ctx["state"]["login_mode"] = "fail"
    ctx["save_state"]()
    cp_fail = subprocess.run(["/bin/sh", str(fail_script)], env=env, capture_output=True, text=True, timeout=20, check=False)
    assert cp_fail.returncode != 0
    assert not fail_slot.exists()
    assert not fail_script.exists()


def test_complete_login_rejects_unmanaged_and_symlink_slots(tmp_path, monkeypatch):
    ctx = _setup_codex(tmp_path, monkeypatch)
    external = tmp_path / "external-dir"
    external.mkdir(mode=0o700)
    res_ext = complete_login(CodexProvider(), ctx["home"], str(external))
    assert res_ext["accounts_error"] == "invalid_codex_home"
    assert external.is_dir()

    homes = managed_homes_dir(ctx["home"], "codex")
    homes.mkdir(parents=True, mode=0o700, exist_ok=True)
    link_slot = homes / "slot-0123456789ab"
    link_slot.symlink_to(external)
    res_link = complete_login(CodexProvider(), ctx["home"], str(link_slot))
    assert res_link["accounts_error"] == "invalid_codex_home"
    assert external.is_dir()
    assert link_slot.is_symlink()

    traversal = homes / "slot-0123456789cd" / ".." / ".." / ".." / "external-dir"
    res_trav = complete_login(CodexProvider(), ctx["home"], str(traversal))
    assert res_trav["accounts_error"] == "invalid_codex_home"
    assert external.is_dir()


def test_complete_login_plain_output_without_json(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    slot = create_login_slot(ctx["home"], "codex")
    prof = _codex_profile("acct-plain-4444", "ws-plain", week_used=10, h5_used=5)
    ctx["state"]["profiles"][str(slot.resolve())] = prof
    ctx["save_state"]()

    rc = main(["accounts", "complete-login", "--provider", "codex", "--slot", str(slot), "--alias", "Plain"])
    out = capsys.readouterr()
    assert rc == 0
    assert "成功" in out.out
    assert "{" not in out.out


def test_remove_account_cleans_managed_slot_but_preserves_external_dir(tmp_path, monkeypatch, capsys):
    ctx = _setup_codex(tmp_path, monkeypatch)
    res = _cli(capsys, "accounts", "login", "--provider", "codex", "--alias", "Managed")
    managed_key = res["accounts"][0]["account_key"]
    managed_slot = _slot_dirs(ctx["home"], "codex")[0]
    assert managed_slot.is_dir()

    # Add an external custom directory account as well.
    external = tmp_path / "custom-codex"
    external.mkdir(mode=0o700)
    ext_profile = _codex_profile("acct-ext-3333", "ws-ext", week_used=15, h5_used=5)
    ctx["state"]["profiles"][str(external.resolve())] = ext_profile
    ctx["save_state"]()
    ext_res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(external), "--alias", "Custom")
    ext_key = next(m["account_key"] for m in ext_res["accounts"] if m["alias"] == "Custom")

    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", managed_key)
    assert not managed_slot.exists()
    assert external.is_dir()

    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", ext_key)
    assert external.is_dir()

    # Also verify Antigravity managed slot removal.
    agy_ctx = _setup_agy(tmp_path / "agy_rm", monkeypatch)
    agy_res = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--alias", "ManagedAgy")
    agy_key = agy_res["accounts"][0]["account_key"]
    agy_slot = _slot_dirs(agy_ctx["home"], "antigravity")[0]
    assert agy_slot.is_dir()
    _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", agy_key)
    assert not agy_slot.exists()


def test_antigravity_onboarding_carry_and_signin_share_with_acp(tmp_path, monkeypatch, capsys):
    ctx = _setup_agy(tmp_path, monkeypatch)
    # Seed completed onboarding state plus an unrelated credential file in ~/.gemini/antigravity.
    src_cache = ctx["home"] / ".gemini" / "antigravity" / "cache"
    src_cache.mkdir(parents=True, mode=0o700)
    (src_cache / "onboarding.json").write_text(json.dumps({"onboardingComplete": True}), encoding="utf-8")
    (ctx["home"] / ".gemini" / "antigravity" / "ignored-oauth-token").write_text("do-not-copy", encoding="utf-8")
    incomplete_cache = ctx["home"] / ".gemini" / "antigravity-acp" / "cache"
    incomplete_cache.mkdir(parents=True, mode=0o700)
    (incomplete_cache / "onboarding.json").write_text(json.dumps({"onboardingComplete": False}), encoding="utf-8")

    res = _cli(capsys, "accounts", "login", "--provider", "antigravity", "--alias", "Onboarded")
    assert res["accounts_error"] is None
    slot = _slot_dirs(ctx["home"], "antigravity")[0]
    carried = slot / "antigravity" / "cache" / "onboarding.json"
    assert carried.is_file()
    assert json.loads(carried.read_text(encoding="utf-8"))["onboardingComplete"] is True
    assert stat.S_IMODE(carried.stat().st_mode) == 0o600
    assert not (slot / "antigravity" / "ignored-oauth-token").exists()
    assert not (slot / "antigravity-acp" / "cache" / "onboarding.json").exists()

    # Sign-in files written under antigravity/ are symlinked into antigravity-acp/ when absent.
    fresh_slot = create_login_slot(ctx["home"], "antigravity")
    cli_dir = fresh_slot / "antigravity"
    cli_dir.mkdir(parents=True, mode=0o700)
    for name in (
        "antigravity-oauth-token-unified",
        "antigravity-oauth-token-unified-session",
        "antigravity-oauth-token",
    ):
        (cli_dir / name).write_text('{"id_token_email":"stub"}', encoding="utf-8")
    linked = share_agy_signin_with_acp(fresh_slot)
    assert set(linked) == {
        "antigravity-oauth-token-unified",
        "antigravity-oauth-token-unified-session",
        "antigravity-oauth-token",
    }
    for name in linked:
        dst = fresh_slot / "antigravity-acp" / name
        assert dst.is_symlink()
        assert dst.resolve() == (cli_dir / name).resolve()
