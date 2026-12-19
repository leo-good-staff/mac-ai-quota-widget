"""Kimi provider plugin: api.kimi.com/coding/v1/usages with OAuth auto-renewal."""

from __future__ import annotations

import base64
import fcntl
import json
import math
import os
from pathlib import Path
import platform
import socket
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from ..base import MONTH, WEEK, DAY, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import (
    atomic_write_json,
    ensure_private_dir,
    find_kimi_credentials,
    get_config_dir,
    read_json_dict,
    resolve_kimi_web_auth,
    sanitize_error_text,
)
from ..schema import GaugeWindow, clamp_pct, parse_iso_or_epoch, sort_and_dedupe_gauges, to_utc_iso

KIMI_USAGE_URL = "https://api.kimi.com/coding/v1/usages"
KIMI_OAUTH_TOKEN_URL = "https://auth.kimi.com/api/oauth/token"
KIMI_OAUTH_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
KIMI_WEB_USAGE_URL = "https://www.kimi.com/apiv2/kimi.gateway.billing.v1.BillingService/GetUsages"


def _jwt_subject(token: str) -> str | None:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        if not isinstance(payload, dict):
            return None
        uid = payload.get("user_id") or payload.get("sub")
        return str(uid) if uid is not None else None
    except Exception:
        return None


def refresh_kimi_oauth_token(
    cred_path: Path,
    *,
    expected_token: str,
    timeout: float = 8.0,
) -> tuple[str | None, bool]:
    """Refresh Kimi OAuth token with flock + atomic 0600 writeback.

    Returns (new_access_token, auth_failed).
    """
    ensure_private_dir(cred_path.parent)
    lock_file = cred_path.with_name(f".{cred_path.name}.refresh.lock")
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.chmod(lock_file, 0o600)
        except OSError:
            pass
        deadline = time.monotonic() + min(timeout, 6.0)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return None, False
                time.sleep(0.05)

        try:
            creds = read_json_dict(cred_path)
            if not creds:
                return None, True
            current = creds.get("access_token")
            if not isinstance(current, str) or not current.strip():
                return None, True
            if current.strip() != expected_token.strip():
                return current.strip(), False

            refresh_tok = creds.get("refresh_token")
            if not isinstance(refresh_tok, str) or not refresh_tok.strip():
                return None, True

            body = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_tok.strip(),
                    "client_id": KIMI_OAUTH_CLIENT_ID,
                }
            ).encode("ascii")
            req = urllib.request.Request(
                KIMI_OAUTH_TOKEN_URL,
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    payload = json.load(resp)
            except urllib.error.HTTPError as exc:
                return None, exc.code in (400, 401, 403)
            except Exception:
                return None, False

            if not isinstance(payload, dict):
                return None, False
            new_access = payload.get("access_token")
            rotated = payload.get("refresh_token") or refresh_tok
            lifetime = payload.get("expires_in")
            if (
                not isinstance(new_access, str)
                or not new_access.strip()
                or not isinstance(rotated, str)
                or not rotated.strip()
                or isinstance(lifetime, bool)
                or not isinstance(lifetime, (int, float))
                or not math.isfinite(float(lifetime))
                or float(lifetime) <= 0
            ):
                return None, False

            prev_uid = _jwt_subject(current)
            new_uid = _jwt_subject(new_access)
            if prev_uid and new_uid and prev_uid != new_uid:
                return None, True

            updated = {
                **creds,
                "access_token": new_access.strip(),
                "refresh_token": rotated.strip(),
                "expires_in": lifetime,
                "expires_at": time.time() + float(lifetime),
            }
            atomic_write_json(cred_path, updated, mode=0o600)
            return new_access.strip(), False
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def _ratio_to_gauge(
    entry: Any,
    period: str,
    window_minutes: int,
) -> GaugeWindow | None:
    if not isinstance(entry, dict):
        return None
    rem_pct: float | None = None
    if entry.get("used_ratio") is not None:
        raw = entry.get("used_ratio")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        f = float(raw)
        if not math.isfinite(f) or not (0.0 <= f <= 1.0):
            return None
        rem_pct = clamp_pct((1.0 - f) * 100.0)
    elif entry.get("remaining_ratio") is not None:
        raw = entry.get("remaining_ratio")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        f = float(raw)
        if not math.isfinite(f) or not (0.0 <= f <= 1.0):
            return None
        rem_pct = clamp_pct(f * 100.0)
    else:
        return None
    reset = to_utc_iso(entry.get("reset_time") or entry.get("resetTime") or entry.get("resets_at"))
    return GaugeWindow(
        period=period,
        window_minutes=window_minutes,
        remaining_pct=rem_pct,
        resets_at=reset,
    )


def _parse_kimi_usages_payload(payload: Any) -> list[GaugeWindow]:
    if not isinstance(payload, dict):
        return []
    by_period: dict[str, GaugeWindow] = {}

    usages = payload.get("usages")
    if isinstance(usages, dict):
        for key, period, mins in (
            ("limit_30d", "月", 43200),
            ("limit_1m", "月", 43200),
            ("limit_monthly", "月", 43200),
            ("monthly", "月", 43200),
            ("limit_7d", "周", 10080),
            ("limit_5h", "5h", 300),
        ):
            if period in by_period:
                continue
            g = _ratio_to_gauge(usages.get(key), period, mins)
            if g is not None:
                by_period[period] = g

    limits = payload.get("limits")
    if isinstance(limits, list):
        for item in limits:
            if not isinstance(item, dict):
                continue
            win = item.get("window") or {}
            detail = item.get("detail") or {}
            if not isinstance(win, dict) or not isinstance(detail, dict):
                continue
            dur = win.get("duration")
            unit = str(win.get("timeUnit") or "").upper()
            if isinstance(dur, bool) or not isinstance(dur, (int, float)) or dur <= 0:
                continue
            minutes = int(round(float(dur) * (1440 if "DAY" in unit else 60 if "HOUR" in unit else 1)))
            if minutes <= 360:
                period = "5h"
            elif minutes == 1440:
                period = "日"
            elif minutes <= 14400:
                period = "周"
            else:
                period = "月"
            if period in by_period:
                continue
            try:
                limit_v = float(detail.get("limit"))
                rem_v = float(detail.get("remaining"))
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(limit_v) and math.isfinite(rem_v)) or limit_v <= 0:
                continue
            by_period[period] = GaugeWindow(
                period=period,
                window_minutes=minutes,
                remaining_pct=clamp_pct(rem_v / limit_v * 100.0),
                resets_at=to_utc_iso(detail.get("resetTime") or detail.get("reset_time")),
            )

    primary = payload.get("usage")
    if isinstance(primary, dict):
        reset = to_utc_iso(primary.get("resetTime") or primary.get("reset_time"))
        try:
            limit = float(primary["limit"])
            remaining = (float(primary["remaining"]) if "remaining" in primary
                         else limit - float(primary["used"]))
        except (KeyError, TypeError, ValueError):
            limit = remaining = 0
        if limit > 0 and math.isfinite(limit) and math.isfinite(remaining):
            # Some plans mirror the weekly window in usage, rounded a second apart.
            week = by_period.get("周")
            if week is None:
                by_period["周"] = GaugeWindow("周", 10080, clamp_pct(remaining / limit * 100), reset)
            elif "月" not in by_period:
                a, b = parse_iso_or_epoch(reset), parse_iso_or_epoch(week.resets_at)
                if (a and b and abs(a - b) > 2) or (not usages and not (a and b)):
                    by_period["月"] = GaugeWindow("月", 43200, clamp_pct(remaining / limit * 100), reset)

    return sort_and_dedupe_gauges(list(by_period.values()), "kimi")


def _local_monthly_supplement(home: Path, gauges: list[GaugeWindow]) -> GaugeWindow | None:
    """Opt-in during migration. Paths in kimi-monthly-source.json are relative to home."""
    config = read_json_dict(get_config_dir(home) / "kimi-monthly-source.json")
    if not config:
        return None

    def source(key: str) -> dict:
        path = config.get(key)
        if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts:
            return {}
        return read_json_dict(home / path) or {}

    entries = source("snapshot").get("entries")
    if isinstance(entries, dict):
        entries = list(entries.values())
    if not isinstance(entries, list):
        return None
    entry = next((e for e in entries if isinstance(e, dict) and e.get("provider") == "kimi"), None)
    now = time.time()
    if not entry or not 0 <= now - (parse_iso_or_epoch(entry.get("updatedAt")) or 0) <= 900:
        return None
    live = {g.period: parse_iso_or_epoch(g.resets_at) for g in gauges}
    for period, key in (("周", "primary"), ("5h", "secondary")):
        window = entry.get(key)
        stamp = parse_iso_or_epoch(window.get("resetsAt")) if isinstance(window, dict) else None
        if not stamp or not live.get(period) or abs(stamp - live[period]) > 2:
            return None
    rows = entry.get("usageRows")
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict) or row.get("id") != "kimi-monthly":
            continue
        left = row.get("percentLeft")
        if isinstance(left, bool) or not isinstance(left, (int, float)) or not 0 <= left <= 100:
            return None
        window = row.get("window")
        reset = parse_iso_or_epoch(window.get("resetsAt")) if isinstance(window, dict) else None
        reset = reset or parse_iso_or_epoch(source("resets").get("kimi_monthly"))
        if reset and now < reset <= now + 32 * 86400:
            return GaugeWindow("月", 43200, clamp_pct(left), to_utc_iso(reset))
    return None


def _fetch_optional_kimi_monthly(home: Path, timeout: float) -> GaugeWindow | None:
    tok, cookie = resolve_kimi_web_auth(home)
    if not tok and not cookie:
        return None
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "KimiCLI/2.9.0",
    }
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(
        KIMI_WEB_USAGE_URL,
        data=json.dumps({"scope": ["FEATURE_CODING"]}).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=min(timeout, 5.0)) as resp:
            data = json.load(resp)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    usages = data.get("usages") or []
    if not isinstance(usages, list):
        return None
    for item in usages:
        if not isinstance(item, dict):
            continue
        detail = item.get("detail") or {}
        if not isinstance(detail, dict):
            continue
        try:
            limit_v = float(detail.get("limit"))
            used_v = float(detail.get("used"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(limit_v) and math.isfinite(used_v) and limit_v > 0:
            rem_pct = clamp_pct((1.0 - used_v / limit_v) * 100.0)
            return GaugeWindow(
                period="月",
                window_minutes=43200,
                remaining_pct=rem_pct,
                resets_at=to_utc_iso(detail.get("resetTime") or detail.get("reset_time")),
            )
    return None


def _call_kimi_usage_api(access_token: str, timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        KIMI_USAGE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "KimiCLI/2.9.0",
            "X-Msh-Platform": "kimi_cli",
            "X-Msh-Version": "2.9.0",
            "X-Msh-Device-Name": platform.node(),
            "X-Msh-Os-Version": platform.release(),
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    if not isinstance(data, dict):
        raise ValueError("invalid JSON root")
    return data


class KimiProvider(ProviderPlugin):
    provider_id = "kimi"
    order = 30
    aliases = ('kimi-code',)
    channels = (
        Channel("kimi", "Kimi", (MONTH, WEEK, DAY, FIVE_HOURS),
                "M 1.4 2.7;L 4 2.7;L 4 7.9;L 9.2 2.7;L 12.4 2.7;L 6.5 8.7;L 13.3 14.6;L 9.6 14.6;"
                "L 4.8 10.4;L 4 11.2;L 4 14.7;L 1.4 14.7;Z;M 15.4 2.2;C 15.4 3.028 14.728 3.7 13.9 3.7;"
                "C 13.072 3.7 12.4 3.028 12.4 2.2;C 12.4 1.372 13.072 0.7 13.9 0.7;"
                "C 14.728 0.7 15.4 1.372 15.4 2.2;Z"),
    )
    display_name = "Kimi"
    slow = False
    default_timeout = 15.0
    default_retries = 0

    def detect(self, home: Path) -> bool:
        return find_kimi_credentials(home) is not None

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        try:
            cred_path = find_kimi_credentials(home)
            if cred_path is None:
                return [ChannelResult.not_configured("kimi")]
            creds = read_json_dict(cred_path)
            if not creds or not isinstance(creds.get("access_token"), str):
                return [ChannelResult.failure("kimi", "auth_required", "auth_required", detected=True)]

            token = creds["access_token"].strip()
            expires_at = creds.get("expires_at")
            refreshed_once = False
            refresh_due = (
                not isinstance(expires_at, bool)
                and isinstance(expires_at, (int, float))
                and math.isfinite(float(expires_at))
                and float(expires_at) <= time.time() + 60.0
            )

            if refresh_due:
                fresh, auth_failed = refresh_kimi_oauth_token(
                    cred_path, expected_token=token, timeout=timeout
                )
                refreshed_once = True
                if fresh:
                    token = fresh
                elif auth_failed:
                    return [ChannelResult.failure("kimi", "auth_required", "auth_required", detected=True)]

            try:
                data = _call_kimi_usage_api(token, timeout)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and not refreshed_once:
                    fresh, auth_failed = refresh_kimi_oauth_token(
                        cred_path, expected_token=token, timeout=timeout
                    )
                    if not fresh:
                        st = "auth_required" if auth_failed else "auth_required"
                        return [ChannelResult.failure("kimi", st, "auth_required", detected=True)]
                    data = _call_kimi_usage_api(fresh, timeout)
                elif exc.code in (401, 403):
                    return [ChannelResult.failure("kimi", "auth_required", "auth_required", detected=True)]
                else:
                    return [ChannelResult.failure("kimi", "error", "network", detected=True)]

            gauges = _parse_kimi_usages_payload(data)
            if not any(g.period == "月" for g in gauges):
                monthly_g = (_fetch_optional_kimi_monthly(home, timeout)
                             or _local_monthly_supplement(home, gauges))
                if monthly_g is not None:
                    gauges.insert(0, monthly_g)

            if not gauges:
                return [ChannelResult.failure("kimi", "error", "parse", detected=True)]
            return [ChannelResult.ok("kimi", gauges)]
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return [ChannelResult.failure("kimi", "auth_required", "auth_required", detected=True)]
            return [ChannelResult.failure("kimi", "error", "network", detected=True)]
        except (TimeoutError, socket.timeout):
            return [ChannelResult.failure("kimi", "timeout", "timeout", detected=True)]
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                return [ChannelResult.failure("kimi", "timeout", "timeout", detected=True)]
            return [ChannelResult.failure("kimi", "error", "network", detected=True)]
        except (ValueError, TypeError):
            return [ChannelResult.failure("kimi", "error", "parse", detected=True)]
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "kimi",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
