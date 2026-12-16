"""Abstract provider plugin interface and fetch result model."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from .schema import CHANNEL_META, CreditsInfo, GaugeWindow, sort_and_dedupe_gauges, utc_iso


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
    ) -> "ChannelResult":
        provider, name = CHANNEL_META[channel_id]
        return cls(
            id=channel_id,
            provider=provider,
            name=name,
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
    ) -> "ChannelResult":
        provider, name = CHANNEL_META[channel_id]
        return cls(
            id=channel_id,
            provider=provider,
            name=name,
            detected=detected,
            status=status,
            error_code=error_code,
            updated_at=None,
            gauges=[],
            credits=None,
            detail=detail,
        )

    @classmethod
    def not_configured(cls, channel_id: str) -> "ChannelResult":
        provider, name = CHANNEL_META[channel_id]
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


class ProviderPlugin(ABC):
    """Orthogonal provider plugin contract."""

    provider_id: str
    channel_ids: tuple[str, ...]
    slow: bool = False
    default_timeout: float = 10.0

    @abstractmethod
    def detect(self, home: Path) -> bool:
        """Return True when local credentials or CLI binaries indicate this tool is set up.

        Must perform ONLY local checks and zero outbound network requests.
        """

    @abstractmethod
    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        """Collect quota for this provider's channels. Never raises an uncaught exception."""
