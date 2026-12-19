"""Antigravity provider plugin: `agy -p /usage --output-format json` dual cards."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
from typing import Any

from ..base import WEEK, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import find_executable, sanitize_error_text
from ..schema import GaugeWindow, clamp_pct, to_utc_iso

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_AUTH_KEYWORDS = (
    "not logged in",
    "please log in",
    "login required",
    "unauthenticated",
    "sign in",
)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _extract_json_payload(raw_stdout: str) -> dict[str, Any] | None:
    cleaned = _strip_ansi(raw_stdout).strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    idx = cleaned.find("{")
    if idx != -1:
        try:
            parsed = json.loads(cleaned[idx:])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def _extract_buckets(payload: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    legacy = payload.get("quota")
    if isinstance(legacy, dict):
        return legacy
    status = payload.get("status")
    if not isinstance(status, str) or status.upper() != "SUCCESS":
        return None
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        return None
    data = command.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return None
    buckets_out: dict[str, dict[str, Any]] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "").casefold()
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            bid = bucket.get("id")
            if bid in {"gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"}:
                buckets_out[bid] = bucket
                continue
            win = bucket.get("window")
            if win not in {"5h", "weekly"}:
                continue
            if "gemini" in group_name:
                buckets_out[f"gemini-{win}"] = bucket
            elif "claude" in group_name or "gpt" in group_name:
                buckets_out[f"3p-{win}"] = bucket
    return buckets_out


def _parse_text_fallback(raw_stdout: str) -> dict[str, dict[str, Any]]:
    cleaned = _strip_ansi(raw_stdout)
    out: dict[str, dict[str, Any]] = {}
    for line in cleaned.splitlines():
        parts = [p.strip() for p in line.split("\t") if p.strip()]
        if len(parts) < 3:
            continue
        group_low = parts[0].casefold()
        label_low = parts[1].casefold()
        m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", parts[2])
        if not m_pct:
            continue
        frac = float(m_pct.group(1)) / 100.0
        reset_val = parts[3] if len(parts) >= 4 else None
        win = "5h" if ("5" in label_low or "five" in label_low) else ("weekly" if "week" in label_low else None)
        if win is None:
            continue
        prefix = "gemini" if "gemini" in group_low else ("3p" if ("claude" in group_low or "gpt" in group_low) else None)
        if prefix:
            out[f"{prefix}-{win}"] = {"remaining_fraction": frac, "reset_time": reset_val}
    return out


def _build_channel_from_buckets(
    channel_id: str,
    buckets: dict[str, dict[str, Any]],
    key_weekly: str,
    key_5h: str,
) -> ChannelResult:
    gauges: list[GaugeWindow] = []
    for key, period, window_minutes in (
        (key_weekly, "周", 10080),
        (key_5h, "5h", 300),
    ):
        bucket = buckets.get(key)
        if not isinstance(bucket, dict):
            continue
        raw_frac = bucket.get("remaining_fraction")
        if raw_frac is None or isinstance(raw_frac, bool):
            continue
        try:
            frac = float(raw_frac)
        except (TypeError, ValueError):
            return ChannelResult.failure(channel_id, "error", "parse", detected=True)
        if not math.isfinite(frac) or not (0.0 <= frac <= 1.0):
            return ChannelResult.failure(channel_id, "error", "parse", detected=True)
        gauges.append(
            GaugeWindow(
                period=period,
                window_minutes=window_minutes,
                remaining_pct=clamp_pct(frac * 100.0),
                resets_at=to_utc_iso(bucket.get("reset_time")),
            )
        )
    if not gauges:
        return ChannelResult.failure(channel_id, "error", "parse", detected=True)
    return ChannelResult.ok(channel_id, gauges)


class AntigravityProvider(ProviderPlugin):
    provider_id = "antigravity"
    order = 20
    aliases = ('agy',)
    channels = (
        Channel("agy-gemini", "Gemini", (WEEK, FIVE_HOURS),
                "M 8 0;C 8.9 5 11 7.1 16 8;C 11 8.9 8.9 11 8 16;C 7.1 11 5 8.9 0 8;C 5 7.1 7.1 5 8 0"),
        Channel("agy-claude", "Claude", (WEEK, FIVE_HOURS),
                "M 7.4 0.3;L 9.2 0.7;L 8.6 5.7;L 7.4 5.7;Z;M 11.33 1.032;L 12.689 2.278;L 9.67 6.308;"
                "L 8.63 5.708;Z;M 14.368 3.63;L 14.922 5.389;L 10.292 7.37;L 9.692 6.33;Z;M 15.7 7.4;"
                "L 15.3 9.2;L 10.3 8.6;L 10.3 7.4;Z;M 14.968 11.33;L 13.722 12.689;L 9.692 9.67;"
                "L 10.292 8.63;Z;M 12.37 14.368;L 10.611 14.922;L 8.63 10.292;L 9.67 9.692;Z;M 8.6 15.7;"
                "L 6.8 15.3;L 7.4 10.3;L 8.6 10.3;Z;M 4.67 14.968;L 3.311 13.722;L 6.33 9.692;"
                "L 7.37 10.292;Z;M 1.632 12.37;L 1.078 10.611;L 5.708 8.63;L 6.308 9.67;Z;M 0.3 8.6;"
                "L 0.7 6.8;L 5.7 7.4;L 5.7 8.6;Z;M 1.032 4.67;L 2.278 3.311;L 6.308 6.33;L 5.708 7.37;Z;"
                "M 3.63 1.632;L 5.389 1.078;L 7.37 5.708;L 6.33 6.308;Z;M 10.3 8;"
                "C 10.3 9.27 9.27 10.3 8 10.3;C 6.73 10.3 5.7 9.27 5.7 8;C 5.7 6.73 6.73 5.7 8 5.7;"
                "C 9.27 5.7 10.3 6.73 10.3 8;Z"),
    )
    display_name = "Antigravity"
    slow = True
    default_timeout = 45.0
    default_retries = 1

    @staticmethod
    def _reap(proc: subprocess.Popen[str]) -> None:
        """Kill the whole child process group so no orphan `agy` survives a timeout."""
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (AttributeError, OSError, ProcessLookupError):
            try:
                proc.kill()
            except (AttributeError, OSError):
                pass
        try:
            proc.wait()
        except (AttributeError, OSError, subprocess.TimeoutExpired):
            pass

    def detect(self, home: Path) -> bool:
        return find_executable("agy", home, env_var="AGY_BIN") is not None

    def _pair_failure(self, status: str, error_code: str, detail: str | None = None) -> list[ChannelResult]:
        return [
            ChannelResult.failure(cid, status, error_code, detected=True, detail=detail)
            for cid in self.channel_ids
        ]

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return [ChannelResult.not_configured(cid) for cid in self.channel_ids]

        env = dict(os.environ)
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                [str(agy_bin), "-p", "/usage", "--output-format", "json"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd="/tmp",
                env=env,
                start_new_session=True,
            )
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._reap(proc)
                return self._pair_failure("timeout", "timeout")

            if proc.returncode != 0:
                combined = _strip_ansi(f"{err}\n{out}").casefold()
                if any(kw in combined for kw in _AUTH_KEYWORDS):
                    return self._pair_failure("auth_required", "auth_required")
                return self._pair_failure("error", "network", detail=f"exit {proc.returncode}")

            payload = _extract_json_payload(out)
            buckets = _extract_buckets(payload) if payload is not None else None
            if buckets is None and payload is not None and isinstance(payload.get("response"), str):
                buckets = _parse_text_fallback(payload["response"])
            if buckets is None:
                text_buckets = _parse_text_fallback(out)
                buckets = text_buckets if text_buckets else None

            if not isinstance(buckets, dict) or not buckets:
                return self._pair_failure("error", "parse")

            return [
                _build_channel_from_buckets("agy-gemini", buckets, "gemini-weekly", "gemini-5h"),
                _build_channel_from_buckets("agy-claude", buckets, "3p-weekly", "3p-5h"),
            ]
        except Exception as exc:
            if proc is not None and proc.poll() is None:
                self._reap(proc)
            return self._pair_failure("error", "network", detail=sanitize_error_text(str(exc)))
