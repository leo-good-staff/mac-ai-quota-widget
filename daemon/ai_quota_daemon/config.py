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
from dataclasses import asdict, dataclass, replace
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
INTERVAL_RANGE = (60.0, 7200.0)
TIMEOUT_RANGE = (5.0, 180.0)
RETRY_RANGE = (0, 3)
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

def provider_aliases(plugins: Sequence[ProviderPlugin]) -> dict[str, str]:
    return {key: p.provider_id for p in plugins for key in (p.provider_id, *p.channel_ids, *p.aliases)}


PROVIDER_ALIASES = provider_aliases(builtin_plugins())


class DaemonConfigError(ValueError):
    """Raised when a requested setting is invalid or the file cannot be rewritten."""


class CorruptConfigError(DaemonConfigError):
    """Raised when daemon-config.json exists but is not a usable JSON object."""


@dataclass(frozen=True)
class PollingLane:
    id: str
    name: str
    interval_sec: float


DEFAULT_LANES = (
    PollingLane("fast", "快通道", DEFAULT_FAST_INTERVAL_SEC),
    PollingLane("slow", "慢通道", DEFAULT_SLOW_INTERVAL_SEC),
)


@dataclass(frozen=True)
class DaemonConfig:
    provider_timeouts: dict[str, float]
    provider_retries: dict[str, int]
    provider_lanes: dict[str, str]
    polling_lanes: tuple[PollingLane, ...] = DEFAULT_LANES

    @property
    def fast_interval_sec(self) -> float | None:
        return next((x.interval_sec for x in self.polling_lanes if x.id == "fast"), None)

    @property
    def slow_interval_sec(self) -> float | None:
        return next((x.interval_sec for x in self.polling_lanes if x.id == "slow"), None)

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
        ids = {x.id for x in self.polling_lanes}
        default = DEFAULT_PROVIDER_LANES.get(key, "slow" if default_slow else "fast")
        return next((x for x in (self.provider_lanes.get(key), default, "fast") if x in ids),
                    self.polling_lanes[0].id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": SCHEMA_VERSION,
            "polling_lanes": [asdict(x) for x in self.polling_lanes],
            **{x.id + "_interval_sec": x.interval_sec for x in self.polling_lanes
               if x.id in ("fast", "slow")},
            "provider_timeouts": dict(self.provider_timeouts),
            "provider_retries": dict(self.provider_retries),
            "provider_lanes": dict(self.provider_lanes),
        }

    def fingerprint(self) -> tuple[Any, ...]:
        timeouts = tuple(sorted((self.provider_timeouts or {}).items()))
        retries = tuple(sorted((self.provider_retries or {}).items()))
        lanes = tuple(sorted((self.provider_lanes or {}).items()))
        return (self.polling_lanes, timeouts, retries, lanes)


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


def _check_float(value: Any, label: str, bounds: tuple[float, float]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DaemonConfigError(f"{label} must be a number, got {value!r}")
    try:
        number = float(value)
    except OverflowError as exc:
        raise DaemonConfigError("number out of range") from exc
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
    lane = value.strip().casefold() if isinstance(value, str) else ""
    if not VALID_PROVIDER_ID_RE.fullmatch(lane):
        raise DaemonConfigError(f"{label}: invalid lane id")
    return lane


def _tolerant_float(value: Any, bounds: tuple[float, float], fallback: float) -> float:
    try:
        return _check_float(value, "value", bounds)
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
    except (OSError, UnicodeError) as exc:
        raise CorruptConfigError(f"cannot read {path}: {exc}") from exc
    if not raw.strip():
        raise CorruptConfigError(f"{path} is empty")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CorruptConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CorruptConfigError(f"{path} must contain a JSON object")
    return data


def _lane_rows(doc):
    rows = doc.get("polling_lanes")
    result = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        name = row["name"].strip()
        if not 1 <= len(name) <= 24 or not name.isprintable():
            continue
        try:
            key = _check_lane(row.get("id"), "id")
            interval = _check_float(row.get("interval_sec"), "interval_sec", INTERVAL_RANGE)
        except DaemonConfigError:
            continue
        result.setdefault(key, dict(row, id=key, name=name, interval_sec=interval))
    return result


def _read_lanes(doc):
    rows = _lane_rows(doc)
    if rows:
        return tuple(PollingLane(k, v["name"], v["interval_sec"]) for k, v in rows.items())
    return tuple(replace(x, interval_sec=_tolerant_float(
        doc.get(x.id + "_interval_sec"), INTERVAL_RANGE, x.interval_sec)) for x in DEFAULT_LANES)


def _validated(field, value, ids):
    if field == "provider_timeouts":
        return _check_float(value, field, TIMEOUT_RANGE)
    if field == "provider_retries":
        return _check_int(value, field, RETRY_RANGE)
    lane = _check_lane(value, field)
    if lane not in ids:
        raise DaemonConfigError(f"unknown polling lane: {lane}")
    return lane


def _effective(doc, plugins, aliases):
    rows = _read_lanes(doc)
    ids = {x.id for x in rows}
    timeouts, retries, lanes = defaults_for_plugins(plugins)
    for pid, lane in lanes.items():
        if lane not in ids:
            lanes[pid] = "fast" if "fast" in ids else rows[0].id
    for field, values in (("provider_timeouts", timeouts), ("provider_retries", retries),
                          ("provider_lanes", lanes)):
        raw = doc.get(field)
        if not isinstance(raw, dict):
            continue
        # Apply valid canonical entries last, independently of JSON key order.
        for key in sorted(raw, key=lambda k: aliases.get(k) == k):
            pid = aliases.get(key.strip().casefold())
            if pid is not None:
                try:
                    values[pid] = _validated(field, raw[key], ids)
                except DaemonConfigError:
                    continue
    return DaemonConfig(timeouts, retries, lanes, rows)


def load_daemon_config(
    home: Path | None = None,
    *,
    plugins: Sequence[ProviderPlugin] | None = None,
) -> DaemonConfig:
    try:
        doc = read_config_document(home)
    except DaemonConfigError:
        return default_config(plugins)
    return _effective(doc, plugins, PROVIDER_ALIASES | provider_aliases(plugins or ()))


def config_mtime_ns(home: Path | None = None) -> int:
    try:
        return config_path(home).stat().st_mtime_ns
    except OSError:
        return -1


def _merge_document(doc, config, aliases, *, reset=False):
    merged = dict(doc)
    rows = _lane_rows(doc)
    for name in ("fast_interval_sec", "slow_interval_sec"):
        merged.pop(name, None)
    for field, value in config.to_dict().items():
        if field == "polling_lanes":
            value = [rows.get(row["id"], {}) | row for row in value]
        elif field.startswith("provider_"):
            raw = doc.get(field)
            offline = {k: v for k, v in raw.items()
                       if k.strip().casefold() not in aliases} if isinstance(raw, dict) else {}
            if reset and field == "provider_lanes":
                offline = {k: "slow" if str(v).strip().casefold() == "slow" else "fast"
                           for k, v in offline.items()}
            value = offline | value
        merged[field] = value
    return merged


def _write_document(doc: dict[str, Any], home: Path | None) -> Path:
    payload = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return atomic_write_bytes(config_path(home), payload, mode=0o600)


def save_daemon_config(config: DaemonConfig, home: Path | None = None) -> Path:
    """Full provider update. Never replace the lane collection from a stale snapshot."""
    update_daemon_config(home, provider_timeouts=config.provider_timeouts,
                         provider_retries=config.provider_retries, provider_lanes=config.provider_lanes,
                         expected_lanes=config.polling_lanes)
    return config_path(home)


def update_daemon_config(
    home: Path | None = None,
    *,
    fast_interval_sec: float | None = None,
    slow_interval_sec: float | None = None,
    provider_timeouts: dict[str, float] | None = None,
    provider_retries: dict[str, int] | None = None,
    provider_lanes: dict[str, str] | None = None,
    expected_lanes: tuple[PollingLane, ...] | None = None,
    plugins: Sequence[ProviderPlugin] | None = None,
) -> DaemonConfig:
    aliases = PROVIDER_ALIASES | provider_aliases(plugins or ())
    with config_lock(home):
        doc = read_config_document(home)
        current = _effective(doc, plugins, aliases)
        if expected_lanes is not None and expected_lanes != current.polling_lanes:
            raise DaemonConfigError("polling lanes changed; reload settings")
        intervals = {"fast": fast_interval_sec, "slow": slow_interval_sec}
        ids = {x.id for x in current.polling_lanes}
        for key, interval in intervals.items():
            if interval is not None and key not in ids:
                raise DaemonConfigError(f"unknown polling lane: {key}")
        rows = tuple(replace(x, interval_sec=_check_float(intervals[x.id], x.id, INTERVAL_RANGE))
                     if intervals.get(x.id) is not None else x for x in current.polling_lanes)
        for field, updates in (("provider_timeouts", provider_timeouts), ("provider_retries", provider_retries),
                               ("provider_lanes", provider_lanes)):
            for key, value in (updates or {}).items():
                pid = normalize_provider(key)
                getattr(current, field)[aliases.get(pid, pid)] = _validated(field, value, ids)
        updated = replace(current, polling_lanes=rows)
        _write_document(_merge_document(doc, updated, aliases), home)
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
        aliases = PROVIDER_ALIASES | provider_aliases(plugins or ())
        _write_document(_merge_document(doc, defaults, aliases, reset=True), home)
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
