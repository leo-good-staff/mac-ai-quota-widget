"""Abstract provider plugin interface and fetch result model."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import CHANNEL_META, CreditsInfo, GaugeWindow, sort_and_dedupe_gauges, utc_iso


def _resolve_channel_meta(
    channel_id: str,
    provider: str | None = None,
    name: str | None = None,
) -> tuple[str, str]:
    default_provider, default_name = CHANNEL_META.get(
        channel_id, (channel_id, channel_id.title())
    )
    return (provider or default_provider, name or default_name)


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

    def __post_init__(self) -> None:
        self.gauges = sort_and_dedupe_gauges(list(self.gauges))

    @classmethod
    def ok(
        cls,
        channel_id: str,
        gauges: list[GaugeWindow],
        *,
        credits: CreditsInfo | None = None,
        updated_at: str | None = None,
        detail: str | None = None,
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
    channel_ids: tuple[str, ...]
    display_name: Any = _DefaultDisplayName()
    slow: bool = False
    default_timeout: float = 15.0
    default_retries: int = 0

    @property
    def default_lane(self) -> str:
        return "slow" if self.slow else "fast"

    def to_registry_entry(self, detected: bool) -> dict[str, Any]:
        return {
            "id": self.provider_id,
            "display_name": str(self.display_name),
            "channel_ids": list(self.channel_ids),
            "default_lane": self.default_lane,
            "default_timeout": float(self.default_timeout),
            "default_retries": int(self.default_retries),
            "detected": bool(detected),
        }

    @abstractmethod
    def detect(self, home: Path) -> bool:
        """Return True when local credentials or CLI binaries indicate this tool is set up.

        Must perform ONLY local checks and zero outbound network requests.
        """

    @abstractmethod
    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        """Collect quota for this provider's channels. Never raises an uncaught exception."""
