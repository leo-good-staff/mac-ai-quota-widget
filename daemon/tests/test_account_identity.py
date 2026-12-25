"""Read-only identity, source label and quota-preserving listing for already-signed-in accounts."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import time

import pytest

from ai_quota_daemon.account_identity import clean_email
from ai_quota_daemon.account_registry import make_claim_digest, new_member_entry
from ai_quota_daemon.cli import main
from ai_quota_daemon.credentials import atomic_write_json
from ai_quota_daemon.providers.antigravity import AntigravityProvider
from ai_quota_daemon.providers.codex import CodexProvider

DEV_EMAIL = "dev" + "@example.test"
AGY_EMAIL = "user" + "@example.test"
SLOT_EMAIL = "slot" + "@example.test"
OTHER_EMAIL = "other" + "@example.test"
DESK_EMAIL = "desk-support" + "@example.test"
TASK_FORCE_EMAIL = "user" + "@task-force.example.test"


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


def _auth_claims(
    email: str | None = None, plan: str | None = None, org: str | None = None,
    account_id: str | None = None, subject: str | None = None, org_id: str | None = None,
) -> dict:
    claims: dict = {}
    if email:
        claims["email"] = email
    if subject:
        claims["sub"] = subject
    auth: dict = {}
    if plan:
        auth["chatgpt_plan_type"] = plan
    if account_id:
        auth["chatgpt_account_id"] = account_id
    if org:
        auth["organizations"] = [{"id": org_id or "org-1", "title": org, "is_default": True}]
    if auth:
        claims["https://api.openai.com/auth"] = auth
    return claims


def _write_codex_auth(
    directory: Path, email: str, plan: str, org: str, *,
    account_id: str | None = None, subject: str | None = None, org_id: str | None = None,
    id_token: str | None = None, access_token: str | None = None,
) -> None:
    """Write a self-consistent auth.json unless a caller supplies a conflicting token."""
    directory.mkdir(parents=True, exist_ok=True)
    claims = _auth_claims(email, plan, org, account_id, subject, org_id)
    tokens: dict = {"id_token": id_token or _jwt(claims)}
    tokens["access_token"] = access_token if access_token is not None else _jwt(claims)
    if account_id:
        tokens["account_id"] = account_id
    atomic_write_json(directory / "auth.json", {"tokens": tokens})


def _write_agy_token(directory: Path, email: str | None, subject: str | None,
                     *, folder: str = "antigravity-acp", filename: str = "antigravity-oauth-token") -> None:
    token_dir = directory / folder
    token_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {}
    if email:
        payload["id_token_email"] = email
    if subject or email:
        payload["id_token"] = _jwt({"sub": subject, "email": email})
    atomic_write_json(token_dir / filename, payload)


def _executable(path: Path) -> Path:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _registry_member(directory: Path, *, key_state: str = "active", claim: str | None = None,
                     alias: str = "", is_default: bool = True, org_id: str | None = None,
                     org_name: str | None = None):
    return new_member_entry(
        source_kind="local_native",
        locator={"kind": "codex_home", "path": str(directory)},
        org_id=org_id, org_name=org_name, account_fp8="11111111", claim_digest=claim,
        identity_verified=claim is not None, is_default=is_default, alias=alias, state=key_state,
    )


@pytest.fixture
def empty_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("AI_QUOTA_HOME", "CODEX_BIN", "AGY_BIN", "BL_BIN", "MINIMAX_API_KEY",
                 "MINIMAX_CODING_API_KEY", "WORKBUDDY_COOKIE", "WORKBUDDY_BEARER_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return home


def test_existing_accounts_expose_identity_without_registry(empty_home: Path, monkeypatch, capsys):
    """A machine already signed in shows email/plan/source on `accounts list` with zero disk writes."""
    _write_codex_auth(empty_home / ".codex", DEV_EMAIL, "pro", "Studio", account_id="acct-1", subject="sub-1")
    _write_agy_token(empty_home / ".gemini", AGY_EMAIL, "subject-a")
    monkeypatch.setenv("AGY_BIN", str(_executable(empty_home.parent / "agy")))

    started = time.monotonic()
    codex = _cli(capsys, "accounts", "list", "--provider", "codex")
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, f"list must stay local and fast, took {elapsed:.3f}s"
    assert codex["accounts_error"] is None and len(codex["accounts"]) == 1
    row = codex["accounts"][0]
    assert row["account_key"] == "default" and row["source_kind"] == "codex_default"
    assert row["readonly"] is True and row["is_default"] is True and row["state"] == "active"
    assert row["identity_verified"] is False
    assert row["email"] == DEV_EMAIL and row["plan"] == "Pro"
    assert row["org_name"] == "Studio" and row["source_label"] == "~/.codex"

    agy = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert agy["accounts_error"] is None and len(agy["accounts"]) == 1
    agy_row = agy["accounts"][0]
    assert agy_row["source_kind"] == "gemini_default" and agy_row["readonly"] is True
    assert agy_row["email"] == AGY_EMAIL and agy_row["source_label"] == "~/.gemini"

    # Read-only listing must never create a registry or a snapshot, and never leak a token.
    assert not (empty_home / ".config/ai-quota-hud/accounts").exists()
    assert not (empty_home / ".config/ai-quota-hud/quota-snapshot.json").exists()


def test_single_account_providers_return_readonly_source_summary(empty_home: Path, monkeypatch, capsys):
    """Detected single-account providers list one read-only origin row; writes stay unsupported."""
    kimi_token = _jwt({"sub": "u1234567890"})
    kimi_dir = empty_home / ".kimi/credentials"
    kimi_dir.mkdir(parents=True)
    atomic_write_json(kimi_dir / "kimi-code.json", {"access_token": kimi_token})
    minimax_key = "minimax-key-value"
    monkeypatch.setenv("MINIMAX_API_KEY", minimax_key)
    workbuddy_cookie = "workbuddy-cookie-value"
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/workbuddy-session.json",
        {"cookie": workbuddy_cookie},
    )
    monkeypatch.setenv("BL_BIN", str(_executable(empty_home.parent / "bl")))

    secrets = (kimi_token, minimax_key, workbuddy_cookie, "u1234567890")
    for provider, expected in (
        ("kimi", "~/.kimi"),
        ("minimax", "环境变量"),
        ("workbuddy", "本机 WorkBuddy 会话"),
        ("alibabatokenplan", "百炼 CLI (bl)"),
    ):
        listed = _cli(capsys, "accounts", "list", "--provider", provider, secrets=secrets)
        assert listed["accounts_error"] is None, provider
        assert len(listed["accounts"]) == 1, provider
        row = listed["accounts"][0]
        assert row["account_key"] == "default" and row["source_kind"] == "local_default", provider
        assert row["readonly"] is True and row["is_default"] is True, provider
        assert row["email"] is None and row["plan"] is None and row["org_name"] is None, provider
        assert row["source_label"].startswith(expected), (provider, row["source_label"])
    assert _cli(capsys, "accounts", "list", "--provider", "kimi")["accounts"][0]["source_label"].endswith("UID …7890")

    for action, extra in (("add", ()), ("alias", ("--account", "default", "--alias", "x")),
                          ("remove", ("--account", "default")), ("default", ("--account", "default"))):
        blocked = _cli(capsys, "accounts", action, "--provider", "kimi", *extra, code=2)
        assert blocked["accounts_error"] == "unsupported", action
    assert not (empty_home / ".config/ai-quota-hud/accounts").exists()


def test_registered_members_carry_per_slot_identity(empty_home: Path, capsys):
    """Every registered slot reports its own email, plan and source label, and stays writable."""
    external = empty_home.parent / "codex_external"
    _write_codex_auth(external, DEV_EMAIL, "team", "Studio")
    slot = empty_home / ".config/ai-quota-hud/accounts/codex/homes/slot-0123456789ab"
    _write_codex_auth(slot, SLOT_EMAIL, "plus", "Personal")

    members = [
        _registry_member(external, alias="外部"),
        _registry_member(slot, is_default=False),
    ]
    registry = empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    atomic_write_json(registry, {"version": 1, "members": members})

    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert listed["accounts_error"] is None
    by_alias = {row["alias"]: row for row in listed["accounts"]}
    external_row, slot_row = by_alias["外部"], by_alias[""]
    assert external_row["email"] == DEV_EMAIL and external_row["plan"] == "Team"
    assert external_row["org_name"] == "Studio" and external_row["source_label"] == external.name
    assert external_row["readonly"] is False and "locator" not in external_row
    assert slot_row["email"] == SLOT_EMAIL and slot_row["plan"] == "Plus"
    assert slot_row["org_name"] is None and slot_row["source_label"] == "隔离槽位 (slot-0123456789ab)"
    assert slot_row["readonly"] is False
    # The on-disk registry keeps its zero-PII contract.
    disk = registry.read_text(encoding="utf-8")
    assert DEV_EMAIL not in disk and SLOT_EMAIL not in disk


def test_switched_directory_and_removed_rows_never_show_current_identity(empty_home: Path, capsys):
    """A directory that now holds another account, or a removed row, shows no identity at all."""
    stale = empty_home.parent / "codex_stale"
    _write_codex_auth(stale, DEV_EMAIL, "pro", "Studio", account_id="acct-new", subject="sub-new")
    removed = empty_home.parent / "codex_removed"
    _write_codex_auth(removed, OTHER_EMAIL, "plus", "Studio", account_id="acct-gone")
    matching = empty_home.parent / "codex_matching"
    _write_codex_auth(matching, SLOT_EMAIL, "team", "Studio", account_id="acct-same")

    members = [
        _registry_member(stale, claim=make_claim_digest("codex", "acct-old", None), alias="换号",
                         org_name="旧组织"),
        _registry_member(removed, key_state="account_missing", claim=make_claim_digest("codex", "acct-gone", None),
                         alias="已移除", is_default=False, org_name="旧组织"),
        _registry_member(matching, claim=make_claim_digest("codex", "acct-same", None), alias="一致", is_default=False),
    ]
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": members},
    )

    rows = {row["alias"]: row for row in _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"]}
    for alias in ("换号", "已移除"):
        row = rows[alias]
        assert row["email"] is None and row["plan"] is None and row["org_name"] is None, alias
        assert row["source_label"], alias
    assert rows["一致"]["email"] == SLOT_EMAIL and rows["一致"]["plan"] == "Team"


def test_conflicting_credentials_are_never_spliced(empty_home: Path, capsys):
    """Two tokens describing different subjects, or two token files, never merge into one account."""
    mixed = empty_home.parent / "codex_mixed"
    _write_codex_auth(
        mixed, DEV_EMAIL, "pro", None, account_id="acct-a", subject="sub-a",
        access_token=_jwt(_auth_claims(OTHER_EMAIL, "team", "Studio", account_id="acct-b", subject="sub-b")),
    )
    _write_agy_token(empty_home / ".gemini", None, "subject-a", folder="antigravity-cli",
                     filename="antigravity-oauth-token-unified")
    _write_agy_token(empty_home / ".gemini", AGY_EMAIL, "subject-b")
    inner_conflict = empty_home.parent / "codex_inner"
    _write_codex_auth(
        inner_conflict, DEV_EMAIL, "pro", "Studio", account_id="acct-a", subject="sub-a",
        access_token=_jwt(_auth_claims(OTHER_EMAIL, "pro", "Studio", account_id="acct-a", subject="sub-a")),
    )

    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": [_registry_member(mixed), _registry_member(inner_conflict, is_default=False)]},
    )
    rows = {row["source_label"]: row for row in _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"]}
    for row in rows.values():
        assert row["email"] is None and row["plan"] is None and row["org_name"] is None

    agy = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert agy["accounts"] == [] or agy["accounts"][0]["email"] is None


def test_antigravity_identity_follows_selected_token_file(tmp_path: Path, monkeypatch, capsys):
    """Only the selected token file speaks for the account; a same-subject file may fill a gap."""
    monkeypatch.setenv("AGY_BIN", str(_executable(tmp_path / "agy")))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)

    same = tmp_path / "same"
    same.mkdir()
    _write_agy_token(same / ".gemini", None, "subject-a", folder="antigravity-cli",
                     filename="antigravity-oauth-token-unified")
    _write_agy_token(same / ".gemini", AGY_EMAIL, "subject-a")
    monkeypatch.setenv("HOME", str(same))
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert listed["accounts"][0]["email"] == AGY_EMAIL

    conflict = tmp_path / "conflict"
    conflict.mkdir()
    _write_agy_token(conflict / ".gemini", DEV_EMAIL, "subject-x")
    _write_agy_token(conflict / ".gemini", AGY_EMAIL, "subject-y", folder="antigravity-cli",
                     filename="antigravity-oauth-token-unified")
    monkeypatch.setenv("HOME", str(conflict))
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert listed["accounts"][0]["email"] is None

    inner = tmp_path / "inner"
    inner.mkdir()
    token_dir = inner / ".gemini/antigravity-acp"
    token_dir.mkdir(parents=True)
    atomic_write_json(token_dir / "antigravity-oauth-token", {
        "id_token_email": DEV_EMAIL,
        "id_token": _jwt({"email": OTHER_EMAIL, "sub": "subject-z"}),
    })
    monkeypatch.setenv("HOME", str(inner))
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity")
    assert listed["accounts"][0]["email"] is None


def test_mailbox_validation_accepts_real_addresses_and_rejects_token_shapes(empty_home: Path, capsys):
    """Legitimate mailboxes pass; token-shaped, malformed or over-long local parts do not."""
    for good in (DESK_EMAIL, TASK_FORCE_EMAIL, "first.last+tag" + "@sub.example.test"):
        assert clean_email(good) == good, good
    rejected = (
        "bad space" + "@example.test",
        "line\nbreak" + "@example.test",
        "a" + "@localhost",
        "two" + "@a" + "@example.test",
        "user" + "@-bad.example.test",
        "user" + "@bad-.example.test",
        ".lead" + "@example.test",
        "trail." + "@example.test",
        "double..dot" + "@example.test",
        "colon:part" + "@example.test",
        "sk-" + "abcdefghijklmnop" + "@example.test",
        "Bearer " + "abcdefghijklmnop" + "@example.test",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefgh" + "@example.test",
        "0123456789abcdef01" + "@example.test",
        "x" * 65 + "@example.test",
    )
    for bad in rejected:
        assert clean_email(bad) is None, bad

    _write_codex_auth(empty_home / ".codex", DESK_EMAIL, "pro", "Studio")
    row = _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"][0]
    assert row["email"] == DESK_EMAIL and row["plan"] == "Pro"


def test_sensitive_fragments_never_reach_cli_output(empty_home: Path, capsys):
    """Directory names, plans and organizations carrying credential shapes fall back to safe text."""
    secret_dir = empty_home.parent / ("sk-" + "abcdefghijklmnop")
    _write_codex_auth(
        secret_dir, DEV_EMAIL, "Bearer " + "abcdefghijklmnop", "SK-" + "ABCDEFGHIJKLMNOP",
        account_id="acct-1", subject="sub-1",
    )
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": [_registry_member(secret_dir)]},
    )
    listed = _cli(
        capsys, "accounts", "list", "--provider", "codex",
        secrets=("sk-abcdefghijklmnop", "ABCDEFGHIJKLMNOP", "abcdefghijklmnop"),
    )
    row = listed["accounts"][0]
    assert row["source_label"] == "自定义目录"
    assert row["plan"] is None and row["org_name"] is None
    assert row["email"] == DEV_EMAIL


def test_empty_valid_registry_refreshes_the_default_account(empty_home: Path, monkeypatch, capsys):
    """After removing the last account, a valid empty registry reads the machine's own account."""
    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    _write_codex_auth(empty_home / ".codex", DEV_EMAIL, "pro", "Studio")
    registry = empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    atomic_write_json(registry, {"version": 1, "members": []})
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _Resp(json.dumps({
            "rate_limit": {"secondary_window": {"used_percent": 30, "limit_window_seconds": 604800}}
        }).encode()),
    )

    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert listed["accounts_error"] is None and len(listed["accounts"]) == 1
    assert listed["accounts"][0]["readonly"] is True

    refreshed = _cli(capsys, "refresh-now", "--provider", "codex")
    channel = next(c for c in refreshed["channels"] if c["id"] == "codex")
    assert channel["status"] == "ok" and channel["gauges"], channel
    assert "accounts" not in channel or channel["accounts"] is None

    registry.write_text("{", encoding="utf-8")
    broken = _cli(capsys, "refresh-now", "--provider", "codex")
    broken_channel = next(c for c in broken["channels"] if c["id"] == "codex")
    assert broken_channel["error_code"] == "registry_invalid"


def test_listing_reads_each_credential_file_once(empty_home: Path, monkeypatch, capsys):
    """Identity and claim candidates come from one read, so a mid-call swap cannot leak."""
    import sys

    directory = empty_home.parent / "codex_once"
    _write_codex_auth(directory, DEV_EMAIL, "pro", "Studio", account_id="acct-1", subject="sub-1")
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": [_registry_member(
            directory, claim=make_claim_digest("codex", "acct-1", None), alias="一次读",
        )]},
    )
    target = str((directory / "auth.json").resolve())
    opened = 0
    watching = True

    def hook(event, args):
        nonlocal opened
        if watching and event == "open" and args and str(args[0]) == target:
            opened += 1

    sys.addaudithook(hook)
    try:
        listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    finally:
        watching = False
    assert opened == 1, opened
    assert listed["accounts"][0]["email"] == DEV_EMAIL


def test_login_owner_identifier_keeps_verified_identity(empty_home: Path, capsys):
    """A directory identified only by login_owner_id keeps its identity until the owner changes."""
    directory = empty_home.parent / "codex_owner"
    _write_codex_auth(directory, DEV_EMAIL, "pro", "Studio")
    auth_path = directory / "auth.json"
    tokens = json.loads(auth_path.read_text())["tokens"]
    tokens["login_owner_id"] = "owner-first"
    atomic_write_json(auth_path, {"tokens": tokens})
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": [_registry_member(
            directory, claim=make_claim_digest("codex", "owner-first", None), alias="所有者",
        )]},
    )
    assert _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"][0]["email"] == DEV_EMAIL

    tokens["login_owner_id"] = "owner-next"
    tokens["id_token"] = _jwt(_auth_claims(OTHER_EMAIL, "team", "Studio"))
    tokens["access_token"] = _jwt(_auth_claims(OTHER_EMAIL, "team", "Studio"))
    atomic_write_json(auth_path, {"tokens": tokens})
    row = _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"][0]
    assert row["email"] is None and row["plan"] is None and row["org_name"] is None


def test_same_file_secret_values_never_reach_display_fields(empty_home: Path, capsys):
    """Raw values from the same read, including refresh tokens, are never echoed back."""
    marker = "FixtureOpaqueRefOnly"
    directory = empty_home / "local" / marker / "project"
    _write_codex_auth(directory, DEV_EMAIL, marker, marker, account_id="acct-1", subject="sub-1")
    auth_path = directory / "auth.json"
    tokens = json.loads(auth_path.read_text())["tokens"]
    tokens["refresh_token"] = marker
    atomic_write_json(auth_path, {"tokens": tokens})
    atomic_write_json(
        empty_home / ".config/ai-quota-hud/accounts/codex/local-registry.json",
        {"version": 1, "members": [_registry_member(directory, alias="原值")]},
    )
    row = _cli(capsys, "accounts", "list", "--provider", "codex", secrets=(marker,))["accounts"][0]
    assert row["source_label"] == "自定义目录"
    assert row["plan"] is None and row["org_name"] is None
    assert row["email"] == DEV_EMAIL


def test_multi_level_domains_and_masked_conflicts(empty_home: Path, monkeypatch, capsys):
    """Ordinary multi-level domains pass; a masked claim still counts as a conflict."""
    from ai_quota_daemon.account_identity import clean_email

    for good in ("user" + "@research.institute.test", "user" + "@research.example.test"):
        assert clean_email(good) == good
    assert clean_email("person+0123456789abcdef" + "@example.test") is None

    _write_codex_auth(empty_home / ".codex", "user" + "@research.institute.test", "pro", "Studio")
    assert _cli(capsys, "accounts", "list", "--provider", "codex")["accounts"][0]["email"] == (
        "user" + "@research.institute.test"
    )

    monkeypatch.setenv("AGY_BIN", str(_executable(empty_home.parent / "agy")))
    token_dir = empty_home / ".gemini/antigravity-cli"
    token_dir.mkdir(parents=True)
    atomic_write_json(token_dir / "antigravity-oauth-token-unified", {
        "id_token_email": AGY_EMAIL,
        "id_token": _jwt({"email": "person+0123456789abcdef" + "@example.test", "sub": "other"}),
    })
    assert _cli(capsys, "accounts", "list", "--provider", "antigravity")["accounts"][0]["email"] is None


def test_missing_credentials_yield_no_synthetic_account(empty_home: Path, monkeypatch, capsys):
    """Without local credentials a provider lists nothing at all, never a placeholder row."""
    absent = str(empty_home.parent / "absent-binary")
    monkeypatch.setenv("AGY_BIN", absent)
    monkeypatch.setenv("BL_BIN", absent)
    for provider in ("codex", "antigravity", "kimi", "minimax", "workbuddy", "alibabatokenplan"):
        listed = _cli(capsys, "accounts", "list", "--provider", provider)
        assert listed["accounts_error"] is None, provider
        assert listed["accounts"] == [], provider
    assert CodexProvider().detect(empty_home) is False
    assert AntigravityProvider().detect(empty_home) is False
    assert list(empty_home.iterdir()) == []
