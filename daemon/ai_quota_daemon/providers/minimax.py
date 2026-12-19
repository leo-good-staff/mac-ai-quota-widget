"""MiniMax Coding Plan provider plugin."""

from __future__ import annotations

import json
import math
from pathlib import Path
import socket
import urllib.error
import urllib.request

from ..base import WEEK, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import resolve_minimax_key, sanitize_error_text
from ..schema import GaugeWindow, clamp_pct, to_utc_iso

MINIMAX_REMAINS_URL = "https://www.minimaxi.com/v1/api/openplatform/coding_plan/remains"


class MiniMaxProvider(ProviderPlugin):
    provider_id = "minimax"
    order = 50
    channels = (
        Channel("minimax", "MiniMax", (WEEK, FIVE_HOURS),
                "M 1 12;C 2.494 12 3.045 10.77 3.794 7.741;C 3.783 7.785 4.166 6.196 4.266 5.82;"
                "C 4.402 5.312 4.516 4.974 4.606 4.804;C 4.61 4.796 4.59 4.821 4.5 4.88;"
                "C 4.264 5.034 3.938 5.043 3.697 4.9;C 3.61 4.848 3.601 4.837 3.621 4.873;"
                "C 3.691 4.995 3.776 5.189 3.871 5.453;C 4.089 6.058 4.34 6.974 4.625 8.223;"
                "C 4.938 9.723 5.226 10.751 5.514 11.373;C 5.987 12.396 6.895 12.954 7.763 12.079;"
                "C 8.298 11.54 8.47 10.86 8.982 8.188;C 9.333 6.36 9.572 5.415 9.657 5.329;"
                "C 9.444 5.544 9.04 5.622 8.719 5.424;C 8.619 5.362 8.63 5.378 8.671 5.467;"
                "C 8.879 5.915 9.133 6.823 9.421 8.204;C 10.083 11.102 10.545 12.383 11.284 12.821;"
                "C 12.099 13.304 12.774 12.863 13.161 12.134;"
                "C 13.342 11.792 13.494 11.342 13.666 10.695;C 13.774 10.292 14.164 8.672 14.147 8.739;"
                "C 14.404 7.698 14.613 7.006 14.839 6.502;C 14.952 6.249 15.059 6.073 15.144 5.981;"
                "C 15.153 5.971 15.098 6 15 6;C 15.552 6 16 5.552 16 5;C 16 4.448 15.552 4 15 4;"
                "C 13.506 4 12.955 5.23 12.206 8.259;C 12.217 8.215 11.834 9.804 11.734 10.18;"
                "C 11.598 10.688 11.484 11.026 11.394 11.196;C 11.39 11.204 11.41 11.179 11.5 11.12;"
                "C 11.736 10.966 12.062 10.957 12.303 11.1;C 12.39 11.152 12.399 11.163 12.379 11.127;"
                "C 12.309 11.005 12.224 10.811 12.129 10.547;C 11.911 9.942 11.66 9.026 11.375 7.777;"
                "C 11.062 6.277 10.774 5.249 10.486 4.627;C 10.013 3.604 9.105 3.046 8.237 3.921;"
                "C 7.702 4.46 7.53 5.14 7.018 7.812;C 6.667 9.64 6.428 10.585 6.343 10.671;"
                "C 6.556 10.456 6.96 10.378 7.281 10.576;C 7.381 10.638 7.37 10.622 7.329 10.533;"
                "C 7.121 10.085 6.867 9.177 6.579 7.796;C 5.917 4.898 5.455 3.617 4.716 3.179;"
                "C 3.901 2.696 3.226 3.137 2.839 3.866;C 2.658 4.208 2.506 4.658 2.334 5.305;"
                "C 2.226 5.708 1.836 7.328 1.853 7.261;C 1.596 8.302 1.387 8.994 1.161 9.498;"
                "C 1.048 9.751 0.941 9.927 0.856 10.019;C 0.847 10.029 0.902 10 1 10;"
                "C 0.448 10 0 10.448 0 11;C 0 11.552 0.448 12 1 12;Z"),
    )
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
