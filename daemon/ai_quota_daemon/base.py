"""Abstract provider plugin interface and fetch result model."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .schema import AccountQuota, CreditsInfo, GaugeWindow, sort_and_dedupe_gauges, utc_iso, valid_id, valid_text


def _resolve_channel_meta(
    channel_id: str,
    provider: str | None = None,
    name: str | None = None,
) -> tuple[str, str]:
    from .providers import catalog
    owner, channel = catalog().get(channel_id, (channel_id, None))
    return provider or owner, name or (channel.name if channel else channel_id.title())


@dataclass(frozen=True)
class Period:
    id: str
    label: str

    def __post_init__(self):
        if not valid_id(self.id) or not valid_text(self.label, 6) or not self.label.isalnum():
            raise ValueError("invalid period")


MONTH = Period("month", "月")
WEEK = Period("week", "周")
DAY = Period("day", "日")
FIVE_HOURS = Period("5h", "5h")


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    periods: tuple[Period, ...]
    icon: str = ""
    symbol: str = ""

    def __post_init__(self):
        if not valid_id(self.id) or not valid_text(self.name, 48):
            raise ValueError("invalid channel")
        if not 1 <= len(self.periods) <= 8 or not all(isinstance(p, Period) for p in self.periods):
            raise ValueError("invalid periods")
        if any(len(set(keys)) != len(self.periods) for keys in (
            [p.id for p in self.periods], [p.label for p in self.periods]
        )):
            raise ValueError("duplicate period")
        if self.symbol != "" and not valid_text(self.symbol, 1):
            raise ValueError("invalid terminal symbol")
        if not self._valid_icon():
            object.__setattr__(self, "icon", "")

    def _valid_icon(self) -> bool:
        if not isinstance(self.icon, str) or len(self.icon) > 4096 or not self.icon.startswith("M "):
            return False
        commands = self.icon.split(";")
        if not 2 <= len(commands) <= 128:
            return False
        try:
            for command in commands:
                op, *args = command.split()
                if len(args) != {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0}.get(op):
                    return False
                if not all(-2 <= float(n) <= 18 for n in args):
                    return False
        except ValueError:
            return False
        return True


class _DefaultDisplayName:
    """Non-data descriptor yielding provider_id.title() unless overridden."""

    def __get__(self, instance: Any, owner: Any = None) -> str:
        target = instance if instance is not None else owner
        pid = getattr(target, "provider_id", "")
        return str(pid).title() if pid else ""


@dataclass
class ChannelResult:
    """Single-channel outcome produced by a provider plugin fetch()."""

    id: str
    provider: str
    name: str
    detected: bool
    status: str
    error_code: str | None = None
    updated_at: str | None = None
    gauges: list[GaugeWindow] = field(default_factory=list)
    credits: CreditsInfo | None = None
    detail: str | None = None
    # On success, never fill these missing period labels from history. Not persisted.
    no_carry_periods: tuple[str, ...] = ()
    accounts: list[AccountQuota] | None = None
    accounts_error: str | None = None
    target_account: str | None = None
    default_account: str | None = None
    # Preserve channel round when a targeted refresh must publish a full group clear/swap. Not persisted.
    preserve_round: bool = False

    def __post_init__(self) -> None:
        self.gauges = sort_and_dedupe_gauges(list(self.gauges), self.id)

    @classmethod
    def ok(
        cls,
        channel_id: str,
        gauges: list[GaugeWindow],
        *,
        credits: CreditsInfo | None = None,
        updated_at: str | None = None,
        detail: str | None = None,
        no_carry_periods: tuple[str, ...] = (),
        provider: str | None = None,
        name: str | None = None,
    ) -> "ChannelResult":
        resolved_provider, resolved_name = _resolve_channel_meta(channel_id, provider, name)
        return cls(
            id=channel_id,
            provider=resolved_provider,
            name=resolved_name,
            detected=True,
            status="ok",
            error_code=None,
            updated_at=updated_at or utc_iso(),
            gauges=gauges,
            credits=credits,
            detail=detail,
            no_carry_periods=no_carry_periods,
        )

    @classmethod
    def failure(
        cls,
        channel_id: str,
        status: str,
        error_code: str | None,
        *,
        detected: bool = True,
        detail: str | None = None,
        provider: str | None = None,
        name: str | None = None,
    ) -> "ChannelResult":
        resolved_provider, resolved_name = _resolve_channel_meta(channel_id, provider, name)
        return cls(
            id=channel_id,
            provider=resolved_provider,
            name=resolved_name,
            detected=detected,
            status=status,
            error_code=error_code,
            updated_at=None,
            gauges=[],
            credits=None,
            detail=detail,
        )

    @classmethod
    def not_configured(
        cls,
        channel_id: str,
        *,
        provider: str | None = None,
        name: str | None = None,
    ) -> "ChannelResult":
        resolved_provider, resolved_name = _resolve_channel_meta(channel_id, provider, name)
        return cls(
            id=channel_id,
            provider=resolved_provider,
            name=resolved_name,
            detected=False,
            status="not_configured",
            error_code=None,
            updated_at=None,
            gauges=[],
            credits=None,
        )


class ProviderPlugin(ABC):
    """Orthogonal provider plugin contract."""

    provider_id: str
    channels: tuple[Channel, ...] = ()
    aliases: tuple[str, ...] = ()
    order: int = 1000
    display_name: Any = _DefaultDisplayName()
    slow: bool = False
    default_timeout: float = 15.0
    default_retries: int = 0
    account_adapter = None

    def account_capabilities(self, home: Path) -> dict[str, Any]:
        """Pure local read-only declaration of independent account capabilities."""
        return {
            "quota_scope": "single_only",
            "manage_mode": "local_registry",
            "isolation_verified": False,
            "supports_add_remove": False,
        }

    def __init_subclass__(cls):
        if cls.channels:
            cls.channel_ids = tuple(c.id for c in cls.channels)

    def validate(self):
        if not valid_id(self.provider_id) or not valid_text(self.display_name, 48):
            raise ValueError("invalid provider")
        if (type(self.order) is not int or not 0 <= self.order <= 65535
                or type(self.slow) is not bool or type(self.default_retries) is not int
                or not 0 <= self.default_retries <= 3 or type(self.default_timeout) not in (float, int)
                or not 5 <= self.default_timeout <= 180):
            raise ValueError("invalid provider defaults")
        if not 1 <= len(self.channels) <= 16 or not all(isinstance(c, Channel) for c in self.channels):
            raise ValueError("invalid channels")
        if len(self.channel_ids) != len(set(self.channel_ids)):
            raise ValueError("duplicate channel")
        if (not isinstance(self.aliases, tuple) or len(self.aliases) > 16
                or not all(valid_id(a) for a in self.aliases) or len(set(self.aliases)) != len(self.aliases)):
            raise ValueError("invalid provider aliases")

    def channel_name(self, channel_id: str) -> str:
        for channel in self.channels:
            if channel.id == channel_id:
                return channel.name
        return str(self.display_name) if len(self.channel_ids) == 1 else _resolve_channel_meta(channel_id)[1]

    @property
    def default_lane(self) -> str:
        return "slow" if self.slow else "fast"

    def to_registry_entry(
        self,
        detected: bool,
        *,
        home: Path | None = None,
        capabilities_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": self.provider_id,
            "display_name": str(self.display_name),
            "channel_ids": list(self.channel_ids),
            "default_lane": self.default_lane,
            "default_timeout": float(self.default_timeout),
            "default_retries": int(self.default_retries),
            "detected": bool(detected),
        }

        if self.channels:
            entry.update(
                aliases=list(self.aliases), order=self.order,
                channels=[{"id": c.id, "name": c.name, "icon": c.icon, "symbol": c.symbol,
                           "periods": [asdict(p) for p in c.periods]} for c in self.channels],
            )
        if capabilities_override is not None or home is not None:
            from .account_runtime import format_capabilities
            caps = capabilities_override if capabilities_override is not None else self.account_capabilities(home)
            entry.update(format_capabilities(caps))
        return entry

    @abstractmethod
    def detect(self, home: Path) -> bool:
        """Return True when local credentials or CLI binaries indicate this tool is set up.

        Must perform ONLY local checks and zero outbound network requests.
        """

    @abstractmethod
    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        """Collect quota for this provider's channels. Never raises an uncaught exception."""
