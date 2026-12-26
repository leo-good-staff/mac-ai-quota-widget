#!/usr/bin/env python3
"""AI Quota TUI — terminal dashboard for daemon snapshots and optional AO routing."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
from copy import deepcopy
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Iterator

# Ensure `rich` is available even when invoked via system /usr/bin/python3.
try:
    import rich  # noqa: F401
except ImportError:
    if os.environ.get("AI_QUOTA_TUI_REEXEC") != "1":
        for candidate in (
            Path.home() / ".codex" / "runtimes" / "python-3.12.15" / "bin" / "python3",
            Path.home() / ".local" / "bin" / "python3",
        ):
            if candidate.exists() and os.access(candidate, os.X_OK):
                env = os.environ.copy()
                env["AI_QUOTA_TUI_REEXEC"] = "1"
                os.execve(str(candidate), [str(candidate), *sys.argv], env)
    raise

from rich import box
from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

DEFAULT_SNAPSHOT_PATH = Path.home() / ".config/ai-quota-hud/quota-snapshot.json"
DEFAULT_MANUAL_SNAPSHOT_PATH = (
    Path.home() / ".ao" / "state" / "quota-bridge" / "manual-widget-snapshot.json"
)
DEFAULT_AO_URL = "http://127.0.0.1:17786"
EPOCH_CUTOFF = 946_684_800  # 2000-01-01T00:00:00Z
STALE_AFTER_SECONDS = 15 * 60


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GaugeDatum:
    period: str
    remaining: float | None
    reset_text: str
    reset_style: str  # "normal" | "hourly" | "muted"


@dataclass(frozen=True)
class AccountReading:
    key: str
    label: str
    gauges: list[GaugeDatum]
    credits: str | None
    badge: str | None
    stale: bool
    default: bool
    identity_verified: bool = False
    claim_digest: str | None = None
    error_code: str = ""


@dataclass(frozen=True)
class ChannelQuota:
    id: str
    name: str
    gauges: list[GaugeDatum]
    credits_text: str | None = None
    is_stale: bool = False
    badge: str | None = None
    symbol: str = ""
    accounts: tuple[AccountReading, ...] = ()
    selected_key: str = ""
    account_label: str = ""
    account_mode: str = ""  # "anonymous_single" | "verified_multi" | "unverified_multi" | ""
    identity_verified: bool = False
    claim_digest: str | None = None
    quota_scope: str = "single_only"
    manage_mode: str = "local_registry"
    isolation_verified: bool = False
    supports_add_remove: bool = False
    channel_isolation_unverified: bool = False


@dataclass(frozen=True)
class WidgetSnapshot:
    generated_at: datetime | None
    channels: list[ChannelQuota]
    auto_refresh_enabled: bool | None = None


@dataclass(frozen=True)
class PreviewEntry:
    step: int
    model: str
    provider: str
    score: float | None
    quota_pct: float | None
    quota_state: str
    candidate_key: str = ""
    account: str = ""


@dataclass(frozen=True)
class PacingInfo:
    state: str
    surplus_pct: float | None = None
    days_left: float | None = None
    score_delta: float = 0.0
    boost_preview: str | None = None
    deficit_guard_disabled: bool = False
    rho: float | None = None
    mult: float | None = None
    burst_mult: float | None = None


@dataclass(frozen=True)
class CandidateEntry:
    model: str
    provider: str
    weight: float | None
    used: int
    active: int
    score: float | None
    quota_pct: float | None
    quota_state: str
    eligible: bool
    routing_effect: str
    skip_reason: str | None
    pacing: PacingInfo | None = None
    effort: str | None = None
    channel: str | None = None
    fast: bool = False
    candidate_key: str = ""
    account: str = ""


@dataclass(frozen=True)
class RoleRotationPool:
    role: str
    state: str = "ok"
    preview: list[PreviewEntry] = field(default_factory=list)
    candidates: list[CandidateEntry] = field(default_factory=list)
    omitted_count: int = 0


@dataclass(frozen=True)
class BridgeChannel:
    identity_id: str
    kind: str
    fp8: str | None
    fp_status: str
    last_change_age_s: float | None
    last_action: str | None
    last_action_state: str | None
    needs_app_refresh: bool


@dataclass(frozen=True)
class HealthStatus:
    ok: bool
    online_units: int
    total_units: int
    snapshot_age_s: float | None
    pid: int | None


@dataclass(frozen=True)
class AOSnapshot:
    online: bool
    generated_at: datetime | None = None
    next_model: str | None = None
    next_model_remaining: float | None = None
    watchdog_state: str | None = None
    codex_alignment: str | None = None
    codex_active_fp8: str | None = None
    codex_device_fp8: str | None = None
    codex_plan: str | None = None
    codex_account_count: int | None = None
    alerts: list[str] = field(default_factory=list)
    auto_refresh_enabled: bool = True
    bailian_credits: str | None = None
    preview: list[PreviewEntry] = field(default_factory=list)
    candidates: list[CandidateEntry] = field(default_factory=list)
    rotation_roles: dict[str, RoleRotationPool] = field(default_factory=dict)
    channels: list[BridgeChannel] = field(default_factory=list)
    omitted_count: int = 0
    health: HealthStatus | None = None
    kimi_monthly_reset_at: datetime | None = None
    pools_path: str = ""
    pools_revision: str = ""
    pools_source_mismatch: bool = False


# ---------------------------------------------------------------------------
# Parsing helpers (aligned with AIQuotaHUD Plan C)
# ---------------------------------------------------------------------------


def as_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if f == f and abs(f) != float("inf") else None
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return f if f == f and abs(f) != float("inf") else None
        except ValueError:
            return None
    return None


def parse_iso(val: Any) -> datetime | None:
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def valid_reset_date(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.timestamp() < EPOCH_CUTOFF:
        return None
    return dt


def clamp_remaining(used_percent: float | None) -> float | None:
    if used_percent is None:
        return None
    return max(0.0, min(100.0, 100.0 - used_percent))


def local_dt(dt: datetime) -> datetime:
    return dt.astimezone()


def header_timestamp(dt: datetime | None) -> str:
    if dt is None:
        return "--"
    return local_dt(dt).strftime("%m-%d %H:%M:%S")


def format_age(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s前"
    if s < 3600:
        return f"{s // 60}m前"
    if s < 86400:
        return f"{s // 3600}h前"
    return f"{s // 86400}d前"


def reset_label(
    period: str,
    dt: datetime | None,
    remaining: float | None,
    now: datetime | None = None,
    period_id: str | None = None,
) -> tuple[str, str]:
    now_dt = now or datetime.now(timezone.utc)
    hourly = period_id == "5h" if period_id else period.endswith("h")
    valid = valid_reset_date(dt)
    if valid is None:
        if hourly and remaining is not None and remaining >= 99.95:
            return ("满额", "muted")
        return ("—", "muted")
    if hourly and (valid - now_dt).total_seconds() < 24 * 3600:
        return (local_dt(valid).strftime("%H:%M"), "hourly")
    return (local_dt(valid).strftime("%m-%d"), "normal")


def period_label(window_minutes: float | None) -> str:
    if window_minutes is None:
        return "剩"
    if window_minutes <= 60:
        return "1h"
    if window_minutes <= 1440:
        return f"{int(window_minutes // 60)}h"
    if window_minutes <= 14400:
        return "周"
    return "月"


def format_full_credits(remaining: float, total: float) -> str:
    left_int = int(round(remaining))
    total_int = int(round(total))
    return f"余 {left_int:,} / {total_int:,} 积分"


def _credit_integer_str(raw: str) -> int | None:
    head = raw.split(".", 1)[0]
    digits = re.sub(r"\D", "", head)
    if not digits:
        return None
    return int(digits)


def parse_workbuddy_credits(desc: str | None) -> str | None:
    if not isinstance(desc, str) or "/" not in desc:
        return None
    parts = desc.split("/", 1)
    left = _credit_integer_str(parts[0])
    total = _credit_integer_str(parts[1])
    if left is None or total is None or total <= 0:
        return None
    return f"余 {left:,} / {total:,} 积分"


def _entry_dicts(root: dict[str, Any]) -> list[dict[str, Any]]:
    raw = root.get("entries")
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, dict)]
    if isinstance(raw, dict):
        out: list[dict[str, Any]] = []
        for key, val in raw.items():
            if isinstance(val, dict):
                item = dict(val)
                item.setdefault("provider", key)
                out.append(item)
        return out
    return []


def _text(raw: Any, limit: int = 48) -> str:
    return raw if (isinstance(raw, str) and len(raw) <= limit and raw.isprintable() and raw.strip() == raw) else ""


def _array(raw: Any) -> list:
    return raw if isinstance(raw, list) else []


def _gauges(raw: Any, spec: ChannelMeta | None, now: datetime) -> list[GaugeDatum]:
    # Labels on pre-declaration v2 snapshots were themselves the wire keys.
    periods = spec.periods if spec else {"月": "month", "周": "week", "日": "day", "5h": "5h"}
    gauges = {}
    for row in _array(raw):
        if not isinstance(row, dict):
            continue
        label = _text(row.get("period"), 6)
        key = periods.get(label)
        if not key or label in gauges or row.get("period_id", key) != key:
            continue
        pct, minutes = row.get("remaining_pct"), row.get("window_minutes")
        if type(pct) not in (int, float) or not 0 <= pct <= 100:
            continue
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 5256000):
            continue
        reset = parse_iso(_text(row.get("resets_at"), 64))
        text, style = reset_label(label, reset, pct, now, period_id=key)
        gauges[label] = GaugeDatum(label, pct, text, style)
    return [gauges[k] for k in periods if k in gauges] if spec else list(gauges.values())


def account_key(raw: Any) -> str:
    key = _text(raw)
    return key if _VALID_PROVIDER_ID_RE.fullmatch(key) and not re.search("[0-9a-f]{16}", key) else ""


def public_text(raw: Any) -> str:
    text = _text(raw, 96)
    return "" if re.search(r"@|[0-9a-f]{16}|external_ref|sk-|bearer |(?:token|cookie|key)[=:]", text, re.I) else text


def account_text(raw: Any) -> str:
    text = public_text(raw)
    return text if re.fullmatch(r"[\w .()·-]+", text) else ""


def account_label(row: dict, key: str) -> str:
    alias = account_text(row.get("alias") or row.get("account_alias"))
    org = account_text(row.get("org_name"))
    return " · ".join(filter(None, (alias or key, org)))


_CLAIM_DIGEST_RE = re.compile(r"^v1:[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}$")


def claim_digest(raw: Any, *, identity_verified: bool) -> str | None:
    if not identity_verified or not isinstance(raw, str):
        return None
    return raw if _CLAIM_DIGEST_RE.fullmatch(raw) else None


def view_selection_path(cid: str) -> Path:
    return daemon_config_dir() / "view-selection" / "local" / f"{cid}.json"


def _ensure_local_view_dir(path: Path) -> None:
    legacy_dir = path.parent.parent
    created_legacy = not legacy_dir.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if created_legacy:
        try:
            os.chmod(legacy_dir, 0o700)
        except OSError:
            pass
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass


def _account_mode_label(channel: ChannelQuota) -> str:
    if channel.account_mode == "anonymous_single":
        return "当前单号（匿名/未证多号）"
    if channel.account_mode == "verified_multi":
        return "逐号已证"
    if channel.account_mode == "unverified_multi":
        return "未证多号"
    return ""


def read_view(cid: str) -> str | None:
    path = view_selection_path(cid)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return ""
    if (isinstance(doc, dict) and type(doc.get("version")) is int and doc["version"] == 1
            and parse_iso(doc.get("updated_at"))):
        return account_key(doc.get("account_key"))
    return ""


def _reading(row: dict, spec: ChannelMeta | None, now: datetime, key: str = "") -> AccountReading:
    badges = {"timeout": "刷新超时", "auth_required": "需重登", "error": "同步异常",
              "network": "同步异常", "parse": "同步异常", "limits_missing": "余量未知",
              "auth_blocked": "认证异常", "signed_out": "需重登", "unauthorized": "认证异常",
              "broken": "认证异常", "account_missing": "账号缺失", "unsupported": "不支持",
              "unknown": "余量未知", "isolation_unverified": "隔离未证"}
    gauges = _gauges(row.get("gauges"), spec, now)
    credits = row.get("credits")
    text = None
    if isinstance(credits, dict):
        left, total = credits.get("remaining"), credits.get("total")
        if (type(left) in (int, float) and type(total) in (int, float)
                and 0 <= left < 2**63 and 0 < total < 2**63):
            text = format_full_credits(left, total)
    error_code = _text(row.get("error_code"))
    status = _text(row.get("status"))
    iso_unverified = error_code == "isolation_unverified" or status == "isolation_unverified"
    verified = (row.get("identity_verified") is True) and not iso_unverified
    if iso_unverified or (key and not verified):
        gauges = []
        text = None
    badge = badges.get(error_code) or badges.get(status)
    if key and not verified and not badge:
        badge = "未证"
    elif key and not gauges and not text and not badge:
        badge = "余量未知"
    digest = claim_digest(row.get("claim_digest"), identity_verified=verified)
    return AccountReading(key, account_label(row, key) if key else "", gauges, text, badge,
                          status == "stale", row.get("is_default") is True,
                          identity_verified=verified, claim_digest=digest, error_code=error_code)


def _channel_reading(
    ch: dict,
    cid: str,
    spec: ChannelMeta | None,
    now: datetime,
    owner: DaemonProviderMeta | None = None,
) -> ChannelQuota:
    name = spec.name if spec else _text(ch.get("name")) or cid
    symbol = spec.symbol if spec else ""
    cap_kwargs = (
        dict(
            quota_scope=owner.quota_scope,
            manage_mode=owner.manage_mode,
            isolation_verified=owner.isolation_verified,
            supports_add_remove=owner.supports_add_remove,
        )
        if owner is not None
        else {}
    )
    members = {}
    accounts_error = _text(ch.get("accounts_error"))
    duplicate_invalid = False
    invalid = bool(ch.get("accounts_error"))
    seen = set()
    for row in _array(ch.get("accounts")):
        key = account_key(row.get("account_key")) if isinstance(row, dict) else ""
        if not key or key in seen:
            invalid = True
            duplicate_invalid = True
            members.pop(key, None)
            continue
        seen.add(key)
        if row.get("error_code") == "account_missing" or row.get("status") == "account_missing":
            continue
        members[key] = _reading(row, spec, now, key)
    provider_iso_unverified = bool(
        owner and owner.capabilities_declared
        and owner.quota_scope == "multi_isolated" and not owner.isolation_verified
    )
    channel_iso_unverified = (accounts_error == "isolation_unverified") or provider_iso_unverified
    saved = read_view(cid)
    if invalid or saved == "":
        if accounts_error == "isolation_unverified":
            return ChannelQuota(
                cid, name, [], badge="隔离未证", symbol=symbol, accounts=tuple(members.values()),
                account_label="账号列表异常" if duplicate_invalid else "隔离未证",
                account_mode="unverified_multi",
                channel_isolation_unverified=True, **cap_kwargs,
            )
        return ChannelQuota(
            cid, name, [], badge="隔离未证" if channel_iso_unverified else None,
            symbol=symbol, accounts=tuple(members.values()),
            account_label="账号列表异常" if invalid else "选择文件损坏",
            account_mode="unverified_multi" if invalid or "accounts" in ch else "",
            channel_isolation_unverified=channel_iso_unverified, **cap_kwargs,
        )
    # An unregistered single account has neither a directory nor a top-level identity.
    identity_fields = ("account_key", "account_fp8", "org_id", "identity_verified")
    if ("accounts" not in ch and not any(k in ch for k in identity_fields)
            and "account_missing" not in (ch.get("status"), ch.get("error_code"))):
        current = _reading(ch, spec, now)
        return ChannelQuota(
            cid, name, current.gauges, current.credits, current.stale, current.badge,
            symbol, (), "", "", account_mode="anonymous_single",
            identity_verified=False, claim_digest=None,
            channel_isolation_unverified=False, **cap_kwargs,
        )
    if len(members) == 1:
        current = next(iter(members.values()))
    else:
        default = account_key(ch.get("account_key"))
        if default not in members:
            default = next((k for k, item in members.items() if item.default), "")
        current = members.get(default if saved is None else saved)
        if current is None:
            return ChannelQuota(
                cid, name, [], badge="隔离未证" if channel_iso_unverified else None,
                symbol=symbol, accounts=tuple(members.values()),
                account_label="所选账号已移除", account_mode="unverified_multi",
                channel_isolation_unverified=channel_iso_unverified, **cap_kwargs,
            )
    label = current.label if len(members) > 1 else ""
    if label and sum(item.label == label for item in members.values()) > 1:
        label = f"{current.key} · {label}"
    badge = current.badge or ("隔离未证" if channel_iso_unverified else None)
    verified = current.identity_verified and not channel_iso_unverified and badge != "隔离未证"
    gauges = [] if (channel_iso_unverified or not verified) else current.gauges
    credits = None if (channel_iso_unverified or not verified) else current.credits
    mode = "verified_multi" if verified else "unverified_multi"
    digest = current.claim_digest if verified else None
    return ChannelQuota(
        cid, name, gauges, credits, current.stale, badge,
        symbol, tuple(members.values()), current.key, label,
        account_mode=mode, identity_verified=verified, claim_digest=digest,
        channel_isolation_unverified=channel_iso_unverified, **cap_kwargs,
    )


def parse_v2(root: dict[str, Any], now: datetime) -> WidgetSnapshot:
    cards = []
    registry = parse_provider_registry(root)
    owners = {cid: p for p in (*DEFAULT_DAEMON_REGISTRY, *registry) for cid in p.channel_ids or (p.id,)}
    declared = {p.id for p in registry if p.channels}
    seen = set()
    for ch in root["channels"]:
        if not isinstance(ch, dict) or ch.get("detected") is not True:
            continue
        cid = _text(ch.get("id"))
        if not _VALID_PROVIDER_ID_RE.fullmatch(cid) or cid in seen:
            continue
        owner = owners.get(cid)
        pid = ch.get("provider", owner.id if owner else cid)
        if not isinstance(pid, str) or not _VALID_PROVIDER_ID_RE.fullmatch(pid):
            continue
        if (owner and pid not in (owner.id, *owner.aliases)) or (not owner and pid in declared):
            continue
        seen.add(cid)
        spec = owner.channels.get(cid) if owner and owner.id in declared else None
        cards.append(_channel_reading(ch, cid, spec, now, owner=owner))
    auto = root.get("auto_refresh")
    return WidgetSnapshot(parse_iso(root.get("generated_at")), cards,
                          not isinstance(auto, dict) or auto.get("enabled") is not False)


def parse_widget_snapshot(
    root: dict[str, Any],
    now: datetime | None = None,
) -> WidgetSnapshot:
    now_dt = now or datetime.now(timezone.utc)
    if root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
        return parse_v2(root, now_dt)
    generated_at = parse_iso(root.get("generatedAt"))
    by_provider: dict[str, dict[str, Any]] = {}
    for entry in _entry_dicts(root):
        prov = entry.get("provider")
        if isinstance(prov, str):
            by_provider[prov] = entry

    def is_stale(entry: dict[str, Any] | None) -> bool:
        if not entry:
            return True
        updated_at = parse_iso(entry.get("updatedAt"))
        if updated_at is None:
            return True
        return (now_dt - updated_at).total_seconds() > STALE_AFTER_SECONDS

    def find_row(entry: dict[str, Any] | None, row_id: str) -> dict[str, Any] | None:
        if not entry:
            return None
        rows = entry.get("usageRows")
        if not isinstance(rows, list):
            return None
        for r in rows:
            if isinstance(r, dict) and r.get("id") == row_id:
                return r
        return None

    def get_win(entry: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
        if not entry:
            return None
        w = entry.get(key)
        return w if isinstance(w, dict) else None

    def make_gauge(
        period: str,
        row: dict[str, Any] | None,
        fallback_win: dict[str, Any] | None,
    ) -> GaugeDatum:
        row_win = row.get("window") if isinstance(row, dict) else None
        row_reset = (
            valid_reset_date(parse_iso(row_win.get("resetsAt")))
            if isinstance(row_win, dict)
            else None
        )
        fb_reset = (
            valid_reset_date(parse_iso(fallback_win.get("resetsAt")))
            if isinstance(fallback_win, dict)
            else None
        )
        reset_dt = row_reset or fb_reset

        pct_left = as_float(row.get("percentLeft")) if isinstance(row, dict) else None
        if pct_left is not None:
            rem: float | None = max(0.0, min(100.0, pct_left))
            resolved_period = period
        else:
            rem = (
                clamp_remaining(as_float(fallback_win.get("usedPercent")))
                if isinstance(fallback_win, dict)
                else None
            )
            if isinstance(fallback_win, dict) and fallback_win.get("windowMinutes") is not None:
                resolved_period = period_label(as_float(fallback_win.get("windowMinutes")))
            else:
                resolved_period = period

        lbl, style = reset_label(resolved_period, reset_dt, rem, now=now_dt)
        return GaugeDatum(period=resolved_period, remaining=rem, reset_text=lbl, reset_style=style)

    def sort_gauges(gs: list[GaugeDatum]) -> list[GaugeDatum]:
        def rank(p: str) -> int:
            if p == "月":
                return 0
            if p == "周":
                return 1
            return 2

        return sorted(gs, key=lambda g: rank(g.period))

    channels: list[ChannelQuota] = []

    # 1. Codex — weekly
    codex = by_provider.get("codex")
    codex_win = get_win(codex, "secondary") or get_win(codex, "primary")
    channels.append(
        ChannelQuota(
            id="codex",
            name="Codex",
            gauges=[make_gauge("周", find_row(codex, "weekly"), codex_win)],
            is_stale=is_stale(codex),
        )
    )

    # 2. Gemini — weekly + 5h
    agy = by_provider.get("antigravity")
    agy_primary = get_win(agy, "primary")
    agy_secondary = get_win(agy, "secondary")
    channels.append(
        ChannelQuota(
            id="agy-gemini",
            name="Gemini",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(agy, "antigravity-quota-summary-gemini-weekly"), None),
                    make_gauge("5h", find_row(agy, "antigravity-quota-summary-gemini-5h"), agy_primary),
                ]
            ),
            is_stale=is_stale(agy),
        )
    )

    # 3. Claude — weekly + 5h
    channels.append(
        ChannelQuota(
            id="agy-claude",
            name="Claude",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(agy, "antigravity-quota-summary-3p-weekly"), agy_secondary),
                    make_gauge("5h", find_row(agy, "antigravity-quota-summary-3p-5h"), None),
                ]
            ),
            is_stale=is_stale(agy),
        )
    )

    # 4. Kimi — monthly + weekly + 5h
    kimi = by_provider.get("kimi")
    kimi_primary = get_win(kimi, "primary")
    kimi_secondary = get_win(kimi, "secondary")
    channels.append(
        ChannelQuota(
            id="kimi",
            name="Kimi",
            gauges=sort_gauges(
                [
                    make_gauge("月", find_row(kimi, "kimi-monthly"), None),
                    make_gauge("周", find_row(kimi, "primary"), kimi_primary),
                    make_gauge("5h", find_row(kimi, "secondary"), kimi_secondary),
                ]
            ),
            is_stale=is_stale(kimi),
        )
    )

    # 5. 百炼 — monthly (+ credits from bridge provider_credits.bailian)
    bailian = by_provider.get("alibabatokenplan")
    bailian_win = get_win(bailian, "primary")
    channels.append(
        ChannelQuota(
            id="alibabatokenplan",
            name="百炼",
            gauges=[make_gauge("月", find_row(bailian, "primary"), bailian_win)],
            is_stale=is_stale(bailian),
        )
    )

    # 6. MiniMax — weekly + 5h
    mm = by_provider.get("minimax")
    mm_primary = get_win(mm, "primary")
    mm_secondary = get_win(mm, "secondary")
    channels.append(
        ChannelQuota(
            id="minimax",
            name="MiniMax",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(mm, "secondary"), mm_secondary),
                    make_gauge("5h", find_row(mm, "primary"), mm_primary),
                ]
            ),
            is_stale=is_stale(mm),
        )
    )

    # 7. WorkBuddy — credit pack
    wb = by_provider.get("workbuddy")
    wb_win = get_win(wb, "primary")
    wb_reset = valid_reset_date(parse_iso(wb_win.get("resetsAt"))) if wb_win else None
    wb_credits = parse_workbuddy_credits(wb_win.get("resetDescription") if wb_win else None)
    channels.append(
        ChannelQuota(
            id="workbuddy",
            name="WorkBuddy",
            gauges=[make_gauge("月" if wb_reset else "余", find_row(wb, "primary"), wb_win)],
            credits_text=wb_credits,
            is_stale=is_stale(wb),
        )
    )

    return WidgetSnapshot(generated_at=generated_at, channels=channels)


def short_model_name(model: str | None) -> str | None:
    if not model:
        return None
    if "/" in model:
        return model.rsplit("/", 1)[-1]
    return model


def _translate_ao_state(raw: str) -> str:
    return {
        "app_unobserved": "待确认",
        "missing": "指纹缺失",
        "unreachable": "不可达",
    }.get(raw, raw)


def parse_health(root: dict[str, Any] | None) -> HealthStatus | None:
    if not isinstance(root, dict):
        return None
    units = root.get("units")
    online_units = 0
    total_units = 0
    if isinstance(units, dict):
        total_units = len(units)
        online_units = sum(1 for v in units.values() if v == "alive")
    return HealthStatus(
        ok=bool(root.get("ok", False)),
        online_units=online_units,
        total_units=total_units,
        snapshot_age_s=as_float(root.get("snapshot_age_s")),
        pid=root.get("pid") if isinstance(root.get("pid"), int) else None,
    )


def runtime_account(item: dict) -> str:
    identity = _text(item.get("candidate_key"), 512)
    if not identity:
        return ""
    key = account_key(identity.rpartition("|")[2])
    return account_label(item, key) if key else ""


def _parse_rotation_pool(role_name: str, rot_dict: dict[str, Any]) -> RoleRotationPool:
    raw_preview = rot_dict.get("preview") if isinstance(rot_dict.get("preview"), list) else []
    preview: list[PreviewEntry] = []
    for idx, item in enumerate(raw_preview, start=1):
        if not isinstance(item, dict):
            continue
        model = item.get("model")
        if not isinstance(model, str):
            continue
        preview.append(
            PreviewEntry(
                candidate_key=_text(item.get("candidate_key"), 512),
                account=runtime_account(item),
                step=int(item.get("step", idx)) if isinstance(item.get("step"), int) else idx,
                model=model,
                provider=str(item.get("provider") or ""),
                score=as_float(item.get("score")),
                quota_pct=as_float(item.get("quota_pct")),
                quota_state=str(item.get("quota_state") or "unknown"),
            )
        )

    raw_candidates = (
        rot_dict.get("candidates") if isinstance(rot_dict.get("candidates"), list) else []
    )
    candidates: list[CandidateEntry] = []
    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        model = item.get("model")
        if not isinstance(model, str):
            continue
        raw_pacing = item.get("pacing")
        pacing_info: PacingInfo | None = None
        if isinstance(raw_pacing, dict):
            raw_bp = raw_pacing.get("boost_preview")
            pacing_info = PacingInfo(
                state=str(raw_pacing.get("state") or "neutral"),
                surplus_pct=as_float(raw_pacing.get("surplus_pct")),
                days_left=as_float(raw_pacing.get("days_left")),
                score_delta=as_float(raw_pacing.get("score_delta")) or 0.0,
                boost_preview=raw_bp.strip() if isinstance(raw_bp, str) and raw_bp.strip() else None,
                deficit_guard_disabled=bool(raw_pacing.get("deficit_guard_disabled", False)),
                rho=as_float(raw_pacing.get("rho")),
                mult=as_float(raw_pacing.get("mult")),
                burst_mult=as_float(raw_pacing.get("burst_mult")),
            )
        raw_effort = item.get("effort")
        effort = raw_effort.strip() if isinstance(raw_effort, str) and raw_effort.strip() else None
        raw_channel = item.get("channel")
        channel = raw_channel.strip() if isinstance(raw_channel, str) and raw_channel.strip() else None
        candidates.append(
            CandidateEntry(
                model=model,
                candidate_key=_text(item.get("candidate_key"), 512),
                account=runtime_account(item),
                provider=str(item.get("provider") or ""),
                weight=as_float(item.get("weight")),
                used=int(item.get("used", 0)) if isinstance(item.get("used"), int) else 0,
                active=int(item.get("active", 0)) if isinstance(item.get("active"), int) else 0,
                score=as_float(item.get("score")),
                quota_pct=as_float(item.get("quota_pct")),
                quota_state=str(item.get("quota_state") or "unknown"),
                eligible=bool(item.get("eligible", False)),
                routing_effect=str(item.get("routing_effect") or "normal"),
                skip_reason=item.get("skip_reason")
                if isinstance(item.get("skip_reason"), str)
                else None,
                pacing=pacing_info,
                effort=effort,
                channel=channel,
                fast=bool(item.get("fast", False)),
            )
        )

    omitted_count = (
        rot_dict.get("omitted_count")
        if isinstance(rot_dict.get("omitted_count"), int)
        else 0
    )
    state = str(rot_dict.get("state") or "ok")
    return RoleRotationPool(
        role=str(rot_dict.get("role") or role_name),
        state=state,
        preview=preview,
        candidates=candidates,
        omitted_count=omitted_count,
    )


def parse_ao_snapshot(
    root: dict[str, Any] | None,
    health_root: dict[str, Any] | None = None,
) -> AOSnapshot:
    health = parse_health(health_root)
    if not isinstance(root, dict):
        return AOSnapshot(online=False, health=health)

    generated_at = parse_iso(root.get("generated_at"))
    rotation = root.get("rotation") if isinstance(root.get("rotation"), dict) else {}
    worker_pool = _parse_rotation_pool(str(rotation.get("role") or "worker"), rotation)
    preview = worker_pool.preview
    candidates = worker_pool.candidates

    rotation_roles: dict[str, RoleRotationPool] = {}
    raw_roles = root.get("rotation_roles")
    if isinstance(raw_roles, dict):
        for r_key, r_val in raw_roles.items():
            if isinstance(r_key, str) and isinstance(r_val, dict):
                rotation_roles[r_key] = _parse_rotation_pool(r_key, r_val)
    if "worker" not in rotation_roles and isinstance(root.get("rotation"), dict):
        rotation_roles["worker"] = worker_pool

    first_preview = preview[0] if preview else None
    next_model = short_model_name(first_preview.model) if first_preview else None
    next_remaining = first_preview.quota_pct if first_preview else None

    watchdog = root.get("watchdog") if isinstance(root.get("watchdog"), dict) else {}
    watchdog_state = (
        watchdog.get("state") if isinstance(watchdog.get("state"), str) else None
    )

    codex = root.get("codex") if isinstance(root.get("codex"), dict) else {}
    alignment = codex.get("alignment") if isinstance(codex.get("alignment"), str) else None

    alerts: list[str] = []
    if alignment and alignment != "aligned":
        alerts.append(f"Codex {alignment}")

    raw_channels = root.get("channels") if isinstance(root.get("channels"), list) else []
    channels: list[BridgeChannel] = []
    for ch in raw_channels:
        if not isinstance(ch, dict):
            continue
        ident = ch.get("identity_id")
        if not isinstance(ident, str):
            continue
        kind = str(ch.get("kind") or "")
        fp8 = ch.get("fp8") if isinstance(ch.get("fp8"), str) else None
        fp_status = str(ch.get("fp_status") or "unknown")
        last_action = ch.get("last_action") if isinstance(ch.get("last_action"), str) else None
        last_action_state = (
            ch.get("last_action_state")
            if isinstance(ch.get("last_action_state"), str)
            else None
        )
        needs_refresh = bool(ch.get("needs_app_refresh", False))
        channels.append(
            BridgeChannel(
                identity_id=ident,
                kind=kind,
                fp8=fp8,
                fp_status=fp_status,
                last_change_age_s=as_float(ch.get("last_change_age_s")),
                last_action=last_action,
                last_action_state=last_action_state,
                needs_app_refresh=needs_refresh,
            )
        )

        if last_action_state and last_action_state not in {
            "done",
            "running",
            "queued",
            "ok",
            "idle",
            "app_user_confirmed",
        }:
            alerts.append(f"{ident} {_translate_ao_state(last_action_state)}")
            continue
        if fp_status in {"missing", "unreachable"}:
            if ident == "workbuddy_billing" and fp_status == "missing":
                continue
            if kind == "monitor":
                continue
            alerts.append(f"{ident} {_translate_ao_state(fp_status)}")
            continue
        if needs_refresh and kind != "monitor":
            alerts.append(f"{ident} 待刷新")

    auto_refresh = (
        root.get("auto_refresh") if isinstance(root.get("auto_refresh"), dict) else {}
    )
    auto_refresh_enabled = (
        auto_refresh.get("enabled")
        if isinstance(auto_refresh.get("enabled"), bool)
        else True
    )

    bailian_credits: str | None = None
    provider_credits = (
        root.get("provider_credits")
        if isinstance(root.get("provider_credits"), dict)
        else {}
    )
    bailian_raw = provider_credits.get("bailian")
    if isinstance(bailian_raw, dict):
        rem = as_float(bailian_raw.get("remaining"))
        tot = as_float(bailian_raw.get("total"))
        if rem is not None and tot is not None and tot > 0:
            bailian_credits = format_full_credits(rem, tot)

    provider_resets = root.get("provider_resets")
    kimi_monthly_reset_at = None
    if isinstance(provider_resets, dict):
        kimi_monthly_reset_at = valid_reset_date(parse_iso(provider_resets.get("kimi_monthly")))

    omitted_count = worker_pool.omitted_count

    return AOSnapshot(
        online=True,
        pools_path=_text(root.get("pools_path"), 4096),
        pools_revision=_text(root.get("pools_revision"), 128),
        pools_source_mismatch=root.get("error") == "POOLS_SOURCE_MISMATCH",
        generated_at=generated_at,
        next_model=next_model,
        next_model_remaining=next_remaining,
        watchdog_state=watchdog_state,
        codex_alignment=alignment,
        codex_active_fp8=codex.get("active_fp8")
        if isinstance(codex.get("active_fp8"), str)
        else None,
        codex_device_fp8=codex.get("device_fp8")
        if isinstance(codex.get("device_fp8"), str)
        else None,
        codex_plan=codex.get("plan") if isinstance(codex.get("plan"), str) else None,
        codex_account_count=codex.get("account_count")
        if isinstance(codex.get("account_count"), int)
        else None,
        alerts=alerts,
        auto_refresh_enabled=auto_refresh_enabled,
        bailian_credits=bailian_credits,
        kimi_monthly_reset_at=kimi_monthly_reset_at,
        preview=preview,
        candidates=candidates,
        rotation_roles=rotation_roles,
        channels=channels,
        omitted_count=omitted_count,
        health=health,
    )


# ---------------------------------------------------------------------------
# Read-only loaders (proxy disabled)
# ---------------------------------------------------------------------------


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ao_endpoints(ao_url: str) -> tuple[str, str]:
    base = ao_url.strip().rstrip("/")
    for suffix in ("/v1/snapshot", "/health"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return f"{base}/v1/snapshot", f"{base}/health"


def fetch_json_no_proxy(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    req = urllib.request.Request(
        url,
        headers={"Cache-Control": "no-cache", "Accept": "application/json"},
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            raw = resp.read().decode("utf-8")
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def _read_snapshot_root(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def pick_newer_root(
    a: dict[str, Any] | None, b: dict[str, Any] | None
) -> dict[str, Any] | None:
    """双快照择新：谁 generatedAt 更新读谁；任一缺失/无合法时间戳用另一份。"""
    if a is None:
        return b
    if b is None:
        return a
    ta = parse_iso(a.get("generatedAt"))
    tb = parse_iso(b.get("generatedAt"))
    if ta is not None and tb is not None:
        return b if tb > ta else a
    if ta is None and tb is not None:
        return b
    if tb is None and ta is not None:
        return a
    return a


def load_widget_snapshot(path: Path, manual_path: Path | None = None) -> WidgetSnapshot:
    root = _read_snapshot_root(path)
    if root and root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
        return parse_widget_snapshot(root)
    if manual_path is not None:
        root = pick_newer_root(root, _read_snapshot_root(manual_path))
    return parse_widget_snapshot(root or {})


def load_all_data(
    snapshot_path: Path,
    ao_url: str,
    timeout: float = 2.0,
    manual_snapshot_path: Path | None = None,
) -> tuple[WidgetSnapshot, AOSnapshot]:
    widget = load_widget_snapshot(snapshot_path, manual_snapshot_path)
    snap_url, health_url = ao_endpoints(ao_url)
    health_raw = fetch_json_no_proxy(health_url, timeout=timeout)
    ao_raw = fetch_json_no_proxy(snap_url, timeout=timeout) if health_raw is not None else None
    ao = parse_ao_snapshot(ao_raw, health_raw)
    return widget, ao


# ---------------------------------------------------------------------------
# Rich rendering
# ---------------------------------------------------------------------------


def quota_color(remaining: float | None) -> str:
    if remaining is None:
        return "bright_black"
    if remaining >= 50.0:
        return "#33CC73"
    if remaining >= 20.0:
        return "#F2A626"
    return "#F56157"


def watchdog_style(state: str | None, online: bool) -> str:
    if not online or state is None:
        return "bright_black"
    if state == "healthy":
        return "#33CC73"
    if state in {"degraded", "warning", "busy"}:
        return "#F2A626"
    return "#F56157"


def format_percent(remaining: float | None) -> str:
    if remaining is None:
        return "  --"
    if remaining < 10.0 and abs(remaining - round(remaining)) >= 0.05:
        return f"{remaining:4.1f}%"
    return f"{int(round(remaining)):3d}%"


def make_bar(remaining: float | None, width: int = 8, force_ok: bool = False) -> Text:
    if force_ok:
        return Text("█" * width, style="#33CC73")
    if remaining is None:
        return Text("─" * width, style="bright_black")
    clamped = max(0.0, min(100.0, remaining))
    filled = int(round((clamped / 100.0) * width))
    if clamped > 0 and filled == 0:
        filled = 1
    empty = max(0, width - filled)
    t = Text()
    if filled > 0:
        t.append("█" * filled, style=quota_color(clamped))
    if empty > 0:
        t.append("░" * empty, style="grey37")
    return t


def _reset_rich_style(style: str) -> str:
    if style == "hourly":
        return "#2DD4BF"
    if style == "normal":
        return "grey70"
    return "bright_black"


def build_header_panel(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
) -> Panel:
    dot_color = watchdog_style(ao.watchdog_state, ao.online)
    ts = header_timestamp(widget.generated_at or ao.generated_at)

    left = Text()
    if ao.online:
        left.append("● ", style=dot_color)
    left.append("AI 余量", style="bold")
    left.append(f"  {ts}", style="grey74")

    mid = Text()
    enabled = widget.auto_refresh_enabled if widget.auto_refresh_enabled is not None else ao.auto_refresh_enabled
    if enabled:
        mid.append("● 自动刷新: 开启", style="#33CC73")
    else:
        mid.append("⏸ 自动刷新: 已暂停", style="bold #F2A626")

    right = Text()
    if ao.online:
        wd_label = {
            "healthy": "WD 正常",
            "degraded": "WD 降级",
            "warning": "WD 告警",
            "busy": "WD 忙碌",
        }.get(ao.watchdog_state or "", f"WD {ao.watchdog_state or '未知'}")
        right.append(wd_label, style=watchdog_style(ao.watchdog_state, True))
        if ao.health and ao.health.total_units > 0:
            u_ok = ao.health.online_units
            u_tot = ao.health.total_units
            u_style = "#33CC73" if u_ok == u_tot else "#F2A626"
            right.append(" | ", style="grey50")
            right.append(f"桥接 {u_ok}/{u_tot} 在线", style=u_style)
        else:
            right.append(" | ", style="grey50")
            right.append("桥接在线", style="#33CC73")

    if ao.alerts:
        right.append(f" | 告警: {' · '.join(ao.alerts[:2])}", style="#F2A626")

    grid = Table.grid(expand=True)
    grid.add_column(justify="left", no_wrap=True)
    grid.add_column(justify="center", no_wrap=True)
    grid.add_column(justify="right", no_wrap=True)
    grid.add_row(left, mid, right)

    return Panel(
        grid,
        box=box.ROUNDED,
        border_style="grey42",
        padding=(0, 1),
    )


def _pad_card_line(text: Text, inner_width: int, pad_side: bool) -> Text:
    if pad_side and cell_len(text.plain) <= inner_width - 2:
        out = Text(" ")
        out.append_text(text)
        return out
    return text


def _render_provider_card(
    channel: ChannelQuota,
    bar_width: int,
    cell_width: int,
    bailian_credits: str | None,
) -> Panel:
    use_panel_pad = cell_width >= 29
    inner_width = max(16, cell_width - (4 if use_panel_pad else 2))
    soft_indent = not use_panel_pad

    lines: list[Text] = []

    title_line = Text()
    title_style = "bold grey62" if channel.is_stale else "bold"
    if channel.symbol:
        title_line.append(channel.symbol + " ", style=title_style)
    title_line.append(channel.name, style=title_style)
    if channel.symbol and channel.gauges:
        lowest = min(channel.gauges, key=lambda g: g.remaining)
        title_line.append(f" · {lowest.period} {format_percent(lowest.remaining).strip()}", style=title_style)
    if channel.badge:
        title_line.append(" " + channel.badge, style="#F2A626")
    elif channel.is_stale:
        title_line.append(" (陈旧)", style="bright_black")
    lines.append(_pad_card_line(title_line, inner_width, soft_indent))

    mode_label = _account_mode_label(channel)
    if channel.account_label:
        label = Text(channel.account_label, style="cyan" if channel.selected_key else "yellow")
        show_inline_mode = bool(channel.selected_key and mode_label)
        if show_inline_mode and cell_len(channel.account_label) + 3 + cell_len(mode_label) <= inner_width:
            label.append(" · ", style="grey50")
            label.append(mode_label, style="#33CC73" if channel.account_mode == "verified_multi" else "yellow")
            lines.append(_pad_card_line(label, inner_width, soft_indent))
        else:
            label.truncate(inner_width, overflow="ellipsis")
            lines.append(_pad_card_line(label, inner_width, soft_indent))
            if show_inline_mode:
                m_line = Text(mode_label, style="#33CC73" if channel.account_mode == "verified_multi" else "yellow")
                m_line.truncate(inner_width, overflow="ellipsis")
                lines.append(_pad_card_line(m_line, inner_width, soft_indent))
    elif mode_label:
        m_style = (
            "#33CC73"
            if channel.account_mode == "verified_multi"
            else ("yellow" if channel.account_mode == "unverified_multi" else "grey62")
        )
        m_line = Text(mode_label, style=m_style)
        m_line.truncate(inner_width, overflow="ellipsis")
        lines.append(_pad_card_line(m_line, inner_width, soft_indent))

    for g in channel.gauges:
        row = Text()
        row.append(f"{g.period:<2}", style="grey74")
        row.append(" ")
        row.append_text(make_bar(g.remaining, width=bar_width))
        row.append(" ")
        pct = format_percent(g.remaining)
        pct_style = "bright_black" if g.remaining is None else "bold"
        row.append(pct, style=pct_style)
        row.append(" ")
        row.append(g.reset_text, style=_reset_rich_style(g.reset_style))
        lines.append(_pad_card_line(row, inner_width, soft_indent))

    credits = channel.credits_text
    if channel.id == "alibabatokenplan" and not credits and bailian_credits:
        credits = bailian_credits
    if credits:
        c_line = Text(credits, style="#FBBF24")
        lines.append(_pad_card_line(c_line, inner_width, soft_indent))

    while len(lines) < 4:
        lines.append(Text(""))

    border = "grey30" if channel.is_stale else "grey46"
    return Panel(
        Group(*lines),
        box=box.ROUNDED,
        border_style=border,
        padding=(0, 1) if use_panel_pad else (0, 0),
        height=len(lines) + 2,
    )


def _render_ao_card(ao: AOSnapshot, bar_width: int, cell_width: int) -> Panel:
    use_panel_pad = cell_width >= 29
    inner_width = max(16, cell_width - (4 if use_panel_pad else 2))
    soft_indent = not use_panel_pad

    model_name = ao.next_model if ao.online and ao.next_model else "--"
    header = Table.grid(expand=True, padding=(0, 1) if soft_indent else 0, pad_edge=soft_indent)
    header.add_column(justify="left", width=7, no_wrap=True)
    header.add_column(justify="right", overflow="ellipsis", no_wrap=True)
    left_hdr = Text("AO 路由", style="bold")
    right_hdr = Text(
        model_name,
        style="cyan" if ao.online and ao.next_model else "bright_black",
    )
    right_hdr.truncate(max(1, inner_width - (11 if soft_indent else 8)), overflow="ellipsis")
    header.add_row(left_hdr, right_hdr)

    force_ok = ao.online and ao.next_model_remaining is None and ao.watchdog_state == "healthy"
    rem = ao.next_model_remaining if ao.online else None
    bar_row = Text()
    bar_row.append("AO ")
    bar_row.append_text(make_bar(rem, width=bar_width, force_ok=force_ok))
    bar_row.append(" ")
    if force_ok:
        bar_row.append("  OK", style="bold #33CC73")
    else:
        bar_row.append(format_percent(rem), style="bold" if rem is not None else "bright_black")

    if not ao.online:
        status_text = Text("离线", style="bright_black")
    else:
        wd_ok = ao.watchdog_state == "healthy"
        aligned = ao.codex_alignment == "aligned"
        if wd_ok and aligned:
            status_text = Text("WD正常 · Codex对齐", style="#33CC73")
        elif wd_ok:
            align_note = ao.codex_alignment or "未知"
            status_text = Text(f"WD正常 · Codex {align_note}", style="#F2A626")
        else:
            status_text = Text(f"WD异常 ({ao.watchdog_state or '--'})", style="#F56157")

    alert_line = Text(ao.alerts[0], style="#F2A626") if ao.alerts else Text("")

    return Panel(
        Group(
            header,
            _pad_card_line(bar_row, inner_width, soft_indent),
            _pad_card_line(status_text, inner_width, soft_indent),
            _pad_card_line(alert_line, inner_width, soft_indent),
        ),
        box=box.ROUNDED,
        border_style="grey46" if ao.online else "grey30",
        padding=(0, 1) if use_panel_pad else (0, 0),
        height=6,
    )


def apply_kimi_monthly_reset(
    channel: ChannelQuota,
    reset_dt: datetime | None,
) -> ChannelQuota:
    if channel.id != "kimi":
        return channel
    valid = valid_reset_date(reset_dt)
    if valid is None:
        return channel
    mmdd = local_dt(valid).strftime("%m-%d")
    updated: list[GaugeDatum] = []
    changed = False
    for g in channel.gauges:
        if g.period == "月" and g.reset_style == "muted" and g.reset_text in (None, "—"):
            updated.append(
                GaugeDatum(
                    period=g.period,
                    remaining=g.remaining,
                    reset_text=mmdd,
                    reset_style="normal",
                )
            )
            changed = True
        else:
            updated.append(g)
    if not changed:
        return channel
    return ChannelQuota(
        id=channel.id,
        name=channel.name,
        gauges=updated,
        credits_text=channel.credits_text,
        is_stale=channel.is_stale,
    )


def build_cards_grid(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
    term_width: int,
) -> Table:
    cols = 4 if term_width >= 92 else 2
    cell_width = max(18, term_width // cols)
    bar_width = max(4, min(9, cell_width - 20))

    cards: list[Panel] = [
        _render_provider_card(
            ch if widget.auto_refresh_enabled is not None else apply_kimi_monthly_reset(ch, ao.kimi_monthly_reset_at),
            bar_width=bar_width,
            cell_width=cell_width,
            bailian_credits=ao.bailian_credits if widget.auto_refresh_enabled is None else None,
        )
        for ch in widget.channels
    ]
    if not cards:
        cards.append(Panel("未检测到已配置的 AI 工具"))
    if ao.online:
        cards.append(_render_ao_card(ao, bar_width=bar_width, cell_width=cell_width))
    cols = min(cols, len(cards))

    grid = Table.grid(expand=True)
    for _ in range(cols):
        grid.add_column(ratio=1)

    for i in range(0, len(cards), cols):
        row_cards = cards[i : i + cols]
        while len(row_cards) < cols:
            row_cards.append(Text(""))
        grid.add_row(*row_cards)
    return grid


def _translate_candidate_pacing(p: PacingInfo | None) -> tuple[str, str]:
    if p is None:
        return ("--", "bright_black")
    if p.rho is not None:
        ratio = f"ρ={p.rho:.2f}"
        if p.deficit_guard_disabled and (
            p.rho < 1.0 or p.state in {"deficit", "deficit_severe"}
        ):
            return (f"{ratio} 免保护", "bright_black")
        if p.state in {"surplus_urgent", "surplus"}:
            if p.boost_preview:
                style = "bold #2DD4BF" if p.state == "surplus_urgent" else "#2DD4BF"
                return (f"{ratio} ↑{p.boost_preview}", style)
            return (f"{ratio} 盈余", "bright_black")
        if p.state in {"deficit_severe", "deficit"}:
            style = "#F56157" if p.state == "deficit_severe" else "#F2A626"
            return (f"{ratio} ↓保护", style)
        return (f"{ratio} 均衡", "bright_black")
    pct_s = f"{int(round(p.surplus_pct)):+d}%" if p.surplus_pct is not None else ""
    if p.state in {"surplus_urgent", "surplus"}:
        if p.boost_preview:
            tag = f"↑升档({p.boost_preview})"
        elif p.state == "surplus_urgent":
            tag = "↑升档"
        else:
            tag = "↑盈余"
        style = "bold #2DD4BF" if p.state == "surplus_urgent" else "#2DD4BF"
        return (f"{pct_s} {tag}".strip(), style)
    if p.state in {"deficit_severe", "deficit"}:
        style = "#F56157" if p.state == "deficit_severe" else "#F2A626"
        return (f"{pct_s} ↓保护".strip(), style)
    if p.surplus_pct is not None:
        return ("均衡", "bright_black")
    return ("--", "bright_black")


def _translate_candidate_status(c: CandidateEntry) -> tuple[str, str]:
    if not c.eligible:
        reason = public_text(c.skip_reason) or "不可用"
        return (f"跳过:{reason}", "#F56157")
    if c.routing_effect == "unknown" or c.quota_state == "unknown":
        return ("未知", "bright_black")
    if c.quota_state == "stale":
        return ("正常(陈旧)", "#F2A626")
    return ("正常(实测)", "#33CC73")


PRIMARY_ROLES = ("worker", "planner", "reviewer")
ROLE_DISPLAY_NAMES = {
    "worker": "Worker",
    "planner": "Planner",
    "reviewer": "Reviewer",
}


def ordered_role_keys(ao: AOSnapshot) -> list[str]:
    extras = sorted(r for r in ao.rotation_roles if r not in PRIMARY_ROLES)
    return [*PRIMARY_ROLES, *extras]


def role_display_name(role: str) -> str:
    return ROLE_DISPLAY_NAMES.get(role, role.capitalize())


def cycle_role(current: str, ao: AOSnapshot, step: int) -> str:
    keys = ordered_role_keys(ao)
    if not keys:
        return "worker"
    if current not in keys:
        return keys[0]
    idx = (keys.index(current) + step) % len(keys)
    return keys[idx]


def _format_candidate_thinking(c: CandidateEntry) -> str:
    parts: list[str] = []
    if c.effort:
        parts.append(c.effort)
    if c.fast:
        parts.append("fast")
    return "·".join(parts) if parts else "—"


def _build_tab1_content(ao: AOSnapshot, selected_role: str = "worker") -> Group:
    if not ao.online:
        return Group(Text("AO 桥接离线 (http://127.0.0.1:17786 不可达)，仅显示 本地快照。", style="#F2A626"))

    role_line = Text()
    role_line.append("角色池: ", style="bold grey78")
    for idx, rkey in enumerate(ordered_role_keys(ao)):
        if idx > 0:
            role_line.append("  ", style="grey50")
        pool = ao.rotation_roles.get(rkey)
        cnt = len(pool.candidates) if pool else 0
        label = f"{role_display_name(rkey)} ({cnt})"
        if rkey == selected_role:
            role_line.append(f"[{label}]", style="bold black on cyan")
        else:
            role_line.append(label, style="grey62")
    if selected_role != "worker":
        role_line.append("   顶档池：生效配速加减权，不触发额外升档", style="grey70")

    active_pool = ao.rotation_roles.get(selected_role)
    if active_pool is None and selected_role == "worker":
        active_pool = RoleRotationPool(
            role="worker",
            preview=ao.preview,
            candidates=ao.candidates,
            omitted_count=ao.omitted_count,
        )

    cands = active_pool.candidates if active_pool else []
    labels = {c.candidate_key: c.account for c in cands if c.candidate_key and c.account}
    next_items = (active_pool.preview if active_pool else [])[:5]
    next_line = Text()
    next_line.append("Next 5: ", style="bold grey78")
    if not next_items:
        next_line.append("暂无候选预览", style="bright_black")
    else:
        for idx, p in enumerate(next_items):
            if idx > 0:
                next_line.append("  →  ", style="grey50")
            name = short_model_name(p.model) or p.model
            account = labels.get(p.candidate_key, p.account)
            if account:
                name += f" · {account}"
            pct = f"{p.quota_pct:.0f}%" if p.quota_pct is not None else "--"
            style = "bold cyan" if idx == 0 else "white"
            next_line.append(f"{p.step}. {name} ", style=style)
            next_line.append(f"({pct})", style=quota_color(p.quota_pct))

    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        pad_edge=False,
        padding=(0, 0 if labels else 1),
        header_style="bold grey74",
    )
    table.add_column("模型", overflow="ellipsis", no_wrap=True, ratio=2)
    table.add_column("渠道", overflow="ellipsis", no_wrap=True)
    table.add_column("权", justify="right", no_wrap=True)
    table.add_column("思考", justify="left", no_wrap=True)
    table.add_column("用/活", justify="right", no_wrap=True)
    table.add_column("分", justify="right", no_wrap=True)
    table.add_column("余量", justify="right", no_wrap=True)
    table.add_column("配速", justify="left", overflow="ellipsis", no_wrap=True)
    table.add_column("状态", justify="left", no_wrap=True)

    for c in cands:
        w_str = f"{c.weight:g}" if c.weight is not None else "--"
        think_str = _format_candidate_thinking(c)
        s_str = f"{c.score:g}" if c.score is not None else "--"
        q_str = f"{c.quota_pct:.1f}%" if c.quota_pct is not None else "--"
        pace_str, pace_style = _translate_candidate_pacing(c.pacing)
        status_str, status_style = _translate_candidate_status(c)
        table.add_row(
            Text(f"{c.account} · {c.model}" if c.account else c.model),
            c.provider,
            w_str,
            Text(think_str, style="#2DD4BF" if c.fast else ("white" if c.effort else "bright_black")),
            f"{c.used}/{c.active}",
            s_str,
            Text(q_str, style=quota_color(c.quota_pct)),
            Text(pace_str, style=pace_style),
            Text(status_str, style=status_style),
        )

    if not cands:
        return Group(role_line, next_line, Text("暂无候选模型数据", style="bright_black"))
    return Group(role_line, next_line, table)


def _translate_channel_status(ch: BridgeChannel) -> tuple[str, str]:
    if ch.identity_id == "workbuddy_billing" and ch.fp_status == "missing":
        return ("预期无计费凭据", "grey62")
    if ch.last_action_state and ch.last_action_state not in {
        "done",
        "running",
        "queued",
        "ok",
        "idle",
        "app_user_confirmed",
    }:
        return (_translate_ao_state(ch.last_action_state), "#F2A626")
    if ch.fp_status == "missing":
        return ("指纹缺失", "#F56157")
    if ch.fp_status == "unreachable":
        style = "grey62" if ch.kind == "monitor" else "#F56157"
        return ("不可达", style)
    if ch.needs_app_refresh:
        style = "grey62" if ch.kind == "monitor" else "#F2A626"
        return ("待刷新", style)
    return ("正常", "#33CC73")


def _build_tab2_content(ao: AOSnapshot) -> Group:
    if not ao.online:
        return Group(Text("AO 桥接离线，无法读取切号桥接与指纹状态。", style="#F2A626"))

    summary = Text()
    align_ok = ao.codex_alignment == "aligned"
    summary.append("Codex 对齐: ", style="bold grey78")
    summary.append(
        ao.codex_alignment or "未知",
        style="#33CC73" if align_ok else "#F2A626",
    )
    if ao.codex_active_fp8:
        summary.append(f"  active={ao.codex_active_fp8}", style="grey70")
    if ao.codex_device_fp8:
        summary.append(f"  device={ao.codex_device_fp8}", style="grey70")
    if ao.codex_plan:
        summary.append(f"  plan={ao.codex_plan}", style="grey70")

    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        pad_edge=False,
        header_style="bold grey74",
    )
    table.add_column("身份通道", no_wrap=True)
    table.add_column("类型", no_wrap=True)
    table.add_column("指纹状态", no_wrap=True)
    table.add_column("最近动作", overflow="ellipsis", no_wrap=True)
    table.add_column("状态", no_wrap=True)

    for ch in ao.channels:
        fp_text = Text()
        fp_style = (
            "#33CC73"
            if ch.fp_status == "ok"
            else ("grey62" if ch.kind == "monitor" or ch.identity_id == "workbuddy_billing" else "#F56157")
        )
        fp_text.append(f"{ch.fp_status} ({ch.fp8 or '—'})", style=fp_style)

        if ch.last_action:
            act_parts = [ch.last_action]
            if ch.last_action_state:
                act_parts.append(ch.last_action_state)
            act_str = " · ".join(act_parts)
            if ch.last_change_age_s is not None:
                act_str += f" ({format_age(ch.last_change_age_s)})"
        elif ch.last_change_age_s is not None:
            act_str = f"— ({format_age(ch.last_change_age_s)})"
        else:
            act_str = "—"

        st_label, st_style = _translate_channel_status(ch)
        table.add_row(
            ch.identity_id,
            ch.kind,
            fp_text,
            act_str,
            Text(st_label, style=st_style),
        )

    if not ao.channels:
        return Group(summary, Text("暂无通道指纹数据", style="bright_black"))
    return Group(summary, table)


def build_details_panel(ao: AOSnapshot, active_tab: int, selected_role: str = "worker") -> Panel:
    tabs = Text()
    role_lbl = role_display_name(selected_role)
    if active_tab == 1:
        tabs.append(f" [1. AO 轮转队列 & 候选池 · {role_lbl}] ", style="bold black on cyan")
        tabs.append("   2. 切号桥接与指纹状态 ", style="grey62")
    else:
        tabs.append(" 1. AO 轮转队列 & 候选池 ", style="grey62")
        tabs.append("   [2. 切号桥接与指纹状态] ", style="bold black on cyan")

    content = _build_tab1_content(ao, selected_role=selected_role) if active_tab == 1 else _build_tab2_content(ao)
    return Panel(
        content,
        title=tabs,
        title_align="left",
        box=box.ROUNDED,
        border_style="grey42",
        padding=(0, 1),
    )


def build_footer(status_msg: str | None = None, online: bool = True, editable: bool = False, accounts: bool = False) -> Table:
    hints = Text()
    pairs = [
        ("[r]", " 刷新快照  "),
        ("[R]", " 探测全部  "),
        ("[p]", " 暂停/开启自动刷新  "),
        ("[/]", " 切换角色池  "),
        ("[Tab]", " 切换底部详情  "),
        ("[v]", " 完整/极简  "),
        ("[s]", " 采集设置  "),
        ("[q]", " 退出"),
    ]
    if accounts:
        pairs[2] = ("[p]", " 自动刷新开关  ")
        pairs.insert(1, ("[a]", " 账号  "))
    if editable and online:
        pairs.insert(-1, ("[m]", " 模型池  "))
    for key, desc in pairs:
        if not online and key in ("[/]", "[Tab]", "[v]"):
            continue
        hints.append(key, style="bold cyan")
        hints.append(desc, style="grey74")

    grid = Table.grid(expand=True)
    grid.add_column(justify="left")
    if status_msg:
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(hints, Text(status_msg, style="bold #F2A626"))
    else:
        grid.add_row(hints)
    return grid


# ---------------------------------------------------------------------------
# Collection settings (daemon-config.json) shared with daemon and HUD
# ---------------------------------------------------------------------------

DAEMON_CONFIG_FILENAME = "daemon-config.json"
DAEMON_CONFIG_LOCK_FILENAME = "daemon-config.json.lock"
DAEMON_SNAPSHOT_FILENAME = "quota-snapshot.json"
DAEMON_SCHEMA_VERSION = 1

DAEMON_INTERVAL_RANGE = (60.0, 7200.0)
DAEMON_TIMEOUT_RANGE = (5.0, 180.0)
DAEMON_RETRY_RANGE = (0, 3)
VALID_DAEMON_LANES = frozenset({"fast", "slow"})
_VALID_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


@dataclass(frozen=True)
class ChannelMeta:
    name: str
    periods: dict[str, str]
    symbol: str


@dataclass(frozen=True)
class DaemonProviderMeta:
    id: str
    display_name: str
    default_lane: str = "fast"
    default_timeout: float = 15.0
    default_retries: int = 0
    aliases: tuple[str, ...] = ()
    channel_ids: tuple[str, ...] = ()
    channels: dict[str, ChannelMeta] = field(default_factory=dict)
    quota_scope: str = "single_only"
    manage_mode: str = "local_registry"
    isolation_verified: bool = False
    supports_add_remove: bool = False
    capabilities_declared: bool = False


SETTINGS_SAVED_HINT = "已保存 · 守护进程自动热生效（无需重启）"


class DaemonConfigError(RuntimeError):
    """Raised when daemon-config.json cannot be read as JSON or cannot be written."""


@dataclass
class DaemonSettings:
    polling_lanes: dict[str, dict] = field(default_factory=lambda: {
        "fast": dict(id="fast", name="快通道", interval_sec=300.0),
        "slow": dict(id="slow", name="慢通道", interval_sec=600.0),
    })
    baseline: DaemonSettings | None = field(default=None, compare=False, repr=False)
    timeouts: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_DAEMON_TIMEOUTS))
    retries: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_DAEMON_RETRIES))
    lanes: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_DAEMON_LANES))

    @classmethod
    def defaults_for(cls, registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None) -> "DaemonSettings":
        base = list(registry) if registry else list(DEFAULT_DAEMON_REGISTRY)
        return cls(
            timeouts={m.id: float(m.default_timeout) for m in base},
            retries={m.id: int(m.default_retries) for m in base},
            lanes={m.id: (m.default_lane if m.default_lane in VALID_DAEMON_LANES else "fast") for m in base},
        )


@dataclass(frozen=True)
class SettingsRow:
    kind: str  # "interval" | "timeout" | "retry"
    provider: str | None
    label: str
    range_text: str
    lane_id: str | None = None


def settings_rows(
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
    settings: DaemonSettings | None = None,
) -> list[SettingsRow]:
    providers = list(registry) if registry else list(DEFAULT_DAEMON_REGISTRY)
    rows = [SettingsRow("interval", None, row["name"] + "周期", "1–120 分钟", key)
            for key, row in (settings or DaemonSettings()).polling_lanes.items()]
    for meta in providers:
        rows.append(SettingsRow("timeout", meta.id, f"{meta.display_name} 超时", "5–180 秒"))
    for meta in providers:
        rows.append(SettingsRow("retry", meta.id, f"{meta.display_name} 超时重试", "0–3 次"))
    return rows


def daemon_config_dir() -> Path:
    override = os.environ.get("AI_QUOTA_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "ai-quota-hud"


def daemon_config_path() -> Path:
    return daemon_config_dir() / DAEMON_CONFIG_FILENAME


def _canonical_provider(raw: str, registry=None) -> str | None:
    key = raw.strip().casefold()
    if not _VALID_PROVIDER_ID_RE.fullmatch(key):
        return None
    providers = registry or DEFAULT_DAEMON_REGISTRY
    for provider in providers:
        if provider.id == key or key in provider.channel_ids:
            return provider.id
    matches = [p.id for p in providers if key in p.aliases]
    return matches[0] if len(matches) == 1 else key


def _channel_meta(row: dict) -> ChannelMeta | None:
    name = _text(row.get("name"))
    periods = {}
    values = _array(row.get("periods"))
    if not name or not 1 <= len(values) <= 8:
        return None
    for p in values:
        if not isinstance(p, dict):
            return None
        key, label = _text(p.get("id")), _text(p.get("label"), 6)
        if not _VALID_PROVIDER_ID_RE.fullmatch(key) or not label.isalnum() or label in periods or key in periods.values():
            return None
        periods[label] = key
    return ChannelMeta(name, periods, _text(row.get("symbol"), 1))


def parse_provider_registry(root: dict[str, Any] | None) -> list[DaemonProviderMeta]:
    if not isinstance(root, dict):
        return []
    base = {p.id: p for p in DEFAULT_DAEMON_REGISTRY}
    owners = {key: p.id for p in base.values() for key in (p.id, *p.channel_ids, *p.aliases)}
    result = []
    seen = set()
    for row in _array(root.get("provider_registry")):
        if not isinstance(row, dict):
            continue
        pid = _text(row.get("id"))
        if not _VALID_PROVIDER_ID_RE.fullmatch(pid) or pid in seen or owners.get(pid, pid) != pid:
            continue
        old = base.get(pid)
        fallback = list(old.channel_ids) if old and old.channel_ids else [pid]
        ids = tuple(dict.fromkeys(cid for cid in _array(row.get("channel_ids", fallback))[:16]
                                  if isinstance(cid, str) and _VALID_PROVIDER_ID_RE.fullmatch(cid)
                                  and owners.get(cid, pid) == pid))
        if not ids:
            continue
        seen.add(pid)
        owners.update(dict.fromkeys((pid, *ids), pid))
        aliases = _array(row.get("aliases", list(old.aliases) if old else []))
        channels = {}
        for ch in _array(row.get("channels")):
            if isinstance(ch, dict) and ch.get("id") in ids and (meta := _channel_meta(ch)):
                channels.setdefault(ch["id"], meta)
        cap_keys = ("quota_scope", "manage_mode", "isolation_verified", "supports_add_remove")
        capabilities_declared = any(k in row for k in cap_keys)
        raw_scope = row.get("quota_scope")
        quota_scope = raw_scope if raw_scope in ("single_only", "multi_isolated") else "single_only"
        raw_manage = row.get("manage_mode")
        manage_mode = "local_registry" if raw_manage in (None, "local_registry") else ""
        isolation_verified = (quota_scope == "multi_isolated") and (row.get("isolation_verified") is True)
        supports_add_remove = (quota_scope == "multi_isolated") and (row.get("supports_add_remove") is True)
        result.append(DaemonProviderMeta(
            id=pid, display_name=_text(row.get("display_name")) or (old.display_name if old else pid.title()),
            default_lane="slow" if row.get("default_lane") == "slow" else "fast",
            default_timeout=_tolerant_float(row.get("default_timeout"), DAEMON_TIMEOUT_RANGE, 15.0),
            default_retries=_tolerant_int(row.get("default_retries"), DAEMON_RETRY_RANGE, 0),
            aliases=tuple(a for a in aliases[:16] if isinstance(a, str) and _VALID_PROVIDER_ID_RE.fullmatch(a)
                          and owners.get(a, pid) == pid),
            channel_ids=ids, channels=channels,
            quota_scope=quota_scope, manage_mode=manage_mode,
            isolation_verified=isolation_verified, supports_add_remove=supports_add_remove,
            capabilities_declared=capabilities_declared,
        ))
    return result


def load_provider_registry(snapshot_path: Path | None = None) -> list[DaemonProviderMeta]:
    candidates: list[Path] = []
    if snapshot_path is not None:
        candidates.append(snapshot_path)
    candidates.append(daemon_config_dir() / DAEMON_SNAPSHOT_FILENAME)
    for path in candidates:
        root = _read_snapshot_root(path)
        parsed = parse_provider_registry(root)
        if parsed:
            return parsed
    return list(DEFAULT_DAEMON_REGISTRY)


def _tolerant_float(raw: Any, bounds: tuple[float, float], fallback: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    return float(raw) if bounds[0] <= raw <= bounds[1] else fallback


def _tolerant_int(raw: Any, bounds: tuple[int, int], fallback: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    if isinstance(raw, float) and not float(raw).is_integer():
        return fallback
    value = int(raw)
    return value if bounds[0] <= value <= bounds[1] else fallback


DEFAULT_DAEMON_REGISTRY: tuple[DaemonProviderMeta, ...] = ()


def _installed_registry() -> tuple[DaemonProviderMeta, ...]:
    path = Path(__file__).resolve().with_name("provider-registry.json")
    try:
        if path.is_file() and not path.is_symlink():
            return tuple(parse_provider_registry(json.loads(path.read_text(encoding="utf-8"))))
    except (OSError, ValueError):
        pass
    return ()


# Compatibility for the standalone script without a registry or companion files.
DEFAULT_DAEMON_REGISTRY = _installed_registry() or (
    DaemonProviderMeta("codex", "Codex"),
    DaemonProviderMeta("antigravity", "Antigravity", "slow", 45, 1, ("agy",), ("agy-gemini", "agy-claude")),
    DaemonProviderMeta("kimi", "Kimi", aliases=("kimi-code",)),
    DaemonProviderMeta("alibabatokenplan", "百炼", default_timeout=30, aliases=("bailian",)),
    DaemonProviderMeta("minimax", "MiniMax"),
    DaemonProviderMeta("workbuddy", "WorkBuddy", aliases=("codebuddy",)),
)

DAEMON_PROVIDERS = tuple((m.id, m.display_name) for m in DEFAULT_DAEMON_REGISTRY)

DEFAULT_DAEMON_TIMEOUTS: dict[str, float] = {
    m.id: m.default_timeout for m in DEFAULT_DAEMON_REGISTRY
}

DEFAULT_DAEMON_RETRIES: dict[str, int] = {
    m.id: m.default_retries for m in DEFAULT_DAEMON_REGISTRY
}

DEFAULT_DAEMON_LANES: dict[str, str] = {
    m.id: m.default_lane for m in DEFAULT_DAEMON_REGISTRY
}

def _read_daemon_document(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DaemonConfigError(f"无法读取 {path}: {exc}") from exc
    if not raw.strip():
        raise DaemonConfigError(f"{path} 为空文件，已保留原文件")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise DaemonConfigError(f"{path} 不是合法 JSON，已保留原文件") from exc
    if not isinstance(data, dict):
        raise DaemonConfigError(f"{path} 须为 JSON 对象，已保留原文件")
    return data


def load_daemon_settings(
    path: Path | None = None,
    *,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> DaemonSettings:
    """Load effective settings; missing, partial or corrupt input falls back to defaults."""
    target = path or daemon_config_path()
    try:
        doc = _read_daemon_document(target)
    except DaemonConfigError:
        doc = {}
    settings = _decode_settings(doc, registry)
    settings.baseline = deepcopy(settings)
    return settings


def _decode_settings(doc, registry):
    settings = DaemonSettings.defaults_for(registry)
    rows = {}
    for row in _array(doc.get("polling_lanes")):
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        name = row.get("name")
        if not isinstance(key, str) or not isinstance(name, str):
            continue
        key, name = key.strip().casefold(), name.strip()
        interval = _tolerant_float(row.get("interval_sec"), DAEMON_INTERVAL_RANGE, -1)
        if (_VALID_PROVIDER_ID_RE.fullmatch(key) and interval > 0
                and 1 <= len(name) <= 24 and name.isprintable()):
            rows.setdefault(key, dict(row, id=key, name=name, interval_sec=interval))
    if rows:
        settings.polling_lanes = rows
    else:
        for key, row in settings.polling_lanes.items():
            row["interval_sec"] = _tolerant_float(doc.get(key + "_interval_sec"),
                                                   DAEMON_INTERVAL_RANGE, row["interval_sec"])
    for pid, lane in settings.lanes.items():
        if lane not in settings.polling_lanes:
            settings.lanes[pid] = "fast" if "fast" in rows else next(iter(settings.polling_lanes))
    for field in ("timeouts", "retries", "lanes"):
        raw = doc.get("provider_" + field)
        values = getattr(settings, field)
        if not isinstance(raw, dict):
            continue
        for key in sorted(raw, key=lambda k: k in values):
            pid = _canonical_provider(key, registry)
            if pid not in values:
                continue
            value = raw[key]
            if field == "timeouts":
                values[pid] = _tolerant_float(value, DAEMON_TIMEOUT_RANGE, values[pid])
            elif field == "retries":
                values[pid] = _tolerant_int(value, DAEMON_RETRY_RANGE, values[pid])
            elif isinstance(value, str) and value.strip().casefold() in settings.polling_lanes:
                values[pid] = value.strip().casefold()
    return settings


@contextlib.contextmanager
def _daemon_config_lock(path: Path) -> Iterator[None]:
    """Exclusive flock on daemon-config.json.lock, shared with daemon and HUD."""
    lock_file = path.with_name(DAEMON_CONFIG_LOCK_FILENAME)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.chmod(lock_file, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fchmod(handle.fileno(), 0o600)
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_daemon_settings(
    settings: DaemonSettings,
    path: Path | None = None,
    *,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
    reset: bool = False,
) -> Path:
    """Compare with the loaded draft, then apply just those changes under the shared lock."""
    target = path or daemon_config_path()
    base = settings.baseline or DaemonSettings.defaults_for(registry)
    with _daemon_config_lock(target):
        doc = _read_daemon_document(target)
        latest = _decode_settings(doc, registry)
        merged = DaemonSettings.defaults_for(registry) if reset else latest
        if reset:
            for key, row in merged.polling_lanes.items():
                merged.polling_lanes[key] = latest.polling_lanes.get(key, {}) | row
        elif settings.polling_lanes != base.polling_lanes:
            if latest.polling_lanes != base.polling_lanes:
                raise DaemonConfigError("采集通道已变化，请重新打开设置")
            for key, row in settings.polling_lanes.items():
                interval = _tolerant_float(row["interval_sec"], DAEMON_INTERVAL_RANGE, -1)
                if interval < 0 or key not in merged.polling_lanes:
                    raise DaemonConfigError("通道或刷新周期无效")
                merged.polling_lanes[key]["interval_sec"] = interval

        for field in ("timeouts", "retries", "lanes"):
            values = getattr(merged, field)
            if not reset:
                for key, value in getattr(settings, field).items():
                    if value == getattr(base, field).get(key):
                        continue
                    if field == "timeouts":
                        value = _tolerant_float(value, DAEMON_TIMEOUT_RANGE, -1)
                        if value < 0:
                            raise DaemonConfigError("超时须为 5–180 秒")
                    elif field == "retries":
                        value = _tolerant_int(value, DAEMON_RETRY_RANGE, -1)
                        if value < 0:
                            raise DaemonConfigError("重试须为 0–3 次")
                    elif value not in merged.polling_lanes:
                        raise DaemonConfigError("目标通道不存在，请重新打开设置")
                    values[key] = value
            raw = doc.get("provider_" + field)
            offline = {k: v for k, v in raw.items()
                       if _canonical_provider(k, registry) not in values} if isinstance(raw, dict) else {}
            if reset and field == "lanes":
                offline = {k: "slow" if str(v).strip().casefold() == "slow" else "fast"
                           for k, v in offline.items()}
            doc["provider_" + field] = offline | values
        doc["version"] = DAEMON_SCHEMA_VERSION
        doc["polling_lanes"] = list(merged.polling_lanes.values())
        for key in ("fast", "slow"):
            doc.pop(key + "_interval_sec", None)
            if key in merged.polling_lanes:
                doc[key + "_interval_sec"] = merged.polling_lanes[key]["interval_sec"]
        _atomic_write_json(target, doc)
    return target


def toggle_provider_lane(settings: DaemonSettings, provider: str) -> str:
    ids = list(settings.polling_lanes)
    current = settings.lanes[provider]
    settings.lanes[provider] = ids[(ids.index(current) + 1) % len(ids)]
    return settings.lanes[provider]


def step_settings_value(settings: DaemonSettings, row: SettingsRow, direction: int) -> bool:
    """Apply one step to the selected row. Returns True when the value changed."""
    step = 1 if direction > 0 else -1
    if row.lane_id is not None:
        lane = settings.polling_lanes[row.lane_id]
        old = lane["interval_sec"]
        lane["interval_sec"] = min(120, max(1, round(old / 60) + step)) * 60
        return lane["interval_sec"] != old
    if row.provider is None:
        return False
    if row.kind == "timeout":
        current = settings.timeouts.get(row.provider, DEFAULT_DAEMON_TIMEOUTS.get(row.provider, 15.0))
        new_value = float(min(max(int(round(current)) + step * 5, 5), 180))
        changed = new_value != current
        settings.timeouts[row.provider] = new_value
        return changed
    if row.kind == "retry":
        current = settings.retries.get(row.provider, DEFAULT_DAEMON_RETRIES.get(row.provider, 0))
        new_value = int(min(max(int(current) + step, 0), 3))
        changed = new_value != current
        settings.retries[row.provider] = new_value
        return changed
    return False


def settings_row_value(settings: DaemonSettings, row: SettingsRow) -> str:
    if row.lane_id is not None:
        seconds = settings.polling_lanes[row.lane_id]["interval_sec"]
        return f"{seconds / 60:g} 分钟（{seconds:g}s）"
    if row.provider is None:
        return "-"
    if row.kind == "timeout":
        value = settings.timeouts.get(row.provider, DEFAULT_DAEMON_TIMEOUTS.get(row.provider, 15.0))
        return f"{value:g}s"
    value = settings.retries.get(row.provider, DEFAULT_DAEMON_RETRIES.get(row.provider, 0))
    return f"{int(value)} 次"


def build_settings_panel(
    settings: DaemonSettings,
    selected: int,
    error: str | None = None,
    *,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> Panel:
    providers = registry or DEFAULT_DAEMON_REGISTRY
    rows = settings_rows(providers, settings)
    lane_by_id = {m.id: settings.lanes.get(m.id, m.default_lane) for m in providers}
    table = Table(box=box.SIMPLE_HEAVY, expand=True, show_edge=False, pad_edge=False)
    table.add_column("项目", style="bold", no_wrap=True)
    table.add_column("当前值", justify="right", no_wrap=True)
    table.add_column("通道", justify="center", no_wrap=True)
    table.add_column("可调范围", justify="right", style="grey62", no_wrap=True)
    height = max(1, shutil.get_terminal_size().lines - 8)
    start = max(0, min(selected - height // 2, len(rows) - height))
    for index, row in enumerate(rows[start:start+height], start):
        style = "bold #38BDF8" if index == selected else ""
        marker = "▶ " if index == selected else "  "
        if row.lane_id is not None:
            names = [p.display_name for p in providers if lane_by_id[p.id] == row.lane_id]
            lane_cell = Text("当前: " + (" · ".join(names) or "无"), style="grey74")
        else:
            lane_id = lane_by_id[row.provider]
            lane_cell = Text(settings.polling_lanes[lane_id]["name"], style="bold cyan")
        table.add_row(
            Text(marker + row.label, style=style),
            Text(settings_row_value(settings, row), style=style),
            lane_cell,
            Text(row.range_text, style=style or "grey62"),
        )
    body: Any = table
    if error:
        body = Group(table, Text(error, style="bold #F87171"))
    return Panel(
        body,
        title="采集设置 · daemon-config.json",
        title_align="left",
        border_style="grey42",
        padding=(0, 1),
    )


def build_settings_footer(status_msg: str | None = None) -> Table:
    hints = Text()
    for key, desc in (
        ("[↑/↓]", " 选择行  "),
        ("[-/+]", " 调整当前项  "),
        ("[l/空格]", " 切换通道  "),
        ("[r]", " 恢复默认  "),
        ("[s]", " 返回主面板"),
    ):
        hints.append(key, style="bold cyan")
        hints.append(desc, style="grey74")
    grid = Table.grid(expand=True)
    grid.add_column(justify="left")
    if status_msg:
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(hints, Text(status_msg, style="bold #F2A626"))
    else:
        grid.add_row(hints)
    return grid


def build_settings_renderable(
    settings: DaemonSettings,
    selected: int,
    *,
    status_msg: str | None = None,
    error: str | None = None,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> Group:
    return Group(
        build_settings_panel(settings, selected, error=error, registry=registry),
        build_settings_footer(status_msg=status_msg),
    )


def build_renderable(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
    *,
    compact: bool = False,
    active_tab: int = 1,
    selected_role: str = "worker",
    status_msg: str | None = None,
    term_width: int = 108,
    editable: bool = False,
) -> Group:
    items: list[Any] = [
        build_header_panel(widget, ao),
        build_cards_grid(widget, ao, term_width=term_width),
    ]
    if not compact and ao.online:
        items.append(build_details_panel(ao, active_tab=active_tab, selected_role=selected_role))
    items.append(build_footer(status_msg=status_msg, online=ao.online, editable=editable,
                              accounts=any(ch.account_label for ch in widget.channels)))
    return Group(*items)


# ---------------------------------------------------------------------------
# Interactive controller & background workers
# ---------------------------------------------------------------------------


def _clean_subprocess_env() -> dict[str, str]:
    home = str(Path.home())
    env = os.environ.copy()
    env["HOME"] = home
    local_bin = str(Path.home() / ".local" / "bin")
    path_parts = [local_bin, "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    existing = env.get("PATH", "")
    if existing:
        path_parts.append(existing)
    env["PATH"] = ":".join(dict.fromkeys(path_parts))
    env.setdefault("LANG", "en_US.UTF-8")
    return env


def _resolve_tool(name: str) -> str | None:
    candidate = Path.home() / ".local" / "bin" / name
    if candidate.exists() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which(name)


def parse_stream_event(line: str) -> dict[str, Any] | None:
    """解析一行 `ao-quota-bridge refresh-now --stream` NDJSON；非事件行返回 None。"""
    text = (line or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("event"), str):
        return None
    return obj


def stream_progress_text(done: Any, total: Any) -> str:
    """状态栏进度文字：「刷新中 3/6…」；total 未知时「刷新中…」。"""
    try:
        total_i = int(total)
        done_i = int(done)
    except (TypeError, ValueError):
        return "刷新中…"
    if total_i <= 0:
        return "刷新中…"
    return f"刷新中 {done_i}/{total_i}…"


def read_key(fd: int, timeout: float) -> str | None:
    readable, _, _ = select.select([fd], [], [], max(0.0, timeout))
    if not readable:
        return None
    ch = os.read(fd, 1)
    if not ch:
        return None
    if ch == b"\x03":
        return "CTRL_C"
    if ch == b"\t":
        return "TAB"
    if ch == b"\x1b":
        # Check if this is an escape sequence (e.g. Shift-Tab \x1b[Z or arrows)
        more, _, _ = select.select([fd], [], [], 0.02)
        if not more:
            return "ESC"
        seq = os.read(fd, 16)
        if seq == b"[Z":
            return "TAB"
        if seq in (b"[A", b"OA"):
            return "UP"
        if seq in (b"[B", b"OB"):
            return "DOWN"
        return None
    try:
        return ch.decode("utf-8")
    except UnicodeDecodeError:
        return None


# Optional loopback plugin. The service owns every model and effort choice.
def load_pools(ao_url: str) -> dict | None:
    snapshot, _ = ao_endpoints(ao_url)
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):\d+/v1/snapshot", snapshot):
        return None
    data = fetch_json_no_proxy(snapshot.removesuffix("snapshot") + "pools", timeout=1.5)
    if (data and data.get("ok") is True and isinstance(data.get("roles"), dict)
            and isinstance(data.get("channels"), list) and isinstance(data.get("model_capabilities"), dict)):
        return data
    return None


def save_pool(ao_url: str, change: dict) -> tuple[dict | None, str]:
    endpoint = ao_endpoints(ao_url)[0].removesuffix("snapshot") + "pools/update"
    request = urllib.request.Request(endpoint, data=json.dumps(change).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        try:
            with _NO_PROXY_OPENER.open(request, timeout=10) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 400:
                with exc:
                    return None, public_text(json.load(exc).get("error")) or "提交失败"
            raise
        if result.get("ok") and isinstance(result.get("pools"), dict):
            return result["pools"], "已保存"
    except (OSError, ValueError, AttributeError):
        pass
    return None, "未确认保存结果，请刷新后检查"


def binding_error(member: dict) -> str:
    if member.get("quota_scope") == "single_only":
        return "单账号来源不支持固定账号"
    if member.get("exec_scope") not in ("native_selectable", "isolated_exec"):
        return "仅查看，不能固定账号执行"
    if member.get("runtime_lock_basis") != "platform_native_lock" or member.get("runtime_lock_verified") is not True:
        return "尚未验证运行期全程锁定，不能固定账号"
    if member.get("exec_verified") is not True:
        return "账号执行能力未验证"
    if member.get("auth_state") in ("signed_out", "broken", "unauthorized", "auth_blocked", "account_missing"):
        return "账号缺失或认证异常"
    return ""


class PoolPanel:
    roles = ("worker", "planner", "reviewer")

    def __init__(self, data: dict):
        self.data = data
        self.role = self.roles[0]
        self.index = 0
        self.message = ""
        self.confirm_delete = False

    @property
    def rows(self) -> list[dict]:
        return self.data["roles"].get(self.role, [])

    @staticmethod
    def cycle(items, current):
        return items[(items.index(current) + 1) % len(items)] if current in items else items[0]

    def members(self, channel: str) -> dict[str, dict]:
        directory = self.data.get("channel_accounts")
        rows = _array(directory.get(channel)) if isinstance(directory, dict) else []
        return {key: row for row in rows if isinstance(row, dict)
                and (key := account_key(row.get("account_key"))) and key != "default"}

    def account_display(self, row: dict) -> tuple[str, str]:
        channel = row["channel"]
        members = self.members(channel)
        raw = row.get("account") or "default"
        automatic = raw == "default"
        key = account_key(row.get("resolved_account") if automatic else raw)
        if automatic and not key:
            key = next((k for k, m in members.items() if m.get("is_default") is True), "")
        member = members.get(key, {})
        label = account_label(member or row, key) if key else ""
        if label and any(k != key and account_label(m, k) == label for k, m in members.items()):
            label = f"{key} · {label}"
        if automatic:
            label = "自动" + ("→" + label if label else "")
        cap = self.data["model_capabilities"].get(channel, {}).get(row["model"], {})
        provider = _text(cap.get("quota_provider"))
        buckets = member.get("buckets")
        bucket = buckets.get(provider) if provider and isinstance(buckets, dict) else None
        pct = bucket.get("remaining_pct") if isinstance(bucket, dict) else None
        quota = format_percent(pct).strip() if type(pct) in (float, int) and 0 <= pct <= 100 else "未知"
        return label or "账号缺失", quota

    def next_account(self, row: dict, copy: bool) -> str | None:
        if "channel_accounts" not in self.data:
            self.message = "当前桥接版本不支持账号选择"
            return None
        members = self.members(row["channel"])
        current = row.get("account") or "default"
        choices = ["default", *(k for k, member in members.items() if not binding_error(member))]
        if len(choices) == 1 and (current == "default" or copy):
            self.message = next((binding_error(m) for m in members.values()), "没有可执行账号")
            return None
        occupied = {r.get("account") or "default" for r in self.rows
                    if r["enabled"] and row["enabled"] and r["channel"] == row["channel"]
                    and r["model"] == row["model"]}
        if copy:
            occupied.update(("default", row.get("resolved_account")))
        start = choices.index(current) + 1 if current in choices else 0
        for key in choices[start:] + choices[:start]:
            if key != current and key not in occupied:
                return key
        self.message = "没有其他可用账号，不能重复启用相同配置"
        return None

    def source_matches(self, ao: AOSnapshot) -> bool:
        if not ao.online or ao.pools_source_mismatch:
            return False
        if ao.pools_path:
            return ao.pools_path == self.data.get("pools_path")
        # Only legacy single-account bridges omit source metadata on both endpoints.
        return not ao.pools_revision and "pools_path" not in self.data and "channel_accounts" not in self.data

    def handle(self, key: str, url: str) -> bool:
        confirm, self.confirm_delete = self.confirm_delete, False
        self.message = ""
        if key in ("[", "]"):
            step = 1 if key == "]" else -1
            self.role = self.roles[(self.roles.index(self.role) + step) % len(self.roles)]
            self.index = 0
            return True
        if not self.rows:
            return True
        if key in ("UP", "k", "DOWN", "j"):
            self.index = (self.index + (1 if key in ("DOWN", "j") else -1)) % len(self.rows)
            return True
        row = self.rows[self.index]
        change = dict(role=self.role, action="update", index=row["index"], revision=self.data.get("revision"))
        if key in ("a", "A"):
            account = self.next_account(row, copy=key == "A")
            if not account:
                return True
            change["account"] = account
            if key == "A":
                del change["index"]
                change.update(action="add", **{field: row.get(field) for field in
                              ("channel", "model", "weight", "enabled", "effort", "fast")})
        elif key == "d":
            if not confirm:
                self.confirm_delete = True
                self.message = "再按 d 删除当前行，其他键取消"
                return True
            change["action"] = "delete"
        elif key == "e":
            efforts = row["allowed_efforts"]
            if row["effort_mode"] == "none" or not efforts:
                self.message = row["effort_hint"]
                return True
            change["effort"] = self.cycle(efforts, row.get("effort"))
        elif key == " ":
            change["enabled"] = not row["enabled"]
        elif key in ("-", "+"):
            change["weight"] = min(10, max(0.5, row["weight"] + (0.5 if key == "+" else -0.5)))
            if change["weight"] == row["weight"]:
                self.message = "已到权重边界"
                return True
        elif key == "f":
            if not row["supports_fast"]:
                self.message = row.get("effort_hint") or "该模型不支持 Fast"
                return True
            change["fast"] = not row["fast"]
        elif key in ("c", "n"):
            channels = {item["channel"]: item["models"] for item in self.data["channels"] if item["models"]}
            channel = row["channel"]
            if key == "c" and channels:
                channel = self.cycle(list(channels), channel)
            models = channels.get(channel, [])
            if not models or (key == "c" and channel == row["channel"]) or (key == "n" and len(models) == 1):
                self.message = "暂无其他可选项"
                return True
            model = models[0] if key == "c" else self.cycle(models, row["model"])
            cap = self.data["model_capabilities"][channel][model]
            options = cap["allowed_efforts"]
            change.update(channel=channel, model=model, fast=False)
            if options and cap["effort_mode"] != "none":
                change["effort"] = row.get("effort") if row.get("effort") in options else options[0]
        else:
            return True
        if not change["revision"]:
            self.message = "缺少模型池版本，请重新打开"
            return True
        account = change.get("account", row.get("account")) or "default"
        if account != "default" and change["action"] != "delete" and change.get("enabled") is not False:
            if change.get("channel", row["channel"]) != row["channel"]:
                self.message = "固定账号不可跨来源，请先切回自动"
                return True
            member = self.members(row["channel"]).get(account_key(account))
            self.message = binding_error(member) if member else "固定账号已不可用"
            if self.message:
                return True
        old_path = self.data.get("pools_path")
        latest = load_pools(url)
        preview = parse_ao_snapshot(fetch_json_no_proxy(ao_endpoints(url)[0]))
        if (not latest or not self.source_matches(preview) or latest.get("pools_path") != old_path
                or (not old_path and "channel_accounts" in latest)):
            self.message = "预览和编辑配置来源不一致，无法保存"
            return False
        if latest.get("revision") != change["revision"] or (
            preview.pools_revision and preview.pools_revision != change["revision"]
        ):
            self.message = "模型池版本已变更，请刷新后重试"
            return False
        if old_path:
            change["pools_path"] = old_path
        data, self.message = save_pool(url, change)
        self.data = data or load_pools(url)
        if self.data and old_path and self.data.get("pools_path") != old_path:
            self.message = "模型池配置来源不一致，无法确认保存"
            return False
        if data and "account" in change:
            index = len(self.rows) - 1 if change["action"] == "add" else row["index"]
            saved = next((r for r in self.rows if r["index"] == index), None)
            if (not saved or (saved.get("account") or "default") != account
                    or saved["model"] != row["model"] or saved["channel"] != row["channel"]):
                self.message = "账号回读不一致，无法确认保存"
            elif change["action"] == "add":
                self.index = len(self.rows) - 1
        if not self.data:
            return False
        self.index = min(self.index, max(0, len(self.rows) - 1))
        return True

    def render(self) -> Group:
        table = Table.grid(expand=True, padding=(0, 1))
        show_accounts = bool(self.data.get("channel_accounts")) or any(r.get("account") for r in self.rows)
        names = ["状态", "来源", "模型", *(["账号", "余量"] if show_accounts else []), "强度", "权重", "Fast"]
        for name in names:
            table.add_column(ratio={"模型": 4, "账号": 5, "来源": 3}.get(name),
                             no_wrap=True, overflow="ellipsis")
        table.add_row(*names, style="bold cyan")
        height = max(1, shutil.get_terminal_size().lines - 9)
        start = max(0, self.index - height + 1)
        for i, row in enumerate(self.rows[start:start + height], start):
            style = "reverse" if i == self.index else ("" if row["enabled"] else "dim")
            table.add_row(("› " if i == self.index else "  ") + ("启用" if row["enabled"] else "停用"),
                          Text(row["channel"]), Text(row["model"]),
                          *(map(Text, self.account_display(row)) if show_accounts else ()),
                          Text(row.get("effort") or "—"),
                          f'{row["weight"]:g}', ("开" if row["fast"] else "关") if row["supports_fast"] else "—",
                          style=style)
        return Group(
            Panel(table, title=f"模型池配置 · {self.role.title()} · {len(self.rows)}", border_style="cyan"),
            Text(self.message or ("即时保存" if self.rows else "暂无候选"), style="yellow"),
            Text("[ / ] 角色   ↑↓ 或 j/k 选择   空格 启停   -/+ 权重   e 思考强度"),
            Text("c 来源   n 模型   f Fast   d 删除   m / Esc / q 返回"),
            *([Text("a 切换账号   A 复制为异号行", style="cyan")] if show_accounts else []),
        )


class AccountPanel:
    def __init__(self, channel: ChannelQuota):
        self.channel_id = channel.id
        self.key = channel.selected_key
        self.message = ""

    def render(self, widget: WidgetSnapshot, status: str | None) -> Group:
        ch = next((c for c in widget.channels if c.id == self.channel_id), None)
        if ch is None:
            return Group(Text("渠道已移除 · Esc 返回", style="yellow"))
        table = Table.grid(expand=True, padding=(0, 1))
        for ratio in (3, 2, 3):
            table.add_column(ratio=ratio, no_wrap=True, overflow="ellipsis")
        table.add_row("账号 / 组织", "标识", "余量", style="bold cyan")
        rows = ch.accounts
        index = next((i for i, r in enumerate(rows) if r.key == self.key), -1)
        position = f"{index + 1}/{len(rows)}" if index >= 0 else f"{len(rows)} 项"
        height = max(1, shutil.get_terminal_size().lines - 8)
        start = max(0, index - height + 1)
        for row in rows[start:start + height]:
            prefix = "● " if row.key == ch.selected_key else "  "
            row_iso_blocked = (
                ch.channel_isolation_unverified
                or row.badge == "隔离未证"
                or row.error_code == "isolation_unverified"
            )
            row_blocked = row_iso_blocked or not row.identity_verified
            quota = [] if row_blocked else [f"{g.period} {format_percent(g.remaining).strip()}" for g in row.gauges]
            credits = None if row_blocked else row.credits
            row_state = row.badge or (
                "隔离未证" if row_iso_blocked else ("逐号已证" if row.identity_verified else "未证")
            )
            info = [row_state, "陈旧" if row.stale else "", *quota, credits]
            table.add_row(Text(prefix + row.label), Text(row.key), Text("  ".join(filter(None, info))),
                          style="reverse" if row.key == self.key else "")
        mode_label = _account_mode_label(ch)
        title_parts = [f"账号 · {ch.name} · {ch.id}", *([mode_label] if mode_label else []), "本地视图", position]
        return Group(
            Panel(table, title=Text(" · ".join(title_parts)), border_style="cyan"),
            Text(self.message or status or f"当前查看  {ch.account_label or ch.selected_key}", style="yellow"),
            Text("[ / ] 渠道   ↑↓ 或 j/k 选择   Enter 切看   r 更新此账号   Esc 返回"),
        )


class TUIController:
    def __init__(
        self,
        snapshot_path: Path,
        ao_url: str,
        interval: float,
        compact: bool,
        manual_snapshot_path: Path | None = None,
    ) -> None:
        self.snapshot_path = snapshot_path
        self.manual_snapshot_path = manual_snapshot_path
        self.ao_url = ao_url
        self.interval = max(0.5, interval)
        self.compact = compact
        self.active_tab = 1
        self.selected_role = "worker"

        self.lock = threading.Lock()
        self.wake_event = threading.Event()
        self.stop_event = threading.Event()

        self.widget, self.ao = load_all_data(snapshot_path, ao_url, manual_snapshot_path=manual_snapshot_path)
        self.auto_refresh_enabled = (self.widget.auto_refresh_enabled if self.widget.auto_refresh_enabled is not None
                                     else self.ao.auto_refresh_enabled)
        self.probing = False
        self.probe_progress: str | None = None
        self.toggling = False
        self.status_msg: str | None = None
        self.status_expires_at: float = 0.0

        self.pools = load_pools(ao_url) if self.ao.online else None
        self.pool_panel: PoolPanel | None = None
        self.account_panel: AccountPanel | None = None
        self.settings_open = False
        self.settings_row = 0
        self.settings_status: str | None = None
        self.settings_error: str | None = None
        self.settings_providers: list[DaemonProviderMeta] = load_provider_registry(snapshot_path)
        self.settings = load_daemon_settings(registry=self.settings_providers)

    def set_status(self, msg: str | None, ttl: float | None = 3.0) -> None:
        with self.lock:
            self.status_msg = msg
            self.status_expires_at = (time.monotonic() + ttl) if (msg and ttl) else 0.0
        self.wake_event.set()

    def set_probe_progress(self, text: str | None) -> None:
        with self.lock:
            self.probe_progress = text
        self.wake_event.set()

    def current_status(self) -> str | None:
        with self.lock:
            if self.probing:
                return self.probe_progress or "探测中..."
            if self.toggling:
                return "切换自动刷新中..."
            if self.status_msg and self.status_expires_at and time.monotonic() > self.status_expires_at:
                self.status_msg = None
                self.status_expires_at = 0.0
            return self.status_msg

    def refresh_data(self) -> None:
        w, a = load_all_data(self.snapshot_path, self.ao_url, manual_snapshot_path=self.manual_snapshot_path)
        pools = load_pools(self.ao_url) if a.online else None
        with self.lock:
            self.pools = pools
            if pools is None:
                self.pool_panel = None
            self.widget = w
            self.ao = a
            if w.auto_refresh_enabled is not None and not self.toggling:
                self.auto_refresh_enabled = w.auto_refresh_enabled
            elif a.online and not self.toggling:
                self.auto_refresh_enabled = a.auto_refresh_enabled
        self.wake_event.set()

    def _run_refresh_now_stream(self, bridge: str) -> tuple[bool, str]:
        """调用 refresh-now --stream，逐行读 NDJSON；每完成一家立即刷新画面。"""
        proc = subprocess.Popen(
            [str(bridge), "refresh-now", "--stream"],
            env=_clean_subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        watchdog = threading.Timer(60.0, proc.kill)
        watchdog.daemon = True
        watchdog.start()
        ok = False
        detail = ""
        done_seen = False
        total = completed = 0
        try:
            stream = proc.stdout
            if stream is not None:
                for line in stream:
                    event = parse_stream_event(line)
                    if not event:
                        continue
                    kind = event.get("event")
                    if kind == "start":
                        total = len(event.get("providers") or [])
                        self.set_probe_progress(
                            stream_progress_text(event.get("done", 0), event.get("total", total))
                        )
                    elif kind == "provider":
                        completed += 1
                        self.set_probe_progress(
                            stream_progress_text(event.get("done", completed), event.get("total", total))
                        )
                        self.refresh_data()
                    elif kind == "ao_pool_fast":
                        self.refresh_data()
                    elif kind == "done":
                        done_seen = True
                        ok = bool(event.get("ok", "channels" in event))
                        if event.get("busy"):
                            detail = "刷新进行中"
            proc.wait(timeout=5)
            if not done_seen:
                ok = proc.returncode == 0
                detail = "refresh-now 超时" if proc.returncode == -9 else f"refresh-now 退出码 {proc.returncode}"
        except OSError as exc:
            detail = f"refresh-now 失败: {exc.strerror or 'error'}"
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()
        return ok, detail

    def refresh_account(self, cid: str, key: str) -> None:
        with self.lock:
            if self.probing:
                return
            self.probing = True
            self.probe_progress = f"更新中 · {cid} · {key}"

        def worker() -> None:
            message = "账号更新失败"
            try:
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                result = subprocess.run(
                    [str(daemon), "refresh-now", "--provider", cid, "--account", key, "--json"],
                    env=_clean_subprocess_env(), stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=90, check=True,
                )
                root = json.loads(result.stdout)
                if isinstance(root, dict) and root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
                    widget = parse_widget_snapshot(root)
                    channel = next((ch for ch in widget.channels if ch.id == cid), None)
                    if channel:
                        with self.lock:
                            self.widget = widget
                        target = next((row for row in channel.accounts if row.key == key), None)
                        if target:
                            message = f"{cid} · {key} · {target.badge or '已更新'}"
                        elif not channel.selected_key and channel.account_label:
                            message = channel.account_label
                        else:
                            message = "更新失败，未返回所选账号"
            except subprocess.TimeoutExpired:
                message = "账号更新超时"
            except (OSError, subprocess.CalledProcessError, ValueError):
                pass
            finally:
                self.set_status(message)
                with self.lock:
                    self.probing = False
                    self.probe_progress = None
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def trigger_probe_all(self) -> None:
        with self.lock:
            if self.probing:
                return
            self.probing = True
            self.probe_progress = None
        self.wake_event.set()

        def worker() -> None:
            try:
                ok = False
                detail = ""
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                use_daemon = os.access(daemon, os.X_OK)
                tool_path = daemon if use_daemon else daemon.with_name("ao-quota-bridge")
                if os.access(tool_path, os.X_OK):
                    ok, detail = self._run_refresh_now_stream(str(tool_path))
                if not ok and not use_daemon:
                    tool = _resolve_tool("ao-pool")
                    if not tool:
                        self.set_status(detail or "未找到 ao-pool", ttl=4.0)
                        return
                    res = subprocess.run(
                        [tool, "quota", "--refresh"],
                        env=_clean_subprocess_env(),
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )
                    ok = res.returncode == 0
                    detail = f"探测退出码 {res.returncode}"
                self.refresh_data()
                if ok:
                    self.set_status("全渠道探测完成", ttl=3.0)
                else:
                    self.set_status(detail, ttl=4.0)
            except subprocess.TimeoutExpired:
                self.set_status("探测超时", ttl=4.0)
            except OSError as exc:
                self.set_status(f"探测失败: {exc.strerror or 'error'}", ttl=4.0)
            finally:
                with self.lock:
                    self.probing = False
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def trigger_toggle_auto_refresh(self) -> None:
        with self.lock:
            if self.toggling:
                return
            self.toggling = True
            target_enabled = not self.auto_refresh_enabled
        self.wake_event.set()

        def worker() -> None:
            try:
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                bridge = daemon if os.access(daemon, os.X_OK) else daemon.with_name("ao-quota-bridge")
                if not bridge.exists():
                    self.set_status("未找到 ao-quota-bridge", ttl=4.0)
                    return
                mode = "on" if target_enabled else "off"
                res = subprocess.run(
                    [str(bridge), "auto-refresh", mode],
                    env=_clean_subprocess_env(),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if res.returncode == 0:
                    with self.lock:
                        self.auto_refresh_enabled = target_enabled
                    self.refresh_data()
                    self.set_status(
                        "已开启自动刷新" if target_enabled else "已暂停自动刷新",
                        ttl=3.0,
                    )
                else:
                    self.refresh_data()
                    self.set_status(f"切换失败 ({res.returncode})", ttl=4.0)
            except subprocess.TimeoutExpired:
                self.set_status("切换超时", ttl=4.0)
            except OSError as exc:
                self.set_status(f"切换失败: {exc.strerror or 'error'}", ttl=4.0)
            finally:
                with self.lock:
                    self.toggling = False
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def handle_account_key(self, panel: AccountPanel, key: str) -> bool:
        if key == "CTRL_C":
            return False
        channels = [ch for ch in self.widget.channels if ch.account_label]
        if key in ("a", "ESC", "q") or not channels:
            self.account_panel = None
            return True
        panel.message = ""
        i = next((i for i, ch in enumerate(channels) if ch.id == panel.channel_id), -1)
        if key in ("[", "]"):
            ch = channels[(i + (1 if key == "]" else -1)) % len(channels)]
            self.account_panel = AccountPanel(ch)
            return True
        if i < 0:
            return True
        ch = channels[i]
        keys = [row.key for row in ch.accounts]
        if keys and key in ("UP", "k", "DOWN", "j"):
            step = 1 if key in ("DOWN", "j") else -1
            pos = keys.index(panel.key) if panel.key in keys else (-1 if step == 1 else 0)
            panel.key = keys[(pos + step) % len(keys)]
        elif panel.key not in keys:
            panel.message = "请重新选择账号"
        elif key == "r":
            self.refresh_account(ch.id, panel.key)
        elif key in ("\r", "\n", "ENTER"):
            try:
                target = view_selection_path(ch.id)
                _ensure_local_view_dir(target)
                _atomic_write_json(target,
                                   dict(version=1, account_key=panel.key,
                                        updated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
            except OSError:
                panel.message = "无法保存查看选择"
                return True
            self.account_panel = None
            self.widget = load_widget_snapshot(self.snapshot_path, self.manual_snapshot_path)
        return True

    def handle_key(self, key: str) -> bool:
        """Handles one keypress. Returns False when the TUI should exit."""
        if self.settings_open:
            return self._handle_settings_key(key)
        panel = self.pool_panel
        if panel is not None:
            if key == "CTRL_C":
                return False
            if key in ("m", "ESC", "q"):
                self.pool_panel = None
                self.refresh_data()
            elif not panel.source_matches(self.ao):
                self.pool_panel = None
                self.set_status("预览和编辑配置来源不一致，无法编辑")
            elif not panel.handle(key, self.ao_url):
                self.pool_panel = None
                self.pools = None
                self.set_status(panel.message)
            return True
        if self.account_panel is not None:
            return self.handle_account_key(self.account_panel, key)
        if key == "a":
            channel = next((ch for ch in self.widget.channels if ch.account_label), None)
            if channel:
                self.account_panel = AccountPanel(channel)
            return True
        if key == "m" and self.pools:
            panel = PoolPanel(self.pools)
            if not panel.source_matches(self.ao):
                self.set_status("预览和编辑配置来源不一致，无法编辑")
                return True
            self.pool_panel = panel
            if self.ao.pools_revision and self.ao.pools_revision != self.pools.get("revision"):
                self.pool_panel.message = "路由预览版本与当前配置不同，请刷新核对"
            return True
        if key == "s":
            self.open_settings()
            return True
        if key in {"q", "ESC", "CTRL_C"}:
            return False
        if key == "v":
            with self.lock:
                self.compact = not self.compact
            self.wake_event.set()
        elif key == "TAB":
            with self.lock:
                self.active_tab = 2 if self.active_tab == 1 else 1
            self.wake_event.set()
        elif key == "1":
            with self.lock:
                self.active_tab = 1
                self.compact = False
            self.wake_event.set()
        elif key == "2":
            with self.lock:
                self.active_tab = 2
                self.compact = False
            self.wake_event.set()
        elif key in {"[", "]"}:
            step = -1 if key == "[" else 1
            with self.lock:
                self.selected_role = cycle_role(self.selected_role, self.ao, step)
                self.active_tab = 1
                self.compact = False
            self.wake_event.set()
        elif key == "r":
            self.set_status("刷新中...", ttl=1.5)
            threading.Thread(target=self._manual_refresh_worker, daemon=True).start()
        elif key == "R":
            self.trigger_probe_all()
        elif key == "p":
            self.trigger_toggle_auto_refresh()
        return True

    def _manual_refresh_worker(self) -> None:
        self.refresh_data()
        self.set_status("已刷新", ttl=2.0)

    # -- collection settings -------------------------------------------------

    def open_settings(self) -> None:
        with self.lock:
            registry = load_provider_registry(self.snapshot_path)
            loaded = load_daemon_settings(registry=registry)
            self.settings_providers = registry
            self.settings = loaded
            self.settings_row = 0
            self.settings_status = None
            self.settings_error = None
            self.settings_open = True
        self.wake_event.set()

    def close_settings(self) -> None:
        with self.lock:
            self.settings_open = False
            self.settings_status = None
        self.wake_event.set()

    def _persist_settings(self, settings: DaemonSettings, hint: str, *, reset=False) -> None:
        try:
            save_daemon_settings(settings, registry=self.settings_providers, reset=reset)
            settings = load_daemon_settings(registry=self.settings_providers)
        except (DaemonConfigError, OSError) as exc:
            with self.lock:
                self.settings_error = str(exc)
                self.settings_status = None
            self.wake_event.set()
            return
        with self.lock:
            self.settings = settings
            self.settings_row = min(self.settings_row, len(settings_rows(self.settings_providers, settings)) - 1)
            self.settings_error = None
            self.settings_status = hint
        self.wake_event.set()

    def _handle_settings_key(self, key: str) -> bool:
        rows = settings_rows(self.settings_providers, self.settings)
        if key in {"s", "ESC", "q"}:
            self.close_settings()
            return True
        if key in {"UP", "k"}:
            with self.lock:
                self.settings_row = (self.settings_row - 1) % len(rows)
            self.wake_event.set()
            return True
        if key in {"DOWN", "j"}:
            with self.lock:
                self.settings_row = (self.settings_row + 1) % len(rows)
            self.wake_event.set()
            return True
        if key in {"l", "L", " "}:
            with self.lock:
                settings = self.settings
                row = rows[self.settings_row]
                if row.provider is None:
                    return True
                toggle_provider_lane(settings, row.provider)
            self._persist_settings(settings, SETTINGS_SAVED_HINT)
            return True
        if key in {"-", "[", "_"}:
            direction = -1
        elif key in {"+", "=", "]"}:
            direction = 1
        else:
            direction = 0
        if direction:
            with self.lock:
                settings = self.settings
                row = rows[self.settings_row]
                step_settings_value(settings, row, direction)
            self._persist_settings(settings, SETTINGS_SAVED_HINT)
            return True
        if key in {"r", "0"}:
            self._persist_settings(
                DaemonSettings.defaults_for(self.settings_providers),
                "已恢复默认值 · " + SETTINGS_SAVED_HINT, reset=True,
            )
            return True
        return True

    def snapshot_renderable(self, term_width: int) -> Group:
        with self.lock:
            if self.pool_panel is not None:
                return self.pool_panel.render()
            if self.settings_open:
                return build_settings_renderable(
                    self.settings,
                    self.settings_row,
                    status_msg=self.settings_status,
                    error=self.settings_error,
                    registry=self.settings_providers,
                )
        status = self.current_status()
        with self.lock:
            if self.account_panel is not None:
                return self.account_panel.render(self.widget, status)
            w = self.widget
            a = self.ao
            compact = self.compact
            tab = self.active_tab
            role = self.selected_role
        return build_renderable(
            w,
            a,
            compact=compact,
            active_tab=tab,
            selected_role=role,
            editable=self.pools is not None,
            status_msg=status,
            term_width=term_width,
        )


def run_interactive(controller: TUIController, console: Console) -> int:
    import termios
    import tty

    if not sys.stdin.isatty():
        console.print(controller.snapshot_renderable(console.width))
        return 0

    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    old_winch = signal.getsignal(signal.SIGWINCH)

    def on_winch(_signum: int, _frame: Any) -> None:
        controller.wake_event.set()

    def auto_poller() -> None:
        last_poll = time.monotonic()
        while not controller.stop_event.is_set():
            controller.wake_event.wait(timeout=0.25)
            controller.wake_event.clear()
            if controller.stop_event.is_set():
                break
            with controller.lock:
                enabled = controller.auto_refresh_enabled or controller.widget.auto_refresh_enabled is not None
            now = time.monotonic()
            if enabled and (now - last_poll) >= controller.interval:
                last_poll = now
                controller.refresh_data()

    signal.signal(signal.SIGWINCH, on_winch)
    poller_thread = threading.Thread(target=auto_poller, daemon=True)
    poller_thread.start()

    try:
        tty.setcbreak(fd)
        new_attrs = termios.tcgetattr(fd)
        new_attrs[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)

        with Live(
            controller.snapshot_renderable(console.width),
            console=console,
            screen=True,
            auto_refresh=False,
        ) as live:
            while True:
                key = read_key(fd, timeout=0.2)
                if key is not None:
                    if not controller.handle_key(key):
                        break
                live.update(controller.snapshot_renderable(console.width), refresh=True)
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop_event.set()
        controller.wake_event.set()
        signal.signal(signal.SIGWINCH, old_winch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        console.show_cursor(True)

    return 0


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-quota-tui",
        description="Terminal dashboard for local quota snapshots and optional AO routes.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Render a single frame to stdout and exit 0.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Start in compact mode (hide lower AO details panel).",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=DEFAULT_SNAPSHOT_PATH,
        help="Path to a v2 or legacy widget snapshot.",
    )
    parser.add_argument(
        "--manual-snapshot",
        type=Path,
        default=None,
        help="Path to bridge manual-widget-snapshot.json (newer generatedAt wins).",
    )
    parser.add_argument(
        "--ao-url",
        default=DEFAULT_AO_URL,
        help="Base URL (or /v1/snapshot URL) of AO quota bridge.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Auto-refresh interval in seconds (default: 2.0).",
    )
    args = parser.parse_args(argv)
    if args.snapshot == DEFAULT_SNAPSHOT_PATH and args.manual_snapshot is None:
        args.manual_snapshot = DEFAULT_MANUAL_SNAPSHOT_PATH
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    width_override: int | None = None
    if not sys.stdout.isatty():
        raw_cols = os.environ.get("COLUMNS")
        if raw_cols and raw_cols.isdigit() and int(raw_cols) > 0:
            width_override = int(raw_cols)
    console = Console(width=width_override)

    if args.once:
        widget, ao = load_all_data(args.snapshot, args.ao_url, manual_snapshot_path=args.manual_snapshot)
        renderable = build_renderable(
            widget,
            ao,
            compact=args.compact,
            editable=ao.online and load_pools(args.ao_url) is not None,
            active_tab=1,
            term_width=console.width,
        )
        console.print(renderable)
        return 0

    controller = TUIController(
        snapshot_path=args.snapshot,
        ao_url=args.ao_url,
        interval=args.interval,
        compact=args.compact,
        manual_snapshot_path=args.manual_snapshot,
    )
    return run_interactive(controller, console)


if __name__ == "__main__":
    raise SystemExit(main())
