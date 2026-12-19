"""Concurrent quota refresh runner and background daemon loop."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import json
from pathlib import Path
import random
import signal
import sys
import threading
import time
from typing import TextIO

from .base import ChannelResult, ProviderPlugin
from .config import (
    DaemonConfig,
    config_mtime_ns,
    load_daemon_config,
    provider_aliases,
)
from .credentials import resolve_home, sanitize_error_text
from .providers import builtin_plugins
from .scheduler import (
    compute_next_interval,
    is_auto_refresh_enabled,
    is_screen_locked,
    should_run_scheduled_poll,
)
from .schema import VALID_ERROR_CODES, VALID_STATUSES, SnapshotV2, to_utc_iso, utc_iso
from .store import (
    RefreshLockedError,
    acquire_refresh_lock,
    append_daemon_log,
    load_snapshot,
    merge_channel_results,
    save_snapshot,
)

DEFAULT_RETRY_DELAY_SEC = 3.0


@dataclass(frozen=True)
class PluginRunStats:
    """Per-provider timing and retry outcome for one refresh pass."""

    provider_id: str
    timeout_sec: float
    elapsed_sec: float
    retried: int
    timed_out: bool

    def summary(self) -> str:
        if self.timed_out:
            return f"{self.provider_id}=timeout({self.timeout_sec:.1f}s,retry={self.retried})"
        return f"{self.provider_id}={self.elapsed_sec:.1f}s"


def default_plugins() -> tuple[ProviderPlugin, ...]:
    return builtin_plugins()


def _split_lanes(
    active_plugins: Sequence[ProviderPlugin],
    cfg: DaemonConfig,
) -> tuple[list[ProviderPlugin], list[ProviderPlugin]]:
    fast: list[ProviderPlugin] = []
    slow: list[ProviderPlugin] = []
    for plugin in active_plugins:
        if cfg.lane_for(plugin.provider_id, default_slow=plugin.slow) == "slow":
            slow.append(plugin)
        else:
            fast.append(plugin)
    return fast, slow


def filter_plugins(
    plugins: Sequence[ProviderPlugin],
    provider_filter: str | None,
) -> list[ProviderPlugin]:
    if not provider_filter:
        return list(plugins)
    key = provider_filter.strip().casefold()
    normalized = provider_aliases(plugins).get(key, key)
    matched = [
        p
        for p in plugins
        if p.provider_id.casefold() == normalized
        or any(cid.casefold() == normalized for cid in p.channel_ids)
    ]
    if not matched:
        raise ValueError(f"unknown provider: {provider_filter}")
    return matched


def _emit_ndjson(stream: TextIO | None, payload: dict) -> None:
    if stream is None:
        return
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _fetch_once(plugin: ProviderPlugin, home: Path, timeout: float) -> list[ChannelResult]:
    try:
        results = plugin.fetch(home, timeout)
        # A fetch cannot publish data under another provider's ID. Missing
        # children fail independently and retain their own last good sample.
        if plugin.channels:
            clean = []
            for ch in plugin.channels:
                matches = [r for r in results or [] if isinstance(r, ChannelResult) and r.id == ch.id]
                row = matches[0] if len(matches) == 1 else None
                if (row and row.provider == plugin.provider_id and isinstance(row.detected, bool)
                        and isinstance(row.status, str) and row.status in VALID_STATUSES
                        and (row.error_code is None or isinstance(row.error_code, str))
                        and row.error_code in VALID_ERROR_CODES
                        and (row.updated_at is None or to_utc_iso(row.updated_at))):
                    row.name = ch.name
                    clean.append(row)
                else:
                    clean.append(ChannelResult.failure(ch.id, "error", "parse"))
            return clean
        if not results:
            return [
                ChannelResult.failure(
                    cid, "error", "parse", detected=True,
                    provider=plugin.provider_id,
                    name=plugin.channel_name(cid),
                )
                for cid in plugin.channel_ids
            ]
        return results
    except Exception as exc:
        msg = sanitize_error_text(str(exc))
        return [
            ChannelResult.failure(
                cid, "error", "network", detected=True, detail=msg,
                provider=plugin.provider_id,
                name=plugin.channel_name(cid),
            )
            for cid in plugin.channel_ids
        ]


def _is_timeout(results: Sequence[ChannelResult]) -> bool:
    return any(res.status == "timeout" for res in results)


def _run_plugin(
    plugin: ProviderPlugin,
    home: Path,
    *,
    timeout: float,
    retries: int,
    retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[list[ChannelResult], PluginRunStats]:
    """Fetch one provider, retrying with backoff while the provider keeps timing out."""
    started = time.monotonic()
    retried = 0
    results = _fetch_once(plugin, home, timeout)
    while _is_timeout(results) and retried < max(0, retries):
        retried += 1
        if retry_delay_sec > 0:
            sleep_fn(retry_delay_sec)
        results = _fetch_once(plugin, home, timeout)
    stats = PluginRunStats(
        provider_id=plugin.provider_id,
        timeout_sec=timeout,
        elapsed_sec=max(0.0, time.monotonic() - started),
        retried=retried,
        timed_out=_is_timeout(results),
    )
    return results, stats


def run_refresh(
    home: Path | None = None,
    *,
    provider_filter: str | None = None,
    stream: bool = False,
    out_stream: TextIO | None = None,
    plugins: Sequence[ProviderPlugin] | None = None,
    registry_plugins: Sequence[ProviderPlugin] | None = None,
    lock_timeout: float = 0.0,
    lock_checker: Callable[[], bool] | None = None,
    config: DaemonConfig | None = None,
    retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
    stats_out: dict[str, str] | None = None,
) -> SnapshotV2:
    """Run a single concurrent refresh across all detected selected providers.

    Timeouts and timeout-retries come from daemon-config.json, re-read on every
    call so a config change applies to the very next pass without a restart.
    """
    resolved_home = resolve_home(home)
    all_registered = list(registry_plugins or plugins or default_plugins())
    selected = filter_plugins(plugins or all_registered, provider_filter)
    target_stream = (out_stream or sys.stdout) if stream else None
    active_config = (
        config if config is not None else load_daemon_config(home, plugins=all_registered)
    )

    with acquire_refresh_lock(home, timeout=lock_timeout):
        auto_enabled = is_auto_refresh_enabled(home)
        screen_locked = bool(lock_checker()) if lock_checker is not None else is_screen_locked()

        detected_map: dict[str, bool] = {}
        detected_plugins: list[ProviderPlugin] = []
        undetected_results: list[ChannelResult] = []
        for plugin in selected:
            is_det = False
            try:
                is_det = bool(plugin.detect(resolved_home))
            except Exception:
                is_det = False
            detected_map[plugin.provider_id] = is_det
            if is_det:
                detected_plugins.append(plugin)
            else:
                for cid in plugin.channel_ids:
                    undetected_results.append(
                        ChannelResult.not_configured(
                            cid,
                            provider=plugin.provider_id,
                            name=plugin.channel_name(cid),
                        )
                    )

        registry_entries: list[dict[str, object]] = []
        for plugin in all_registered:
            if plugin.provider_id in detected_map:
                is_det = detected_map[plugin.provider_id]
            else:
                try:
                    is_det = bool(plugin.detect(resolved_home))
                except Exception:
                    is_det = False
            registry_entries.append(plugin.to_registry_entry(is_det))

        pending = [p.provider_id for p in detected_plugins]

        def progress():
            total = len(detected_plugins)
            return {"total": total, "done": total - len(pending), "pending": pending.copy()}

        if stream:
            _emit_ndjson(
                target_stream,
                {
                    "event": "start", **progress(),
                    "providers": [p.provider_id for p in detected_plugins],
                    "skipped": [p.provider_id for p in selected if p not in detected_plugins],
                    "ts": utc_iso(),
                },
            )

        write_lock = threading.Lock()
        all_results: list[ChannelResult] = list(undetected_results)

        if undetected_results and stream:
            with write_lock:
                existing = load_snapshot(home)
                snap = merge_channel_results(
                    existing,
                    undetected_results,
                    auto_refresh_enabled=auto_enabled,
                    screen_locked=screen_locked,
                    provider_registry=registry_entries,
                )
                save_snapshot(snap, home)

        if detected_plugins:
            with ThreadPoolExecutor(max_workers=len(detected_plugins)) as pool:
                future_map = {
                    pool.submit(
                        _run_plugin,
                        plugin,
                        resolved_home,
                        timeout=active_config.timeout_for(
                            plugin.provider_id, default_timeout=plugin.default_timeout
                        ),
                        retries=active_config.retries_for(
                            plugin.provider_id, default_retries=plugin.default_retries
                        ),
                        retry_delay_sec=retry_delay_sec,
                        sleep_fn=sleep_fn,
                    ): plugin
                    for plugin in detected_plugins
                }
                for future in as_completed(future_map):
                    plugin = future_map[future]
                    try:
                        res_list, stats = future.result()
                    except Exception as exc:
                        res_list = [
                            ChannelResult.failure(
                                cid,
                                "error",
                                "network",
                                detected=True,
                                detail=sanitize_error_text(str(exc)),
                                provider=plugin.provider_id,
                                name=plugin.channel_name(cid),
                            )
                            for cid in plugin.channel_ids
                        ]
                        stats = PluginRunStats(
                            provider_id=plugin.provider_id,
                            timeout_sec=active_config.timeout_for(
                                plugin.provider_id, default_timeout=plugin.default_timeout
                            ),
                            elapsed_sec=0.0,
                            retried=0,
                            timed_out=False,
                        )
                    if stats_out is not None:
                        stats_out[plugin.provider_id] = stats.summary()
                    all_results.extend(res_list)
                    if stream:
                        with write_lock:
                            existing = load_snapshot(home)
                            snap = merge_channel_results(
                                existing,
                                res_list,
                                auto_refresh_enabled=auto_enabled,
                                screen_locked=screen_locked,
                                provider_registry=registry_entries,
                            )
                            save_snapshot(snap, home)
                        cids = {r.id for r in res_list}
                        ch_dicts = [ch.to_dict() for ch in snap.channels if ch.id in cids]
                        pending.remove(plugin.provider_id)
                        _emit_ndjson(
                            target_stream,
                            {
                                "event": "provider", **progress(),
                                "provider": plugin.provider_id,
                                "channels": ch_dicts,
                                "ts": utc_iso(),
                            },
                        )

        with write_lock:
            existing = load_snapshot(home)
            final_snap = merge_channel_results(
                existing,
                all_results if not stream else [],
                auto_refresh_enabled=is_auto_refresh_enabled(home),
                screen_locked=screen_locked,
                provider_registry=registry_entries,
            )
            save_snapshot(final_snap, home)

        if stream:
            _emit_ndjson(
                target_stream,
                {
                    "event": "done", "ok": True, **progress(),
                    "generated_at": final_snap.generated_at,
                    "channels": [ch.to_dict() for ch in final_snap.channels],
                    "ts": utc_iso(),
                },
            )
        return final_snap


def update_auto_refresh_metadata(home: Path | None, *, screen_locked: bool) -> None:
    try:
        with acquire_refresh_lock(home, timeout=0.1):
            _update_auto_refresh_metadata(home, enabled=is_auto_refresh_enabled(home), screen_locked=screen_locked)
    except RefreshLockedError:
        # The active refresh re-reads this setting before committing its snapshot.
        pass


def _update_auto_refresh_metadata(home: Path | None, *, enabled: bool, screen_locked: bool) -> None:
    snap = load_snapshot(home)
    if snap is None:
        return
    if snap.auto_refresh == {"enabled": enabled, "screen_locked": screen_locked}:
        return
    snap.auto_refresh = {"enabled": enabled, "screen_locked": screen_locked}
    save_snapshot(snap, home)


def run_daemon(
    home: Path | None = None,
    *,
    plugins: Sequence[ProviderPlugin] | None = None,
    rng: random.Random | None = None,
    lock_checker: Callable[[], bool] | None = None,
    stop_event: threading.Event | None = None,
    once: bool = False,
) -> int:
    """Run the periodic fast/slow polling loop with hot-reloadable intervals.

    Intervals, per-provider timeouts and timeout retries come from
    daemon-config.json and are re-read while the loop waits, so a config change
    takes effect without restarting the LaunchAgent.
    """
    stopper = stop_event or threading.Event()
    active_plugins = list(plugins or default_plugins())

    if threading.current_thread() is threading.main_thread():
        def _handle_signal(_signum: int, _frame: object) -> None:
            stopper.set()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    append_daemon_log("daemon started", home)
    next_fast_due = 0.0
    next_slow_due = 0.0
    last_fast_at: float | None = None
    last_slow_at: float | None = None
    last_skip_reason: str | None = None
    config = load_daemon_config(home, plugins=active_plugins)
    fast_plugins, slow_plugins = _split_lanes(active_plugins, config)
    config_stamp = (config_mtime_ns(home), config.fingerprint())

    while not stopper.is_set():
        # Hot reload: daemon-config.json is re-read on every loop pass (at most
        # every 5s), so interval or lane changes take effect without a restart.
        current = load_daemon_config(home, plugins=active_plugins)
        stamp = (config_mtime_ns(home), current.fingerprint())
        if stamp != config_stamp:
            previous = config
            config = current
            config_stamp = stamp
            now = time.monotonic()
            new_fast, new_slow = _split_lanes(active_plugins, current)
            if (
                [p.provider_id for p in new_fast] != [p.provider_id for p in fast_plugins]
                or [p.provider_id for p in new_slow] != [p.provider_id for p in slow_plugins]
            ):
                fast_plugins, slow_plugins = new_fast, new_slow
                slow_ids = ", ".join(p.provider_id for p in slow_plugins)
                append_daemon_log(f"hot reload: provider lanes updated (slow=[{slow_ids}])", home)
            if (
                fast_plugins
                and last_fast_at is not None
                and current.fast_interval_sec != previous.fast_interval_sec
            ):
                next_fast_due = last_fast_at + compute_next_interval(current.fast_interval_sec, rng=rng)
                append_daemon_log(
                    f"hot reload: fast_interval {previous.fast_interval_sec:g}s -> "
                    f"{current.fast_interval_sec:g}s "
                    f"(next fast poll in {max(0.0, next_fast_due - now):.1f}s)",
                    home,
                )
            if (
                slow_plugins
                and last_slow_at is not None
                and current.slow_interval_sec != previous.slow_interval_sec
            ):
                next_slow_due = last_slow_at + compute_next_interval(current.slow_interval_sec, rng=rng)
                append_daemon_log(
                    f"hot reload: slow_interval {previous.slow_interval_sec:g}s -> "
                    f"{current.slow_interval_sec:g}s "
                    f"(next slow poll in {max(0.0, next_slow_due - now):.1f}s)",
                    home,
                )
            if (current.provider_timeouts, current.provider_retries) != (
                previous.provider_timeouts,
                previous.provider_retries,
            ):
                append_daemon_log("hot reload: provider timeouts/retries updated", home)

        allowed, reason, locked = should_run_scheduled_poll(home, lock_checker=lock_checker)
        if not allowed:
            update_auto_refresh_metadata(home, screen_locked=locked)
            if reason != last_skip_reason:
                append_daemon_log(f"scheduled poll skipped: {reason}", home)
                last_skip_reason = reason
            if once:
                break
            stopper.wait(timeout=5.0)
            continue

        last_skip_reason = None
        now = time.monotonic()
        due_plugins: list[ProviderPlugin] = []
        ran_fast = False
        ran_slow = False
        if fast_plugins and now >= next_fast_due:
            due_plugins.extend(fast_plugins)
            ran_fast = True
        if slow_plugins and now >= next_slow_due:
            due_plugins.extend(slow_plugins)
            ran_slow = True

        if due_plugins:
            stats: dict[str, str] = {}
            try:
                snap = run_refresh(
                    home,
                    plugins=due_plugins,
                    registry_plugins=active_plugins,
                    lock_timeout=2.0,
                    lock_checker=lock_checker,
                    config=config,
                    stats_out=stats,
                )
                ok_cnt = sum(1 for ch in snap.channels if ch.status == "ok")
                timing = ", ".join(stats[key] for key in sorted(stats))
                append_daemon_log(
                    f"poll complete: providers={[p.provider_id for p in due_plugins]} "
                    f"ok={ok_cnt} timing=[{timing}]",
                    home,
                )
            except RefreshLockedError:
                append_daemon_log("poll skipped: refresh-now.lock busy", home)
            except Exception as exc:
                append_daemon_log(f"poll error: {sanitize_error_text(str(exc))}", home)

            after = time.monotonic()
            if ran_fast:
                last_fast_at = after
                next_fast_due = after + compute_next_interval(config.fast_interval_sec, rng=rng)
            if ran_slow:
                last_slow_at = after
                next_slow_due = after + compute_next_interval(config.slow_interval_sec, rng=rng)

        if once:
            break

        next_due_candidates = []
        if fast_plugins:
            next_due_candidates.append(next_fast_due)
        if slow_plugins:
            next_due_candidates.append(next_slow_due)
        wait_sec = max(0.5, min(next_due_candidates) - time.monotonic()) if next_due_candidates else 5.0
        stopper.wait(timeout=min(wait_sec, 5.0))

    append_daemon_log("daemon stopped", home)
    return 0
