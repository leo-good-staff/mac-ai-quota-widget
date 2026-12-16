"""批次 1 测试合成夹具构造器（全部为虚构值，不含真实凭据）。"""
from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from conftest import make_jwt, write_json


def write_minimax_toml(home: pathlib.Path, key: str, *, ao: bool = True) -> pathlib.Path:
    cfg = home / (".ao/data/kimi/config.toml" if ao else ".kimi-code/config.toml")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'[providers.minimax]\napi_key = "{key}"\n', encoding="utf-8")
    os.chmod(cfg, 0o600)
    return cfg


def write_minimax_harness(home: pathlib.Path, key: str) -> pathlib.Path:
    p = home / "Documents/kimi/Workspaces/robot_workspace_harness/.credentials/minimax-coding-plan.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"api_key: {key}\n", encoding="utf-8")
    os.chmod(p, 0o600)
    return p


def write_kimi_creds(home: pathlib.Path, user_id: str, *, ao: bool = True, both: bool = False) -> pathlib.Path:
    tok = make_jwt(user_id)
    paths = []
    if ao or both:
        paths.append(home / ".ao/data/kimi/credentials/kimi-code.json")
    if not ao or both:
        paths.append(home / ".kimi-code/credentials/kimi-code.json")
    for p in paths:
        write_json(p, {"access_token": tok, "refresh_token": "fake-refresh"})
    return paths[0]


def write_bailian_config(home: pathlib.Path, session_ref: str) -> pathlib.Path:
    p = home / ".bailian/config.json"
    write_json(p, {"aliyun_oauth": {"session_ref": session_ref}})
    (home / ".bailian/oauth").mkdir(parents=True, exist_ok=True)
    return p


def write_workbuddy_billing(home: pathlib.Path, cookie: str, bearer: str = "") -> pathlib.Path:
    p = home / ".ao/state/workbuddy-billing.json"
    write_json(p, {"cookie": cookie, "bearer_token": bearer, "user_agent": "TestUA/1.0"})
    return p


def write_codex_auth(home: pathlib.Path, account_id: str) -> pathlib.Path:
    p = home / ".codex/auth.json"
    write_json(p, {"tokens": {"account_id": account_id, "access_token": "fake-at", "refresh_token": "fake-rt"}})
    return p


def write_probes(home: pathlib.Path, *, s1: str = "pass", s1b: str = "pass") -> pathlib.Path:
    p = home / ".ao/state/account-fp-probes.json"
    write_json(p, {"s1_agy_identity": s1, "s1b_agy_ownership": s1b})
    return p


def fake_security(bin_dir: pathlib.Path, acct: str, cdat: str, mdat: str) -> pathlib.Path:
    """替身 security：仅属性输出；记录 argv 供断言无 -g/-w。"""
    p = bin_dir / "security"
    log = bin_dir / "security.argv.log"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(log)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "print('keychain: \"login.keychain-db\"')\n"
        "print('class: \"genp\"')\n"
        "print('attributes:')\n"
        f"print('    \"acct\"<blob>=\"{acct}\"')\n"
        f"print('    \"cdat\"<timedate>=0x32303236  \"{cdat}\"')\n"
        f"print('    \"mdat\"<timedate>=0x32303236  \"{mdat}\"')\n"
        "print('    \"svce\"<blob>=\"gemini\"')\n",
        encoding="utf-8",
    )
    p.chmod(0o755)
    return p


def fake_agy(bin_dir: pathlib.Path, payload: str, *, rc: int = 0, stderr: str = "", sleep_s: float = 0.0) -> pathlib.Path:
    p = bin_dir / "agy"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys, time\n"
        f"time.sleep({sleep_s})\n"
        f"pathlib.Path({str(bin_dir / 'agy.argv.log')!r}).write_text(json.dumps(sys.argv[1:]))\n"
        # 只记录待验证的开关值，绝不序列化完整 os.environ（防父进程云令牌/provider key 落盘）
        f"pathlib.Path({str(bin_dir / 'agy.env.log')!r}).write_text(json.dumps({{'AGY_CLI_DISABLE_AUTO_UPDATE': os.environ.get('AGY_CLI_DISABLE_AUTO_UPDATE')}}))\n"
        f"sys.stdout.write({payload!r})\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({rc})\n",
        encoding="utf-8",
    )
    p.chmod(0o755)
    return p


def fake_bl(bin_dir: pathlib.Path, payload: str, *, rc: int = 0, stderr: str = "") -> pathlib.Path:
    p = bin_dir / "bl"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"sys.stdout.write({payload!r})\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({rc})\n",
        encoding="utf-8",
    )
    p.chmod(0o755)
    return p


def fake_ao(bin_dir: pathlib.Path) -> pathlib.Path:
    """替身 ao：记录调用次数与 argv；spawn 返回固定会话 ID。"""
    p = bin_dir / "ao"
    p.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(bin_dir / 'ao.calls.log')!r})\n"
        "calls = json.loads(log.read_text()) if log.exists() else []\n"
        "calls.append(sys.argv[1:])\n"
        "log.write_text(json.dumps(calls))\n"
        "print(json.dumps({'session': {'id': 'fake-session-0001'}}))\n",
        encoding="utf-8",
    )
    p.chmod(0o755)
    return p


class FakeAOAPI:
    """本地环回 AO API 替身（codex accounts + sessions）。

    真实形状（S5）：activeAccountId/accountRevision 在顶层，authentication/capacity 在账号条目内。
    """

    def __init__(self, accounts=None, sessions=None, active_account_id=None, account_revision=None):
        self.accounts = accounts if accounts is not None else []
        self.sessions = sessions if sessions is not None else []
        self.active_account_id = active_account_id
        self.account_revision = account_revision
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                if self.path.startswith("/api/v1/agents/codex/accounts"):
                    body = {"accounts": outer.accounts}
                    if outer.active_account_id is not None:
                        body["activeAccountId"] = outer.active_account_id
                    if outer.account_revision is not None:
                        body["accountRevision"] = outer.account_revision
                elif self.path.startswith("/api/v1/sessions"):
                    body = {"sessions": outer.sessions}
                else:
                    body = {}
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def sessions_requests(self) -> int:
        return sum(1 for p in self.requests if p.startswith("/api/v1/sessions"))

    def accounts_requests(self) -> int:
        return sum(1 for p in self.requests if p.startswith("/api/v1/agents/codex/accounts"))

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


def make_chrome_cookies(home: pathlib.Path, profile: str, rows: list[tuple]) -> pathlib.Path:
    """rows: (host_key, name, path, creation_utc, last_update_utc, expires_utc)。"""
    d = home / "Library/Application Support/Google/Chrome" / profile
    d.mkdir(parents=True, exist_ok=True)
    db = d / "Cookies"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE cookies (host_key TEXT, name TEXT, path TEXT, creation_utc INTEGER,"
        " last_update_utc INTEGER, expires_utc INTEGER, value TEXT, encrypted_value BLOB)"
    )
    for r in rows:
        conn.execute(
            "INSERT INTO cookies VALUES (?,?,?,?,?,?,?,?)",
            (*r, "SENTINEL-PLAINTEXT-SECRET", b"SENTINEL-ENCRYPTED-SECRET"),
        )
    conn.commit()
    conn.close()
    return db


def seed_v2(home: pathlib.Path, records: dict) -> pathlib.Path:
    p = home / ".ao/state/model-pool-quota.v2.json"
    write_json(p, {"schema": 2, "migrated_from_v1_at": None, "providers": records})
    return p


def run_pool_cli(args: list[str], *, cwd: pathlib.Path | None = None, timeout: float = 60.0):
    import subprocess
    import sys

    script = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "ao-pool.py"
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True, text=True, timeout=timeout,
        cwd=str(cwd) if cwd else None,
    )


def mk_obs(provider: str, **kw) -> dict:
    """构造 C2.2 私有记录形状的观测（合成值）。"""
    import time

    now = kw.pop("now", None) or time.time()
    account_fp = kw.pop("account_fp", "a" * 16)
    generation = kw.pop("generation", "c" * 12)
    base = {
        "provider": provider,
        "status": "ok",
        "status_class": "ok",
        "remaining_pct": 80.0,
        "detail": "5h=80%",
        "reset_local": "-",
        "source": "unknown",
        "account_fp": account_fp,
        "exec_fp": None,
        "probe_is_exec": None,
        "evidence_sig": kw.pop("evidence_sig", "b" * 12),
        "identity_source": "test",
        "account_revision": None,
        "generation": generation,
        "obs_started_at": now - 1,
        "observed_at": now,
        "identity_verified_at": now,
        "error_class": None,
        "consecutive_errors": 0,
        "race_count": 0,
        "last_race_at": None,
        "last_ok": {
            "remaining_pct": 80.0,
            "observed_at": now,
            "account_fp": account_fp,
            "generation": generation,
        },
    }
    base.update(kw)
    if base["status_class"] != "ok" and "last_ok" not in kw:
        base["last_ok"] = None
    if base["status_class"] == "ok" and base["last_ok"]:
        base["last_ok"]["remaining_pct"] = base["remaining_pct"]
    return base