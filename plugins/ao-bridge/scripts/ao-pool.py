#!/usr/bin/env python3
"""
ao-pool: Orchestrator 多渠道模型池按额度桶轮转、一键标准 AO 会话派发与限额冷却工具。
仅使用 Python 标准库，支持：
  - spawn: 按角色池选取模型并通过标准 AO 会话派发。ao-kimi 在首条任务前启用 Kimi Chat 的原生 Never Ask 模式。
  - pick: 从指定角色池（worker/reviewer/planner）按桶和模型两级权重选取可用模型，自动跳过冷却项，支持排除同模型/同家族（异源审查）
  - cooldown: 标记限流/配额耗尽模型进入临时冷却（默认 30 分钟），供后续 pick/spawn 自动切换
  - clear-cooldown: 清理冷却记录
  - list: 查看各池候选与当前冷却状态
"""

import argparse
from collections import Counter
import concurrent.futures
import contextlib
import copy
import calendar
import datetime
import fcntl
import hashlib
import http.client
import json
import math
import os
import pathlib
import platform
import pty
import random
import re
import select
import shutil
import signal
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

import ao_account_fp as fp
import account_routing as routing
import account_dispatch as dispatch
import ao_account_links as accounts
from ao_widget_snapshot import daemon_bucket_quotas, registry_members
from ao_widget_snapshot import (
    NATIVE_SNAPSHOT_TIMEOUT_SEC, daemon_managed, daemon_quotas, daemon_snapshot_path as _daemon_snapshot_v2_path,
    read_widget_snapshot, to_epoch_sec as _to_epoch_sec,
)

SCRIPT_REAL = pathlib.Path(os.path.realpath(__file__))
DEFAULT_POOLS_FALLBACK = pathlib.Path.home() / ".config/ai-quota-hud/MODEL-POOLS.json"
DEFAULT_COOLDOWN_PATH = pathlib.Path(
    os.environ.get("AO_POOL_COOLDOWN_FILE", "~/.ao/state/model-pool-cooldown.json")
).expanduser()
DEFAULT_QUOTA_CACHE_PATH = pathlib.Path(
    os.environ.get("AO_POOL_QUOTA_CACHE_FILE", "~/.ao/state/model-pool-quota.json")
).expanduser()
DEFAULT_QUOTA_OVERRIDES_PATH = pathlib.Path(
    os.environ.get("AO_POOL_QUOTA_OVERRIDES_FILE", "~/.ao/state/model-pool-quota-overrides.json")
).expanduser()
DEFAULT_ROTATION_PATH = pathlib.Path(
    os.environ.get("AO_POOL_ROTATION_FILE", "~/.ao/state/model-pool-rotation.json")
).expanduser()
DEFAULT_ROTATION_LOCK_PATH = pathlib.Path(
    os.environ.get("AO_POOL_ROTATION_LOCK_FILE", "~/.ao/state/model-pool-rotation.lock")
).expanduser()
DEFAULT_WATCHDOG_DIR = pathlib.Path(
    os.environ.get("AO_POOL_WATCHDOG_DIR", "~/.ao/state/watchdogs")
).expanduser()
AO_RUNNING_JSON = pathlib.Path("~/.ao/running.json").expanduser()
AO_BIN = os.environ.get("AO_BIN", str(pathlib.Path("~/.local/bin/ao").expanduser()))
AGY_BIN = os.environ.get("AGY_BIN", str(pathlib.Path("~/.local/bin/agy").expanduser()))
BL_BIN = os.environ.get("BL_BIN", str(pathlib.Path("~/.local/bin/bl").expanduser()))
QUOTA_FAST_TTL_SEC = 120.0
QUOTA_AGY_TTL_SEC = 600.0
QUOTA_LOW_THRESHOLD_PCT = 5.0
QUOTA_TIE_BAND_PCT = 5.0
QUOTA_UNKNOWN_FALLBACK_PCT = 50.0
ROTATION_DEFAULT_WINDOW_MIN = float(os.environ.get("AO_POOL_ROTATION_WINDOW_MIN", "60"))
ACTIVE_SESSION_STATUSES = {"working", "starting", "running", "active"}
KIMI_SESSION_SETTINGS = {"mode": "chat", "approvalMode": "default"}
KIMI_PERMISSION_MODE = "auto"
KIMI_CHAT_START_TIMEOUT = 90
CODEX_CHAT_START_TIMEOUT = 90
WATCHDOG_DEFAULT_COLD_START_MIN = 5.0
WATCHDOG_DEFAULT_STALL_MIN = 20.0
WATCHDOG_DEFAULT_IDLE_GRACE_SEC = 60.0
WATCHDOG_DEFAULT_WAITING_GRACE_SEC = 20.0
WATCHDOG_DEFAULT_POLL_SEC = 30.0
WATCHDOG_GLOBAL_POLL_SEC = 15.0
WATCHDOG_DEFAULT_MAX_HOURS = 12.0
STOPPED_SESSION_STATUSES = {"idle", "terminated", "failed", "error", "completed", "hibernated"}
WAITING_INPUT_STATUSES = {
    "blocked", "waiting", "waiting_input", "needs_input", "need_input",
    "awaiting_input", "approval", "approval_required", "permission_required", "interrupted",
}
WAITING_DISPLAY_KEYWORDS = (
    "waiting for", "waiting input", "needs input", "need input",
    "approval", "blocked", "interrupted", "permission", "askuser",
)
GLOBAL_WATCHDOG_LOCK_PATH = DEFAULT_WATCHDOG_DIR / "_global.lock"
GLOBAL_WATCHDOG_STATE_PATH = DEFAULT_WATCHDOG_DIR / "_global.json"
GLOBAL_WATCHDOG_LOG_PATH = DEFAULT_WATCHDOG_DIR / "_global.log"
AO_DB_PATH = pathlib.Path(os.environ.get("AO_DB_PATH", "~/.ao/data/ao.db")).expanduser()
WATCHDOG_BUDGET_POLL_SEC = 60.0
WATCHDOG_WORKER_BUDGET_L1 = {"turns": 25, "calls": 250, "input_tokens": 80_000_000, "usd": 15.0}
WATCHDOG_WORKER_BUDGET_L2 = {"turns": 50, "calls": 500, "input_tokens": 200_000_000, "usd": 30.0}
WATCHDOG_PROJECT_24H_L1 = {"calls": 1000, "input_tokens": 300_000_000, "usd": 50.0}
WATCHDOG_PROJECT_24H_L2 = {"calls": 2000, "input_tokens": 600_000_000, "usd": 100.0}
LAUNCHD_LABEL = "tech.luban.ao-pool-watchdog"
LAUNCHD_PLIST_PATH = pathlib.Path("~/Library/LaunchAgents/tech.luban.ao-pool-watchdog.plist").expanduser()

# --- 配额缓存 v2（C2）：隔离路径与锁，v1 仅作只读种子 ---
DEFAULT_QUOTA_CACHE_V2_PATH = pathlib.Path(
    os.environ.get("AO_POOL_QUOTA_CACHE_V2_FILE", "~/.ao/state/model-pool-quota.v2.json")
).expanduser()
DEFAULT_QUOTA_OVERRIDES_V2_PATH = pathlib.Path(
    os.environ.get("AO_POOL_QUOTA_OVERRIDES_V2_FILE", "~/.ao/state/model-pool-quota-overrides.v2.json")
).expanduser()
QUOTA_PROVIDERS = ("codex", "agy-gemini", "agy-claude", "kimi-code", "bailian", "minimax", "codebuddy")
FAST_PROVIDERS = {"codex", "kimi-code", "bailian", "minimax", "codebuddy"}
AGY_PROVIDERS = {"agy-gemini", "agy-claude"}
MAX_AGE = {**{p: 900.0 for p in FAST_PROVIDERS}, **{p: 1800.0 for p in AGY_PROVIDERS}}
UNVERIFIED_MAX_AGE = {**{p: 120.0 for p in FAST_PROVIDERS}, **{p: 600.0 for p in AGY_PROVIDERS}}
AUTH_BLOCK_TTL = {**{p: 300.0 for p in FAST_PROVIDERS}, **{p: 900.0 for p in AGY_PROVIDERS}}
REFRESH_TTL = {**{p: QUOTA_FAST_TTL_SEC for p in FAST_PROVIDERS}, **{p: QUOTA_AGY_TTL_SEC for p in AGY_PROVIDERS}}
AUTH_EXEC_ENUM = {
    "codex": {"no_active_account"},
    "minimax": {"auth_invalid"},
    "agy-gemini": {"auth_required"},
    "agy-claude": {"auth_required"},
}
FILE_SIG_IDENTITY = {"minimax": "minimax", "kimi-code": "kimi", "bailian": "bailian", "codebuddy": "workbuddy_billing"}
PUBLIC_STATUS_ENUM = {
    "ok", "no_active_account", "auth_not_authorized", "capacity_unknown", "auth_invalid", "probe_denied",
    "auth_required", "token_expired", "session_expired", "no_credentials", "timeout", "error", "parse_error",
    "no_bucket", "no_quota_data", "empty_windows", "zero_total", "agy_not_installed", "bl_not_installed",
    "http_4xx", "http_5xx", "other",
}
PUBLIC_SOURCE_ENUM = {
    "ao/agents/codex/accounts", "agy -p /usage", "agy statusLine", "api.kimi.com/coding/v1/usages",
    "bl usage token-plan", "coding_plan/remains", "workbuddy.cn/billing/meter", "widget_snapshot",
    "daemon_snapshot", "manual_override", "v1", "unknown",
}
ERROR_CLASS_ENUM = {"timeout", "network", "http", "parse", "auth", "config"}
OVERRIDE_REASON_ENUM = {"session_signal", "manual", "identity_mismatch", "expired"}


def resolve_pools_path(explicit: str | None) -> pathlib.Path:
    configured = os.environ.get("AI_QUOTA_POOLS")
    if configured or explicit:
        p = pathlib.Path(explicit or configured).expanduser().resolve()
        if configured and p != pathlib.Path(configured).expanduser().resolve():
            raise ValueError("POOLS_SOURCE_MISMATCH")
        if not p.is_file():
            raise FileNotFoundError(f"Pools file not found: {p}")
        return p
    # Default to the global SSOT so long-lived AO orchestrator worktrees never stay pinned
    # to stale branch snapshots of MODEL-POOLS.json. Set AO_POOL_USE_LOCAL=1 or pass --pools
    # when a repository intentionally overrides the global pool.
    local = pathlib.Path.cwd() / "MODEL-POOLS.json"
    if os.environ.get("AO_POOL_USE_LOCAL") == "1" and local.is_file():
        return local
    if DEFAULT_POOLS_FALLBACK.is_file():
        return DEFAULT_POOLS_FALLBACK
    if local.is_file():
        return local
    raise FileNotFoundError(f"MODEL-POOLS.json not found in {DEFAULT_POOLS_FALLBACK} or cwd")


def pool_source(path, raw):
    return dict(pools_path=str(path.resolve()), revision=routing.pool_revision(raw))


def sync_execution_accounts():
    path = accounts.accounts_path()
    with _file_lock(path.with_suffix(".lock")):
        previous = read_widget_snapshot(path)
        port = _pool_catalog_port()
        data = _local_catalog(port, "accounts?cached=true", timeout=1) if port else None
        rows = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            rows = None
        members = accounts.reconcile(accounts.directory(previous), rows)
        directory = dict(version=1, members=members)
        if members and previous != directory:
            _write_json_0600(path, directory)


def _project_accounts_locked(command=None):
    path = accounts.links_path()
    with _file_lock(path.with_suffix(".lock")):
        previous = read_widget_snapshot(path) if path.exists() else dict(version=1, links=[])
        links = (previous or {}).get("links")
        exclusions = (previous or {}).get("unlinked", [])
        valid = (isinstance(exclusions, list) and all(isinstance(key, str) for key in exclusions)
                 and isinstance(links, list) and previous.get("version") == 1
                 and all(isinstance(x, dict) and x.get("channel") in routing.REGISTRY
                         and isinstance(x.get("ao_account_key"), str)
                         and isinstance(x.get("quota_account_key"), str) for x in links))
        if not valid:
            if command:
                raise ValueError("LINK_CONFLICT")
            return daemon_bucket_quotas(_daemon_snapshot_v2_path(), time.time(), links=None)
        current = links.copy()
        unlinked = set(exclusions)
        buckets = daemon_bucket_quotas(_daemon_snapshot_v2_path(), time.time(), links=current,
                                       unlinked=unlinked, command=command)
        if current != links:
            _write_json_0600(path, dict(version=1, links=current, unlinked=sorted(unlinked)))
        return buckets


WINDOW_FIELDS = ("burst_remaining_pct", "weekly_remaining_pct", "weekly_reset_at",
                 "monthly_remaining_pct", "monthly_reset_at")


def _mirror_accounts(cache, buckets):
    existing = cache.get("buckets") if isinstance(cache.get("buckets"), dict) else {}
    for provider in routing.NATIVE:
        if provider in buckets.managed or cache["providers"].get(provider, {}).get("account_key"):
            cache["providers"].pop(provider, None)
    records = {}
    for key, view in buckets.items():
        if not view["paired"]:
            continue
        provider = key.split("::")[0]
        prev = existing.get(key) if isinstance(existing.get(key), dict) else None
        fetched = view.get("fetched_at")
        now = fetched if fetched is not None else time.time()
        record = _base_obs(provider, view["status"], "ok" if not view["error_code"] else "capacity_unknown",
                           now=now, source="daemon_snapshot",
                           remaining_pct=view["remaining_pct"], cycle_period=view.get("cycle_period"),
                           cycle_remaining_pct=view.get("cycle_remaining_pct"),
                           cycle_reset_at=view.get("cycle_reset_at"),
                           **{key: view.get(key) for key in WINDOW_FIELDS})
        record.update(account_key=view["account_key"], error_code=view["error_code"])
        if prev is not None:
            ignore = {"generation"} if fetched is not None else {"generation", "obs_started_at", "observed_at", "identity_verified_at"}
            lo_ignore = {"generation"} if fetched is not None else {"generation", "observed_at"}

            def _norm_mirror(rec):
                out = {k: v for k, v in rec.items() if k not in ignore}
                if isinstance(out.get("last_ok"), dict):
                    out["last_ok"] = {k: v for k, v in out["last_ok"].items() if k not in lo_ignore}
                return out

            if (isinstance(prev.get("generation"), str) and prev["generation"]
                    and set(prev.keys()) == set(record.keys())
                    and _norm_mirror(prev) == _norm_mirror(record)):
                record = prev
        records[key] = record
        if view["is_default"]:
            cache["providers"][provider] = record
    cache["buckets"] = records


def account_buckets(*, mirror=False, command=None):
    """All projections now mirror managed data, including former read-only callers."""
    sync_execution_accounts()
    with _file_lock(_v2_lock_path()):
        cache = _read_v2_cache_locked() if DEFAULT_QUOTA_CACHE_V2_PATH.exists() else None
        buckets = _project_accounts_locked(command)
        if buckets.managed or (cache and _has_account_cache(cache)):
            if cache is None:
                cache = _read_v2_cache_locked(seed_only=True)
            _mirror_accounts(cache, buckets)
            _write_json_0600(DEFAULT_QUOTA_CACHE_V2_PATH, cache)
    now = time.time()
    overrides = (_read_json_dict(DEFAULT_QUOTA_OVERRIDES_V2_PATH) or {}).get("buckets", {})
    for key, view in buckets.items():
        entry = overrides.get(key) if isinstance(overrides, dict) else None
        if not isinstance(entry, dict) or not view.get("remaining_pct"):
            continue
        pct, until = entry.get("remaining_pct"), entry.get("until")
        if (type(pct) in (int, float) and 0 <= pct <= 100 and type(until) in (int, float)
                and (until == 0 or until > now) and entry.get("identity_version")
                and entry["identity_version"] == view["identity_version"]):
            view.update(remaining_pct=pct, quota_state="override", recommendation_eligible=pct > 0)
    return buckets


def load_pools(path: pathlib.Path) -> dict[str, list[dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    pools = data.get("pools")
    if not isinstance(pools, dict):
        raise ValueError(f"Invalid MODEL-POOLS.json (missing 'pools' object): {path}")
    return pools


POOL_HARNESSES = {"ao-agy": "agy", "ao-codex": "codex", "ao-kimi": "kimi", "codebuddy-cli": None}
POOL_ROLES = ("worker", "planner", "reviewer")


def model_capability(channel: str, model: str) -> dict[str, Any]:
    if not isinstance(channel, str) or channel not in POOL_HARNESSES:
        raise ValueError("不支持的模型来源")
    if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}", model)
            or re.search("[a-fA-F0-9]{16}", model)):
        raise ValueError("模型名须以字母或数字开头，仅允许字母、数字及 . _ / : -，最长 128 字符")
    mode, hint = "levels", ""
    if channel == "ao-agy":
        mode, levels, hint = "none", [], "由模型名档位控制（禁止传 effort）"
    elif channel == "ao-codex":
        levels = ["low", "medium", "high", "ultra"]
    elif channel == "codebuddy-cli":
        levels = ["low", "medium", "high", "max"]
    elif model.startswith(("kimi-code/", "minimax/")) or model == "bailian/glm-5.4":
        levels = ["off", "low", "medium", "high", "xhigh", "max"]
    else:
        mode, levels, hint = "binary", ["off", "on"], "二元思考开关（仅支持 off / on）"
    return dict(effort_mode=mode, allowed_efforts=levels,
                supports_fast=channel == "ao-codex", effort_hint=hint,
                **routing.capability(quota_provider_for_entry(dict(channel=channel, model=model))))


POOL_CATALOG_TIMEOUT_SEC = 6.0
POOL_CATALOG_TTL_SEC = 60.0
POOL_CATALOG_RETRY_SEC = 10.0
CODEBUDDY_CATALOG_TIMEOUT_SEC = 8.0
CODEBUDDY_CATALOG_TTL_SEC = 300.0
_POOL_CATALOG_LOCK = threading.Lock()
_POOL_CATALOG_CACHE: dict[tuple[int, str], dict[str, Any]] = {}


def _codebuddy_cli_binary() -> str | None:
    return shutil.which("codebuddy")


def _codebuddy_catalog_timeout() -> float:
    if POOL_CATALOG_TIMEOUT_SEC < 6.0:
        return min(CODEBUDDY_CATALOG_TIMEOUT_SEC, POOL_CATALOG_TIMEOUT_SEC)
    return CODEBUDDY_CATALOG_TIMEOUT_SEC


def _fetch_codebuddy_models(*, timeout: float) -> list[str] | None:
    binary = _codebuddy_cli_binary()
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "--help"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if proc.returncode != 0:
        return None
    block = []
    for line in (proc.stdout or "").splitlines():
        if not block:
            if not re.match(r"^[ \t]*--model(?:[ ,<]|$)", line):
                continue
        elif not line.strip() or not line.startswith((" ", "\t")) or line.lstrip().startswith("-"):
            break
        block.append(line)
    match = re.search(r"Currently supported:\s*\(([^)]+)\)", "\n".join(block))
    if not match:
        return None
    valid: dict[str, None] = {}
    for item in match.group(1).split(","):
        name = item.strip()
        if not name:
            continue
        with contextlib.suppress(ValueError):
            model_capability("codebuddy-cli", name)
            valid.setdefault(name, None)
    return list(valid) or None


def _pool_catalog_port() -> int | None:
    """Parse loopback AO port; reject non-loopback hosts and out-of-range ports."""
    base = get_ao_api_base()
    if not re.fullmatch(r"http://(?:localhost|127\.0\.0\.1):[0-9]{1,5}/?", base):
        return None
    port = int(base.rstrip("/").split(":")[-1])
    return port if 1 <= port <= 65535 else None


def _valid_catalog_ids(channel: str, models: Any) -> list[str]:
    if not isinstance(models, list):
        return []
    valid: dict[str, None] = {}
    for item in models:
        if not isinstance(item, dict):
            continue
        name = item.get("id")
        with contextlib.suppress(ValueError):
            model_capability(channel, name)
            valid.setdefault(name, None)
    return list(valid)


def _local_catalog(port, path, *, timeout):
    """Read a local AO catalog. Never follow redirects or use a proxy."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", f"/api/v1/agents/{path}")
        response = conn.getresponse()
        if response.status != 200:
            return None
        return json.loads(response.read(512 * 1024))
    except (OSError, ValueError, AttributeError, OverflowError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _fetch_channel_models(port: int, channel: str, agent: str, *, timeout: float) -> list[str] | None:
    data = _local_catalog(port, f"{agent}/models", timeout=timeout)
    if isinstance(data, dict) and isinstance(data.get("models"), list):
        return _valid_catalog_ids(channel, data["models"])


def _refresh_pool_channel(port: int, channel: str, agent: str | None, timeout: float, entry: dict[str, Any]) -> None:
    models = None
    try:
        if channel == "codebuddy-cli":
            models = _fetch_codebuddy_models(timeout=timeout)
        else:
            models = _fetch_channel_models(port, channel, agent, timeout=timeout)
    finally:
        success_ttl = CODEBUDDY_CATALOG_TTL_SEC if channel == "codebuddy-cli" else POOL_CATALOG_TTL_SEC
        ttl = success_ttl if models else POOL_CATALOG_RETRY_SEC
        with _POOL_CATALOG_LOCK:
            if _POOL_CATALOG_CACHE.get((port, channel)) is entry:
                if models:
                    entry["models"] = models
                entry["next_refresh"] = time.monotonic() + ttl
                entry["inflight"] = False


def _cached_pool_models() -> dict[str, list[str]]:
    """Return cached catalog immediately and refresh stale channels in daemon threads."""
    port = _pool_catalog_port()
    now = time.monotonic()
    result: dict[str, list[str]] = {}
    to_start: list[tuple[int, str, str | None, float, dict[str, Any]]] = []
    with _POOL_CATALOG_LOCK:
        timeout = POOL_CATALOG_TIMEOUT_SEC
        for channel, agent in POOL_HARNESSES.items():
            if channel == "codebuddy-cli":
                key_port, req_timeout = 0, _codebuddy_catalog_timeout()
            elif agent and port is not None:
                key_port, req_timeout = port, timeout
            else:
                continue
            key = (key_port, channel)
            entry = _POOL_CATALOG_CACHE.get(key)
            if entry is None:
                entry = {"models": None, "next_refresh": 0.0, "inflight": False}
                _POOL_CATALOG_CACHE[key] = entry
            if entry["models"] is not None:
                result[channel] = list(entry["models"])
            if not entry["inflight"] and now >= entry["next_refresh"]:
                entry["inflight"] = True
                to_start.append((key_port, channel, agent, req_timeout, entry))
    for key_port, channel, agent, req_timeout, entry in to_start:
        try:
            threading.Thread(
                target=_refresh_pool_channel,
                args=(key_port, channel, agent, req_timeout, entry),
                daemon=True,
                name=f"ao-pool-catalog-{channel}",
            ).start()
        except RuntimeError:
            with _POOL_CATALOG_LOCK:
                if _POOL_CATALOG_CACHE.get((key_port, channel)) is entry:
                    entry["inflight"] = False
                    entry["next_refresh"] = time.monotonic() + POOL_CATALOG_RETRY_SEC
    return result


def discover_pool_models() -> dict[str, list[str]]:
    """Read local catalog IDs concurrently. Never follow redirects or use a proxy."""
    port = _pool_catalog_port()
    timeout = POOL_CATALOG_TIMEOUT_SEC
    result: dict[str, list[str]] = {}
    lock = threading.Lock()
    threads = []
    timeouts = []

    def worker(channel: str, agent: str | None, req_timeout: float) -> None:
        if channel == "codebuddy-cli":
            models = _fetch_codebuddy_models(timeout=req_timeout)
        elif port is not None:
            models = _fetch_channel_models(port, channel, agent, timeout=timeout)
        else:
            models = None
        if models is not None:
            with lock:
                result[channel] = models

    for channel, agent in POOL_HARNESSES.items():
        if channel == "codebuddy-cli":
            req_timeout = _codebuddy_catalog_timeout()
        elif agent and port is not None:
            req_timeout = timeout
        else:
            continue
        t = threading.Thread(target=worker, args=(channel, agent, req_timeout), daemon=True)
        t.start()
        threads.append(t)
        timeouts.append(req_timeout)
    deadline = time.monotonic() + max(timeouts, default=0.0)
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    with lock:
        return dict(result)


def pools_payload(path: pathlib.Path, *, channel=None, model=None, async_catalog: bool = False) -> dict[str, Any]:
    path = resolve_pools_path(path)
    raw = path.read_bytes()
    pools = json.loads(raw)["pools"]
    buckets = account_buckets()
    capabilities = {key: {} for key in POOL_HARNESSES}
    roles = {role: [] for role in POOL_ROLES}
    for role, rows in roles.items():
        for index, entry in enumerate(pools.get(role, [])):
            ch, name = entry["channel"], entry["model"]
            cap = model_capability(ch, name)
            capabilities[ch][name] = cap
            rows.append(dict(index=index, channel=ch, model=name, effort=entry.get("effort"),
                             weight=entry.get("weight", 1), enabled=entry.get("enabled", True),
                             fast=entry.get("fast", False), tier=entry.get("tier"),
                             note=fp.redact_error(entry.get("note")) or None, **cap,
                             **routing.binding(entry, cap["quota_provider"], buckets)))
    catalog = _cached_pool_models() if async_catalog else discover_pool_models()
    for ch, names in catalog.items():
        for name in names:
            with contextlib.suppress(ValueError):
                capabilities[ch][name] = model_capability(ch, name)
    channels = [dict(channel=ch, models=list(caps)) for ch, caps in capabilities.items()]
    # A custom model can be previewed without adding it to the catalog.
    if channel is not None or model is not None:
        cap = model_capability(channel, model)
        capabilities[channel][model] = cap
    return dict(ok=True, **pool_source(path, raw), roles=roles, channel_accounts=routing.channel_accounts(buckets),
                channels=channels, model_capabilities=capabilities)


def _edited_entry(old, fields, pools):
    entry = {**old, **fields}
    ch, model = entry.get("channel"), entry.get("model")
    cap = model_capability(ch, model)
    if "account" in fields and fields["account"] is None:
        raise ValueError("恢复自动须明确指定 default")
    key = routing.account_key(entry.get("account"))
    if key != "default" and ("account" in fields or ch != old.get("channel")
                             or model != old.get("model") or (fields.get("enabled") and not old.get("enabled", True))):
        if not routing.executable(cap):
            raise ValueError("该来源尚未验证全程锁定，不能指定账号")
        if f"{cap['quota_provider']}::{key}" not in account_buckets():
            raise ValueError("账号不存在")
    if (ch, model) != (old.get("channel"), old.get("model")):
        # Never carry a stale family into provider selection or reviewer exclusions.
        family = next((r["family"] for role in POOL_ROLES for r in pools.get(role, [])
                       if r.get("model") == model and r.get("channel") == ch and r.get("family")), None)
        name = model.lower().rsplit("/", 1)[-1]
        entry["family"] = family or next((key for key in ("claude", "gemini", "kimi", "minimax",
            "qwen", "deepseek", "glm") if name.startswith(key)), "openai" if ch == "ao-codex" else name)
        if ch != old.get("channel"):
            entry.pop("binary", None)
        for key in ("effort", "fast"):
            if key not in fields:
                entry.pop(key, None)
    harness = POOL_HARNESSES[ch]
    if harness:
        entry["harness"] = harness
    else:
        entry.pop("harness", None)
    weight = entry.setdefault("weight", 1)
    if type(weight) not in (int, float) or not 0.5 <= weight <= 10:
        raise ValueError("权重必须为 0.5 至 10 的数字")
    if type(entry.setdefault("enabled", True)) is not bool or type(entry.get("fast", False)) is not bool:
        raise ValueError("enabled 和 fast 必须为布尔值")
    if not cap["supports_fast"]:
        if entry.get("fast"):
            raise ValueError("该模型不支持 Fast")
        entry.pop("fast", None)
    effort = entry.get("effort")
    if effort in (None, ""):
        entry.pop("effort", None)
    elif effort not in cap["allowed_efforts"]:
        raise ValueError(cap["effort_hint"] or "思考强度仅支持 " + " / ".join(cap["allowed_efforts"]))
    return entry


def update_pool_entry(path: pathlib.Path, *, role=None, action="update", index=None,
                      revision=None, **fields) -> None:
    if role not in POOL_ROLES or action not in ("add", "update", "delete"):
        raise ValueError("角色或操作无效")
    has_source = "pools_path" in fields
    source = fields.pop("pools_path", None)
    if fields.keys() - {"model", "channel", "account", "weight", "enabled", "effort", "fast"}:
        raise ValueError("包含不可修改的字段")
    if action == "delete" and fields:
        raise ValueError("删除时请只提交角色和索引")
    path = resolve_pools_path(path)
    with _file_lock(path.with_name(path.name + ".lock")):
        raw = path.read_bytes()
        root = json.loads(raw)
        pools = root["pools"]
        # An explicit pool can change to a byte-identical file, even for automatic rows.
        require_source = (os.environ.get("AI_QUOTA_POOLS") or "account" in fields
                          or any(r.get("account") not in (None, "default") for rows in pools.values() for r in rows)
                          or account_buckets().managed)
        if (require_source or has_source) and source != str(path):
            raise ValueError("POOLS_SOURCE_MISMATCH")
        if (require_source or revision is not None) and routing.pool_revision(raw) != revision:
            raise ValueError("模型池版本缺失或已变更，请刷新后重试")
        rows = pools.setdefault(role, [])
        if action == "add":
            if index is not None:
                raise ValueError("新增时请勿指定索引")
            rows.append(_edited_entry({}, fields, pools))
        elif type(index) is not int or not 0 <= index < len(rows):
            raise ValueError("条目索引无效，请刷新模型池")
        elif action == "delete":
            del rows[index]
        else:
            rows[index] = _edited_entry(rows[index], fields, pools)
        if action != "delete":
            keys = [(r["channel"], r["model"], routing.account_key(r.get("account")))
                    for r in rows if r.get("enabled", True)]
            if len(set(keys)) != len(keys):
                raise ValueError("启用的模型与账号组合重复")
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            try:
                tmp.write((json.dumps(root, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                pathlib.Path(tmp.name).unlink(missing_ok=True)


def pool_http(handler, path, refresh):
    """Shared loopback handler, after the bridge has checked Host and method."""
    try:
        if handler.command == "GET":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
            return 200, pools_payload(path, async_catalog=True,
                                      **{k: query[k][0] for k in ("channel", "model") if k in query})
        origin = handler.headers.get_all("Origin") or []
        if origin and (len(origin) != 1 or origin[0] != "http://" + handler.headers["Host"]):
            return 403, dict(ok=False, error="禁止跨站写入")
        if (handler.headers.get_content_type() != "application/json"
                or handler.headers.get("Transfer-Encoding")
                or len(handler.headers.get_all("Content-Length") or []) != 1):
            raise ValueError("请提交 JSON 格式的请求")
        length = handler.headers["Content-Length"]
        if not re.fullmatch("[0-9]{1,5}", length) or not 0 < int(length) <= 16384:
            raise ValueError("请求长度无效")
        handler.connection.settimeout(2)
        change = json.loads(handler.rfile.read(int(length)))
        if not isinstance(change, dict) or "path" in change:
            raise ValueError("请求必须是有效的修改对象")
        update_pool_entry(path, **change)
    except (json.JSONDecodeError, UnicodeError, KeyError, TypeError, AttributeError, RecursionError):
        return 400, dict(ok=False, error="模型池或请求格式无效")
    except ValueError as exc:
        if str(exc) == "POOLS_SOURCE_MISMATCH":
            return 400, dict(ok=False, error=str(exc), message="模型池来源缺失或不一致，请重读模型池或升级客户端")
        return 400, dict(ok=False, error=str(exc))
    except OSError:
        return 400, dict(ok=False, error="模型池读写失败，请检查权限")
    refresh()
    result = pools_payload(path, async_catalog=True)
    return 200, dict(ok=True, updated=True, pools=result, pools_path=result["pools_path"], revision=result["revision"])


def load_cooldowns(path: pathlib.Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
    except Exception:
        return {}
    now = time.time()
    valid: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        try:
            until = float(v.get("until", 0))
        except (TypeError, ValueError):
            continue
        if math.isfinite(until) and until > now:
            # Legacy model-only records never follow a changing default.
            channel, key = v.get("channel"), v.get("account_key")
            if "|" not in k and channel in routing.REGISTRY and isinstance(key, str):
                member = (registry_members(channel) or {}).get(key, {})
                if v.get("identity_version") and v["identity_version"] == dispatch.identity_version(member):
                    k = f"{channel}|{k}|{key}"
            valid[k] = v
    return valid


def save_cooldowns(path: pathlib.Path, data: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cooldown-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def get_ao_api_base() -> str:
    env = os.environ.get("AO_API_BASE")
    if env:
        return env
    port = 3001
    running = pathlib.Path("~/.ao/running.json").expanduser()
    if running.is_file():
        try:
            info = json.loads(running.read_text(encoding="utf-8"))
            if isinstance(info.get("port"), int):
                port = info["port"]
        except Exception:
            pass
    return f"http://127.0.0.1:{port}"


def request_ao_json(
    method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: int = 30
) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{get_ao_api_base()}/api/v1/{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with _local_opener().open(request, timeout=timeout) as response:
        return json.load(response)


def send_kimi_task(
    session_id: str,
    request_id: str,
    sender_id: str,
    prompt: str,
    effort: str | None = None,
) -> str | None:
    target = urllib.parse.quote(session_id, safe="")
    path = f"sessions/{target}/conversation"
    config = request_ao_json("GET", f"{path}/config-options")
    # The top-level AO approval policy and Kimi's native ACP mode are separate.
    if not kimi_auto_enabled(config):
        config = request_ao_json("PATCH", f"{path}/config-options/mode", {"value": KIMI_PERMISSION_MODE})
        if not kimi_auto_enabled(config):
            raise RuntimeError("Kimi 未确认启用 Never Ask，首条任务尚未发送")

    if effort:
        target_effort = str(effort)
        if kimi_config_value(config, "thinking") != target_effort:
            config = request_ao_json("PATCH", f"{path}/config-options/thinking", {"value": target_effort})
            actual_effort = kimi_config_value(config, "thinking")
            if actual_effort != target_effort:
                raise RuntimeError(
                    f"Kimi 未确认启用思考档位 thinking={target_effort}（当前={actual_effort}），首条任务尚未发送"
                )

    result = request_ao_json("POST", f"{path}/steer-or-send", {
        "text": prompt,
        "clientMessageId": request_id,
        "senderSessionId": sender_id,
    })
    if result.get("outcome") != "sent" and not result.get("duplicate"):
        raise RuntimeError("AO 未确认收到首条任务")
    return kimi_config_value(config, "thinking")


def kimi_config_value(config: dict[str, Any], option_id: str) -> str | None:
    for option in config.get("options", []):
        if option.get("id") == option_id:
            val = option.get("currentValue")
            return str(val) if val is not None else None
    return None


def kimi_auto_enabled(config: dict[str, Any]) -> bool:
    return kimi_config_value(config, "mode") == KIMI_PERMISSION_MODE


def prepare_codex_fast(session_id, effort, verify):
    target = urllib.parse.quote(session_id, safe="")
    path = f"sessions/{target}/conversation"
    settings_payload: dict[str, Any] = {"fastMode": True}
    if effort:
        settings_payload["reasoningEffort"] = str(effort)

    settings: dict[str, Any] = {}
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            verify()
            settings = request_ao_json("PATCH", f"{path}/settings", settings_payload)
            last_err = None
            break
        except urllib.error.HTTPError as e:
            if e.code in (409, 503) and attempt < 2:
                last_err = e
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    if last_err is not None:
        raise last_err
    if settings.get("fastMode") is not True:
        raise RuntimeError("Codex 未确认启用 Fast 模式，首条任务尚未发送")

    return {"fastMode": True}


def conversation_empty(path):
    state = request_ao_json("GET", path, timeout=3)
    return (isinstance(state, dict) and state.get("messages") == [] and not state.get("inFlight")
            and not state.get("activeTurn") and not state.get("turnCount"))


def build_command_hint(entry: dict[str, Any], role: str) -> str:
    ch = entry.get("channel")
    model = entry["model"]
    if ch == "ao-agy":
        return f"ao spawn --project <project-id> --kind worker --harness agy --model {model} --mode chat --name '<{role}任务>' --prompt '<prompt>'"
    if ch == "ao-codex":
        effort = entry.get("effort")
        fast = bool(entry.get("fast", False))
        if fast:
            eff_desc = f", effort={effort}" if effort else ""
            return (
                f"ao-pool spawn --role {role} --project <project-id> --name '<{role}任务>' --prompt '<prompt>' "
                f"# AO Codex Chat (model={model}{eff_desc}, fastMode=true)"
            )
        effort_part = f" --effort {effort}" if effort else ""
        return f"ao spawn --project <project-id> --kind worker --harness codex --model {model}{effort_part} --mode chat --name '<{role}任务>' --prompt '<prompt>'"
    if ch == "ao-kimi":
        effort = entry.get("effort")
        eff_part = f", thinking={effort}" if effort else ""
        return (
            f"ao-pool spawn --role {role} --project <project-id> --name '<{role}任务>' --prompt '<prompt>' "
            f"# AO Kimi Chat (model={model}{eff_part}, Never Ask)"
        )
    if ch == "codebuddy-cli":
        effort = entry.get("effort")
        eff_part = f", effort={effort}" if effort else ""
        return (
            f"ao-pool spawn --role {role} --project <project-id> --name '<{role}任务>' --prompt '<prompt>' "
            f"# WorkBuddy/CodeBuddy 托管 worktree + headless(-p) 后台执行（model={model}{eff_part}，日志见 ~/.ao/state/codebuddy-logs/）"
        )
    return f"# channel={ch} model={model}"


def quota_provider_for_entry(entry: dict[str, Any]) -> str:
    ch = str(entry.get("channel") or "")
    model = str(entry.get("model") or "")
    if ch == "ao-codex":
        return "codex"
    if ch == "ao-agy":
        name = model.lower().rsplit("/", 1)[-1]
        if name.startswith("gemini-"):
            return "agy-gemini"
        if name.startswith("claude-") and not name.startswith("claude-code"):
            return "agy-claude"
        return "unknown"
    if ch == "codebuddy-cli":
        return "codebuddy"
    if model.startswith("minimax/"):
        return "minimax"
    if model.startswith("kimi-code/"):
        return "kimi-code"
    if model.startswith("bailian/"):
        return "bailian"
    return "unknown"


def _local_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _widget_snapshot_path() -> pathlib.Path:
    env = os.environ.get("AO_POOL_WIDGET_SNAPSHOT_FILE")
    if env:
        return pathlib.Path(env).expanduser()
    return pathlib.Path.home() / ".config/ai-quota-hud/widget-snapshot.json"


def _manual_snapshot_path() -> pathlib.Path:
    env = os.environ.get("AO_POOL_MANUAL_SNAPSHOT_FILE")
    if env:
        return pathlib.Path(env).expanduser()
    bdir = os.environ.get("AO_QUOTA_BRIDGE_STATE_DIR")
    if bdir:
        return pathlib.Path(bdir).expanduser() / "manual-widget-snapshot.json"
    return pathlib.Path.home() / ".ao" / "state" / "quota-bridge" / "manual-widget-snapshot.json"


def _provider_resets_path() -> pathlib.Path:
    env = os.environ.get("AO_POOL_PROVIDER_RESETS_FILE")
    if env:
        return pathlib.Path(env).expanduser()
    bdir = os.environ.get("AO_QUOTA_BRIDGE_STATE_DIR")
    if bdir:
        return pathlib.Path(bdir).expanduser() / "provider-resets.json"
    return pathlib.Path.home() / ".ao" / "state" / "quota-bridge" / "provider-resets.json"


def _read_json_dict(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _load_latest_widget_snapshot(
    widget_path: pathlib.Path | None = None,
    manual_path: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """只读读取本地两份 widget 快照（兼容格式 原生 + 手动桥接），按 generatedAt 择新。"""
    if daemon_managed():
        return None
    a = read_widget_snapshot(
        widget_path or _widget_snapshot_path(), timeout=NATIVE_SNAPSHOT_TIMEOUT_SEC
    )
    b = read_widget_snapshot(manual_path or _manual_snapshot_path())
    if a is None:
        return b
    if b is None:
        return a
    ta = _to_epoch_sec(a.get("generatedAt"))
    tb = _to_epoch_sec(b.get("generatedAt"))
    if ta is not None and tb is not None:
        return b if tb > ta else a
    if tb is not None and ta is None:
        return b
    return a


def _snapshot_entry(root: dict[str, Any] | None, provider_id: str) -> dict[str, Any] | None:
    if not isinstance(root, dict):
        return None
    entries = root.get("entries")
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict) and item.get("provider") == provider_id:
                return item
    elif isinstance(entries, dict):
        item = entries.get(provider_id)
        if isinstance(item, dict):
            return item
    return None


def _extract_kimi_monthly_from_local(
    account_fp: str | None = None,
    *,
    widget_path: pathlib.Path | None = None,
    manual_path: pathlib.Path | None = None,
    resets_path: pathlib.Path | None = None,
) -> tuple[float | None, float | None]:
    if not account_fp:
        return None, None
    snap = _load_latest_widget_snapshot(widget_path=widget_path, manual_path=manual_path)
    k_entry = _snapshot_entry(snap, "kimi")
    m_rem: float | None = None
    m_reset: float | None = None
    row_reset_raw: Any = None
    # 两份文件可独立更新，重置文件的指纹不能证明组件余量属于同一账号。
    if k_entry and k_entry.get("account_fp8") == account_fp[:8]:
        rows = k_entry.get("usageRows")
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict) and r.get("id") == "kimi-monthly":
                    pl = r.get("percentLeft")
                    if not isinstance(pl, bool) and isinstance(pl, (int, float)) and math.isfinite(pl) and 0 <= float(pl) <= 100:
                        m_rem = round(float(pl), 1)
                    win = r.get("window")
                    if isinstance(win, dict):
                        row_reset_raw = win.get("resetsAt")
                    break
    pr = _read_json_dict(resets_path or _provider_resets_path())
    if pr and pr.get("kimi_fp8") == account_fp[:8]:
        m_reset = _to_epoch_sec(pr.get("kimi_monthly"))
    if m_reset is None and row_reset_raw is not None:
        m_reset = _to_epoch_sec(row_reset_raw)
    return m_rem, m_reset


def _extract_workbuddy_from_v2_snapshot(
    now: float,
    *,
    daemon_snapshot_path: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    row = daemon_quotas(daemon_snapshot_path or _daemon_snapshot_v2_path(), now).get("codebuddy")
    if not row:
        return None
    return {
        "credits": {k: v for k, v in row.items() if k.startswith("credits_")},
        "remaining_pct": row["remaining_pct"],
        "cycle_reset_at": row["cycle_reset_at"],
        "reset_local": _format_reset_local(row["reset_at"]),
        "observed_at": row["fetched_at"],
    }


def _extract_workbuddy_from_snapshot(
    now: float,
    *,
    widget_path: pathlib.Path | None = None,
    manual_path: pathlib.Path | None = None,
    daemon_snapshot_path: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    v2_hit = _extract_workbuddy_from_v2_snapshot(now, daemon_snapshot_path=daemon_snapshot_path)
    if v2_hit is not None:
        return v2_hit
    snap = _load_latest_widget_snapshot(widget_path=widget_path, manual_path=manual_path)
    wb = _snapshot_entry(snap, "workbuddy")
    if not isinstance(wb, dict):
        return None
    upd_ts = _to_epoch_sec(wb.get("updatedAt"))
    if upd_ts is None or not 0 <= now - upd_ts <= 3600.0:
        return None
    pct: float | None = None
    primary_row: dict[str, Any] | None = None
    rows = wb.get("usageRows")
    if isinstance(rows, list):
        for r in rows:
            if isinstance(r, dict) and (r.get("id") == "primary" or primary_row is None):
                pl = r.get("percentLeft")
                if not isinstance(pl, bool) and isinstance(pl, (int, float)) and math.isfinite(pl) and 0 <= float(pl) <= 100:
                    primary_row = r
                    pct = round(float(pl), 1)
                    if r.get("id") == "primary":
                        break
    prim = wb.get("primary") if isinstance(wb.get("primary"), dict) else {}
    if pct is None and prim:
        pl = prim.get("percentLeft")
        if not isinstance(pl, bool) and isinstance(pl, (int, float)) and math.isfinite(pl) and 0 <= float(pl) <= 100:
            pct = round(float(pl), 1)
        else:
            up = prim.get("usedPercent")
            if not isinstance(up, bool) and isinstance(up, (int, float)) and math.isfinite(up) and 0 <= float(up) <= 100:
                pct = round(max(0.0, min(100.0, 100.0 - float(up))), 1)
    if pct is None:
        return None
    window = (primary_row or {}).get("window")
    window = window if isinstance(window, dict) else {}
    reset_raw = prim.get("resetsAt") or window.get("resetsAt")
    credits = {}
    for part in (prim, window, primary_row or {}):
        desc = part.get("resetDescription")
        if not isinstance(desc, str):
            continue
        match = re.search(r"(?<![\d.,-])(\d+(?:,\d{3})*(?:\.\d+)?)\s*/\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s+credits\b", desc, re.I)
        if match:
            remaining, total = (float(x.replace(",", "")) for x in match.groups())
            if math.isfinite(total) and 0 <= remaining <= total:
                credits = {"credits_remaining": remaining, "credits_total": total, "credits_used": total - remaining}
                break
    return {
        "credits": credits,
        "remaining_pct": pct,
        "cycle_reset_at": _to_epoch_sec(reset_raw),
        "reset_local": _format_reset_local(reset_raw),
    }


def _format_reset_local(ts_or_iso: Any) -> str:
    tz = datetime.timezone(datetime.timedelta(hours=8))
    if isinstance(ts_or_iso, (int, float)) and ts_or_iso > 0:
        sec = ts_or_iso / 1000.0 if ts_or_iso > 1e11 else float(ts_or_iso)
        return datetime.datetime.fromtimestamp(sec, tz).strftime("%m-%d %H:%M")
    if isinstance(ts_or_iso, str) and ts_or_iso.strip():
        s = ts_or_iso.strip()
        if s.startswith("1970-01-01"):
            return "-"
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(tz)
            return dt.strftime("%m-%d %H:%M")
        except ValueError:
            return s
    return "-"


V2_CACHE_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["schema", "providers"],
    "additionalProperties": False,
    "properties": {
        "schema": {"const": 2},
        "migrated_from_v1_at": {"type": ["number", "null"]},
        "buckets": {
            "$ref": "#/properties/providers",
            "propertyNames": {"pattern": "^[^:]+::[^:]+$"},
        },
        "providers": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "required": ["provider", "status", "status_class", "account_fp", "identity_source", "generation", "obs_started_at", "observed_at", "identity_verified_at"],
                "additionalProperties": False,
                "properties": {
                    "provider": {"enum": list(QUOTA_PROVIDERS)},
                    "account_key": {"type": "string"},
                    "error_code": {"type": ["string", "null"]},
                    "status": {"type": "string", "maxLength": 32},
                    "status_class": {"enum": ["ok", "auth_exec", "probe_denied", "capacity_unknown", "transient", "config"]},
                    "remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "cycle_period": {"enum": ["weekly", "monthly", None]},
                    "cycle_reset_at": {"type": ["number", "null"]},
                    "cycle_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "burst_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "weekly_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "weekly_reset_at": {"type": ["number", "null"]},
                    "monthly_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                    "monthly_reset_at": {"type": ["number", "null"]},
                    "credits_total": {"type": ["number", "null"]},
                    "credits_used": {"type": ["number", "null"]},
                    "credits_remaining": {"type": ["number", "null"]},
                    "detail": {"type": "string", "maxLength": 120},
                    "reset_local": {"type": "string", "maxLength": 32},
                    "source": {"type": "string", "maxLength": 64},
                    "account_fp": {"type": ["string", "null"], "pattern": "^[0-9a-f]{16}$"},
                    "exec_fp": {"type": ["string", "null"], "pattern": "^[0-9a-f]{16}$"},
                    "probe_is_exec": {"type": ["boolean", "null"]},
                    "evidence_sig": {"type": ["string", "null"], "pattern": "^[0-9a-f]{12}$"},
                    "identity_source": {"type": "string", "maxLength": 32},
                    "account_revision": {"type": ["integer", "null"]},
                    "generation": {"type": "string", "pattern": "^[0-9a-f]{12}$"},
                    "obs_started_at": {"type": "number"},
                    "observed_at": {"type": "number"},
                    "identity_verified_at": {"type": "number"},
                    "error_class": {"enum": [None, "timeout", "network", "http", "parse", "auth", "config"]},
                    "consecutive_errors": {"type": "integer", "minimum": 0},
                    "race_count": {"type": "integer", "minimum": 0},
                    "last_race_at": {"type": ["number", "null"]},
                    "last_ok": {
                        "type": ["object", "null"],
                        "required": ["remaining_pct", "observed_at", "account_fp", "generation"],
                        "additionalProperties": False,
                        "properties": {
                            "remaining_pct": {"type": "number", "minimum": 0, "maximum": 100},
                            "cycle_period": {"enum": ["weekly", "monthly", None]},
                            "cycle_reset_at": {"type": ["number", "null"]},
                            "cycle_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                            "burst_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                            "weekly_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                            "weekly_reset_at": {"type": ["number", "null"]},
                            "monthly_remaining_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
                            "monthly_reset_at": {"type": ["number", "null"]},
                            "kimi_month_total_observed": {"type": "boolean"},
                            "credits_total": {"type": ["number", "null"]},
                            "credits_used": {"type": ["number", "null"]},
                            "credits_remaining": {"type": ["number", "null"]},
                            "observed_at": {"type": "number"},
                            "account_fp": {"type": ["string", "null"], "pattern": "^[0-9a-f]{16}$"},
                            "generation": {"type": "string", "pattern": "^[0-9a-f]{12}$"},
                            "detail": {"type": "string", "maxLength": 120},
                            "reset_local": {"type": "string", "maxLength": 32},
                        },
                    },
                },
            },
        },
    },
}


def _gen12() -> str:
    return uuid.uuid4().hex[:12]


def _v2_lock_path() -> pathlib.Path:
    return DEFAULT_QUOTA_CACHE_V2_PATH.with_name(DEFAULT_QUOTA_CACHE_V2_PATH.name + ".lock")


def _overrides_v2_lock_path() -> pathlib.Path:
    return DEFAULT_QUOTA_OVERRIDES_V2_PATH.with_name(DEFAULT_QUOTA_OVERRIDES_V2_PATH.name + ".lock")


def _ensure_private_dir(path: pathlib.Path) -> None:
    """工具新建的私有目录从创建时设 0700；既有（含自选共享）父目录权限保持不变。"""
    if path.exists():
        return
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


@contextlib.contextmanager
def _file_lock(lock_path: pathlib.Path):
    _ensure_private_dir(lock_path.parent)
    f = open(lock_path, "a+", encoding="utf-8")
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        f.close()


def _write_json_0600(path: pathlib.Path, data: Any) -> None:
    payload = (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    try:
        st = os.lstat(path)
        if (stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600
                and st.st_size == len(payload) and path.read_bytes() == payload):
            return
    except OSError:
        pass
    _ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _has_account_cache(data):
    return bool(data.get("buckets")) or any(v.get("account_key") for v in data["providers"].values())


def _write_v2_cache(data: dict[str, Any]) -> None:
    if _has_account_cache(data) or accounts.accounts_path().exists() or accounts.links_path().exists():
        _mirror_accounts(data, _project_accounts_locked())
    _write_json_0600(DEFAULT_QUOTA_CACHE_V2_PATH, data)


def _empty_v2() -> dict[str, Any]:
    return {"schema": 2, "migrated_from_v1_at": None, "providers": {}}


def _classify_v1_status(rec: dict[str, Any]) -> str:
    st = str(rec.get("status") or "")
    if st == "ok":
        return "transient" if rec.get("last_error") else "ok"
    if st in ("no_active_account",):
        return "auth_exec"
    if st in ("auth_invalid", "auth_required"):
        return "auth_exec" if st == "auth_invalid" else "probe_denied"
    if st in ("token_expired", "session_expired", "probe_denied", "auth_not_authorized"):
        return "probe_denied"
    if st == "capacity_unknown":
        return "capacity_unknown"
    if st in ("timeout", "error", "parse_error") or st.startswith("http_"):
        return "transient"
    return "config"


def _migrate_v1_record(prov: str, rec: dict[str, Any], now: float) -> dict[str, Any]:
    cls = _classify_v1_status(rec)
    fetched = float(rec.get("fetched_at", now) or now)
    gen = _gen12()
    pct = rec.get("remaining_pct")
    last_ok = None
    if cls == "ok" and pct is not None:
        last_ok = {"remaining_pct": float(pct), "observed_at": fetched, "account_fp": None, "generation": gen}
    return {
        "provider": prov,
        "status": str(rec.get("status") or "other")[:32],
        "status_class": cls,
        "remaining_pct": float(pct) if pct is not None else None,
        "detail": str(rec.get("detail") or "")[:120],
        "reset_local": str(rec.get("reset_local") or "-")[:32],
        "source": str(rec.get("source") or "v1")[:64],
        "account_fp": None,
        "exec_fp": None,
        "probe_is_exec": None,
        "evidence_sig": None,
        "identity_source": "v1",
        "account_revision": None,
        "generation": gen,
        "obs_started_at": fetched,
        "observed_at": fetched,
        "identity_verified_at": fetched,
        "error_class": None,
        "consecutive_errors": 0,
        "race_count": 0,
        "last_race_at": None,
        "last_ok": last_ok,
    }


_V2_REQUIRED = ("provider", "status", "status_class", "account_fp", "identity_source", "generation", "obs_started_at", "observed_at", "identity_verified_at")
_V2_STATUS_CLASSES = {"ok", "auth_exec", "probe_denied", "capacity_unknown", "transient", "config"}


def _valid_record(rec: Any) -> bool:
    if not isinstance(rec, dict):
        return False
    for k in _V2_REQUIRED:
        if k not in rec:
            return False
    for k in ("obs_started_at", "observed_at", "identity_verified_at"):
        if not isinstance(rec[k], (int, float)) or not math.isfinite(rec[k]):
            return False
    if rec.get("status_class") not in _V2_STATUS_CLASSES:
        return False
    lo = rec.get("last_ok")
    if lo is not None:
        if not isinstance(lo, dict):
            return False
        for k in ("remaining_pct", "observed_at", "account_fp", "generation"):
            if k not in lo:
                return False
        for k in ("remaining_pct", "observed_at"):
            if not isinstance(lo[k], (int, float)) or not math.isfinite(lo[k]):
                return False
        if lo["account_fp"] is not None and not isinstance(lo["account_fp"], str):
            return False  # 拒非字符串，防公开投影切片 TypeError
        if not isinstance(lo["generation"], str):
            return False
    return True


def _filter_providers(data: dict[str, Any]) -> dict[str, Any]:
    data["providers"] = {p: r for p, r in data["providers"].items() if p in QUOTA_PROVIDERS and _valid_record(r)}
    return data


def _read_v2_cache_locked(*, seed_only=False) -> dict[str, Any]:
    """调用方已持 v2 锁。缺失→v1 种子；损坏→隔离后空缓存。"""
    path = DEFAULT_QUOTA_CACHE_V2_PATH
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema") == 2 and isinstance(data.get("providers"), dict):
                return _filter_providers(data)
        except Exception:
            pass
        ts = int(time.time())
        try:
            os.replace(path, path.with_name(f"{path.name}.corrupt-{ts}"))
        except OSError:
            pass
        data = _empty_v2()
        _write_v2_cache(data)
        return data
    # 一次性读 v1 作种子（v1 只读）
    data = _empty_v2()
    v1 = DEFAULT_QUOTA_CACHE_PATH
    if v1.is_file():
        try:
            raw = json.loads(v1.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                now = time.time()
                for prov, rec in raw.items():
                    if isinstance(rec, dict) and prov in QUOTA_PROVIDERS:
                        data["providers"][prov] = _migrate_v1_record(prov, rec, now)
                data["migrated_from_v1_at"] = now
        except Exception:
            pass
    if not seed_only:
        _write_v2_cache(data)
    return data


def _read_v2_cache() -> dict[str, Any]:
    with _file_lock(_v2_lock_path()):
        cache = _read_v2_cache_locked()
        if _has_account_cache(cache):
            _write_v2_cache(cache)
        return cache


def _read_v2_cache_readonly() -> dict[str, Any]:
    """纯只读诊断：不建文件、不加写锁、不隔离重写。缺失/损坏返回空缓存。"""
    path = DEFAULT_QUOTA_CACHE_V2_PATH
    if not path.is_file():
        return _empty_v2()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema") == 2 and isinstance(data.get("providers"), dict):
            return _filter_providers(data)
    except Exception:
        pass
    return _empty_v2()


def _load_overrides_v1_raw() -> dict[str, Any]:
    path = DEFAULT_QUOTA_OVERRIDES_PATH
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _seed_overrides_v1() -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for prov, rec in _load_overrides_v1_raw().items():
        if not isinstance(rec, dict):
            continue
        overrides[prov] = {
            "remaining_pct": float(rec.get("remaining_pct", 0) or 0),
            "set_at": float(rec.get("set_at", 0) or 0),
            "until": float(rec.get("until", 0) or 0),
            "account_fp": None,
            "monitor_fp": None,
            "bound": False,
            "state": "needs_reconfirm",
            "reason": None,
        }
    return overrides


def _read_overrides_locked() -> dict[str, Any]:
    path = DEFAULT_QUOTA_OVERRIDES_V2_PATH
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema") == 2 and isinstance(data.get("overrides"), dict):
                return data["overrides"]
        except Exception:
            pass
        ts = int(time.time())
        try:
            os.replace(path, path.with_name(f"{path.name}.corrupt-{ts}"))
        except OSError:
            pass
        return {}
    return _seed_overrides_v1()


def _write_overrides(overrides):
    buckets = (_read_json_dict(DEFAULT_QUOTA_OVERRIDES_V2_PATH) or {}).get("buckets")
    data = {"schema": 2, "overrides": overrides}
    if buckets:
        data["buckets"] = buckets
    _write_json_0600(DEFAULT_QUOTA_OVERRIDES_V2_PATH, data)


def _load_overrides_v2() -> dict[str, dict[str, Any]]:
    with _file_lock(_overrides_v2_lock_path()):
        overrides = _read_overrides_locked()
        if not DEFAULT_QUOTA_OVERRIDES_V2_PATH.is_file():
            _write_overrides(overrides)
        return overrides


def _save_overrides_v2(overrides: dict[str, Any]) -> None:
    with _file_lock(_overrides_v2_lock_path()):
        _write_overrides(overrides)


def _overrides_transaction(mutator):
    """单短事务：锁内重读最新校准 → mutator 仅改目标渠道 → 原子写。

    身份/信号读取必须在调用本函数之前（锁外）完成；mutator 不做网络/子进程。
    返回 mutator 的结果（可为 (rc, payload) 元组）。
    """
    with _file_lock(_overrides_v2_lock_path()):
        overrides = _read_overrides_locked()
        result = mutator(overrides)
        _write_overrides(overrides)
        return result


def _strip_private(obs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in obs.items() if not k.startswith("_")}


def _inherit_credits_into_last_ok(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """同账号回退时，在 last_ok 中保留旧绝对积分与有效长周期字段。"""
    if new.get("status_class") != "ok":
        return new
    new_fp = new.get("account_fp")
    old_ok = old.get("last_ok")
    new_ok = new.get("last_ok")
    if not isinstance(old_ok, dict) or not isinstance(new_ok, dict):
        return new
    if new_fp is None or old_ok.get("account_fp") != new_fp:
        return new
    # Kimi 同次返回的周、月读数必须与各自的重置时间配套，缺失时不拼接旧周期。
    if new["provider"] == "kimi-code":
        return new
    merged_ok = dict(new_ok)
    merged_new = dict(new)
    changed = False
    if (new_ok.get("credits_total") is None or new_ok.get("credits_remaining") is None) and (
        old_ok.get("credits_total") is not None and old_ok.get("credits_remaining") is not None
    ):
        merged_ok["credits_total"] = old_ok.get("credits_total")
        merged_ok["credits_used"] = old_ok.get("credits_used")
        merged_ok["credits_remaining"] = old_ok.get("credits_remaining")
        changed = True
    for prefix in ("weekly", "monthly", "cycle"):
        pct, reset = f"{prefix}_remaining_pct", f"{prefix}_reset_at"
        if new_ok.get(pct) is not None or new_ok.get(reset) is not None:
            continue
        if old_ok.get(pct) is None or not isinstance(old_ok.get(reset), (int, float)) or not old_ok[reset] > new["observed_at"]:
            continue
        fields = [pct, reset]
        if prefix == "cycle":
            period = old_ok.get("cycle_period")
            if not period or new_ok.get("cycle_period") not in (None, period):
                continue
            fields.append("cycle_period")
        for key in fields:
            merged_ok[key] = merged_new[key] = old_ok[key]
        changed = True
    return {**merged_new, "last_ok": merged_ok} if changed else new


def _merge_record(old: dict[str, Any] | None, new: dict[str, Any], now: float) -> dict[str, Any] | None:
    """C2.4 合并。返回合并记录；None 表示丢弃待提交结果。"""
    if old is None:
        return new
    prov = new["provider"]
    new_fp = new.get("account_fp")
    old_fp = old.get("account_fp")
    # codex 修订号重置：在 old.observed_at 之后发起的新鲜观测到更小修订号（AO 重启，可同时换号）
    # → 清零旧修订号，回落 identity_verified_at 排序；旧响应迟到（发起更早）不判重置
    if prov == "codex" and old.get("account_revision") is not None and new.get("account_revision") is not None:
        if new["obs_started_at"] > old["observed_at"] and new["account_revision"] < old["account_revision"]:
            old = {**old, "account_revision": None}
    # 同指纹（含双空 null==null）：先按发起时间排序并保留有效 last_ok，
    # 避免未证身份的旧超时抹掉新成功（必须先于异身份无归属失败处理）
    if new_fp == old_fp:
        if old["obs_started_at"] > new["obs_started_at"]:
            return None
        if new.get("status_class") == "ok":
            return _inherit_credits_into_last_ok(old, new)
        if (old.get("status_class") == "auth_exec" and now - old["observed_at"] <= AUTH_BLOCK_TTL[prov]
                and old.get("evidence_sig") and old["evidence_sig"] == new.get("evidence_sig")
                and new.get("status_class") == "transient"):
            return {**old, "consecutive_errors": old.get("consecutive_errors", 0) + 1, "error_class": new.get("error_class")}
        return {**new, "last_ok": old.get("last_ok"), "consecutive_errors": old.get("consecutive_errors", 0) + 1}
    # 异指纹：无归属失败不覆盖已知账号的有效观测
    if new_fp is None and new.get("status_class") != "ok":
        ok = old.get("last_ok")
        fresh_ok = bool(ok and ok.get("account_fp") and now - ok["observed_at"] <= MAX_AGE[prov])
        fresh_auth = old.get("status_class") == "auth_exec" and bool(old_fp) and now - old["observed_at"] <= AUTH_BLOCK_TTL[prov]
        if old_fp and (fresh_ok or fresh_auth):
            return None
        return new
    # 异指纹：先比序
    if prov == "codex" and old.get("account_revision") is not None and new.get("account_revision") is not None:
        newer = new["account_revision"] >= old["account_revision"]
    else:
        newer = new["identity_verified_at"] >= old["identity_verified_at"]
    if not newer:
        return None
    merged = dict(new)
    if new.get("status_class") != "ok":
        merged["last_ok"] = None
    return merged


def _proj_status(st: str | None) -> str:
    st = st or ""
    if st in PUBLIC_STATUS_ENUM:
        return st
    m = re.match(r"http_(\d+)$", st)
    if m:
        return "http_4xx" if int(m.group(1)) < 500 else "http_5xx"
    return "other"


def _proj_source(src: str | None) -> str:
    return src if src in PUBLIC_SOURCE_ENUM else "unknown"


def _proj_reset_local(val: Any) -> str:
    s = str(val or "-").replace("\n", " ").replace("\r", " ")[:32]
    if not re.fullmatch(r"[0-9: -]*", s):
        return "-"
    if re.search(r"[0-9a-fA-F]{16,}", s):  # 纯数字长串亦属 16hex，禁止穿过
        return "-"
    return s or "-"


def _override_eval(prov: str, ovr: dict[str, Any] | None, cur: str | None, monitor_fp_now: str | None, auth_valid: bool, now: float) -> dict[str, Any]:
    if not ovr:
        return {"routable": False, "displayable": False, "pct": None, "state": None}
    pct = float(ovr["remaining_pct"])
    state = ovr.get("state", "active")
    until = float(ovr.get("until", 0) or 0)
    if state == "needs_reconfirm":
        return {"routable": False, "displayable": False, "pct": pct, "state": "needs_reconfirm"}
    if until != 0 and now > until:
        return {"routable": False, "displayable": False, "pct": pct, "state": "expired"}
    if state == "suspended":
        return {"routable": False, "displayable": False, "pct": pct, "state": "suspended"}
    if ovr.get("bound"):
        if cur and ovr.get("account_fp") == cur:
            return {"routable": state == "active" and not auth_valid, "displayable": False, "pct": pct, "state": "active"}
        return {"routable": False, "displayable": False, "pct": pct, "state": "mismatch"}
    displayable = state == "active" and cur is None and monitor_fp_now == ovr.get("monitor_fp")
    return {"routable": False, "displayable": displayable, "pct": pct, "state": "active" if displayable else "suspended"}


def _effective_view(prov: str, rec: dict[str, Any] | None, *, cur: str | None, cur_exec_minimax: str | None,
                    cur_sig: str | None, ovr: dict[str, Any] | None, monitor_fp_now: str | None, now: float) -> dict[str, Any]:
    ok = rec.get("last_ok") if rec else None
    bound = bool(cur and ok and ok.get("account_fp") and ok["account_fp"] == cur)
    auth_valid = bool(
        rec and rec.get("status_class") == "auth_exec" and rec.get("account_fp") and rec["account_fp"] == cur
        and now - rec["observed_at"] <= AUTH_BLOCK_TTL[prov]
        and rec.get("status") in AUTH_EXEC_ENUM.get(prov, set())
        and rec.get("evidence_sig") and rec["evidence_sig"] == cur_sig
        and (prov != "minimax" or (
            rec.get("probe_is_exec") is True and rec.get("exec_fp")
            and rec["exec_fp"] == cur_exec_minimax and rec["account_fp"] == rec["exec_fp"]
            and cur == cur_exec_minimax
        ))
    )
    ovr_eval = _override_eval(prov, ovr, cur, monitor_fp_now, auth_valid, now)
    display = None
    if auth_valid:
        effect, route, qstate = "blocked", None, "blocked"
    elif ovr_eval["routable"]:
        effect, route, qstate = "normal", ovr_eval["pct"], "override"
        display = route
    elif ovr_eval["displayable"]:
        effect, route, qstate = "unknown", None, "override_unbound"
        display = ovr_eval["pct"]
    elif (rec and rec.get("account_fp") == cur
          and (rec.get("status_class") in {"config", "probe_denied", "capacity_unknown"}
               or (prov == "kimi-code" and rec.get("status") == "token_expired"))):
        effect, route, qstate = "unknown", None, "unknown"
    elif bound and now - ok["observed_at"] <= MAX_AGE[prov]:
        effect, route = "normal", ok["remaining_pct"]
        qstate = "measured" if rec["generation"] == ok["generation"] else "stale"
        display = route
    elif (prov == "codebuddy" and (not cur) and ok and not ok.get("account_fp")
          and rec and rec.get("source") == "widget_snapshot"
          and now - ok["observed_at"] <= MAX_AGE[prov]):
        effect, route = "normal", ok["remaining_pct"]
        qstate = "measured" if rec["generation"] == ok["generation"] else "stale"
        display = route
    else:
        effect, route = "unknown", None
        if (not cur) and ok and not ok.get("account_fp") and now - ok["observed_at"] <= UNVERIFIED_MAX_AGE[prov]:
            display, qstate = ok["remaining_pct"], "unverified"
        else:
            qstate = "unknown"
    if cur is None:
        identity_state = "unknown"
    elif not rec or rec.get("account_fp") is None:
        identity_state = "unverified"
    elif rec["account_fp"] == cur:
        identity_state = "bound"
    else:
        identity_state = "mismatch"
    fp_match = (cur == rec["account_fp"]) if (cur and rec and rec.get("account_fp")) else None
    account_fp8 = rec["account_fp"][:8] if rec and rec.get("account_fp") else None
    effective_source = "override" if (ovr_eval["routable"] or ovr_eval["displayable"]) else "probe"
    if rec:
        source = _proj_source(rec.get("source"))
    else:
        source = "manual_override" if effective_source == "override" else "unknown"
    snap_codebuddy_ok = bool(
        prov == "codebuddy" and (not cur) and ok and not ok.get("account_fp")
        and rec and rec.get("source") == "widget_snapshot" and qstate in ("measured", "stale")
    )
    if (bound or snap_codebuddy_ok) and qstate in ("measured", "stale"):
        rec_cp = rec.get("cycle_period") if rec else None
        ok_cp = ok.get("cycle_period") if ok else None
        if rec_cp is not None:
            c_period = rec_cp
            c_reset = rec.get("cycle_reset_at") if rec.get("cycle_reset_at") is not None else (ok.get("cycle_reset_at") if ok and ok_cp == rec_cp else None)
            c_rem = rec.get("cycle_remaining_pct") if rec.get("cycle_remaining_pct") is not None else (ok.get("cycle_remaining_pct") if ok and ok_cp == rec_cp else None)
        elif ok:
            c_period = ok_cp
            c_reset = ok.get("cycle_reset_at")
            c_rem = ok.get("cycle_remaining_pct")
        else:
            c_period = c_reset = c_rem = None
        windows = ok or {}
    elif qstate == "override" and rec and rec.get("account_fp") == cur:
        c_period = rec.get("cycle_period")
        c_reset = rec.get("cycle_reset_at")
        c_rem = rec.get("cycle_remaining_pct")
        windows = rec
    else:
        c_period = c_reset = c_rem = None
        windows = {}
    view: dict[str, Any] = {
        "provider": prov,
        "status": _proj_status(rec.get("status") if rec else None),
        "status_class": rec.get("status_class") if rec else "config",
        "source": source,
        "remaining_pct": route,
        "cycle_period": c_period,
        "cycle_reset_at": c_reset,
        "cycle_remaining_pct": c_rem,
        **{key: windows.get(key) for key in WINDOW_FIELDS},
        "credits_total": rec.get("credits_total") if rec else None,
        "credits_used": rec.get("credits_used") if rec else None,
        "credits_remaining": rec.get("credits_remaining") if rec else None,
        "display_pct": display,
        "routing_effect": effect,
        "quota_state": qstate,
        "identity_state": identity_state,
        "account_fp8": account_fp8,
        "fp_match": fp_match,
        "effective_source": effective_source,
        "fetched_at": round(rec["observed_at"], 3) if rec else None,
        "observed_age_s": round(max(0.0, now - rec["observed_at"]), 3) if rec else None,
        "reset_local": _proj_reset_local(rec.get("reset_local") if rec else "-"),
        "error_class": rec.get("error_class") if rec else None,
        "last_ok": None,
        "override": None,
    }
    if rec and rec.get("detail"):
        view["detail"] = fp.redact_error(rec["detail"])
    if rec and rec.get("error"):
        view["error"] = fp.redact_error(rec["error"])
    if rec and rec.get("error_class"):
        view["last_error"] = rec["error_class"]
    if ok:
        view["last_ok"] = {
            "remaining_pct": ok["remaining_pct"],
            "observed_age_s": round(max(0.0, now - ok["observed_at"]), 3),
            "account_fp8": ok["account_fp"][:8] if ok.get("account_fp") else None,
            "cycle_period": ok.get("cycle_period"),
            "cycle_reset_at": ok.get("cycle_reset_at"),
            "cycle_remaining_pct": ok.get("cycle_remaining_pct"),
            **{key: ok.get(key) for key in WINDOW_FIELDS},
        }
    if ovr:
        view["override"] = {
            "remaining_pct": float(ovr["remaining_pct"]),
            "state": ovr_eval["state"],
            "bound": bool(ovr.get("bound")),
            "until": round(float(ovr.get("until", 0) or 0), 3),
            "set_age_s": round(max(0.0, now - float(ovr.get("set_at", now) or now)), 3),
        }
    return view


def _needs_refresh(prov: str, rec: dict[str, Any] | None, cur_fp: str | None, cur_sig: str | None, now: float, force: bool) -> bool:
    if force:
        return True
    if not rec:
        return True
    age = now - rec["observed_at"]
    if cur_fp and rec.get("account_fp") != cur_fp:
        return True  # 当前身份已证且与记录不同（含 v1 种子记录为空）→ 强制刷新
    if cur_fp is None and rec.get("account_fp"):
        return True
    if rec.get("status_class") == "auth_exec":
        if prov in FAST_PROVIDERS:
            if rec.get("evidence_sig") != cur_sig:
                return True
            if age > 3.0:
                return True
        if age > AUTH_BLOCK_TTL[prov]:
            return True
    return age > REFRESH_TTL[prov]


def _base_obs(prov: str, status: str, status_class: str, *, now: float, source: str,
              account_fp: str | None = None, evidence_sig: str | None = None,
              identity_source: str = "probe", remaining_pct: float | None = None,
              detail: str = "", reset_local: str = "-", error: str | None = None,
              error_class: str | None = None, exec_fp: str | None = None,
              probe_is_exec: bool | None = None, account_revision: int | None = None,
              generation: str | None = None, watch_sig: tuple | None = None,
              obs_started_at: float | None = None, identity_verified_at: float | None = None,
              credits_total: float | None = None, credits_used: float | None = None,
              credits_remaining: float | None = None,
              cycle_period: str | None = None, cycle_reset_at: float | None = None,
              cycle_remaining_pct: float | None = None,
              burst_remaining_pct: float | None = None,
              weekly_remaining_pct: float | None = None, weekly_reset_at: float | None = None,
              monthly_remaining_pct: float | None = None, monthly_reset_at: float | None = None) -> dict[str, Any]:
    gen = generation or _gen12()
    started = obs_started_at if obs_started_at is not None else now
    verified = identity_verified_at if identity_verified_at is not None else now
    obs = {
        "provider": prov,
        "status": status,
        "status_class": status_class,
        "remaining_pct": remaining_pct,
        "cycle_period": cycle_period,
        "cycle_reset_at": cycle_reset_at,
        "cycle_remaining_pct": cycle_remaining_pct,
        "burst_remaining_pct": burst_remaining_pct,
        "weekly_remaining_pct": weekly_remaining_pct,
        "weekly_reset_at": weekly_reset_at,
        "monthly_remaining_pct": monthly_remaining_pct,
        "monthly_reset_at": monthly_reset_at,
        "credits_total": credits_total,
        "credits_used": credits_used,
        "credits_remaining": credits_remaining,
        "detail": fp.redact_error(detail)[:120],
        "reset_local": _proj_reset_local(reset_local),
        "source": source,
        "account_fp": account_fp,
        "exec_fp": exec_fp,
        "probe_is_exec": probe_is_exec,
        "evidence_sig": evidence_sig,
        "identity_source": identity_source[:32],
        "account_revision": account_revision,
        "generation": gen,
        "obs_started_at": started,
        "observed_at": now,
        "identity_verified_at": verified,
        "error_class": error_class,
        "consecutive_errors": 0,
        "race_count": 0,
        "last_race_at": None,
        "last_ok": None,
    }
    if status_class == "ok" and remaining_pct is not None:
        obs["last_ok"] = {"remaining_pct": remaining_pct, "observed_at": now, "account_fp": account_fp, "generation": gen,
                          "detail": fp.redact_error(detail)[:120], "reset_local": _proj_reset_local(reset_local),
                          "cycle_period": cycle_period, "cycle_reset_at": cycle_reset_at,
                          "cycle_remaining_pct": cycle_remaining_pct,
                          **{key: obs[key] for key in WINDOW_FIELDS},
                          "credits_total": credits_total, "credits_used": credits_used,
                          "credits_remaining": credits_remaining}
    if error:
        obs["error"] = fp.redact_error(error)
    if watch_sig is not None:
        obs["_watch_sig"] = watch_sig
    return obs


def _fetch_quota_minimax(timeout: float = 5.0, **kw) -> dict[str, Any] | None:
    started = time.time()
    key, label = fp.resolve_minimax_key()
    exec_key = fp.minimax_exec_key()
    wsig = fp.watch_signature("minimax")
    esig = fp.sig_from_watch(fp.watch_signature("minimax_exec"))
    if not key:
        return _base_obs("minimax", "no_credentials", "config", now=time.time(), obs_started_at=started,
                         source="coding_plan/remains", identity_source=label, evidence_sig=esig, watch_sig=wsig)
    account_fp = fp.fp_from_material("minimax", key)
    exec_fp = fp.fp_from_material("minimax_exec", exec_key) if exec_key else None
    probe_is_exec = exec_key is not None and key == exec_key
    req = urllib.request.Request(
        "https://www.minimaxi.com/v1/api/openplatform/coding_plan/remains",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )

    def reverify() -> bool:
        return fp.identity("minimax").fp_full == account_fp

    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        observed = time.time()
        if not reverify():
            return None  # 响应后同源复核失配 → 驱动完整重抓一次
        verified = time.time()
        rem = (data.get("model_remains") or [{}])[0]
        p5 = float(rem.get("current_interval_remaining_percent"))
        pw = float(rem.get("current_weekly_remaining_percent"))
        if not (math.isfinite(p5) and math.isfinite(pw) and 0 <= p5 <= 100 and 0 <= pw <= 100):
            return _base_obs("minimax", "parse_error", "transient", now=observed, obs_started_at=started,
                             identity_verified_at=verified, source="coding_plan/remains", account_fp=account_fp,
                             exec_fp=exec_fp, probe_is_exec=probe_is_exec, evidence_sig=esig, identity_source=label,
                             error="invalid quota fields", error_class="parse", watch_sig=wsig)
        eff = round(min(p5, pw), 1)
        reset = _format_reset_local(rem.get("end_time") if p5 <= pw else rem.get("weekly_end_time"))
        return _base_obs("minimax", "ok", "ok", now=observed, obs_started_at=started, identity_verified_at=verified,
                         source="coding_plan/remains", account_fp=account_fp, exec_fp=exec_fp, probe_is_exec=probe_is_exec,
                         evidence_sig=esig, identity_source=label, remaining_pct=eff,
                         detail=f"5h={p5:g}% / 7d={pw:g}%", reset_local=reset,
                         cycle_period="weekly", cycle_reset_at=_to_epoch_sec(rem.get("weekly_end_time")),
                         cycle_remaining_pct=round(pw, 1), watch_sig=wsig,
                         burst_remaining_pct=round(p5, 1), weekly_remaining_pct=round(pw, 1),
                         weekly_reset_at=_to_epoch_sec(rem.get("weekly_end_time")))
    except urllib.error.HTTPError as e:
        observed = time.time()
        if not reverify():
            return None
        verified = time.time()
        if e.code == 401:
            st, cls = ("auth_invalid", "auth_exec") if probe_is_exec else ("probe_denied", "probe_denied")
            ec = "auth"
        elif e.code == 403:
            st, cls, ec = "probe_denied", "probe_denied", "auth"
        else:
            st, cls, ec = f"http_{e.code}", "transient", "http"
        return _base_obs("minimax", st, cls, now=observed, obs_started_at=started, identity_verified_at=verified,
                         source="coding_plan/remains", account_fp=account_fp, exec_fp=exec_fp, probe_is_exec=probe_is_exec,
                         evidence_sig=esig, identity_source=label, error=f"HTTP {e.code}", error_class=ec, watch_sig=wsig)
    except Exception:
        observed = time.time()
        if not reverify():
            return None
        return _base_obs("minimax", "error", "transient", now=observed, obs_started_at=started, identity_verified_at=time.time(),
                         source="coding_plan/remains", account_fp=account_fp, exec_fp=exec_fp, probe_is_exec=probe_is_exec,
                         evidence_sig=esig, identity_source=label, error="request failed", error_class="network", watch_sig=wsig)


# Kimi CLI's built-in KIMI_CODE_FLOW_CONFIG (public OAuth device client).
KIMI_OAUTH_TOKEN_URL = "https://auth.kimi.com/api/oauth/token"
KIMI_OAUTH_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"


@contextlib.contextmanager
def _kimi_refresh_lock(config_dir: pathlib.Path, timeout: float):
    """Share the CLI's proper-lockfile directory and its five-second stale lease."""
    lock = config_dir / "oauth" / "kimi-code.lock"
    _ensure_private_dir(lock.parent)
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock.mkdir(mode=0o700)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Kimi OAuth refresh is busy")
            time.sleep(0.05)
    fd = os.open(lock, os.O_RDONLY)
    stop = threading.Event()

    def renew():
        while not stop.wait(1):
            os.utime(fd)

    heartbeat = threading.Thread(target=renew, daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        stop.set()
        heartbeat.join()
        try:
            if lock.exists() and os.path.samestat(os.fstat(fd), lock.stat()):
                lock.rmdir()
        finally:
            os.close(fd)


def _refresh_kimi_oauth_token(home=None, timeout: float = 6.0, *, expected_token: str | None = None) -> str | None:
    h = pathlib.Path(home) if home is not None else pathlib.Path.home()
    initial, source, _ = fp._kimi_token(h)
    if not initial:
        return None
    selected = fp.kimi_credential_paths(h)[source]
    try:
        with _kimi_refresh_lock(selected.parent.parent, timeout):
            path = selected.resolve(strict=True)
            creds = _read_json_dict(path) or {}
            current = creds.get("access_token")
            if not isinstance(current, str) or not current:
                return None
            if current != (expected_token or initial):
                # A concurrent login or refresh won. The caller verifies account identity.
                return current
            refresh = creds.get("refresh_token")
            if not isinstance(refresh, str) or not refresh.strip():
                return None
            body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh,
                                           "client_id": KIMI_OAUTH_CLIENT_ID}).encode("ascii")
            req = urllib.request.Request(KIMI_OAUTH_TOKEN_URL, data=body, headers={
                "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
            })
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload = json.load(response)
            access = payload.get("access_token")
            rotated = payload.get("refresh_token", refresh)
            lifetime = payload.get("expires_in")
            if (not isinstance(access, str) or not access.strip() or not isinstance(rotated, str) or not rotated.strip()
                    or type(lifetime) not in (int, float) or not 0 < lifetime < 1e308):
                return None
            current_uid = fp._jwt_user_id(current)
            if current_uid and fp._jwt_user_id(access) != current_uid:
                return None
            if selected.resolve(strict=True) != path or _read_json_dict(path) != creds:
                return None
            fp._atomic_write_json(path, {**creds, "access_token": access, "refresh_token": rotated,
                                         "expires_in": lifetime, "expires_at": time.time() + lifetime})
            return access
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError):
        return None


def _kimi_window(limit: Any, fallback_reset: Any = None, *, monthly: bool = False) -> tuple[float | None, float | None]:
    """返回剩余百分比和重置秒数。缺测留空，非法比例交给探针按解析失败处理。"""
    if limit is None:
        return None, None
    if not isinstance(limit, dict):
        raise TypeError("invalid Kimi window")
    # 官方月总只读 used_ratio 和 reset_time。周与 5h 缺 used_ratio 时兼容旧字段。
    use_remaining = not monthly and "used_ratio" not in limit
    raw = limit.get("remaining_ratio" if use_remaining else "used_ratio")
    if raw is None:
        return None, None
    if isinstance(raw, str):
        raw = json.loads(raw)  # 按 JSON 数字解析，避免 float 接受 0_1 等 Python 字面量。
    if type(raw) not in (int, float):
        raise TypeError("invalid Kimi ratio")
    if not 0 <= raw <= 1:
        raise ValueError("invalid Kimi ratio")
    reset = limit.get("reset_time")
    if not monthly:
        reset = reset or limit.get("resetTime") or fallback_reset
    if isinstance(reset, str) and reset.isdecimal():
        reset = float(reset)
    return (raw if use_remaining else 1.0 - raw) * 100, _to_epoch_sec(reset)


def _fetch_quota_kimi(timeout: float = 5.0, **kw) -> dict[str, Any] | None:
    started = time.time()
    wsig = fp.watch_signature("kimi")
    esig = fp.sig_from_watch(wsig)
    tok, source, _div = fp._kimi_token(pathlib.Path.home())
    if not tok:
        return _base_obs("kimi-code", "no_credentials", "config", now=time.time(), obs_started_at=started,
                         source="api.kimi.com/coding/v1/usages", identity_source=source, evidence_sig=esig, watch_sig=wsig)
    uid = fp._jwt_user_id(tok)
    account_fp = fp.fp_from_material("kimi", uid) if uid else None
    if account_fp is None:
        return _base_obs("kimi-code", "parse_error", "transient", now=time.time(), obs_started_at=started,
                         source="api.kimi.com/coding/v1/usages", identity_source=source, evidence_sig=esig,
                         error="invalid token", error_class="parse", watch_sig=wsig)
    path = fp.kimi_credential_paths(pathlib.Path.home())[source]
    expires = (_read_json_dict(path) or {}).get("expires_at")
    refresh_due = type(expires) in (int, float) and expires <= started + 60.0
    usage_url = "https://api.kimi.com/coding/v1/usages"

    def read_usage(access):
        req = urllib.request.Request(usage_url, headers={
            "Authorization": f"Bearer {access}", "User-Agent": "KimiCLI/2.9.0", "X-Msh-Platform": "kimi_cli",
            "X-Msh-Version": "2.9.0", "X-Msh-Device-Name": platform.node(), "X-Msh-Os-Version": platform.release(),
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    try:
        if not refresh_due:
            try:
                data = read_usage(tok)
            except urllib.error.HTTPError as error:
                if error.code != 401:
                    raise
                error.close()
                refresh_due = True
        if refresh_due:
            fresh = _refresh_kimi_oauth_token(timeout=timeout, expected_token=tok)
            if not fresh:
                raise urllib.error.HTTPError(usage_url, 401, "Kimi login required", {}, None)
            if fp._jwt_user_id(fresh) != uid:
                return None
            wsig = fp.watch_signature("kimi")
            esig = fp.sig_from_watch(wsig)
            data = read_usage(fresh)
        observed = time.time()
        if fp.identity("kimi").fp_full != account_fp:
            return None
        common = {
            "now": observed, "obs_started_at": started, "identity_verified_at": time.time(),
            "source": "api.kimi.com/coding/v1/usages", "account_fp": account_fp,
            "evidence_sig": esig, "identity_source": source, "watch_sig": wsig,
        }
        try:
            usages = data.get("usages", {})
            r5, reset5 = _kimi_window(usages.get("limit_5h"))
            r7, reset7 = _kimi_window(usages.get("limit_7d"), usages.get("resetTime"))
            # App 与 Code 共用月总，limit_month_code 已计入，不能再扣一次。
            m_rem, m_reset = _kimi_window(usages.get("limit_month_total"), monthly=True)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return _base_obs("kimi-code", "parse_error", "transient", error="invalid quota window",
                             error_class="parse", **common)
        if r5 is None or r7 is None:
            return _base_obs("kimi-code", "no_quota_data", "config", **common)
        eff, reset = (r5, reset5) if r5 <= r7 else (r7, reset7)
        detail = f"5h={r5:.1f}% / 7d={r7:.1f}%"
        month_observed = m_rem is not None
        if "limit_month_total" not in usages:
            # 旧协议只允许同号本地补月参与配速。
            m_rem, m_reset = _extract_kimi_monthly_from_local(account_fp)
        elif month_observed:
            if m_rem <= eff:
                eff, reset = m_rem, m_reset
            detail += f" / 1m={m_rem:.1f}%"
            m_rem = round(m_rem, 1)
        obs = _base_obs("kimi-code", "ok", "ok", **common, remaining_pct=round(eff, 1),
                        detail=detail, reset_local=_format_reset_local(reset),
                        cycle_period="weekly", cycle_reset_at=reset7, cycle_remaining_pct=round(r7, 1),
                        burst_remaining_pct=round(r5, 1), weekly_remaining_pct=round(r7, 1), weekly_reset_at=reset7,
                        monthly_remaining_pct=m_rem, monthly_reset_at=m_reset)
        obs["last_ok"]["kimi_month_total_observed"] = month_observed
        return obs
    except urllib.error.HTTPError as e:
        observed = time.time()
        if fp.identity("kimi").fp_full != account_fp:
            return None
        st = "token_expired" if e.code == 401 else f"http_{e.code}"
        cls = "auth_exec" if e.code == 401 else "transient"
        return _base_obs("kimi-code", st, cls, now=observed, obs_started_at=started, identity_verified_at=time.time(),
                         source="api.kimi.com/coding/v1/usages", account_fp=account_fp, evidence_sig=esig, identity_source=source,
                         detail="请执行 kimi login" if e.code == 401 else "",
                         error=f"HTTP {e.code}", error_class="auth" if e.code == 401 else "http", watch_sig=wsig)
    except Exception:
        observed = time.time()
        if fp.identity("kimi").fp_full != account_fp:
            return None
        return _base_obs("kimi-code", "error", "transient", now=observed, obs_started_at=started, identity_verified_at=time.time(),
                         source="api.kimi.com/coding/v1/usages", account_fp=account_fp, evidence_sig=esig, identity_source=source,
                         error="request failed", error_class="network", watch_sig=wsig)


def _fetch_quota_codex(timeout: float = 4.0, **kw) -> dict[str, Any] | None:
    started = time.time()
    info = fp.codex_account_info(timeout=timeout)
    observed = time.time()
    if info["fp"].status == "unreachable":
        return _base_obs("codex", "error", "transient", now=observed, obs_started_at=started,
                         source="ao/agents/codex/accounts", error="AO unreachable", error_class="network")
    account_fp = info["fp"].fp_full
    esig = info["evidence_sig"]
    rev = info["account_revision"]
    # 同源复核：第二次 GET 比对完整证据（指纹+修订号+认证状态），任一改变即重抓；
    # 容量始终取自第一次同一份响应
    info2 = fp.codex_account_info(timeout=timeout)
    if info2["fp"].fp_full != account_fp or info2["evidence_sig"] != esig:
        return None
    verified = time.time()
    common = dict(now=observed, obs_started_at=started, identity_verified_at=verified, source="ao/agents/codex/accounts",
                  account_fp=account_fp, evidence_sig=esig, identity_source="ao_api", account_revision=rev)
    if info["active_account_id"] is None:
        return _base_obs("codex", "no_active_account", "auth_exec", **common)
    if info["auth_state"] != "authorized":
        return _base_obs("codex", "auth_not_authorized", "probe_denied", **common)
    cap = info.get("capacity") or {}
    rem = cap.get("remainingPercent")
    if rem is None:
        return _base_obs("codex", "capacity_unknown", "capacity_unknown", **common)
    try:
        rem_f = round(float(rem), 1)
    except (TypeError, ValueError):
        return _base_obs("codex", "capacity_unknown", "capacity_unknown", **common)
    if not (math.isfinite(rem_f) and 0 <= rem_f <= 100):
        return _base_obs("codex", "parse_error", "transient", error="invalid capacity", error_class="parse", **common)
    return _base_obs("codex", "ok", "ok", remaining_pct=rem_f, detail=f"7d={rem_f:g}% ({cap.get('state', 'ok')})",
                     reset_local=_format_reset_local(cap.get("resetsAt")),
                     cycle_period="weekly", cycle_reset_at=_to_epoch_sec(cap.get("resetsAt")),
                     cycle_remaining_pct=rem_f, weekly_remaining_pct=rem_f,
                     weekly_reset_at=_to_epoch_sec(cap.get("resetsAt")), **common)


BAILIAN_CONSOLE_USAGE_API = "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage"
_BAILIAN_WINDOWS = (
    ("per5HourPercentage", "5h", "per5HourResetTime"),
    ("per1WeekPercentage", "7d", "per1WeekResetTime"),
    ("per1MonthPercentage", "1m", "per1MonthResetTime"),
)


def _find_bailian_usage(node: Any) -> dict[str, Any] | None:
    """递归查找含 per1MonthPercentage 或 per1MonthTotalCredits 的用量对象。"""
    if isinstance(node, dict):
        if node.get("per1MonthPercentage") is not None or node.get("per1MonthTotalCredits") is not None:
            return node
        for v in node.values():
            found = _find_bailian_usage(v)
            if found is not None:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _find_bailian_usage(v)
            if found is not None:
                return found
    return None


def _bailian_credits(usage: dict[str, Any]) -> dict[str, float] | None:
    try:
        total = float(usage.get("per1MonthTotalCredits"))
        used = float(usage.get("per1MonthUsedCredits"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(total) and math.isfinite(used)) or total <= 0:
        return None
    return {"credits_total": total, "credits_used": used, "credits_remaining": max(0.0, total - used)}


def _bailian_windows(d: dict[str, Any]) -> tuple[list[tuple[str, float, Any]], bool]:
    """返回 (窗口列表, 是否解析失败)。百分比 ≤1 视为已用比例。"""
    vals: list[tuple[str, float, Any]] = []
    for key, label, rkey in _BAILIAN_WINDOWS:
        if key in d and d[key] is not None:
            try:
                raw = float(d[key])
            except (TypeError, ValueError):
                return [], True
            if not math.isfinite(raw) or raw < 0:
                return [], True
            used = raw * 100.0 if raw <= 1.0 else raw
            if used > 100.0:
                return [], True
            vals.append((label, max(0.0, min(100.0, 100.0 - used)), d.get(rkey)))
    return vals, False


def _fetch_quota_bailian(timeout: float = 15.0, **kw) -> dict[str, Any] | None:
    started = time.time()
    if not pathlib.Path(BL_BIN).is_file():
        return _base_obs("bailian", "bl_not_installed", "config", now=time.time(), obs_started_at=started, source="bl usage token-plan")
    before = fp.identity("bailian")
    sig_before = fp.watch_signature("bailian")
    # 优先：console call 取真实绝对积分（默认 15s）；任何失败都回退 bl usage token-plan（仍保持 8s 上限）
    usage = None
    try:
        cp = subprocess.run(
            [BL_BIN, "console", "call", "--api", BAILIAN_CONSOLE_USAGE_API, "--data", "{}", "--output", "json", "--quiet"],
            capture_output=True, text=True, timeout=timeout,
        )
        if cp.returncode == 0:
            usage = _find_bailian_usage(json.loads(cp.stdout))
    except Exception:
        usage = None
    console_vals: list[tuple[str, float, Any]] = []
    credits: dict[str, float] | None = None
    if usage is not None:
        console_vals, console_bad = _bailian_windows(usage)
        if console_bad or not console_vals:
            usage = None  # 无有效窗口 → 回退
        else:
            credits = _bailian_credits(usage)
    p = None
    if usage is None:
        try:
            p = subprocess.run([BL_BIN, "usage", "token-plan", "--output", "json"], capture_output=True, text=True, timeout=min(timeout, 8.0))
        except subprocess.TimeoutExpired:
            return _base_obs("bailian", "timeout", "transient", now=time.time(), obs_started_at=started, source="bl usage token-plan",
                             account_fp=before.fp_full, evidence_sig=fp.sig_from_watch(sig_before), error="bl timeout", error_class="timeout", watch_sig=sig_before)
        except Exception:
            return _base_obs("bailian", "error", "transient", now=time.time(), obs_started_at=started, source="bl usage token-plan",
                             account_fp=before.fp_full, evidence_sig=fp.sig_from_watch(sig_before), error="bl failed", error_class="network", watch_sig=sig_before)
    observed = time.time()
    after = fp.identity("bailian")
    sig_after = fp.watch_signature("bailian")
    if before.fp_full != after.fp_full or sig_before != sig_after:
        return None  # 外部 CLI 窗口换号 → 完整重抓
    verified = time.time()
    esig = fp.sig_from_watch(sig_after)
    common = dict(now=observed, obs_started_at=started, identity_verified_at=verified, source="bl usage token-plan",
                  account_fp=after.fp_full, evidence_sig=esig, watch_sig=sig_after)
    if p is not None:
        if p.returncode != 0:
            return _base_obs("bailian", "auth_required", "probe_denied", error="bl CLI non-zero exit", error_class="auth", **common)
        try:
            d = json.loads(p.stdout)
        except Exception:
            return _base_obs("bailian", "parse_error", "transient", error="invalid json", error_class="parse", **common)
        if not d.get("hasQuotaData"):
            return _base_obs("bailian", "no_quota_data", "config", **common)
        vals, bad = _bailian_windows(d)
        if bad:
            return _base_obs("bailian", "parse_error", "transient", error="invalid percentage", error_class="parse", **common)
    else:
        vals = console_vals
    if not vals:
        return _base_obs("bailian", "empty_windows", "config", **common)
    best = min(vals, key=lambda x: x[1])
    burst = next((round(x[1], 1) for x in vals if x[0] == "5h"), None)
    weekly = next((x for x in vals if x[0] == "7d"), None)
    monthly = next((x for x in vals if x[0] == "1m"), None)
    return _base_obs("bailian", "ok", "ok", remaining_pct=round(best[1], 1),
                     detail=" / ".join(f"{lbl}={rem:.1f}%" for lbl, rem, _ in vals), reset_local=_format_reset_local(best[2]),
                     credits_total=credits["credits_total"] if credits else None,
                     credits_used=credits["credits_used"] if credits else None,
                     credits_remaining=credits["credits_remaining"] if credits else None,
                     burst_remaining_pct=burst,
                     weekly_remaining_pct=round(weekly[1], 1) if weekly else None,
                     weekly_reset_at=_to_epoch_sec(weekly[2]) if weekly else None,
                     monthly_remaining_pct=round(monthly[1], 1) if monthly else None,
                     monthly_reset_at=_to_epoch_sec(monthly[2]) if monthly else None,
                     cycle_period="monthly" if monthly else None,
                     cycle_reset_at=_to_epoch_sec(monthly[2]) if monthly else None,
                     cycle_remaining_pct=round(monthly[1], 1) if monthly else None,
                     **common)


def _fetch_quota_codebuddy(timeout: float = 6.0, **kw) -> dict[str, Any] | None:
    started = time.time()
    cookie, bearer, ua, label = fp.resolve_workbuddy_billing()
    wsig = fp.watch_signature("workbuddy_billing")
    esig = fp.sig_from_watch(wsig)
    if not cookie and not bearer:
        now_snap = time.time()
        snap_wb = _extract_workbuddy_from_snapshot(now_snap)
        if snap_wb is not None:
            pct = snap_wb["remaining_pct"]
            observed = snap_wb.get("observed_at", now_snap)
            return _base_obs("codebuddy", "ok", "ok", now=observed, obs_started_at=min(started, observed),
                             source="widget_snapshot", identity_source="widget_snapshot",
                             evidence_sig=esig, remaining_pct=pct, detail=f"snapshot {pct:g}%",
                             reset_local=snap_wb["reset_local"], cycle_period="monthly",
                             monthly_remaining_pct=pct, monthly_reset_at=snap_wb["cycle_reset_at"],
                             cycle_reset_at=snap_wb["cycle_reset_at"], cycle_remaining_pct=pct, watch_sig=wsig,
                             **snap_wb["credits"])
        return _base_obs("codebuddy", "auth_required", "probe_denied", now=now_snap, obs_started_at=started,
                         source="workbuddy.cn/billing/meter", identity_source=label, evidence_sig=esig, detail="无账单凭据", watch_sig=wsig)
    account_fp = fp.fp_from_material("workbuddy_billing", (cookie or "") + "\x00" + (bearer or ""))
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": ua or "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"}
    if cookie:
        headers["Cookie"] = cookie
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request("https://www.workbuddy.cn/billing/meter/get-user-resource-summary", data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.load(r)
        observed = time.time()
        if fp.identity("workbuddy_billing").fp_full != account_fp:
            return None
        verified = time.time()
        common = dict(now=observed, obs_started_at=started, identity_verified_at=verified, source="workbuddy.cn/billing/meter",
                      account_fp=account_fp, evidence_sig=esig, identity_source=label, watch_sig=wsig)
        if body.get("code") != 0:
            return _base_obs("codebuddy", "error", "transient", error=f"billing code {body.get('code')}", error_class="http", **common)
        pkgs = (body.get("data") or {}).get("Packages") or []
        total = remain = 0.0
        for pk in pkgs:
            if str(pk.get("CapacityUnit") or "").lower() != "credits":
                continue
            try:
                total += float(pk.get("CycleTotalCapacity") or 0)
                remain += float(pk.get("CycleRemainCapacity") or 0)
            except (TypeError, ValueError):
                continue
        if total <= 0:
            return _base_obs("codebuddy", "zero_total", "config", remaining_pct=0.0, detail="0/0 credits", **common)
        pct = round(max(0.0, min(100.0, remain / total * 100.0)), 1)
        return _base_obs("codebuddy", "ok", "ok", remaining_pct=pct, detail=f"{remain:g}/{total:g} credits", **common)
    except urllib.error.HTTPError as e:
        observed = time.time()
        if fp.identity("workbuddy_billing").fp_full != account_fp:
            return None
        st = "session_expired" if e.code == 401 else f"http_{e.code}"
        cls = "probe_denied" if e.code == 401 else "transient"
        return _base_obs("codebuddy", st, cls, now=observed, obs_started_at=started, identity_verified_at=time.time(),
                         source="workbuddy.cn/billing/meter", account_fp=account_fp, evidence_sig=esig, identity_source=label,
                         error=f"HTTP {e.code}", error_class="auth" if e.code == 401 else "http", watch_sig=wsig)
    except Exception:
        observed = time.time()
        if fp.identity("workbuddy_billing").fp_full != account_fp:
            return None
        return _base_obs("codebuddy", "error", "transient", now=observed, obs_started_at=started, identity_verified_at=time.time(),
                         source="workbuddy.cn/billing/meter", account_fp=account_fp, evidence_sig=esig, identity_source=label,
                         error="request failed", error_class="network", watch_sig=wsig)


def _agy_build_group(prov: str, q: dict[str, Any], k5: str, kw: str, now: float, gen: str,
                     account_fp: str | None, esig: str | None, *, source: str = "agy -p /usage",
                     obs_started_at: float | None = None, identity_verified_at: float | None = None) -> dict[str, Any]:
    b5, bw = q.get(k5) or {}, q.get(kw) or {}
    nums = []
    parts = []
    burst_pct = None
    weekly_pct: float | None = None
    weekly_reset: float | None = None
    common = dict(now=now, source=source, account_fp=account_fp, evidence_sig=esig, generation=gen,
                  obs_started_at=obs_started_at, identity_verified_at=identity_verified_at)
    for bucket, label in ((b5, "5h"), (bw, "7d")):
        f = bucket.get("remaining_fraction")
        if f is None:
            continue
        try:
            frac = float(f)
        except (TypeError, ValueError):
            return _base_obs(prov, "parse_error", "transient", error="non-finite", error_class="parse", **common)
        if not math.isfinite(frac) or frac < 0 or frac > 1:
            return _base_obs(prov, "parse_error", "transient", error="fraction out of range", error_class="parse", **common)
        v = frac * 100.0
        nums.append((v, bucket.get("reset_time")))
        parts.append(f"{label}={v:.1f}%")
        if label == "5h":
            burst_pct = round(v, 1)
        elif label == "7d":
            weekly_pct = round(v, 1)
            weekly_reset = _to_epoch_sec(bucket.get("reset_time"))
    if not nums:
        return _base_obs(prov, "no_bucket", "config", **common)
    low = min(nums, key=lambda x: x[0])
    return _base_obs(prov, "ok", "ok", remaining_pct=round(low[0], 1), detail=" / ".join(parts),
                     reset_local=_format_reset_local(low[1]),
                     cycle_period="weekly" if weekly_pct is not None else None,
                     cycle_reset_at=weekly_reset if weekly_pct is not None else None,
                     burst_remaining_pct=burst_pct, weekly_remaining_pct=weekly_pct, weekly_reset_at=weekly_reset,
                     cycle_remaining_pct=weekly_pct,
                     **common)


def _agy_identity_snapshot() -> tuple[str | None, str | None, tuple | None]:
    """返回 (account_fp, evidence_sig, 完整身份元组 acct/cdat/mdat)；S1 未过或不可读 → (None, None, None)。"""
    s1, _ = fp.agy_probes_passed()
    if not s1:
        return (None, None, None)
    attrs = fp.antigravity_attributes()
    if attrs is None:
        return (None, None, None)
    full = (attrs["acct"], attrs["cdat"], attrs["mdat"])
    account_fp = fp.fp_from_material("antigravity", attrs["acct"] + "\x00" + attrs["cdat"])
    return (account_fp, fp.sig_from_watch(full), full)


def _agy_usage_quota(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    legacy = payload.get("quota")
    if isinstance(legacy, dict):
        return legacy
    if not isinstance(payload.get("status"), str) or payload["status"].upper() != "SUCCESS":
        return None
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        return None
    data = command.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return None
    quota = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        group_name = group.get("name")
        group_name = group_name.casefold() if isinstance(group_name, str) else ""
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            bucket_id = bucket.get("id")
            if bucket_id in {"gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"}:
                quota[bucket_id] = bucket
                continue
            window = bucket.get("window")
            if window not in {"5h", "weekly"}:
                continue
            if "gemini" in group_name:
                quota[f"gemini-{window}"] = bucket
            elif "claude" in group_name or "gpt" in group_name:
                quota[f"3p-{window}"] = bucket
    return quota


AGY_PROBE_TIMEOUT_SEC = 35.0


def _fetch_quota_agy(timeout: float = AGY_PROBE_TIMEOUT_SEC, **kw) -> dict[str, dict[str, Any]] | None:
    if os.environ.get("AO_POOL_AGY_PROBE") == "statusline":
        return _fetch_quota_agy_statusline(timeout=timeout, **kw)
    started = time.time()
    gen = _gen12()
    s1, s1b = fp.agy_probes_passed()
    account_fp, esig, full_before = _agy_identity_snapshot()

    def err_pair(st: str, cls: str, msg: str = "", ec: str | None = None) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {p: _base_obs(p, st, cls, now=now, obs_started_at=started, source="agy -p /usage", account_fp=account_fp,
                             evidence_sig=esig, generation=gen, error=msg, error_class=ec) for p in AGY_PROVIDERS}

    if not pathlib.Path(AGY_BIN).is_file():
        return err_pair("agy_not_installed", "config")
    env = dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE="true")
    proc = None
    try:
        proc = subprocess.Popen([AGY_BIN, "-p", "/usage", "--output-format", "json"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd="/tmp", env=env)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            # 超时完成分支同样执行身份后验
            _fa, _sa, full_after = _agy_identity_snapshot()
            if full_before != full_after:
                return None
            return err_pair("timeout", "transient", "agy probe timeout", "timeout")
        rc = proc.returncode
        observed = time.time()
        # 完整身份 + 软信号前后复核（acct+cdat+mdat）
        _fp_after, _sig_after, full_after = _agy_identity_snapshot()
        if full_before != full_after:
            return None  # 双桶一起重抓
        verified = time.time()
        if rc != 0:
            low = (err or "").lower()
            if any(k in low for k in ("not logged in", "please log in", "login required", "unauthenticated")):
                cls = "auth_exec" if (s1 and s1b) else "probe_denied"
                return err_pair("auth_required", cls, "login required", "auth")
            return err_pair("error", "transient", "agy probe failed", "network")
        try:
            payload = json.loads(out)
        except Exception:
            return err_pair("parse_error", "transient", "invalid json", "parse")
        q = _agy_usage_quota(payload)
        if not isinstance(q, dict):
            return err_pair("parse_error", "transient", "missing quota", "parse")
        return {
            "agy-gemini": _agy_build_group("agy-gemini", q, "gemini-5h", "gemini-weekly", observed, gen, account_fp, esig,
                                           obs_started_at=started, identity_verified_at=verified),
            "agy-claude": _agy_build_group("agy-claude", q, "3p-5h", "3p-weekly", observed, gen, account_fp, esig,
                                           obs_started_at=started, identity_verified_at=verified),
        }
    except Exception:
        if proc is not None:
            try:
                proc.kill()
                proc.wait()
            except Exception:
                pass
        _fa, _sa, full_after = _agy_identity_snapshot()
        if full_before != full_after:
            return None
        return err_pair("error", "transient", "agy probe failed", "network")


def _fetch_quota_agy_statusline(timeout: float = 14.0, **kw) -> dict[str, dict[str, Any]] | None:
    """回滚探针（AO_POOL_AGY_PROBE=statusline）：保留来源、身份证据、认证分类与进程回收。"""
    started = time.time()
    gen = _gen12()
    s1, s1b = fp.agy_probes_passed()
    account_fp, esig, full_before = _agy_identity_snapshot()

    def err_pair(st: str, cls: str, msg: str = "", ec: str | None = None) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {p: _base_obs(p, st, cls, now=now, obs_started_at=started, source="agy statusLine", account_fp=account_fp,
                             evidence_sig=esig, generation=gen, error=msg, error_class=ec) for p in AGY_PROVIDERS}

    if not pathlib.Path(AGY_BIN).is_file():
        return err_pair("agy_not_installed", "config")
    proc = None
    try:
        with tempfile.TemporaryDirectory(prefix="ao-agy-quota-") as td:
            out_file = pathlib.Path(td) / "quota.json"
            script = pathlib.Path(td) / "capture.py"
            script.write_text(
                "#!/usr/bin/env python3\nimport sys, json, pathlib\nraw = sys.stdin.read()\n"
                "if raw.strip():\n    try:\n        d = json.loads(raw)\n"
                "        if isinstance(d.get('quota'), dict) and d['quota']:\n"
                f"            pathlib.Path({str(out_file)!r}).write_text(json.dumps(d))\n"
                "    except Exception:\n        pass\nprint('ok')\n", encoding="utf-8")
            script.chmod(0o755)
            settings = json.dumps({"statusLine": {"type": "command", "command": str(script)}})
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
            proc = subprocess.Popen([AGY_BIN, "--settings", settings], stdin=slave, stdout=slave, stderr=slave,
                                    cwd="/tmp", close_fds=True, env=dict(os.environ, TERM="xterm-256color", AGY_CLI_DISABLE_AUTO_UPDATE="true"))
            os.close(slave)
            t0 = time.time()
            buffer = b""
            exited_naturally = False
            try:
                while time.time() - t0 < timeout:
                    r, _, _ = select.select([master], [], [], 0.2)
                    if r:
                        try:
                            chunk = os.read(master, 8192)
                            buffer += chunk
                            if b"\x1b[6n" in chunk:
                                os.write(master, b"\x1b[1;1R")
                        except OSError:
                            break
                    if out_file.is_file():
                        break
                    if proc.poll() is not None:
                        exited_naturally = True  # 程序自然退出（非超时）
                        break
            finally:
                try:
                    os.close(master)
                except OSError:
                    pass
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
                    proc.wait()
            observed = time.time()
            _fp_after, _sig_after, full_after = _agy_identity_snapshot()
            if full_before != full_after:
                return None
            verified = time.time()
            if not out_file.is_file():
                text = buffer.decode("utf-8", errors="ignore").lower()
                if any(k in text for k in ("not logged in", "please log in", "login required", "unauthenticated")):
                    cls = "auth_exec" if (s1 and s1b) else "probe_denied"
                    return err_pair("auth_required", cls, "login required", "auth")
                if exited_naturally:
                    return err_pair("error", "transient", "statusLine probe exited", "network")
                return err_pair("timeout", "transient", "statusLine quota not emitted", "timeout")
            payload = json.loads(out_file.read_text(encoding="utf-8"))
            q = payload.get("quota") or {}
            return {
                "agy-gemini": _agy_build_group("agy-gemini", q, "gemini-5h", "gemini-weekly", observed, gen, account_fp, esig,
                                               source="agy statusLine", obs_started_at=started, identity_verified_at=verified),
                "agy-claude": _agy_build_group("agy-claude", q, "3p-5h", "3p-weekly", observed, gen, account_fp, esig,
                                               source="agy statusLine", obs_started_at=started, identity_verified_at=verified),
            }
    except Exception:
        if proc is not None:
            try:
                proc.kill()
                proc.wait()
            except Exception:
                pass
        return err_pair("error", "transient", "statusLine probe failed", "network")


def _observe_and_commit(prov: str, fetch_fn, **kw) -> bool:
    for _attempt in range(2):
        obs = fetch_fn(**kw)
        if obs is None:
            continue  # 归属复核失配 → 完整重抓一次
        with _file_lock(_v2_lock_path()):
            cache = _read_v2_cache_locked()
            iid = FILE_SIG_IDENTITY.get(prov)
            if iid and "_watch_sig" in obs and fp.watch_signature(iid) != obs["_watch_sig"]:
                continue  # 锁内 stat 复核不同 → 重抓
            merged = _merge_record(cache["providers"].get(prov), _strip_private(obs), time.time())
            if merged is not None:
                cache["providers"][prov] = merged
                _write_v2_cache(cache)
            return True
    with _file_lock(_v2_lock_path()):
        cache = _read_v2_cache_locked()
        rec = cache["providers"].get(prov)
        if rec:
            rec["race_count"] = rec.get("race_count", 0) + 1
            rec["last_race_at"] = time.time()
            _write_v2_cache(cache)
    return False


def _observe_and_commit_agy(fetch_fn, **kw) -> bool:
    for _attempt in range(2):
        pair = fetch_fn(**kw)
        if pair is None:
            continue  # 完整身份复核失配 → 双桶一起重抓
        with _file_lock(_v2_lock_path()):
            cache = _read_v2_cache_locked()
            now = time.time()
            merged_g = _merge_record(cache["providers"].get("agy-gemini"), _strip_private(pair["agy-gemini"]), now)
            merged_c = _merge_record(cache["providers"].get("agy-claude"), _strip_private(pair["agy-claude"]), now)
            if merged_g is None or merged_c is None:
                return True  # 任一桶被拒 → 整对原子丢弃，绝不只写一桶
            new_gen = pair["agy-gemini"]["generation"]
            if merged_g["generation"] != new_gen or merged_c["generation"] != new_gen:
                return True  # 两桶必须同属新代；一侧保留旧代记录 → 整对拒绝不落盘
            cache["providers"]["agy-gemini"] = merged_g
            cache["providers"]["agy-claude"] = merged_c
            _write_v2_cache(cache)
        return True
    with _file_lock(_v2_lock_path()):
        cache = _read_v2_cache_locked()
        changed = False
        for prov in AGY_PROVIDERS:
            rec = cache["providers"].get(prov)
            if rec:
                rec["race_count"] = rec.get("race_count", 0) + 1
                rec["last_race_at"] = time.time()
                changed = True
        if changed:
            _write_v2_cache(cache)
    return False


def _read_current(*, non_native=False) -> tuple[dict[str, str | None], str | None, dict[str, str | None]]:
    """调用者取值前重读当前路由身份、MiniMax 执行身份与证据签名（C2.3）。"""
    cur: dict[str, str | None] = {}
    sig: dict[str, str | None] = {}
    if not non_native:
        info = fp.codex_account_info()
        cur["codex"] = info["fp"].fp_full
        sig["codex"] = info["evidence_sig"]
        s1, _s1b = fp.agy_probes_passed()
        ag_fp = ag_sig = None
        if s1:
            attrs = fp.antigravity_attributes()
            if attrs:
                ag_fp = fp.fp_from_material("antigravity", attrs["acct"] + "\x00" + attrs["cdat"])
                ag_sig = fp.sig_from_watch((attrs["acct"], attrs["cdat"], attrs["mdat"]))
        cur["agy-gemini"] = cur["agy-claude"] = ag_fp
        sig["agy-gemini"] = sig["agy-claude"] = ag_sig
    for iid, prov in (("kimi", "kimi-code"), ("bailian", "bailian"), ("minimax", "minimax"), ("workbuddy_billing", "codebuddy")):
        cur[prov] = fp.identity(iid).fp_full
        sig[prov] = fp.sig_from_watch(fp.watch_signature("minimax_exec" if prov == "minimax" else iid))
    cur_exec = fp.identity("minimax_exec").fp_full
    return cur, cur_exec, sig


def _daemon_view(provider: str, row: dict[str, Any], now: float) -> dict[str, Any]:
    # A daemon reading has no account fingerprint. Never attach one or persist it.
    return {
        "provider": provider, "source": "daemon_snapshot", "effective_source": "probe",
        "remaining_pct": row["remaining_pct"], "fetched_at": row["fetched_at"],
        "cycle_period": row["cycle_period"], "cycle_remaining_pct": row["cycle_remaining_pct"],
        "cycle_reset_at": row["cycle_reset_at"],
        **{key: row.get(key) for key in WINDOW_FIELDS},
        "status": "ok", "status_class": "ok", "routing_effect": "normal", "quota_state": "measured",
        "display_pct": row["remaining_pct"], "reset_local": _format_reset_local(row["reset_at"]),
        "observed_age_s": round(now - row["fetched_at"], 3), "identity_state": "unverified",
        "account_fp8": None, "fp_match": None, "last_ok": None, "override": None, "error_class": None,
        "credits_remaining": row.get("credits_remaining"), "credits_total": row.get("credits_total"),
        "credits_used": row.get("credits_used"),
    }


def load_quotas(*, force_refresh: bool = False, refresh_fast: bool = True, refresh_agy: bool = False,
                providers: list[str] | None = None, cache_only: bool = False,
                non_native: bool = False) -> dict[str, dict[str, Any]]:
    def routing_record(cache, prov):
        rec = cache["providers"].get(prov)
        if prov != "kimi-code" or not rec or rec.get("source") != "api.kimi.com/coding/v1/usages":
            return rec
        # 旧直查只算周及 5h，月字段可能是本地补值。只过滤本次读数，保留失败及认证证据。
        ok = rec.get("last_ok")
        if ok and ok.get("account_fp") and not isinstance(ok.get("kimi_month_total_observed"), bool):
            return None if rec["status_class"] == "ok" else {**rec, "last_ok": None}
        return rec

    with _file_lock(_v2_lock_path()):
        _read_v2_cache_locked()  # 确保 v2 存在（含 v1 种子）
    enabled = (os.environ.get("AI_QUOTA_SNAPSHOT_FILE", "").strip()
               or (pathlib.Path.home() / ".local/bin/ai-quota-daemon").is_file())
    daemon = daemon_quotas(_daemon_snapshot_v2_path(), time.time()) if enabled else {}
    targets = providers or list(QUOTA_PROVIDERS)
    if non_native:
        targets = [p for p in targets if p not in routing.NATIVE]
    if not cache_only and (force_refresh or any(p not in daemon for p in targets)):
        cur0, _exec0, sig0 = _read_current(non_native=True) if non_native else _read_current()
        now = time.time()
        fast_tasks = []
        need_agy = False
        for prov in targets:
            if prov in daemon and not force_refresh:
                continue
            rec = routing_record(_read_v2_cache(), prov)
            if prov in AGY_PROVIDERS:
                if refresh_agy and _needs_refresh(prov, rec, cur0.get(prov), sig0.get(prov), now, force_refresh):
                    need_agy = True
            elif refresh_fast or force_refresh:
                if _needs_refresh(prov, rec, cur0.get(prov), sig0.get(prov), now, force_refresh):
                    fast_tasks.append(prov)
        fetchers = {"minimax": _fetch_quota_minimax, "kimi-code": _fetch_quota_kimi, "codex": _fetch_quota_codex,
                    "bailian": _fetch_quota_bailian, "codebuddy": _fetch_quota_codebuddy}
        if fast_tasks or need_agy:
            # agy 与 5 个快渠道同池真并发：慢探针不再阻塞快渠道落盘
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(_observe_and_commit, p, fetchers[p]): p for p in fast_tasks if p in fetchers}
                if need_agy:
                    futs[ex.submit(_observe_and_commit_agy, _fetch_quota_agy)] = "agy"
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except Exception:
                        pass
    # 合并写回之后重读身份取值（C2.3⑦）
    cur, cur_exec, sig = _read_current(non_native=True) if non_native else _read_current()
    cache = _read_v2_cache()
    overrides = _load_overrides_v2()
    now = time.time()
    views: dict[str, dict[str, Any]] = {}
    for prov in (targets if non_native else QUOTA_PROVIDERS):
        ovr = overrides.get(prov)
        monitor_now = None
        if ovr and not ovr.get("bound") and prov in fp.PROVIDER_MONITOR:
            monitor_now = fp.monitor_fingerprint(fp.PROVIDER_MONITOR[prov])
        cached = routing_record(cache, prov)
        views[prov] = _effective_view(prov, cached, cur=cur.get(prov),
                                      cur_exec_minimax=cur_exec, cur_sig=sig.get(prov), ovr=ovr,
                                      monitor_fp_now=monitor_now, now=now)
        view = views[prov]
        if prov not in daemon or view["quota_state"] in ("blocked", "override", "override_unbound"):
            continue
        row = daemon[prov]
        last_ok = (cached or {}).get("last_ok") or {}
        # 更晚的周、5h 读数不能证明共享月总已重置。
        unconfirmed_reset = (prov == "kimi-code" and row.get("monthly_remaining_pct") == 0
                             and not last_ok.get("kimi_month_total_observed"))
        if (not unconfirmed_reset and view["quota_state"] in ("measured", "stale")
                and last_ok.get("observed_at", 0) >= row["fetched_at"]):
            continue
        if 0 <= now - row["fetched_at"] <= 1800:
            views[prov] = _daemon_view(prov, row, now)
    return views


def _load_rotation_state(path: pathlib.Path = DEFAULT_ROTATION_PATH) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "roles": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("roles"), dict):
            return raw
    except Exception:
        pass
    return {"version": 1, "roles": {}}


def _prune_role_events(
    role_state: dict[str, Any], now: float, window_sec: float
) -> list[dict[str, Any]]:
    cutoff = now - max(60.0, window_sec)
    events = role_state.get("events")
    if not isinstance(events, list):
        return []
    return [
        ev for ev in events
        if isinstance(ev, dict) and float(ev.get("ts", 0) or 0) >= cutoff and ev.get("model")
    ]


def read_ao_action(action, params, timeout):
    try:
        result = subprocess.run([AO_BIN, "call", action, "--input", json.dumps(params), "--json"],
                                capture_output=True, timeout=timeout, check=True)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def session_owner(harness, sid, timeout):
    response = read_ao_action("account.session", {"sessionId": sid}, timeout)
    if isinstance(response, dict):
        if response.get("provider", harness) != harness:
            return None
        accounts = response.get("accounts", response)
        if not isinstance(accounts, dict):
            return None
        if "accounts" in response or "codex" in accounts or "agy" in accounts:
            response = accounts.get(harness)
        else:
            response = response.get("accountId")
    if not isinstance(response, str) or not response:
        return None
    return response


_SESSION_ACCOUNTS = {}


def session_account(harness, sid, members, deadline):
    stamp = time.monotonic()
    token = (harness, sid)
    cached = _SESSION_ACCOUNTS.get(token)
    if (cached and cached[0] > stamp and routing.current_member(members.get(cached[1], {}))
            and cached[2] == dispatch.identity_version(members[cached[1]])):
        return cached[1]
    if stamp >= deadline:
        return None
    response = session_owner(harness, sid, deadline - stamp)
    if not response:
        return None
    keys = [key for key, m in members.items() if routing.current_member(m) and m.get("external_ref") == response]
    if len(keys) != 1:
        return None
    key = routing.account_key(keys[0])
    if len(_SESSION_ACCOUNTS) >= 256:
        _SESSION_ACCOUNTS.clear()
    _SESSION_ACCOUNTS[token] = (stamp + 2, key, dispatch.identity_version(members[key]))
    return key


def codebuddy_jobs():
    for path in CODEBUDDY_JOBS.glob("*.json"):
        job = _read_json_dict(path)
        if job and (job.get("state") == "running" or job.get("notify_pending")):
            yield path, job


def _fetch_active_ao_counts(timeout: float = 1.5) -> dict[str, int]:
    counts = {}
    for _, job in codebuddy_jobs():
        key = job.get("candidate_key") or job.get("model")
        if job.get("state") == "running" and isinstance(key, str) and pid_alive(job.get("pid")):
            counts[key] = counts.get(key, 0) + 1
    deadline = time.monotonic() + timeout
    try:
        req = urllib.request.Request(f"{get_ao_api_base()}/api/v1/sessions?active=true&limit=100")
        with _local_opener().open(req, timeout=timeout) as r:
            sessions = json.load(r).get("sessions", [])
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return counts
    members, pending = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for s in sessions:
            if (not isinstance(s, dict) or s.get("isTerminated") or s.get("kind") == "orchestrator"
                    or str(s.get("status")).lower() not in ACTIVE_SESSION_STATUSES):
                continue
            model, harness, sid = s.get("model"), s.get("harness"), s.get("id")
            if not isinstance(model, str) or not model:
                continue
            if harness not in ("codex", "agy"):
                if harness:
                    counts[model] = counts.get(model, 0) + 1
                continue
            channel = "ao-" + harness
            if channel not in members:
                members[channel] = registry_members(channel)
            if sid and members[channel]:
                pending.append((channel, model, executor.submit(
                    session_account, harness, sid, members[channel], deadline)))
            else:
                counts["unattributed"] = counts.get("unattributed", 0) + 1
        for channel, model, future in pending:
            key = future.result()
            name = f"{channel}|{model}|{key}" if key else "unattributed"
            counts[name] = counts.get(name, 0) + 1
    return counts


RHO_MIN = 0.25
BURST_SOFT_PCT = 20.0
TL_FLOOR = 0.02
BOOST_HIGH_RHO = 1.25
BOOST_URGENT_RHO = 1.6
BOOST_URGENT_HOURS = 48.0
BOOST_URGENT_NEAR_RHO = 1.1

DEFAULT_PACING_CONFIG = {
    "version": 2,
    "rho_max": 1.0,
    "enabled": True,
    "surplus_boost_enabled": True,
    "deficit_guard_disabled_providers": [],
    "min_effective_pct_for_boost": 25.0,
    "boost_rules": {
        "codex": {"high": {"effort": "ultra", "fast": False},
                  "urgent": {"model": "gpt-6.3-astra", "effort": "ultra", "fast": False}},
        "agy-gemini": {"high": {"model": "gemini-4-hydrogen-xhigh"}, "urgent": {"model": "gemini-4-hydrogen-xhigh"}},
        "minimax": {"high": {"effort": "max"}, "urgent": {"effort": "max"}},
        "kimi-code": {"high": {"model": "kimi-code/k3.1-pro", "effort": "max"},
                      "urgent": {"model": "kimi-code/k3.1-pro", "effort": "max"}},
    },
}


def _pacing_path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("AO_POOL_PACING_CONFIG") or "~/.ao/state/quota-pacing.json").expanduser()


def _valid_pacing_version(data):
    return data is not None and type(data.get("version", 1)) is int and data.get("version", 1) in (1, 2)


def _disabled_providers(data: dict) -> set[str]:
    values = data.get("deficit_guard_disabled_providers")
    if not isinstance(values, list):
        return set()
    return {v for v in values if isinstance(v, str) and v in QUOTA_PROVIDERS}


def load_pacing_config() -> dict[str, Any]:
    config = copy.deepcopy(DEFAULT_PACING_CONFIG)
    data = _read_json_dict(_pacing_path()) or {}
    if _valid_pacing_version(data):
        for key in ("enabled", "surplus_boost_enabled"):
            if type(data.get(key)) is bool:
                config[key] = data[key]
        for key, low, high in (("rho_max", 1, 2), ("min_effective_pct_for_boost", 0, 100)):
            value = data.get(key)
            if type(value) in (int, float) and low <= value <= high:
                config[key] = float(value)
        config["deficit_guard_disabled_providers"] = sorted(_disabled_providers(data))
        rules = data.get("boost_rules")
        if isinstance(rules, dict):
            for provider, tiers in rules.items():
                if provider not in QUOTA_PROVIDERS or not isinstance(tiers, dict):
                    continue
                for tier in ("high", "urgent"):
                    rule = tiers.get(tier)
                    if not isinstance(rule, dict):
                        continue
                    merged = config["boost_rules"].setdefault(provider, {}).setdefault(tier, {})
                    for key in ("model", "effort"):
                        if isinstance(rule.get(key), str) and rule[key].strip():
                            merged[key] = rule[key].strip()
                    if provider == "codex" or "fast" in rule:
                        merged["fast"] = False
    if os.environ.get("AO_POOL_PACING") == "0":
        config["enabled"] = False
    if os.environ.get("AO_POOL_SURPLUS_BOOST") == "0":
        config["surplus_boost_enabled"] = False
    return config


def _provider_list(value: str) -> set[str]:
    providers = {p.strip() for p in value.split(",")}
    if not providers.issubset(QUOTA_PROVIDERS):
        raise argparse.ArgumentTypeError("可用渠道为 " + ", ".join(QUOTA_PROVIDERS))
    return providers


def cmd_pacing(args: argparse.Namespace) -> int:
    disable = set().union(*args.disable_deficit)
    enable = set().union(*args.enable_deficit)
    if args.set_rho_max is not None and not 1 <= args.set_rho_max <= 2:
        print("rho_max 须在 [1, 2] 范围内", file=sys.stderr)
        return 2
    if disable or enable or args.disable or args.enable or args.set_rho_max is not None or args.downgrade_v1:
        if args.init or disable & enable:
            print("渠道开关不能与 --init 合用，也不能同时开启和关闭同一渠道", file=sys.stderr)
            return 2
        path = _pacing_path()
        with _file_lock(path.with_name(path.name + ".lock")):
            data = _read_json_dict(path) if os.path.lexists(path) else {"version": 1}
            if not _valid_pacing_version(data):
                print("配速配置损坏或版本不支持，保留原文件", file=sys.stderr)
                return 1
            if args.set_rho_max is not None:
                backup = path.with_name("quota-pacing.v1.bak.json")
                if data.get("version", 1) == 1 and not os.path.lexists(backup):
                    fp._atomic_write_json(backup, data)
                data.update(version=2, rho_max=args.set_rho_max)
            elif args.downgrade_v1:
                data["version"] = 1
                data.pop("rho_max", None)
            elif args.disable or args.enable:
                data["enabled"] = args.enable
            if disable or enable:
                data["deficit_guard_disabled_providers"] = sorted((_disabled_providers(data) | disable) - enable)
            fp._atomic_write_json(path, data)
    if args.init:
        path = _pacing_path()
        with _file_lock(path.with_name(path.name + ".lock")):
            if not args.force and os.path.lexists(path):
                print(f"已存在，保留当前配置 {path}", file=sys.stderr)
                return 1
            fp._atomic_write_json(path, DEFAULT_PACING_CONFIG)
        print(path)
    else:
        print(json.dumps(load_pacing_config(), indent=2, ensure_ascii=False))
    return 0


def _neutral_pacing() -> dict[str, Any]:
    return {
        "state": "neutral",
        "surplus_pct": None,
        "days_left": None,
        "score_delta": 0.0,
        "rho": None, "mult": 1.0, "burst_mult": 1.0, "long_rem_pct": None,
        "boost_tier": None,
        "label": "-",
        "deficit_guard_disabled": False,
    }


def _calendar_month_duration_sec(reset_at: float) -> float:
    end = datetime.datetime.fromtimestamp(reset_at, tz=datetime.timezone.utc)
    month = end.month - 1 or 12
    year = end.year - (month == 12)
    day = min(end.day, calendar.monthrange(year, month)[1])
    start = end.replace(year=year, month=month, day=day)
    return max(28 * 86400.0, (end - start).total_seconds())


def compute_pacing(rec, now=None, provider=None, *, use_pacing=True):
    return _runway_pacing(rec, now, load_pacing_config(), provider, use_pacing=use_pacing)


def _runway_pacing(rec, now, config, provider, *, use_pacing=True):
    """长窗按最紧的剩余量/剩余时间配速，短窗独立限速。"""
    result = _neutral_pacing()
    if not use_pacing or not config["enabled"] or not isinstance(rec, dict):
        return result
    ts = time.time() if now is None else now
    disabled = (provider or rec.get("provider")) in config["deficit_guard_disabled_providers"]
    result["deficit_guard_disabled"] = disabled
    burst = rec.get("burst_remaining_pct")
    if type(burst) in (float, int) and 0 <= burst <= 100:
        result["burst_mult"] = min(1.0, burst / BURST_SOFT_PCT)
    else:
        burst = None

    windows = []
    for period in ("weekly", "monthly"):
        rem, reset = rec.get(period + "_remaining_pct"), rec.get(period + "_reset_at")
        if (rem is None or reset is None) and rec.get("cycle_period") == period:
            rem, reset = rec.get("cycle_remaining_pct"), rec.get("cycle_reset_at")
        if type(rem) not in (int, float) or not 0 <= rem <= 100:
            continue
        if type(reset) not in (int, float) or not ts < reset < math.inf:
            continue
        try:
            duration = 7 * 86400.0 if period == "weekly" else _calendar_month_duration_sec(reset)
        except (OverflowError, ValueError, OSError):
            continue
        seconds = reset - ts
        left = min(1.0, seconds / duration)
        rho = min(3.0, (rem / 100.0) / max(left, TL_FLOOR))
        windows.append((rho, rem, seconds, left))
    if not windows:
        return result

    rho, rem, seconds, left = min(windows, key=lambda row: row[0])
    mult = min(config["rho_max"], max(RHO_MIN, rho))
    tier = None
    if disabled and mult < 1:
        state, mult, label = "neutral", 1.0, "免保护"
    elif rho >= BOOST_URGENT_RHO or (seconds <= BOOST_URGENT_HOURS * 3600 and rho >= BOOST_URGENT_NEAR_RHO):
        state, tier, label = "surplus_urgent", "urgent", "盈余"
    elif rho >= BOOST_HIGH_RHO:
        state, tier, label = "surplus", "high", "盈余"
    elif rho < 0.85:
        state, label = ("deficit_severe" if rho < 0.5 else "deficit"), "↓保护"
    else:
        state, label = "neutral", "均衡"
    if rem < config["min_effective_pct_for_boost"] or (burst is not None and burst < BURST_SOFT_PCT):
        tier = None
    result.update(rho=rho, mult=mult, long_rem_pct=rem, days_left=round(seconds / 86400, 2),
                  surplus_pct=round(rem - left * 100, 1), state=state, boost_tier=tier,
                  label=f"ρ={rho:.2f} {label}")
    return result


def _public_pacing(pacing):
    # Keep full precision for ranking, but avoid fingerprint-like digit runs in JSON.
    return {key: round(value, 6) if isinstance(value, float) else value for key, value in pacing.items()}


def _boost_preview_tag(prov: str, entry: dict[str, Any], boost_meta: dict[str, Any] | None) -> str | None:
    if not boost_meta:
        return None
    target = boost_meta["to"]
    model = target.get("model")
    effort = target.get("effort")
    if model and model != entry.get("model"):
        if prov == "kimi-code" and effort:
            return f"{model.rsplit('/', 1)[-1].removesuffix('-pro')}/{effort}"
        return model.rsplit("-", 1)[-1] if prov in ("codex", "agy-gemini") else model
    return effort


def apply_surplus_boost(
    entry: dict[str, Any],
    view: dict[str, Any] | None,
    role: str,
    now: float | None = None,
    *, use_pacing: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """长窗盈余时为 worker 候选升档思考级别/模型等级；绝不修改原 dict。"""
    base = dict(entry)
    if not use_pacing or role != "worker":
        return base, None
    config = load_pacing_config()
    if not config["surplus_boost_enabled"]:
        return base, None
    if not base.get("allow_surplus_boost", True):
        return base, None
    if not isinstance(view, dict):
        return base, None
    if view.get("routing_effect") in ("unknown", "blocked"):
        return base, None
    prov = quota_provider_for_entry(base)
    pacing = _runway_pacing(view, now, config, prov)
    tier = pacing.get("boost_tier")
    if tier not in ("high", "urgent"):
        return base, None

    rule = config["boost_rules"].get(prov, {}).get(tier)
    if not rule:
        return base, None
    boosted = {**base, **rule}
    keys = tuple(dict.fromkeys(("model", *rule)))

    from_snap = {k: (bool(base.get(k, False)) if k == "fast" else base.get(k)) for k in keys}
    to_snap = {k: (bool(boosted.get(k, False)) if k == "fast" else boosted.get(k)) for k in keys}
    if from_snap == to_snap:
        return base, None

    boost_meta = {
        "applied": True,
        "tier": tier,
        "state": pacing["state"],
        "surplus_pct": pacing["surplus_pct"],
        "days_left": pacing["days_left"],
        "from": from_snap,
        "to": to_snap,
    }
    return boosted, boost_meta


def _bucket_key(entry):
    account = entry.get("resolved_account") or entry.get("account") or "default"
    return entry.get("bucket_key") or f"{quota_provider_for_entry(entry)}::{account}"


def _rotation_rows(entries, events, active, quotas, now, use_pacing, *, survivors=None, cooldowns=None):
    """Count legacy and bound events together, including load from inactive siblings."""
    by_key = {e["candidate_key"]: _bucket_key(e) for e in entries if e.get("candidate_key")}
    by_model = {e["model"]: quota_provider_for_entry(e) for e in entries}

    def attribute(key, provider=None):
        if key in by_key:
            return by_key[key]
        parts = key.split("|")
        if len(parts) == 3:
            channel, model, account = parts
            provider = provider or quota_provider_for_entry(dict(channel=channel, model=model))
        else:
            account = "default"
            provider = provider or by_model.get(key) or quota_provider_for_entry(dict(model=key))
        return f"{provider}::{account}" if provider and provider != "unknown" else None

    def model_count(counts, entry):
        key = routing.state_key(entry)
        count = counts.get(key, 0)
        if key != entry["model"] and entry.get("resolved_account", "default") == "default":
            count += counts.get(entry["model"], 0)
        return count

    used, bucket_used, bucket_active = Counter(), Counter(), Counter()
    latest = None
    for event in events:
        key = routing.state_key(event)
        used[key] += 1
        bucket = event.get("bucket_key") or attribute(key, event.get("provider"))
        if bucket:
            bucket_used[bucket] += 1
            if latest is None or event["ts"] >= latest[0]:
                latest = (event["ts"], bucket, key)
    for key, count in active.items():
        if key != "unattributed":
            bucket = attribute(key)
            if bucket:
                bucket_active[bucket] += count

    config = load_pacing_config()
    rows = []
    weights = {}
    for entry in entries if survivors is None else survivors:
        provider = quota_provider_for_entry(entry)
        bucket = _bucket_key(entry)
        view = routing.quota(entry, provider, quotas) if quotas else {}
        pacing = _runway_pacing(view, now, config, provider, use_pacing=use_pacing)
        weight = float(entry.get("weight", 1))
        skip = routing.skip_reason(view, routing.lookup(cooldowns or {}, entry))
        if survivors is not None or (entry.get("enabled", True) and skip in (None, "low_quota")):
            weights[bucket] = max(weights.get(bucket, 0), weight)
        pct = view.get("remaining_pct")
        rows.append(dict(entry=entry, model=entry["model"], provider=provider, weight=weight,
                         bucket_key=bucket, bucket_used=bucket_used[bucket], bucket_active=bucket_active[bucket],
                         used_in_window=model_count(used, entry), active_running=model_count(active, entry),
                         pacing=pacing, remaining_pct=pct, skip_reason=skip,
                         effective_pct=float(pct) if pct is not None else QUOTA_UNKNOWN_FALLBACK_PCT))
    for row in rows:
        p = row["pacing"]
        row["effective_weight"] = weights.get(row["bucket_key"], 0) * p["mult"] * p["burst_mult"]
        row["score"] = row["effective_weight"] / (1 + row["bucket_used"] + row["bucket_active"])
    return rows, latest


def _top_ties(items, score, key, last):
    best = max(map(score, items))
    tied = [item for item in items if abs(score(item) - best) < 1e-9]
    alternatives = [item for item in tied if key(item) != last]
    return alternatives or tied, bool(alternatives and len(alternatives) < len(tied))


def _record_rotation(role, events, chosen, model, now, **extra):
    bucket = _bucket_key(chosen)
    event = dict(ts=now, model=model, provider=quota_provider_for_entry(chosen),
                 candidate_key=chosen.get("candidate_key"), bucket_key=bucket, **extra)
    events.append(event)
    role.update(events=events, last_model=model, last_ts=now, last_candidate_key=event["candidate_key"],
                last_bucket_key=bucket)


def _select_candidate_unlocked(
    pools: dict[str, list[dict[str, Any]]],
    role: str,
    excl_models: set[str],
    excl_families: set[str],
    cooldowns: dict[str, dict[str, Any]],
    *,
    quotas: dict[str, dict[str, Any]] | None = None,
    use_quota: bool = True,
    use_pacing: bool | None = None,
    use_rotation: bool = True,
    window_minutes: float = ROTATION_DEFAULT_WINDOW_MIN,
    rotation_state: dict[str, Any] | None = None,
    active_counts: dict[str, int] | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool, bool, dict[str, Any]]:
    ts_now = time.time() if now is None else now
    if use_pacing is None:
        use_pacing = use_quota
    base = [
        e for e in pools[role]
        if e.get("enabled", True) and not routing.lookup(cooldowns, e) and float(e.get("weight", 1)) > 0
    ]
    if not base:
        raise RuntimeError(json.dumps({"error": "NO_AVAILABLE_MODEL", "role": role, "reason": "all_unavailable"}, ensure_ascii=False))

    # 认证阻断门（位于 Gate 1 冷却之后、Gate 2 低余量之前）：作用于基础候选集，放宽不重新引入
    auth_blocked: list[dict[str, Any]] = []
    if use_quota and quotas:
        unblocked = []
        for e in base:
            prov = quota_provider_for_entry(e)
            view = routing.quota(e, prov, quotas)
            if view and routing.unavailable(view):
                if view.get("routing_effect") == "blocked":
                    auth_blocked.append({"model": e["model"], "provider": prov})
            else:
                unblocked.append(e)
        if not unblocked:
            raise RuntimeError(json.dumps({"error": "NO_AVAILABLE_MODEL", "reason": "all_auth_blocked", "role": role, "blocked": auth_blocked}, ensure_ascii=False))
        base = unblocked

    exhausted = []
    if use_quota and quotas:
        available = [e for e in base if routing.skip_reason(
            routing.quota(e, quota_provider_for_entry(e), quotas), False) != "exhausted"]
        if not available:
            raise RuntimeError(json.dumps(dict(error="NO_AVAILABLE_MODEL", reason="all_exhausted", role=role)))
        exhausted = [dict(model=e["model"], provider=quota_provider_for_entry(e),
                          remaining_pct=0, skip_reason="exhausted") for e in base if e not in available]
        base = available

    candidates = [
        e for e in base
        if e["model"] not in excl_models and e.get("family", "") not in excl_families
    ]
    family_relaxed = False
    model_relaxed = False
    if not candidates and excl_families:
        candidates = [e for e in base if e["model"] not in excl_models]
        family_relaxed = True
    if not candidates and excl_models:
        candidates = list(base)
        model_relaxed = True

    rng = random.SystemRandom()
    meta: dict[str, Any] = {
        "quota_routing": False,
        "rotation_routing": False,
        "low_quota_skipped": [],
        "auth_blocked": auth_blocked,
        "auth_gate": "enabled" if (use_quota and quotas) else "disabled",
        "stale_used": [],
    }

    def entry_pct(e: dict[str, Any]) -> float | None:
        if not quotas:
            return None
        rec = routing.quota(e, quota_provider_for_entry(e), quotas)
        if not rec:
            return None
        val = rec.get("remaining_pct")
        return float(val) if val is not None else None

    # Gate 1 (already filtered above): enabled + not in cooldown
    # Gate 2: Low-quota guard — skip models with known remaining <= 5% when healthier ones exist
    pool_after_guard = candidates
    if use_quota and quotas:
        healthy = [e for e in candidates if (entry_pct(e) is None or float(entry_pct(e)) > QUOTA_LOW_THRESHOLD_PCT)]
        skipped = [
            {"model": e["model"], "provider": quota_provider_for_entry(e), "remaining_pct": entry_pct(e)}
            for e in candidates if e not in healthy
        ]
        pool_after_guard = healthy if healthy else candidates
        meta["quota_routing"] = True
        meta["low_quota_skipped"] = exhausted + (skipped if healthy else [])
        meta["low_quota_relaxed"] = (not healthy) and bool(skipped)
        meta["stale_used"] = [
            {"model": e["model"], "provider": quota_provider_for_entry(e)}
            for e in pool_after_guard
            if (routing.quota(e, quota_provider_for_entry(e), quotas) or {}).get("quota_state") == "stale"
        ]

    if use_rotation:
        rstate = (rotation_state or {}).get("roles", {}).get(role, {})
        window_sec = max(60.0, float(window_minutes) * 60.0)
        events = _prune_role_events(rstate, ts_now, window_sec)
        rows, latest = _rotation_rows(pools[role], events, active_counts or {}, quotas if use_quota else {},
                                      ts_now, use_pacing, survivors=pool_after_guard)
        last_bucket = latest[1] if latest else rstate.get("last_bucket_key")
        last_model = latest[2] if latest else rstate.get("last_candidate_key") or rstate.get("last_model")
        buckets = {}
        for row in rows:
            buckets.setdefault(row["bucket_key"], []).append(row)
        top_buckets, avoided_bucket = _top_ties(
            list(buckets), lambda b: buckets[b][0]["score"], lambda b: b, last_bucket)
        bucket = rng.choice(top_buckets)
        top_band, avoided_model = _top_ties(
            buckets[bucket], lambda r: r["weight"] / (1 + r["used_in_window"] + r["active_running"]),
            lambda r: routing.state_key(r["entry"]), last_model)
        chosen_row = rng.choice(top_band)
        anti_repeat_applied = avoided_bucket or avoided_model
        chosen_base = chosen_row["entry"]
        chosen_qview = routing.quota(chosen_base, chosen_row["provider"], quotas) if (use_quota and quotas) else None
        chosen, boost_meta = apply_surplus_boost(chosen_base, chosen_qview, role, now=ts_now) if (use_pacing and chosen_qview) else (dict(chosen_base), None)
        meta.update({
            "rotation_routing": True,
            "window_minutes": float(window_minutes),
            "formula": "effective_weight / (1 + bucket_used + bucket_active)",
            "base_model": chosen_base["model"],
            "chosen_provider": chosen_row["provider"],
            "chosen_remaining_pct": chosen_row["remaining_pct"],
            "chosen_effective_pct": chosen_row["effective_pct"],
            "chosen_weight": chosen_row["weight"],
            "chosen_used_in_window": chosen_row["used_in_window"],
            "chosen_active_running": chosen_row["active_running"],
            "chosen_pacing_delta": chosen_row["pacing"]["score_delta"],
            "chosen_score": round(chosen_row["score"], 3),
            **{key: chosen_row[key] for key in ("bucket_key", "bucket_active", "bucket_used")},
            "effective_weight": round(chosen_row["effective_weight"], 6),
            "pacing": _public_pacing(chosen_row["pacing"]),
            "pacing_boost": boost_meta,
            "anti_repeat_applied": anti_repeat_applied,
            "last_model": last_model or None,
            "tier_top_band": [
                {
                    "model": r["model"],
                    "provider": r["provider"],
                    "score": round(r["score"], 3),
                    "used": r["used_in_window"],
                    "active": r["active_running"],
                    "remaining_pct": r["remaining_pct"],
                }
                for r in top_band
            ],
        })
        return chosen, pool_after_guard, family_relaxed, model_relaxed, meta

    if not use_quota or not quotas:
        weights = [float(e.get("weight", 1)) for e in pool_after_guard]
        chosen = rng.choices(pool_after_guard, weights=weights, k=1)[0]
        return chosen, pool_after_guard, family_relaxed, model_relaxed, meta

    # Legacy (--no-rotate): weight tier draw + richest-quota top band
    tiers: dict[float, list[dict[str, Any]]] = {}
    for e in pool_after_guard:
        w = float(e.get("weight", 1))
        tiers.setdefault(w, []).append(e)
    tier_keys = list(tiers.keys())
    tier_weights = [sum(float(x.get("weight", 1)) for x in tiers[k]) for k in tier_keys]
    chosen_tier_w = rng.choices(tier_keys, weights=tier_weights, k=1)[0]
    tier_entries = tiers[chosen_tier_w]

    scored = [
        (e, entry_pct(e), float(entry_pct(e)) if entry_pct(e) is not None else QUOTA_UNKNOWN_FALLBACK_PCT)
        for e in tier_entries
    ]
    best_score = max(s for _, _, s in scored)
    top_band = [item for item in scored if item[2] >= best_score - QUOTA_TIE_BAND_PCT]
    chosen_base, chosen_pct, chosen_score = rng.choice(top_band)
    chosen_prov = quota_provider_for_entry(chosen_base)
    chosen_qview = routing.quota(chosen_base, chosen_prov, quotas)
    chosen, boost_meta = apply_surplus_boost(chosen_base, chosen_qview, role, now=ts_now, use_pacing=use_pacing)
    meta["base_model"] = chosen_base["model"]
    meta["chosen_weight_tier"] = chosen_tier_w
    meta["chosen_provider"] = chosen_prov
    meta["chosen_remaining_pct"] = chosen_pct
    meta["chosen_effective_pct"] = chosen_score
    meta["pacing"] = _public_pacing(compute_pacing(chosen_qview, now=ts_now, provider=chosen_prov, use_pacing=use_pacing))
    meta["pacing_boost"] = boost_meta
    meta["tier_top_band"] = [
        {"model": e["model"], "provider": quota_provider_for_entry(e), "remaining_pct": pct}
        for e, pct, _ in top_band
    ]
    return chosen, pool_after_guard, family_relaxed, model_relaxed, meta


def _all_auth_blocked_list(pools, role, cooldowns, quotas) -> list[dict[str, Any]] | None:
    """基础候选（冷却过滤后）全部被认证阻断时返回 blocked 列表，否则 None。"""
    base = [e for e in pools[role] if e.get("enabled", True) and not routing.lookup(cooldowns, e) and float(e.get("weight", 1)) > 0]
    if not base:
        return None
    blocked = []
    unavailable = 0
    for e in base:
        prov = quota_provider_for_entry(e)
        v = routing.quota(e, prov, quotas)
        if v and routing.unavailable(v):
            unavailable += 1
            if v.get("routing_effect") == "blocked":
                blocked.append({"model": e["model"], "provider": prov})
    return blocked if unavailable == len(base) else None


def select_candidate(
    pools: dict[str, list[dict[str, Any]]],
    role: str,
    excl_models: set[str],
    excl_families: set[str],
    cooldowns: dict[str, dict[str, Any]],
    *,
    quotas: dict[str, dict[str, Any]] | None = None,
    use_quota: bool = True,
    use_pacing: bool | None = None,
    use_rotation: bool = True,
    commit_rotation: bool = False,
    window_minutes: float = ROTATION_DEFAULT_WINDOW_MIN,
    rotation_state: dict[str, Any] | None = None,
    active_counts: dict[str, int] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool, bool, dict[str, Any]]:
    if use_pacing is None:
        use_pacing = use_quota
    use_quota = use_quota or routing.has_account_quotas(quotas)
    # 全阻断硬失败前移：在取并发计数（GET /sessions）与轮转锁之前判定，避免无关请求与副作用
    if use_quota and quotas:
        blocked = _all_auth_blocked_list(pools, role, cooldowns, quotas)
        if blocked is not None:
            reason = "all_unavailable" if routing.has_account_quotas(quotas) else "all_auth_blocked"
            if any(e.get("rebind_required") for e in pools[role]):
                reason = "ACCOUNT_REBIND_REQUIRED"
            raise RuntimeError(json.dumps({"error": "NO_AVAILABLE_MODEL", "reason": reason, "role": role, "blocked": blocked}, ensure_ascii=False))
    if not use_rotation or rotation_state is not None:
        act = active_counts if active_counts is not None else (_fetch_active_ao_counts() if use_rotation else {})
        return _select_candidate_unlocked(
            pools, role, excl_models, excl_families, cooldowns,
            quotas=quotas, use_quota=use_quota, use_pacing=use_pacing, use_rotation=use_rotation,
            window_minutes=window_minutes, rotation_state=rotation_state, active_counts=act,
        )

    act = active_counts if active_counts is not None else _fetch_active_ao_counts()
    DEFAULT_ROTATION_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(DEFAULT_ROTATION_LOCK_PATH, "a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            now = time.time()
            state = _load_rotation_state()
            chosen, cand, fam_rel, mod_rel, meta = _select_candidate_unlocked(
                pools, role, excl_models, excl_families, cooldowns,
                quotas=quotas, use_quota=use_quota, use_pacing=use_pacing, use_rotation=True,
                window_minutes=window_minutes, rotation_state=state, active_counts=act, now=now,
            )
            if commit_rotation:
                roles_map = state.setdefault("roles", {})
                rstate = roles_map.setdefault(role, {})
                window_sec = max(60.0, float(window_minutes) * 60.0)
                events = _prune_role_events(rstate, now, window_sec)
                rot_model = str(meta.get("base_model") or chosen["model"])
                _record_rotation(rstate, events, chosen, rot_model, round(now, 3))
                rstate["events"] = events[-200:]
                write_json_atomic(DEFAULT_ROTATION_PATH, state)
                meta["rotation_committed"] = True
            else:
                meta["rotation_committed"] = False
            return chosen, cand, fam_rel, mod_rel, meta
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def cmd_list(args: argparse.Namespace) -> int:
    pools_path = resolve_pools_path(args.pools)
    if getattr(args, "schema", False):
        print(json.dumps(pools_payload(pools_path), ensure_ascii=False))
        return 0
    cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
    use_pacing = use_quota = not getattr(args, "no_quota", False)
    pools, quotas, source = routing_inputs(pools_path, use_quota=use_quota, merge=False)
    use_quota = use_quota or routing.has_account_quotas(quotas)
    window_min = float(getattr(args, "window_min", ROTATION_DEFAULT_WINDOW_MIN) or ROTATION_DEFAULT_WINDOW_MIN)
    rot_state = _load_rotation_state()
    active_counts = _fetch_active_ao_counts()
    now = time.time()
    window_sec = max(60.0, window_min * 60.0)

    roles = [args.role] if args.role else list(pools.keys())
    out: dict[str, Any] = {**source, "pools_file": str(pools_path), "window_minutes": window_min, "roles": {}}
    for r in roles:
        if r not in pools:
            print(f"Error: unknown role '{fp.redact_error(r)}' (available: {', '.join(pools.keys())})", file=sys.stderr)
            return 2
        rstate = rot_state.get("roles", {}).get(r, {})
        events = _prune_role_events(rstate, now, window_sec)
        rows, _ = _rotation_rows(pools[r], events, active_counts, quotas if use_quota else {},
                                 now, use_pacing, cooldowns=cooldowns)
        items = []
        for row in rows:
            entry = row["entry"]
            cd = routing.lookup(cooldowns, entry)
            prov = quota_provider_for_entry(entry)
            qrec = routing.quota(entry, prov, quotas) if use_quota else None
            qpct = qrec.get("remaining_pct") if qrec else None
            used, act = row["used_in_window"], row["active_running"]
            score = round(row["score"], 3)
            items.append({
                **routing.public_binding(entry),
                "channel": entry.get("channel"),
                "provider": prov,
                "model": entry["model"],
                "effort": entry.get("effort", ""),
                "fast": bool(entry.get("fast", False)),
                "family": entry.get("family", ""),
                "weight": entry.get("weight", 1),
                "used_in_window": used,
                "active_running": act,
                "rotation_score": score,
                "enabled": bool(entry.get("enabled", True)),
                "quota_remaining_pct": qpct,
                "quota_reset_local": qrec.get("reset_local", "-") if qrec else "-",
                "cooldown_remaining_sec": int(cd["until"] - now) if cd else 0,
                "cooldown_reason": fp.redact_error(cd.get("reason", "")) if cd else "",
            })
        out["roles"][r] = items

    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(f"Pools file: {pools_path} (rotation window: {window_min:g}m, score = effective_weight / (1 + bucket_used + bucket_active))")
        for r, items in out["roles"].items():
            print(f"\n[{r}]")
            for it in items:
                qpct = it["quota_remaining_pct"]
                q_str = f"quota={qpct:5.1f}%" if qpct is not None else "quota=    -"
                if not it["enabled"]:
                    status = "disabled"
                elif it["cooldown_remaining_sec"] > 0:
                    status = f"cooldown({it['cooldown_remaining_sec']}s: {it['cooldown_reason']})"
                elif qpct is not None and float(qpct) <= QUOTA_LOW_THRESHOLD_PCT:
                    status = f"low-quota({qpct:g}%, auto-skip)"
                else:
                    status = "ready"
                eff_val = f"{it['effort']}+fast" if (it["effort"] and it["fast"]) else (it["effort"] or ("fast" if it["fast"] else ""))
                eff = f" effort={eff_val:<11}" if eff_val else " " * 19
                u_str = f"used={it['used_in_window']}" + (f"+{it['active_running']}act" if it["active_running"] else "")
                print(
                    f"  - {it['model']:<28} channel={it['channel']:<14}{eff} family={it['family']:<9} "
                    f"w={it['weight']} {u_str:<7} score={it['rotation_score']:>4g}  {q_str}  {status}"
                )
    return 0


def cmd_pick(args: argparse.Namespace) -> int:
    pools_path = resolve_pools_path(args.pools)
    cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
    use_pacing = use_quota = not getattr(args, "no_quota", False)
    use_rotation = not getattr(args, "no_rotate", False)
    commit_rotation = use_rotation and (not getattr(args, "peek", False))
    window_min = float(getattr(args, "window_min", ROTATION_DEFAULT_WINDOW_MIN) or ROTATION_DEFAULT_WINDOW_MIN)
    pools, quotas, source = routing_inputs(pools_path, use_quota=use_quota, role=args.role, account=args.account)
    use_quota = use_quota or routing.has_account_quotas(quotas)
    try:
        chosen, candidates, family_relaxed, model_relaxed, qmeta = select_candidate(
            pools,
            args.role,
            set(args.exclude_model or []),
            set(args.exclude_family or []),
            cooldowns,
            quotas=quotas,
            use_quota=use_quota, use_pacing=use_pacing,
            use_rotation=use_rotation,
            commit_rotation=commit_rotation,
            window_minutes=window_min,
        )
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1

    result = {
        **source, **routing.public_binding(chosen),
        "role": args.role,
        "channel": chosen.get("channel"),
        "harness": chosen.get("harness"),
        "model": chosen["model"],
        "effort": chosen.get("effort"),
        "fast": bool(chosen.get("fast", False)),
        "family": chosen.get("family", ""),
        "weight": chosen.get("weight", 1),
        "quota": qmeta,
        "family_exclusion_relaxed": family_relaxed,
        "model_exclusion_relaxed": model_relaxed,
        "candidate_count": len(candidates),
        "candidates": [e["model"] for e in candidates],
        "command_hint": build_command_hint(chosen, args.role) if chosen["resolved_account"] == "default" else None,
        "pools_file": str(pools_path),
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        qpct = qmeta.get("chosen_remaining_pct")
        qdesc = f" quota={qpct:g}%" if qpct is not None else ""
        sdesc = f" score={qmeta['chosen_score']:g}(used={qmeta.get('chosen_used_in_window', 0)})" if qmeta.get("rotation_routing") else ""
        print(f"role={result['role']} channel={result['channel']} model={result['model']} family={result['family']} w={result['weight']}{sdesc}{qdesc}")
        print(f"hint: {result['command_hint']}")
    return 0


def _dispatch_state():
    if not DEFAULT_ROTATION_PATH.exists():
        return {"version": 1, "roles": {}}
    state = _read_json_dict(DEFAULT_ROTATION_PATH)
    if (not state or not isinstance(state.get("roles"), dict)
            or not isinstance(state.get("dispatches", {}), dict)):
        raise ValueError("DISPATCH_LEDGER_UNAVAILABLE")
    return state


def _account_member(channel, key):
    if channel in routing.REGISTRY:
        return (registry_members(channel) or {}).get(key)


def startup_target(channel, provider, account, version):
    view = account_buckets().get(f"{provider}::{account}", {})
    member = _account_member(channel, account)
    if (view.get("recommendation_eligible") and member and version
            and view["identity_version"] == version == dispatch.identity_version(member)):
        return member["external_ref"]


def _dispatch_error(code, **fields):
    print(json.dumps(dict(error=code, **fields)), file=sys.stderr)
    return 1


def cmd_spawn(args: argparse.Namespace, *, platform=None) -> int:
    project_id = args.project or os.environ.get("AO_PROJECT_ID", "")
    if not project_id:
        print("Error: --project is required (or set AO_PROJECT_ID)", file=sys.stderr)
        return 2

    prompt_text = args.prompt
    if args.prompt_file:
        prompt_text = pathlib.Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt_text or not prompt_text.strip():
        print("Error: --prompt or --prompt-file is required", file=sys.stderr)
        return 2

    request_id = args.client_request_id or f"ao-pool-{uuid.uuid4().hex[:12]}"
    key = dispatch.request_key(request_id)
    task_digest = dispatch.digest([project_id, args.role, args.account, args.name, args.parent_session,
                                   args.branch, args.base, args.exclude_model, args.exclude_family,
                                   args.no_rotate, args.no_quota, args.window_min, prompt_text])
    lock = DEFAULT_ROTATION_PATH.parent / "dispatch-locks" / f"req-{hashlib.sha256(request_id.encode()).hexdigest()[:12]}.lock"
    with contextlib.nullcontext() if args.dry_run else _file_lock(lock):
        record = None
        selection_error = None
        if not args.dry_run:
            with _file_lock(DEFAULT_ROTATION_LOCK_PATH):
                record = _dispatch_state().get("dispatches", {}).get(key)
        if record is not None:
            if record.get("task_digest") not in (task_digest, task_digest.replace("-", "")) or record.get("role") != args.role:
                return _dispatch_error("REQUEST_ID_CONFLICT")
            channel, base_model, account = record["candidate_key"].split("|")
            chosen = dict(channel=channel, model=record["model"], candidate_key=record["candidate_key"],
                          resolved_account=account, binding_mode=record["binding_mode"],
                          effort=record["effort"], fast=record["fast"], harness=POOL_HARNESSES[channel])
            source = {}
            qmeta, family_relaxed, model_relaxed = {}, False, False
        else:
            path = resolve_pools_path(args.pools)
            pools, quotas, source = routing_inputs(path, use_quota=not args.no_quota,
                                                   role=args.role, account=args.account)
            cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
            try:
                chosen, _, family_relaxed, model_relaxed, qmeta = select_candidate(
                    pools, args.role, set(args.exclude_model or []), set(args.exclude_family or []),
                    cooldowns, quotas=quotas, use_quota=not args.no_quota or routing.has_account_quotas(quotas),
                    use_pacing=not args.no_quota, use_rotation=not args.no_rotate, window_minutes=args.window_min)
            except RuntimeError as exc:
                if not args.account or args.dry_run:
                    print(str(exc), file=sys.stderr)
                    return 1
                # The explicit target is already known even if all its rows are blocked.
                chosen = pools[args.role][0]
                selection_error = "NO_AVAILABLE_MODEL"
            channel, base_model, account = chosen["candidate_key"].split("|")
            if args.dry_run:
                return _spawn_auto(args, chosen, project_id, prompt_text, request_id, qmeta,
                                   family_relaxed, model_relaxed, source)
            model_capability(channel, base_model)
            model_capability(channel, chosen["model"])
            if not routing.label(args.role) or (chosen.get("effort") and not routing.label(chosen["effort"])):
                raise ValueError("INVALID_ROUTING_INPUT")
            record = dispatch.intent(chosen, args.role, args.account is not None, task_digest,
                                     _account_member(channel, account))
        provider = quota_provider_for_entry(chosen)

        def save(**changes):
            record.update(changes)
            with _file_lock(DEFAULT_ROTATION_LOCK_PATH):
                state = _dispatch_state()
                if record["state"] == "delivered" and not args.no_rotate and not record["rotation_recorded"]:
                    now = time.time()
                    role = state["roles"].setdefault(args.role, {})
                    events = _prune_role_events(role, now, args.window_min * 60)
                    existing = next((e for e in events if e.get("request_id") == key), None)
                    if existing is None:
                        _record_rotation(role, events, chosen, base_model, now, request_id=key)
                    else:
                        existing["bucket_key"] = _bucket_key(chosen)
                        if existing is events[-1]:
                            role["last_bucket_key"] = existing["bucket_key"]
                    record["rotation_recorded"] = True
                state.setdefault("dispatches", {})[key] = record
                _write_json_0600(DEFAULT_ROTATION_PATH, state)

        if platform and record["session_id"] and record["state"] == "delivery_uncertain":
            try:
                delivered = platform.delivered(record["session_id"], request_id)
                if delivered is True:
                    save(state="delivered", reject_code=None)
                elif delivered is not False:
                    return _dispatch_error("DELIVERY_UNCERTAIN", sessionId=record["session_id"])
            except (OSError, ValueError, RuntimeError, TypeError):
                return _dispatch_error("DELIVERY_UNCERTAIN", sessionId=record["session_id"])
        if record["state"] == "delivered":
            if not record["rotation_recorded"] and not args.no_rotate:
                save()
            print(json.dumps(dict(delivered=True, candidate_key=record["candidate_key"],
                                  sessionId=record["session_id"], binding_mode=record["binding_mode"])))
            return 0
        if record["state"] == "killed":
            return _dispatch_error(record["reject_code"])
        if source:
            save()
        handoff = None
        if channel in routing.REGISTRY:
            settings = read_ao_action("settings.get", {}, 2)
            if isinstance(settings, dict) and type(settings.get("accountHandoff")) is bool:
                handoff = settings["accountHandoff"]
            source["accountHandoff"] = handoff
        if record["binding_mode"] == "strict":
            cap = platform.capability(provider) if platform else routing.capability(provider)
            error = dispatch.lock_error(cap, handoff) or selection_error
            if not error:
                current = account_buckets()
                member = _account_member(channel, account)
                version = dispatch.identity_version(member)
                if not version or not routing.current_member(member):
                    error = "ACCOUNT_MISSING"
                elif version != record["identity_version"]:
                    error = "ACCOUNT_MAPPING_CHANGED"
                else:
                    view = routing.quota(dict(chosen, bucket_key=f"{provider}::{account}"), provider, current)
                    skip = routing.skip_reason(view, routing.lookup(load_cooldowns(DEFAULT_COOLDOWN_PATH), chosen))
                    if skip and skip != "low_quota":
                        error = skip.upper()
                    elif view.get("identity_version") != version:
                        error = "ACCOUNT_MAPPING_CHANGED"
            if error:
                if not record["session_id"]:
                    save(state="rejected_pregate", reject_code=error)
            else:
                error = dispatch.deliver(platform, record, save, request_id, prompt_text, member["external_ref"])
                if not error:
                    print(json.dumps(dict(delivered=True, candidate_key=record["candidate_key"],
                                          sessionId=record["session_id"], binding_mode="strict", **source)))
                    return 0
            return _dispatch_error(error, targetAccountKey=account, binding_mode="strict",
                                   sessionId=record["session_id"], clientRequestId=key, actualAccountKey=None,
                                   sessionState=record["state"], cleanupSkippedReason=(
                                       "unconfirmed_or_existing" if record["session_id"] and record["state"] != "killed"
                                       else None), **source)
        if record["state"] != "pending_gate":
            return _dispatch_error("DELIVERY_UNCERTAIN")
        startup = None
        if channel in routing.REGISTRY and account != "default":
            view = account_buckets().get(f"{provider}::{account}", {})
            member = _account_member(channel, account)
            unpaired_default = (view.get("unpaired_default") and member
                                and member.get("is_default") is True)
            if not unpaired_default:
                startup = startup_target(channel, provider, account, record["identity_version"])
                if not startup:
                    return _dispatch_error("AUTO_STARTUP_ACCOUNT_UNVERIFIED")
        save(state="delivery_uncertain")
        rc = _spawn_auto(args, chosen, project_id, prompt_text, request_id, qmeta,
                         family_relaxed, model_relaxed, source, save=save if channel == "codebuddy-cli" else None,
                         startup=startup, version=record["identity_version"])
        if rc == 0 and record["state"] != "delivered":
            save(state="delivered")
        return rc


REPORT_TEMPLATE_MARKER = "【汇报格式约束（原生 ao report --done --note，≤800字，不加新命令）】"


CODEBUDDY_STATE = pathlib.Path.home() / ".ao/state"
CODEBUDDY_JOBS = CODEBUDDY_STATE / "codebuddy-jobs"


def codebuddy_prompt(prompt, parent, name, wt_name):
    # The native report template is a footer, added before channel selection.
    if REPORT_TEMPLATE_MARKER in prompt:
        prompt = prompt.partition(REPORT_TEMPLATE_MARKER)[0].removesuffix("**").removesuffix("\n\n---\n\n")
    marker = "【完工回报（codebuddy-cli 专用）】"
    if marker in prompt:
        return prompt
    prompt += f"\n\n{marker}\n本渠道无独立 worker 会话，严禁调用 `ao report`。"
    if parent:
        prompt += (
            f"完工提交后直接执行 `ao send --session {parent} --message \"...\"` 唤醒主控，"
            f"短消息限 ≤600 字且 ≤1800B，超长附完整报告绝对路径。用以下六字段填写消息，保留任务名 {name} 和工作树名 {wt_name}。\n"
            f"状态: <结果>\n基线: {wt_name} <分支与提交>\n实证: <命令、退出码和关键数字>\n"
            "未做/未验: <剩余事项或无>\n隐式决策/外溢: <影响或无>\n下一步: <交接要点>"
        )
    return prompt


def create_codebuddy_worktree(repo, wt_name, base):
    if pathlib.Path(wt_name).is_absolute() or ".." in pathlib.Path(wt_name).parts:
        raise ValueError("invalid worktree path")
    wt = repo / ".codebuddy/worktrees" / wt_name
    digest = hashlib.sha1(str(repo).encode()).hexdigest()[:12]
    with _file_lock(CODEBUDDY_STATE / "dispatch-locks" / f"cb-worktree-{digest}.lock"):
        if not base:
            origin = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD^{commit}"],
                                    cwd=repo, capture_output=True, text=True, check=False)
            base = origin.stdout.strip() if origin.returncode == 0 else "HEAD"
        subprocess.run(["git", "worktree", "add", "-b", f"worktree-{wt_name}", "--", str(wt), base],
                       cwd=repo, capture_output=True, check=True)
    return wt


def _inbound_reports(conv):
    for key in ("messages", "activities"):
        for item in (conv or {}).get(key) or []:
            if not isinstance(item, dict):
                continue
            ts = parse_iso_ts(item.get("createdAt"))
            if ts is None or ts <= 0:
                continue
            if key == "messages":
                if item.get("role") != "user":
                    continue
                text, sender = item.get("text"), item.get("senderSessionId")
            else:
                detail, summary = item.get("detail"), item.get("summary")
                if (item.get("activityKind") != "system" or not isinstance(detail, dict)
                        or detail.get("event") != "steer" or detail.get("origin") != "automation"
                        or not isinstance(summary, str) or "[via ao send]" not in summary):
                    continue
                text = " ".join(v for v in (summary, detail.get("text"), detail.get("providerInputText"))
                                if isinstance(v, str))
                sender = detail.get("senderSessionId")
            if isinstance(text, str) and "[watchdog]" not in text and "[codebuddy-watchdog]" not in text:
                yield ts, text, sender


def codebuddy_report_received(conv, job):
    tags = (job["wt_name"], job["display_name"])
    return any(ts > job["started_at"] and any(tag and tag in text for tag in tags)
               for ts, text, _ in _inbound_reports(conv))


def _truncate_ao_send_message(message: str, max_chars: int = 800, max_bytes: int = 2400) -> str:
    if len(message) <= max_chars and len(message.encode()) <= max_bytes:
        return message
    marker = "…[已截断]"
    if max_chars < len(marker) or max_bytes < len(marker.encode()):
        return marker[:max(0, max_chars)].encode()[:max(0, max_bytes)].decode(errors="ignore")
    prefix = message[:max_chars - len(marker)].encode()[:max_bytes - len(marker.encode())]
    return prefix.decode(errors="ignore") + marker


def codebuddy_exit_summary(job):
    head, error = "unknown", "无错误摘要"
    try:
        result = subprocess.run(["git", "log", "-1", "--format=%h %s"], cwd=job["wt_path"],
                                capture_output=True, timeout=5, check=False)
        head = result.stdout.decode(errors="replace").strip()[:160] or head
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        with open(job["log_path"], "rb") as stream:
            if stream.seek(max(0, os.fstat(stream.fileno()).st_size - 8192)):
                stream.readline()  # Discard a partial JSON event, which may contain task text.
            for line in reversed(stream.read().decode(errors="replace").splitlines()):
                if line.startswith("{"):
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    line = event.get("error")
                    if not line and (event.get("is_error") or event.get("type") == "error"):
                        line = event.get("result") or event.get("message")
                    if isinstance(line, dict):
                        line = line.get("message")
                    if not isinstance(line, str):
                        continue
                elif not re.search(r"error|fatal|fail|exception|错误|失败", line, re.IGNORECASE):
                    continue
                error = "敏感内容已省略" if re.search(
                    r"token|secret|password|cookie|authorization|api[_-]?key|bearer|sk-", line, re.IGNORECASE
                ) else line.strip()[:240]
                break
    except OSError:
        pass
    name = _truncate_ao_send_message(job["display_name"], 120, 360)
    wt = _truncate_ao_send_message(job["wt_name"], 120, 360)
    prefix = f"[codebuddy-watchdog] {name} ({wt}) exit_code={job['exit_code']} HEAD={head} 日志末尾="
    tail = f" log_path={job['log_path']}"
    anchors = prefix + tail
    error = _truncate_ao_send_message(error, 800 - len(anchors), 2400 - len(anchors.encode()))
    return _truncate_ao_send_message(prefix + error + tail)


def cmd_run_codebuddy_job(args):
    # EOF follows publication of the wrapper PID. Do not persist the prompt in the job ledger.
    cmd = json.load(sys.stdin)
    job = _read_json_dict(args.job_file)
    parent = job["parent_sid"]
    try:
        rc = subprocess.run(cmd, cwd=job["wt_path"], stdin=subprocess.DEVNULL, check=False).returncode
    except OSError as exc:
        print(f"CodeBuddy startup error: {exc}", file=sys.stderr, flush=True)
        rc = 127
    job.update(exit_code=rc, finished_at=time.time(), state="failed" if rc else "completed",
               notify_pending=bool(parent))
    _write_json_0600(args.job_file, job)
    if parent:
        try:
            conv = request_ao_json("GET", f"sessions/{urllib.parse.quote(parent, safe='')}/conversation", timeout=10)
            job["notified"] = not rc and codebuddy_report_received(conv, job)
        except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
            pass
        if not job["notified"]:
            job["notified"], _ = send_watchdog_alert(parent, codebuddy_exit_summary(job))
        job["notify_pending"] = not job["notified"]
        _write_json_0600(args.job_file, job)
    return rc


def _spawn_auto(args, chosen, project_id, prompt_text, client_req_id, qmeta, family_relaxed, model_relaxed,
                source, save=None, *, startup=None, version=None):
    source = {**source, **routing.public_binding(chosen)}
    ch = chosen.get("channel")
    harness = chosen.get("harness")
    model = chosen["model"]
    effort = chosen.get("effort")
    fast = bool(chosen.get("fast", False))
    parent_sid = resolve_parent_orchestrator(project_id, args.parent_session or os.environ.get("AO_SESSION_ID", ""))
    watchdog_enabled = (not getattr(args, "no_watchdog", False)) and ch in ("ao-kimi", "ao-codex", "ao-agy", "codebuddy-cli")

    def maybe_attach_watchdog(worker_sid: str | None) -> dict[str, Any]:
        if save:
            save(state="delivered", session_id=routing.label(worker_sid) if worker_sid else None)
        if not watchdog_enabled:
            return {"enabled": False, "reason": "disabled_or_unsupported_channel"}
        return ensure_global_watchdog_running(
            cold_start_minutes=args.cold_start_minutes,
            stall_minutes=args.stall_minutes,
            idle_grace_seconds=args.idle_grace_seconds,
        )

    if args.dry_run:
        if ch == "ao-kimi":
            session_settings: dict[str, Any] = {**KIMI_SESSION_SETTINGS, "kimiPermissionMode": KIMI_PERMISSION_MODE}
            if effort:
                session_settings["kimiThinking"] = str(effort)
        elif ch == "ao-codex" and fast:
            session_settings = {"mode": "chat", "approvalMode": "bypass-permissions", "fastMode": True}
        else:
            session_settings = {"approvalMode": "bypass-permissions"}
        print(json.dumps({
            "dry_run": True,
            **source,
            "role": args.role,
            "projectId": project_id,
            "channel": ch,
            "harness": harness or ("codebuddy-cli" if ch == "codebuddy-cli" else None),
            "model": model,
            "effort": effort,
            "fast": fast if ch == "ao-codex" else None,
            "family": chosen.get("family", ""),
            "quota": qmeta,
            "displayName": args.name,
            "parentSessionId": parent_sid or None,
            "watchdog": {
                "enabled": watchdog_enabled and bool(parent_sid),
                "parent": parent_sid or None,
                "coldStartMinutes": args.cold_start_minutes,
                "stallMinutes": args.stall_minutes,
                "idleGraceSeconds": args.idle_grace_seconds,
            },
            **session_settings,
        }, indent=2, ensure_ascii=False))
        return 0

    if ch == "codebuddy-cli":
        binary = chosen.get("binary", str(pathlib.Path("~/.local/bin/orchestrator-codebuddy").expanduser()))
        repo_path = str(pathlib.Path.cwd())
        try:
            pinfo = subprocess.run([AO_BIN, "project", "get", project_id, "--json"], capture_output=True, text=True)
            if pinfo.returncode == 0:
                rp = json.loads(pinfo.stdout).get("project", {}).get("path")
                if rp and pathlib.Path(rp).is_dir():
                    repo_path = rp
        except Exception:
            pass
        slug = "".join(c if c.isalnum() or c in "-_" else "-" for c in args.name).strip("-")[:32] or f"cb-{uuid.uuid4().hex[:6]}"
        wt_name = args.branch or f"cb-{slug}-{uuid.uuid4().hex[:4]}"
        repo = pathlib.Path(repo_path).resolve()
        try:
            wt_dir = create_codebuddy_worktree(repo, wt_name, args.base)
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            detail = exc.stderr.decode(errors="replace") if isinstance(exc, subprocess.CalledProcessError) else str(exc)
            return _dispatch_error("CODEBUDDY_WORKTREE_FAILED", detail=detail.strip()[:400],
                                   candidate_key=chosen["candidate_key"])
        log_path = CODEBUDDY_STATE / "codebuddy-logs" / f"{wt_name}.log"
        job_id = uuid.uuid4().hex
        job_file = CODEBUDDY_JOBS / f"{job_id}.json"
        cmd = [binary, "-p", "--permission-mode", "bypassPermissions", "--model", model,
               "--output-format", "stream-json"]
        if effort:
            cmd.extend(["--effort", str(effort)])
        cmd.append(codebuddy_prompt(prompt_text, parent_sid, args.name, wt_name))
        env = dict(os.environ, AO_PARENT_SESSION_ID=parent_sid)
        env.pop("AO_SESSION_ID", None)
        try:
            _ensure_private_dir(log_path.parent)
            with open(log_path, "wb") as log_f:
                os.fchmod(log_f.fileno(), 0o600)
                proc = subprocess.Popen(
                    [sys.executable, str(SCRIPT_REAL), "_run-codebuddy-job", "--job-file", str(job_file)],
                    cwd=str(wt_dir), env=env, stdin=subprocess.PIPE, stdout=log_f, stderr=subprocess.STDOUT,
                    start_new_session=True, close_fds=True, text=True, encoding="utf-8",
                )
            with proc.stdin as pipe:
                _write_json_0600(job_file, {
                    "job_id": job_id, "pid": proc.pid, "project_id": project_id, "parent_sid": parent_sid,
                    "model": model, "candidate_key": chosen["candidate_key"], "display_name": args.name,
                    "wt_name": wt_name, "wt_path": str(wt_dir), "repo_path": str(repo), "log_path": str(log_path),
                    "started_at": time.time(), "state": "running", "notified": False,
                    "watchdog_enabled": watchdog_enabled,
                })
                json.dump(cmd, pipe, ensure_ascii=False)
        except OSError:
            return _dispatch_error("CODEBUDDY_SPAWN_FAILED", candidate_key=chosen["candidate_key"])
        wd_info = maybe_attach_watchdog(None)
        print(json.dumps({
            **source,
            "role": args.role,
            "channel": ch,
            "harness": "codebuddy-cli",
            "model": model,
            "effort": effort,
            "family": chosen.get("family", ""),
            "quota": qmeta,
            "approvalMode": "bypassPermissions",
            "mode": "headless-detached",
            "pid": proc.pid,
            "jobId": job_id,
            "watchdog": wd_info,
            "worktreePath": str(wt_dir),
            "worktreeName": wt_name,
            "repoPath": repo_path,
            "logPath": str(log_path),
            "inspectHint": f"ps -p {proc.pid} && tail -n 50 {log_path}",
            "family_exclusion_relaxed": family_relaxed,
            "model_exclusion_relaxed": model_relaxed,
        }, indent=2, ensure_ascii=False))
        return 0

    if ch == "ao-kimi":
        payload: dict[str, Any] = {
            "projectId": project_id,
            "kind": "worker",
            "harness": "kimi",
            "model": model,
            **KIMI_SESSION_SETTINGS,
            "displayName": args.name,
            "clientRequestId": client_req_id,
        }
        if parent_sid:
            payload["parentSessionId"] = parent_sid
        if args.base:
            payload["baseBranch"] = args.base
        if args.branch:
            payload["branch"] = args.branch

        try:
            body = request_ao_json("POST", "sessions", payload, timeout=KIMI_CHAT_START_TIMEOUT)
        except urllib.error.HTTPError as e:
            print(json.dumps({"error": f"HTTP {e.code}", "detail": "AO request failed", "candidate_key": chosen["candidate_key"]}, ensure_ascii=False), file=sys.stderr)
            return 1
        except (OSError, ValueError) as e:
            print(json.dumps({"error": "AO request failed", "clientRequestId": dispatch.request_key(client_req_id)}, ensure_ascii=False), file=sys.stderr)
            return 1

        session_id = body.get("session", {}).get("id")
        if not session_id:
            print(json.dumps({"error": "AO 未返回会话 ID", "clientRequestId": dispatch.request_key(client_req_id)}, ensure_ascii=False), file=sys.stderr)
            return 1
        try:
            applied_thinking = send_kimi_task(session_id, client_req_id, parent_sid, prompt_text, effort=effort)
        except urllib.error.HTTPError as e:
            print(json.dumps({
                "error": f"HTTP {e.code}", "detail": "AO request failed", "sessionId": session_id,
                "clientRequestId": dispatch.request_key(client_req_id),
            }, ensure_ascii=False), file=sys.stderr)
            return 1
        except (OSError, ValueError, RuntimeError) as e:
            print(json.dumps({
                "error": "AO request failed", "sessionId": session_id, "clientRequestId": dispatch.request_key(client_req_id),
            }, ensure_ascii=False), file=sys.stderr)
            return 1

        wd_info = maybe_attach_watchdog(session_id)
        out = {
            **source,
            "role": args.role,
            "channel": ch,
            "harness": "kimi",
            "model": model,
            "effort": effort,
            "kimiThinking": applied_thinking,
            "family": chosen.get("family", ""),
            "quota": qmeta,
            **KIMI_SESSION_SETTINGS,
            "kimiPermissionMode": KIMI_PERMISSION_MODE,
            "initialTaskAccepted": True,
            "watchdog": wd_info,
            "family_exclusion_relaxed": family_relaxed,
            "model_exclusion_relaxed": model_relaxed,
            "response": {"session": {"id": fp.redact_error(str(body.get("session", {}).get("id", "")))}},
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if startup or (ch == "ao-codex" and fast):
        harness = POOL_HARNESSES[ch]
        payload = dict(projectId=project_id, kind="worker", harness=harness, model=model, mode="chat",
                       approvalMode="bypass-permissions", displayName=args.name, clientRequestId=client_req_id)
        if startup:
            payload["accountId"] = startup
        if effort and ch == "ao-codex":
            payload["effort"] = str(effort)
        if parent_sid:
            payload["parentSessionId"] = parent_sid
        if args.base:
            payload["baseBranch"] = args.base
        if args.branch:
            payload["branch"] = args.branch

        fresh = sending = False
        sid = None
        try:
            body = request_ao_json("POST", "sessions", payload, timeout=CODEX_CHAT_START_TIMEOUT)
            sid = body["session"]["id"]
            if not isinstance(sid, str) or not sid:
                raise ValueError("missing session")
            path = f"sessions/{urllib.parse.quote(sid, safe='')}/conversation"
            fresh = body.get("created") is True and not body.get("duplicate")

            def verify():
                if startup:
                    target = startup_target(ch, quota_provider_for_entry(chosen), chosen["resolved_account"], version)
                    if target != startup or session_owner(harness, sid, 3) != startup or not conversation_empty(path):
                        raise ValueError("unverified startup")

            settings = prepare_codex_fast(sid, effort, verify) if fast and ch == "ao-codex" else {}
            verify()
            sending = True
            result = request_ao_json("POST", f"{path}/steer-or-send", dict(
                text=prompt_text, clientMessageId=client_req_id, senderSessionId=parent_sid))
            if result.get("outcome") != "sent" and result.get("duplicate") is not True:
                raise RuntimeError("delivery uncertain")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, http.client.HTTPException):
            if startup and fresh and not sending:
                with contextlib.suppress(OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
                    if conversation_empty(path):
                        subprocess.run([AO_BIN, "session", "kill", sid], capture_output=True, timeout=5)
            code = "DELIVERY_UNCERTAIN" if sending else "AUTO_STARTUP_ACCOUNT_UNVERIFIED" if startup else "AO_SPAWN_FAILED"
            return _dispatch_error(code, clientRequestId=dispatch.request_key(client_req_id))

        print(json.dumps(dict(**source, role=args.role, channel=ch, harness=harness, model=model, effort=effort,
                              fastMode=bool(settings), family=chosen.get("family", ""), quota=qmeta,
                              mode="chat", approvalMode="bypass-permissions", turnSettings=settings,
                              initialTaskAccepted=True, respects_native_handoff=True,
                              watchdog=maybe_attach_watchdog(sid), family_exclusion_relaxed=family_relaxed,
                              model_exclusion_relaxed=model_relaxed,
                              response={"session": {"id": fp.redact_error(sid)}}), indent=2, ensure_ascii=False))
        return 0

    if ch in ("ao-agy", "ao-codex"):
        cmd = [
            AO_BIN, "spawn",
            "--project", project_id,
            "--kind", "worker",
            "--harness", str(harness),
            "--model", model,
            "--mode", "chat",
            "--name", args.name,
            "--prompt", prompt_text,
        ]
        if ch == "ao-codex" and effort:
            cmd.extend(["--effort", str(effort)])
        if args.base:
            cmd.extend(["--base", args.base])
        if args.branch:
            cmd.extend(["--branch", args.branch])
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(json.dumps({
                "error": "AO_SPAWN_FAILED",
                "returncode": proc.returncode,
                "candidate_key": chosen["candidate_key"],
            }, ensure_ascii=False), file=sys.stderr)
            return proc.returncode
        spawned_sid = extract_spawned_session_id(proc.stdout.strip(), project_id, args.name)
        wd_info = maybe_attach_watchdog(spawned_sid)
        print(json.dumps({
            **source,
            "role": args.role,
            "channel": ch,
            "harness": harness,
            "model": model,
            "effort": effort,
            "family": chosen.get("family", ""),
            "quota": qmeta,
            "sessionId": spawned_sid or None,
            "watchdog": wd_info,
            "family_exclusion_relaxed": family_relaxed,
            "model_exclusion_relaxed": model_relaxed,
        }, indent=2, ensure_ascii=False))
        return 0

    print(json.dumps({"error": f"UNSUPPORTED_CHANNEL: {ch}", "candidate_key": chosen["candidate_key"]}, ensure_ascii=False), file=sys.stderr)
    return 1


def parse_iso_ts(value: str | None) -> float | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def write_json_atomic(path: pathlib.Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def resolve_parent_orchestrator(project_id: str, explicit_parent: str) -> str:
    if explicit_parent:
        return explicit_parent
    if not project_id:
        return ""
    try:
        q = urllib.parse.urlencode({"project": project_id, "orchestratorOnly": "true", "active": "true"})
        data = request_ao_json("GET", f"sessions?{q}", timeout=10)
        sessions = data.get("sessions", []) if isinstance(data, dict) else []
        for s in sessions:
            if isinstance(s, dict) and s.get("id") and not s.get("isTerminated"):
                return str(s["id"])
    except Exception:
        pass
    return ""


def extract_spawned_session_id(stdout: str, project_id: str, display_name: str) -> str:
    if stdout:
        try:
            parsed = json.loads(stdout)
            sid = parsed.get("session", {}).get("id") or parsed.get("id")
            if isinstance(sid, str) and sid:
                return sid
        except Exception:
            pass
        m = re.search(r"\b([a-z0-9][a-z0-9-]*-\d+)\b", stdout)
        if m:
            return m.group(1)
    try:
        q = urllib.parse.urlencode({"project": project_id, "kind": "worker", "limit": "10"})
        data = request_ao_json("GET", f"sessions?{q}", timeout=10)
        for s in (data.get("sessions", []) if isinstance(data, dict) else []):
            if isinstance(s, dict) and s.get("displayName") == display_name and s.get("id"):
                return str(s["id"])
    except Exception:
        pass
    return ""


def parent_has_worker_report(parent_conv: dict[str, Any], worker_id: str, since_ts: float,
                             *, before_ts: float | None = None) -> bool:
    for ts, text, sender in _inbound_reports(parent_conv):
        if ts < since_ts or (before_ts is not None and ts >= before_ts):
            continue
        if sender == worker_id or f"[from {worker_id}]" in text:
            return True
        if "<ao-worker-reports>" in text and re.search(rf"(?<![\w-]){re.escape(worker_id)}(?![\w-])", text):
            return True
    return False


def _current_turn_start(conv, fallback):
    turns = (conv or {}).get("turns") or []
    if turns and isinstance(turns[-1], dict):
        return parse_iso_ts(turns[-1].get("startedAt")) or fallback
    return fallback


def _is_post_done_human_followup(w_conv, parent_conv, worker_id, parent_id, proj_id):
    turns = (w_conv or {}).get("turns") or []
    start = _current_turn_start(w_conv, None)
    if len(turns) < 2 or not start or extract_failed_turn(w_conv, start):
        return False
    turn = turns[-1]
    if turn.get("hasHumanPrompt") is not True or turn.get("hasEventPrompt"):
        return False
    found = False
    for msg in w_conv.get("messages") or []:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        if msg.get("turnId"):
            if msg["turnId"] != turn.get("id"):
                continue
        elif (parse_iso_ts(msg.get("createdAt")) or 0) < start:
            continue
        if (msg.get("origin") in ("automation", "daemon", "provider")
                or msg.get("senderSessionId") == parent_id or "[via ao send]" in str(msg.get("text"))):
            return False
        found = True
    if not found:
        return False
    if parent_has_worker_report(parent_conv, worker_id, 0, before_ts=start):
        return True
    query = urllib.parse.urlencode({"projectId": proj_id, "sessionId": worker_id})
    try:
        data = request_ao_json("GET", "reports?" + query, timeout=10)
        reports = data.get("reports") if isinstance(data, dict) else data
        return any(isinstance(r, dict) and r.get("state") == "done"
                   and 0 < (parse_iso_ts(r.get("createdAt")) or 0) < start for r in reports or [])
    except Exception:
        return False


def extract_worker_last_message_snippet(worker_conv: dict[str, Any] | None, max_chars: int = 320) -> str:
    if not isinstance(worker_conv, dict):
        return "(未能读取子会话输出)"
    msgs = worker_conv.get("messages") or []
    for msg in reversed(msgs):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        raw = str(msg.get("text") or "").strip()
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        joined = " / ".join(lines[-6:]) if lines else raw
        if len(joined) > max_chars:
            joined = "…" + joined[-max_chars:]
        return joined
    acts = worker_conv.get("activities") or []
    for act in reversed(acts):
        if not isinstance(act, dict) or act.get("activityKind") == "system":
            continue
        summary = str(act.get("summary") or "").strip()
        if summary:
            return summary[:max_chars]
    return "(子会话尚无可见文字输出)"


def extract_session_turn_ts(sess: dict[str, Any], fallback: float) -> float:
    return (
        parse_iso_ts(sess.get("lastInteractionAt"))
        or parse_iso_ts(sess.get("lastUserMessageAt"))
        or parse_iso_ts(sess.get("createdAt"))
        or fallback
    )


def extract_session_last_event_ts(sess: dict[str, Any], fallback: float) -> float:
    act = sess.get("activity") if isinstance(sess.get("activity"), dict) else {}
    return (
        parse_iso_ts(sess.get("lastEventAt"))
        or parse_iso_ts(act.get("lastActivityAt"))
        or fallback
    )


RATE_LIMIT_ERROR_KEYWORDS = (
    "provider.rate_limit",
    "rate_limit",
    "rate limit",
    "429",
    "用量上限",
    "token plan",
    "quota",
    "insufficient",
    "limit exceeded",
    "usage limit",
    "(2056)",
)


def extract_failed_turn(
    worker_conv: dict[str, Any] | None, since_ts: float
) -> dict[str, Any] | None:
    if not isinstance(worker_conv, dict):
        return None
    turns = worker_conv.get("turns") or []
    if not turns or not isinstance(turns[-1], dict):
        return None
    last = turns[-1]
    state = str(last.get("state") or "").strip().lower()
    if state not in ("failed", "error", "errored", "aborted"):
        return None
    t_ts = (
        parse_iso_ts(last.get("completedAt"))
        or parse_iso_ts(last.get("requestedAt"))
        or parse_iso_ts(last.get("startedAt"))
    )
    if t_ts is not None and t_ts < since_ts:
        return None
    err = str(last.get("errorMessage") or last.get("error") or "").strip()
    err_low = err.lower()
    is_rate_limit = any(kw in err_low for kw in RATE_LIMIT_ERROR_KEYWORDS)
    return {
        "turn_id": str(last.get("id") or ""),
        "state": state,
        "error": err[:360],
        "is_rate_limit": is_rate_limit,
        "completed_ts": t_ts,
    }


def classify_budget_breach(
    metrics: dict[str, Any],
    l1: dict[str, Any],
    l2: dict[str, Any],
) -> tuple[str | None, list[str]]:
    def _hits(lim: dict[str, Any]) -> list[str]:
        out: list[str] = []
        if "turns" in lim and int(metrics.get("turns", 0) or 0) >= int(lim["turns"]):
            out.append(f"turns={int(metrics['turns'])}(>={int(lim['turns'])})")
        if "calls" in lim and int(metrics.get("calls", 0) or 0) >= int(lim["calls"]):
            out.append(f"calls={int(metrics['calls'])}(>={int(lim['calls'])})")
        if "input_tokens" in lim and int(metrics.get("input_tokens", 0) or 0) >= int(lim["input_tokens"]):
            in_m = float(metrics["input_tokens"]) / 1e6
            lim_m = float(lim["input_tokens"]) / 1e6
            out.append(f"input={in_m:.0f}M(>={lim_m:.0f}M)")
        if "usd" in lim and float(metrics.get("usd", 0.0) or 0.0) >= float(lim["usd"]):
            out.append(f"usd=${float(metrics['usd']):.2f}(>=${float(lim['usd']):g})")
        return out

    h2 = _hits(l2)
    if h2:
        return "L2", h2
    h1 = _hits(l1)
    if h1:
        return "L1", h1
    return None, []


def query_active_budget_metrics(
    worker_ids: list[str],
    project_ids: list[str],
    db_path: pathlib.Path = AO_DB_PATH,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    worker_metrics: dict[str, dict[str, Any]] = {}
    project_metrics: dict[str, dict[str, Any]] = {}
    if not db_path.is_file() or (not worker_ids and not project_ids):
        return worker_metrics, project_metrics
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    try:
        cur = con.cursor()
        if worker_ids:
            ph = ",".join("?" for _ in worker_ids)
            q_w = f"""
                SELECT s.id,
                       COUNT(e.id) AS calls,
                       COALESCE(SUM(e.input_tokens), 0) AS in_tok,
                       COALESCE(SUM(e.estimated_cost_nanos), 0) / 1e9 AS usd,
                       (SELECT COUNT(*) FROM conversation_turns ct WHERE ct.handled_by_session_id = s.id) AS turns
                FROM sessions s
                LEFT JOIN usage_bindings ub ON ub.session_id = s.id
                LEFT JOIN model_usage_events e ON e.binding_id = ub.id
                WHERE s.id IN ({ph})
                GROUP BY s.id
            """
            for wid, calls, in_tok, usd, turns in cur.execute(q_w, worker_ids):
                worker_metrics[str(wid)] = {
                    "calls": int(calls or 0),
                    "input_tokens": int(in_tok or 0),
                    "usd": round(float(usd or 0.0), 2),
                    "turns": int(turns or 0),
                }
        if project_ids:
            ph_p = ",".join("?" for _ in project_ids)
            q_p = f"""
                SELECT s.project_id,
                       COUNT(e.id) AS calls,
                       COALESCE(SUM(e.input_tokens), 0) AS in_tok,
                       COALESCE(SUM(e.estimated_cost_nanos), 0) / 1e9 AS usd
                FROM sessions s
                JOIN usage_bindings ub ON ub.session_id = s.id
                JOIN model_usage_events e ON e.binding_id = ub.id
                WHERE s.project_id IN ({ph_p})
                  AND e.created_at >= datetime('now', '-24 hours')
                GROUP BY s.project_id
            """
            for pid, calls, in_tok, usd in cur.execute(q_p, project_ids):
                project_metrics[str(pid)] = {
                    "calls": int(calls or 0),
                    "input_tokens": int(in_tok or 0),
                    "usd": round(float(usd or 0.0), 2),
                }
    finally:
        con.close()
    return worker_metrics, project_metrics


def is_waiting_input_session(
    sess: dict[str, Any], worker_conv: dict[str, Any] | None = None
) -> tuple[bool, str]:
    status = str(sess.get("status") or "").strip().lower()
    if status in WAITING_INPUT_STATUSES:
        return True, f"status={status}"
    display = str(sess.get("displayStatus") or "").strip()
    display_low = display.lower()
    if display_low == "awaiting review":
        return False, ""
    for kw in WAITING_DISPLAY_KEYWORDS:
        if kw in display_low:
            return True, f"displayStatus={display}"
    if isinstance(worker_conv, dict):
        ts = worker_conv.get("threadState")
        if isinstance(ts, dict):
            tst = str(ts.get("status") or "").strip().lower()
            if tst in WAITING_INPUT_STATUSES or ts.get("waitingForInput"):
                return True, f"threadState={tst or 'waitingForInput'}"
        for key in ("pendingApprovals", "pendingQuestions", "pendingRequests", "interruptions"):
            val = worker_conv.get(key)
            if isinstance(val, list) and len(val) > 0:
                return True, f"{key}({len(val)})"
            if isinstance(val, dict) and len(val) > 0:
                return True, key
        acts = worker_conv.get("activities") or []
        for act in acts[-3:]:
            if not isinstance(act, dict):
                continue
            ast = str(act.get("status") or "").strip().lower()
            aname = str(act.get("toolName") or act.get("name") or act.get("summary") or "")
            if ast in ("pending", "blocked", "waiting", "waiting_approval") and (
                "askuser" in aname.lower() or "permission" in aname.lower() or "approval" in aname.lower()
            ):
                return True, f"activity={aname[:60]}"
    return False, ""


def global_watchdog_status() -> dict[str, Any]:
    rec: dict[str, Any] = {}
    if GLOBAL_WATCHDOG_STATE_PATH.is_file():
        try:
            rec = json.loads(GLOBAL_WATCHDOG_STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            rec = {}
    pid = int(rec.get("pid", 0) or 0)
    alive = pid_alive(pid)
    launchd_loaded = False
    if platform.system() == "Darwin":
        try:
            chk = subprocess.run(["launchctl", "list", LAUNCHD_LABEL], capture_output=True, text=True, timeout=5)
            launchd_loaded = chk.returncode == 0
        except Exception:
            launchd_loaded = False
    return {
        "mode": "global-daemon",
        "running": alive,
        "pid": pid if alive else None,
        "launchdInstalled": LAUNCHD_PLIST_PATH.is_file(),
        "launchdLoaded": launchd_loaded,
        "stateFile": str(GLOBAL_WATCHDOG_STATE_PATH),
        "logFile": str(GLOBAL_WATCHDOG_LOG_PATH),
        "startedAt": rec.get("startedAt"),
        "lastCheckAt": rec.get("lastCheckAt"),
        "activeProjects": rec.get("activeProjects", []),
        "workingWorkers": rec.get("workingWorkers", []),
        "trackedCount": rec.get("trackedCount", 0),
        "alertedTotal": rec.get("alertedTotal", 0),
    }


def ensure_global_watchdog_running(
    *,
    cold_start_minutes: float = WATCHDOG_DEFAULT_COLD_START_MIN,
    stall_minutes: float = WATCHDOG_DEFAULT_STALL_MIN,
    idle_grace_seconds: float = WATCHDOG_DEFAULT_IDLE_GRACE_SEC,
    waiting_grace_seconds: float = WATCHDOG_DEFAULT_WAITING_GRACE_SEC,
    poll_seconds: float = WATCHDOG_GLOBAL_POLL_SEC,
) -> dict[str, Any]:
    st = global_watchdog_status()
    if st["running"]:
        return {"enabled": True, "mode": "global-daemon", "alreadyRunning": True, "pid": st["pid"], "logFile": st["logFile"]}

    DEFAULT_WATCHDOG_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(SCRIPT_REAL),
        "_watch-global",
        "--cold-start-minutes", str(cold_start_minutes),
        "--stall-minutes", str(stall_minutes),
        "--idle-grace-seconds", str(idle_grace_seconds),
        "--waiting-grace-seconds", str(waiting_grace_seconds),
        "--poll-seconds", str(poll_seconds),
    ]
    with open(GLOBAL_WATCHDOG_LOG_PATH, "a", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
            start_new_session=True,
            close_fds=True,
        )
    return {
        "enabled": True,
        "mode": "global-daemon",
        "alreadyRunning": False,
        "pid": proc.pid,
        "stateFile": str(GLOBAL_WATCHDOG_STATE_PATH),
        "logFile": str(GLOBAL_WATCHDOG_LOG_PATH),
    }


def install_watchdog_launchd() -> dict[str, Any]:
    if platform.system() != "Darwin":
        return {"ok": False, "error": "launchd is only supported on macOS"}
    DEFAULT_WATCHDOG_DIR.mkdir(parents=True, exist_ok=True)
    LAUNCHD_PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    path_env = f"{pathlib.Path.home() / '.local/bin'}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    plist_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>{SCRIPT_REAL}</string>
    <string>_watch-global</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{path_env}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>{GLOBAL_WATCHDOG_LOG_PATH}</string>
  <key>StandardErrorPath</key>
  <string>{GLOBAL_WATCHDOG_LOG_PATH}</string>
</dict>
</plist>
"""
    st = global_watchdog_status()
    if (
        LAUNCHD_PLIST_PATH.is_file()
        and st.get("launchdLoaded")
        and st.get("running")
        and LAUNCHD_PLIST_PATH.read_text(encoding="utf-8", errors="ignore") == plist_xml
    ):
        return {
            "ok": True,
            "alreadyInstalled": True,
            "label": LAUNCHD_LABEL,
            "plist": str(LAUNCHD_PLIST_PATH),
            "status": st,
        }
    # Stop any manually spawned daemon before launchd takes over
    if st.get("running") and st.get("pid"):
        try:
            os.kill(int(st["pid"]), signal.SIGTERM)
            time.sleep(0.5)
        except Exception:
            pass
    LAUNCHD_PLIST_PATH.write_text(plist_xml, encoding="utf-8")
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"], capture_output=True, text=True)
    proc = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(LAUNCHD_PLIST_PATH)], capture_output=True, text=True)
    if proc.returncode != 0:
        return {"ok": False, "plist": str(LAUNCHD_PLIST_PATH), "stderr": (proc.stderr or proc.stdout).strip()}
    time.sleep(0.8)
    return {"ok": True, "alreadyInstalled": False, "label": LAUNCHD_LABEL, "plist": str(LAUNCHD_PLIST_PATH), "status": global_watchdog_status()}


def uninstall_watchdog_launchd() -> dict[str, Any]:
    if platform.system() != "Darwin":
        return {"ok": False, "error": "launchd is only supported on macOS"}
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"], capture_output=True, text=True)
    if LAUNCHD_PLIST_PATH.is_file():
        LAUNCHD_PLIST_PATH.unlink()
    return {"ok": True, "label": LAUNCHD_LABEL, "removed": True}


def notify_macos(title: str, message: str) -> tuple[bool, str]:
    if platform.system() != "Darwin":
        return False, "non_darwin"
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:120]
    safe_msg = message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:260]
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5, check=False)
        if proc.returncode == 0:
            return True, "ok"
        return False, (proc.stderr or proc.stdout).strip()
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return False, str(e)


def watch_codebuddy_jobs(now, cold_start_sec, stall_sec, alerted, log):
    for path, job in codebuddy_jobs():
        parent = job.get("parent_sid")
        if not parent:
            continue
        try:
            if job.get("notify_pending"):
                if pid_alive(job.get("pid")) or not (_read_json_dict(path) or {}).get("notify_pending"):
                    continue
                ok, _ = send_watchdog_alert(parent, codebuddy_exit_summary(job))
                if ok:
                    job.update(notified=True, notify_pending=False)
                    _write_json_0600(path, job)
                log(f"retry codebuddy_exit job={path.stem} ok={ok}")
                continue
            if not job.get("watchdog_enabled", True):
                continue
            pid = job["pid"]
            if not pid_alive(pid):
                # The wrapper may have published its final state between our scan and kill(0).
                if (_read_json_dict(path) or {}).get("state") != "running":
                    continue
                kind = "dead"
            else:
                try:
                    stat_info = pathlib.Path(job["log_path"]).stat()
                except FileNotFoundError:
                    stat_info = None
                if not stat_info or not stat_info.st_size:
                    if now - job["started_at"] < cold_start_sec:
                        continue
                    kind = "cold_start"
                elif now - max(job["started_at"], stat_info.st_mtime) >= stall_sec:
                    kind = "stall"
                else:
                    continue
            key = f"codebuddy:{path.stem}:{kind}"
            if key in alerted:
                continue
            msg = (f"[codebuddy-watchdog] {kind} {job['wt_name']} pid={pid} "
                   f"log_path={job['log_path']}，请核查任务进度。")
            ok, _ = send_watchdog_alert(parent, msg)
            log(f"alert codebuddy_{kind} job={path.stem} parent={parent} ok={ok}")
            if ok:
                if kind == "dead":
                    job.update(state="dead_alerted", notified=True, finished_at=now)
                    _write_json_0600(path, job)
                alerted[key] = now
        except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
            log(f"warn: codebuddy job={path.stem} {type(exc).__name__}")


def watch_orchestrator_queue(sessions, get_parent_conv, now, working_since, alerted, log):
    working = {}
    for s in sessions:
        if (not isinstance(s, dict) or s.get("kind") != "orchestrator" or s.get("isTerminated")
                or s.get("status") != "working" or not s.get("id")):
            continue
        sid = s["id"]
        # Queue arrivals refresh lastInteractionAt, so seed the cache from the running turn.
        cached_start = working_since.get(sid)
        if cached_start is not None and now - cached_start < 1200:
            working[sid] = cached_start
            continue
        conv = get_parent_conv(sid)
        if not isinstance(conv, dict) or not isinstance(conv.get("turns"), list):
            continue
        turns = [turn for turn in conv["turns"] if isinstance(turn, dict)]
        for i, turn in enumerate(turns):
            if turn.get("state") != "running":
                continue
            start = parse_iso_ts(turn.get("startedAt"))
            if start is None:
                continue
            working[sid] = start
            if now - start < 1200:
                continue
            key = f"orch_turn_hung_queued:{sid}:{turn.get('id') or start}"
            if key in alerted:
                continue
            for queued in turns[i + 1:]:
                if queued.get("state") != "queued":
                    continue
                since = (parse_iso_ts(queued.get("requestedAt")) or parse_iso_ts(queued.get("queuedAt"))
                         or parse_iso_ts(queued.get("createdAt")))
                if since and start <= since <= now - 300:
                    msg = (f"{sid} 本轮已运行 {int((now-start)/60)} 分钟，消息已排队 {int((now-since)/60)} 分钟。"
                           "可能有未结束的交互命令阻塞了子代理回报队列。")
                    ok, _ = notify_macos("AO 主控回报积压", msg)
                    log(f"alert {key} notify_ok={ok} {msg}")
                    alerted[key] = now
                    break
    working_since.clear()
    working_since.update(working)


def cmd__watch_global(args: argparse.Namespace) -> int:
    DEFAULT_WATCHDOG_DIR.mkdir(parents=True, exist_ok=True)
    lock_f = open(GLOBAL_WATCHDOG_LOCK_PATH, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_f.close()
        return 0

    daemon_start_ts = time.time()
    stop_requested = False

    def handle_sig(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    def log(msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts}] global-watchdog pid={os.getpid()} {msg}", flush=True)

    # Restore persisted alert dedup history (pruned to 7 days) so restarts never spam duplicates
    alerted: dict[str, float] = {}
    if GLOBAL_WATCHDOG_STATE_PATH.is_file():
        try:
            old = json.loads(GLOBAL_WATCHDOG_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(old.get("alerted"), dict):
                cutoff = daemon_start_ts - 7 * 86400.0
                alerted = {str(k): float(v) for k, v in old["alerted"].items() if float(v) >= cutoff}
        except Exception:
            alerted = {}

    orch_working_since: dict[str, float] = {}
    tracked: dict[str, dict[str, Any]] = {}
    poll_sec = max(5.0, float(args.poll_seconds))
    idle_grace = max(10.0, float(args.idle_grace_seconds))
    waiting_grace = max(5.0, float(args.waiting_grace_seconds))
    cold_start_sec = max(60.0, float(args.cold_start_minutes) * 60.0)
    stall_sec = max(120.0, float(args.stall_minutes) * 60.0)
    last_ao_err_ts = 0.0
    last_budget_check_ts = 0.0

    log(
        f"started poll={poll_sec:g}s waiting_grace={waiting_grace:g}s "
        f"idle_grace={idle_grace:g}s cold_start={args.cold_start_minutes:g}m stall={args.stall_minutes:g}m"
    )

    try:
        while not stop_requested:
            now = time.time()
            active_projects: list[str] = []
            working_workers: list[str] = []

            watch_codebuddy_jobs(now, cold_start_sec, stall_sec, alerted, log)
            try:
                data = request_ao_json("GET", "sessions?active=true&limit=200", timeout=10)
                sessions = data.get("sessions", []) if isinstance(data, dict) else []
            except Exception as e:
                if now - last_ao_err_ts >= 60.0:
                    log(f"warn: AO unreachable ({e}); retrying every {poll_sec:g}s")
                    last_ao_err_ts = now
                sessions = None

            if sessions is not None:
                orchs_by_proj: dict[str, str] = {}
                workers: list[dict[str, Any]] = []
                live_worker_ids: set[str] = set()
                for s in sessions:
                    if not isinstance(s, dict) or s.get("isTerminated"):
                        continue
                    sid = str(s.get("id") or "")
                    if not sid:
                        continue
                    if s.get("kind") == "orchestrator":
                        pid_proj = str(s.get("projectId") or "")
                        if pid_proj:
                            orchs_by_proj[pid_proj] = sid
                    elif s.get("kind") == "worker":
                        workers.append(s)
                        live_worker_ids.add(sid)

                active_projects = sorted(orchs_by_proj.keys())
                parent_conv_cache: dict[str, dict[str, Any] | None] = {}

                def get_parent_conv(parent_id: str) -> dict[str, Any] | None:
                    if parent_id not in parent_conv_cache:
                        try:
                            parent_conv_cache[parent_id] = request_ao_json(
                                "GET", f"sessions/{urllib.parse.quote(parent_id, safe='')}/conversation", timeout=10
                            )
                        except Exception:
                            parent_conv_cache[parent_id] = None
                    return parent_conv_cache[parent_id]

                watch_orchestrator_queue(sessions, get_parent_conv, now, orch_working_since, alerted, log)
                for w in workers:
                    wid = str(w["id"])
                    proj_id = str(w.get("projectId") or "")
                    parent_id = str(w.get("parentSessionId") or orchs_by_proj.get(proj_id) or "")
                    if not parent_id or parent_id == wid:
                        continue

                    status = str(w.get("status") or "").strip().lower()
                    display = str(w.get("displayStatus") or "").strip()
                    dname = str(w.get("displayName") or wid)
                    turn_ts = extract_session_turn_ts(w, now)
                    last_evt_ts = extract_session_last_event_ts(w, turn_ts)
                    is_waiting, wait_reason = is_waiting_input_session(w)
                    is_stopped = status in STOPPED_SESSION_STATUSES

                    entry = tracked.get(wid)
                    if entry is None:
                        # Baseline seed: do NOT alert about old already-idle sessions from before daemon startup
                        historical_idle = (
                            is_stopped
                            and (not is_waiting)
                            and (turn_ts < daemon_start_ts - 5.0)
                            and (now - max(last_evt_ts, turn_ts) >= idle_grace)
                        )
                        entry = {
                            "parent": parent_id,
                            "project": proj_id,
                            "turn_ts": turn_ts,
                            "last_active_ts": max(last_evt_ts, turn_ts),
                            "seen_working": (not historical_idle) and (not is_stopped or turn_ts >= daemon_start_ts - 5.0),
                            "stopped_since": None if not is_stopped else (None if historical_idle else now),
                            "waiting_since": now if is_waiting else None,
                            "last_conv_peek": 0.0,
                            "checked_failed_sig": None,
                        }
                        tracked[wid] = entry
                    else:
                        entry["parent"] = parent_id
                        # Detect a new turn (e.g. parent sent follow-up message to an idle worker)
                        if turn_ts > entry["turn_ts"] + 2.0:
                            entry["turn_ts"] = turn_ts
                            entry["last_active_ts"] = max(last_evt_ts, turn_ts)
                            entry["seen_working"] = True
                            entry["stopped_since"] = None
                            entry["waiting_since"] = None
                            entry["last_conv_peek"] = 0.0
                            entry["checked_failed_sig"] = None
                        else:
                            if last_evt_ts > entry["last_active_ts"]:
                                entry["last_active_ts"] = last_evt_ts

                    if status == "working" and not is_waiting:
                        working_workers.append(wid)
                        entry["seen_working"] = True
                        entry["stopped_since"] = None
                        entry["waiting_since"] = None
                        entry["checked_failed_sig"] = None

                        # Periodic conversation peek when working has been quiet >= 45s (catches hidden approval/AskUserQuestion)
                        w_conv = None
                        if now - entry["last_active_ts"] >= 45.0 and now - entry["last_conv_peek"] >= 45.0:
                            entry["last_conv_peek"] = now
                            try:
                                w_conv = request_ao_json(
                                    "GET", f"sessions/{urllib.parse.quote(wid, safe='')}/conversation", timeout=10
                                )
                                asst_n, act_n, conv_ts = worker_progress_stats(w_conv)
                                if conv_ts is not None and conv_ts > entry["last_active_ts"]:
                                    entry["last_active_ts"] = conv_ts
                                is_waiting, wait_reason = is_waiting_input_session(w, w_conv)
                            except Exception:
                                w_conv = None

                        if not is_waiting:
                            # Cold-start or stall checks
                            age_turn = now - entry["turn_ts"]
                            silent_for = now - entry["last_active_ts"]
                            if age_turn >= cold_start_sec and f"{wid}:{int(entry['turn_ts'])}:cold_start" not in alerted:
                                try:
                                    w_conv = w_conv or request_ao_json(
                                        "GET", f"sessions/{urllib.parse.quote(wid, safe='')}/conversation", timeout=10
                                    )
                                    asst_n, act_n, _ = worker_progress_stats(w_conv)
                                    if asst_n == 0 and act_n == 0:
                                        p_conv = get_parent_conv(parent_id)
                                        if not (p_conv and parent_has_worker_report(p_conv, wid, entry["turn_ts"])):
                                            msg = (
                                                f"[watchdog] 子会话 {wid}（{dname}）启动已满 {args.cold_start_minutes:g} 分钟但尚无任何输出/活动，"
                                                f"疑似 0-turn 冷启动卡死（Watchdog 保持只读未打断）。\n"
                                                f"请立即核查；若确认卡死，请执行 `ao session kill {wid}` 归档关闭该异常会话，再重新 `ao-pool spawn` 接力。"
                                            )
                                            ok, detail = send_watchdog_alert(parent_id, msg)
                                            log(f"alert cold_start worker={wid} parent={parent_id} ok={ok} {detail[:80]}")
                                            alerted[f"{wid}:{int(entry['turn_ts'])}:cold_start"] = now
                                except Exception:
                                    pass
                            elif silent_for >= stall_sec and f"{wid}:{int(entry['turn_ts'])}:stall" not in alerted:
                                p_conv = get_parent_conv(parent_id)
                                if not (p_conv and parent_has_worker_report(p_conv, wid, entry["turn_ts"])):
                                    msg = (
                                        f"[watchdog] 子会话 {wid}（{dname}）仍显示 working，但已连续 {int(silent_for // 60)} 分钟无新事件推进（Watchdog 保持只读未打断）。\n"
                                        f"请巡检确认是在长算还是僵死：若确认僵死，请执行 `ao session kill {wid}` 关闭该会话后再重派。"
                                    )
                                    ok, detail = send_watchdog_alert(parent_id, msg)
                                    log(f"alert stall worker={wid} parent={parent_id} ok={ok} {detail[:80]}")
                                    alerted[f"{wid}:{int(entry['turn_ts'])}:stall"] = now

                    if is_waiting:
                        if entry["waiting_since"] is None:
                            entry["waiting_since"] = now
                        wait_elapsed = now - entry["waiting_since"]
                        key = f"{wid}:{int(entry['turn_ts'])}:waiting_input"
                        if wait_elapsed >= waiting_grace and key not in alerted:
                            p_conv = get_parent_conv(parent_id)
                            if p_conv and parent_has_worker_report(p_conv, wid, entry["turn_ts"]):
                                alerted[key] = now
                            else:
                                try:
                                    w_conv = request_ao_json(
                                        "GET", f"sessions/{urllib.parse.quote(wid, safe='')}/conversation", timeout=10
                                    )
                                except Exception:
                                    w_conv = None
                                snippet = extract_worker_last_message_snippet(w_conv)
                                msg = (
                                    f"[watchdog] 子会话 {wid}（{dname}）正在等待输入/确认（{wait_reason}，已等 {int(wait_elapsed)} 秒），未主动回报。\n"
                                    f"它最后说的是：「{snippet}」\n"
                                    f"请看下你能直接 `ao send --session {wid}` 代答继续，还是需要转问用户。"
                                )
                                ok, detail = send_watchdog_alert(parent_id, msg)
                                log(f"alert waiting_input worker={wid} parent={parent_id} reason={wait_reason} ok={ok} {detail[:80]}")
                                alerted[key] = now
                        continue

                    if is_stopped and entry["seen_working"]:
                        if entry["stopped_since"] is None:
                            entry["stopped_since"] = now
                        stop_elapsed = now - entry["stopped_since"]
                        idle_key = f"{wid}:{int(entry['turn_ts'])}:idle_no_report"

                        # Fast path: detect explicit turn failure (e.g. 429 rate_limit / Token Plan limit / ACP error) immediately without waiting 60s
                        w_conv = None
                        fail_check_sig = (entry["turn_ts"], last_evt_ts)
                        if entry.get("checked_failed_sig") != fail_check_sig:
                            entry["checked_failed_sig"] = fail_check_sig
                            try:
                                w_conv = request_ao_json(
                                    "GET", f"sessions/{urllib.parse.quote(wid, safe='')}/conversation", timeout=10
                                )
                            except Exception:
                                w_conv = None
                                entry["checked_failed_sig"] = None
                            cur_start = _current_turn_start(w_conv, entry["turn_ts"])
                            failed = extract_failed_turn(w_conv, cur_start)
                            if failed is not None:
                                fkey = f"{wid}:{failed['turn_id'] or int(entry['turn_ts'])}:turn_failed"
                                if fkey not in alerted:
                                    p_conv = get_parent_conv(parent_id)
                                    if p_conv and parent_has_worker_report(p_conv, wid, cur_start):
                                        alerted[fkey] = now
                                        alerted[idle_key] = now
                                        entry["seen_working"] = False
                                    else:
                                        model_name = str(w.get("model") or "unknown")
                                        err_text = failed["error"] or extract_worker_last_message_snippet(w_conv)
                                        if failed["is_rate_limit"]:
                                            msg = (
                                                f"[watchdog] 子会话 {wid}（{dname}，模型 `{model_name}`）本轮因额度用尽/限流失败中止（立即告警）：\n"
                                                f"报错：「{err_text}」\n"
                                                f"请立即执行 `ao-pool cooldown --model {model_name} --minutes 60 --reason rate_limit` 冷却该模型，"
                                                f"执行 `ao session kill {wid}` 归档关闭该失败会话（worktree 与历史保留），再用 `ao-pool spawn` 换池内健康模型接力。"
                                            )
                                        else:
                                            msg = (
                                                f"[watchdog] 子会话 {wid}（{dname}，模型 `{model_name}`）本轮执行失败中止（state={failed['state']}）：\n"
                                                f"报错：「{err_text}」\n"
                                                f"请立即排查原因：若无需原会话重试，请执行 `ao session kill {wid}` 关闭该失败会话（worktree 与历史保留）后再重派接力。"
                                            )
                                        ok, detail = send_watchdog_alert(parent_id, msg)
                                        log(
                                            f"alert turn_failed worker={wid} parent={parent_id} model={model_name} "
                                            f"rate_limit={failed['is_rate_limit']} ok={ok} {detail[:80]}"
                                        )
                                        alerted[fkey] = now
                                        alerted[idle_key] = now
                                        entry["seen_working"] = False
                                continue

                        if stop_elapsed >= idle_grace and idle_key not in alerted:
                            if w_conv is None:
                                try:
                                    w_conv = request_ao_json(
                                        "GET", f"sessions/{urllib.parse.quote(wid, safe='')}/conversation", timeout=10
                                    )
                                except Exception:
                                    w_conv = None
                            cur_start = _current_turn_start(w_conv, entry["turn_ts"])
                            p_conv = get_parent_conv(parent_id)
                            if (parent_has_worker_report(p_conv, wid, cur_start)
                                    or _is_post_done_human_followup(w_conv, p_conv, wid, parent_id, proj_id)):
                                entry["seen_working"] = False
                                alerted[idle_key] = now
                            else:
                                failed = extract_failed_turn(w_conv, cur_start)
                                if failed is not None:
                                    model_name = str(w.get("model") or "unknown")
                                    err_text = failed["error"] or extract_worker_last_message_snippet(w_conv)
                                    msg = (
                                        f"[watchdog] 子会话 {wid}（{dname}，模型 `{model_name}`）本轮执行失败中止（state={failed['state']}）：\n"
                                        f"报错：「{err_text}」\n"
                                        f"请立即排查原因（限流先 `ao-pool cooldown --model {model_name}`）；若不再复用该会话，请执行 `ao session kill {wid}` 关闭后再重派接力。"
                                    )
                                    ok, detail = send_watchdog_alert(parent_id, msg)
                                    log(
                                        f"alert turn_failed_fallback worker={wid} parent={parent_id} model={model_name} "
                                        f"rate_limit={failed['is_rate_limit']} ok={ok} {detail[:80]}"
                                    )
                                else:
                                    snippet = extract_worker_last_message_snippet(w_conv)
                                    msg = (
                                        f"[watchdog] 子会话 {wid}（{dname}）已停在 {display or status} 超过 {int(stop_elapsed)} 秒，但你还没收到回报（可能干完忘发 ao send，或是在等你回复）。\n"
                                        f"它最后说的是：「{snippet}」\n"
                                        f"请确认：干完了就验收并按需 `ao session kill {wid}` 归档退役；如果它在问问题，可直接 `ao send --session {wid}` 回复或转问用户。"
                                    )
                                    ok, detail = send_watchdog_alert(parent_id, msg)
                                    log(f"alert idle_no_report worker={wid} parent={parent_id} ok={ok} {detail[:80]}")
                                alerted[idle_key] = now
                                entry["seen_working"] = False

                # Periodic read-only ao.db budget/turn check (every 60s, active working workers & their projects only)
                if working_workers and (now - last_budget_check_ts >= WATCHDOG_BUDGET_POLL_SEC):
                    last_budget_check_ts = now
                    active_worker_projs = sorted({
                        str(tracked[wid]["project"])
                        for wid in working_workers
                        if wid in tracked and tracked[wid].get("project")
                    })
                    try:
                        w_budget, p_budget = query_active_budget_metrics(working_workers, active_worker_projs)
                    except Exception as e:
                        log(f"warn: budget query failed ({e})")
                        w_budget, p_budget = {}, {}

                    for wid in working_workers:
                        m = w_budget.get(wid)
                        if not m:
                            continue
                        lvl, reasons = classify_budget_breach(m, WATCHDOG_WORKER_BUDGET_L1, WATCHDOG_WORKER_BUDGET_L2)
                        if not lvl:
                            continue
                        bkey = f"budget:worker:{wid}:{lvl}"
                        if bkey in alerted:
                            continue
                        parent_id = str((tracked.get(wid) or {}).get("parent") or "")
                        if not parent_id:
                            continue
                        hint = (
                            f"已触发高危预算红线，请立即执行 `ao session kill {wid}` 关闭止血（worktree 与历史保留），必要时先请用户确认后再开干净新会话接力。"
                            if lvl == "L2"
                            else f"单会话上下文已偏大，请本轮收口后执行 `ao session kill {wid}` 归档退役，换干净新会话继续，严禁老 Worker 无限续命。"
                        )
                        msg = (
                            f"[watchdog] 预算/轮次{lvl}告警：子会话 {wid} 累计超标（{', '.join(reasons)}，Watchdog 保持只读未打断）。\n"
                            f"{hint}"
                        )
                        ok, detail = send_watchdog_alert(parent_id, msg)
                        log(f"alert budget_worker lvl={lvl} worker={wid} parent={parent_id} reasons={','.join(reasons)} ok={ok} {detail[:80]}")
                        alerted[bkey] = now
                        if lvl == "L2":
                            alerted[f"budget:worker:{wid}:L1"] = now

                    today_tag = time.strftime("%Y-%m-%d")
                    for pid_proj, pm in p_budget.items():
                        lvl, reasons = classify_budget_breach(pm, WATCHDOG_PROJECT_24H_L1, WATCHDOG_PROJECT_24H_L2)
                        if not lvl:
                            continue
                        pkey = f"budget:project:{pid_proj}:{today_tag}:{lvl}"
                        if pkey in alerted:
                            continue
                        orch_id = orchs_by_proj.get(pid_proj, "")
                        if not orch_id:
                            continue
                        hint = (
                            "已触及 24h 高危预算线，请立刻排查在跑子会话是否陷入死循环或偏离主线；对异常/失控子会话立即执行 `ao session kill <wid>` 止血，并向用户汇报确认是否继续投入。"
                            if lvl == "L2"
                            else "24h 消耗已超预警线，请核对当前波次是否收敛在主线目标内，及时 `ao session kill <wid>` 关闭无用或超长空转会话。"
                        )
                        msg = (
                            f"[watchdog] 项目24h消耗{lvl}告警：项目 {pid_proj} 近 24 小时累计超标（{', '.join(reasons)}）。\n"
                            f"{hint}"
                        )
                        ok, detail = send_watchdog_alert(orch_id, msg)
                        log(f"alert budget_project lvl={lvl} project={pid_proj} parent={orch_id} reasons={','.join(reasons)} ok={ok} {detail[:80]}")
                        alerted[pkey] = now
                        if lvl == "L2":
                            alerted[f"budget:project:{pid_proj}:{today_tag}:L1"] = now

                # Prune terminated/vanished workers from memory and old alerts (> 7 days)
                for stale_id in list(tracked.keys()):
                    if stale_id not in live_worker_ids:
                        tracked.pop(stale_id, None)
                cutoff = now - 7 * 86400.0
                alerted = {k: v for k, v in alerted.items() if v >= cutoff}

            write_json_atomic(GLOBAL_WATCHDOG_STATE_PATH, {
                "mode": "global-daemon",
                "pid": os.getpid(),
                "startedAt": daemon_start_ts,
                "lastCheckAt": now,
                "activeProjects": active_projects,
                "workingWorkers": working_workers,
                "trackedCount": len(tracked),
                "alertedTotal": len(alerted),
                "alerted": alerted,
            })

            slept = 0.0
            while slept < poll_sec and not stop_requested:
                time.sleep(min(1.0, poll_sec - slept))
                slept += min(1.0, poll_sec - slept)

        log("exit: stopped by signal")
        return 0
    finally:
        try:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
            lock_f.close()
        except Exception:
            pass


def worker_progress_stats(worker_conv: dict[str, Any]) -> tuple[int, int, float | None]:
    asst_count = 0
    act_count = 0
    latest_ts: float | None = None
    for msg in worker_conv.get("messages", []) or []:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            asst_count += 1
            ts = parse_iso_ts(msg.get("createdAt"))
            if ts is not None and (latest_ts is None or ts > latest_ts):
                latest_ts = ts
    for act in worker_conv.get("activities", []) or []:
        if not isinstance(act, dict):
            continue
        if act.get("activityKind") != "system":
            act_count += 1
        ts = parse_iso_ts(act.get("createdAt"))
        if ts is not None and (latest_ts is None or ts > latest_ts):
            latest_ts = ts
    return asst_count, act_count, latest_ts


def evaluate_watchdog_tick(
    *,
    now: float,
    spawn_ts: float,
    last_active_ts: float,
    stopped_since_ts: float | None,
    cold_start_alerted: bool,
    stall_alerted: bool,
    parent_reported: bool,
    worker_missing: bool,
    worker_status: str,
    worker_terminated: bool,
    assistant_count: int,
    activity_count: int,
    cold_start_minutes: float,
    stall_minutes: float,
    idle_grace_seconds: float,
    max_hours: float,
) -> tuple[str, float | None]:
    """Pure state transition for a single watchdog tick. Never interrupts/kills workers."""
    if parent_reported:
        return "exit_reported", stopped_since_ts
    if worker_missing:
        return "exit_missing", stopped_since_ts
    if now - spawn_ts >= max_hours * 3600.0:
        return "exit_max_lifetime", stopped_since_ts

    is_stopped = worker_terminated or (worker_status.lower() in STOPPED_SESSION_STATUSES)
    if is_stopped:
        new_stopped = stopped_since_ts if stopped_since_ts is not None else now
        if now - new_stopped >= idle_grace_seconds:
            return "alert_idle_no_report", new_stopped
        return "continue", new_stopped

    # Worker is actively running -> reset stopped timer and evaluate liveness only.
    if not cold_start_alerted and assistant_count == 0 and activity_count == 0:
        if now - spawn_ts >= cold_start_minutes * 60.0:
            return "alert_cold_start", None
    if not stall_alerted and (assistant_count > 0 or activity_count > 0):
        if now - last_active_ts >= stall_minutes * 60.0:
            return "alert_stall", None
    return "continue", None


def send_watchdog_alert(parent_id: str, message: str, *, timeout: float = 30) -> tuple[bool, str]:
    message = _truncate_ao_send_message(message)
    try:
        proc = subprocess.run(
            [AO_BIN, "send", "--session", parent_id, "--message", message],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, (proc.stderr or proc.stdout).strip()
    except Exception as e:
        return False, str(e)


def spawn_detached_watchdog(
    worker_id: str,
    parent_id: str,
    *,
    cold_start_minutes: float = WATCHDOG_DEFAULT_COLD_START_MIN,
    stall_minutes: float = WATCHDOG_DEFAULT_STALL_MIN,
    idle_grace_seconds: float = WATCHDOG_DEFAULT_IDLE_GRACE_SEC,
    poll_seconds: float = WATCHDOG_DEFAULT_POLL_SEC,
    max_hours: float = WATCHDOG_DEFAULT_MAX_HOURS,
) -> dict[str, Any]:
    if not worker_id or not parent_id:
        return {"enabled": False, "reason": "missing_worker_or_parent"}
    if worker_id == parent_id:
        return {"enabled": False, "reason": "worker_equals_parent"}

    DEFAULT_WATCHDOG_DIR.mkdir(parents=True, exist_ok=True)
    state_path = DEFAULT_WATCHDOG_DIR / f"{worker_id}.json"
    log_path = DEFAULT_WATCHDOG_DIR / f"{worker_id}.log"

    # Terminate stale/existing watchdog for the same worker to avoid duplicates.
    if state_path.is_file():
        try:
            old = json.loads(state_path.read_text(encoding="utf-8"))
            old_pid = int(old.get("pid", 0))
            if pid_alive(old_pid):
                os.kill(old_pid, signal.SIGTERM)
        except Exception:
            pass

    cmd = [
        sys.executable,
        str(SCRIPT_REAL),
        "_watch",
        "--worker", worker_id,
        "--parent", parent_id,
        "--cold-start-minutes", str(cold_start_minutes),
        "--stall-minutes", str(stall_minutes),
        "--idle-grace-seconds", str(idle_grace_seconds),
        "--poll-seconds", str(poll_seconds),
        "--max-hours", str(max_hours),
    ]
    with open(log_path, "a", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
            start_new_session=True,
            close_fds=True,
        )
    return {
        "enabled": True,
        "pid": proc.pid,
        "worker": worker_id,
        "parent": parent_id,
        "coldStartMinutes": cold_start_minutes,
        "stallMinutes": stall_minutes,
        "idleGraceSeconds": idle_grace_seconds,
        "stateFile": str(state_path),
        "logFile": str(log_path),
    }


def cmd__watch(args: argparse.Namespace) -> int:
    worker_id = args.worker
    parent_id = args.parent
    state_path = DEFAULT_WATCHDOG_DIR / f"{worker_id}.json"
    spawn_ts = time.time()
    last_active_ts = spawn_ts
    stopped_since_ts: float | None = None
    cold_start_alerted = False
    stall_alerted = False
    alerts_sent: list[str] = []
    stop_requested = False

    def handle_sig(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    def log(msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts}] watchdog worker={worker_id} parent={parent_id} {msg}", flush=True)

    def save_state(status: str, last_worker_status: str = "", last_event_iso: str = "") -> None:
        write_json_atomic(state_path, {
            "worker": worker_id,
            "parent": parent_id,
            "pid": os.getpid(),
            "state": status,
            "startedAt": spawn_ts,
            "lastCheckAt": time.time(),
            "lastActiveAt": last_active_ts,
            "lastWorkerStatus": last_worker_status,
            "lastEventAt": last_event_iso,
            "coldStartMinutes": args.cold_start_minutes,
            "stallMinutes": args.stall_minutes,
            "idleGraceSeconds": args.idle_grace_seconds,
            "alertsSent": alerts_sent,
        })

    log(
        f"started pid={os.getpid()} cold_start={args.cold_start_minutes}m "
        f"stall={args.stall_minutes}m idle_grace={args.idle_grace_seconds}s"
    )
    save_state("watching")

    try:
        while not stop_requested:
            now = time.time()
            parent_reported = False
            worker_missing = False
            worker_status = ""
            worker_terminated = False
            last_event_iso = ""
            assistant_count = 0
            activity_count = 0

            try:
                p_conv = request_ao_json(
                    "GET", f"sessions/{urllib.parse.quote(parent_id, safe='')}/conversation", timeout=15
                )
                parent_reported = parent_has_worker_report(p_conv, worker_id, spawn_ts)
            except Exception as e:
                log(f"warn: parent poll failed: {e}")

            if not parent_reported:
                try:
                    w_resp = request_ao_json(
                        "GET", f"sessions/{urllib.parse.quote(worker_id, safe='')}", timeout=15
                    )
                    w_sess = w_resp.get("session", {}) if isinstance(w_resp, dict) else {}
                    worker_status = str(w_sess.get("status") or "")
                    worker_terminated = bool(w_sess.get("isTerminated"))
                    last_event_iso = str(w_sess.get("lastEventAt") or "")
                    evt_ts = parse_iso_ts(last_event_iso)
                    if evt_ts is not None and evt_ts > last_active_ts:
                        last_active_ts = evt_ts

                    w_conv = request_ao_json(
                        "GET", f"sessions/{urllib.parse.quote(worker_id, safe='')}/conversation", timeout=15
                    )
                    assistant_count, activity_count, conv_ts = worker_progress_stats(w_conv)
                    if conv_ts is not None and conv_ts > last_active_ts:
                        last_active_ts = conv_ts
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        worker_missing = True
                    else:
                        log(f"warn: worker poll HTTP {e.code}")
                except Exception as e:
                    log(f"warn: worker poll failed: {e}")

            action, stopped_since_ts = evaluate_watchdog_tick(
                now=now,
                spawn_ts=spawn_ts,
                last_active_ts=last_active_ts,
                stopped_since_ts=stopped_since_ts,
                cold_start_alerted=cold_start_alerted,
                stall_alerted=stall_alerted,
                parent_reported=parent_reported,
                worker_missing=worker_missing,
                worker_status=worker_status,
                worker_terminated=worker_terminated,
                assistant_count=assistant_count,
                activity_count=activity_count,
                cold_start_minutes=args.cold_start_minutes,
                stall_minutes=args.stall_minutes,
                idle_grace_seconds=args.idle_grace_seconds,
                max_hours=args.max_hours,
            )

            if action == "exit_reported":
                log("exit: parent already received worker report")
                return 0
            if action == "exit_missing":
                log("exit: worker session no longer exists")
                return 0
            if action == "exit_max_lifetime":
                log("exit: reached max watchdog lifetime")
                return 0
            if action == "alert_cold_start":
                msg = (
                    f"[watchdog] 子会话 {worker_id} 启动已满 {args.cold_start_minutes:g} 分钟且尚无任何 assistant 输出/活动，"
                    f"疑似 0-turn 冷启动卡死（Watchdog 保持只读未打断）。\n"
                    f"请立即核查；若确认卡死，请执行 `ao session kill {worker_id}` 归档关闭该异常会话，再重新 `ao-pool spawn` 接力。"
                )
                ok, detail = send_watchdog_alert(parent_id, msg)
                log(f"alert_cold_start ok={ok} detail={detail}")
                cold_start_alerted = True
                alerts_sent.append("cold_start")
            elif action == "alert_stall":
                msg = (
                    f"[watchdog] 子会话 {worker_id} 仍为 {worker_status or 'working'}，"
                    f"但已连续 {args.stall_minutes:g} 分钟无新事件推进（lastEventAt={last_event_iso or 'unknown'}，Watchdog 保持只读未打断）。\n"
                    f"请巡检确认是在长算还是僵死：若确认僵死，请执行 `ao session kill {worker_id}` 关闭该会话后再重派。"
                )
                ok, detail = send_watchdog_alert(parent_id, msg)
                log(f"alert_stall ok={ok} detail={detail}")
                stall_alerted = True
                alerts_sent.append("stall")
            elif action == "alert_idle_no_report":
                # Final re-check to avoid racing with an arriving ao send.
                try:
                    p_conv2 = request_ao_json(
                        "GET", f"sessions/{urllib.parse.quote(parent_id, safe='')}/conversation", timeout=10
                    )
                    if parent_has_worker_report(p_conv2, worker_id, spawn_ts):
                        log("exit: parent received report during final grace check")
                        return 0
                except Exception:
                    pass
                try:
                    w_conv2 = request_ao_json(
                        "GET", f"sessions/{urllib.parse.quote(worker_id, safe='')}/conversation", timeout=10
                    )
                except Exception:
                    w_conv2 = None
                snippet = extract_worker_last_message_snippet(w_conv2)
                msg = (
                    f"[watchdog] 子会话 {worker_id} 已停止（status={worker_status or 'stopped'}）"
                    f"超过 {int(args.idle_grace_seconds)} 秒但主控未收到回报。\n"
                    f"它最后说的是：「{snippet}」\n"
                    f"请确认：干完了就验收并按需 `ao session kill {worker_id}` 归档退役；如果它在问问题，可直接 `ao send --session {worker_id}` 回复或转问用户。"
                )
                ok, detail = send_watchdog_alert(parent_id, msg)
                log(f"alert_idle_no_report ok={ok} detail={detail}")
                alerts_sent.append("idle_no_report")
                return 0

            save_state("watching", worker_status, last_event_iso)
            # Sleep in small chunks so SIGTERM exits promptly.
            slept = 0.0
            while slept < args.poll_seconds and not stop_requested:
                step = min(1.0, args.poll_seconds - slept)
                time.sleep(step)
                slept += step
        log("exit: stopped by signal")
        return 0
    finally:
        try:
            if state_path.is_file():
                cur = json.loads(state_path.read_text(encoding="utf-8"))
                if int(cur.get("pid", 0)) == os.getpid():
                    state_path.unlink()
        except Exception:
            pass


def cmd_watchdog(args: argparse.Namespace) -> int:
    subcmd = args.wd_cmd
    DEFAULT_WATCHDOG_DIR.mkdir(parents=True, exist_ok=True)
    if subcmd == "daemon":
        action = getattr(args, "daemon_action", "status")
        if action == "status":
            st = global_watchdog_status()
            if getattr(args, "json", False):
                print(json.dumps(st, indent=2, ensure_ascii=False))
            else:
                state_txt = f"RUNNING pid={st['pid']}" if st["running"] else "STOPPED"
                ld_txt = "loaded" if st["launchdLoaded"] else ("installed" if st["launchdInstalled"] else "not-installed")
                age = int(time.time() - float(st["lastCheckAt"])) if st.get("lastCheckAt") else -1
                print(f"Global Watchdog: {state_txt} | launchd={ld_txt} | last_check={age}s ago")
                print(f"  projects({len(st['activeProjects'])}): {', '.join(st['activeProjects']) or '-'}")
                print(f"  working({len(st['workingWorkers'])}): {', '.join(st['workingWorkers']) or '-'}")
                print(f"  tracked={st['trackedCount']} alerted_history={st['alertedTotal']} log={st['logFile']}")
            return 0
        if action == "start":
            info = ensure_global_watchdog_running(
                cold_start_minutes=args.cold_start_minutes,
                stall_minutes=args.stall_minutes,
                idle_grace_seconds=args.idle_grace_seconds,
                waiting_grace_seconds=args.waiting_grace_seconds,
                poll_seconds=args.poll_seconds,
            )
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
        if action == "stop":
            st = global_watchdog_status()
            stopped_pid = None
            if st["running"] and st["pid"]:
                try:
                    os.kill(int(st["pid"]), signal.SIGTERM)
                    stopped_pid = st["pid"]
                except Exception:
                    pass
            print(json.dumps({"stopped": bool(stopped_pid), "pid": stopped_pid, "launchdLoaded": st["launchdLoaded"]}, ensure_ascii=False))
            return 0
        if action == "install-launchd":
            res = install_watchdog_launchd()
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        if action == "uninstall-launchd":
            res = uninstall_watchdog_launchd()
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        print(f"Error: unknown daemon action: {action}", file=sys.stderr)
        return 2

    if subcmd == "ls":
        gstat = global_watchdog_status()
        rows: list[dict[str, Any]] = []
        for fp in sorted(DEFAULT_WATCHDOG_DIR.glob("*.json")):
            if fp.name == "_global.json":
                continue
            try:
                rec = json.loads(fp.read_text(encoding="utf-8"))
                pid = int(rec.get("pid", 0))
                if not pid_alive(pid):
                    fp.unlink(missing_ok=True)
                    continue
                rows.append(rec)
            except Exception:
                continue
        if args.json:
            print(json.dumps({"global": gstat, "watchdogs": rows}, indent=2, ensure_ascii=False))
        else:
            gstate = f"RUNNING pid={gstat['pid']} launchd={'yes' if gstat['launchdLoaded'] else 'no'}" if gstat["running"] else "STOPPED"
            print(f"[global-daemon] {gstate} | projects={len(gstat['activeProjects'])} working={len(gstat['workingWorkers'])} tracked={gstat['trackedCount']}")
            if rows:
                print("[per-worker legacy]")
                for r in rows:
                    age = int(time.time() - float(r.get("startedAt", time.time())))
                    print(
                        f"  - worker={r.get('worker')} parent={r.get('parent')} pid={r.get('pid')} "
                        f"worker_status={r.get('lastWorkerStatus') or '-'} age={age}s alerts={r.get('alertsSent', [])}"
                    )
        return 0

    if subcmd == "stop":
        targets = (
            [fp for fp in DEFAULT_WATCHDOG_DIR.glob("*.json") if fp.name != "_global.json"]
            if args.all
            else [DEFAULT_WATCHDOG_DIR / f"{args.worker}.json"]
        )
        stopped: list[str] = []
        for fp in targets:
            if not fp.is_file():
                continue
            try:
                rec = json.loads(fp.read_text(encoding="utf-8"))
                pid = int(rec.get("pid", 0))
                if pid_alive(pid):
                    os.kill(pid, signal.SIGTERM)
                fp.unlink(missing_ok=True)
                stopped.append(str(rec.get("worker") or fp.stem))
            except Exception:
                pass
        print(json.dumps({"stopped": stopped}, ensure_ascii=False))
        return 0

    if subcmd == "start":
        parent = resolve_parent_orchestrator(args.project or "", args.parent or os.environ.get("AO_SESSION_ID", ""))
        if not parent:
            print("Error: --parent is required (or pass --project / set AO_SESSION_ID)", file=sys.stderr)
            return 2
        info = spawn_detached_watchdog(
            args.worker,
            parent,
            cold_start_minutes=args.cold_start_minutes,
            stall_minutes=args.stall_minutes,
            idle_grace_seconds=args.idle_grace_seconds,
        )
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    print(f"Error: unknown watchdog subcommand: {subcmd}", file=sys.stderr)
    return 2


def cooldown_target(args):
    buckets = account_buckets()
    if not buckets and not args.account:
        return args.model
    pools, _, _ = routing_inputs(resolve_pools_path(args.pools), dashboard=True)
    rows = [e for group in pools.values() for e in group if e["model"] == args.model]
    if args.account:
        rows, pin = routing.pin(rows, args.account, buckets, quota_provider_for_entry)
        rows = routing.candidates(rows, buckets, quota_provider_for_entry, pin=pin)
    keys = {r["candidate_key"] for r in rows}
    if len(keys) != 1:
        raise ValueError("ACCOUNT_SPEC_CONFLICT")
    return keys.pop()


def cmd_cooldown(args: argparse.Namespace) -> int:
    if not math.isfinite(args.minutes) or args.minutes <= 0:
        print("Error: --minutes must be a finite number > 0", file=sys.stderr)
        return 2
    cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
    until = time.time() + args.minutes * 60
    reason = fp.redact_error(args.reason)  # 写入与公开出口统一安全投影（清洗 ≥16hex 与 Cookie 形态）
    target = cooldown_target(args)
    cooldowns[target] = {"until": until, "reason": reason, "minutes": args.minutes}
    if "|" in target:
        cooldowns[target]["account_key"] = target.rsplit("|", 1)[1]
    save_cooldowns(DEFAULT_COOLDOWN_PATH, cooldowns)
    print(json.dumps({"model": args.model, "cooldown_minutes": args.minutes, "reason": reason, "state_file": str(DEFAULT_COOLDOWN_PATH)}, ensure_ascii=False))
    return 0


def cmd_clear_cooldown(args: argparse.Namespace) -> int:
    cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
    if args.all:
        cooldowns = {}
    elif args.model:
        cooldowns.pop(cooldown_target(args), None)
    else:
        print("Error: specify --model <id> or --all", file=sys.stderr)
        return 2
    save_cooldowns(DEFAULT_COOLDOWN_PATH, cooldowns)
    print(json.dumps({"cleared": "all" if args.all else args.model, "remaining": list(cooldowns.keys())}, ensure_ascii=False))
    return 0


def bucket_override(args, buckets):
    provider = args.provider
    candidates = {k: v for k, v in buckets.items() if k.startswith(provider + "::")}
    if args.account:
        matches = [k for k, v in candidates.items() if v["account_key"] == args.account]
        matches = matches or [k for k, v in candidates.items() if v["alias"] == args.account]
    else:
        matches = [k for k, v in candidates.items() if v["is_default"]]
    if len(matches) != 1:
        raise ValueError("ACCOUNT_SPEC_CONFLICT")
    key = matches[0]
    with _file_lock(_overrides_v2_lock_path()):
        data = {"schema": 2, "overrides": _read_overrides_locked()}
        entries = (_read_json_dict(DEFAULT_QUOTA_OVERRIDES_V2_PATH) or {}).get("buckets", {})
        if args.quota_cmd == "clear":
            entries.pop(key, None)
        else:
            version = candidates[key]["identity_version"]
            if not version or not 0 <= args.percent <= 100 or not math.isfinite(args.hours) or args.hours < 0:
                raise ValueError("INVALID_OVERRIDE")
            entries[key] = dict(identity_version=version, remaining_pct=args.percent,
                                until=time.time() + args.hours * 3600 if args.hours else 0)
        _write_json_0600(DEFAULT_QUOTA_OVERRIDES_V2_PATH, dict(data, buckets=entries))
    print(json.dumps(dict(bucket_key=key, action=args.quota_cmd)))
    return 0


def default_bucket_view(provider, view):
    if not view["error_code"]:
        result = _daemon_view(provider, view, time.time())
        # An unpaired default carries a reading, not a proven identity.
        result.update(identity_state="bound" if view["paired"] else "unverified", quota_state=view["quota_state"])
        if view["quota_state"] == "override":
            result.update(effective_source="override", source="manual_override")
        return result
    auth = view["error_code"] == "auth_blocked"
    # Legacy providers reserve "stale" for usable numeric readings. The bucket keeps the cause.
    return dict(provider=provider, source="daemon_snapshot", effective_source="probe",
                status="auth_required" if auth else "capacity_unknown",
                status_class="auth_exec" if auth else "capacity_unknown",
                routing_effect=view["routing_effect"], quota_state=view["routing_effect"],
                remaining_pct=None, display_pct=None, identity_state="unknown", account_fp8=None, fp_match=None)


def cmd_accounts(args):
    if args.action != "links" and (not args.channel or not args.ao_account
                                   or (args.action == "link" and not args.quota_account)):
        raise ValueError("INVALID_ROUTING_INPUT")
    buckets = account_buckets(command=args if args.action != "links" else None)
    rows = []
    for link in (read_widget_snapshot(accounts.links_path()) or {}).get("links", []):
        if not isinstance(link, dict) or (args.channel and link.get("channel") != args.channel):
            continue
        channel, e, q = link.get("channel"), link.get("ao_account_key"), link.get("quota_account_key")
        if channel not in routing.REGISTRY or link.get("basis") not in ("canonical_id_match", "user_confirmed_link"):
            continue
        paired = any(buckets.get(f"{p}::{e}", {}).get("paired") for p, c in routing.NATIVE.items() if c == channel)
        rows.append(dict(channel=channel, ao_account_key=routing.account_key(e), quota_account_key=routing.account_key(q),
                         basis=link["basis"], paired=paired))
    print(json.dumps(dict(links=rows, channel_accounts=routing.channel_accounts(buckets))))
    return 0


def cmd_quota(args: argparse.Namespace) -> int:
    subcmd = getattr(args, "quota_cmd", None)
    if subcmd == "clear" and args.all and not args.account:
        with _file_lock(_overrides_v2_lock_path()):
            _write_json_0600(DEFAULT_QUOTA_OVERRIDES_V2_PATH, {"schema": 2, "overrides": {}})
        print(json.dumps({"cleared": "all", "remaining_overrides": []}))
        return 0
    if subcmd in ("set", "clear"):
        buckets = account_buckets()
        if args.account or args.provider in buckets.managed:
            return bucket_override(args, buckets)
    if subcmd == "set":
        pct = float(args.percent)
        if not math.isfinite(pct) or pct < 0 or pct > 100:
            print("Error: percent must be between 0 and 100", file=sys.stderr)
            return 2
        if args.provider not in QUOTA_PROVIDERS:
            print(f"Error: unknown provider '{fp.redact_error(args.provider)}'", file=sys.stderr)
            return 2
        hours = float(args.hours)
        cur, _exec, _sig = _read_current(non_native=True) if buckets else _read_current()  # 身份读取在锁外
        cur_fp = cur.get(args.provider)
        now = time.time()
        if cur_fp:
            bound = True
            until = now + hours * 3600.0 if hours > 0 else 0.0
            monitor_fp = None
        else:
            bound = False
            if not (0 < hours <= 24):
                print("Error: 未绑定身份时 --hours 必须在 (0, 24]", file=sys.stderr)
                return 2
            until = now + hours * 3600.0
            monitor_fp = fp.monitor_fingerprint(fp.PROVIDER_MONITOR[args.provider]) if args.provider in fp.PROVIDER_MONITOR else None
        entry = {"remaining_pct": round(pct, 1), "set_at": now, "until": until,
                 "account_fp": cur_fp, "monitor_fp": monitor_fp, "bound": bound, "state": "active", "reason": None}

        def mutate(overrides):
            overrides[args.provider] = entry  # 仅写目标渠道
            return (0, {"provider": args.provider, "remaining_pct": round(pct, 1), "hours": hours, "bound": bound,
                        "account_fp8": cur_fp[:8] if cur_fp else None, "file": str(DEFAULT_QUOTA_OVERRIDES_V2_PATH)})

        rc, out = _overrides_transaction(mutate)
        print(json.dumps(out, ensure_ascii=False))
        return rc
    if subcmd == "clear":
        if not args.provider:
            print("Error: specify provider or --all", file=sys.stderr)
            return 2
        if args.provider not in QUOTA_PROVIDERS:
            print("error: unknown provider", file=sys.stderr)  # 固定文案，绝不回显未识别实参
            return 2

        def mutate(overrides):
            overrides.pop(args.provider, None)
            return (0, {"cleared": args.provider, "remaining_overrides": list(overrides.keys())})

        rc, out = _overrides_transaction(mutate)
        print(json.dumps(out, ensure_ascii=False))
        return rc
    if subcmd == "fingerprint":
        cache = _read_v2_cache_readonly()  # 只读诊断：不建/不改缓存
        rows = []
        for prov in QUOTA_PROVIDERS:
            iid = fp.PROVIDER_IDENTITY[prov]
            f = fp.identity(iid, salt_mode="read_only")
            rec = cache["providers"].get(prov)
            cached_fp = rec.get("account_fp") if rec else None
            cur_fp = f.fp_full
            rows.append({
                "provider": prov,
                "current_fp8": cur_fp[:8] if cur_fp else None,
                "cached_fp8": cached_fp[:8] if cached_fp else None,
                "fp_match": (cur_fp == cached_fp) if (cur_fp and cached_fp) else None,
                "fp_status": f.status,
                "identity_source": rec.get("identity_source") if rec else f.source,
            })
        print(json.dumps({"salt_mode": "read_only", "providers": rows}, indent=2, ensure_ascii=False))
        return 0
    if subcmd == "override":
        action = getattr(args, "override_cmd", None)
        prov = getattr(args, "provider", None)
        if action == "suspend":
            raw_reason = getattr(args, "reason", None) or "manual"
            reason = raw_reason if raw_reason in OVERRIDE_REASON_ENUM else "manual"  # 受控枚举，杜绝自由文本携密

            def mutate(overrides):
                if prov not in overrides:
                    return (1, {"error": "no override for provider"})
                overrides[prov]["state"] = "suspended"
                overrides[prov]["reason"] = reason
                return (0, {"provider": prov, "state": "suspended", "reason": reason})

            rc, out = _overrides_transaction(mutate)
            print(json.dumps(out, ensure_ascii=False), file=sys.stderr if rc else sys.stdout)
            return rc
        if action == "confirm":
            # 先取待确认条目版本快照（锁外），再读当前身份；锁内 CAS 比较该版本，
            # 快照之后任何并发 set 替换都会被拒写
            snap = _load_overrides_v2().get(prov)
            snap_ver = (snap.get("set_at"), snap.get("remaining_pct"), snap.get("account_fp"), snap.get("until")) if snap else None
            cur, _exec, _sig = _read_current()  # 身份网络调用留在文件锁外
            cur_fp = cur.get(prov)
            now = time.time()
            monitor_fp = fp.monitor_fingerprint(fp.PROVIDER_MONITOR[prov]) if (not cur_fp and prov in fp.PROVIDER_MONITOR) else None

            def mutate(overrides):
                if prov not in overrides:
                    return (1, {"error": "no override for provider"})
                entry = overrides[prov]
                cur_ver = (entry.get("set_at"), entry.get("remaining_pct"), entry.get("account_fp"), entry.get("until"))
                if snap_ver is None or cur_ver != snap_ver:
                    return (1, {"error": "override changed concurrently, re-run confirm"})  # 放弃旧确认
                if cur_fp:
                    entry.update({"bound": True, "account_fp": cur_fp, "monitor_fp": None, "state": "active", "reason": None, "set_at": now})
                else:
                    until = float(entry.get("until", 0) or 0)
                    remaining_h = (until - now) / 3600.0 if until else 0.0
                    if not (0 < remaining_h <= 24):
                        return (2, {"error": "当前身份不可证，未绑定校准有效期必须在 (0,24] 小时，请重新 quota set"})
                    entry.update({"bound": False, "account_fp": None, "monitor_fp": monitor_fp, "state": "active", "reason": None, "set_at": now})
                return (0, {"provider": prov, "state": "active", "bound": entry["bound"],
                            "account_fp8": cur_fp[:8] if cur_fp else None})

            rc, out = _overrides_transaction(mutate)
            print(json.dumps(out, ensure_ascii=False), file=sys.stderr if rc else sys.stdout)
            return rc
        print("Error: override requires suspend|confirm", file=sys.stderr)
        return 2

    providers = getattr(args, "provider_filter", None)
    if providers:
        for p in providers:
            if p not in QUOTA_PROVIDERS:
                print(f"Error: unknown provider '{fp.redact_error(p)}'", file=sys.stderr)
                return 2
    buckets = account_buckets(mirror=True)
    managed = buckets.managed
    public = {}
    if managed:
        selected = {k: v for k, v in buckets.items() if not providers or k.split("::")[0] in providers}
        quotas = {p: v for p, v in dashboard_quotas().items() if p not in managed
                  and (not providers or p in providers)}
        legacy = [p for p in (providers or []) if p not in routing.NATIVE]
        if legacy:
            quotas.update(load_quotas(providers=legacy, force_refresh=args.refresh, non_native=True))
        for key, view in selected.items():
            provider = key.split("::")[0]
            if view["is_default"]:
                quotas[provider] = default_bucket_view(provider, view)
        public["buckets"] = {k: {f: v[f] for f in ("remaining_pct", "status", "error_code", "routing_effect")}
                             for k, v in selected.items()}
    else:
        quotas = load_quotas(
            force_refresh=bool(getattr(args, "refresh", False)),
            refresh_fast=True, refresh_agy=not args.no_agy, providers=providers)
    ordered = sorted(
        quotas.values(),
        key=lambda x: (x.get("remaining_pct") is not None, float(x.get("remaining_pct") or -1.0)),
        reverse=True,
    )
    if getattr(args, "json", False):
        print(json.dumps({**public, "providers": ordered, "cache_file": str(DEFAULT_QUOTA_CACHE_V2_PATH), "low_threshold_pct": QUOTA_LOW_THRESHOLD_PCT, "tie_band_pct": QUOTA_TIE_BAND_PCT}, indent=2, ensure_ascii=False))
        return 0

    now = time.time()
    print(f"{'PROVIDER':<13} {'ROUTE%':>8}  {'RESET(+08)':<12} {'STATUS':<15} {'AGE':>6}  STATE")
    print("-" * 86)
    for rec in ordered:
        prov = str(rec.get("provider", "-"))
        pct = rec.get("remaining_pct")
        pct_s = f"{pct:6.1f}%" if pct is not None else "     -"
        reset = str(rec.get("reset_local") or "-")
        st = str(rec.get("status") or "-")
        age = int(max(0, now - float(rec.get("fetched_at", now) or now)))
        qstate = str(rec.get("quota_state") or "-")
        print(f"{prov:<13} {pct_s:>8}  {reset:<12} {st:<15} {age:>5}s  {qstate}")
    s1, _ = fp.agy_probes_passed()
    if (not s1) and any(
        rec.get("provider") in AGY_PROVIDERS and rec.get("quota_state") == "unverified"
        for rec in ordered
    ):
        if not fp.probes_path().is_file():
            print("\n提示: agy 身份探针未初始化，运行 ao-quota-bridge probe-agy 自动检测")
        else:
            print("\n提示: agy 身份探针未通过，运行 ao-quota-bridge probe-agy --force 重新检测")
    return 0


def dashboard_quotas():
    """Read daemon data only, without initializing account state or probing."""
    now = time.time()
    return {p: _daemon_view(p, row, now)
            for p, row in daemon_quotas(_daemon_snapshot_v2_path(), now).items()}


def routing_inputs(path, *, dashboard=False, cache_only=False, use_quota=True, merge=True, role=None, account=None):
    raw = path.read_bytes()
    pools = json.loads(raw)["pools"]
    buckets = account_buckets()
    bound = any(r.get("account") not in (None, "default") for rows in pools.values() for r in rows)
    if role and role not in pools:
        raise ValueError("UNKNOWN_ROLE")
    for name, rows in pools.items():
        pin = None
        if account is not None and name == role:
            rows, pin = routing.pin(rows, account, buckets, quota_provider_for_entry)
        pools[name] = routing.candidates(rows, buckets, quota_provider_for_entry, merge=merge, pin=pin)
    managed = buckets.managed
    if dashboard or managed or bound or account is not None:
        quotas = dashboard_quotas()
        for provider in managed:
            # An unresolved managed default must never fall through to a local probe.
            quotas[provider] = dict(routing_effect="blocked", quota_state="blocked",
                                    error_code="account_missing", remaining_pct=None)
        if not dashboard and use_quota:
            legacy = {quota_provider_for_entry(row) for name, rows in pools.items() if not role or role == name
                      for row in rows if row.get("enabled", True) and row["binding_mode"] == "auto"}
            legacy = legacy.intersection(QUOTA_PROVIDERS).difference(routing.NATIVE)
            if legacy:
                quotas.update(load_quotas(providers=sorted(legacy), cache_only=cache_only, non_native=True))
        quotas.update(buckets)
        for rows in pools.values():
            for row in rows:
                if row["binding_mode"] == "strict" and row["bucket_key"] not in buckets:
                    quotas[row["bucket_key"]] = dict(routing_effect="blocked", quota_state="blocked",
                                                     error_code="account_missing", remaining_pct=None)
    else:
        quotas = load_quotas(cache_only=cache_only) if use_quota else {}
    return pools, quotas, pool_source(path, raw)


def cmd_rotation(args: argparse.Namespace) -> int:
    subcmd = getattr(args, "rot_cmd", None)
    if subcmd == "reset":
        DEFAULT_ROTATION_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(DEFAULT_ROTATION_LOCK_PATH, "a+", encoding="utf-8") as lock_f:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
            try:
                state = _load_rotation_state()
                target_role = getattr(args, "role", None)
                if target_role:
                    state.setdefault("roles", {}).pop(target_role, None)
                else:
                    state["roles"] = {}
                write_json_atomic(DEFAULT_ROTATION_PATH, state)
                print(json.dumps({"reset": target_role or "all", "file": str(DEFAULT_ROTATION_PATH)}, ensure_ascii=False))
                return 0
            finally:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)

    pools_path = resolve_pools_path(getattr(args, "pools", None))
    cooldowns = load_cooldowns(DEFAULT_COOLDOWN_PATH)
    use_pacing = use_quota = not getattr(args, "no_quota", False)
    pools, quotas, source = routing_inputs(pools_path, dashboard=args.dashboard,
                                            cache_only=args.cache_only, use_quota=use_quota)
    use_quota = use_quota or routing.has_account_quotas(quotas)
    window_min = float(getattr(args, "window_min", ROTATION_DEFAULT_WINDOW_MIN) or ROTATION_DEFAULT_WINDOW_MIN)
    steps = max(1, min(30, int(getattr(args, "steps", 8) or 8)))
    raw_state = _load_rotation_state()
    active_counts = _fetch_active_ao_counts()
    now = time.time()
    window_sec = max(60.0, window_min * 60.0)

    roles = [args.role] if getattr(args, "role", None) else list(pools.keys())
    out: dict[str, Any] = {
        **source,
        "unattributed_active": active_counts.get("unattributed", 0),
        "formula": "score = effective_weight / (1 + bucket_used + bucket_active)",
        "window_minutes": window_min,
        "state_file": str(DEFAULT_ROTATION_PATH),
        "roles": {},
    }

    for r in roles:
        if r not in pools:
            print(f"Error: unknown role '{fp.redact_error(r)}'", file=sys.stderr)
            return 2
        sim_state = json.loads(json.dumps(raw_state))
        rstate = sim_state.setdefault("roles", {}).setdefault(r, {})
        rstate["events"] = _prune_role_events(rstate, now, window_sec)

        rows, _ = _rotation_rows(pools[r], rstate["events"], active_counts, quotas if use_quota else {},
                                 now, use_pacing, cooldowns=cooldowns)
        snap = []
        for row in rows:
            e = row["entry"]
            if not e.get("enabled", True):
                continue
            m = e["model"]
            prov = quota_provider_for_entry(e)
            qview = routing.quota(e, prov, quotas) if use_quota else {}
            qpct = qview.get("remaining_pct") if use_quota else None
            skip = row["skip_reason"]
            w, u, a = row["weight"], row["used_in_window"], row["active_running"]
            pacing = _public_pacing(row["pacing"])
            _, boost_meta = apply_surplus_boost(e, qview, r, now=now, use_pacing=use_pacing)
            boost_preview = _boost_preview_tag(prov, e, boost_meta)
            raw_effort = e.get("effort")
            effort_val = raw_effort.strip() if isinstance(raw_effort, str) and raw_effort.strip() else None
            raw_channel = e.get("channel")
            channel_val = raw_channel.strip() if isinstance(raw_channel, str) and raw_channel.strip() else None
            snap.append({
                **routing.public_binding(e),
                "model": m,
                "provider": prov,
                "channel": channel_val,
                "effort": effort_val,
                "fast": bool(e.get("fast", False)),
                "weight": w,
                "used": u,
                "active": a,
                "score": round(row["score"], 3),
                "bucket_used": row["bucket_used"], "bucket_active": row["bucket_active"],
                "effective_weight": round(row["effective_weight"], 6),
                "quota_pct": qpct,
                "quota_state": qview.get("quota_state") if use_quota else None,
                "routing_effect": qview.get("routing_effect") if use_quota else None,
                "eligible": skip is None,
                "recommendation_eligible": qview.get("recommendation_eligible", skip is None),
                "skip_reason": skip,
                "pacing": {
                    "state": pacing["state"],
                    "surplus_pct": pacing["surplus_pct"],
                    "days_left": pacing["days_left"],
                    "score_delta": pacing["score_delta"],
                    **{key: pacing[key] for key in ("rho", "mult", "burst_mult")},
                    "boost_preview": boost_preview,
                    "deficit_guard_disabled": pacing["deficit_guard_disabled"],
                    **({"label": "免保护"} if "免保护" in pacing["label"] else {}),
                },
                "_pace_label": pacing["label"].replace("盈余", "↑升档") if boost_preview else pacing["label"],
            })

        # Simulate next N picks without mutating disk state
        preview: list[dict[str, Any]] = []
        for step_i in range(1, steps + 1):
            try:
                chosen, _, _, _, meta = _select_candidate_unlocked(
                    pools, r, set(), set(), cooldowns,
                    quotas=quotas, use_quota=use_quota, use_pacing=use_pacing, use_rotation=True,
                    window_minutes=window_min, rotation_state=sim_state,
                    active_counts=active_counts, now=now,
                )
            except RuntimeError:
                break
            preview.append({
                **routing.public_binding(chosen),
                "channel": chosen["channel"],
                "step": step_i,
                "model": chosen["model"],
                "provider": quota_provider_for_entry(chosen),
                "score": meta.get("chosen_score"),
                "used_before": meta.get("chosen_used_in_window"),
                "quota_pct": meta.get("chosen_remaining_pct"),
                "quota_state": routing.quota(chosen, quota_provider_for_entry(chosen), quotas).get("quota_state"),
                "routing_effect": routing.quota(chosen, quota_provider_for_entry(chosen), quotas).get("routing_effect"),
                "tie_band_size": len(meta.get("tier_top_band") or []),
            })
            rot_model = str(meta.get("base_model") or chosen["model"])
            _record_rotation(rstate, rstate["events"], chosen, rot_model, round(now, 3))

        out["roles"][r] = {"current": [{k: v for k, v in item.items() if k != "_pace_label"} for item in snap], "next_picks": preview, "_snap_with_labels": snap}

    if getattr(args, "json", False):
        clean_out = {
            **out,
            "roles": {
                r: {"current": d["current"], "next_picks": d["next_picks"]}
                for r, d in out["roles"].items()
            },
        }
        print(json.dumps(clean_out, indent=2, ensure_ascii=False))
        return 0

    print(f"Rotation formula: score = effective_weight / (1 + bucket_used({window_min:g}m) + bucket_active)")
    for r, data in out["roles"].items():
        print(f"\n[{r}]")
        for it in data["_snap_with_labels"]:
            q_s = f"{it['quota_pct']:5.1f}%" if it["quota_pct"] is not None else "    -"
            flag = f"SKIP({it['skip_reason']})" if not it["eligible"] else "ready"
            p_lbl = it.get("_pace_label") or "-"
            print(
                f"  - {it['model']:<28} w={it['weight']:<3g} used={it['used']:<2} act={it['active']:<2} "
                f"score={it['score']:>5g}  quota={q_s}  pace={p_lbl:<20} {flag}"
            )
        seq = " -> ".join(f"{p['step']}.{p['model']}(s={p['score']:g})" for p in data["next_picks"])
        print(f"  Next {len(data['next_picks'])}: {seq or '(none)'}")
    return 0


def main() -> int:
    if sys.argv[1:2] == ["_run-codebuddy-job"]:
        runner = argparse.ArgumentParser(prog="ao-pool _run-codebuddy-job")
        runner.add_argument("--job-file", type=pathlib.Path, required=True)
        return cmd_run_codebuddy_job(runner.parse_args(sys.argv[2:]))
    parser = argparse.ArgumentParser(prog="ao-pool", description="Orchestrator 多渠道模型池路由（能力-窗口使用轮转 + 实时余量优先）、一键标准 AO 会话派发与限额冷却")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pacing = sub.add_parser("pacing", help="查看配速配置或创建默认模板")
    choice = p_pacing.add_mutually_exclusive_group()
    choice.add_argument("--show", action="store_true", help="输出生效配置")
    choice.add_argument("--init", action="store_true", help="创建默认配置")
    choice.add_argument("--disable", action="store_true", help="关闭配速")
    choice.add_argument("--enable", action="store_true", help="开启配速")
    choice.add_argument("--set-rho-max", type=float, help="设置倍率上限并迁移为 v2")
    choice.add_argument("--downgrade-v1", action="store_true", help="移除倍率上限并恢复 v1")
    p_pacing.add_argument("--force", action="store_true", help="配合 --init 覆盖已有配置")
    p_pacing.add_argument("--disable-deficit", action="append", type=_provider_list, default=[],
                          metavar="PROVIDER", help="关闭指定渠道降速保护，可重复或逗号分隔")
    p_pacing.add_argument("--enable-deficit", action="append", type=_provider_list, default=[],
                          metavar="PROVIDER", help="开启指定渠道降速保护，可重复或逗号分隔")
    p_pacing.set_defaults(func=cmd_pacing)

    p_quota = sub.add_parser("quota", help="查看/刷新各渠道实时剩余额度（MiniMax/Kimi/Codex/agy/百炼/WorkBuddy）或手动校准")
    p_quota.add_argument("--refresh", action="store_true", help="强制绕过缓存实时刷新全部渠道")
    p_quota.add_argument("--provider", dest="provider_filter", action="append", help="仅刷新/查看指定渠道（可重复；agy 两桶同代）")
    p_quota.add_argument("--no-agy", action="store_true", help="跳过 agy 刷新，仅刷新高速 HTTP/CLI 渠道")
    p_quota.add_argument("--json", action="store_true", help="JSON 输出")
    q_sub = p_quota.add_subparsers(dest="quota_cmd")
    p_qset = q_sub.add_parser("set", help="手动校准渠道剩余百分比（绑定当前路由身份）")
    p_qset.add_argument("provider", help="渠道名（如 codebuddy、bailian）")
    p_qset.add_argument("percent", type=float, help="剩余百分比（0~100）")
    p_qset.add_argument("--hours", type=float, default=24.0, help="有效小时数（绑定身份可 0 不过期；未绑定必须 (0,24]）")
    p_qset.set_defaults(func=cmd_quota)
    p_qclr = q_sub.add_parser("clear", help="清除手动校准值")
    p_qclr.add_argument("provider", nargs="?", help="渠道名")
    p_qclr.add_argument("--all", action="store_true", help="清除全部手动校准")
    p_qclr.set_defaults(func=cmd_quota)
    p_qfp = q_sub.add_parser("fingerprint", help="只读查看各渠道当前/缓存身份指纹（read_only，不建盐、不抓取）")
    p_qfp.add_argument("--json", action="store_true", help="JSON 输出")
    p_qfp.set_defaults(func=cmd_quota)
    p_qov = q_sub.add_parser("override", help="手动校准的持久暂停与重新绑定确认")
    ov_sub = p_qov.add_subparsers(dest="override_cmd", required=True)
    p_ovs = ov_sub.add_parser("suspend", help="暂停指定渠道校准（落盘 state=suspended）")
    p_ovs.add_argument("--provider", required=True, help="渠道名")
    p_ovs.add_argument("--reason", help="暂停原因（如 session_signal）")
    p_ovs.set_defaults(func=cmd_quota)
    p_ovc = ov_sub.add_parser("confirm", help="以当前身份/信号重新绑定激活校准")
    p_ovc.add_argument("provider", help="渠道名")
    p_ovc.set_defaults(func=cmd_quota)
    p_quota.set_defaults(func=cmd_quota)

    p_rot = sub.add_parser("rotation", help="查看窗口轮转得分（额度桶有效权重 / (1 + 窗口派单 + 在跑并发)）与后续轮转预览，或重置窗口计数")
    p_rot.add_argument("--pools", help="自定义 MODEL-POOLS.json 路径")
    p_rot.add_argument("--role", help="仅查看指定角色池")
    p_rot.add_argument("--steps", type=int, default=8, help="预览接下来 N 次派发顺序（默认 8）")
    p_rot.add_argument("--window-min", type=float, default=ROTATION_DEFAULT_WINDOW_MIN, help="滑动统计窗口分钟数（默认 60）")
    p_rot.add_argument("--no-quota", action="store_true", help="不读取实时余量")
    p_rot.add_argument("--dashboard", action="store_true", help="Read daemon quota snapshot only")
    p_rot.add_argument("--cache-only", action="store_true", help="不触发任何配额抓取，仅用缓存取值（仍统计本地 AO 在跑会话）")
    p_rot.add_argument("--json", action="store_true", help="JSON 输出")
    r_sub = p_rot.add_subparsers(dest="rot_cmd")
    p_rreset = r_sub.add_parser("reset", help="重置滑动窗口使用计数")
    p_rreset.add_argument("--role", help="仅重置指定角色池（省略则重置全部）")
    p_rreset.set_defaults(func=cmd_rotation)
    p_rot.set_defaults(func=cmd_rotation)

    p_list = sub.add_parser("list", help="列出模型池、窗口轮转分、实时余量与冷却状态")
    p_list.add_argument("--pools", help="自定义 MODEL-POOLS.json 路径")
    p_list.add_argument("--role", help="仅查看指定角色池")
    p_list.add_argument("--window-min", type=float, default=ROTATION_DEFAULT_WINDOW_MIN, help="滑动统计窗口分钟数（默认 60）")
    p_list.add_argument("--no-quota", action="store_true", help="不读取实时余量")
    p_list.add_argument("--json", action="store_true", help="JSON 输出")
    p_list.add_argument("--schema", action="store_true", help="输出含模型能力的模型池 JSON")
    p_list.set_defaults(func=cmd_list)

    p_pick = sub.add_parser("pick", help="按额度桶与模型两级权重轮转")
    p_pick.add_argument("--role", required=True, help="角色池名：worker | reviewer | planner")
    p_pick.add_argument("--pools", help="自定义 MODEL-POOLS.json 路径")
    p_pick.add_argument("--exclude-model", action="append", help="排除指定模型 ID（可重复）")
    p_pick.add_argument("--exclude-family", action="append", help="排除指定模型家族（可重复，用于异源审查）")
    p_pick.add_argument("--window-min", type=float, default=ROTATION_DEFAULT_WINDOW_MIN, help="滑动统计窗口分钟数（默认 60）")
    p_pick.add_argument("--peek", action="store_true", help="仅预览本次命中结果，不计入窗口使用次数")
    p_pick.add_argument("--no-rotate", action="store_true", help="禁用窗口轮转，退回静态权重分层")
    p_pick.add_argument("--no-quota", action="store_true", help="禁用余量感知")
    p_pick.add_argument("--json", action="store_true", help="JSON 输出")
    p_pick.add_argument("--account", help="指定账号键或唯一别名")
    p_pick.set_defaults(func=cmd_pick)

    p_spawn = sub.add_parser("spawn", help="按角色池轮转抽签（额度桶与模型两级权重）并创建 AO 会话")
    p_spawn.add_argument("--role", required=True, help="角色池名：worker | reviewer | planner")
    p_spawn.add_argument("--project", help="AO 项目 ID（默认读取 AO_PROJECT_ID）")
    p_spawn.add_argument("--name", required=True, help="AO 侧边栏显示的会话名")
    p_spawn.add_argument("--prompt", help="初始任务 prompt")
    p_spawn.add_argument("--prompt-file", help="从文件读取初始任务 prompt")
    p_spawn.add_argument("--base", help="起始分支（可选）")
    p_spawn.add_argument("--branch", help="新工作树分支名（可选）")
    p_spawn.add_argument("--parent-session", help="主控会话 ID（默认读取 AO_SESSION_ID）")
    p_spawn.add_argument("--client-request-id", help="幂等请求 ID（可选）")
    p_spawn.add_argument("--pools", help="自定义 MODEL-POOLS.json 路径")
    p_spawn.add_argument("--exclude-model", action="append", help="排除指定模型 ID（可重复）")
    p_spawn.add_argument("--exclude-family", action="append", help="排除指定模型家族（可重复，用于异源审查）")
    p_spawn.add_argument("--window-min", type=float, default=ROTATION_DEFAULT_WINDOW_MIN, help="滑动统计窗口分钟数（默认 60）")
    p_spawn.add_argument("--no-rotate", action="store_true", help="禁用窗口轮转，退回静态权重分层")
    p_spawn.add_argument("--no-quota", action="store_true", help="禁用余量感知")
    p_spawn.add_argument("--no-watchdog", action="store_true", help="禁用自动挂载外部活性 Watchdog")
    p_spawn.add_argument("--cold-start-minutes", type=float, default=WATCHDOG_DEFAULT_COLD_START_MIN, help="Watchdog 冷启动 0-turn 判定阈值（默认 5 分钟）")
    p_spawn.add_argument("--stall-minutes", type=float, default=WATCHDOG_DEFAULT_STALL_MIN, help="Watchdog 中途静默无事件阈值（默认 20 分钟；有新事件推进绝不打断）")
    p_spawn.add_argument("--idle-grace-seconds", type=float, default=WATCHDOG_DEFAULT_IDLE_GRACE_SEC, help="Watchdog 停机未回报缓冲秒数（默认 90 秒）")
    p_spawn.add_argument("--dry-run", action="store_true", help="仅模拟抽签与参数组装，不实际创建会话且不消耗窗口计数")
    p_spawn.add_argument("--account", help="指定账号键或唯一别名")
    p_spawn.add_argument("--json", action="store_true")
    p_spawn.set_defaults(func=cmd_spawn)

    p_wd = sub.add_parser("watchdog", help="管理只读活性 Watchdog（daemon / ls / stop / start）")
    wd_sub = p_wd.add_subparsers(dest="wd_cmd", required=True)
    p_wd_d = wd_sub.add_parser("daemon", help="管理全局单实例 Watchdog 守护与 macOS launchd 保活")
    p_wd_d.add_argument("daemon_action", choices=["status", "start", "stop", "install-launchd", "uninstall-launchd"], nargs="?", default="status")
    p_wd_d.add_argument("--cold-start-minutes", type=float, default=WATCHDOG_DEFAULT_COLD_START_MIN)
    p_wd_d.add_argument("--stall-minutes", type=float, default=WATCHDOG_DEFAULT_STALL_MIN)
    p_wd_d.add_argument("--idle-grace-seconds", type=float, default=WATCHDOG_DEFAULT_IDLE_GRACE_SEC)
    p_wd_d.add_argument("--waiting-grace-seconds", type=float, default=WATCHDOG_DEFAULT_WAITING_GRACE_SEC)
    p_wd_d.add_argument("--poll-seconds", type=float, default=WATCHDOG_GLOBAL_POLL_SEC)
    p_wd_d.add_argument("--json", action="store_true", help="JSON 输出")
    p_wd_d.set_defaults(func=cmd_watchdog)

    p_wd_ls = wd_sub.add_parser("ls", help="查看全局与单任务 Watchdog 状态")
    p_wd_ls.add_argument("--json", action="store_true", help="JSON 输出")
    p_wd_ls.set_defaults(func=cmd_watchdog)

    p_wd_stop = wd_sub.add_parser("stop", help="停止指定或全部单任务 Watchdog")
    p_wd_stop.add_argument("worker", nargs="?", help="目标 worker 会话 ID")
    p_wd_stop.add_argument("--all", action="store_true", help="停止全部单任务 Watchdog")
    p_wd_stop.set_defaults(func=cmd_watchdog)

    p_wd_start = wd_sub.add_parser("start", help="为已有 worker 会话手动挂载只读 Watchdog")
    p_wd_start.add_argument("--worker", required=True, help="目标 worker 会话 ID")
    p_wd_start.add_argument("--parent", help="主控会话 ID（默认读取 AO_SESSION_ID 或按 --project 自动发现）")
    p_wd_start.add_argument("--project", help="AO 项目 ID（用于自动发现活跃主控）")
    p_wd_start.add_argument("--cold-start-minutes", type=float, default=WATCHDOG_DEFAULT_COLD_START_MIN)
    p_wd_start.add_argument("--stall-minutes", type=float, default=WATCHDOG_DEFAULT_STALL_MIN)
    p_wd_start.add_argument("--idle-grace-seconds", type=float, default=WATCHDOG_DEFAULT_IDLE_GRACE_SEC)
    p_wd_start.set_defaults(func=cmd_watchdog)

    p_watch = sub.add_parser("_watch", help=argparse.SUPPRESS)
    p_watch.add_argument("--worker", required=True)
    p_watch.add_argument("--parent", required=True)
    p_watch.add_argument("--cold-start-minutes", type=float, default=WATCHDOG_DEFAULT_COLD_START_MIN)
    p_watch.add_argument("--stall-minutes", type=float, default=WATCHDOG_DEFAULT_STALL_MIN)
    p_watch.add_argument("--idle-grace-seconds", type=float, default=WATCHDOG_DEFAULT_IDLE_GRACE_SEC)
    p_watch.add_argument("--poll-seconds", type=float, default=WATCHDOG_DEFAULT_POLL_SEC)
    p_watch.add_argument("--max-hours", type=float, default=WATCHDOG_DEFAULT_MAX_HOURS)
    p_watch.set_defaults(func=cmd__watch)

    p_wglob = sub.add_parser("_watch-global", help=argparse.SUPPRESS)
    p_wglob.add_argument("--cold-start-minutes", type=float, default=WATCHDOG_DEFAULT_COLD_START_MIN)
    p_wglob.add_argument("--stall-minutes", type=float, default=WATCHDOG_DEFAULT_STALL_MIN)
    p_wglob.add_argument("--idle-grace-seconds", type=float, default=WATCHDOG_DEFAULT_IDLE_GRACE_SEC)
    p_wglob.add_argument("--waiting-grace-seconds", type=float, default=WATCHDOG_DEFAULT_WAITING_GRACE_SEC)
    p_wglob.add_argument("--poll-seconds", type=float, default=WATCHDOG_GLOBAL_POLL_SEC)
    p_wglob.set_defaults(func=cmd__watch_global)

    p_accounts = sub.add_parser("accounts", help="查看和维护 AO 执行账号与配额账号关联")
    p_accounts.add_argument("action", choices=("link", "unlink", "links"))
    p_accounts.add_argument("--channel", choices=tuple(routing.REGISTRY))
    p_accounts.add_argument("--ao-account", "--ao-account-key")
    p_accounts.add_argument("--quota-account", "--quota-account-key")
    p_accounts.add_argument("--json", action="store_true")
    p_accounts.set_defaults(func=cmd_accounts)

    p_cd = sub.add_parser("cooldown", help="将限流/额度耗尽的模型标记为临时冷却")
    p_cd.add_argument("--model", required=True, help="模型 ID")
    p_cd.add_argument("--minutes", type=float, default=30.0, help="冷却分钟数（默认 30）")
    p_cd.add_argument("--reason", default="rate_limit", help="冷却原因")
    p_cd.set_defaults(func=cmd_cooldown)

    p_clr = sub.add_parser("clear-cooldown", help="清除模型冷却状态")
    p_clr.add_argument("--model", help="要清除的模型 ID")
    p_clr.add_argument("--all", action="store_true", help="清除全部冷却")
    p_clr.set_defaults(func=cmd_clear_cooldown)

    for command in (p_cd, p_clr, p_qset, p_qclr):
        command.add_argument("--account", help="选择实际账号")
    for command in (p_cd, p_clr):
        command.add_argument("--pools", help="读取模型所属来源")
    args = parser.parse_args()
    if args.cmd == "pacing" and args.force and not args.init:
        p_pacing.error("--force requires --init")
    try:
        return args.func(args)
    except (ValueError, OSError) as exc:
        code = str(exc)
        if not re.fullmatch("[A-Z_]+", code):
            code = "INVALID_ROUTING_INPUT"
        print(json.dumps({"error": code}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
