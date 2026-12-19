"""Bailian Token Plan provider plugin (`bl console call` with `bl usage` fallback)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
from typing import Any

from ..base import MONTH, WEEK, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import find_executable, sanitize_error_text
from ..schema import CreditsInfo, GaugeWindow, clamp_pct, to_utc_iso

BAILIAN_CONSOLE_USAGE_API = "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage"
_BAILIAN_WINDOWS: tuple[tuple[str, str, int, str], ...] = (
    ("per1MonthPercentage", "月", 43200, "per1MonthResetTime"),
    ("per1WeekPercentage", "周", 10080, "per1WeekResetTime"),
    ("per5HourPercentage", "5h", 300, "per5HourResetTime"),
)
_AUTH_KEYWORDS = (
    "unauthorized",
    "unauthenticated",
    "login",
    "token expired",
    "not logged in",
    "auth",
)


def _find_usage_node(node: Any) -> dict[str, Any] | None:
    if isinstance(node, dict):
        if node.get("per1MonthPercentage") is not None or node.get("per1MonthTotalCredits") is not None:
            return node
        for val in node.values():
            found = _find_usage_node(val)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_usage_node(item)
            if found is not None:
                return found
    return None


def _parse_windows(node: dict[str, Any]) -> tuple[list[GaugeWindow], bool]:
    gauges: list[GaugeWindow] = []
    for pct_key, period, mins, reset_key in _BAILIAN_WINDOWS:
        if pct_key not in node or node[pct_key] is None:
            continue
        raw = node[pct_key]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return [], True
        val = float(raw)
        if not math.isfinite(val) or val < 0:
            return [], True
        used_pct = val * 100.0 if val <= 1.0 else val
        if used_pct > 100.0:
            return [], True
        gauges.append(
            GaugeWindow(
                period=period,
                window_minutes=mins,
                remaining_pct=clamp_pct(100.0 - used_pct),
                resets_at=to_utc_iso(node.get(reset_key)),
            )
        )
    return gauges, False


def _parse_credits(node: dict[str, Any]) -> CreditsInfo | None:
    raw_total = node.get("per1MonthTotalCredits")
    raw_used = node.get("per1MonthUsedCredits")
    if isinstance(raw_total, bool) or isinstance(raw_used, bool):
        return None
    if not isinstance(raw_total, (int, float)) or not isinstance(raw_used, (int, float)):
        return None
    total = float(raw_total)
    used = float(raw_used)
    if not (math.isfinite(total) and math.isfinite(used)) or total <= 0:
        return None
    remaining = max(0.0, total - used)
    return CreditsInfo(total=total, used=used, remaining=remaining, unit="分")


class BailianProvider(ProviderPlugin):
    provider_id = "alibabatokenplan"
    order = 40
    aliases = ('bailian',)
    channels = (
        Channel("alibabatokenplan", "百炼", (MONTH, WEEK, FIVE_HOURS),
                "M 5.9 2.6;L 4.7 4.6;L 2.3 5;L 2.3 11;L 4.7 11.4;L 5.9 13.4;L 1.6 13.4;Q 0 13.4 0 11.8;"
                "L 0 4.2;Q 0 2.6 1.6 2.6;Z;M 10.1 13.4;L 11.3 11.4;L 13.7 11;L 13.7 5;L 11.3 4.6;"
                "L 10.1 2.6;L 14.4 2.6;Q 16 2.6 16 4.2;L 16 11.8;Q 16 13.4 14.4 13.4;Z;M 5 7;L 11 7;"
                "L 11 9;L 5 9;Z"),
    )
    display_name = "百炼"
    slow = False
    default_timeout = 30.0
    default_retries = 0

    def detect(self, home: Path) -> bool:
        return find_executable("bl", home, env_var="BL_BIN") is not None

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        bl_bin = find_executable("bl", home, env_var="BL_BIN")
        if bl_bin is None:
            return [ChannelResult.not_configured("alibabatokenplan")]

        try:
            # 1. Primary path: console call (yields both percentages and exact credits).
            try:
                cp = subprocess.run(
                    [
                        str(bl_bin),
                        "console",
                        "call",
                        "--api",
                        BAILIAN_CONSOLE_USAGE_API,
                        "--data",
                        "{}",
                        "--output",
                        "json",
                        "--quiet",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                if cp.returncode == 0 and cp.stdout.strip():
                    parsed = json.loads(cp.stdout)
                    node = _find_usage_node(parsed)
                    if node is not None:
                        gauges, bad = _parse_windows(node)
                        if not bad and gauges:
                            credits = _parse_credits(node)
                            return [ChannelResult.ok("alibabatokenplan", gauges, credits=credits)]
            except subprocess.TimeoutExpired:
                pass
            except Exception:
                pass

            # 2. Fallback path: `bl usage token-plan --output json`.
            try:
                cp2 = subprocess.run(
                    [str(bl_bin), "usage", "token-plan", "--output", "json"],
                    capture_output=True,
                    text=True,
                    timeout=min(timeout, 15.0),
                )
            except subprocess.TimeoutExpired:
                return [ChannelResult.failure("alibabatokenplan", "timeout", "timeout", detected=True)]

            if cp2.returncode != 0:
                combined = f"{cp2.stderr}\n{cp2.stdout}".casefold()
                if any(kw in combined for kw in _AUTH_KEYWORDS):
                    return [ChannelResult.failure("alibabatokenplan", "auth_required", "auth_required", detected=True)]
                return [ChannelResult.failure("alibabatokenplan", "error", "network", detected=True)]

            try:
                d = json.loads(cp2.stdout)
            except ValueError:
                return [ChannelResult.failure("alibabatokenplan", "error", "parse", detected=True)]

            if not isinstance(d, dict) or not d.get("hasQuotaData"):
                return [ChannelResult.failure("alibabatokenplan", "error", "parse", detected=True)]

            gauges, bad = _parse_windows(d)
            if bad or not gauges:
                return [ChannelResult.failure("alibabatokenplan", "error", "parse", detected=True)]
            return [ChannelResult.ok("alibabatokenplan", gauges, credits=_parse_credits(d))]
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "alibabatokenplan",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
