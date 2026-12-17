"""Schema v2 models, normalization, and validation for quota-snapshot.json."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from typing import Any

SCHEMA_VERSION = 2

CHANNEL_ORDER: tuple[str, ...] = (
    "codex",
    "agy-gemini",
    "agy-claude",
    "kimi",
    "alibabatokenplan",
    "minimax",
    "workbuddy",
)

CHANNEL_META: dict[str, tuple[str, str]] = {
    "codex": ("codex", "Codex"),
    "agy-gemini": ("antigravity", "Gemini"),
    "agy-claude": ("antigravity", "Claude"),
    "kimi": ("kimi", "Kimi"),
    "alibabatokenplan": ("bailian", "百炼"),
    "minimax": ("minimax", "MiniMax"),
    "workbuddy": ("workbuddy", "WorkBuddy"),
}

PERIOD_ORDER: dict[str, int] = {"月": 0, "周": 1, "5h": 2}
VALID_PERIODS: frozenset[str] = frozenset(PERIOD_ORDER.keys())
VALID_STATUSES: frozenset[str] = frozenset(
    {"ok", "stale", "auth_required", "timeout", "error", "not_configured"}
)
VALID_ERROR_CODES: frozenset[str | None] = frozenset(
    {None, "timeout", "auth_required", "network", "parse"}
)


def _require_finite_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a real number, got {type(value).__name__}")
    num = float(value)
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
        num = float(value)
        if not math.isfinite(num) or num <= 0:
            return None
        # Convert epoch milliseconds to seconds.
        if num > 1e12:
            num /= 1000.0
        return num if num > 0 else None
    if isinstance(value, str):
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
        return ts if math.isfinite(ts) and ts > 0 else None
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

    def __post_init__(self) -> None:
        if self.period not in VALID_PERIODS:
            raise ValueError(f"invalid gauge period: {self.period!r}")
        if self.window_minutes is not None:
            if isinstance(self.window_minutes, bool) or not isinstance(self.window_minutes, int):
                raise ValueError("window_minutes must be int or None")
            if self.window_minutes <= 0:
                raise ValueError("window_minutes must be positive")
        object.__setattr__(self, "remaining_pct", clamp_pct(self.remaining_pct))
        if self.resets_at is not None:
            norm = to_utc_iso(self.resets_at)
            if norm is None:
                raise ValueError(f"invalid resets_at: {self.resets_at!r}")
            object.__setattr__(self, "resets_at", norm)

    def to_dict(self) -> dict[str, Any]:
        return {
            "period": self.period,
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
            period=str(data.get("period", "")),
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
        if not isinstance(self.unit, str) or not self.unit.strip():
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


def sort_and_dedupe_gauges(gauges: list[GaugeWindow]) -> list[GaugeWindow]:
    """Sort gauges strictly by 月 -> 周 -> 5h and keep one entry per period."""
    by_period: dict[str, GaugeWindow] = {}
    for g in gauges:
        if g.period not in by_period:
            by_period[g.period] = g
    return sorted(by_period.values(), key=lambda g: PERIOD_ORDER[g.period])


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

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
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
        self.gauges = sort_and_dedupe_gauges(list(self.gauges))

    def to_dict(self) -> dict[str, Any]:
        return {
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
        raw_gauges = data.get("gauges") or []
        gauges = [GaugeWindow.from_dict(g) for g in raw_gauges]
        raw_credits = data.get("credits")
        credits = CreditsInfo.from_dict(raw_credits) if isinstance(raw_credits, dict) else None
        cid = str(data.get("id", ""))
        default_provider, default_name = CHANNEL_META.get(cid, ("unknown", cid))
        return cls(
            id=cid,
            provider=str(data.get("provider") or default_provider),
            name=str(data.get("name") or default_name),
            detected=bool(data.get("detected", False)),
            status=str(data.get("status") or "not_configured"),
            error_code=data.get("error_code"),
            updated_at=data.get("updated_at"),
            gauges=gauges,
            credits=credits,
        )

    @classmethod
    def not_configured(cls, channel_id: str) -> "ChannelQuota":
        provider, name = CHANNEL_META.get(channel_id, (channel_id, channel_id.title()))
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

        by_id = {ch.id: ch for ch in self.channels}
        ordered: list[ChannelQuota] = []
        seen: set[str] = set()
        for cid in CHANNEL_ORDER:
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
        channels = [ChannelQuota.from_dict(ch) for ch in raw_channels]
        raw_registry = data.get("provider_registry")
        registry = (
            [dict(item) for item in raw_registry if isinstance(item, dict)]
            if isinstance(raw_registry, list)
            else []
        )
        return cls(
            schema_version=SCHEMA_VERSION,
            generated_at=str(data.get("generated_at") or utc_iso()),
            auto_refresh=dict(data.get("auto_refresh") or {}),
            channels=channels,
            provider_registry=registry,
        )
