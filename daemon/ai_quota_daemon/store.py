"""Atomic snapshot persistence, file locking, and anti-degradation merge."""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import time
from typing import Any

from .base import ChannelResult
from .credentials import (
    atomic_write_json,
    ensure_private_dir,
    get_config_dir,
    read_json_dict,
)
from .schema import (
    CHANNEL_ORDER,
    ChannelQuota,
    GaugeWindow,
    SnapshotV2,
    parse_iso_or_epoch,
    sort_and_dedupe_gauges,
    utc_iso,
)

MAX_LOG_BYTES = 512 * 1024


class RefreshLockedError(RuntimeError):
    """Raised when a concurrent refresh already holds refresh-now.lock."""


def snapshot_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / "quota-snapshot.json"


def auto_refresh_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / "auto-refresh.json"


def refresh_lock_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / "refresh-now.lock"


def daemon_log_path(home: Path | None = None) -> Path:
    return get_config_dir(home) / "daemon.log"


@contextlib.contextmanager
def acquire_refresh_lock(home: Path | None = None, *, timeout: float = 0.0) -> Iterator[None]:
    """Acquire exclusive flock on refresh-now.lock (0600) to prevent concurrent re-entry."""
    lock_file = refresh_lock_path(home)
    ensure_private_dir(lock_file.parent)
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.chmod(lock_file, 0o600)
        except OSError:
            pass
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise RefreshLockedError("another refresh is already in progress") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def load_snapshot(home: Path | None = None) -> SnapshotV2 | None:
    raw = read_json_dict(snapshot_path(home))
    if not raw:
        return None
    try:
        return SnapshotV2.from_dict(raw)
    except (ValueError, TypeError, KeyError):
        return None


def save_snapshot(snapshot: SnapshotV2, home: Path | None = None) -> Path:
    return atomic_write_json(snapshot_path(home), snapshot.to_dict(), mode=0o600)


def append_daemon_log(message: str, home: Path | None = None) -> None:
    log_file = daemon_log_path(home)
    ensure_private_dir(log_file.parent)
    try:
        if log_file.exists() and log_file.stat().st_size > MAX_LOG_BYTES:
            tail = log_file.read_bytes()[-(MAX_LOG_BYTES // 2) :]
            idx = tail.find(b"\n")
            if idx != -1:
                tail = tail[idx + 1 :]
            atomic_write_json_or_bytes = log_file.with_name(f".{log_file.name}.rot")
            atomic_write_json_or_bytes.write_bytes(tail)
            os.chmod(atomic_write_json_or_bytes, 0o600)
            os.replace(atomic_write_json_or_bytes, log_file)
        fd = os.open(log_file, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.chmod(log_file, 0o600)
            line = f"{utc_iso()} {message.rstrip()}\n".encode("utf-8")
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass


def _has_valid_gauges(gauges: list[GaugeWindow]) -> bool:
    if not gauges:
        return False
    for g in gauges:
        if isinstance(g.remaining_pct, bool) or not math.isfinite(g.remaining_pct):
            return False
        if not (0.0 <= g.remaining_pct <= 100.0):
            return False
    return True


def _is_gauge_unexpired(gauge: GaugeWindow, now_ts: float) -> bool:
    if gauge.resets_at is None:
        return True
    reset_ts = parse_iso_or_epoch(gauge.resets_at)
    if reset_ts is None:
        return True
    return reset_ts > now_ts


def _coerce_existing(
    existing: SnapshotV2 | dict[str, Any] | None,
) -> tuple[dict[str, ChannelQuota], list[dict[str, Any]]]:
    if existing is None:
        return {}, []
    if isinstance(existing, SnapshotV2):
        return {ch.id: ch for ch in existing.channels}, [dict(item) for item in existing.provider_registry]
    if isinstance(existing, dict):
        try:
            snap = SnapshotV2.from_dict(existing)
            return {ch.id: ch for ch in snap.channels}, [dict(item) for item in snap.provider_registry]
        except (ValueError, TypeError, KeyError):
            return {}, []
    return {}, []


def merge_channel_results(
    existing_snapshot: SnapshotV2 | dict[str, Any] | None,
    new_results: list[ChannelResult],
    now: float | datetime | None = None,
    *,
    auto_refresh_enabled: bool = True,
    screen_locked: bool = False,
    provider_registry: list[dict[str, Any]] | None = None,
) -> SnapshotV2:
    """Merge new provider results into existing snapshot with strict anti-degradation."""
    if isinstance(now, datetime):
        now_ts = now.timestamp()
    elif isinstance(now, (int, float)):
        now_ts = float(now)
    else:
        now_ts = time.time()
    now_iso = utc_iso(now_ts)

    prev_map, prev_registry = _coerce_existing(existing_snapshot)
    new_map = {res.id: res for res in new_results}
    ordered_ids: list[str] = list(CHANNEL_ORDER)
    seen_ids = set(ordered_ids)
    for cid in (*prev_map.keys(), *new_map.keys()):
        if cid not in seen_ids:
            ordered_ids.append(cid)
            seen_ids.add(cid)

    merged_channels: list[ChannelQuota] = []

    for cid in ordered_ids:
        prev = prev_map.get(cid)
        res = new_map.get(cid)

        if res is None:
            merged_channels.append(prev if prev is not None else ChannelQuota.not_configured(cid))
            continue

        if res.status == "not_configured" and not res.detected:
            merged_channels.append(
                ChannelQuota(
                    id=res.id,
                    provider=res.provider,
                    name=res.name,
                    detected=False,
                    status="not_configured",
                    error_code=None,
                    updated_at=None,
                    gauges=[],
                    credits=None,
                )
            )
            continue

        prev_has_valid = prev is not None and (_has_valid_gauges(prev.gauges) or prev.credits is not None)

        if res.status == "ok" and _has_valid_gauges(res.gauges):
            gauges = list(res.gauges)
            if prev is not None and prev.gauges:
                present_periods = {g.period for g in gauges}
                for old_g in prev.gauges:
                    if old_g.period not in present_periods and _is_gauge_unexpired(old_g, now_ts):
                        gauges.append(old_g)
            merged_channels.append(
                ChannelQuota(
                    id=res.id,
                    provider=res.provider,
                    name=res.name,
                    detected=True,
                    status="ok",
                    error_code=None,
                    updated_at=res.updated_at or now_iso,
                    gauges=sort_and_dedupe_gauges(gauges),
                    credits=res.credits,
                )
            )
            continue

        # Anti-degradation: preserve last valid gauges/credits/updated_at on transient/auth failure.
        if prev_has_valid and prev is not None:
            fallback_status = "auth_required" if res.status == "auth_required" else "stale"
            fallback_error = res.error_code
            if fallback_error is None:
                fallback_error = "auth_required" if res.status == "auth_required" else (
                    "parse" if res.status == "ok" else "network"
                )
            merged_channels.append(
                ChannelQuota(
                    id=prev.id,
                    provider=prev.provider,
                    name=prev.name,
                    detected=res.detected,
                    status=fallback_status,
                    error_code=fallback_error,
                    updated_at=prev.updated_at,
                    gauges=list(prev.gauges),
                    credits=prev.credits,
                )
            )
            continue

        err_status = "error" if res.status == "ok" else res.status
        err_code = res.error_code or ("parse" if res.status == "ok" else None)
        merged_channels.append(
            ChannelQuota(
                id=res.id,
                provider=res.provider,
                name=res.name,
                detected=res.detected,
                status=err_status,
                error_code=err_code,
                updated_at=None,
                gauges=[],
                credits=res.credits,
            )
        )

    effective_registry = (
        [dict(item) for item in provider_registry]
        if provider_registry is not None
        else prev_registry
    )
    return SnapshotV2(
        generated_at=now_iso,
        auto_refresh={"enabled": bool(auto_refresh_enabled), "screen_locked": bool(screen_locked)},
        channels=merged_channels,
        provider_registry=effective_registry,
    )


def ensure_snapshot_file_permissions(home: Path | None = None) -> None:
    p = snapshot_path(home)
    if p.exists():
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    ar = auto_refresh_path(home)
    if ar.exists():
        try:
            os.chmod(ar, 0o600)
        except OSError:
            pass
