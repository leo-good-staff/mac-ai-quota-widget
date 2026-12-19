"""Codex provider plugin: direct ChatGPT wham/usage with optional local AO fallback."""

from __future__ import annotations

import json
import math
from pathlib import Path
import socket
import time
from typing import Any
import urllib.error
import urllib.request

from ..base import MONTH, WEEK, DAY, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import (
    codex_auth_path,
    find_ao_api_base,
    read_codex_auth,
    sanitize_error_text,
)
from ..schema import GaugeWindow, clamp_pct, to_utc_iso, utc_iso

WHAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"


def _classify_window(limit_window_seconds: Any, default_period: str, default_minutes: int) -> tuple[str, int]:
    if not isinstance(limit_window_seconds, bool) and isinstance(limit_window_seconds, (int, float)):
        secs = float(limit_window_seconds)
        if math.isfinite(secs) and secs > 0:
            minutes = max(1, int(round(secs / 60.0)))
            if secs <= 21600:
                return "5h", minutes
            if secs == 86400:
                return "日", minutes
            if secs <= 86400 * 10:
                return "周", minutes
            return "月", minutes
    return default_period, default_minutes


def _parse_wham_window(
    window: Any,
    *,
    default_period: str,
    default_minutes: int,
    now_ts: float,
) -> GaugeWindow | None:
    if not isinstance(window, dict):
        return None
    used = window.get("used_percent")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not math.isfinite(float(used)):
        return None
    used_f = float(used)
    if not (0.0 <= used_f <= 100.0):
        return None
    remaining = clamp_pct(100.0 - used_f)
    period, window_minutes = _classify_window(
        window.get("limit_window_seconds"), default_period, default_minutes
    )
    resets_at = to_utc_iso(window.get("reset_at"))
    if resets_at is None:
        ras = window.get("reset_after_seconds")
        if not isinstance(ras, bool) and isinstance(ras, (int, float)) and math.isfinite(float(ras)) and float(ras) > 0:
            resets_at = utc_iso(now_ts + float(ras))
    return GaugeWindow(
        period=period,
        window_minutes=window_minutes,
        remaining_pct=remaining,
        resets_at=resets_at,
    )


def _fetch_wham_direct(auth: dict[str, str], timeout: float) -> tuple[list[GaugeWindow] | None, str | None, str | None]:
    """Return (gauges, failure_status, error_code)."""
    headers = {
        "Authorization": f"Bearer {auth['access_token']}",
        "Accept": "application/json",
        "User-Agent": "CodexCLI/1.0",
    }
    if auth.get("account_id"):
        headers["ChatGPT-Account-Id"] = auth["account_id"]
    req = urllib.request.Request(WHAM_USAGE_URL, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return None, "auth_required", "auth_required"
        return None, "error", "network"
    except (TimeoutError, socket.timeout):
        return None, "timeout", "timeout"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return None, "timeout", "timeout"
        return None, "error", "network"
    except (ValueError, TypeError, OSError):
        return None, "error", "parse"

    if not isinstance(payload, dict):
        return None, "error", "parse"
    rate_limit = payload.get("rate_limit")
    if not isinstance(rate_limit, dict):
        return None, "error", "parse"

    now_ts = time.time()
    gauges: list[GaugeWindow] = []
    for key, def_period, def_mins in (
        ("primary_window", "5h", 300),
        ("secondary_window", "周", 10080),
    ):
        g = _parse_wham_window(
            rate_limit.get(key),
            default_period=def_period,
            default_minutes=def_mins,
            now_ts=now_ts,
        )
        if g is not None:
            gauges.append(g)

    if not gauges:
        return None, "error", "parse"
    return gauges, None, None


def _fetch_ao_fallback(base_url: str, timeout: float) -> tuple[list[GaugeWindow] | None, str | None, str | None]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{base_url}/api/v1/agents/codex/accounts", method="GET")
    try:
        with opener.open(req, timeout=min(timeout, 4.0)) as resp:
            data = json.load(resp)
    except (TimeoutError, socket.timeout):
        return None, "timeout", "timeout"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return None, "auth_required", "auth_required"
        return None, "error", "network"
    except Exception:
        return None, "error", "network"

    if not isinstance(data, dict):
        return None, "error", "parse"
    accounts = data.get("accounts") or []
    if not isinstance(accounts, list):
        return None, "error", "parse"

    has_top = "activeAccountId" in data
    active_id = data.get("activeAccountId") or None
    entry = None
    if active_id:
        for acc in accounts:
            if isinstance(acc, dict) and (acc.get("id") or acc.get("accountId") or acc.get("activeAccountId")) == active_id:
                entry = acc
                break
    elif not has_top:
        for acc in accounts:
            if isinstance(acc, dict) and acc.get("active"):
                entry = acc
                break

    if entry is None:
        return None, "auth_required", "auth_required"

    auth_state = ((entry.get("authentication") or {}).get("state") or "").lower()
    if auth_state and auth_state != "authorized":
        return None, "auth_required", "auth_required"

    cap = entry.get("capacity")
    if not isinstance(cap, dict):
        return None, "error", "parse"
    rem = cap.get("remainingPercent")
    if isinstance(rem, bool) or not isinstance(rem, (int, float)) or not math.isfinite(float(rem)):
        return None, "error", "parse"
    rem_f = float(rem)
    if not (0.0 <= rem_f <= 100.0):
        return None, "error", "parse"

    gauge = GaugeWindow(
        period="周",
        window_minutes=10080,
        remaining_pct=clamp_pct(rem_f),
        resets_at=to_utc_iso(cap.get("resetsAt")),
    )
    return [gauge], None, None


class CodexProvider(ProviderPlugin):
    provider_id = "codex"
    order = 10
    channels = (
        Channel("codex", "Codex", (MONTH, WEEK, DAY, FIVE_HOURS),
                "M 4.201 3.687;C 4.81 1.402 7.466 0.854 9.328 2.45;C 9.507 2.603 9.748 2.66 9.976 2.603;"
                "C 12.245 2.036 13.964 3.755 13.397 6.024;C 13.34 6.252 13.397 6.493 13.55 6.672;"
                "C 15.146 8.534 14.598 11.19 12.313 11.799;C 12.062 11.866 11.866 12.062 11.799 12.313;"
                "C 11.19 14.598 8.534 15.146 6.672 13.55;C 6.493 13.397 6.252 13.34 6.024 13.397;"
                "C 3.755 13.964 2.036 12.245 2.603 9.976;C 2.66 9.748 2.603 9.507 2.45 9.328;"
                "C 0.854 7.466 1.402 4.81 3.687 4.201;C 3.938 4.134 4.134 3.938 4.201 3.687;Z;"
                "M 2.799 3.313;L 3.313 2.799;C -0.083 3.705 -0.897 7.651 1.35 10.272;L 1.197 9.624;"
                "C 0.364 12.955 3.045 15.636 6.376 14.803;L 5.728 14.65;"
                "C 8.349 16.897 12.295 16.083 13.201 12.687;L 12.687 13.201;"
                "C 16.083 12.295 16.897 8.349 14.65 5.728;L 14.803 6.376;"
                "C 15.636 3.045 12.955 0.364 9.624 1.197;L 10.272 1.35;"
                "C 7.651 -0.897 3.705 -0.083 2.799 3.313;Z;M 4.506 6.416;L 5.906 8.416;L 5.906 7.584;"
                "L 4.506 9.584;C 4.276 9.912 4.356 10.364 4.684 10.594;"
                "C 5.012 10.824 5.464 10.744 5.694 10.416;L 7.094 8.416;"
                "C 7.269 8.166 7.269 7.834 7.094 7.584;L 5.694 5.584;"
                "C 5.464 5.256 5.012 5.176 4.684 5.406;C 4.356 5.636 4.276 6.088 4.506 6.416;Z;"
                "M 8.6 10.725;L 11 10.725;C 11.4 10.725 11.725 10.4 11.725 10;"
                "C 11.725 9.6 11.4 9.275 11 9.275;L 8.6 9.275;C 8.2 9.275 7.875 9.6 7.875 10;"
                "C 7.875 10.4 8.2 10.725 8.6 10.725;Z"),
    )
    display_name = "Codex"
    slow = False
    default_timeout = 15.0
    default_retries = 0

    def detect(self, home: Path) -> bool:
        if codex_auth_path(home).is_file():
            return True
        return find_ao_api_base(home) is not None

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        try:
            auth = read_codex_auth(home)
            direct_err: tuple[str, str] | None = None
            if auth is not None:
                gauges, status, code = _fetch_wham_direct(auth, timeout)
                if gauges:
                    return [ChannelResult.ok("codex", gauges)]
                direct_err = (status or "error", code or "network")
            elif codex_auth_path(home).is_file():
                direct_err = ("auth_required", "auth_required")

            ao_base = find_ao_api_base(home)
            if ao_base:
                gauges, status, code = _fetch_ao_fallback(ao_base, timeout)
                if gauges:
                    return [ChannelResult.ok("codex", gauges)]
                if direct_err is None:
                    direct_err = (status or "error", code or "network")

            st, ec = direct_err if direct_err is not None else ("auth_required", "auth_required")
            return [ChannelResult.failure("codex", st, ec, detected=True)]
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "codex",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
