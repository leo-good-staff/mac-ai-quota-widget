#!/usr/bin/env python3
"""ao_account_fp：AO 多渠道账号指纹与身份模块（C1，纯标准库）。

路由/执行/监视三类身份；HMAC-SHA256 加盐指纹（16 hex 私有 / 8 hex 公开）；
create / read_only 两种盐模式。所有凭据只在进程内存中存在，绝不落盘或入公开输出。
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import inspect
import json
import os
import pathlib
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
import tomllib
import urllib.request
from dataclasses import dataclass
from typing import Any

from ao_widget_snapshot import daemon_managed

ROUTING_IDS = ("codex", "antigravity", "kimi", "bailian", "minimax", "workbuddy_billing")
EXEC_IDS = ("minimax_exec",)
MONITOR_IDS = ("codex_device", "minimax_harness", "workbuddy_chrome")
PROVIDER_IDENTITY = {
    "codex": "codex", "agy-gemini": "antigravity", "agy-claude": "antigravity",
    "kimi-code": "kimi", "bailian": "bailian", "minimax": "minimax", "codebuddy": "workbuddy_billing",
}
PROVIDER_MONITOR = {"codebuddy": "workbuddy_chrome", "agy-gemini": "antigravity_soft", "agy-claude": "antigravity_soft"}
NAMESPACE = {"minimax": "minimax-key", "minimax_exec": "minimax-key", "minimax_harness": "minimax-key"}

NO_ACTIVE_ACCOUNT = "<no-active-account>"
_HARNESS_REL = ".config/ai-quota-hud/ao-bridge"
_CHROME_STATS_PREFIX = ("_gcl_", "_ga", "sensorsdata", "qcloud_")
_CHROME_STATS_EXACT = {"trafficParams", "tgw_l7_route"}


@dataclass(frozen=True)
class Fingerprint:
    identity_id: str
    fp_full: str | None
    status: str
    source: str
    watch_sig: tuple
    soft_sig: str | None
    read_at: float


def _home(home: str | pathlib.Path | None) -> pathlib.Path:
    return pathlib.Path(home).expanduser() if home else pathlib.Path.home()


def salt_path() -> pathlib.Path:
    env = os.environ.get("AO_ACCOUNT_FP_SALT_FILE") or os.environ.get("AO_POOL_ACCOUNT_FP_SALT_FILE")
    return pathlib.Path(env or "~/.ao/state/account-fp.salt").expanduser()


def probes_path(home: str | pathlib.Path | None = None) -> pathlib.Path:
    env = os.environ.get("AO_POOL_FP_PROBES_FILE")
    if env:
        return pathlib.Path(env).expanduser()
    return _home(home) / ".ao/state/account-fp-probes.json"


def agy_probes_passed(home: str | pathlib.Path | None = None) -> tuple[bool, bool]:
    if daemon_managed(_home(home)):
        return False, False
    p = probes_path(home=home)
    if not p.is_file():
        return (False, False)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return (False, False)
    if not isinstance(d, dict):
        return (False, False)
    return (d.get("s1_agy_identity") == "pass", d.get("s1b_agy_ownership") == "pass")


def _atomic_write_json(path: pathlib.Path, data: dict[str, Any], *, mode: int = 0o600) -> None:
    _ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _resolve_agy_bin_for_probe(home: str | pathlib.Path | None, agy_bin: str | pathlib.Path | None) -> pathlib.Path | None:
    if agy_bin is not None and str(agy_bin).strip():
        return pathlib.Path(agy_bin).expanduser()
    env_bin = os.environ.get("AGY_BIN")
    if env_bin and env_bin.strip():
        return pathlib.Path(env_bin).expanduser()
    local_bin = _home(home) / ".local" / "bin" / "agy"
    if local_bin.exists() or local_bin.is_symlink():
        return local_bin
    which_bin = shutil.which("agy")
    if which_bin:
        return pathlib.Path(which_bin)
    return None


def _check_agy_ownership(target: pathlib.Path | None) -> bool:
    if target is None or not target.is_file() or not os.access(target, os.X_OK):
        return False
    try:
        st = target.stat()
    except OSError:
        return False
    if (st.st_mode & stat.S_IWOTH) != 0:
        return False
    if os.geteuid() != os.getuid():
        return False
    return True


def bootstrap_agy_probes(
    *,
    home: str | pathlib.Path | None = None,
    agy_bin: str | pathlib.Path | None = None,
    force: bool = False,
    timeout: float = 3.0,
    attrs_fn: Any = None,
) -> dict[str, Any]:
    """只读探测 S1/S1b 并在通过或 force=True 时按 0600 原子写入 account-fp-probes.json。"""
    p = probes_path(home=home)
    if p.is_file() and not force:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            d = None
        if isinstance(d, dict):
            s1_val = d.get("s1_agy_identity")
            s1b_val = d.get("s1b_agy_ownership")
            return {
                "s1_agy_identity": s1_val if isinstance(s1_val, str) else "fail",
                "s1b_agy_ownership": s1b_val if isinstance(s1b_val, str) else "fail",
                "passed": (s1_val == "pass" and s1b_val == "pass"),
                "wrote": False,
                "existing": True,
                "source": d.get("source"),
                "checked_at": d.get("checked_at"),
                "probes_file": str(p),
            }
        return {
            "s1_agy_identity": "fail",
            "s1b_agy_ownership": "fail",
            "passed": False,
            "wrote": False,
            "existing": True,
            "source": None,
            "checked_at": None,
            "probes_file": str(p),
        }

    attrs: dict[str, str] | None = None
    try:
        if attrs_fn is None:
            attrs = antigravity_attributes(home=home, timeout=timeout)
        else:
            sig = inspect.signature(attrs_fn)
            kwargs: dict[str, Any] = {}
            has_var_kw = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values())
            if has_var_kw or "home" in sig.parameters:
                kwargs["home"] = home
            if has_var_kw or "timeout" in sig.parameters:
                kwargs["timeout"] = timeout
            attrs = attrs_fn(**kwargs)
    except Exception:
        attrs = None

    s1_ok = (
        isinstance(attrs, dict)
        and isinstance(attrs.get("acct"), str)
        and bool(attrs["acct"].strip())
        and isinstance(attrs.get("cdat"), str)
        and bool(attrs["cdat"].strip())
        and isinstance(attrs.get("mdat"), str)
        and bool(attrs["mdat"].strip())
    )
    s1 = "pass" if s1_ok else "fail"

    target_bin = _resolve_agy_bin_for_probe(home=home, agy_bin=agy_bin)
    s1b = "pass" if _check_agy_ownership(target_bin) else "fail"

    checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    wrote = False
    if (s1 == "pass" and s1b == "pass") or force:
        payload = {
            "s1_agy_identity": s1,
            "s1b_agy_ownership": s1b,
            "checked_at": checked_at,
            "source": "auto_probe",
        }
        _atomic_write_json(p, payload, mode=0o600)
        wrote = True

    return {
        "s1_agy_identity": s1,
        "s1b_agy_ownership": s1b,
        "passed": (s1 == "pass" and s1b == "pass"),
        "wrote": wrote,
        "existing": False,
        "source": "auto_probe" if wrote else None,
        "checked_at": checked_at,
        "probes_file": str(p),
    }


def _ensure_private_dir(path: pathlib.Path) -> None:
    """创建目录；仅对新建目录收敛 0700，绝不改既有共享父目录的权限边界。"""
    if path.exists():
        return
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _atomic_create_salt(path: pathlib.Path) -> bytes:
    _ensure_private_dir(path.parent)
    data = os.urandom(32)
    fd, tmp = __import__("tempfile").mkstemp(prefix=".account-fp-salt-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path.read_bytes()


def load_salt(*, salt_mode: str = "create") -> bytes | None:
    path = salt_path()
    if path.is_file():
        try:
            data = path.read_bytes()
            if len(data) == 32:
                return data
        except OSError:
            pass
        if salt_mode != "create":
            return None
        # 损坏：锁内隔离后重建
        lock = path.with_name(path.name + ".lock")
        _ensure_private_dir(path.parent)
        with open(lock, "a+", encoding="utf-8") as lf:
            os.chmod(lock, 0o600)
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                if path.is_file():
                    cur = path.read_bytes()
                    if len(cur) == 32:
                        return cur
                    ts = int(time.time())
                    os.replace(path, path.with_name(f"{path.name}.corrupt-{ts}"))
                return _atomic_create_salt(path)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    if salt_mode != "create":
        return None
    lock = path.with_name(path.name + ".lock")
    _ensure_private_dir(path.parent)
    with open(lock, "a+", encoding="utf-8") as lf:
        os.chmod(lock, 0o600)
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            if path.is_file():
                cur = path.read_bytes()
                if len(cur) == 32:
                    return cur
                ts = int(time.time())
                os.replace(path, path.with_name(f"{path.name}.corrupt-{ts}"))
            return _atomic_create_salt(path)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def fp_from_material(identity_id: str, material: str | None, *, salt_mode: str = "create") -> str | None:
    if material is None:
        return None
    salt = load_salt(salt_mode=salt_mode)
    if salt is None:
        return None
    ns = NAMESPACE.get(identity_id, identity_id)
    return hmac.new(salt, ns.encode() + b"\x00" + material.encode(), hashlib.sha256).hexdigest()[:16]


def _stat_tuple(label: str, p: pathlib.Path) -> tuple:
    try:
        st = p.stat()
        return (label, st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return (label, None, None, None)


def _minimax_paths(home: pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    paths = [
        ("ao_kimi_toml", home / ".ao/data/kimi/config.toml"),
        ("kimi_code_toml", home / ".kimi-code/config.toml"),
    ]
    if not daemon_managed(home):
        paths.append(("harness_yaml", home / _HARNESS_REL / "minimax-coding-plan.yaml"))
    return paths


def _read_toml_minimax_key(p: pathlib.Path) -> str | None:
    """按 TOML 结构精确读取 [providers.minimax].api_key，绝不跨表/匹配注释。

    逐层验证表类型：providers 或 minimax 为非表值（字符串/数组等）时优雅降级返回 None，
    绝不抛 AttributeError 拖垮其他渠道。
    """
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    providers = data.get("providers")
    if not isinstance(providers, dict):
        return None
    table = providers.get("minimax")
    if not isinstance(table, dict):
        return None
    key = table.get("api_key")
    return key if isinstance(key, str) and key else None


def _read_yaml_minimax_key(p: pathlib.Path) -> str | None:
    try:
        txt = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    m = re.search(r"^\s*api_key\s*:\s*['\"]?([^\s'\"]+)", txt, re.M)
    return m.group(1) if m else None


def minimax_exec_key(home=None) -> str | None:
    """执行身份原料：永远只取 AO kimi TOML（缺失则 None）。"""
    return _read_toml_minimax_key(_home(home) / ".ao/data/kimi/config.toml")


def resolve_minimax_key(home=None) -> tuple[str | None, str]:
    """执行优先固定来源：①AO kimi TOML ②kimi-code TOML ③harness YAML。不查 cwd。"""
    h = _home(home)
    for label, p in _minimax_paths(h):
        if not p.is_file():
            continue
        key = _read_toml_minimax_key(p) if label != "harness_yaml" else _read_yaml_minimax_key(p)
        if key:
            return (key, label)
    return (None, "missing")


def resolve_workbuddy_billing(home=None) -> tuple[str | None, str | None, str | None, str]:
    h = _home(home)
    if daemon_managed(h):
        # The daemon owns WorkBuddy. Never read browser or session credentials here.
        return None, None, None, "missing"
    for label, p in (
        ("harness_yaml", h / _HARNESS_REL / "workbuddy-billing.yaml"),
        ("state_json", h / ".ao/state/workbuddy-billing.json"),
    ):
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        cookie = bearer = ua = None
        if p.suffix == ".json":
            try:
                d = json.loads(txt)
            except Exception:
                continue
            if isinstance(d, dict):
                cookie = str(d.get("cookie") or "").strip() or None
                bearer = str(d.get("bearer_token") or "").strip() or None
                ua = str(d.get("user_agent") or "").strip() or None
        else:
            for key in ("cookie", "bearer_token", "user_agent"):
                m = re.search(rf"^\s*{key}\s*:\s*['\"]?(.+?)['\"]?\s*$", txt, re.M)
                if m:
                    val = m.group(1).strip()
                    if key == "cookie":
                        cookie = val
                    elif key == "bearer_token":
                        bearer = val
                    else:
                        ua = val
        if cookie or bearer:
            return (cookie, bearer, ua, label)
    return (None, None, None, "missing")


def watch_signature(identity_id: str, home=None) -> tuple:
    """仅 stat，零网络、零子进程。"""
    h = _home(home)
    if daemon_managed(h):
        if identity_id in ("minimax_harness", "workbuddy_chrome"):
            return ()
        if identity_id == "workbuddy_billing":
            return (_stat_tuple("wb_session", h / ".config/ai-quota-hud/workbuddy-session.json"),)
    if identity_id in ("codex", "codex_device"):
        return (_stat_tuple("codex_auth", h / ".codex/auth.json"),)
    if identity_id == "kimi":
        return (
            _stat_tuple("kimi_ao", h / ".ao/data/kimi/credentials/kimi-code.json"),
            _stat_tuple("kimi_code", h / ".kimi-code/credentials/kimi-code.json"),
        )
    if identity_id == "bailian":
        return (
            _stat_tuple("bailian_config", h / ".bailian/config.json"),
            _stat_tuple("bailian_oauth", h / ".bailian/oauth"),
        )
    if identity_id == "minimax":
        return tuple(_stat_tuple(label, p) for label, p in _minimax_paths(h))
    if identity_id == "minimax_exec":
        return (_stat_tuple("ao_kimi_toml", h / ".ao/data/kimi/config.toml"),)
    if identity_id == "minimax_harness":
        return (_stat_tuple("harness_yaml", h / _HARNESS_REL / "minimax-coding-plan.yaml"),)
    if identity_id == "workbuddy_billing":
        return (
            _stat_tuple("wb_harness", h / _HARNESS_REL / "workbuddy-billing.yaml"),
            _stat_tuple("wb_state", h / ".ao/state/workbuddy-billing.json"),
        )
    if identity_id == "workbuddy_chrome":
        out = []
        for prof in _chrome_profiles(h):
            db = prof / "Cookies"
            out.append(_stat_tuple(f"{prof.name}/Cookies", db))
            out.append(_stat_tuple(f"{prof.name}/Cookies-journal", prof / "Cookies-journal"))
            out.append(_stat_tuple(f"{prof.name}/Cookies-wal", prof / "Cookies-wal"))
        return tuple(out)
    return ()


stat_signature = watch_signature


def sig_from_watch(sig: tuple) -> str:
    return hashlib.sha256(repr(sig).encode()).hexdigest()[:12]


def _jwt_user_id(tok: str) -> str | None:
    try:
        parts = tok.split(".")
        if len(parts) < 2:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        d = json.loads(base64.urlsafe_b64decode(payload))
        uid = d.get("user_id") or d.get("sub")
        return str(uid) if uid is not None else None
    except Exception:
        return None


def kimi_credential_paths(home: pathlib.Path) -> dict[str, pathlib.Path]:
    return {
        "ao": home / ".ao/data/kimi/credentials/kimi-code.json",
        "kimi_code": home / ".kimi-code/credentials/kimi-code.json",
    }


def _kimi_token(home: pathlib.Path) -> tuple[str | None, str, bool]:
    """返回 (token, source, diverged)。"""
    found: list[tuple[str, pathlib.Path, str, int]] = []
    for label, p in kimi_credential_paths(home).items():
        if not p.is_file():
            continue
        try:
            tok = json.loads(p.read_text(encoding="utf-8")).get("access_token")
        except Exception:
            tok = None
        if tok:
            found.append((label, p, tok, p.stat().st_ino))
    if not found:
        return (None, "missing", False)
    if len(found) == 2 and found[0][3] != found[1][3] and found[0][2] != found[1][2]:
        return (found[0][2], found[0][0], True)
    return (found[0][2], found[0][0], False)


def _security_bin() -> str:
    return os.environ.get("AO_POOL_SECURITY_BIN", "security")


def antigravity_attributes(home=None, *, timeout: float = 3.0) -> dict[str, str] | None:
    """钥匙串 svce=gemini 属性只读（禁 -g/-w）。返回 {acct, cdat, mdat} 或 None。"""
    if daemon_managed(_home(home)):
        return None
    try:
        p = subprocess.run(
            [_security_bin(), "find-generic-password", "-s", "gemini"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:
        return None
    if p.returncode != 0:
        return None
    out = p.stdout

    def attr(name: str) -> str | None:
        m = re.search(rf'"{name}"<(?:blob|timedate)>=(?:0x[0-9A-Fa-f]+\s+)?"([^"]*)"', out)
        return m.group(1) if m else None

    acct, cdat, mdat = attr("acct"), attr("cdat"), attr("mdat")
    if acct is None and cdat is None:
        return None
    return {"acct": acct or "", "cdat": cdat or "", "mdat": mdat or ""}


def _ao_api_base(ao_api_base: str | None) -> str:
    if ao_api_base:
        return ao_api_base
    env = os.environ.get("AO_API_BASE")
    if env:
        return env
    port = 3001
    running = pathlib.Path("~/.ao/running.json").expanduser()
    if running.is_file():
        try:
            info = json.loads(running.read_text(encoding="utf-8"))
            if isinstance(info.get("port"), int):
                port = info["port"]
        except Exception:
            pass
    return f"http://127.0.0.1:{port}"


def _local_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def codex_account_info(*, home=None, ao_api_base=None, timeout: float = 2.0, salt_mode: str = "create") -> dict[str, Any]:
    """单次 AO GET 取得顶层 activeAccountId/accountRevision、同响应活动条目的认证状态与容量。

    S5 实测：activeAccountId/accountRevision 在响应顶层，authentication/capacity 在账号条目内。
    身份、修订号、认证状态与容量全部来自同一份响应，绝不混用多次 GET。
    """
    base = _ao_api_base(ao_api_base)
    wsig = watch_signature("codex", home)
    try:
        req = urllib.request.Request(f"{base}/api/v1/agents/codex/accounts")
        with _local_opener().open(req, timeout=timeout) as r:
            data = json.load(r)
    except Exception:
        fp = Fingerprint("codex", None, "unreachable", "ao/agents/codex/accounts", wsig, None, time.time())
        return {"fp": fp, "account_revision": None, "auth_state": None, "active_account_id": None, "evidence_sig": None, "capacity": None}
    read_at = time.time()
    accounts = data.get("accounts") or []
    has_top = "activeAccountId" in data
    active_id = data.get("activeAccountId") or None
    rev = data.get("accountRevision")
    revision = rev if isinstance(rev, int) else None
    entry = None
    if active_id:
        # 认证状态与容量只来自 ID 精确匹配的同一条目，绝不借用其他活动条目
        for acc in accounts:
            if (acc.get("id") or acc.get("accountId") or acc.get("activeAccountId")) == active_id:
                entry = acc
                break
    elif not has_top:
        # 仅旧形状（顶层完全无 activeAccountId 键）才回落到 active 标记条目
        for acc in accounts:
            if acc.get("active"):
                entry = acc
                break
        if entry is not None:
            active_id = entry.get("activeAccountId") or entry.get("id") or entry.get("accountId") or None
            if revision is None:
                erev = entry.get("accountRevision")
                revision = erev if isinstance(erev, int) else None
    # 顶层明确为空/缺失（has_top）时绝不从条目补回旧账号
    if not active_id:
        material = NO_ACTIVE_ACCOUNT
        auth_state = None
        capacity = None
    else:
        material = active_id
        auth_state = (entry.get("authentication") or {}).get("state") if entry else None
        capacity = (entry.get("capacity") or None) if entry else None
    fp_full = fp_from_material("codex", material, salt_mode=salt_mode)
    status = "ok" if fp_full else ("no_salt" if salt_mode == "read_only" and load_salt(salt_mode="read_only") is None else "missing")
    fp = Fingerprint("codex", fp_full, status, "ao/agents/codex/accounts", wsig, None, read_at)
    evidence_sig = sig_from_watch((fp_full, revision, auth_state)) if fp_full else None
    return {"fp": fp, "account_revision": revision, "auth_state": auth_state, "active_account_id": active_id, "evidence_sig": evidence_sig, "capacity": capacity}


def _chrome_profiles(home: pathlib.Path) -> list[pathlib.Path]:
    root = home / "Library/Application Support/Google/Chrome"
    if not root.is_dir():
        return []
    profiles = []
    default = root / "Default"
    if (default / "Cookies").is_file():
        profiles.append(default)
    for d in sorted(root.glob("Profile *")):
        if (d / "Cookies").is_file():
            profiles.append(d)
        if len(profiles) >= 8:
            break
    return profiles[:8]


def _chrome_material(home: pathlib.Path) -> tuple[str | None, str]:
    profiles = _chrome_profiles(home)
    if not profiles:
        return (None, "missing")
    parts: list[str] = []
    deadline = time.time() + 5.0
    for prof in profiles:
        remaining = deadline - time.time()
        if remaining <= 0:
            return (None, "unreachable")  # 整轮预算耗尽，部分结果不可证
        db = prof / "Cookies"
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=min(1.0, remaining))
            try:
                # 查询执行本身服从整轮截止：progress handler 超时即中断
                conn.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 1000)
                rows = conn.execute(
                    "SELECT host_key, name, path, creation_utc, last_update_utc, expires_utc FROM cookies WHERE host_key = 'workbuddy.cn' OR host_key LIKE '%.workbuddy.cn'"
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.OperationalError as e:
            low = str(e).lower()
            if "locked" in low or "busy" in low:
                return (None, "locked")  # 任一档案被锁 → 整轮不可证
            return (None, "unreachable")  # interrupted / 其他
        except Exception:
            return (None, "unreachable")
        if time.time() > deadline:
            return (None, "unreachable")  # 结束时复核总截止时间
        kept = []
        for host_key, name, path, creation, last_update, expires in rows:
            if name.startswith(_CHROME_STATS_PREFIX) or name in _CHROME_STATS_EXACT:
                continue
            kept.append((host_key, name, path, creation, last_update, expires))
        kept.sort()
        parts.append(str(prof) + "\x00" + "\x01".join("\x02".join(str(x) for x in row) for row in kept))
    if not parts:
        return (None, "missing")
    return ("\x03".join(sorted(parts)), "ok")


def identity(identity_id: str, *, home=None, ao_api_base=None, timeout: float = 2.0, salt_mode: str = "create") -> Fingerprint:
    h = _home(home)
    wsig = watch_signature(identity_id, home)

    def make(material: str | None, status: str, source: str, soft: str | None = None) -> Fingerprint:
        read_at = time.time()  # 读取完成后计时
        if salt_mode == "read_only" and load_salt(salt_mode="read_only") is None:
            return Fingerprint(identity_id, None, "no_salt", source, wsig, soft, read_at)
        fp_full = fp_from_material(identity_id, material, salt_mode=salt_mode) if material is not None else None
        return Fingerprint(identity_id, fp_full, status, source, wsig, soft, read_at)

    if identity_id in ("minimax_harness", "workbuddy_chrome", "antigravity") and daemon_managed(h):
        return make(None, "unsupported", "missing")
    if identity_id == "codex":
        return codex_account_info(home=h, ao_api_base=ao_api_base, timeout=timeout, salt_mode=salt_mode)["fp"]
    if identity_id == "codex_device":
        p = h / ".codex/auth.json"
        if not p.is_file():
            return make(None, "missing", "codex_auth")
        try:
            aid = (json.loads(p.read_text(encoding="utf-8")).get("tokens") or {}).get("account_id")
        except Exception:
            return make(None, "parse_error", "codex_auth")
        return make(str(aid) if aid else None, "ok" if aid else "missing", "codex_auth")
    if identity_id == "antigravity":
        s1, _ = agy_probes_passed()
        if not s1:
            return Fingerprint(identity_id, None, "unsupported", "keychain", wsig, None, time.time())
        attrs = antigravity_attributes(h, timeout=3.0)
        if attrs is None:
            return make(None, "unreachable", "keychain")
        material = attrs["acct"] + "\x00" + attrs["cdat"]
        return make(material, "ok", "keychain", soft=attrs["mdat"])
    if identity_id == "kimi":
        tok, source, diverged = _kimi_token(h)
        if tok is None:
            return make(None, "missing", source)
        uid = _jwt_user_id(tok)
        if uid is None:
            return make(None, "parse_error", source)
        return make(uid, "paths_diverged" if diverged else "ok", source)
    if identity_id == "bailian":
        p = h / ".bailian/config.json"
        if not p.is_file():
            return make(None, "missing", "bailian_config")
        try:
            ref = (json.loads(p.read_text(encoding="utf-8")).get("aliyun_oauth") or {}).get("session_ref")
        except Exception:
            return make(None, "parse_error", "bailian_config")
        return make(str(ref) if ref else None, "ok" if ref else "missing", "bailian_config")
    if identity_id == "minimax":
        key, label = resolve_minimax_key(h)
        status = "ok" if key else "missing"
        exec_key = _read_toml_minimax_key(h / ".ao/data/kimi/config.toml")
        harness_key = None if daemon_managed(h) else _read_yaml_minimax_key(h / _HARNESS_REL / "minimax-coding-plan.yaml")
        if exec_key and harness_key and exec_key != harness_key:
            status = "sources_diverged"  # 执行源与 Harness 分叉告警，仍保留执行优先已证指纹
        return make(key, status, label)
    if identity_id == "minimax_exec":
        key = _read_toml_minimax_key(h / ".ao/data/kimi/config.toml")
        return make(key, "ok" if key else "missing", "ao_kimi_toml")
    if identity_id == "minimax_harness":
        key = _read_yaml_minimax_key(h / _HARNESS_REL / "minimax-coding-plan.yaml")
        return make(key, "ok" if key else "missing", "harness_yaml")
    if identity_id == "workbuddy_billing":
        cookie, bearer, _ua, label = resolve_workbuddy_billing(h)
        if cookie is None and bearer is None:
            return make(None, "missing", label)
        material = (cookie or "") + "\x00" + (bearer or "")
        return make(material, "ok", label)
    if identity_id == "workbuddy_chrome":
        material, status = _chrome_material(h)
        return make(material, status, "chrome_cookies")
    raise ValueError(f"unknown identity_id: {identity_id}")


def monitor_fingerprint(monitor_id: str, *, home=None, salt_mode: str = "create") -> str | None:
    if monitor_id == "antigravity_soft":
        s1, _ = agy_probes_passed()
        if not s1:
            return None
        attrs = antigravity_attributes(home)
        if attrs is None:
            return None
        return fp_from_material("antigravity_soft", attrs["mdat"], salt_mode=salt_mode)
    return identity(monitor_id, home=home, salt_mode=salt_mode).fp_full


def evidence_signature(identity_id: str, *, home=None, ao_api_base=None, timeout: float = 2.0, salt_mode: str = "create") -> str | None:
    """调用者重读时的证据签名（与身份同源，不增加额外外部请求）。"""
    if identity_id == "codex":
        return codex_account_info(home=home, ao_api_base=ao_api_base, timeout=timeout, salt_mode=salt_mode)["evidence_sig"]
    if identity_id == "antigravity":
        s1, _ = agy_probes_passed()
        if not s1:
            return None
        attrs = antigravity_attributes(home)
        if attrs is None:
            return None
        return sig_from_watch((attrs["acct"], attrs["cdat"], attrs["mdat"]))
    if identity_id == "minimax":
        return sig_from_watch(watch_signature("minimax_exec", home))
    return sig_from_watch(watch_signature(identity_id, home))


_REDACT_PATTERNS = [
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*"),
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"[Bb]earer\s+[A-Za-z0-9._\-]+"),
    # Cookie 键值链（k=v; k=v）与长值单键值，防短段/分隔符形态绕过
    re.compile(r"[A-Za-z0-9_\-]+=[^;\s]+(?:;\s*[A-Za-z0-9_\-]+=[^;\s]+)+"),
    re.compile(r"[A-Za-z0-9_\-]+=[A-Za-z0-9_\-\.]{12,}"),
    # 任意单键 key=value（含短值、含 % 或带双/单引号的 Cookie 片段）统一脱敏
    re.compile(r"[A-Za-z0-9_.\-]{1,64}=(?:(?:\"[^\"]*\")|(?:'[^']*')|[^\s;,]+)"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])"),
    re.compile(r"[A-Za-z0-9+/]{24,}={0,2}"),
]


def redact_error(text: str | None, limit: int = 120) -> str:
    if not text:
        return ""
    s = str(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    for pat in _REDACT_PATTERNS:
        s = pat.sub("[redacted]", s)
    return s[:limit]


# 任务契约别名
fingerprint_from_secret = fp_from_material
fingerprint = identity