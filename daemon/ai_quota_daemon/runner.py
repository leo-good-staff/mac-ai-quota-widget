"""Concurrent quota refresh runner and background daemon loop."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import random
import signal
import sys
import threading
import time
from typing import TextIO

from .base import ChannelResult, ProviderPlugin
from .credentials import resolve_home, sanitize_error_text
from .providers import (
    AntigravityProvider,
    BailianProvider,
    CodexProvider,
    KimiProvider,
    MiniMaxProvider,
    WorkBuddyProvider,
)
from .scheduler import (
    FAST_INTERVAL_SEC,
    SLOW_INTERVAL_SEC,
    compute_next_interval,
    is_auto_refresh_enabled,
    is_screen_locked,
    should_run_scheduled_poll,
)
from .schema import SnapshotV2, utc_iso
from .store import (
    RefreshLockedError,
    acquire_refresh_lock,
    append_daemon_log,
    load_snapshot,
    merge_channel_results,
    save_snapshot,
)

_PROVIDER_ALIASES: dict[str, str] = {
    "bailian": "alibabatokenplan",
    "alibabatokenplan": "alibabatokenplan",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "agy-gemini": "antigravity",
    "agy-claude": "antigravity",
    "codex": "codex",
    "kimi": "kimi",
    "kimi-code": "kimi",
    "minimax": "minimax",
    "workbuddy": "workbuddy",
    "codebuddy": "workbuddy",
}


def default_plugins() -> tuple[ProviderPlugin, ...]:
    return (
        CodexProvider(),
        AntigravityProvider(),
        KimiProvider(),
        BailianProvider(),
        MiniMaxProvider(),
        WorkBuddyProvider(),
    )


def filter_plugins(
    plugins: Sequence[ProviderPlugin],
    provider_filter: str | None,
) -> list[ProviderPlugin]:
    if not provider_filter:
        return list(plugins)
    normalized = _PROVIDER_ALIASES.get(provider_filter.strip().casefold(), provider_filter.strip().casefold())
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


def _run_plugin(plugin: ProviderPlugin, home: Path) -> list[ChannelResult]:
    try:
        results = plugin.fetch(home, plugin.default_timeout)
        if not results:
            return [
                ChannelResult.failure(cid, "error", "parse", detected=True)
                for cid in plugin.channel_ids
            ]
        return results
    except Exception as exc:
        msg = sanitize_error_text(str(exc))
        return [
            ChannelResult.failure(cid, "error", "network", detected=True, detail=msg)
            for cid in plugin.channel_ids
        ]


def run_refresh(
    home: Path | None = None,
    *,
    provider_filter: str | None = None,
    stream: bool = False,
    out_stream: TextIO | None = None,
    plugins: Sequence[ProviderPlugin] | None = None,
    lock_timeout: float = 0.0,
    lock_checker: Callable[[], bool] | None = None,
) -> SnapshotV2:
    """Run a single concurrent refresh across all detected selected providers."""
    resolved_home = resolve_home(home)
    selected = filter_plugins(plugins or default_plugins(), provider_filter)
    target_stream = (out_stream or sys.stdout) if stream else None

    with acquire_refresh_lock(home, timeout=lock_timeout):
        auto_enabled = is_auto_refresh_enabled(home)
        screen_locked = bool(lock_checker()) if lock_checker is not None else is_screen_locked()

        detected_plugins: list[ProviderPlugin] = []
        undetected_results: list[ChannelResult] = []
        for plugin in selected:
            is_det = False
            try:
                is_det = bool(plugin.detect(resolved_home))
            except Exception:
                is_det = False
            if is_det:
                detected_plugins.append(plugin)
            else:
                for cid in plugin.channel_ids:
                    undetected_results.append(ChannelResult.not_configured(cid))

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
                )
                save_snapshot(snap, home)

        if detected_plugins:
            with ThreadPoolExecutor(max_workers=len(detected_plugins)) as pool:
                future_map = {
                    pool.submit(_run_plugin, plugin, resolved_home): plugin
                    for plugin in detected_plugins
                }
                for future in as_completed(future_map):
                    plugin = future_map[future]
                    try:
                        res_list = future.result()
                    except Exception as exc:
                        res_list = [
                            ChannelResult.failure(
                                cid,
                                "error",
                                "network",
                                detected=True,
                                detail=sanitize_error_text(str(exc)),
                            )
                            for cid in plugin.channel_ids
                        ]
                    all_results.extend(res_list)
                    if stream:
                        with write_lock:
                            existing = load_snapshot(home)
                            snap = merge_channel_results(
                                existing,
                                res_list,
                                auto_refresh_enabled=auto_enabled,
                                screen_locked=screen_locked,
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
    """Run periodic fast (300s ±25%) and slow (600s ±25%) polling loop."""
    stopper = stop_event or threading.Event()
    active_plugins = list(plugins or default_plugins())
    fast_plugins = [p for p in active_plugins if not p.slow]
    slow_plugins = [p for p in active_plugins if p.slow]

    if threading.current_thread() is threading.main_thread():
        def _handle_signal(_signum: int, _frame: object) -> None:
            stopper.set()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    append_daemon_log("daemon started", home)
    next_fast_due = 0.0
    next_slow_due = 0.0
    last_skip_reason: str | None = None

    while not stopper.is_set():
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
            try:
                snap = run_refresh(
                    home,
                    plugins=due_plugins,
                    lock_timeout=2.0,
                    lock_checker=lock_checker,
                )
                ok_cnt = sum(1 for ch in snap.channels if ch.status == "ok")
                append_daemon_log(
                    f"poll complete: providers={[p.provider_id for p in due_plugins]} ok={ok_cnt}",
                    home,
                )
            except RefreshLockedError:
                append_daemon_log("poll skipped: refresh-now.lock busy", home)
            except Exception as exc:
                append_daemon_log(f"poll error: {sanitize_error_text(str(exc))}", home)

            after = time.monotonic()
            if ran_fast:
                next_fast_due = after + compute_next_interval(FAST_INTERVAL_SEC, rng=rng)
            if ran_slow:
                next_slow_due = after + compute_next_interval(SLOW_INTERVAL_SEC, rng=rng)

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
