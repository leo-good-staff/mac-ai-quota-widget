"""Dashboard projection and optional pool editing. Execution accounts come from the bundled pool CLI."""

import concurrent.futures
import http.client
import account_routing as routing
import importlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ao_widget_snapshot import snapshot_inputs as account_inputs, file_stamps

VALID_PROVIDERS = {
    "codex",
    "agy-gemini",
    "agy-claude",
    "kimi-code",
    "bailian",
    "minimax",
    "codebuddy",
    "unknown",
}
VALID_QUOTA_STATES = {
    "measured",
    "stale",
    "override",
    "override_unbound",
    "unverified",
    "unknown",
    "blocked",
}
VALID_ROUTING_EFFECTS = {"normal", "unknown", "blocked"}
VALID_SKIP_REASONS = {None, "cooldown", "low_quota", "auth_blocked", "exhausted", "account_missing", "ACCOUNT_REBIND_REQUIRED", "unpaired"}
VALID_PACING_STATES = {
    "surplus_urgent",
    "surplus",
    "neutral",
    "deficit",
    "deficit_severe",
}
VALID_CHANNELS = {"ao-codex", "ao-kimi", "ao-agy", "codebuddy-cli", "other"}
VALID_EFFORTS = {
    "high",
    "ultra",
    "max",
    "medium",
    "low",
    "on",
    "xhigh",
    "minimal",
    "off",
}
_MODEL_ALLOWED_RE = re.compile(r"^[A-Za-z0-9._/:-]+$")
_HEX16_RE = re.compile(r"[0-9a-fA-F]{16}")


def _binding(row, whitelist):
    if "candidate_key" not in row:
        return {}
    parts = str(row["candidate_key"]).split("|")
    if len(parts) != 3 or parts[0] not in VALID_CHANNELS or _project_model(parts[1], whitelist) == "other":
        return {}
    try:
        key = routing.account_key(parts[2])
        account = routing.account_key(row.get("account"))
    except ValueError:
        return {}
    provider = row.get("provider")
    if provider not in VALID_PROVIDERS:
        return {}
    return dict(candidate_key=row["candidate_key"], account=account, resolved_account=key,
                binding_mode="strict" if account != "default" else "auto",
                merged_indices=[v for v in row.get("merged_indices", []) if type(v) is int and v >= 0],
                account_alias=routing.label(row.get("account_alias")), org_name=routing.label(row.get("org_name")),
                bucket_key=f"{provider}::{key}")


def _project_rotation_role(
    role_name: str,
    role_data: dict[str, Any],
    window_minutes: float,
    model_whitelist: set[str],
) -> dict[str, Any]:
    raw_cands = role_data.get("current") or []
    raw_prev = role_data.get("next_picks") or []
    cands: list[dict[str, Any]] = []
    for c in raw_cands:
        if not isinstance(c, dict):
            continue
        qstate = str(c.get("quota_state") or "unknown")
        if qstate not in VALID_QUOTA_STATES:
            qstate = "unknown"
        qpct = c.get("quota_pct")
        if qstate == "measured" and (
            not isinstance(qpct, (int, float)) or not math.isfinite(float(qpct))
        ):
            qstate = "unknown"
            qpct = None
        prov = str(c.get("provider") or "unknown")
        if prov not in VALID_PROVIDERS:
            prov = "unknown"
        reff = str(c.get("routing_effect") or "unknown")
        if reff not in VALID_ROUTING_EFFECTS:
            reff = "unknown"
        sr = c.get("skip_reason")
        if sr not in VALID_SKIP_REASONS:
            sr = None
        raw_effort = c.get("effort")
        effort_val = raw_effort.strip().lower() if isinstance(raw_effort, str) else None
        if effort_val not in VALID_EFFORTS:
            effort_val = None
        raw_channel = c.get("channel")
        channel_val = raw_channel.strip() if isinstance(raw_channel, str) else "other"
        if channel_val not in VALID_CHANNELS:
            channel_val = "other"
        cand_item: dict[str, Any] = {
            **_binding(c, model_whitelist),
            "model": _project_model(c.get("model"), model_whitelist),
            "provider": prov,
            "channel": channel_val,
            "effort": effort_val,
            "fast": bool(c.get("fast", False)),
            "weight": float(c.get("weight", 1)),
            "used": max(0, int(c.get("used", 0))),
            "active": max(0, int(c.get("active", 0))),
            "score": float(c.get("score", 0)),
            "quota_pct": round(float(qpct), 1)
            if isinstance(qpct, (int, float)) and math.isfinite(float(qpct))
            else None,
            "quota_state": qstate,
            "eligible": bool(c.get("eligible", False)),
            "recommendation_eligible": c.get("recommendation_eligible") is True,
            "routing_effect": reff,
            "skip_reason": sr,
        }
        raw_pacing = c.get("pacing")
        if isinstance(raw_pacing, dict):
            p_state = str(raw_pacing.get("state") or "neutral")
            if p_state not in VALID_PACING_STATES:
                p_state = "neutral"
            raw_surplus = raw_pacing.get("surplus_pct")
            surplus_pct = (
                round(float(raw_surplus), 1)
                if not isinstance(raw_surplus, bool)
                and isinstance(raw_surplus, (int, float))
                and math.isfinite(float(raw_surplus))
                else None
            )
            raw_days = raw_pacing.get("days_left")
            days_left = (
                round(max(0.0, float(raw_days)), 1)
                if not isinstance(raw_days, bool)
                and isinstance(raw_days, (int, float))
                and math.isfinite(float(raw_days))
                else None
            )
            raw_delta = raw_pacing.get("score_delta")
            score_delta = (
                round(float(raw_delta), 2)
                if not isinstance(raw_delta, bool)
                and isinstance(raw_delta, (int, float))
                and math.isfinite(float(raw_delta))
                else 0.0
            )
            raw_bp = raw_pacing.get("boost_preview")
            boost_preview = None
            if isinstance(raw_bp, str) and raw_bp.strip():
                bp_clean = re.sub(r"[\r\n]", "", raw_bp.strip())[:24]
                if re.fullmatch(
                    r"[a-zA-Z0-9_.:+/↑→ -]{1,24}", bp_clean
                ) and not _HEX16_RE.search(bp_clean):
                    boost_preview = bp_clean
            cand_item["pacing"] = {
                "state": p_state,
                "surplus_pct": surplus_pct,
                "days_left": days_left,
                "score_delta": score_delta,
                "boost_preview": boost_preview,
                "deficit_guard_disabled": bool(raw_pacing.get("deficit_guard_disabled", False)),
            }
            pace = cand_item["pacing"]
            for key, limit in (("rho", 3), ("mult", 3), ("burst_mult", 1)):
                value = raw_pacing.get(key)
                if type(value) in (int, float) and 0 <= value <= limit:
                    pace[key] = round(value, 6)
                elif key == "rho" and key in raw_pacing and value is None:
                    pace[key] = None
            if "rho" in pace:
                pace["score_delta"] = 0.0
            if raw_pacing.get("label") == "免保护":
                cand_item["pacing"]["label"] = "免保护"
        cands.append(cand_item)
    cands.sort(
        key=lambda x: (
            0 if x["eligible"] else 1,
            -float(x["score"]),
            -(float(x["quota_pct"]) if x["quota_pct"] is not None else -1.0),
            x["model"],
        )
    )
    all_blocked = bool(cands) and all(
        (not c["eligible"]) and c.get("skip_reason") == "auth_blocked" for c in cands
    )
    prev_list: list[dict[str, Any]] = []
    if not all_blocked:
        for ps in raw_prev[:3]:
            if not isinstance(ps, dict):
                continue
            qstate = str(ps.get("quota_state") or "unknown")
            if qstate not in VALID_QUOTA_STATES:
                qstate = "unknown"
            qpct = ps.get("quota_pct")
            if qstate == "measured" and (
                not isinstance(qpct, (int, float)) or not math.isfinite(float(qpct))
            ):
                qstate = "unknown"
                qpct = None
            prov = str(ps.get("provider") or "unknown")
            if prov not in VALID_PROVIDERS:
                prov = "unknown"
            prev_list.append(
                {
                    **_binding(ps, model_whitelist),
                    "step": max(1, int(ps.get("step", len(prev_list) + 1))),
                    "model": _project_model(ps.get("model"), model_whitelist),
                    "provider": prov,
                    "score": float(ps.get("score", 0)),
                    "quota_pct": round(float(qpct), 1)
                    if isinstance(qpct, (int, float)) and math.isfinite(float(qpct))
                    else None,
                    "quota_state": qstate,
                    "tie_band_size": max(1, int(ps.get("tie_band_size", 1))),
                }
            )
    return {
        "role": role_name,
        "state": "all_blocked" if all_blocked else "ok",
        "window_minutes": window_minutes,
        "candidates": cands,
        "omitted_count": 0,
        "preview": prev_list,
    }


def _project_model(model: Any, whitelist: set[str]) -> str:
    if (
        isinstance(model, str)
        and model in whitelist
        and len(model) <= 64
        and _MODEL_ALLOWED_RE.match(model)
        and not _HEX16_RE.search(model)
        and "\r" not in model
        and "\n" not in model
    ):
        return model
    return "other"


def pool(*args):
    command = [
        sys.executable,
        str(Path(__file__).with_name("ao-pool.py")),
        *args,
        "--json",
    ]
    try:
        data = json.loads(
            subprocess.check_output(command, timeout=5, stderr=subprocess.DEVNULL)
        )
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}


def alignment():
    try:
        port = 3001
        config = Path.home() / ".ao/running.json"
        if config.is_file():
            port = int(json.loads(config.read_text()).get("port", 3001))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            conn.request("GET", "/api/v1/agents/codex/accounts")
            response = conn.getresponse()
            if response.status != 200:
                return "unknown"
            info = json.loads(response.read(1024 * 1024)).get("deviceReconciliation")
        finally:
            conn.close()
        if not isinstance(info, dict):
            return "unknown"
        if info.get("activeAccountVerified") is False:
            return "drift"
        if (
            info.get("activeAccountVerified") is True
            and info.get("status") == "verified"
        ):
            return "aligned"
        return "unverified"
    except (
        ValueError,
        OSError,
        http.client.HTTPException,
        TypeError,
        AttributeError,
        OverflowError,
    ):
        return "unknown"


def pool_path():
    return Path(
        os.environ.get("AI_QUOTA_POOLS", "~/.config/ai-quota-hud/MODEL-POOLS.json")
    ).expanduser().resolve()


def snapshot():
    path = pool_path()
    content = path.read_bytes()
    revision = routing.pool_revision(content)
    pools = json.loads(content)["pools"]
    allowed = {
        r["model"] for rows in pools.values() for r in rows if r.get("enabled", True)
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        wd = ex.submit(pool, "watchdog", "daemon", "status")
        codex = ex.submit(alignment)
        raw = pool("rotation", "--steps", "3", "--dashboard", "--pools", str(path))
    if raw.get("pools_path", str(path)) != str(path) or raw.get("revision", revision) != revision:
        return {"error": "POOLS_SOURCE_MISMATCH", "rotation": {"state": "unavailable"}}
    state = wd.result()
    health = "unknown"
    if state:
        health = "stopped"
        if state.get("running"):
            health = (
                "healthy"
                if time.time() - (state.get("lastCheckAt") or 0) <= 45
                else "stale"
            )
    roles = {
        name: _project_rotation_role(name, role, raw.get("window_minutes", 60), allowed)
        for name, role in raw.get("roles", {}).items()
        if name in ("worker", "planner", "reviewer")
    }
    return {
        "version": 1,
        "pools_path": str(path), "revision": revision, "pools_revision": revision,
        "rotation_roles": roles,
        "rotation": roles.get(
            "worker", {"state": "unavailable", "preview": [], "candidates": []}
        ),
        "watchdog": {"state": health},
        "codex": {"alignment": codex.result()},
        "channels": [],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self._respond(refresh=True)

    def do_GET(self):
        self._respond(refresh=False)

    def _respond(self, *, refresh):
        hosts = (
            f"127.0.0.1:{self.server.server_port}",
            f"localhost:{self.server.server_port}",
        )
        if len(self.headers.get_all("Host") or []) != 1 or self.headers.get("Host") not in hosts:
            self.send_error(403)
            return
        status = 200
        if (self.command, self.path.split("?", 1)[0]) in {
            ("GET", "/v1/pools"), ("POST", "/v1/pools/update")
        }:
            editor = importlib.import_module("ao-pool")
            status, result = editor.pool_http(self, pool_path(), self.server.refresh)
            body = json.dumps(result, allow_nan=False).encode()
        elif refresh:
            if self.path != "/v1/snapshot/refresh":
                self.send_error(405)
                return
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{host}" for host in hosts}:
                self.send_error(403)
                return
            body = self.server.refresh()
        elif self.path == "/health":
            body = b'{"ok":true}'
        elif self.path == "/v1/snapshot":
            body = self.server.payload
        else:
            self.send_error(404)
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def snapshot_inputs(home):
    state = home / ".ao/state"
    paths = (
        Path(os.environ.get("AI_QUOTA_POOLS") or home / ".config/ai-quota-hud/MODEL-POOLS.json").expanduser(),
        Path(os.environ.get("AO_POOL_COOLDOWN_FILE") or state / "model-pool-cooldown.json").expanduser(),
        Path(os.environ.get("AO_POOL_QUOTA_OVERRIDES_V2_FILE") or state / "model-pool-quota-overrides.v2.json").expanduser(),
        Path(os.environ.get("AO_POOL_PACING_CONFIG") or state / "quota-pacing.json").expanduser(),
        Path(os.environ.get("AO_POOL_WATCHDOG_DIR") or state / "watchdogs").expanduser() / "_global.json",
        Path(os.environ.get("AO_POOL_ROTATION_FILE") or state / "model-pool-rotation.json").expanduser(),
    )
    return account_inputs(home) + file_stamps(paths)


# Indices in snapshot_inputs(): 0=daemon snapshot, 2=account-links.json (also modified externally by
# `ao-pool accounts link/unlink`), 3..8=pools/cooldown/overrides/pacing/watchdog/rotation.
# Index 1 (ao-accounts.json) is self-written by ao-pool during snapshot builds.
_EXTERNAL_INPUT_INDICES = (0, 2, 3, 4, 5, 6, 7, 8)


class Dashboard(ThreadingHTTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._refresh_lock = threading.Lock()

    def refresh(self, *, periodic=False):
        with self._refresh_lock:
            inputs = snapshot_inputs(Path.home())
            if periodic and inputs == self._inputs and time.monotonic() < self.next_refresh:
                return self.payload
            payload = self._build_snapshot()
            after = snapshot_inputs(Path.home())
            if len(after) == len(inputs) and all(
                after[i] == inputs[i] for i in _EXTERNAL_INPUT_INDICES if i < len(inputs)
            ):
                self._inputs = after
            else:
                self._inputs = inputs
            return payload

    def _build_snapshot(self):
        try:
            self.payload = json.dumps(snapshot(), allow_nan=False).encode()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.payload = b'{"rotation":{"state":"unavailable"}}'
            print(
                "Cannot project snapshot. Check MODEL-POOLS.json and pool CLI.",
                file=sys.stderr,
            )
        self.next_refresh = time.monotonic() + 30
        return self.payload

    def service_actions(self):
        self.refresh(periodic=True)


def server(port=17786):
    httpd = Dashboard(("127.0.0.1", port), Handler)
    httpd.refresh()
    return httpd
