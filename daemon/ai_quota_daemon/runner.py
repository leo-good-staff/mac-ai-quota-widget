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

from .account_registry import active_index, read_local_members
from .account_runtime import AccountBatch, RevocationError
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
    LaneState,
    is_auto_refresh_enabled,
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


def _reconcile_lanes(config, assignments, states, last_poll, rng):
    members = {}
    for pid, lane_id in assignments.items():
        members.setdefault(lane_id, []).append(pid)
    active = {}
    for lane in config.polling_lanes:
        if lane.id not in members:
            continue
        state = states.get(lane.id)
        if state is None:
            state = LaneState(lane.interval_sec)
            if all(pid in last_poll for pid in members[lane.id]):
                state.schedule(min(last_poll[p] for p in members[lane.id]), rng)
        else:
            state.interval_sec = lane.interval_sec
            if any(pid not in last_poll for pid in members[lane.id]):
                state.last_at = None
        active[lane.id] = state
    return active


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


def _fetch_once(plugin: ProviderPlugin, home: Path, timeout: float, batch: AccountBatch | None) -> list[ChannelResult]:
    try:
        results = batch.fetch(plugin, timeout) if batch else plugin.fetch(home, timeout)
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
    except RevocationError:
        raise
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
    batch: AccountBatch | None = None,
    retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[list[ChannelResult], PluginRunStats]:
    """Fetch one provider, retrying with backoff while the provider keeps timing out."""
    started = time.monotonic()
    retried = 0
    results = _fetch_once(plugin, home, timeout, batch)
    while _is_timeout(results) and retried < max(0, retries):
        retried += 1
        if retry_delay_sec > 0:
            sleep_fn(retry_delay_sec)
        results = _fetch_once(plugin, home, timeout, batch)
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
    account: str | None = None,
    stream: bool = False,
    out_stream: TextIO | None = None,
    plugins: Sequence[ProviderPlugin] | None = None,
    registry_plugins: Sequence[ProviderPlugin] | None = None,
    lock_timeout: float = 0.0,
    lock_checker: Callable[[], bool] | None = None,
    config: DaemonConfig | None = None,
    scheduled: bool = False,
    retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC,
    sleep_fn: Callable[[float], None] = time.sleep,
    stats_out: dict[str, str] | None = None,
) -> SnapshotV2 | None:
    """Run a single concurrent refresh across all detected selected providers.

    Timeouts and timeout-retries come from daemon-config.json, re-read on every
    call so a config change applies to the very next pass without a restart.
    """
    resolved_home = resolve_home(home)
    all_registered = list(registry_plugins or plugins or default_plugins())
    selected = filter_plugins(plugins or all_registered, provider_filter)
    target_stream = (out_stream or sys.stdout) if stream else None
    with acquire_refresh_lock(home, timeout=lock_timeout):
        allowed, reason, screen_locked = should_run_scheduled_poll(home, lock_checker=lock_checker)
        auto_enabled = reason != "auto_refresh_disabled"
        if scheduled and not allowed:
            _update_auto_refresh_metadata(home, enabled=auto_enabled, screen_locked=screen_locked)
            return None
        active_config = config or load_daemon_config(home, plugins=all_registered)

        write_lock = threading.Lock()
        batch = AccountBatch(resolved_home, refresh=not scheduled, account=account, snapshot_lock=write_lock)
        selected = batch.select(selected, active_config)
        managed = {p.provider_id for p in selected if batch.enabled(p)}
        detected_map: dict[str, bool] = {}
        detected_plugins: list[ProviderPlugin] = []
        undetected_results: list[ChannelResult] = []
        for plugin in selected:
            is_det = False
            try:
                is_det = plugin.provider_id in managed or bool(plugin.detect(resolved_home))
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

        def _active_accounts_map() -> dict[str, dict[str, dict[str, object]] | None]:
            out: dict[str, dict[str, dict[str, object]] | None] = {}
            for p in all_registered:
                if getattr(p, "account_adapter", None) is not None:
                    members, err = read_local_members(resolved_home, p.provider_id)
                    if not err and members is not None:
                        out[p.provider_id] = active_index(members)
            return out

        def _build_registry_entries(existing_snap: SnapshotV2 | None) -> list[dict[str, object]]:
            entries: list[dict[str, object]] = []
            for plugin in all_registered:
                if plugin.provider_id in detected_map:
                    is_det = detected_map[plugin.provider_id]
                else:
                    try:
                        is_det = plugin.provider_id in managed or bool(plugin.detect(resolved_home))
                    except Exception:
                        is_det = False
                if plugin.channels:
                    caps = (
                        batch.capabilities_for(plugin, existing_snapshot=existing_snap)
                        if batch.enabled(plugin)
                        else plugin.account_capabilities(resolved_home)
                    )
                    entries.append(plugin.to_registry_entry(is_det, capabilities_override=caps))
                else:
                    entries.append(plugin.to_registry_entry(is_det))
            return entries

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

        all_results: list[ChannelResult] = list(undetected_results)

        if undetected_results and stream:
            with write_lock:
                if batch.revocation_error is not None:
                    raise batch.revocation_error
                existing = load_snapshot(home)
                registry_entries = _build_registry_entries(existing)
                snap = merge_channel_results(
                    existing,
                    undetected_results,
                    auto_refresh_enabled=auto_enabled,
                    screen_locked=screen_locked,
                    provider_registry=registry_entries,
                    active_accounts_by_provider=_active_accounts_map(),
                )
                save_snapshot(snap, home)

        if detected_plugins:
            with ThreadPoolExecutor(max_workers=len(detected_plugins)) as pool:
                future_map = {
                    pool.submit(
                        _run_plugin,
                        plugin,
                        resolved_home,
                        batch=batch if plugin.provider_id in managed else None,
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
                    except RevocationError:
                        raise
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
                    if account is not None and provider_filter:
                        channel = provider_filter.strip().casefold()
                        if channel in plugin.channel_ids:
                            res_list = [r for r in res_list if r.id == channel]
                    all_results.extend(res_list)
                    if stream:
                        with write_lock:
                            if batch.revocation_error is not None:
                                raise batch.revocation_error
                            existing = load_snapshot(home)
                            registry_entries = _build_registry_entries(existing)
                            snap = merge_channel_results(
                                existing,
                                res_list,
                                auto_refresh_enabled=auto_enabled,
                                screen_locked=screen_locked,
                                provider_registry=registry_entries,
                                active_accounts_by_provider=_active_accounts_map(),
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
            if batch.revocation_error is not None:
                raise batch.revocation_error
            existing = load_snapshot(home)
            registry_entries = _build_registry_entries(existing)
            final_snap = merge_channel_results(
                existing,
                all_results if not stream else [],
                auto_refresh_enabled=is_auto_refresh_enabled(home),
                screen_locked=screen_locked,
                provider_registry=registry_entries,
                active_accounts_by_provider=_active_accounts_map(),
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
    """Run the periodic multi-lane polling loop with hot-reloadable intervals.

    Intervals, per-provider timeouts and timeout retries come from
    daemon-config.json and are re-read while the loop waits, so a config change
    takes effect without restarting the LaunchAgent.
    """
    stopper = stop_event or threading.Event()
    active_plugins = list({p.provider_id: p for p in (plugins or default_plugins())}.values())

    if threading.current_thread() is threading.main_thread():
        def _handle_signal(_signum: int, _frame: object) -> None:
            stopper.set()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    append_daemon_log("daemon started", home)
    states: dict[str, LaneState] = {}
    last_poll: dict[str, float] = {}
    assignments: dict[str, str] = {}
    last_skip_reason = None
    config_stamp = None

    while not stopper.is_set():
        config = load_daemon_config(home, plugins=active_plugins)
        stamp = (config_mtime_ns(home), config.fingerprint())
        if stamp != config_stamp:
            assignments = {p.provider_id: config.lane_for(p.provider_id, p.slow) for p in active_plugins}
            states = _reconcile_lanes(config, assignments, states, last_poll, rng)
            if config_stamp is not None:
                intervals = {k: v.interval_sec for k, v in states.items()}
                append_daemon_log(f"hot reload: intervals={intervals} providers={assignments}", home)
            config_stamp = stamp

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
        due = {key for key, state in states.items() if now >= state.next_due}
        if due:
            due_plugins = [p for p in active_plugins if assignments[p.provider_id] in due]
            stats: dict[str, str] = {}
            try:
                snap = run_refresh(
                    home, plugins=due_plugins, registry_plugins=active_plugins,
                    lock_timeout=2.0, lock_checker=lock_checker, config=config,
                    stats_out=stats, scheduled=True,
                )
            except Exception as exc:
                # No completed batch. Back off only these lanes, preserving the cycle.
                after = time.monotonic()
                for key in due:
                    states[key].retry_at = after + 10.0
                message = ("poll skipped: refresh-now.lock busy" if isinstance(exc, RefreshLockedError)
                           else f"poll error: {sanitize_error_text(str(exc))}")
                append_daemon_log(message, home)
            else:
                if snap is not None:
                    after = time.monotonic()
                    for plugin in due_plugins:
                        last_poll[plugin.provider_id] = after
                    for key, state in states.items():
                        if key in due:
                            state.schedule(after, rng)
                    ok_cnt = sum(1 for ch in snap.channels if ch.status == "ok")
                    timing = ", ".join(stats[key] for key in sorted(stats))
                    append_daemon_log(
                        f"poll complete: providers={[p.provider_id for p in due_plugins]} "
                        f"ok={ok_cnt} timing=[{timing}]", home,
                    )
            if once:
                break
            # Immediately recheck config and deadlines crossed during synchronous I/O.
            continue

        if once:
            break
        wait_sec = min((s.next_due - now for s in states.values()), default=5.0)
        stopper.wait(timeout=min(wait_sec, 5.0))

    append_daemon_log("daemon stopped", home)
    return 0
