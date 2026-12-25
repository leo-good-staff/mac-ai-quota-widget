"""Read-only local identity metadata for `accounts list`.

Everything here is derived in memory from already-present local credential files and is
returned only by the read-only `accounts list` command. Nothing is ever written back to
`local-registry.json` or `quota-snapshot.json`, and no token, cookie or key value is
ever returned to callers.

Three guards keep the display honest:

* every credential file is opened exactly once per call, and identity fields plus the
  candidate claim digests come from that same in-memory object;
* identity is only attached to a member whose own `claim_digest` is reproduced by the
  credentials currently in the directory; and
* conflicting declarations are compared before sanitising, so a masked claim still counts
  as a conflict instead of silently letting the other side through.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import re
from typing import Any, NamedTuple

from .account_registry import is_managed_slot_path, make_claim_digest, safe_label
from .credentials import (
    find_kimi_credentials,
    read_json_dict,
    resolve_home,
    resolve_minimax_key,
    resolve_workbuddy_session,
)

_EMAIL_LIMIT = 120
_LOCAL_LIMIT = 64
_LABEL_LIMIT = 63
_PLAN_LIMIT = 24
_SOURCE_LIMIT = 96
_PLAN_NAMES = {
    "pro": "Pro",
    "plus": "Plus",
    "team": "Team",
    "enterprise": "Enterprise",
    "free": "Free",
    "edu": "Edu",
}
_DEFAULT_DIR_LABELS = {"codex": "~/.codex", "antigravity": "~/.gemini"}
_ANTIGRAVITY_TOKEN_FILES = tuple(
    (folder, filename)
    for folder in ("antigravity-cli", "antigravity-acp", "antigravity")
    for filename in ("antigravity-oauth-token-unified", "antigravity-oauth-token")
)
_MINIMAX_LABELS = {
    "config:minimax.json": "minimax.json",
    "kimi_toml": "~/.kimi/config.toml",
    "kimi_code_toml": "~/.kimi-code/config.toml",
    "ao_kimi_toml": "~/.ao/data/kimi/config.toml",
}
_KIMI_LABELS = (
    (".kimi/credentials/kimi-code.json", "~/.kimi"),
    (".kimi-code/credentials/kimi-code.json", "~/.kimi-code"),
    (".ao/data/kimi/credentials/kimi-code.json", "~/.ao/data/kimi"),
)
_EMPTY_META: dict[str, str | None] = {
    "email": None, "plan": None, "org_name": None, "source_label": None,
}

# Credential shapes must never be echoed, in any letter case. The generic three-segment
# token shape is deliberately NOT applied to whole strings: it would reject ordinary
# multi-level domain names such as research.institute.test.
_SENSITIVE_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:sk-[a-z0-9_-]{8,}|sess_[a-z0-9_-]{6,}|gh[pousr]_[a-z0-9]{12,}|bearer\b)",
    re.IGNORECASE,
)
_JWT_HEADER_RE = re.compile(r"eyj[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}", re.IGNORECASE)
_HEX_RUN_RE = re.compile(r"[a-f0-9]{16}", re.IGNORECASE)
_TOKEN_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]{8,}")
_LOCAL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    ".!#$%&'*+/=?^_`{|}~-"
)
_DOMAIN_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
)
_PLAN_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 +_-"
)
_SOURCE_CHARS = frozenset(" ._-/()~·:")
_SECRET_KEY_HINTS = ("token", "secret", "password", "cookie", "api_key", "apikey", "bearer")


class DirectoryView(NamedTuple):
    """One read of one directory: display metadata, claim candidates and raw secrets."""

    meta: dict[str, str | None]
    candidates: set[str]
    raw_values: tuple[str, ...]


def decode_jwt_payload(token: Any) -> dict[str, Any] | None:
    """Decode the unverified payload segment of a JWT; never validates or returns signatures."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        raw = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def looks_sensitive(text: str) -> bool:
    """True when text carries a credential shape (key prefix, bearer, JWT header, long hex run)."""
    if not text:
        return False
    return bool(
        _SENSITIVE_RE.search(text) or _HEX_RUN_RE.search(text) or _JWT_HEADER_RE.search(text)
    )


def _echoes_credential(text: str, raw_values: tuple[str, ...]) -> bool:
    """True when a display value literally repeats a raw credential value from the same read."""
    if len(text) < 8:
        return False
    folded = text.casefold()
    for raw in raw_values:
        if not raw:
            continue
        raw_folded = raw.casefold()
        if folded in raw_folded or raw_folded in folded:
            return True
    return False


def _collect_raw_secrets(obj: Any, depth: int = 0) -> list[str]:
    """Collect raw secret strings from an already-read credential object (memory only)."""
    found: list[str] = []
    if depth > 4:
        return found
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, (dict, list)):
                found.extend(_collect_raw_secrets(value, depth + 1))
            elif (
                isinstance(key, str) and isinstance(value, str) and value.strip()
                and any(hint in key.casefold() for hint in _SECRET_KEY_HINTS)
            ):
                found.append(value)
                found.append(value.strip())
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_collect_raw_secrets(item, depth + 1))
    return found


def _looks_token_local(local: str) -> bool:
    if local[:3].casefold() == "eyj":
        return True
    segments = local.split(".")
    return len(segments) >= 3 and all(_TOKEN_SEGMENT_RE.fullmatch(seg) for seg in segments)


def clean_email(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _EMAIL_LIMIT:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    local, sep, domain = text.partition("@")
    if not sep or not local or not domain or "@" in domain:
        return None
    if not 1 <= len(local) <= _LOCAL_LIMIT or any(ch not in _LOCAL_CHARS for ch in local):
        return None
    if local[0] == "." or local[-1] == "." or ".." in local:
        return None
    labels = domain.split(".")
    if len(labels) < 2:
        return None
    for label in labels:
        if not 1 <= len(label) <= _LABEL_LIMIT or any(ch not in _DOMAIN_CHARS for ch in label):
            return None
        if label[0] == "-" or label[-1] == "-":
            return None
    if len(labels[-1]) < 2 or not labels[-1].isalpha():
        return None
    if looks_sensitive(text) or _looks_token_local(local):
        return None
    return text


def _plan_label(value: Any, raw_values: tuple[str, ...] = ()) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _PLAN_LIMIT or any(ch not in _PLAN_CHARS for ch in text):
        return None
    if looks_sensitive(text) or _echoes_credential(text, raw_values):
        return None
    return _PLAN_NAMES.get(text.casefold()) or text[:1].upper() + text[1:]


def _org_title(payload: dict[str, Any], raw_values: tuple[str, ...] = ()) -> str | None:
    auth = payload.get("https://api.openai.com/auth")
    orgs = auth.get("organizations") if isinstance(auth, dict) else None
    rows = [row for row in orgs if isinstance(row, dict)] if isinstance(orgs, list) else []
    if not rows:
        return None
    chosen = next((row for row in rows if row.get("is_default") is True), rows[0])
    title = chosen.get("title")
    if not isinstance(title, str):
        return None
    text = title.strip()
    if not text or text == "Personal" or not safe_label(text):
        return None
    if looks_sensitive(text) or _echoes_credential(text, raw_values):
        return None
    return text


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _codex_view(directory: Path, extra_org_ids: tuple[str, ...]) -> DirectoryView:
    """Single read of `<dir>/auth.json` producing display metadata and claim candidates."""
    meta: dict[str, str | None] = {"email": None, "plan": None, "org_name": None}
    data = read_json_dict(directory / "auth.json")
    if not isinstance(data, dict):
        return DirectoryView(meta, set(), ())
    tokens = data.get("tokens")
    tokens = tokens if isinstance(tokens, dict) else data
    raw_values = tuple(_collect_raw_secrets(data))
    declared_ids: set[str] = set()
    user_ids: set[str] = set()
    subjects: set[str] = set()
    emails: set[str] = set()
    candidate_ids: set[str] = set()
    org_ids: set[str | None] = {None}
    payloads: list[dict[str, Any]] = []
    for key in ("id_token", "access_token"):
        payload = decode_jwt_payload(tokens.get(key))
        if payload is None:
            continue
        payloads.append(payload)
        auth = payload.get("https://api.openai.com/auth")
        profile = payload.get("https://api.openai.com/profile")
        if isinstance(auth, dict):
            for claim, bucket in (("chatgpt_account_id", declared_ids), ("chatgpt_user_id", user_ids)):
                value = _text(auth.get(claim))
                if value:
                    bucket.add(value)
            orgs = auth.get("organizations")
            for org in orgs if isinstance(orgs, list) else ():
                if isinstance(org, dict):
                    org_id = _text(org.get("id"))
                    if org_id:
                        org_ids.add(org_id)
        subject = _text(payload.get("sub"))
        if subject:
            subjects.add(subject)
        for candidate in (
            payload.get("email"),
            profile.get("email") if isinstance(profile, dict) else None,
        ):
            value = _text(candidate)
            if value:
                emails.add(value.casefold())
    declared = _text(tokens.get("account_id"))
    if declared:
        declared_ids.add(declared)
    # The collector falls back to the login owner and to user identifiers, so every
    # locally readable identifier is a candidate, while conflicts stay per group.
    candidate_ids |= declared_ids | user_ids | subjects
    owner = _text(tokens.get("login_owner_id"))
    if owner:
        candidate_ids.add(owner)
    for extra in extra_org_ids:
        value = _text(extra)
        if value:
            org_ids.add(value)
    candidates = (
        {make_claim_digest("codex", aid, oid) for aid in candidate_ids for oid in org_ids}
        if candidate_ids else set()
    )
    if len(declared_ids) > 1 or len(user_ids) > 1 or len(subjects) > 1 or len(emails) > 1:
        return DirectoryView(meta, candidates, raw_values)
    for payload in payloads:
        if meta["email"] is None:
            profile = payload.get("https://api.openai.com/profile")
            meta["email"] = clean_email(payload.get("email")) or clean_email(
                profile.get("email") if isinstance(profile, dict) else None
            )
        auth = payload.get("https://api.openai.com/auth")
        if meta["plan"] is None and isinstance(auth, dict):
            meta["plan"] = _plan_label(auth.get("chatgpt_plan_type"), raw_values)
        if meta["org_name"] is None:
            meta["org_name"] = _org_title(payload, raw_values)
        if all(meta.values()):
            break
    return DirectoryView(meta, candidates, raw_values)


def _antigravity_token_files(directory: Path) -> list[Path]:
    found: list[Path] = []
    for folder, filename in _ANTIGRAVITY_TOKEN_FILES:
        candidate = directory / folder / filename
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                found.append(candidate)
        except OSError:
            continue
    return found


def _token_declarations(data: Any) -> tuple[str | None, str | None, bool]:
    """Return (raw subject, raw mailbox, conflict) for one already-read token object."""
    if not isinstance(data, dict):
        return None, None, False
    payload = decode_jwt_payload(data.get("id_token"))
    direct = _text(data.get("id_token_email"))
    jwt_email = _text(payload.get("email")) if isinstance(payload, dict) else None
    if direct and jwt_email and direct.casefold() != jwt_email.casefold():
        return None, None, True
    subject = _text(payload.get("sub")) if isinstance(payload, dict) else None
    return subject, (direct or jwt_email), False


def _antigravity_view(directory: Path) -> DirectoryView:
    """Single read of every token file; conflicting subjects or mailboxes blank the identity."""
    meta: dict[str, str | None] = {"email": None}
    files = _antigravity_token_files(directory)
    if not files:
        accounts = read_json_dict(directory / "google_accounts.json")
        active = accounts.get("active") if isinstance(accounts, dict) else None
        meta["email"] = clean_email(active)
        return DirectoryView(meta, set(), ())
    raw_values: list[str] = []
    declarations: list[tuple[str | None, str | None]] = []
    for token_file in files:
        data = read_json_dict(token_file)
        raw_values.extend(_collect_raw_secrets(data))
        subject, email, conflict = _token_declarations(data)
        if conflict:
            return DirectoryView(meta, set(), tuple(raw_values))
        declarations.append((subject, email))
    if len({s for s, _ in declarations if s}) > 1 or len({e.casefold() for _, e in declarations if e}) > 1:
        return DirectoryView(meta, set(), tuple(raw_values))
    selected_subject, selected_email = declarations[0]
    email = selected_email
    if email is None and selected_subject:
        for other_subject, other_email in declarations:
            if other_subject == selected_subject and other_email:
                email = other_email
                break
    display = clean_email(email)
    candidates: set[str] = set()
    if selected_subject:
        candidates.add(make_claim_digest("antigravity", selected_subject, email.casefold() if email else None))
        candidates.add(make_claim_digest("antigravity", selected_subject, None))
    if email:
        candidates.add(make_claim_digest("antigravity", email.casefold(), None))
    meta["email"] = display
    return DirectoryView(meta, candidates, tuple(raw_values))


def directory_view(
    provider_id: str, directory: Path, extra_org_ids: tuple[str, ...] = (),
) -> DirectoryView:
    """One read of one account directory; unknown providers yield an empty view."""
    if provider_id == "codex":
        return _codex_view(directory, extra_org_ids)
    if provider_id == "antigravity":
        return _antigravity_view(directory)
    return DirectoryView(dict(_EMPTY_META), set(), ())


def _is_safe_source_text(text: str, raw_values: tuple[str, ...]) -> bool:
    if not text or len(text) > _SOURCE_LIMIT or looks_sensitive(text):
        return False
    if _echoes_credential(text, raw_values):
        return False
    return all(ch.isalnum() or ch in _SOURCE_CHARS for ch in text)


def directory_source_label(
    directory: Path, home: Path, provider_id: str, *, is_default: bool,
    raw_values: tuple[str, ...] = (),
) -> str | None:
    default_label = _DEFAULT_DIR_LABELS.get(provider_id)
    if default_label is None:
        return None
    if is_default:
        return default_label
    if is_managed_slot_path(directory, home, provider_id):
        return f"隔离槽位 ({directory.name})"
    try:
        candidate = "~/" + directory.relative_to(resolve_home(home)).as_posix()
    except ValueError:
        candidate = directory.name
    return candidate if _is_safe_source_text(candidate, raw_values) else "自定义目录"


def directory_metadata(
    provider_id: str, directory: Path, home: Path, *, is_default: bool,
) -> dict[str, str | None]:
    """Read-only identity + source label for one Codex/Antigravity account directory."""
    meta = dict(_EMPTY_META)
    if provider_id not in _DEFAULT_DIR_LABELS:
        return meta
    try:
        view = directory_view(provider_id, directory)
        meta.update(view.meta)
    except (OSError, ValueError, TypeError):
        view = DirectoryView({}, set(), ())
    try:
        meta["source_label"] = directory_source_label(
            directory, home, provider_id, is_default=is_default, raw_values=view.raw_values,
        )
    except (OSError, ValueError, TypeError):
        pass
    return meta


def _kimi_uid(path: Path) -> str | None:
    data = read_json_dict(path)
    if not isinstance(data, dict):
        return None
    payload = decode_jwt_payload(data.get("access_token"))
    candidates: list[Any] = [data.get("user_id")]
    if payload is not None:
        candidates += [payload.get("sub"), payload.get("user_id")]
    for value in candidates:
        if isinstance(value, str):
            text = value.strip()
            if len(text) >= 4 and text.isalnum() and not looks_sensitive(text):
                return text[-4:]
    return None


def _kimi_source_label(home: Path) -> str | None:
    path = find_kimi_credentials(home)
    if path is None:
        return None
    base = resolve_home(home)
    label = "本机 Kimi 凭证"
    for suffix, friendly in _KIMI_LABELS:
        try:
            if path == base / suffix:
                label = friendly
                break
        except OSError:
            continue
    uid = _kimi_uid(path)
    return f"{label} · UID …{uid}" if uid else label


def single_account_source_label(provider_id: str, home: Path) -> str | None:
    """Friendly, secret-free origin summary for single-account providers."""
    try:
        if provider_id == "alibabatokenplan":
            return "百炼 CLI (bl)"
        if provider_id == "kimi":
            return _kimi_source_label(home)
        if provider_id == "minimax":
            _key, label = resolve_minimax_key(home)
            if label.startswith("env:"):
                return "环境变量"
            return _MINIMAX_LABELS.get(label)
        if provider_id == "workbuddy":
            _cookie, _bearer, _ua, label = resolve_workbuddy_session(home)
            if label == "env":
                return "环境变量"
            return "本机 WorkBuddy 会话" if label != "missing" else None
    except (OSError, ValueError, TypeError):
        return None
    return None
