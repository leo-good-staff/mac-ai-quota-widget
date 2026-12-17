"""Read local widget snapshots without waiting indefinitely for macOS TCC."""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import threading
from typing import Any

NATIVE_SNAPSHOT_TIMEOUT_SEC = 2.0


def read_widget_snapshot(
    path: pathlib.Path, *, timeout: float | None = None
) -> dict[str, Any] | None:
    if "Group Containers" in path.parts and daemon_managed():
        return None

    def read() -> dict[str, Any] | None:
        try:
            root = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return root if isinstance(root, dict) else None

    if timeout is None:
        return read()

    result = None
    finished = threading.Event()

    def read_native() -> None:
        nonlocal result
        try:
            result = read()
        finally:
            finished.set()

    threading.Thread(target=read_native, name="widget-snapshot-read", daemon=True).start()
    return result if finished.wait(timeout) else None


PROVIDERS = {
    "codex": "codex", "agy-gemini": "agy-gemini", "agy-claude": "agy-claude",
    "kimi": "kimi-code", "alibabatokenplan": "bailian", "minimax": "minimax",
    "workbuddy": "codebuddy",
}


def daemon_installed(home: pathlib.Path) -> bool:
    return ((home / ".local/bin/ai-quota-daemon").is_file()
            and (home / "Library/LaunchAgents/tech.luban.ai-quota-daemon.plist").is_file())


def daemon_managed(home: pathlib.Path | None = None) -> bool:
    # Permissions do not change just because an observation becomes stale.
    return os.environ.get("AO_QUOTA_BRIDGE_FORCE_POLL") != "1" and daemon_installed(home or pathlib.Path.home())


def daemon_snapshot_path(home: pathlib.Path | None = None) -> pathlib.Path:
    override = os.environ.get("AI_QUOTA_SNAPSHOT_FILE", "").strip()
    if override:
        return pathlib.Path(override).expanduser()
    root = os.environ.get("AI_QUOTA_HOME", "").strip()
    base = pathlib.Path(root).expanduser() if root else (home or pathlib.Path.home()) / ".config/ai-quota-hud"
    return base / "quota-snapshot.json"


def snapshot_inputs(home: pathlib.Path) -> tuple[int | None, ...]:
    """Cheap invalidation for both bridges. Missing and newly created files differ."""
    state = home / ".ao/state"
    paths = (
        daemon_snapshot_path(home),
        pathlib.Path(os.environ.get("AO_POOL_PACING_CONFIG") or state / "quota-pacing.json").expanduser(),
        pathlib.Path(os.environ.get("AO_POOL_WATCHDOG_DIR") or state / "watchdogs").expanduser() / "_global.json",
        pathlib.Path(os.environ.get("AO_POOL_QUOTA_CACHE_V2_FILE") or state / "model-pool-quota.v2.json").expanduser(),
        pathlib.Path(os.environ.get("AO_POOL_ROTATION_FILE") or state / "model-pool-rotation.json").expanduser(),
    )
    stamps = []
    for path in paths:
        try:
            stamps.append(path.stat().st_mtime_ns)
        except OSError:
            stamps.append(None)
    return tuple(stamps)


def to_epoch_sec(ts_or_iso: Any) -> float | None:
    """将 Unix 秒/毫秒或 ISO-8601 字符串转为 Unix epoch 秒；无效或 epoch-0 返回 None。"""
    if isinstance(ts_or_iso, bool):
        return None
    if isinstance(ts_or_iso, (int, float)):
        if not 0 < ts_or_iso < 253402300800000:
            return None
        sec = ts_or_iso / 1000.0 if ts_or_iso > 1e11 else float(ts_or_iso)
        return round(sec, 3)
    if isinstance(ts_or_iso, str) and ts_or_iso.strip():
        s = ts_or_iso.strip()
        if s.startswith("1970-01-01"):
            return None
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            ts = dt.timestamp()
            return round(ts, 3) if math.isfinite(ts) and ts > 0 else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def read_daemon_snapshot(path: pathlib.Path, now: float, max_age: float) -> dict | None:
    root = read_widget_snapshot(path)
    if not root or root.get("schema_version") != 2 or not isinstance(root.get("channels"), list):
        return None
    generated = to_epoch_sec(root.get("generated_at"))
    if generated is None or not 0 <= now - generated <= max_age:
        return None
    return root


def _number(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def _credits(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    total, left, used = raw.get("total"), raw.get("remaining"), raw.get("used")
    if not (_number(total) and _number(left) and total > 0 and left <= total):
        return {}
    if not _number(used) or used > total:
        used = total - left
    return {"credits_total": total, "credits_remaining": left, "credits_used": used}


def daemon_quotas(path: pathlib.Path, now: float) -> dict[str, dict[str, Any]]:
    """Project only validated numeric fields. A new file can contain an old channel."""
    max_age = 30 * 60
    root = read_daemon_snapshot(path, now, max_age)
    if not root:
        return {}
    result = {}
    for row in root["channels"]:
        if not isinstance(row, dict) or row.get("status") != "ok" or row.get("detected") is False:
            continue
        key = row.get("id")
        if not isinstance(key, str) or key not in PROVIDERS:
            continue
        updated = to_epoch_sec(row.get("updated_at", root["generated_at"]))
        if updated is None or not 0 <= now - updated <= max_age:
            continue
        gauges = row.get("gauges")
        if not isinstance(gauges, list) or not gauges:
            continue
        if any(not isinstance(g, dict) or not _number(g.get("remaining_pct"))
               or g["remaining_pct"] > 100 for g in gauges):
            continue
        limiting = min(gauges, key=lambda g: g["remaining_pct"])
        week = next((g for g in gauges if g.get("period") == "周" or g.get("window_minutes") == 10080), None)
        month = next((g for g in gauges if g.get("period") == "月" or g.get("window_minutes") == 43200), None)
        cycle = week or month or {}
        provider = PROVIDERS[key]
        if provider in result and result[provider]["fetched_at"] >= updated:
            continue
        result[provider] = {
            "remaining_pct": limiting["remaining_pct"],
            "reset_at": to_epoch_sec(limiting.get("resets_at")),
            "cycle_period": "weekly" if week else "monthly" if month else None,
            "cycle_remaining_pct": cycle.get("remaining_pct"),
            "cycle_reset_at": to_epoch_sec(cycle.get("resets_at")),
            "monthly_remaining_pct": month["remaining_pct"] if month and key == "kimi" else None,
            "monthly_reset_at": to_epoch_sec(month.get("resets_at")) if month and key == "kimi" else None,
            "fetched_at": updated,
            **_credits(row.get("credits")),
        }
    return result
