"""Safe, read-only local credential and executable discovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib
from typing import Any

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+=/]{8,}", re.I), r"\1<redacted>"),
    (re.compile(r"(Cookie\s*:\s*)[^\r\n]+", re.I), r"\1<redacted>"),
    (re.compile(r"(sk-|sess_|session=)[^\s'\"&;]{6,}", re.I), r"\1<redacted>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
)


def resolve_home(home: Path | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    return Path.home()


def get_config_dir(home: Path | None = None) -> Path:
    """Return ~/.config/ai-quota-hud (or AI_QUOTA_HOME override when targeting current home)."""
    override = os.environ.get("AI_QUOTA_HOME", "").strip()
    if override and (home is None or Path(home).expanduser().resolve() == Path.home().resolve()):
        return Path(override).expanduser()
    return resolve_home(home) / ".config" / "ai-quota-hud"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def atomic_write_bytes(path: Path, payload: bytes, mode: int = 0o600) -> Path:
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        os.chmod(path, mode)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> Path:
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return atomic_write_bytes(path, encoded, mode=mode)


def read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def sanitize_error_text(text: str, *, max_len: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    for pattern, repl in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def find_executable(
    name: str,
    home: Path | None = None,
    *,
    env_var: str | None = None,
) -> Path | None:
    if env_var:
        explicit = os.environ.get(env_var, "").strip()
        if explicit:
            p = Path(explicit).expanduser()
            if p.is_file() and os.access(p, os.X_OK):
                return p
            return None

    h = resolve_home(home)
    candidates: list[Path] = []
    which_hit = shutil.which(name)
    if which_hit:
        candidates.append(Path(which_hit))
    candidates.extend(
        [
            h / ".local" / "bin" / name,
            Path("/opt/homebrew/bin") / name,
            Path("/usr/local/bin") / name,
        ]
    )
    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
        except OSError:
            continue
    return None


def codex_auth_path(home: Path | None = None) -> Path:
    return resolve_home(home) / ".codex" / "auth.json"


def read_codex_auth(home: Path | None = None) -> dict[str, str] | None:
    data = read_json_dict(codex_auth_path(home))
    if not data:
        return None
    tokens = data.get("tokens")
    token_dict = tokens if isinstance(tokens, dict) else data
    access_token = token_dict.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        return None
    account_id = token_dict.get("account_id")
    out: dict[str, str] = {"access_token": access_token.strip()}
    if isinstance(account_id, str) and account_id.strip():
        out["account_id"] = account_id.strip()
    return out


def find_ao_api_base(home: Path | None = None) -> str | None:
    """Optional compatibility discovery for local AO Codex account endpoint."""
    env_base = os.environ.get("AO_API_BASE", "").strip()
    if env_base:
        return env_base.rstrip("/")
    running = read_json_dict(resolve_home(home) / ".ao" / "running.json")
    if running:
        port = running.get("port")
        if isinstance(port, int) and 1 <= port <= 65535:
            return f"http://127.0.0.1:{port}"
    return None


def kimi_credential_candidates(home: Path | None = None) -> tuple[Path, ...]:
    h = resolve_home(home)
    return (
        h / ".kimi" / "credentials" / "kimi-code.json",
        h / ".kimi-code" / "credentials" / "kimi-code.json",
        h / ".ao" / "data" / "kimi" / "credentials" / "kimi-code.json",
    )


def find_kimi_credentials(home: Path | None = None) -> Path | None:
    for cand in kimi_credential_candidates(home):
        data = read_json_dict(cand)
        if data and isinstance(data.get("access_token"), str) and data["access_token"].strip():
            return cand
    return None


def resolve_kimi_web_auth(home: Path | None = None) -> tuple[str | None, str | None]:
    """Optional Kimi web session (for monthly quota if explicitly configured)."""
    env_tok = os.environ.get("KIMI_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok, None
    data = read_json_dict(get_config_dir(home) / "kimi-web.json")
    if not data:
        return None, None
    tok = data.get("token")
    cookie = data.get("cookie")
    return (
        tok.strip() if isinstance(tok, str) and tok.strip() else None,
        cookie.strip() if isinstance(cookie, str) and cookie.strip() else None,
    )


def _read_toml_minimax_key(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            data = tomllib.load(handle)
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
    return key.strip() if isinstance(key, str) and key.strip() else None


def resolve_minimax_key(home: Path | None = None) -> tuple[str | None, str]:
    for env_name in ("MINIMAX_CODING_API_KEY", "MINIMAX_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val, f"env:{env_name}"

    cfg = read_json_dict(get_config_dir(home) / "minimax.json")
    if cfg:
        for k in ("api_key", "apiKey"):
            val = cfg.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip(), "config:minimax.json"

    h = resolve_home(home)
    for label, path in (
        ("kimi_toml", h / ".kimi" / "config.toml"),
        ("kimi_code_toml", h / ".kimi-code" / "config.toml"),
        ("ao_kimi_toml", h / ".ao" / "data" / "kimi" / "config.toml"),
    ):
        key = _read_toml_minimax_key(path)
        if key:
            return key, label

    return None, "missing"


def resolve_workbuddy_session(
    home: Path | None = None,
) -> tuple[str | None, str | None, str | None, str]:
    env_cookie = os.environ.get("WORKBUDDY_COOKIE", "").strip() or None
    env_bearer = os.environ.get("WORKBUDDY_BEARER_TOKEN", "").strip() or None
    env_ua = os.environ.get("WORKBUDDY_USER_AGENT", "").strip() or None
    if env_cookie or env_bearer:
        return env_cookie, env_bearer, env_ua, "env"

    h = resolve_home(home)
    for label, path in (
        ("hud_session", get_config_dir(home) / "workbuddy-session.json"),
        ("ao_state", h / ".ao" / "state" / "workbuddy-billing.json"),
    ):
        data = read_json_dict(path)
        if not data:
            continue
        cookie = data.get("cookie")
        bearer = data.get("bearer_token")
        ua = data.get("user_agent")
        c_val = cookie.strip() if isinstance(cookie, str) and cookie.strip() else None
        b_val = bearer.strip() if isinstance(bearer, str) and bearer.strip() else None
        u_val = ua.strip() if isinstance(ua, str) and ua.strip() else None
        if c_val or b_val:
            return c_val, b_val, u_val, label

    return None, None, None, "missing"
