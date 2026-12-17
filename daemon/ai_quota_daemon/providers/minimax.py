"""MiniMax Coding Plan provider plugin."""

from __future__ import annotations

import json
import math
from pathlib import Path
import socket
import urllib.error
import urllib.request

from ..base import ChannelResult, ProviderPlugin
from ..credentials import resolve_minimax_key, sanitize_error_text
from ..schema import GaugeWindow, clamp_pct, to_utc_iso

MINIMAX_REMAINS_URL = "https://www.minimaxi.com/v1/api/openplatform/coding_plan/remains"


class MiniMaxProvider(ProviderPlugin):
    provider_id = "minimax"
    channel_ids = ("minimax",)
    display_name = "MiniMax"
    slow = False
    default_timeout = 15.0
    default_retries = 0

    def detect(self, home: Path) -> bool:
        key, _label = resolve_minimax_key(home)
        return key is not None

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        try:
            key, _label = resolve_minimax_key(home)
            if not key:
                return [ChannelResult.not_configured("minimax")]

            req = urllib.request.Request(
                MINIMAX_REMAINS_URL,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.load(resp)

            if not isinstance(data, dict):
                return [ChannelResult.failure("minimax", "error", "parse", detected=True)]

            base_resp = data.get("base_resp")
            if isinstance(base_resp, dict):
                sc = base_resp.get("status_code")
                if isinstance(sc, int) and sc != 0:
                    msg = str(base_resp.get("status_msg") or "").casefold()
                    if sc in (1004, 2049) or "auth" in msg or "token" in msg or "key" in msg:
                        return [ChannelResult.failure("minimax", "auth_required", "auth_required", detected=True)]
                    return [ChannelResult.failure("minimax", "error", "network", detected=True)]

            remains_list = data.get("model_remains")
            if not isinstance(remains_list, list) or not remains_list or not isinstance(remains_list[0], dict):
                return [ChannelResult.failure("minimax", "error", "parse", detected=True)]

            rem = remains_list[0]
            gauges: list[GaugeWindow] = []
            for pct_key, reset_key, period, mins in (
                ("current_weekly_remaining_percent", "weekly_end_time", "周", 10080),
                ("current_interval_remaining_percent", "end_time", "5h", 300),
            ):
                raw = rem.get(pct_key)
                if raw is None or isinstance(raw, bool):
                    continue
                val = float(raw)
                if not math.isfinite(val) or not (0.0 <= val <= 100.0):
                    return [ChannelResult.failure("minimax", "error", "parse", detected=True)]
                gauges.append(
                    GaugeWindow(
                        period=period,
                        window_minutes=mins,
                        remaining_pct=clamp_pct(val),
                        resets_at=to_utc_iso(rem.get(reset_key)),
                    )
                )

            if not gauges:
                return [ChannelResult.failure("minimax", "error", "parse", detected=True)]
            return [ChannelResult.ok("minimax", gauges)]
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return [ChannelResult.failure("minimax", "auth_required", "auth_required", detected=True)]
            return [ChannelResult.failure("minimax", "error", "network", detected=True)]
        except (TimeoutError, socket.timeout):
            return [ChannelResult.failure("minimax", "timeout", "timeout", detected=True)]
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                return [ChannelResult.failure("minimax", "timeout", "timeout", detected=True)]
            return [ChannelResult.failure("minimax", "error", "network", detected=True)]
        except (ValueError, TypeError):
            return [ChannelResult.failure("minimax", "error", "parse", detected=True)]
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "minimax",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
