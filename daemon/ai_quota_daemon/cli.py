"""CLI entrypoints for ai-quota-daemon."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
from typing import Any, Sequence

from .account_login import cleanup_unregistered_login_slot, complete_login, login_browser, login_terminal
from .account_runtime import RevocationError, account_command
from .config import (
    DaemonConfigError,
    config_path,
    load_daemon_config,
    parse_provider_assignment,
    reset_daemon_config,
    update_daemon_config,
)
from .credentials import get_config_dir, resolve_home
from .runner import default_plugins, filter_plugins, run_daemon, run_refresh, update_auto_refresh_metadata
from .scheduler import is_auto_refresh_enabled, is_screen_locked, set_auto_refresh_enabled
from .store import RefreshLockedError, acquire_refresh_lock, daemon_log_path, load_snapshot, snapshot_path

DEFAULT_LAUNCHD_LABEL = "tech.luban.ai-quota-daemon"


def resolve_daemon_executable(explicit_exe: str | None = None) -> str:
    if explicit_exe:
        return str(Path(explicit_exe).expanduser().resolve())
    which_hit = shutil.which("ai-quota-daemon")
    if which_hit:
        return str(Path(which_hit).resolve())
    candidate = Path(__file__).resolve().parent.parent / "ai-quota-daemon"
    if candidate.exists():
        return str(candidate)
    return str(Path(sys.argv[0]).resolve())


def build_launchd_plist(
    *,
    label: str = DEFAULT_LAUNCHD_LABEL,
    executable: str | None = None,
    home: Path | None = None,
) -> bytes:
    exe = resolve_daemon_executable(executable)
    log_path = str(daemon_log_path(home))
    plist_obj: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": [exe, "run"],
        "ProcessType": "Standard",
        "EnvironmentVariables": {
            "PATH": f"{resolve_home(home)}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "KeepAlive": True,
        "RunAtLoad": True,
        "Umask": 63,
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
    }
    return plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True)


def launchd_plist_path(home: Path | None = None, label: str = DEFAULT_LAUNCHD_LABEL) -> Path:
    return resolve_home(home) / "Library" / "LaunchAgents" / f"{label}.plist"


def _format_channel_line(ch: dict[str, Any]) -> str:
    if not ch.get("detected"):
        return f"- {ch['id']} ({ch['name']}): not_configured"
    gauges_txt = ", ".join(
        f"{g['period']}={g['remaining_pct']}%"
        + (f" (reset {g['resets_at']})" if g.get("resets_at") else "")
        for g in ch.get("gauges") or []
    )
    credits = ch.get("credits")
    cred_txt = (
        f" | credits {credits['remaining']}/{credits['total']} {credits['unit']}"
        if isinstance(credits, dict)
        else ""
    )
    err_txt = f" [{ch['error_code']}]" if ch.get("error_code") else ""
    return f"- {ch['id']} ({ch['name']}): {ch['status']}{err_txt} | {gauges_txt or 'no gauges'}{cred_txt}"


def _cmd_refresh_now(args: argparse.Namespace) -> int:
    try:
        snap = run_refresh(
            provider_filter=args.provider,
            account=args.account,
            stream=args.stream,
            lock_timeout=0.0,
        )
    except RefreshLockedError as exc:
        if args.stream:
            sys.stdout.write(json.dumps({"event": "error", "error": "locked", "message": str(exc)}) + "\n")
            sys.stdout.flush()
        elif args.json:
            sys.stdout.write(json.dumps({"error": "locked", "message": str(exc)}) + "\n")
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 2
    except RevocationError as exc:
        if args.stream or args.json:
            print(json.dumps({"event": "error", "error": exc.code, "message": str(exc)}, ensure_ascii=False))
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 2
    except (ValueError, TypeError, OSError) as exc:
        if args.account is not None and (args.json or args.stream):
            error = str(exc) if str(exc) in (
                "unsupported", "account_missing", "registry_invalid", "source_missing",
                "source_unavailable", "timeout", "parse", "isolation_unverified",
                "identity_unknown", "identity_conflict",
                "revocation_snapshot_failed", "revocation_failed", "revocation_registry_failed",
            ) else "invalid_request"
            print(json.dumps({"event": "error", "error": error}))
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 2

    if args.stream:
        return 0
    if args.json:
        sys.stdout.write(json.dumps(snap.to_dict(), ensure_ascii=False, indent=2) + "\n")
        return 0
    sys.stdout.write(f"Snapshot updated at {snap.generated_at} -> {snapshot_path()}\n")
    targets = None
    if args.account is not None and args.provider:
        plugin, = filter_plugins(default_plugins(), args.provider)
        provider = args.provider.strip().casefold()
        targets = (provider,) if provider in plugin.channel_ids else plugin.channel_ids
    for ch in snap.to_dict()["channels"]:
        if args.account is not None:
            if targets and ch["id"] not in targets:
                continue
            selected = next((row for row in ch.get("accounts", [])
                             if row["account_key"] == args.account
                             or (args.account == "default" and row["is_default"])), None)
            if not selected:
                continue
            ch.update(selected)
        sys.stdout.write(_format_channel_line(ch) + "\n")
    return 0


def _cmd_accounts(args: argparse.Namespace) -> int:
    try:
        plugin, = filter_plugins(default_plugins(), args.provider)
        if args.action == "login":
            if args.method == "terminal":
                result = login_terminal(
                    plugin,
                    resolve_home(),
                    resolve_daemon_executable(),
                    alias=args.alias,
                )
            else:
                result = login_browser(plugin, resolve_home(), alias=args.alias)
        elif args.action == "complete-login" and args.cleanup_unregistered:
            cleaned = cleanup_unregistered_login_slot(
                resolve_home(), plugin.provider_id, Path(args.slot or "").expanduser(),
            )
            result = {
                "provider_id": plugin.provider_id,
                "accounts": [],
                "accounts_error": None,
                "cleanup_unregistered": cleaned,
            }
        elif args.action == "complete-login":
            result = complete_login(plugin, resolve_home(), args.slot, alias=args.alias)
        elif args.action in ("list", "add"):
            result = account_command(
                plugin,
                resolve_home(),
                args.action,
                args.account,
                args.alias,
                codex_home=args.codex_home,
                gemini_dir=args.gemini_dir,
            )
        else:
            with acquire_refresh_lock():
                result = account_command(
                    plugin,
                    resolve_home(),
                    args.action,
                    args.account,
                    args.alias,
                    codex_home=args.codex_home,
                    gemini_dir=args.gemini_dir,
                )
    except RefreshLockedError:
        result = {"accounts": [], "accounts_error": "locked"}
    except (ValueError, TypeError, OSError) as exc:
        error = str(exc) if str(exc) in (
            "registry_invalid", "parse", "revocation_snapshot_failed",
            "revocation_failed", "revocation_registry_failed",
            "isolation_unverified", "identity_conflict", "identity_unknown",
            "invalid_codex_home", "invalid_gemini_dir", "forbidden_path", "source_missing",
            "source_unavailable", "auth_blocked", "timeout",
            "account_missing", "invalid_alias", "unsupported",
            "login_cancelled", "login_failed", "launch_failed",
        ) else "invalid_request"
        result = {"accounts": [], "accounts_error": error}
    failed = "provider_id" not in result or (args.action != "list" and result["accounts_error"])
    if args.action == "complete-login" and not args.json:
        text = result.get("message") or (result.get("accounts_error") if failed else "账号登录并登记成功")
        stream = sys.stderr if failed else sys.stdout
        stream.write(f"{text}\n")
        return 2 if failed else 0
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 2 if failed else 0


def _cmd_status(args: argparse.Namespace) -> int:
    home = resolve_home()
    plugins = default_plugins()
    detect_map = {}
    for p in plugins:
        try:
            detect_map[p.provider_id] = bool(p.detect(home))
        except Exception:
            detect_map[p.provider_id] = False
    snap = load_snapshot()
    payload = {
        "config_dir": str(get_config_dir()),
        "snapshot_path": str(snapshot_path()),
        "auto_refresh": {
            "enabled": is_auto_refresh_enabled(),
            "screen_locked": is_screen_locked(),
        },
        "detected_providers": detect_map,
        "snapshot": snap.to_dict() if snap is not None else None,
    }
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    sys.stdout.write(
        f"auto_refresh={payload['auto_refresh']['enabled']} screen_locked={payload['auto_refresh']['screen_locked']}\n"
    )
    sys.stdout.write(f"detected={detect_map}\n")
    if snap is None:
        sys.stdout.write("snapshot: <none>\n")
    else:
        sys.stdout.write(f"snapshot generated_at={snap.generated_at}\n")
        for ch in snap.to_dict()["channels"]:
            sys.stdout.write(_format_channel_line(ch) + "\n")
    return 0


def _cmd_auto_refresh(args: argparse.Namespace) -> int:
    action = args.action
    if action == "on":
        res = set_auto_refresh_enabled(enabled=True)
    elif action == "off":
        res = set_auto_refresh_enabled(enabled=False)
    else:
        res = {"enabled": is_auto_refresh_enabled()}
    res_out = {**res, "screen_locked": is_screen_locked()}
    if action != "status":
        update_auto_refresh_metadata(None, screen_locked=res_out["screen_locked"])
    if args.json:
        sys.stdout.write(json.dumps(res_out, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(f"auto-refresh: {'on' if res_out['enabled'] else 'off'}\n")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    return run_daemon(once=bool(args.once))


def _cmd_config(args: argparse.Namespace) -> int:
    action = args.action
    try:
        if action == "reset":
            reset_daemon_config()
            sys.stdout.write("daemon-config.json reset to defaults\n")
        elif action == "set":
            timeouts: dict[str, float] = {}
            retries: dict[str, int] = {}
            lanes: dict[str, str] = {}
            for raw in args.timeout or []:
                key, value = parse_provider_assignment(raw, kind="timeout")
                timeouts[key] = value
            for raw in args.retry or []:
                key, value = parse_provider_assignment(raw, kind="retry")
                retries[key] = value
            for raw in args.lane or []:
                key, value = parse_provider_assignment(raw, kind="lane")
                lanes[key] = value
            if (
                args.fast_interval is None
                and args.slow_interval is None
                and not timeouts
                and not retries
                and not lanes
            ):
                sys.stderr.write(
                    "error: nothing to set; pass --fast-interval/--slow-interval/--timeout/--retry/--lane\n"
                )
                return 2
            update_daemon_config(
                fast_interval_sec=args.fast_interval,
                slow_interval_sec=args.slow_interval,
                provider_timeouts=timeouts,
                provider_retries=retries,
                provider_lanes=lanes,
            )
            sys.stdout.write("daemon-config.json updated (daemon hot-reloads; no restart needed)\n")
    except (DaemonConfigError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    effective = load_daemon_config()
    payload = {"path": str(config_path()), **effective.to_dict()}
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    sys.stdout.write(f"path: {payload['path']}\n")
    for key in ("fast_interval_sec", "slow_interval_sec"):
        if key in payload:
            sys.stdout.write(f"{key}: {payload[key]:g}\n")
    sys.stdout.write("polling_lanes:\n")
    for row in effective.polling_lanes:
        sys.stdout.write(f"  {row.id}: {row.name} ({row.interval_sec:g}s)\n")
    sys.stdout.write("provider_timeouts:\n")
    for key, value in payload["provider_timeouts"].items():
        sys.stdout.write(f"  {key}: {value:g}\n")
    sys.stdout.write("provider_retries:\n")
    for key, value in payload["provider_retries"].items():
        sys.stdout.write(f"  {key}: {value}\n")
    sys.stdout.write("provider_lanes:\n")
    for key, value in payload["provider_lanes"].items():
        sys.stdout.write(f"  {key}: {value}\n")
    return 0


def _cmd_install_launchd(args: argparse.Namespace) -> int:
    plist_bytes = build_launchd_plist(label=args.label, executable=args.executable)
    if args.dry_run:
        sys.stdout.write(plist_bytes.decode("utf-8"))
        return 0
    plist_file = launchd_plist_path(label=args.label)
    plist_file.parent.mkdir(parents=True, exist_ok=True)
    plist_file.write_bytes(plist_bytes)
    plist_file.chmod(0o644)
    uid = subprocess.run(["id", "-u"], capture_output=True, text=True, check=True).stdout.strip()
    domain = f"gui/{uid}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{args.label}"], capture_output=True)
    # launchd may still be retiring the previous job after bootout returns.
    for delay in (0, 0.25, 0.5, 1, 2, 3, 4):
        if delay:
            time.sleep(delay)
        cp = subprocess.run(["launchctl", "bootstrap", domain, str(plist_file)], capture_output=True, text=True)
        if cp.returncode != 5:
            break
    if cp.returncode != 0:
        sys.stderr.write(f"launchctl bootstrap failed: {cp.stderr.strip()}\n")
        return cp.returncode
    sys.stdout.write(f"Installed and loaded {plist_file}\n")
    return 0


def _cmd_uninstall_launchd(args: argparse.Namespace) -> int:
    plist_file = launchd_plist_path(label=args.label)
    if not args.dry_run:
        uid = subprocess.run(["id", "-u"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{args.label}"], capture_output=True)
    if plist_file.exists() and not args.dry_run:
        plist_file.unlink()
    sys.stdout.write(f"Uninstalled {plist_file}\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-quota-daemon")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ref = sub.add_parser("refresh-now", help="Refresh detected providers concurrently")
    p_ref.add_argument("--stream", action="store_true", help="Emit NDJSON progress events")
    p_ref.add_argument("--provider", help="Refresh only a single provider or channel")
    p_ref.add_argument("--account", help="Commit only this registered account")
    p_ref.add_argument("--json", action="store_true", help="Output final SnapshotV2 JSON")
    p_ref.set_defaults(func=_cmd_refresh_now)

    accounts = sub.add_parser("accounts", help="Inspect or manage independent local accounts")
    accounts.add_argument("action", choices=("list", "alias", "add", "remove", "default", "login", "complete-login"))
    accounts.add_argument("--provider", required=True)
    accounts.add_argument("--account")
    accounts.add_argument("--alias")
    accounts.add_argument("--method", choices=("browser", "terminal"), default="browser",
                          help="Login flow method for `accounts login`")
    accounts.add_argument("--slot", help="Managed login slot directory for `accounts complete-login`")
    accounts.add_argument("--cleanup-unregistered", action="store_true",
                          help="Safely clean a complete-login slot only when no active registration references it")
    accounts.add_argument("--codex-home", help="Explicit CODEX_HOME directory for isolated Codex account")
    accounts.add_argument("--gemini-dir", help="Explicit Gemini directory for isolated Antigravity account")
    accounts.add_argument("--json", action="store_true")
    accounts.set_defaults(func=_cmd_accounts)

    p_status = sub.add_parser("status", help="Show local detect state and snapshot summary")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=_cmd_status)

    p_ar = sub.add_parser("auto-refresh", help="Control or inspect background auto-refresh")
    p_ar.add_argument("action", choices=("on", "off", "status"))
    p_ar.add_argument("--json", action="store_true", help="Output JSON")
    p_ar.set_defaults(func=_cmd_auto_refresh)

    p_run = sub.add_parser("run", help="Run foreground polling daemon loop")
    p_run.add_argument("--once", action="store_true", help="Run one scheduled pass and exit")
    p_run.set_defaults(func=_cmd_run)

    p_cfg = sub.add_parser("config", help="Inspect or change hot-reloadable collection settings")
    p_cfg.add_argument("action", choices=("get", "set", "reset"))
    p_cfg.add_argument("--fast-interval", type=float, default=None,
                       help="Fast-lane poll interval in seconds (60-7200)")
    p_cfg.add_argument("--slow-interval", type=float, default=None,
                       help="Slow-lane poll interval in seconds (60-7200)")
    p_cfg.add_argument("--timeout", action="append", metavar="PROVIDER=SEC", default=None,
                       help="Per-provider timeout in seconds (5-180); repeatable")
    p_cfg.add_argument("--retry", action="append", metavar="PROVIDER=N", default=None,
                       help="Per-provider timeout retries (0-3); repeatable")
    p_cfg.add_argument("--lane", action="append", metavar="PROVIDER=LANE_ID", default=None,
                       help="Per-provider polling lane ID; repeatable")
    p_cfg.add_argument("--json", action="store_true", help="Output JSON")
    p_cfg.set_defaults(func=_cmd_config)

    p_inst = sub.add_parser("install-launchd", help="Install macOS LaunchAgent")
    p_inst.add_argument("--dry-run", action="store_true", help="Print plist XML without writing")
    p_inst.add_argument("--label", default=DEFAULT_LAUNCHD_LABEL)
    p_inst.add_argument("--executable", default=None)
    p_inst.set_defaults(func=_cmd_install_launchd)

    p_uninst = sub.add_parser("uninstall-launchd", help="Uninstall macOS LaunchAgent")
    p_uninst.add_argument("--dry-run", action="store_true", help="Print target path without removing")
    p_uninst.add_argument("--label", default=DEFAULT_LAUNCHD_LABEL)
    p_uninst.set_defaults(func=_cmd_uninstall_launchd)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
