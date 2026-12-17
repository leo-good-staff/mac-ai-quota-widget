"""Hot-reloadable collection settings shared by the daemon, the HUD and the TUI.

Single source of truth: ``~/.config/ai-quota-hud/daemon-config.json`` (dir 0700,
file 0600). Every writer takes the same ``daemon-config.json.lock`` flock and
replaces the file atomically, so the three front-ends never clobber each other.

Reads never raise: a missing file, a partially written document or a corrupt
JSON payload all fall back to defaults so the daemon keeps polling. Writes are
strict: out-of-range values are rejected and a corrupt file is never
overwritten. Unknown keys are preserved on every write.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import contextlib
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
from typing import Any

from .base import ProviderPlugin
from .credentials import atomic_write_bytes, ensure_private_dir, get_config_dir
from .providers import builtin_plugins

CONFIG_FILENAME = "daemon-config.json"
LOCK_FILENAME = "daemon-config.json.lock"
SCHEMA_VERSION = 1

DEFAULT_FAST_INTERVAL_SEC = 300.0
DEFAULT_SLOW_INTERVAL_SEC = 600.0
FAST_INTERVAL_RANGE = (60.0, 3600.0)
SLOW_INTERVAL_RANGE = (60.0, 7200.0)
TIMEOUT_RANGE = (5.0, 180.0)
RETRY_RANGE = (0, 3)
VALID_LANES: frozenset[str] = frozenset({"fast", "slow"})
VALID_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def defaults_for_plugins(
    plugins: Sequence[ProviderPlugin] | None = None,
) -> tuple[dict[str, float], dict[str, int], dict[str, str]]:
    """Derive default timeouts, retries and fast/slow lanes from registered plugins."""
    if plugins is None:
        items = list(builtin_plugins())
        timeouts = {p.provider_id: float(p.default_timeout) for p in items}
        retries = {p.provider_id: int(p.default_retries) for p in items}
        lanes = {p.provider_id: p.default_lane for p in items}
        return timeouts, retries, lanes

    timeouts = dict(DEFAULT_PROVIDER_TIMEOUTS)
    retries = dict(DEFAULT_PROVIDER_RETRIES)
    lanes = dict(DEFAULT_PROVIDER_LANES)
    for plugin in plugins:
        pid = plugin.provider_id
        if pid not in timeouts:
            timeouts[pid] = float(plugin.default_timeout)
        if pid not in retries:
            retries[pid] = int(plugin.default_retries)
        if pid not in lanes:
            lanes[pid] = plugin.default_lane
    return timeouts, retries, lanes


DEFAULT_PROVIDER_TIMEOUTS, DEFAULT_PROVIDER_RETRIES, DEFAULT_PROVIDER_LANES = defaults_for_plugins()

PROVIDER_IDS: tuple[str, ...] = tuple(DEFAULT_PROVIDER_TIMEOUTS)

PROVIDER_ALIASES: dict[str, str] = {
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "agy-gemini": "antigravity",
    "agy-claude": "antigravity",
    "kimi": "kimi",
    "kimi-code": "kimi",
    "alibabatokenplan": "alibabatokenplan",
    "bailian": "alibabatokenplan",
    "minimax": "minimax",
    "workbuddy": "workbuddy",
    "codebuddy": "workbuddy",
}


class DaemonConfigError(ValueError):
    """Raised when a requested setting is invalid or the file cannot be rewritten."""


class CorruptConfigError(DaemonConfigError):
    """Raised when daemon-config.json exists but is not a usable JSON object."""


@dataclass(frozen=True)
class DaemonConfig:
    """Effective settings after merging the file over the built-in defaults."""

    fast_interval_sec: float = DEFAULT_FAST_INTERVAL_SEC
    slow_interval_sec: float = DEFAULT_SLOW_INTERVAL_SEC
    provider_timeouts: dict[str, float] | None = None
    provider_retries: dict[str, int] | None = None
    provider_lanes: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if self.provider_timeouts is None:
            object.__setattr__(self, "provider_timeouts", dict(DEFAULT_PROVIDER_TIMEOUTS))
        if self.provider_retries is None:
            object.__setattr__(self, "provider_retries", dict(DEFAULT_PROVIDER_RETRIES))
        if self.provider_lanes is None:
            object.__setattr__(self, "provider_lanes", dict(DEFAULT_PROVIDER_LANES))

    def timeout_for(self, provider_id: str, *, default_timeout: float = 15.0) -> float:
        key = _canonical_key(provider_id)
        timeouts = self.provider_timeouts or {}
        return float(timeouts.get(key, DEFAULT_PROVIDER_TIMEOUTS.get(key, default_timeout)))

    def retries_for(self, provider_id: str, *, default_retries: int = 0) -> int:
        key = _canonical_key(provider_id)
        retries = self.provider_retries or {}
        return int(retries.get(key, DEFAULT_PROVIDER_RETRIES.get(key, default_retries)))

    def lane_for(self, provider_id: str, default_slow: bool = False) -> str:
        key = _canonical_key(provider_id)
        lanes = self.provider_lanes or {}
        lane = lanes.get(key)
        if lane in VALID_LANES:
            return lane
        default_lane = DEFAULT_PROVIDER_LANES.get(key)
        if default_lane in VALID_LANES:
            return default_lane
        return "slow" if default_slow else "fast"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": SCHEMA_VERSION,
            "fast_interval_sec": self.fast_interval_sec,
            "slow_interval_sec": self.slow_interval_sec,
            "provider_timeouts": dict(self.provider_timeouts or {}),
            "provider_retries": dict(self.provider_retries or {}),
            "provider_lanes": dict(self.provider_lanes or {}),
        }

    def fingerprint(self) -> tuple[Any, ...]:
        timeouts = tuple(sorted((self.provider_timeouts or {}).items()))
        retries = tuple(sorted((self.provider_retries or {}).items()))
        lanes = tuple(sorted((self.provider_lanes or {}).items()))
        return (self.fast_interval_sec, self.slow_interval_sec, timeouts, retries, lanes)


def _canonical_key(name: str) -> str:
    raw = str(name or "").strip().casefold()
    return PROVIDER_ALIASES.get(raw, raw)


def default_config(plugins: Sequence[ProviderPlugin] | None = None) -> DaemonConfig:
    timeouts, retries, lanes = defaults_for_plugins(plugins)
    return DaemonConfig(
        provider_timeouts=timeouts,
        provider_retries=retries,
        provider_lanes=lanes,
    )


def config_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / CONFIG_FILENAME


def config_lock_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / LOCK_FILENAME


def normalize_provider(name: str) -> str:
    raw = str(name or "").strip().casefold()
    canonical = PROVIDER_ALIASES.get(raw)
    if canonical is not None:
        return canonical
    if VALID_PROVIDER_ID_RE.match(raw):
        return raw
    raise DaemonConfigError(f"unknown provider: {name}")


def _normalize_provider_or_none(name: str) -> str | None:
    try:
        return normalize_provider(name)
    except DaemonConfigError:
        return None


def _check_float(value: Any, label: str, bounds: tuple[float, float]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DaemonConfigError(f"{label} must be a number, got {value!r}")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise DaemonConfigError(f"{label} must be a finite number")
    low, high = bounds
    if not (low <= number <= high):
        raise DaemonConfigError(f"{label} must be within [{low:g}, {high:g}], got {number:g}")
    return number


def _check_int(value: Any, label: str, bounds: tuple[int, int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, float) and float(value).is_integer():
            value = int(value)
        else:
            raise DaemonConfigError(f"{label} must be an integer, got {value!r}")
    low, high = bounds
    if not (low <= value <= high):
        raise DaemonConfigError(f"{label} must be within [{low}, {high}], got {value}")
    return int(value)


def _check_lane(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise DaemonConfigError(f"{label} must be 'fast' or 'slow', got {value!r}")
    lane = value.strip().casefold()
    if lane not in VALID_LANES:
        raise DaemonConfigError(f"{label} must be 'fast' or 'slow', got {value!r}")
    return lane


def _tolerant_float(value: Any, bounds: tuple[float, float], fallback: float) -> float:
    try:
        return _check_float(value, "value", bounds)
    except DaemonConfigError:
        return fallback


def _tolerant_int(value: Any, bounds: tuple[int, int], fallback: int) -> int:
    try:
        return _check_int(value, "value", bounds)
    except DaemonConfigError:
        return fallback


@contextlib.contextmanager
def config_lock(home: Path | None = None) -> Iterator[None]:
    """Exclusive flock on daemon-config.json.lock, shared with the HUD and the TUI."""
    lock_file = config_lock_path(home)
    ensure_private_dir(lock_file.parent)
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


def read_config_document(home: Path | None = None) -> dict[str, Any]:
    """Return the raw document, or {} when the file does not exist.

    Raises CorruptConfigError when the file exists but is not a JSON object, so
    callers never silently overwrite a file they could not understand.
    """
    path = config_path(home)
    try:
        if not path.is_file():
            return {}
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CorruptConfigError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if not raw.strip():
        raise CorruptConfigError(f"{path} is empty")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CorruptConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CorruptConfigError(f"{path} must contain a JSON object")
    return data


def load_daemon_config(
    home: Path | None = None,
    *,
    plugins: Sequence[ProviderPlugin] | None = None,
) -> DaemonConfig:
    """Load the effective configuration. Never raises; invalid input falls back."""
    base = default_config(plugins=plugins)
    try:
        doc = read_config_document(home)
    except DaemonConfigError:
        return base

    fast = _tolerant_float(
        doc.get("fast_interval_sec", DEFAULT_FAST_INTERVAL_SEC),
        FAST_INTERVAL_RANGE,
        DEFAULT_FAST_INTERVAL_SEC,
    )
    slow = _tolerant_float(
        doc.get("slow_interval_sec", DEFAULT_SLOW_INTERVAL_SEC),
        SLOW_INTERVAL_RANGE,
        DEFAULT_SLOW_INTERVAL_SEC,
    )

    raw_timeouts = doc.get("provider_timeouts")
    timeouts = dict(base.provider_timeouts or {})
    if isinstance(raw_timeouts, dict):
        for key, value in raw_timeouts.items():
            canonical = _normalize_provider_or_none(key)
            if canonical is None:
                continue
            fallback = timeouts.get(canonical, 15.0)
            timeouts[canonical] = _tolerant_float(value, TIMEOUT_RANGE, fallback)

    raw_retries = doc.get("provider_retries")
    retries = dict(base.provider_retries or {})
    if isinstance(raw_retries, dict):
        for key, value in raw_retries.items():
            canonical = _normalize_provider_or_none(key)
            if canonical is None:
                continue
            fallback = retries.get(canonical, 0)
            retries[canonical] = _tolerant_int(value, RETRY_RANGE, fallback)

    raw_lanes = doc.get("provider_lanes")
    lanes = dict(base.provider_lanes or {})
    if isinstance(raw_lanes, dict):
        for key, value in raw_lanes.items():
            canonical = _normalize_provider_or_none(key)
            if canonical is None or not isinstance(value, str):
                continue
            lane = value.strip().casefold()
            if lane in VALID_LANES:
                lanes[canonical] = lane

    return DaemonConfig(
        fast_interval_sec=fast,
        slow_interval_sec=slow,
        provider_timeouts=timeouts,
        provider_retries=retries,
        provider_lanes=lanes,
    )


def config_mtime_ns(home: Path | None = None) -> int:
    try:
        return config_path(home).stat().st_mtime_ns
    except OSError:
        return -1


def _merge_document(doc: dict[str, Any], config: DaemonConfig) -> dict[str, Any]:
    merged = dict(doc)
    merged["version"] = SCHEMA_VERSION
    merged["fast_interval_sec"] = config.fast_interval_sec
    merged["slow_interval_sec"] = config.slow_interval_sec

    existing_timeouts = merged.get("provider_timeouts")
    timeouts = dict(existing_timeouts) if isinstance(existing_timeouts, dict) else {}
    timeouts.update(dict(config.provider_timeouts or {}))
    merged["provider_timeouts"] = timeouts

    existing_retries = merged.get("provider_retries")
    retries = dict(existing_retries) if isinstance(existing_retries, dict) else {}
    retries.update(dict(config.provider_retries or {}))
    merged["provider_retries"] = retries

    existing_lanes = merged.get("provider_lanes")
    lanes = dict(existing_lanes) if isinstance(existing_lanes, dict) else {}
    lanes.update(dict(config.provider_lanes or {}))
    merged["provider_lanes"] = lanes
    return merged


def _write_document(doc: dict[str, Any], home: Path | None) -> Path:
    payload = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return atomic_write_bytes(config_path(home), payload, mode=0o600)


def save_daemon_config(config: DaemonConfig, home: Path | None = None) -> Path:
    """Validate and atomically persist ``config``, preserving unknown keys."""
    validated = DaemonConfig(
        fast_interval_sec=_check_float(config.fast_interval_sec, "fast_interval_sec", FAST_INTERVAL_RANGE),
        slow_interval_sec=_check_float(config.slow_interval_sec, "slow_interval_sec", SLOW_INTERVAL_RANGE),
        provider_timeouts={
            normalize_provider(key): _check_float(value, f"provider_timeouts[{key}]", TIMEOUT_RANGE)
            for key, value in (config.provider_timeouts or {}).items()
        },
        provider_retries={
            normalize_provider(key): _check_int(value, f"provider_retries[{key}]", RETRY_RANGE)
            for key, value in (config.provider_retries or {}).items()
        },
        provider_lanes={
            normalize_provider(key): _check_lane(value, f"provider_lanes[{key}]")
            for key, value in (config.provider_lanes or {}).items()
        },
    )
    with config_lock(home):
        doc = read_config_document(home)
        return _write_document(_merge_document(doc, validated), home)


def update_daemon_config(
    home: Path | None = None,
    *,
    fast_interval_sec: float | None = None,
    slow_interval_sec: float | None = None,
    provider_timeouts: dict[str, float] | None = None,
    provider_retries: dict[str, int] | None = None,
    provider_lanes: dict[str, str] | None = None,
    plugins: Sequence[ProviderPlugin] | None = None,
) -> DaemonConfig:
    """Apply partial overrides on top of the current effective configuration."""
    current = load_daemon_config(home, plugins=plugins)
    timeouts = dict(current.provider_timeouts or {})
    for key, value in (provider_timeouts or {}).items():
        canonical = normalize_provider(key)
        timeouts[canonical] = _check_float(value, f"provider_timeouts[{key}]", TIMEOUT_RANGE)
    retries = dict(current.provider_retries or {})
    for key, value in (provider_retries or {}).items():
        canonical = normalize_provider(key)
        retries[canonical] = _check_int(value, f"provider_retries[{key}]", RETRY_RANGE)
    lanes = dict(current.provider_lanes or {})
    for key, value in (provider_lanes or {}).items():
        canonical = normalize_provider(key)
        lanes[canonical] = _check_lane(value, f"provider_lanes[{key}]")

    updated = DaemonConfig(
        fast_interval_sec=(
            current.fast_interval_sec
            if fast_interval_sec is None
            else _check_float(fast_interval_sec, "fast_interval_sec", FAST_INTERVAL_RANGE)
        ),
        slow_interval_sec=(
            current.slow_interval_sec
            if slow_interval_sec is None
            else _check_float(slow_interval_sec, "slow_interval_sec", SLOW_INTERVAL_RANGE)
        ),
        provider_timeouts=timeouts,
        provider_retries=retries,
        provider_lanes=lanes,
    )
    save_daemon_config(updated, home)
    return updated


def reset_daemon_config(
    home: Path | None = None,
    *,
    plugins: Sequence[ProviderPlugin] | None = None,
) -> DaemonConfig:
    """Restore every known setting to its default, keeping unknown keys intact."""
    defaults = default_config(plugins=plugins)
    with config_lock(home):
        doc = read_config_document(home)
        _write_document(_merge_document(doc, defaults), home)
    return defaults


def parse_provider_assignment(raw: str, *, kind: str) -> tuple[str, Any]:
    """Parse a ``PROVIDER=VALUE`` CLI argument into (canonical id, value)."""
    text = str(raw or "").strip()
    if "=" not in text:
        raise DaemonConfigError(f"{kind} expects PROVIDER=VALUE, got {raw!r}")
    name, _, value = text.partition("=")
    canonical = normalize_provider(name)
    if kind == "lane":
        return canonical, _check_lane(value, f"provider_lanes[{canonical}]")
    try:
        number = float(value.strip())
    except ValueError as exc:
        raise DaemonConfigError(f"{kind} value for {name.strip()} is not a number: {value!r}") from exc
    if kind == "retry":
        if not float(number).is_integer():
            raise DaemonConfigError(f"retry for {name.strip()} must be an integer, got {value!r}")
        return canonical, _check_int(int(number), f"provider_retries[{canonical}]", RETRY_RANGE)
    return canonical, _check_float(number, f"provider_timeouts[{canonical}]", TIMEOUT_RANGE)
