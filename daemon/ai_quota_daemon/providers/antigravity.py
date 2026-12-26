"""Antigravity provider plugin: `agy -p /usage --output-format json` dual cards."""

from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
from typing import Any

from ..account_registry import (
    fingerprint,
    is_forbidden_ao_path,
    local_registry_path,
    make_claim_digest,
    new_member_entry,
    remove_managed_slot,
    resolve_locator_path,
)
from ..base import WEEK, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import find_executable, read_json_dict, sanitize_error_text
from ..schema import GaugeWindow, clamp_pct, to_utc_iso, utc_iso

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_AUTH_KEYWORDS = (
    "not logged in",
    "please log in",
    "login required",
    "unauthenticated",
    "sign in",
)
_UNKNOWN_FLAG_KEYWORDS = ("unknown flag", "unknown shorthand", "flag provided but not defined")
_TOKEN_RELATIVE_PATHS = tuple(
    Path(folder) / filename
    for folder in ("antigravity-cli", "antigravity-acp")
    for filename in ("antigravity-oauth-token-unified", "antigravity-oauth-token")
)
_LOG_EMAIL_RES = (
    re.compile(r"applyAuthResult:\s*email=([^\s,;]+)", re.IGNORECASE),
    re.compile(r"authenticated successfully as\s+([^\s,;]+)", re.IGNORECASE),
)
_MIN_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG")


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
        if not isinstance(bucket, dict) or bucket.get("disabled") is True:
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


def _reap_process(proc: subprocess.Popen[str]) -> None:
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


def _find_token_file(gemini_dir: Path) -> Path | None:
    for relative in _TOKEN_RELATIVE_PATHS:
        candidate = gemini_dir / relative
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def _jwt_payload(token: Any) -> dict[str, Any] | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _clean_identity_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().strip('"\'<>[](){}')
    return cleaned or None


def _read_token_identity(token_file: Path) -> tuple[str | None, str | None, bool]:
    data = read_json_dict(token_file)
    if data is None:
        return None, None, False
    direct_email = _clean_identity_text(data.get("id_token_email"))
    payload = _jwt_payload(data.get("id_token"))
    jwt_email = _clean_identity_text(payload.get("email")) if payload else None
    subject = _clean_identity_text(payload.get("sub")) if payload else None
    if direct_email and jwt_email and direct_email.casefold() != jwt_email.casefold():
        return None, None, True
    return direct_email or jwt_email, subject, False


def _log_emails(log_text: str) -> set[str]:
    found: set[str] = set()
    for pattern in _LOG_EMAIL_RES:
        for match in pattern.finditer(log_text):
            email = _clean_identity_text(match.group(1))
            if email:
                found.add(email.casefold())
    return found


def _canonical_agy_identity(
    token_file: Path | None, log_text: str,
) -> tuple[str | None, str | None, bool]:
    token_email, subject, token_conflict = _read_token_identity(token_file) if token_file is not None else (None, None, False)
    emails = _log_emails(log_text)
    if token_conflict or len(emails) > 1:
        return None, None, True
    log_email = next(iter(emails), None)
    if token_email and log_email and token_email.casefold() != log_email:
        return None, None, True
    email = (log_email or token_email or "").casefold() or None
    if email is None and subject is None:
        return None, None, True
    canonical_id = subject or email
    if canonical_id is None:
        return None, None, True
    return canonical_id, email if subject else None, False


def _agy_env(gemini_dir: Path | None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _MIN_ENV_KEYS if key in os.environ}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    if gemini_dir is not None:
        env.update({
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "true",
            "GEMINI_CLI_HOME": str(gemini_dir),
            "GEMINI_HOME": str(gemini_dir),
        })
    return env


def _run_isolated_agy(
    agy_bin: Path, gemini_dir: Path | None, timeout: float,
) -> dict[str, Any]:
    fd, raw_log = tempfile.mkstemp(prefix="ai-quota-agy-", suffix=".log")
    os.close(fd)
    log_path = Path(raw_log)
    os.chmod(log_path, 0o600)
    attempts = (
        ["--log-file", str(log_path), "--vmodule=http_helpers=2"],
        ["--log-file", str(log_path)],
        [],
    )
    proc: subprocess.Popen[str] | None = None
    try:
        for index, extra in enumerate(attempts):
            command = [str(agy_bin)]
            if gemini_dir is not None:
                command.append(f"--gemini_dir={gemini_dir}")
            command.extend([*extra, "--print", "/usage", "--output-format", "json"])
            try:
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd="/tmp",
                    env=_agy_env(gemini_dir),
                    start_new_session=True,
                )
                try:
                    out, err = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    _reap_process(proc)
                    proc = None
                    return {"error_code": "timeout"}
            except OSError:
                return {"error_code": "source_unavailable"}
            finally:
                if proc is not None and proc.poll() is None:
                    _reap_process(proc)
                    proc = None

            combined = _strip_ansi(f"{err}\n{out}").casefold()
            if proc.returncode != 0 and any(keyword in combined for keyword in _UNKNOWN_FLAG_KEYWORDS):
                if index + 1 < len(attempts):
                    proc = None
                    continue
                return {"error_code": "source_unavailable"}
            log_text = ""
            try:
                if log_path.is_file():
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            if proc.returncode != 0:
                if any(keyword in combined for keyword in _AUTH_KEYWORDS):
                    return {"error_code": "auth_blocked", "log_text": log_text}
                return {"error_code": "network", "log_text": log_text}
            payload = _extract_json_payload(out)
            buckets = _extract_buckets(payload) if payload is not None else None
            if buckets is None and payload is not None and isinstance(payload.get("response"), str):
                buckets = _parse_text_fallback(payload["response"])
            if buckets is None:
                buckets = _parse_text_fallback(out) or None
            return {"payload": payload, "buckets": buckets, "log_text": log_text, "error_code": None}
        return {"error_code": "source_unavailable"}
    finally:
        if proc is not None and proc.poll() is None:
            _reap_process(proc)
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass


def _probe_gemini_dir(agy_bin: Path, gemini_dir: Path, timeout: float, *, default_login: bool = False) -> dict[str, Any]:
    token_file = _find_token_file(gemini_dir)
    if token_file is None and not default_login:
        return {"consistent_identity": False, "error_code": "auth_blocked"}
    result = _run_isolated_agy(agy_bin, None if default_login else gemini_dir, timeout)
    if result.get("error_code"):
        return {"consistent_identity": False, "error_code": result["error_code"]}
    canonical_id, canonical_org, conflict = _canonical_agy_identity(token_file, result.get("log_text") or "")
    if conflict or canonical_id is None:
        return {"consistent_identity": False, "error_code": "identity_unknown"}
    buckets = result.get("buckets")
    if not isinstance(buckets, dict):
        return {"consistent_identity": False, "error_code": "parse"}
    channels = (
        _build_channel_from_buckets("agy-gemini", buckets, "gemini-weekly", "gemini-5h"),
        _build_channel_from_buckets("agy-claude", buckets, "3p-weekly", "3p-5h"),
    )
    gauges = {channel.id: channel.gauges for channel in channels}
    has_gauges = any(gauges.values())
    return {
        "consistent_identity": True,
        "claim_digest": make_claim_digest("antigravity", canonical_id, canonical_org),
        "account_fp8": fingerprint("antigravity", canonical_id, canonical_org or ""),
        "org_id": None,
        "org_name": None,
        "gauges_by_channel": gauges,
        "updated_at": utc_iso() if has_gauges else None,
        "error_code": None if has_gauges else "limits_missing",
    }


class AntigravityAccountAdapter:
    def check_isolation_canary(self, timeout: float, home: Path | None = None) -> tuple[bool, str | None]:
        if home is None:
            return False, "source_unavailable"
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return False, "source_missing"
        try:
            with tempfile.TemporaryDirectory(prefix="agy-canary-") as tmp_dir:
                canary_dir = Path(tmp_dir)
                os.chmod(canary_dir, 0o700)
                result = _run_isolated_agy(agy_bin, canary_dir, min(max(0.5, timeout), 5.0))
        except OSError:
            return False, "source_unavailable"
        payload = result.get("payload")
        if result.get("buckets") or (isinstance(payload, dict) and str(payload.get("status", "")).upper() == "SUCCESS"):
            return False, "isolation_unverified"
        if result.get("error_code") in ("auth_blocked", "timeout"):
            return True, None
        return False, result.get("error_code") or "isolation_unverified"

    def inspect_account(self, entry: dict[str, Any], home: Path, timeout: float) -> dict[str, Any]:
        return self.fetch_account(entry, home, timeout)

    def remove_account_cache(self, home: Path, locator: dict[str, Any]) -> None:
        remove_managed_slot(home, "antigravity", locator)

    def fetch_account(self, entry: dict[str, Any], home: Path, timeout: float) -> dict[str, Any]:
        target_dir = resolve_locator_path(entry["locator"], home)
        if target_dir is None or not target_dir.is_dir():
            return {"consistent_identity": False, "error_code": "identity_unknown"}
        default_login = entry["locator"].get("kind") == "gemini_default"
        if not default_login and _find_token_file(target_dir) is None:
            return {"consistent_identity": False, "error_code": "auth_blocked"}
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return {"consistent_identity": False, "error_code": "source_missing"}
        return _probe_gemini_dir(agy_bin, target_dir, timeout, default_login=default_login)

    def prepare_add(
        self, home: Path, spec: dict[str, Any], members: list[dict[str, Any]], timeout: float,
    ) -> tuple[list[dict[str, Any]], str | None, bool, str | None]:
        raw_dir = spec.get("gemini_dir")
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            return [], "invalid_gemini_dir", False, "无效的 Gemini 目录"
        target_path = Path(raw_dir).expanduser().resolve(strict=False)
        if is_forbidden_ao_path(target_path, home):
            return [], "forbidden_path", False, "禁止使用 ~/.ao/ 下的目录作为 AGY 账号目录"
        if not target_path.is_dir():
            return [], "source_missing", False, "指定的 Gemini 目录不存在"
        iso_ok, canary_err = self.check_isolation_canary(timeout, home=home)
        if not iso_ok:
            return [], canary_err or "isolation_unverified", False, "空 Gemini 目录隔离哨兵未通过"
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return [], "source_missing", False, "未找到 agy CLI"
        probed = _probe_gemini_dir(agy_bin, target_path, timeout, default_login=target_path == (home / ".gemini").resolve(strict=False))
        if not probed.get("consistent_identity"):
            return [], probed.get("error_code") or "identity_unknown", True, "AGY 身份核验未通过"

        default_path = (home / ".gemini").resolve(strict=False)
        existing_active = [m for m in members if m.get("state") != "account_missing"]
        existing_paths = {resolve_locator_path(m["locator"], home) for m in existing_active}
        matched = next(
            (m for m in existing_active if m.get("claim_digest") == probed["claim_digest"]),
            None,
        )
        adopt_existing = (
            matched
            if spec.get("adopt_isolated_slot")
            and target_path != default_path
            and matched is not None
            and matched["locator"].get("kind") == "gemini_default"
            else None
        )
        if (matched is not None and adopt_existing is None) or target_path in existing_paths:
            message = (
                "该账号已独立登记，无需重复添加"
                if spec.get("adopt_isolated_slot") and matched is not None
                and matched["locator"].get("kind") != "gemini_default"
                else "该账号或目录已登记"
            )
            return [], "identity_conflict", True, message

        to_add: list[dict[str, Any]] = []
        if not existing_active and target_path != default_path and default_path.is_dir():
            if not is_forbidden_ao_path(default_path, home):
                default_probe = _probe_gemini_dir(agy_bin, default_path, timeout, default_login=True)
                if default_probe.get("consistent_identity"):
                    if default_probe["claim_digest"] == probed["claim_digest"]:
                        if spec.get("adopt_isolated_slot"):
                            pass
                        elif spec.get("collapse_matching_default"):
                            return [
                                new_member_entry(
                                    source_kind="local_native",
                                    locator={"kind": "gemini_default"},
                                    org_id=None,
                                    org_name=None,
                                    account_fp8=default_probe["account_fp8"],
                                    claim_digest=default_probe["claim_digest"],
                                    identity_verified=True,
                                    is_default=True,
                                    alias=str(spec.get("alias") or ""),
                                    state="active",
                                )
                            ], None, True, None
                        else:
                            return [], "identity_conflict", False, "默认目录与指定目录返回相同规范身份，拒绝重复登记"
                    if default_probe["claim_digest"] != probed["claim_digest"]:
                        to_add.append(new_member_entry(
                            source_kind="local_native", locator={"kind": "gemini_default"},
                            org_id=None, org_name=None, account_fp8=default_probe["account_fp8"],
                            claim_digest=default_probe["claim_digest"], identity_verified=True,
                            is_default=True, alias="", state="active",
                        ))
                        to_add[-1]["_implicit_default_backfill"] = True
        locator = {"kind": "gemini_default"} if target_path == default_path else {"kind": "gemini_dir", "path": str(target_path)}
        is_default = bool(adopt_existing["is_default"]) if adopt_existing is not None else not existing_active and not to_add
        to_add.append(new_member_entry(
            source_kind="local_native", locator=locator, org_id=None, org_name=None,
            account_fp8=probed["account_fp8"], claim_digest=probed["claim_digest"],
            identity_verified=True, is_default=is_default,
            alias=str(spec.get("alias") or ""), state="active",
        ))
        if adopt_existing is not None:
            to_add[-1]["_adopt_target_key"] = adopt_existing["account_key"]
        return to_add, None, True, None


class AntigravityProvider(ProviderPlugin):
    account_adapter = AntigravityAccountAdapter()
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
    default_timeout = 75.0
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

    def account_capabilities(self, home: Path) -> dict[str, Any]:
        return {
            "quota_scope": "multi_isolated",
            "manage_mode": "local_registry",
            "isolation_verified": False,
            "supports_add_remove": True,
        }

    def detect(self, home: Path) -> bool:
        return local_registry_path(home, self.provider_id).exists() or find_executable("agy", home, env_var="AGY_BIN") is not None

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
