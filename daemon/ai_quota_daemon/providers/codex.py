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

from ..base import ChannelResult, ProviderPlugin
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
    channel_ids = ("codex",)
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
