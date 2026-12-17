"""WorkBuddy billing provider plugin."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import socket
import urllib.error
import urllib.request

from typing import Any

from ..base import ChannelResult, ProviderPlugin
from ..credentials import resolve_workbuddy_session, sanitize_error_text
from ..schema import CreditsInfo, GaugeWindow, clamp_pct, parse_iso_or_epoch, utc_iso

WORKBUDDY_BILLING_URL = "https://www.workbuddy.cn/billing/meter/get-user-resource-summary"
WORKBUDDY_PAID_PACKAGES_URL = "https://www.workbuddy.cn/billing/meter/get-user-resource-paid-packages"
WORKBUDDY_FREE_PACKAGES_URL = "https://www.workbuddy.cn/billing/meter/get-user-resource-free-packages"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
_TZ_SUFFIX_RE = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$", re.I)
_WORKBUDDY_CST = timezone(timedelta(hours=8))


def _parse_workbuddy_time(value: Any) -> float | None:
    """Parse WorkBuddy epoch (ms/s), zoned ISO, or naive CST ('YYYY-MM-DD HH:MM:SS') timestamp."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            float(raw)
        except ValueError:
            if not _TZ_SUFFIX_RE.search(raw):
                try:
                    dt = datetime.fromisoformat(raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=_WORKBUDDY_CST)
                    ts = dt.timestamp()
                    return ts if math.isfinite(ts) and ts > 0 else None
                except ValueError:
                    return None
    return parse_iso_or_epoch(value)


def _extract_account_end_ts(acct: dict[str, Any]) -> float | None:
    for key in (
        "DeductionEndTime",
        "CycleEndTime",
        "cycleEndTime",
        "billCycleEndTime",
        "billingCycleEnd",
        "EndTime",
        "ExpireTime",
        "ExpiredTime",
    ):
        ts = _parse_workbuddy_time(acct.get(key))
        if ts is not None:
            return ts
    return None


def _pick_reset_from_accounts(accounts: list[Any], sub_code: str, *, prefer_min_active: bool = False) -> float | None:
    sub_active: list[float] = []
    sub_all: list[float] = []
    any_active: list[float] = []
    any_all: list[float] = []
    for acct in accounts:
        if not isinstance(acct, dict):
            continue
        ts = _extract_account_end_ts(acct)
        if ts is None:
            continue
        is_active = acct.get("Status") == 0
        if sub_code and acct.get("PackageCode") == sub_code:
            sub_all.append(ts)
            if is_active:
                sub_active.append(ts)
        any_all.append(ts)
        if is_active:
            any_active.append(ts)
    if sub_active:
        return max(sub_active)
    if sub_all:
        return max(sub_all)
    if any_active:
        return min(any_active) if prefer_min_active else max(any_active)
    if any_all:
        return max(any_all)
    return None


def _fetch_package_reset_ts(
    headers: dict[str, str],
    pkg_codes: list[str],
    sub_code: str,
    timeout: float,
) -> float | None:
    if not pkg_codes:
        return None
    payload = json.dumps(
        {"PageNumber": 1, "PageSize": 50, "Status": [0, 3], "PackageCodes": pkg_codes}
    ).encode("utf-8")
    req_timeout = max(1.0, min(float(timeout), 6.0))
    for url, prefer_min_active in (
        (WORKBUDDY_PAID_PACKAGES_URL, False),
        (WORKBUDDY_FREE_PACKAGES_URL, True),
    ):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                body = json.load(resp)
        except Exception:
            continue
        if not isinstance(body, dict) or body.get("code") != 0:
            continue
        accounts = (body.get("data") or {}).get("Accounts")
        if not isinstance(accounts, list) or not accounts:
            continue
        ts = _pick_reset_from_accounts(accounts, sub_code, prefer_min_active=prefer_min_active)
        if ts is not None:
            return ts
    return None


class WorkBuddyProvider(ProviderPlugin):
    provider_id = "workbuddy"
    channel_ids = ("workbuddy",)
    display_name = "WorkBuddy"
    slow = False
    default_timeout = 15.0
    default_retries = 0

    def detect(self, home: Path) -> bool:
        cookie, bearer, _ua, _label = resolve_workbuddy_session(home)
        return bool(cookie or bearer)

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        try:
            cookie, bearer, ua, _label = resolve_workbuddy_session(home)
            if not cookie and not bearer:
                return [ChannelResult.not_configured("workbuddy")]

            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": ua or DEFAULT_USER_AGENT,
            }
            if cookie:
                headers["Cookie"] = cookie
            if bearer:
                headers["Authorization"] = f"Bearer {bearer}"

            req = urllib.request.Request(
                WORKBUDDY_BILLING_URL,
                data=b"{}",
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.load(resp)

            if not isinstance(body, dict):
                return [ChannelResult.failure("workbuddy", "error", "parse", detected=True)]

            code = body.get("code")
            if code != 0:
                return [ChannelResult.failure("workbuddy", "auth_required", "auth_required", detected=True)]

            data = body.get("data") or {}
            pkgs = data.get("Packages") or []
            if not isinstance(pkgs, list):
                return [ChannelResult.failure("workbuddy", "error", "parse", detected=True)]

            total = 0.0
            remain = 0.0
            reset_candidates: list[float] = []
            pkg_codes: list[str] = []
            sub_code = str(data.get("SubscriptionPackageCode") or "").strip()
            if sub_code:
                pkg_codes.append(sub_code)
            for pk in pkgs:
                if not isinstance(pk, dict):
                    continue
                pcode = str(pk.get("PackageCode") or "").strip()
                if pcode and pcode not in pkg_codes:
                    pkg_codes.append(pcode)
                if str(pk.get("CapacityUnit") or "").casefold() != "credits":
                    continue
                try:
                    t_val = float(pk.get("CycleTotalCapacity"))
                    r_val = float(pk.get("CycleRemainCapacity"))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(t_val) and math.isfinite(r_val) and t_val > 0 and r_val >= 0):
                    continue
                total += max(0.0, t_val)
                remain += max(0.0, r_val)
                for rk in ("CycleEndTime", "cycleEndTime", "billCycleEndTime", "billingCycleEnd", "EndTime"):
                    ts = _parse_workbuddy_time(pk.get(rk))
                    if ts is not None:
                        reset_candidates.append(ts)

            if total <= 0:
                return [ChannelResult.failure("workbuddy", "error", "parse", detected=True)]

            if not reset_candidates and pkg_codes:
                pkg_reset = _fetch_package_reset_ts(headers, pkg_codes, sub_code, timeout)
                if pkg_reset is not None:
                    reset_candidates.append(pkg_reset)

            used = max(0.0, total - remain)
            rem_pct = clamp_pct(remain / total * 100.0)
            resets_at = utc_iso(max(reset_candidates)) if reset_candidates else None
            credits = CreditsInfo(total=total, used=used, remaining=remain, unit="分")
            gauge = GaugeWindow(
                period="月",
                window_minutes=43200,
                remaining_pct=rem_pct,
                resets_at=resets_at,
            )
            return [ChannelResult.ok("workbuddy", [gauge], credits=credits)]
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return [ChannelResult.failure("workbuddy", "auth_required", "auth_required", detected=True)]
            return [ChannelResult.failure("workbuddy", "error", "network", detected=True)]
        except (TimeoutError, socket.timeout):
            return [ChannelResult.failure("workbuddy", "timeout", "timeout", detected=True)]
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                return [ChannelResult.failure("workbuddy", "timeout", "timeout", detected=True)]
            return [ChannelResult.failure("workbuddy", "error", "network", detected=True)]
        except (ValueError, TypeError):
            return [ChannelResult.failure("workbuddy", "error", "parse", detected=True)]
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "workbuddy",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
