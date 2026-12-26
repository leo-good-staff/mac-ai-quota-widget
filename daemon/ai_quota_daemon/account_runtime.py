"""Independent local account runtime, capability formatting, and revocation pipeline."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import os
from pathlib import Path
import threading
import time
from typing import Any

from .account_registry import (
    apply_default,
    apply_login_replacement,
    apply_removal,
    edit_local_members,
    load_local_members_locked,
    local_registry_lock,
    local_registry_path,
    public_member,
    read_local_members,
    resolve_locator_path,
    safe_label,
    valid_claim_digest,
    valid_key,
)
from .account_identity import (
    DirectoryView,
    directory_metadata,
    directory_source_label,
    directory_view,
    single_account_source_label,
)
from .base import ChannelResult
from .config import load_daemon_config
from .credentials import atomic_write_json
from .schema import AccountQuota, ChannelQuota, SnapshotV2, utc_iso
from .store import acquire_refresh_lock, load_snapshot, save_snapshot, snapshot_path

_SINGLE_CAPS = {
    "quota_scope": "single_only",
    "manage_mode": "local_registry",
    "isolation_verified": False,
    "supports_add_remove": False,
}


class RevocationError(RuntimeError):
    """Raised when snapshot-first revocation fails and caller must not overwrite the snapshot."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


def format_capabilities(raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Emit independent multi-account capability fields plus read-only legacy compatibility fields."""
    src = raw or _SINGLE_CAPS
    scope = src.get("quota_scope") if src.get("quota_scope") in ("single_only", "multi_isolated") else "single_only"
    multi = scope == "multi_isolated"
    return {
        "quota_scope": scope,
        "manage_mode": "local_registry",
        "isolation_verified": bool(src.get("isolation_verified")) and multi,
        "supports_add_remove": bool(src.get("supports_add_remove")) and multi,
        "exec_scope": "inspect_only",
        "runtime_lock_basis": "none",
        "runtime_lock_verified": False,
        "exec_verified": False,
    }


def _quarantine_snapshot(snap_file: Path) -> bool:
    """Quarantine an unreplaceable visible snapshot; return True only when path is gone."""
    if not snap_file.exists() and not snap_file.is_symlink():
        return True
    ts_ms = int(time.time() * 1000)
    candidate = snap_file.with_name(f"quota-snapshot.corrupt-{ts_ms}.json")
    counter = 1
    while candidate.exists():
        candidate = snap_file.with_name(f"quota-snapshot.corrupt-{ts_ms}-{counter}.json")
        counter += 1
    try:
        os.replace(snap_file, candidate)
    except OSError:
        try:
            snap_file.unlink(missing_ok=True)
        except OSError:
            pass
    return not snap_file.exists() and not snap_file.is_symlink()


def _commit_revocation_locked(
    home: Path,
    reg_path: Path,
    target_members: list[dict[str, Any]],
    updated_snapshot: SnapshotV2 | None,
) -> tuple[str | None, str | None]:
    """Commit strictly as: (1) replace visible snapshot, (2) commit local-registry.json.

    Caller MUST hold `refresh-now.lock` -> `local-registry.lock`.
    """
    snap_file = snapshot_path(home)
    if snap_file.exists() or snap_file.is_symlink():
        if updated_snapshot is None:
            if _quarantine_snapshot(snap_file):
                return "revocation_snapshot_failed", "现有快照损坏且已隔离，登记未修改，请重试"
            return "revocation_failed", "快照隔离失败，旧快照仍可见，撤销未成功"
        try:
            save_snapshot(updated_snapshot, home)
        except Exception:
            if _quarantine_snapshot(snap_file):
                return "revocation_snapshot_failed", "快照替换失败，已隔离旧快照，登记未修改，请稍后重试"
            return "revocation_failed", "快照替换与隔离均失败，旧快照仍可见，撤销未成功"
    try:
        atomic_write_json(reg_path, {"version": 1, "members": target_members}, mode=0o600)
    except Exception:
        return "revocation_registry_failed", "可见快照已撤销，但登记提交失败，可安全重试"
    return None, None


def _build_account_quota(
    member: dict[str, Any], *, status: str, error_code: str | None,
    gauges: list | None = None, updated_at: str | None = None,
    identity_verified: bool | None = None, claim_digest: str | None = None, round_num: int = 0,
) -> AccountQuota:
    pub = public_member(member)
    state = pub.pop("state")
    verified = pub["identity_verified"] if identity_verified is None else bool(identity_verified)
    if not verified or error_code not in (None, "limits_missing"):
        verified, claim, final_gauges, final_updated = False, None, [], None
    else:
        raw_claim = pub["claim_digest"] if claim_digest is None else claim_digest
        claim = raw_claim if valid_claim_digest(raw_claim) else None
        final_gauges = [] if error_code == "limits_missing" else list(gauges or [])
        final_updated = updated_at if final_gauges else None
    if error_code is None and state != "active":
        error_code = "identity_unknown" if state == "unknown" else state
        verified, claim, final_gauges, final_updated = False, None, [], None
    pub["identity_verified"] = verified
    pub["claim_digest"] = claim
    return AccountQuota(
        **pub, status=status, error_code=error_code, updated_at=final_updated,
        gauges=final_gauges, credits=None, round=round_num,
    )


def _account_from_reading(member: dict[str, Any], cid: str, reading: dict[str, Any], round_num: int = 0) -> AccountQuota:
    ch_gauges = (reading.get("gauges_by_channel") or {}).get(cid) or []
    ch_err = reading.get("error_code")
    if ch_err is None and not ch_gauges:
        ch_err = "limits_missing"
    ch_status = "ok" if ch_err is None else reading.get("status", "unknown")
    return _build_account_quota(
        member, status=ch_status, error_code=ch_err, gauges=ch_gauges,
        updated_at=reading.get("updated_at") if ch_gauges else None,
        identity_verified=reading.get("identity_verified", False),
        claim_digest=reading.get("claim_digest"), round_num=round_num,
    )


def _revoked_account_quota(member: dict[str, Any], round_num: int = 0) -> AccountQuota:
    return AccountQuota(
        account_key=member["account_key"],
        alias=member.get("alias", "") if safe_label(member.get("alias", "")) else "",
        source_kind=member["source_kind"], org_id=member.get("org_id"), org_name=member.get("org_name"),
        account_fp8=member["account_fp8"], identity_verified=False, is_default=False,
        gen=int(member["gen"]), status="unknown", error_code="account_missing",
        updated_at=None, gauges=[], credits=None, round=round_num, claim_digest=None,
    )


def _apply_channel_top_level(channel: ChannelQuota, accounts: list[AccountQuota]) -> ChannelQuota:
    default = next((a for a in accounts if a.is_default), None)
    if default is not None:
        return replace(
            channel, detected=True, status=default.status, error_code=default.error_code,
            updated_at=default.updated_at, gauges=list(default.gauges), credits=default.credits,
            accounts=accounts,
        )
    return replace(
        channel, detected=True, status="unknown", error_code="account_missing",
        updated_at=None, gauges=[], credits=None, accounts=accounts,
    )


def _apply_snapshot_mutation(
    snapshot: SnapshotV2 | None, provider_id: str, channel_ids: tuple[str, ...], *,
    target_members: list[dict[str, Any]], removed_key: str | None = None,
    replaced_map: dict[str, tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]] | None = None,
    include_created: bool = True,
) -> SnapshotV2 | None:
    if snapshot is None:
        return None
    member_by_key = {m["account_key"]: m for m in target_members}
    created_keys = {
        created_m["account_key"]
        for (_old_m, created_m, _out) in (replaced_map or {}).values()
        if created_m is not None
    }
    new_channels: list[ChannelQuota] = []
    for ch in snapshot.channels:
        if ch.provider != provider_id or ch.id not in channel_ids or ch.accounts is None:
            new_channels.append(ch)
            continue
        updated_accounts: list[AccountQuota] = []
        seen_keys: set[str] = set()
        for acc in ch.accounts:
            key = acc.account_key
            if (removed_key is not None and key == removed_key) or key not in member_by_key:
                continue
            reg_m = member_by_key[key]
            seen_keys.add(key)
            if (replaced_map and key in replaced_map) or reg_m.get("state") == "account_missing" or int(reg_m["gen"]) > acc.gen:
                updated_accounts.append(_revoked_account_quota(reg_m, round_num=ch.round))
            else:
                updated_accounts.append(replace(acc, is_default=bool(reg_m.get("is_default"))))
        if include_created:
            for _old_key, (_old_m, created_m, out) in (replaced_map or {}).items():
                if created_m is None or created_m["account_key"] in seen_keys:
                    continue
                err = out.get("error_code")
                reading = {
                    "status": "ok" if err is None else ("auth_required" if err == "auth_blocked" else "unknown"),
                    "error_code": err, "identity_verified": created_m["identity_verified"],
                    "claim_digest": created_m.get("claim_digest"),
                    "gauges_by_channel": out.get("gauges_by_channel") or {},
                    "updated_at": out.get("updated_at"),
                }
                updated_accounts.append(_account_from_reading(created_m, ch.id, reading, round_num=ch.round))
        # When pre-revoking before registry commit, never project default onto an unregistered key.
        if not include_created and any(m.get("is_default") and m["account_key"] in created_keys for m in target_members):
            updated_accounts = [replace(a, is_default=False) for a in updated_accounts]
        new_channels.append(_apply_channel_top_level(ch, updated_accounts))
    return SnapshotV2(
        generated_at=utc_iso(), auto_refresh=dict(snapshot.auto_refresh),
        channels=new_channels, provider_registry=[dict(item) for item in snapshot.provider_registry],
    )


def _apply_provider_error_snapshot(
    snapshot: SnapshotV2 | None, provider_id: str, channel_ids: tuple[str, ...], error_code: str,
) -> SnapshotV2 | None:
    if snapshot is None:
        return None
    new_channels: list[ChannelQuota] = []
    for ch in snapshot.channels:
        if ch.provider != provider_id or ch.id not in channel_ids or ch.accounts is None:
            new_channels.append(ch)
            continue
        cleared = [
            _revoked_account_quota(
                {
                    "account_key": a.account_key, "alias": a.alias, "source_kind": a.source_kind,
                    "org_id": a.org_id, "org_name": a.org_name, "account_fp8": a.account_fp8, "gen": a.gen,
                },
                round_num=a.round,
            )
            if a.error_code == "account_missing" and error_code == "isolation_unverified"
            else replace(
                a, identity_verified=False, claim_digest=None, status="unknown",
                error_code=error_code, updated_at=None, gauges=[], credits=None,
            )
            for a in ch.accounts
        ]
        top = replace(
            ch, detected=True, status="unknown", error_code=error_code,
            updated_at=None, gauges=[], credits=None, accounts=cleared, accounts_error=error_code,
        )
        new_channels.append(top)
    registry = [
        {**dict(item), "isolation_verified": False} if item.get("id") == provider_id else dict(item)
        for item in snapshot.provider_registry
    ]
    return SnapshotV2(
        generated_at=utc_iso(), auto_refresh=dict(snapshot.auto_refresh),
        channels=new_channels, provider_registry=registry,
    )


def _degrade_provider_on_disk(home: Path, plugin, reg_path: Path, error_code: str) -> tuple[str | None, str | None]:
    """Synchronously degrade snapshot (and registry if valid) for isolation_unverified / registry_invalid."""
    snap_file = snapshot_path(home)
    with local_registry_lock(reg_path):
        target_members: list[dict[str, Any]] | None = None
        if error_code == "isolation_unverified" and (reg_path.exists() or reg_path.is_symlink()):
            try:
                _data, members = load_local_members_locked(reg_path, home=home)
                target_members = [
                    {**m, "state": "isolation_unverified", "identity_verified": False}
                    if m.get("state") != "account_missing" else dict(m)
                    for m in members
                ]
            except ValueError:
                target_members = None
        if snap_file.exists() or snap_file.is_symlink():
            updated = _apply_provider_error_snapshot(
                load_snapshot(home), plugin.provider_id, plugin.channel_ids, error_code,
            )
            if updated is None:
                if _quarantine_snapshot(snap_file):
                    return "revocation_snapshot_failed", "现有快照损坏且已隔离，旧读数已撤下"
                return "revocation_failed", "快照隔离失败，旧快照仍可见"
            try:
                save_snapshot(updated, home)
            except Exception:
                if _quarantine_snapshot(snap_file):
                    return "revocation_snapshot_failed", "快照替换失败，已隔离旧快照"
                return "revocation_failed", "快照替换与隔离均失败，旧快照仍可见"
        if target_members is not None:
            try:
                atomic_write_json(reg_path, {"version": 1, "members": target_members}, mode=0o600)
            except Exception:
                return "revocation_registry_failed", "快照已降级清空，但登记提交失败，可安全重试"
    return None, None


def _commit_member_change(plugin, home: Path, path: Path, key: str | None, result: dict[str, Any], *, remove: bool) -> dict[str, Any]:
    if not key or not valid_key(key):
        result["accounts_error"] = "account_missing"
        return result
    try:
        with local_registry_lock(path):
            _data, members = load_local_members_locked(path, home=home)
            if remove:
                target_members, removed = apply_removal(members, key)
                ok = removed is not None
            else:
                target_members, ok = apply_default(members, key)
            if not ok:
                result["accounts_error"] = "account_missing"
                result["accounts"] = [public_member(m) for m in members]
                return result
            updated_snapshot = _apply_snapshot_mutation(
                load_snapshot(home), plugin.provider_id, plugin.channel_ids,
                target_members=target_members, removed_key=key if remove else None,
            )
            err, msg = _commit_revocation_locked(home, path, target_members, updated_snapshot)
            if err:
                result["accounts_error"], result["message"] = err, msg
                result["accounts"] = [public_member(m) for m in members]
                return result
            result["accounts"] = [public_member(m) for m in target_members]
            if remove and removed is not None:
                cleanup = getattr(plugin.account_adapter, "remove_account_cache", None)
                if cleanup is not None:
                    try:
                        cleanup(home, removed["locator"])
                    except OSError:
                        result["message"] = "账号已移除，但 SQLite 缓存清理失败"
            return result
    except ValueError:
        result["accounts_error"] = "registry_invalid"
        return result


def _member_claim_matches(member: dict[str, Any], candidates: set[str]) -> bool:
    """A verified member only keeps its identity while local credentials reproduce its claim."""
    claim = member.get("claim_digest")
    if not valid_claim_digest(claim):
        return True
    return bool(candidates) and claim in candidates


def _decorate_listed_member(member: dict[str, Any], provider_id: str, home: Path) -> dict[str, Any]:
    """Attach in-memory identity fields to a registered member for `accounts list` only."""
    row = public_member(member)
    registered_org = row.get("org_name")
    row["readonly"] = False
    row["email"] = None
    row["plan"] = None
    row["org_name"] = None
    row["source_label"] = None
    locator = member.get("locator")
    if not isinstance(locator, dict):
        return row
    directory = resolve_locator_path(locator, home)
    if directory is None:
        return row
    is_default = locator.get("kind") in ("codex_default", "gemini_default")
    org_id = member.get("org_id")
    try:
        view = directory_view(provider_id, directory, (org_id,) if isinstance(org_id, str) else ())
    except (OSError, ValueError, TypeError):
        view = DirectoryView({}, set(), ())
    try:
        row["source_label"] = directory_source_label(
            directory, home, provider_id, is_default=is_default, raw_values=view.raw_values,
        )
    except (OSError, ValueError, TypeError):
        pass
    if member.get("state") != "account_missing" and _member_claim_matches(member, view.candidates):
        row["email"] = view.meta.get("email")
        row["plan"] = view.meta.get("plan")
        row["org_name"] = view.meta.get("org_name") or registered_org
    return row


def _local_default_account(plugin, home: Path) -> list[dict[str, Any]]:
    """Read-only synthetic row describing the account this machine is already signed in with."""
    provider_id = plugin.provider_id
    try:
        detected = bool(plugin.detect(home))
    except (OSError, ValueError, TypeError):
        detected = False
    if not detected:
        return []
    if provider_id in ("codex", "antigravity"):
        source_kind = "codex_default" if provider_id == "codex" else "gemini_default"
        directory = resolve_locator_path({"kind": source_kind}, home)
        meta = (
            directory_metadata(provider_id, directory, home, is_default=True)
            if directory is not None else {}
        )
    else:
        source_kind = "local_default"
        meta = {"source_label": single_account_source_label(provider_id, home)}
    return [{
        "account_key": "default",
        "alias": "",
        "source_kind": source_kind,
        "is_default": True,
        "readonly": True,
        "state": "active",
        "identity_verified": False,
        "email": meta.get("email"),
        "plan": meta.get("plan"),
        "org_name": meta.get("org_name"),
        "source_label": meta.get("source_label"),
    }]


def account_command(
    plugin, home: Path, action: str, key: str | None = None, alias: str | None = None,
    *, codex_home: str | None = None, gemini_dir: str | None = None,
    collapse_matching_default: bool = False,
    adopt_isolated_slot: bool = False,
    _commit_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute accounts CLI action. Only alias/remove/default callers hold refresh-now.lock.

    `list` is read-only (atomic local-registry.json read) and `add` locks only its final commits,
    so neither blocks on a slow background poll.
    """
    adapter = getattr(plugin, "account_adapter", None)
    result: dict[str, Any] = {
        "provider_id": plugin.provider_id, **format_capabilities(plugin.account_capabilities(home)),
        "accounts": [], "accounts_error": None,
    }
    if adapter is None:
        if action != "list":
            result["accounts_error"] = "unsupported"
            return result
        result["accounts"] = _local_default_account(plugin, home)
        return result
    path = local_registry_path(home, plugin.provider_id)

    if action == "list":
        members, err = read_local_members(home, plugin.provider_id)
        result["accounts_error"] = err
        if err:
            return result
        result["accounts"] = (
            [_decorate_listed_member(m, plugin.provider_id, home) for m in members]
            if members else _local_default_account(plugin, home)
        )
        return result

    if action == "alias":
        alias_val = "" if alias is None else alias
        if not key or not valid_key(key):
            result["accounts_error"] = "account_missing"
            return result
        if alias_val != "" and not safe_label(alias_val):
            result["accounts_error"] = "invalid_alias"
            return result
        try:
            with edit_local_members(path, home=home) as members:
                member = next((m for m in members if m["account_key"] == key), None)
                if member is None:
                    result["accounts_error"] = "account_missing"
                else:
                    member["alias"] = alias_val
                result["accounts"] = [public_member(m) for m in members]
        except ValueError:
            result["accounts_error"] = "registry_invalid"
            return result
        if not result["accounts_error"] and (snapshot := load_snapshot(home)):
            changed = False
            for ch in snapshot.channels:
                if ch.provider == plugin.provider_id:
                    for acc in ch.accounts or []:
                        if acc.account_key == key:
                            acc.alias = alias_val
                            changed = True
            if changed:
                save_snapshot(snapshot, home)
        return result

    if action in ("default", "remove"):
        return _commit_member_change(plugin, home, path, key, result, remove=(action == "remove"))

    if action == "add":
        if _commit_meta is not None:
            _commit_meta.clear()
        alias_val = "" if alias is None else alias
        if alias_val != "" and not safe_label(alias_val):
            result["accounts_error"] = "invalid_alias"
            return result
        if plugin.provider_id == "codex" and not codex_home:
            result["accounts_error"], result["message"] = "invalid_codex_home", "请通过 --codex-home 指定独立账号目录"
            return result
        if plugin.provider_id == "antigravity" and not gemini_dir:
            result["accounts_error"], result["message"] = "invalid_gemini_dir", "请通过 --gemini-dir 指定独立账号目录"
            return result
        if plugin.provider_id not in ("codex", "antigravity"):
            result["accounts_error"] = "unsupported"
            return result
        existing, reg_err = read_local_members(home, plugin.provider_id)
        if reg_err:
            result["accounts_error"] = reg_err
            return result
        active_config = load_daemon_config(home, plugins=[plugin])
        add_timeout = active_config.timeout_for(plugin.provider_id, default_timeout=plugin.default_timeout)
        new_entries, add_err, iso_ok, message = adapter.prepare_add(
            home,
            {
                "codex_home": codex_home,
                "gemini_dir": gemini_dir,
                "alias": alias_val,
                "collapse_matching_default": bool(collapse_matching_default),
                "adopt_isolated_slot": bool(adopt_isolated_slot),
            },
            existing or [],
            add_timeout,
        )
        result["isolation_verified"] = bool(iso_ok)
        if add_err:
            result["accounts_error"] = add_err
            if message:
                result["message"] = message
            if add_err == "isolation_unverified":
                with acquire_refresh_lock(home):
                    deg_err, deg_msg = _degrade_provider_on_disk(home, plugin, path, "isolation_unverified")
                if deg_err == "revocation_failed":
                    result["accounts_error"], result["message"] = deg_err, deg_msg
                existing, _ = read_local_members(home, plugin.provider_id)
            result["accounts"] = [public_member(m) for m in (existing or [])]
            return result
        try:
            with acquire_refresh_lock(home):
                with edit_local_members(path, home=home) as members:
                    active = [m for m in members if m.get("state") != "account_missing"]
                    active_paths = {resolve_locator_path(m["locator"], home) for m in active}
                    default_kind = "codex_default" if plugin.provider_id == "codex" else "gemini_default"
                    isolated_kind = "codex_home" if plugin.provider_id == "codex" else "gemini_dir"
                    adoptions: list[tuple[dict[str, Any], dict[str, Any]]] = []
                    pending_entries: list[dict[str, Any]] = []
                    for entry in new_entries:
                        adopt_target_key = entry.pop("_adopt_target_key", None)
                        implicit_default = entry.pop("_implicit_default_backfill", False)
                        resolved = resolve_locator_path(entry["locator"], home)
                        if resolved is None:
                            result["accounts_error"] = "forbidden_path"
                            return result
                        if implicit_default and active:
                            continue
                        if adopt_target_key is not None:
                            matched = next(
                                (m for m in active if m["account_key"] == adopt_target_key),
                                None,
                            )
                            if matched is None:
                                result["accounts_error"] = "account_missing"
                                result["accounts"] = [public_member(m) for m in members]
                                return result
                            can_adopt = (
                                adopt_isolated_slot
                                and matched["locator"].get("kind") == default_kind
                                and matched.get("claim_digest") == entry.get("claim_digest")
                                and entry["locator"].get("kind") == isolated_kind
                                and resolved != resolve_locator_path({"kind": default_kind}, home)
                                and resolved not in active_paths
                            )
                            if not can_adopt:
                                result["accounts_error"] = "identity_conflict"
                                result["accounts"] = [public_member(m) for m in members]
                                return result
                            adoptions.append((matched, entry))
                            continue
                        matched = next(
                            (m for m in active if m.get("claim_digest") == entry.get("claim_digest")),
                            None,
                        )
                        if matched is not None or resolved in active_paths:
                            result["accounts_error"] = "identity_conflict"
                            if matched is not None and matched["locator"].get("kind") != default_kind:
                                result["message"] = "该账号已独立登记，无需重复添加"
                            result["accounts"] = [public_member(m) for m in members]
                            return result
                        pending_entries.append(entry)
                    has_default = any(m.get("is_default") for m in active)
                    for index, entry in enumerate(pending_entries):
                        entry["is_default"] = not has_default and index == 0
                    for matched, entry in adoptions:
                        for field in (
                            "source_kind", "locator", "org_id", "org_name", "account_fp8",
                            "claim_digest", "identity_verified", "state",
                        ):
                            matched[field] = entry[field]
                        if alias_val:
                            matched["alias"] = alias_val
                    members.extend(pending_entries)
                    if _commit_meta is not None:
                        _commit_meta.update({
                            "added_keys": [m["account_key"] for m in pending_entries],
                            "adopted_keys": [m["account_key"] for m, _entry in adoptions],
                            "used_default": (
                                not adoptions
                                and len(pending_entries) == 1
                                and pending_entries[0]["locator"].get("kind") == default_kind
                            ),
                        })
                    result["accounts"] = [public_member(m) for m in members]
        except ValueError:
            result["accounts_error"] = "registry_invalid"
        return result

    result["accounts_error"] = "unsupported"
    return result


class AccountBatch:
    """Per-pass coordinator for independent local multi-account providers."""

    def __init__(
        self, home: Path, refresh: bool, account: str | None = None,
        snapshot_lock: threading.Lock | None = None,
    ):
        self.home, self.account, self.refresh = home, account, refresh
        self._snapshot_lock = snapshot_lock or threading.Lock()
        self.revocation_error: RevocationError | None = None
        self._initial_snapshot = load_snapshot(home)
        self.bound = {
            c.provider for c in (self._initial_snapshot.channels if self._initial_snapshot else ())
            if c.accounts and any(a.source_kind != "ao_managed" for a in c.accounts)
        }
        self.isolation_state: dict[str, bool] = {}

    @property
    def revocation_aborted(self) -> bool:
        return self.revocation_error is not None

    def enabled(self, plugin) -> bool:
        if getattr(plugin, "account_adapter", None) is None:
            return False
        members, err = read_local_members(self.home, plugin.provider_id)
        if err:
            # A corrupt registry must keep failing loudly instead of silently falling back.
            return True
        if members is not None:
            # A valid but empty registry means the last account was removed: read the
            # machine's own default account exactly like `accounts list` already does.
            return bool(members)
        return plugin.provider_id in self.bound

    def capabilities_for(self, plugin, existing_snapshot: SnapshotV2 | None = None) -> dict[str, Any]:
        caps = dict(plugin.account_capabilities(self.home))
        provider_id = plugin.provider_id
        if provider_id in self.isolation_state:
            caps["isolation_verified"] = bool(self.isolation_state[provider_id])
            return caps

        # A skipped or still pending provider can only retain a non-revoked verification.
        members, err = read_local_members(self.home, provider_id)
        previous = existing_snapshot or self._initial_snapshot
        caps["isolation_verified"] = (
            err is None and bool(members)
            and any(m.get("state") != "account_missing" for m in members)
            and not any(m.get("state") == "isolation_unverified" for m in members)
            and previous is not None
            and any(p.get("id") == provider_id and p.get("isolation_verified") is True
                    for p in previous.provider_registry)
            and not any(c.provider == provider_id and c.accounts_error == "isolation_unverified"
                        for c in previous.channels)
        )
        return caps

    def select(self, plugins, config):
        if self.account is None:
            return plugins
        if not valid_key(self.account):
            raise ValueError("account_missing")
        candidates = [p for p in plugins if getattr(p, "account_adapter", None) is not None]
        if not candidates:
            raise ValueError("unsupported")
        matches: list[tuple[Any, str]] = []
        for plugin in candidates:
            members, err = read_local_members(self.home, plugin.provider_id)
            if err:
                with self._snapshot_lock:
                    deg_err, deg_msg = _degrade_provider_on_disk(
                        self.home, plugin, local_registry_path(self.home, plugin.provider_id), err,
                    )
                    if deg_err == "revocation_failed":
                        self.revocation_error = RevocationError(deg_err, deg_msg or deg_err)
                        raise self.revocation_error
                raise ValueError(err)
            for m in members or ():
                if self.account == "default":
                    if m.get("is_default") and m.get("state") != "account_missing":
                        matches.append((plugin, m["account_key"]))
                elif m["account_key"] == self.account:
                    matches.append((plugin, m["account_key"]))
        if len(matches) != 1:
            raise ValueError("account_missing")
        plugin, self.account = matches[0]
        return [plugin]

    @staticmethod
    def _channel_result(
        cid: str, accounts: list[AccountQuota], *, target_key: str | None, default_key: str | None,
        accounts_error: str | None, fallback_status: str = "unknown", fallback_error: str = "account_missing",
        preserve_round: bool = False,
    ) -> ChannelResult:
        default = next((a for a in accounts if target_key or a.is_default), None)
        res = ChannelResult.failure(cid, fallback_status, fallback_error)
        if default is not None:
            res.status, res.error_code = default.status, default.error_code
            res.gauges, res.updated_at = list(default.gauges), default.updated_at
        res.accounts, res.accounts_error = accounts, accounts_error
        res.target_account, res.default_account = target_key, default_key
        res.preserve_round = preserve_round
        return res

    def _fail_all(
        self, plugin, members: list[dict[str, Any]], error: str, *,
        target_key: str | None = None, preserve_round: bool = False,
    ) -> list[ChannelResult]:
        status = "timeout" if error == "timeout" else "unknown"
        selected = [m for m in members if not target_key or m["account_key"] == target_key]
        default_key = next((m["account_key"] for m in members if m.get("is_default")), None)
        return [
            self._channel_result(
                cid,
                [
                    _build_account_quota(
                        m, status="unknown" if m.get("state") == "account_missing" else status,
                        error_code="account_missing" if m.get("state") == "account_missing" else error,
                        identity_verified=False, claim_digest=None, gauges=[], updated_at=None,
                    )
                    for m in selected
                ],
                target_key=target_key, default_key=default_key, accounts_error=error,
                fallback_status=status, fallback_error=error, preserve_round=preserve_round,
            )
            for cid in plugin.channel_ids
        ]

    def _commit_replacements(
        self, plugin, reg_path: Path, replacements: dict[str, dict[str, Any]],
        state_updates: dict[str, dict[str, Any]], final_readings: dict[str, dict[str, Any]],
    ) -> list[ChannelResult]:
        # Lock order strictly: refresh-now.lock -> _snapshot_lock -> local-registry.lock
        with self._snapshot_lock:
            if self.revocation_error is not None:
                raise self.revocation_error
            with local_registry_lock(reg_path):
                _data, current_members = load_local_members_locked(reg_path, home=self.home)
                target_members = [dict(m) for m in current_members]
                replaced_map: dict[str, tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]] = {}
                for old_key, out in replacements.items():
                    target_members, old_m, created_m = apply_login_replacement(
                        target_members, old_key, {
                            "org_id": out.get("org_id"), "org_name": out.get("org_name"),
                            "account_fp8": out["account_fp8"], "claim_digest": out["claim_digest"],
                            "identity_verified": True,
                        },
                    )
                    if old_m is not None:
                        replaced_map[old_key] = (old_m, created_m, out)
                        if created_m is not None:
                            err = out.get("error_code")
                            final_readings[created_m["account_key"]] = {
                                "status": "ok" if err is None else "unknown", "error_code": err,
                                "identity_verified": True, "claim_digest": created_m["claim_digest"],
                                "gauges_by_channel": out.get("gauges_by_channel") or {},
                                "updated_at": out.get("updated_at"),
                            }
                for k, upd in state_updates.items():
                    for m in target_members:
                        if m["account_key"] == k and m.get("state") != "account_missing":
                            m.update(upd)
                snapshot = load_snapshot(self.home)
                # Step 1+2: pre-registry snapshot revokes old A ONLY (never publishes unregistered C).
                pre_snapshot = _apply_snapshot_mutation(
                    snapshot, plugin.provider_id, plugin.channel_ids,
                    target_members=target_members, replaced_map=replaced_map, include_created=False,
                )
                err, msg = _commit_revocation_locked(self.home, reg_path, target_members, pre_snapshot)
                if err:
                    self.revocation_error = RevocationError(err, msg or err)
                    raise self.revocation_error
                # Step 3 succeeded: C is now committed in local-registry.json; safe to publish C.
                if snapshot is not None:
                    post_snapshot = _apply_snapshot_mutation(
                        snapshot, plugin.provider_id, plugin.channel_ids,
                        target_members=target_members, replaced_map=replaced_map, include_created=True,
                    )
                    if post_snapshot is not None:
                        with contextlib.suppress(Exception):
                            save_snapshot(post_snapshot, self.home)
                default_key = next((m["account_key"] for m in target_members if m.get("is_default")), None)
                preserve = self.account is not None
                results: list[ChannelResult] = []
                for cid in plugin.channel_ids:
                    accounts: list[AccountQuota] = []
                    for m in target_members:
                        k = m["account_key"]
                        if m.get("state") == "account_missing" or k in replaced_map:
                            accounts.append(_revoked_account_quota(m))
                        elif k in final_readings:
                            accounts.append(_account_from_reading(m, cid, final_readings[k]))
                        elif (prev_acc := self._find_prev_account(snapshot, cid, k)) is not None:
                            accounts.append(replace(prev_acc, is_default=bool(m.get("is_default"))))
                        else:
                            accounts.append(_build_account_quota(
                                m, status="unknown", error_code="identity_unknown",
                                identity_verified=False, claim_digest=None,
                            ))
                    results.append(self._channel_result(
                        cid, accounts, target_key=None, default_key=default_key,
                        accounts_error=None, preserve_round=preserve,
                    ))
                return results

    def fetch(self, plugin, timeout: float) -> list[ChannelResult]:
        adapter = plugin.account_adapter
        reg_path = local_registry_path(self.home, plugin.provider_id)
        members, reg_err = read_local_members(self.home, plugin.provider_id)
        if reg_err or members is None:
            self.isolation_state[plugin.provider_id] = False
            return [self._invalid_registry_result(cid) for cid in plugin.channel_ids]
        if not members:
            self.isolation_state[plugin.provider_id] = False
            return [self._empty_registry_result(cid) for cid in plugin.channel_ids]

        targets = [m for m in members if not self.account or m["account_key"] == self.account]
        if self.account and not targets:
            self.isolation_state[plugin.provider_id] = False
            return [self._invalid_registry_result(cid) for cid in plugin.channel_ids]

        iso_ok, canary_err = adapter.check_isolation_canary(timeout, home=self.home)
        self.isolation_state[plugin.provider_id] = bool(iso_ok)
        if not iso_ok:
            if canary_err == "isolation_unverified":
                try:
                    with edit_local_members(reg_path, home=self.home) as reg:
                        for m in reg:
                            if m.get("state") != "account_missing":
                                m["state"], m["identity_verified"] = "isolation_unverified", False
                        members = [dict(m) for m in reg]
                except ValueError:
                    return [self._invalid_registry_result(cid) for cid in plugin.channel_ids]
            return self._fail_all(
                plugin, members, canary_err or "isolation_unverified",
                target_key=None if canary_err == "isolation_unverified" else self.account,
                preserve_round=(canary_err == "isolation_unverified" and self.account is not None),
            )

        owner_by_claim = {
            m["claim_digest"]: (m["account_key"], resolve_locator_path(m["locator"], self.home))
            for m in members if m.get("state") != "account_missing" and m.get("claim_digest")
        }
        raw_outcomes: dict[str, dict[str, Any]] = {}
        live_claims: dict[str, list[str]] = {}
        for m in targets:
            key = m["account_key"]
            if m.get("state") == "account_missing":
                raw_outcomes[key] = {"error_code": "account_missing", "identity_verified": False}
                continue
            outcome = adapter.fetch_account(m, self.home, timeout)
            raw_outcomes[key] = outcome
            claim = outcome.get("claim_digest")
            if outcome.get("consistent_identity") and valid_claim_digest(claim):
                live_claims.setdefault(claim, []).append(key)

        member_by_key = {m["account_key"]: dict(m) for m in members}
        replacements: dict[str, dict[str, Any]] = {}
        state_updates: dict[str, dict[str, Any]] = {}
        final_readings: dict[str, dict[str, Any]] = {}
        conflict_seen = False

        for m in targets:
            key, out = m["account_key"], raw_outcomes[m["account_key"]]
            if m.get("state") == "account_missing":
                final_readings[key] = {"status": "unknown", "error_code": "account_missing", "identity_verified": False}
                continue
            if not out.get("consistent_identity"):
                err = out.get("error_code") or "identity_unknown"
                status = "auth_required" if err == "auth_blocked" else ("timeout" if err == "timeout" else "unknown")
                state_updates[key] = {"state": "auth_blocked" if err == "auth_blocked" else "unknown", "identity_verified": False}
                final_readings[key] = {"status": status, "error_code": err, "identity_verified": False, "claim_digest": None}
                continue

            claim, my_path, reg_claim = out["claim_digest"], resolve_locator_path(m["locator"], self.home), m.get("claim_digest")
            owner_info = owner_by_claim.get(claim)
            other_owner = owner_info is not None and owner_info[0] != key and owner_info[1] != my_path
            other_live = [k for k in live_claims.get(claim, ()) if k != key and resolve_locator_path(member_by_key[k]["locator"], self.home) != my_path]
            if other_owner or other_live:
                conflict_seen = True
                state_updates[key] = {"state": "unknown", "identity_verified": False}
                final_readings[key] = {"status": "unknown", "error_code": "identity_unknown", "identity_verified": False, "claim_digest": None}
            elif reg_claim and claim == reg_claim:
                err = out.get("error_code")
                state_updates[key] = {
                    "state": "active", "identity_verified": True,
                    "org_id": out.get("org_id") if safe_label(out.get("org_id")) else m.get("org_id"),
                    "org_name": out.get("org_name") if safe_label(out.get("org_name")) else m.get("org_name"),
                    "account_fp8": out.get("account_fp8") or m["account_fp8"],
                }
                final_readings[key] = {
                    "status": "ok" if err is None else "unknown", "error_code": err,
                    "identity_verified": True, "claim_digest": claim,
                    "gauges_by_channel": out.get("gauges_by_channel") or {},
                    "updated_at": out.get("updated_at"),
                }
            else:
                replacements[key] = out

        if conflict_seen:
            self.isolation_state[plugin.provider_id] = False
        if replacements:
            return self._commit_replacements(plugin, reg_path, replacements, state_updates, final_readings)

        if state_updates:
            try:
                with edit_local_members(reg_path, home=self.home) as reg:
                    for m in reg:
                        upd = state_updates.get(m["account_key"])
                        if upd and m.get("state") != "account_missing":
                            m.update(upd)
                    members = [dict(m) for m in reg]
                updated_by_key = {m["account_key"]: m for m in members}
                targets = [updated_by_key[m["account_key"]] for m in targets]
            except ValueError:
                return [self._invalid_registry_result(cid) for cid in plugin.channel_ids]

        default_key = next((m["account_key"] for m in members if m.get("is_default")), None)
        return [
            self._channel_result(
                cid, [_account_from_reading(m, cid, final_readings[m["account_key"]]) for m in targets],
                target_key=self.account, default_key=default_key, accounts_error=None,
            )
            for cid in plugin.channel_ids
        ]

    @staticmethod
    def _find_prev_account(snapshot: SnapshotV2 | None, cid: str, key: str) -> AccountQuota | None:
        ch = next((c for c in snapshot.channels if c.id == cid), None) if snapshot else None
        return next((a for a in ch.accounts if a.account_key == key), None) if ch and ch.accounts else None

    @staticmethod
    def _invalid_registry_result(cid: str) -> ChannelResult:
        res = ChannelResult.failure(cid, "unknown", "registry_invalid")
        res.accounts, res.accounts_error = [], "registry_invalid"
        return res

    @staticmethod
    def _empty_registry_result(cid: str) -> ChannelResult:
        res = ChannelResult.failure(cid, "unknown", "account_missing")
        res.accounts, res.accounts_error = [], None
        return res
