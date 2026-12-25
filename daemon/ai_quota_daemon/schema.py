"""Schema v2 models, normalization, and validation for quota-snapshot.json."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
import math
from pathlib import Path
import re
from typing import Any

SCHEMA_VERSION = 2


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value) is not None


def valid_text(value: Any, limit: int) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value.isprintable() and value.strip() == value)


VALID_STATUSES: frozenset[str] = frozenset(
    {"ok", "stale", "auth_required", "timeout", "error", "not_configured", "unknown"}
)
VALID_ERROR_CODES: frozenset[str | None] = frozenset(
    {None, "timeout", "auth_required", "network", "parse", "source_missing",
     "source_unavailable", "account_missing", "auth_blocked", "limits_missing",
     "unsupported", "registry_invalid", "identity_unknown", "isolation_unverified"}
)


def _require_finite_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a real number, got {type(value).__name__}")
    try:
        num = float(value)
    except OverflowError as exc:
        raise ValueError("number out of range") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return num


def clamp_pct(value: Any, field_name: str = "remaining_pct") -> float:
    """Validate finite non-bool percentage and clamp to [0.0, 100.0] with 1 decimal."""
    num = _require_finite_number(value, field_name)
    clamped = max(0.0, min(100.0, num))
    return round(clamped, 1)


def utc_iso(ts: float | datetime | None = None) -> str:
    """Format timestamp or current UTC time as ISO-8601 Z string."""
    if ts is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(ts, datetime):
        dt = ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    else:
        num = _require_finite_number(ts, "timestamp")
        dt = datetime.fromtimestamp(num, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_or_epoch(value: Any) -> float | None:
    """Parse ISO-8601 string or epoch seconds/milliseconds into UTC epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except OverflowError:
            return None
        if not math.isfinite(num) or num <= 0:
            return None
        # Convert epoch milliseconds to seconds.
        if num > 1e12:
            num /= 1000.0
        return num if 0 < num < 253402300800 else None
    if isinstance(value, str):
        if len(value) > 64:
            return None
        raw = value.strip()
        if not raw:
            return None
        try:
            num = float(raw)
        except ValueError:
            pass
        else:
            return parse_iso_or_epoch(num)
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        return ts if math.isfinite(ts) and 0 < ts < 253402300800 else None
    return None


def to_utc_iso(value: Any) -> str | None:
    """Normalize an epoch or ISO-8601 value into a UTC ISO-8601 string, or None if invalid/epoch<=0."""
    ts = parse_iso_or_epoch(value)
    if ts is None:
        return None
    return utc_iso(ts)


@dataclass(frozen=True)
class GaugeWindow:
    period: str
    window_minutes: int | None
    remaining_pct: float
    resets_at: str | None = None
    period_id: str | None = None

    def __post_init__(self) -> None:
        if self.period_id is not None and not valid_id(self.period_id):
            raise ValueError("invalid period id")
        if not valid_text(self.period, 6) or not self.period.isalnum():
            raise ValueError(f"invalid gauge period: {self.period!r}")
        if self.window_minutes is not None:
            if isinstance(self.window_minutes, bool) or not isinstance(self.window_minutes, int):
                raise ValueError("window_minutes must be int or None")
            if not 1 <= self.window_minutes <= 5256000:
                raise ValueError("window_minutes out of range")
        if not 0 <= _require_finite_number(self.remaining_pct, "remaining_pct") <= 100:
            raise ValueError("remaining_pct out of range")
        object.__setattr__(self, "remaining_pct", clamp_pct(self.remaining_pct))
        if self.resets_at is not None:
            norm = to_utc_iso(self.resets_at)
            if norm is None:
                raise ValueError(f"invalid resets_at: {self.resets_at!r}")
            object.__setattr__(self, "resets_at", norm)

    def to_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
            **({"period_id": self.period_id} if self.period_id else {}),
            "window_minutes": self.window_minutes,
            "remaining_pct": self.remaining_pct,
            "resets_at": self.resets_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GaugeWindow":
        wm = data.get("window_minutes")
        if wm is not None and not isinstance(wm, int):
            raise ValueError("window_minutes must be int or None")
        return cls(
            period=data.get("period"),
            period_id=data.get("period_id"),
            window_minutes=wm,
            remaining_pct=data.get("remaining_pct"),
            resets_at=data.get("resets_at"),
        )


@dataclass(frozen=True)
class CreditsInfo:
    total: float
    used: float
    remaining: float
    unit: str = "分"

    def __post_init__(self) -> None:
        total = round(max(0.0, _require_finite_number(self.total, "credits.total")), 2)
        used = round(max(0.0, _require_finite_number(self.used, "credits.used")), 2)
        remaining = round(max(0.0, _require_finite_number(self.remaining, "credits.remaining")), 2)
        if max(total, used, remaining) >= 2**63 or not valid_text(self.unit, 12):
            raise ValueError("credits.unit must be a non-empty string")
        object.__setattr__(self, "total", total)
        object.__setattr__(self, "used", used)
        object.__setattr__(self, "remaining", remaining)
        object.__setattr__(self, "unit", self.unit.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "used": self.used,
            "remaining": self.remaining,
            "unit": self.unit,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CreditsInfo":
        return cls(
            total=data.get("total"),
            used=data.get("used"),
            remaining=data.get("remaining"),
            unit=data.get("unit") or "分",
        )


def sort_and_dedupe_gauges(gauges: list[GaugeWindow], cid: str = "") -> list[GaugeWindow]:
    from .providers import catalog
    by_period = {}
    for gauge in gauges:
        by_period.setdefault(gauge.period, gauge)
    if cid not in catalog():
        # Old providers without a declaration use the original v2 wire labels.
        return [by_period[k] for k in ("月", "周", "日", "5h") if k in by_period]
    ordered = []
    for period in catalog()[cid][1].periods:
        gauge = by_period.get(period.label)
        if gauge and gauge.period_id in (None, period.id):
            ordered.append(replace(gauge, period_id=period.id))
    return ordered


def _channel_meta(cid: str) -> tuple[str, str]:
    from .providers import catalog
    owner, channel = catalog().get(cid, (cid, None))
    return owner, channel.name if channel else cid.title()


@dataclass
class AccountQuota:
    account_key: str
    alias: str
    source_kind: str
    org_id: str | None
    org_name: str | None
    account_fp8: str
    identity_verified: bool
    is_default: bool
    gen: int
    status: str
    error_code: str | None
    updated_at: str | None
    gauges: list[GaugeWindow]
    credits: CreditsInfo | None = None
    round: int = 0
    claim_digest: str | None = None

    def __post_init__(self):
        from .account_registry import safe_label, valid_claim_digest, valid_key
        if (not valid_key(self.account_key) or not valid_id(self.source_kind)
                or not isinstance(self.account_fp8, str) or not re.fullmatch("[a-f0-9]{8}", self.account_fp8)
                or not isinstance(self.identity_verified, bool) or not isinstance(self.is_default, bool)
                or type(self.gen) is not int or type(self.round) is not int
                or self.status not in VALID_STATUSES or self.error_code not in VALID_ERROR_CODES):
            raise ValueError("invalid account")
        if self.claim_digest is not None:
            if not valid_claim_digest(self.claim_digest):
                raise ValueError("invalid claim_digest")
            if not self.identity_verified:
                self.claim_digest = None
        self.alias = self.alias if safe_label(self.alias) else ""
        self.org_id = self.org_id if safe_label(self.org_id) else None
        self.org_name = self.org_name if safe_label(self.org_name) else None
        self.updated_at = to_utc_iso(self.updated_at)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict, cid: str):
        values = {f.name: data[f.name] for f in fields(cls) if f.name in data}
        if not values.get("identity_verified"):
            values["claim_digest"] = None
        values["gauges"] = sort_and_dedupe_gauges(
            [GaugeWindow.from_dict(g) for g in data.get("gauges", []) if isinstance(g, dict)], cid)
        credits = data.get("credits")
        values["credits"] = CreditsInfo.from_dict(credits) if isinstance(credits, dict) else None
        return cls(**values)


@dataclass
class ChannelQuota:
    id: str
    provider: str
    name: str
    detected: bool
    status: str
    error_code: str | None = None
    updated_at: str | None = None
    gauges: list[GaugeWindow] = field(default_factory=list)
    credits: CreditsInfo | None = None

    accounts: list[AccountQuota] | None = None
    accounts_error: str | None = None
    round: int = 0

    def __post_init__(self) -> None:
        if not valid_id(self.id) or not valid_id(self.provider) or not valid_text(self.name, 48):
            raise ValueError(f"invalid channel id: {self.id!r}")
        if not isinstance(self.detected, bool):
            raise ValueError("detected must be bool")
        if self.status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {self.status!r}")
        if self.error_code not in VALID_ERROR_CODES:
            raise ValueError(f"invalid error_code: {self.error_code!r}")
        if self.updated_at is not None:
            norm = to_utc_iso(self.updated_at)
            if norm is None:
                raise ValueError(f"invalid updated_at: {self.updated_at!r}")
            self.updated_at = norm
        self.gauges = sort_and_dedupe_gauges(list(self.gauges), self.id)

    def to_dict(self) -> dict[str, Any]:
        extra = {}
        if self.accounts is not None:
            extra.update(accounts=[a.to_dict() for a in self.accounts], round=self.round)
            default = next((a for a in self.accounts if a.is_default), None)
            if default:
                extra.update(account_key=default.account_key, org_id=default.org_id,
                             account_fp8=default.account_fp8, identity_verified=default.identity_verified)
            if self.accounts_error:
                extra["accounts_error"] = self.accounts_error
        return {
            **extra,
            "id": self.id,
            "provider": self.provider,
            "name": self.name,
            "detected": self.detected,
            "status": self.status,
            "error_code": self.error_code,
            "updated_at": self.updated_at,
            "gauges": [g.to_dict() for g in self.gauges],
            "credits": self.credits.to_dict() if self.credits is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChannelQuota":
        cid = data.get("id")
        if not valid_id(cid):
            raise ValueError("invalid channel")
        from .providers import builtin_plugins, catalog
        owner, name = _channel_meta(cid)
        provider = data.get("provider", owner)
        if cid in catalog():
            if provider not in (owner, *next(p.aliases for p in builtin_plugins() if p.provider_id == owner)):
                raise ValueError("wrong owner")
            provider = owner
        else:
            name = data.get("name", name)
        raw_gauges = data.get("gauges")
        gauges = []
        for row in raw_gauges if isinstance(raw_gauges, list) else []:
            if isinstance(row, dict):
                try:
                    gauges.append(GaugeWindow.from_dict(row))
                except (ValueError, TypeError, OverflowError):
                    continue
        raw_credits = data.get("credits")
        credits = CreditsInfo.from_dict(raw_credits) if isinstance(raw_credits, dict) else None
        accounts = None
        if isinstance(data.get("accounts"), list):
            accounts = []
            for item in data["accounts"]:
                if isinstance(item, dict):
                    try:
                        accounts.append(AccountQuota.from_dict(item, cid))
                    except (ValueError, TypeError, OverflowError):
                        continue
        error = data.get("accounts_error")
        return cls(
            accounts=accounts,
            accounts_error=error if error in VALID_ERROR_CODES else None,
            round=data.get("round") if type(data.get("round")) is int else 0,
            id=cid,
            provider=provider,
            name=name,
            detected=data.get("detected", False),
            status=data.get("status", "not_configured"),
            error_code=data.get("error_code"),
            updated_at=data.get("updated_at"),
            gauges=gauges,
            credits=credits,
        )

    @classmethod
    def not_configured(cls, channel_id: str) -> "ChannelQuota":
        provider, name = _channel_meta(channel_id)
        return cls(
            id=channel_id,
            provider=provider,
            name=name,
            detected=False,
            status="not_configured",
            error_code=None,
            updated_at=None,
            gauges=[],
            credits=None,
        )


@dataclass
class SnapshotV2:
    generated_at: str
    auto_refresh: dict[str, bool]
    channels: list[ChannelQuota]
    schema_version: int = SCHEMA_VERSION
    provider_registry: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        norm_gen = to_utc_iso(self.generated_at)
        if norm_gen is None:
            raise ValueError(f"invalid generated_at: {self.generated_at!r}")
        self.generated_at = norm_gen
        enabled = bool((self.auto_refresh or {}).get("enabled", True))
        screen_locked = bool((self.auto_refresh or {}).get("screen_locked", False))
        self.auto_refresh = {"enabled": enabled, "screen_locked": screen_locked}

        from .providers import catalog
        by_id = {}
        for ch in self.channels:
            by_id.setdefault(ch.id, ch)
        ordered: list[ChannelQuota] = []
        seen: set[str] = set()
        for cid in catalog():
            ordered.append(by_id.get(cid) or ChannelQuota.not_configured(cid))
            seen.add(cid)
        for ch in self.channels:
            if ch.id not in seen:
                ordered.append(ch)
                seen.add(ch.id)
        self.channels = ordered
        self.provider_registry = [
            dict(entry) for entry in (self.provider_registry or []) if isinstance(entry, dict)
        ]
        # Normalize capabilities against installed plugins; never emit external-managed flags.
        from .providers import builtin_plugins
        plugins = {p.provider_id: p for p in builtin_plugins()}
        unverified_providers = {
            c.provider for c in self.channels
            if c.accounts is not None and c.accounts_error == "isolation_unverified"
        }
        for entry in self.provider_registry:
            plugin = plugins.get(entry.get("id"))
            if plugin and "channels" in entry:
                max_caps = plugin.account_capabilities(Path.home())
                can_multi = max_caps["quota_scope"] == "multi_isolated"
                if "manage_mode" in entry or "quota_scope" in entry:
                    iso_ok = (
                        can_multi
                        and entry.get("isolation_verified") is True
                        and plugin.provider_id not in unverified_providers
                    )
                    caps = {
                        "quota_scope": "multi_isolated" if can_multi and entry.get("quota_scope") == "multi_isolated" else "single_only",
                        "manage_mode": "local_registry",
                        "isolation_verified": iso_ok,
                        "supports_add_remove": bool(can_multi and max_caps["supports_add_remove"]),
                    }
                    entry.update(plugin.to_registry_entry(
                        entry.get("detected") is True, capabilities_override=caps
                    ))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "auto_refresh": dict(self.auto_refresh),
            "provider_registry": [dict(entry) for entry in self.provider_registry],
            "channels": [ch.to_dict() for ch in self.channels],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SnapshotV2":
        if not isinstance(data, dict):
            raise ValueError("snapshot root must be a dict")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {data.get('schema_version')!r}")
        raw_channels = data.get("channels")
        if not isinstance(raw_channels, list):
            raise ValueError("channels must be a list")
        channels = []
        for row in raw_channels:
            if isinstance(row, dict):
                try:
                    channels.append(ChannelQuota.from_dict(row))
                except (ValueError, TypeError, OverflowError):
                    continue
        # Never trust persisted declarations over the installed code. Keep the
        # old registry shape for pre-declaration clients and injected legacy plugins.
        from .providers import builtin_plugins
        plugins = {p.provider_id: p for p in builtin_plugins()}
        registry = []
        seen = set()
        raw_registry = data.get("provider_registry")
        for row in raw_registry if isinstance(raw_registry, list) else []:
            if not isinstance(row, dict) or not valid_id(pid := row.get("id")) or pid in seen:
                continue
            seen.add(pid)
            if "channels" in row:
                if pid in plugins:
                    plugin = plugins[pid]
                    if "manage_mode" in row or "quota_scope" in row:
                        max_caps = plugin.account_capabilities(Path.home())
                        can_multi = max_caps["quota_scope"] == "multi_isolated"
                        caps = {
                            "quota_scope": "multi_isolated" if can_multi and row.get("quota_scope") == "multi_isolated" else "single_only",
                            "manage_mode": "local_registry",
                            "isolation_verified": bool(can_multi and row.get("isolation_verified") is True),
                            "supports_add_remove": bool(can_multi and max_caps["supports_add_remove"]),
                        }
                        registry.append(plugin.to_registry_entry(
                            row.get("detected") is True, capabilities_override=caps
                        ))
                    else:
                        registry.append(plugin.to_registry_entry(row.get("detected") is True))
            else:
                registry.append(dict(row))
        return cls(
            schema_version=SCHEMA_VERSION,
            generated_at=str(data.get("generated_at") or utc_iso()),
            auto_refresh=data["auto_refresh"] if isinstance(data.get("auto_refresh"), dict) else {},
            channels=channels,
            provider_registry=registry,
        )
