"""Private local account registry. Legacy registry.json is strictly read-only."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
from typing import Any

from .credentials import (
    atomic_write_json,
    ensure_private_dir,
    get_config_dir,
    read_json_dict,
    resolve_home,
)
from .schema import utc_iso, valid_id

LOCAL_STATES: tuple[str, ...] = (
    "active",
    "auth_blocked",
    "account_missing",
    "isolation_unverified",
    "unknown",
)
CLAIM_DIGEST_RE = re.compile(r"^v1:[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}$")
_FORBIDDEN_CREDENTIAL_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "cookie",
        "password",
        "email",
        "api_key",
        "apikey",
        "bearer",
        "secret",
    }
)
_PUBLIC_KEYS: tuple[str, ...] = (
    "account_key",
    "alias",
    "source_kind",
    "org_id",
    "org_name",
    "account_fp8",
    "claim_digest",
    "identity_verified",
    "is_default",
    "gen",
    "state",
)


_SLOT_NAME_RE = re.compile(r"^slot-[0-9a-f]{12}$")


def local_registry_path(home: Path, provider: str) -> Path:
    return get_config_dir(home) / "accounts" / provider / "local-registry.json"


def managed_homes_dir(home: Path, provider: str) -> Path:
    return get_config_dir(home) / "accounts" / provider / "homes"


def managed_tmp_dir(home: Path, provider: str) -> Path:
    return get_config_dir(home) / "accounts" / provider / "tmp"


def create_login_slot(home: Path, provider: str) -> Path:
    homes = managed_homes_dir(home, provider)
    ensure_private_dir(homes.parent.parent)
    ensure_private_dir(homes.parent)
    ensure_private_dir(homes)
    for _ in range(16):
        candidate = homes / f"slot-{secrets.token_hex(6)}"
        try:
            candidate.mkdir(mode=0o700, exist_ok=False)
            os.chmod(candidate, 0o700)
            return candidate
        except FileExistsError:
            continue
    raise OSError("failed to allocate unique login slot directory")


def is_managed_slot_path(path: Path | str, home: Path, provider: str) -> bool:
    """Return True iff path is a direct, non-symlink slot-* child of accounts/<provider>/homes/."""
    try:
        raw = Path(path).expanduser()
        if not raw.is_absolute() or raw.is_symlink():
            return False
        homes_root = managed_homes_dir(home, provider).resolve(strict=False)
        parent_resolved = raw.parent.resolve(strict=False)
        target = raw.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    if is_forbidden_ao_path(target, home):
        return False
    return (
        parent_resolved == homes_root
        and target.parent == homes_root
        and _SLOT_NAME_RE.fullmatch(target.name) is not None
    )


def remove_managed_slot(home: Path, provider: str, target: dict[str, Any] | Path | str) -> bool:
    """Delete a managed homes/slot-* directory safely; never touch external or default dirs."""
    if isinstance(target, dict):
        expected_kind = "codex_home" if provider == "codex" else ("gemini_dir" if provider == "antigravity" else None)
        if expected_kind is None or target.get("kind") != expected_kind:
            return False
        raw_path = target.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return False
    else:
        raw_path = target
    if not is_managed_slot_path(raw_path, home, provider):
        return False
    resolved = Path(raw_path).expanduser().resolve(strict=False)
    try:
        shutil.rmtree(resolved)
        return True
    except FileNotFoundError:
        return False


def legacy_registry_path(home: Path, provider: str) -> Path:
    return get_config_dir(home) / "accounts" / provider / "registry.json"


def fingerprint(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:8]


def make_claim_digest(provider: str, canonical_account_id: str, canonical_org_id: str | None = None) -> str:
    """Compute non-PII grouped 8-hex digest (zero >=16 consecutive hex chars)."""
    payload = "\0".join(("quota-claim:v1", provider, canonical_account_id, canonical_org_id or "")).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:32]
    return f"v1:{digest[0:8]}-{digest[8:16]}-{digest[16:24]}-{digest[24:32]}"


def valid_claim_digest(value: Any) -> bool:
    return isinstance(value, str) and CLAIM_DIGEST_RE.fullmatch(value) is not None


def safe_label(value: Any) -> bool:
    return (
        isinstance(value, str)
        and value.strip() == value
        and re.fullmatch(r"[\w .()-]+", value) is not None
        and not re.search(r"[a-fA-F0-9]{16}|(?:sk-|sess_)", value)
    )


def valid_key(key: Any) -> bool:
    return valid_id(key) and not re.search(r"[a-f0-9]{16}", key)


def is_forbidden_ao_path(path: Path, home: Path) -> bool:
    """Return True if path (after symlink resolution) points to or inside ~/.ao/."""
    try:
        target = Path(path).expanduser().resolve(strict=False)
        ao_dir = (resolve_home(home) / ".ao").resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return True
    return target == ao_dir or ao_dir in target.parents


def _has_forbidden_keys(obj: Any) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.casefold() in _FORBIDDEN_CREDENTIAL_KEYS:
                return True
            if _has_forbidden_keys(v):
                return True
    elif isinstance(obj, list):
        return any(_has_forbidden_keys(item) for item in obj)
    return False


def valid_locator(locator: Any, *, home: Path | None = None) -> bool:
    if not isinstance(locator, dict) or _has_forbidden_keys(locator):
        return False
    kind = locator.get("kind")
    if kind in ("codex_default", "gemini_default"):
        return set(locator.keys()) == {"kind"}
    if kind in ("codex_home", "gemini_dir"):
        if set(locator.keys()) != {"kind", "path"}:
            return False
        raw = locator.get("path")
        if not isinstance(raw, str) or not raw.strip() or not Path(raw).is_absolute():
            return False
        if home is not None and is_forbidden_ao_path(Path(raw), home):
            return False
        return True
    return False


def resolve_locator_path(locator: dict[str, Any], home: Path) -> Path | None:
    if not valid_locator(locator, home=home):
        return None
    if locator["kind"] == "codex_default":
        cand = (resolve_home(home) / ".codex").resolve(strict=False)
    elif locator["kind"] == "gemini_default":
        cand = (resolve_home(home) / ".gemini").resolve(strict=False)
    else:
        cand = Path(locator["path"]).expanduser().resolve(strict=False)
    if is_forbidden_ao_path(cand, home):
        return None
    return cand


def validate_local_members(data: Any, *, home: Path | None = None) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("members"), list):
        raise ValueError("registry_invalid")
    members = data["members"]
    seen_keys: set[str] = set()
    for member in members:
        if not isinstance(member, dict) or _has_forbidden_keys(member):
            raise ValueError("registry_invalid")
        key = member.get("account_key")
        if not valid_key(key) or key == "default" or key in seen_keys:
            raise ValueError("registry_invalid")
        seen_keys.add(key)
        source_kind = member.get("source_kind")
        if not valid_id(source_kind) or source_kind == "ao_managed":
            raise ValueError("registry_invalid")
        if not valid_locator(member.get("locator"), home=home):
            raise ValueError("registry_invalid")
        claim = member.get("claim_digest")
        if claim is not None and not valid_claim_digest(claim):
            raise ValueError("registry_invalid")
        labels = (member.get("alias"), member.get("org_name"), member.get("org_id"))
        if any(v not in (None, "") and not safe_label(v) for v in labels):
            raise ValueError("registry_invalid")
        if (
            member.get("state") not in LOCAL_STATES
            or type(member.get("gen")) is not int
            or member["gen"] < 1
            or not isinstance(member.get("identity_verified"), bool)
            or not isinstance(member.get("is_default"), bool)
            or not re.fullmatch(r"[0-9a-f]{8}", str(member.get("account_fp8", "")))
        ):
            raise ValueError("registry_invalid")
    return members


def read_legacy_registry(home: Path, provider: str) -> dict[str, Any] | None:
    """Strictly read-only inspection of historical legacy registry.json (zero writes/locks)."""
    data = read_json_dict(legacy_registry_path(home, provider))
    if not data or data.get("version") != 1 or not isinstance(data.get("members"), list):
        return None
    if any(not isinstance(m, dict) or m.get("source_kind") != "ao_managed" for m in data["members"]):
        return None
    return data


def read_local_members(home: Path, provider: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Read local-registry.json without creating locks or files.

    Returns (None, None) when absent, (members, None) when valid, or (None, 'registry_invalid').
    """
    path = local_registry_path(home, provider)
    if not path.exists() and not path.is_symlink():
        return None, None
    data = read_json_dict(path)
    if data is None:
        return None, "registry_invalid"
    try:
        return validate_local_members(data, home=home), None
    except ValueError:
        return None, "registry_invalid"


@contextlib.contextmanager
def local_registry_lock(path: Path):
    ensure_private_dir(path.parent.parent)
    ensure_private_dir(path.parent)
    lock_file = path.with_suffix(".lock")
    fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.chmod(lock_file, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            except OSError:
                pass


def load_local_members_locked(path: Path, *, home: Path | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if path.exists() or path.is_symlink():
        data = read_json_dict(path)
        if data is None:
            raise ValueError("registry_invalid")
    else:
        data = {"version": 1, "members": []}
    members = validate_local_members(data, home=home)
    return data, members


@contextlib.contextmanager
def edit_local_members(path: Path, *, home: Path | None = None):
    with local_registry_lock(path):
        data, members = load_local_members_locked(path, home=home)
        before = [dict(m) for m in members]
        yield members
        validate_local_members(data, home=home)
        if members != before:
            atomic_write_json(path, data, mode=0o600)


def public_member(member: dict[str, Any]) -> dict[str, Any]:
    """Project a member to its public snapshot/CLI shape, stripping locator and private keys."""
    verified = member.get("identity_verified") is True
    claim = member.get("claim_digest") if verified and valid_claim_digest(member.get("claim_digest")) else None
    out = {k: member.get(k) for k in _PUBLIC_KEYS}
    out["claim_digest"] = claim
    return out


def new_member_entry(
    *,
    source_kind: str,
    locator: dict[str, Any],
    org_id: str | None,
    org_name: str | None,
    account_fp8: str,
    claim_digest: str | None,
    identity_verified: bool,
    is_default: bool,
    alias: str = "",
    state: str = "active",
) -> dict[str, Any]:
    return {
        "account_key": "acc_" + secrets.token_hex(6),
        "alias": alias,
        "source_kind": source_kind,
        "locator": dict(locator),
        "org_id": org_id if safe_label(org_id) else None,
        "org_name": org_name if safe_label(org_name) else None,
        "account_fp8": account_fp8,
        "claim_digest": claim_digest if identity_verified and valid_claim_digest(claim_digest) else None,
        "identity_verified": bool(identity_verified),
        "is_default": bool(is_default),
        "gen": 1,
        "state": state,
        "created_at": utc_iso(),
    }


def _rebalance_default(members: list[dict[str, Any]], *, removed_was_default: bool) -> None:
    if not removed_was_default:
        return
    for m in members:
        m["is_default"] = False
    valid = [m for m in members if m.get("state") != "account_missing"]
    if len(valid) == 1:
        valid[0]["is_default"] = True


def apply_removal(members: list[dict[str, Any]], target_key: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    updated = [dict(m) for m in members]
    idx = next((i for i, m in enumerate(updated) if m["account_key"] == target_key), None)
    if idx is None:
        return updated, None
    removed = updated.pop(idx)
    _rebalance_default(updated, removed_was_default=bool(removed.get("is_default")))
    return updated, removed


def apply_default(members: list[dict[str, Any]], target_key: str) -> tuple[list[dict[str, Any]], bool]:
    updated = [dict(m) for m in members]
    target = next((m for m in updated if m["account_key"] == target_key), None)
    if target is None or target.get("state") == "account_missing":
        return updated, False
    for m in updated:
        m["is_default"] = m["account_key"] == target_key
    return updated, True


def apply_login_replacement(
    members: list[dict[str, Any]],
    target_key: str,
    new_identity: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, Any] | None]:
    """Retire old key (gen+1, account_missing, cleared identity) and optionally add a fresh key for the new login."""
    updated = [dict(m) for m in members]
    old = next((m for m in updated if m["account_key"] == target_key), None)
    if old is None:
        return updated, None, None
    was_default = bool(old.get("is_default"))
    old["gen"] = int(old.get("gen", 1)) + 1
    old["state"] = "account_missing"
    old["is_default"] = False
    old["identity_verified"] = False
    old["claim_digest"] = None

    created = None
    if new_identity is not None:
        created = new_member_entry(
            source_kind=old["source_kind"],
            locator=dict(old["locator"]),
            org_id=new_identity.get("org_id"),
            org_name=new_identity.get("org_name"),
            account_fp8=new_identity["account_fp8"],
            claim_digest=new_identity.get("claim_digest"),
            identity_verified=bool(new_identity.get("identity_verified")),
            is_default=False,
            alias="",
            state="active" if new_identity.get("identity_verified") else "unknown",
        )
        updated.append(created)
    _rebalance_default(updated, removed_was_default=was_default)
    return updated, old, created


def active_index(members: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]] | None:
    if members is None:
        return None
    return {
        m["account_key"]: {"gen": int(m["gen"]), "state": str(m["state"])}
        for m in members
    }
