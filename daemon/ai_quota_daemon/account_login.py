"""Managed browser and terminal OAuth login flows for isolated local accounts."""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import subprocess
import threading
import time
from typing import Any

from .account_registry import (
    create_login_slot,
    is_forbidden_ao_path,
    is_managed_slot_path,
    load_local_members_locked,
    local_registry_lock,
    local_registry_path,
    managed_tmp_dir,
    public_member,
    read_local_members,
    remove_managed_slot,
    resolve_locator_path,
    safe_label,
)
from .account_runtime import account_command, format_capabilities
from .credentials import atomic_write_bytes, ensure_private_dir, find_executable, read_json_dict, resolve_home
from .runner import run_refresh
from .store import RefreshLockedError

LOGIN_PROVIDERS: tuple[str, ...] = ("codex", "antigravity")
LOGIN_METHODS: tuple[str, ...] = ("browser", "terminal")
DEFAULT_BROWSER_LOGIN_TIMEOUT = 300.0
_CODEX_STRIP_KEYS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_ACCESS_TOKEN",
    "CODEX_PROFILE",
    "CODEX_SQLITE_HOME",
)
_AGY_STORAGE_DIRS: tuple[str, ...] = ("antigravity", "antigravity-cli", "antigravity-acp")
_AGY_SIGNIN_DIRS: tuple[str, ...] = ("antigravity-cli", "antigravity")
_AGY_SIGNIN_FILES: tuple[str, ...] = (
    "antigravity-oauth-token-unified",
    "antigravity-oauth-token-unified-session",
    "antigravity-oauth-token",
)


def _cli_spec(provider_id: str) -> tuple[str, str, str] | None:
    if provider_id == "codex":
        return "codex", "CODEX_BIN", "Codex"
    if provider_id == "antigravity":
        return "agy", "AGY_BIN", "Antigravity"
    return None


def _base_result(plugin, home: Path, *, existing: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "provider_id": plugin.provider_id,
        **format_capabilities(plugin.account_capabilities(home)),
        "accounts": [public_member(m) for m in (existing or [])],
        "accounts_error": None,
    }


def build_login_command(provider_id: str, slot_dir: Path, method: str, cli_bin: Path) -> list[str]:
    """Build exact login CLI argv; for Antigravity `--gemini_dir=<slot>` must precede `login`."""
    if method not in LOGIN_METHODS:
        raise ValueError("unsupported")
    if provider_id == "codex":
        cmd = [str(cli_bin), "login"]
        if method == "terminal":
            cmd.append("--device-auth")
        return cmd
    if provider_id == "antigravity":
        # Top-level flag must appear before the `login` subcommand.
        cmd = [str(cli_bin), f"--gemini_dir={slot_dir}", "login"]
        if method == "terminal":
            cmd.append("--no-browser")
        return cmd
    raise ValueError("unsupported")


def build_login_env(
    provider_id: str,
    slot_dir: Path,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build subprocess environment preserving desktop browser vars while isolating credentials."""
    env = dict(os.environ if base_env is None else base_env)
    if provider_id == "codex":
        for key in list(env):
            if key in _CODEX_STRIP_KEYS or key.startswith("OPENAI_"):
                env.pop(key, None)
        env["CODEX_HOME"] = str(slot_dir)
        return env
    if provider_id == "antigravity":
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "true"
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        env["GEMINI_CLI_HOME"] = str(slot_dir)
        env["GEMINI_HOME"] = str(slot_dir)
        return env
    raise ValueError("unsupported")


def _onboarding_completed(path: Path) -> bool:
    data = read_json_dict(path)
    return isinstance(data, dict) and data.get("onboardingComplete") is True


def carry_agy_onboarding(device_gemini_dir: Path, slot_dir: Path, *, home: Path) -> list[str]:
    """Copy completed onboarding state only (never credentials) into an isolated AGY slot."""
    copied: list[str] = []
    if not device_gemini_dir.is_dir() or is_forbidden_ao_path(device_gemini_dir, home):
        return copied
    for subdir in _AGY_STORAGE_DIRS:
        src = device_gemini_dir / subdir / "cache" / "onboarding.json"
        if not _onboarding_completed(src):
            continue
        if is_forbidden_ao_path(src, home):
            continue
        dst = slot_dir / subdir / "cache" / "onboarding.json"
        if _onboarding_completed(dst):
            continue
        try:
            payload = src.read_bytes()
            ensure_private_dir(dst.parent)
            atomic_write_bytes(dst, payload, mode=0o600)
            copied.append(subdir)
        except OSError:
            continue
    return copied


def prepare_agy_login_slot(home: Path, slot_dir: Path) -> None:
    """Pre-create private AGY storage dirs and carry onboarding completion markers."""
    for subdir in _AGY_STORAGE_DIRS:
        ensure_private_dir(slot_dir / subdir)
    carry_agy_onboarding(resolve_home(home) / ".gemini", slot_dir, home=home)


def share_agy_signin_with_acp(slot_dir: Path) -> list[str]:
    """Symlink CLI/legacy sign-in files into antigravity-acp/ so both CLI and ACP share login state."""
    linked: list[str] = []
    acp_dir = slot_dir / "antigravity-acp"
    ensure_private_dir(acp_dir)
    for name in _AGY_SIGNIN_FILES:
        dst = acp_dir / name
        if dst.exists() or dst.is_symlink():
            continue
        src: Path | None = None
        for folder in _AGY_SIGNIN_DIRS:
            candidate = slot_dir / folder / name
            try:
                if candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_size > 0:
                    src = candidate
                    break
            except OSError:
                continue
        if src is None:
            continue
        try:
            os.symlink(src, dst)
            linked.append(name)
        except FileExistsError:
            continue
        except OSError:
            continue
    return linked


def build_terminal_login_script(
    provider_id: str,
    slot_dir: Path,
    cli_bin: Path,
    daemon_exe: str,
    *,
    alias: str = "",
    ai_quota_home: str | None = None,
) -> str:
    """Render a self-cleaning POSIX `.command` script with all values shell-quoted."""
    spec = _cli_spec(provider_id)
    if spec is None:
        raise ValueError("unsupported")
    _, _, display_name = spec
    q_slot = shlex.quote(str(slot_dir))
    q_cli = shlex.quote(str(cli_bin))
    q_daemon = shlex.quote(str(daemon_exe))
    q_provider = shlex.quote(provider_id)

    if provider_id == "codex":
        unset_args = " ".join(f"-u {shlex.quote(k)}" for k in _CODEX_STRIP_KEYS)
        login_line = f'env {unset_args} CODEX_HOME="$SLOT" {q_cli} login --device-auth'
    else:
        q_gemini_flag = shlex.quote(f"--gemini_dir={slot_dir}")
        login_line = (
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE=true "
            "AGY_CLI_DISABLE_AUTO_UPDATE=true "
            'GEMINI_CLI_HOME="$SLOT" '
            'GEMINI_HOME="$SLOT" '
            f"{q_cli} {q_gemini_flag} login --no-browser"
        )

    complete_parts: list[str] = []
    if ai_quota_home and ai_quota_home.strip():
        complete_parts.append(f"AI_QUOTA_HOME={shlex.quote(ai_quota_home.strip())}")
    complete_parts.extend([q_daemon, "accounts", "complete-login", "--provider", q_provider, "--slot", '"$SLOT"'])
    if alias:
        complete_parts.extend(["--alias", shlex.quote(alias)])
    complete_line = " ".join(complete_parts)
    safe_cleanup_line = " ".join([*complete_parts, "--cleanup-unregistered", ">/dev/null", "2>&1", "||", "true"])

    intro = f"正在为 AIQuotaHUD 登录新的 {display_name} 隔离账号。"
    hint = "可将下方链接复制到任意浏览器或无痕窗口完成登录，授权完成后将自动校验登记。"
    return "\n".join([
        "#!/bin/sh",
        "set -u",
        f"SLOT={q_slot}",
        'SCRIPT="$0"',
        "cleanup_slot() {",
        '  if [ -d "$SLOT" ] && [ ! -L "$SLOT" ]; then',
        '    rm -rf "$SLOT"',
        "  fi",
        "}",
        "pause_if_tty() {",
        "  if [ -t 0 ]; then",
        "    read -r _ || true",
        "  fi",
        "}",
        'trap \'cleanup_slot; rm -f "$SCRIPT"; exit 130\' HUP INT TERM',
        f"printf '\\n%s\\n' {shlex.quote(intro)}",
        f"printf '%s\\n\\n' {shlex.quote(hint)}",
        login_line,
        "STATUS=$?",
        'if [ "$STATUS" -ne 0 ]; then',
        "  cleanup_slot",
        "  printf '\\n%s\\n' '登录未完成或已取消，已清理临时目录。按回车键关闭窗口…'",
        "  pause_if_tty",
        '  rm -f "$SCRIPT"',
        '  exit "$STATUS"',
        "fi",
        "safe_cleanup_slot() {",
        f"  {safe_cleanup_line}",
        "}",
        'trap \'trap "" HUP INT TERM; safe_cleanup_slot; rm -f "$SCRIPT"; exit 130\' HUP INT TERM',
        "printf '\\n%s\\n' '登录完成，正在校验并登记账号，请稍候…'",
        complete_line,
        "REG_STATUS=$?",
        'if [ "$REG_STATUS" -ne 0 ]; then',
        "  safe_cleanup_slot",
        "  printf '\\n%s\\n' '账号校验或登记失败，已清理临时目录。按回车键关闭窗口…'",
        "  pause_if_tty",
        '  rm -f "$SCRIPT"',
        '  exit "$REG_STATUS"',
        "fi",
        'trap \'rm -f "$SCRIPT"\' HUP INT TERM',
        "printf '\\n%s\\n' '✅ 账号登录并添加成功，小窗已自动更新，可关闭此终端窗口。'",
        'rm -f "$SCRIPT"',
        "exit 0",
        "",
    ])


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            proc.terminate()
        except (AttributeError, OSError):
            pass
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            proc.kill()
        except (AttributeError, OSError):
            pass
    try:
        proc.wait(timeout=1.0)
    except (AttributeError, OSError, subprocess.TimeoutExpired):
        pass


def _find_open_executable(home: Path) -> Path | None:
    hit = shutil.which("open")
    if hit:
        cand = Path(hit)
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    found = find_executable("open", home)
    if found is not None:
        return found
    system_open = Path("/usr/bin/open")
    if system_open.is_file() and os.access(system_open, os.X_OK):
        return system_open
    return None


def _refresh_new_accounts(home: Path, provider_id: str, account_keys: list[str]) -> bool:
    if not account_keys:
        return False
    all_ok = True
    for key in account_keys:
        try:
            run_refresh(home, provider_filter=provider_id, account=key, lock_timeout=10.0)
        except (RefreshLockedError, ValueError, TypeError, OSError, RuntimeError):
            all_ok = False
    return all_ok


def cleanup_unregistered_login_slot(home: Path, provider: str, slot_path: Path) -> bool:
    resolved_home = resolve_home(home)
    if is_forbidden_ao_path(slot_path, resolved_home) or not is_managed_slot_path(slot_path, resolved_home, provider):
        return False
    slot_resolved = slot_path.expanduser().resolve(strict=False)
    registry_path = local_registry_path(resolved_home, provider)
    try:
        with local_registry_lock(registry_path):
            if registry_path.exists() or registry_path.is_symlink():
                _data, members = load_local_members_locked(registry_path, home=resolved_home)
                if any(
                    m.get("state") != "account_missing"
                    and resolve_locator_path(m.get("locator"), resolved_home) == slot_resolved
                    for m in members
                ):
                    return False
            return remove_managed_slot(resolved_home, provider, slot_path)
    except (ValueError, OSError, RuntimeError):
        return False


def complete_login(
    plugin,
    home: Path,
    slot: str | None,
    *,
    alias: str | None = None,
    adopt_isolated_slot: bool = True,
) -> dict[str, Any]:
    """Validate and register a completed managed login slot, then immediately refresh its quota."""
    resolved_home = resolve_home(home)
    provider = plugin.provider_id
    alias_val = "" if alias is None else alias
    existing, reg_err = read_local_members(resolved_home, provider)
    result = _base_result(plugin, resolved_home, existing=None if reg_err else existing)

    if provider not in LOGIN_PROVIDERS:
        result["accounts_error"] = "unsupported"
        return result
    if not isinstance(slot, str) or not slot.strip():
        result["accounts_error"] = "invalid_codex_home" if provider == "codex" else "invalid_gemini_dir"
        result["message"] = "无效的登录槽位目录"
        return result

    slot_path = Path(slot).expanduser()
    if is_forbidden_ao_path(slot_path, resolved_home):
        result["accounts_error"] = "forbidden_path"
        result["message"] = "禁止使用 ~/.ao/ 下的目录"
        return result
    if not is_managed_slot_path(slot_path, resolved_home, provider):
        result["accounts_error"] = "invalid_codex_home" if provider == "codex" else "invalid_gemini_dir"
        result["message"] = "仅允许登记由插件分配的托管槽位目录"
        return result

    slot_resolved = slot_path.resolve(strict=False)

    def _cleanup_if_unregistered() -> None:
        cleanup_unregistered_login_slot(resolved_home, provider, slot_path)

    if alias_val != "" and not safe_label(alias_val):
        _cleanup_if_unregistered()
        result["accounts_error"] = "invalid_alias"
        result["message"] = "别名格式无效"
        return result
    if reg_err:
        _cleanup_if_unregistered()
        result["accounts_error"] = reg_err
        result["message"] = "本地账号登记异常"
        return result
    if not slot_path.is_dir():
        result["accounts_error"] = "source_missing"
        result["message"] = "登录槽位目录不存在"
        return result

    if provider == "antigravity":
        share_agy_signin_with_acp(slot_resolved)

    commit_meta: dict[str, Any] = {}
    add_kwargs: dict[str, Any] = {
        "adopt_isolated_slot": bool(adopt_isolated_slot),
        "_commit_meta": commit_meta,
    }
    if provider == "codex":
        add_kwargs["codex_home"] = str(slot_resolved)
    else:
        add_kwargs["gemini_dir"] = str(slot_resolved)

    pending_signals: list[int] = []
    previous_handlers: dict[int, Any] = {}
    is_main = threading.current_thread() is threading.main_thread()

    def _defer_signal(signum: int, _frame: object) -> None:
        pending_signals.append(signum)

    if is_main:
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, _defer_signal)
    try:
        try:
            add_result = account_command(plugin, resolved_home, "add", None, alias_val, **add_kwargs)
        except RefreshLockedError:
            result["accounts_error"] = "locked"
            result["message"] = "正在刷新配额，请稍后再试"
            return result
    finally:
        _cleanup_if_unregistered()
        if is_main:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
        if pending_signals:
            raise SystemExit(128 + pending_signals[0])

    if add_result.get("accounts_error"):
        _cleanup_if_unregistered()
        if add_result["accounts_error"] == "identity_conflict" and not add_result.get("message"):
            add_result["message"] = "该账号已登记，无需重复添加"
        return add_result

    used_default = bool(commit_meta.get("used_default"))
    if used_default:
        _cleanup_if_unregistered()
    added_keys = list(commit_meta.get("added_keys") or [])
    adopted_keys = list(commit_meta.get("adopted_keys") or [])
    refreshed = _refresh_new_accounts(resolved_home, provider, [*added_keys, *adopted_keys])
    add_result["used_default"] = used_default
    add_result["quota_refreshed"] = refreshed
    add_result["message"] = (
        "已识别为当前默认账号并完成登记"
        if used_default
        else "账号已切换为独立登录凭证，桌面端退出不再影响小窗"
        if adopted_keys
        else "账号登录并登记成功"
    )
    return add_result


def login_browser(
    plugin,
    home: Path,
    *,
    alias: str | None = None,
    timeout: float = DEFAULT_BROWSER_LOGIN_TIMEOUT,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run interactive browser OAuth login inside a managed slot with SIGTERM/timeout cleanup."""
    resolved_home = resolve_home(home)
    provider = plugin.provider_id
    alias_val = "" if alias is None else alias
    existing, reg_err = read_local_members(resolved_home, provider)
    result = _base_result(plugin, resolved_home, existing=None if reg_err else existing)

    spec = _cli_spec(provider)
    if spec is None:
        result["accounts_error"] = "unsupported"
        return result
    bin_name, env_var, display_name = spec
    if alias_val != "" and not safe_label(alias_val):
        result["accounts_error"] = "invalid_alias"
        result["message"] = "别名格式无效"
        return result
    if reg_err:
        result["accounts_error"] = reg_err
        result["message"] = "本地账号登记异常"
        return result
    cli_bin = find_executable(bin_name, resolved_home, env_var=env_var)
    if cli_bin is None:
        result["accounts_error"] = "source_missing"
        result["message"] = f"未找到 {bin_name} CLI，请先安装后重试"
        return result

    slot_dir = create_login_slot(resolved_home, provider)
    if provider == "antigravity":
        prepare_agy_login_slot(resolved_home, slot_dir)
    cmd = build_login_command(provider, slot_dir, "browser", cli_bin)
    env = build_login_env(provider, slot_dir)
    cancelled = cancel_event or threading.Event()
    is_main = threading.current_thread() is threading.main_thread()
    prev_term = None
    prev_int = None

    def _on_signal(_signum: int, _frame: object) -> None:
        cancelled.set()

    proc: subprocess.Popen[bytes] | None = None
    handed_off = False
    try:
        if is_main:
            prev_term = signal.signal(signal.SIGTERM, _on_signal)
            prev_int = signal.signal(signal.SIGINT, _on_signal)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd="/tmp",
            env=env,
            start_new_session=True,
        )
        deadline = time.monotonic() + max(0.5, float(timeout))
        while True:
            if cancelled.is_set():
                _kill_process_group(proc)
                result["accounts_error"] = "login_cancelled"
                result["message"] = "已取消登录"
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc)
                result["accounts_error"] = "timeout"
                result["message"] = "登录超时，请重试"
                return result
            try:
                rc = proc.wait(timeout=min(0.1, remaining))
                break
            except subprocess.TimeoutExpired:
                continue

        if cancelled.is_set():
            result["accounts_error"] = "login_cancelled"
            result["message"] = "已取消登录"
            return result
        if rc != 0:
            result["accounts_error"] = "login_failed"
            result["message"] = f"{display_name} 登录未完成或已退出，请重试"
            return result

        handed_off = True
        return complete_login(plugin, resolved_home, str(slot_dir), alias=alias_val, adopt_isolated_slot=True)
    except OSError:
        result["accounts_error"] = "source_unavailable"
        result["message"] = f"{display_name} CLI 无法启动，请重试"
        return result
    finally:
        if proc is not None and proc.poll() is None:
            _kill_process_group(proc)
        if is_main:
            if prev_term is not None:
                signal.signal(signal.SIGTERM, prev_term)
            if prev_int is not None:
                signal.signal(signal.SIGINT, prev_int)
        if not handed_off:
            remove_managed_slot(resolved_home, provider, slot_dir)


def login_terminal(
    plugin,
    home: Path,
    daemon_exe: str,
    *,
    alias: str | None = None,
) -> dict[str, Any]:
    """Allocate a managed slot, generate a 0700 .command script, and launch Terminal.app."""
    resolved_home = resolve_home(home)
    provider = plugin.provider_id
    alias_val = "" if alias is None else alias
    existing, reg_err = read_local_members(resolved_home, provider)
    result = _base_result(plugin, resolved_home, existing=None if reg_err else existing)

    spec = _cli_spec(provider)
    if spec is None:
        result["accounts_error"] = "unsupported"
        return result
    bin_name, env_var, display_name = spec
    if alias_val != "" and not safe_label(alias_val):
        result["accounts_error"] = "invalid_alias"
        result["message"] = "别名格式无效"
        return result
    if reg_err:
        result["accounts_error"] = reg_err
        result["message"] = "本地账号登记异常"
        return result
    cli_bin = find_executable(bin_name, resolved_home, env_var=env_var)
    if cli_bin is None:
        result["accounts_error"] = "source_missing"
        result["message"] = f"未找到 {bin_name} CLI，请先安装后重试"
        return result
    open_bin = _find_open_executable(resolved_home)
    if open_bin is None:
        result["accounts_error"] = "launch_failed"
        result["message"] = "未找到系统 open 命令，无法拉起终端"
        return result

    slot_dir = create_login_slot(resolved_home, provider)
    if provider == "antigravity":
        prepare_agy_login_slot(resolved_home, slot_dir)
    tmp_dir = managed_tmp_dir(resolved_home, provider)
    ensure_private_dir(tmp_dir.parent.parent)
    ensure_private_dir(tmp_dir.parent)
    ensure_private_dir(tmp_dir)
    script_path = tmp_dir / f"login-{provider}-{secrets.token_hex(6)}.command"
    script_body = build_terminal_login_script(
        provider,
        slot_dir,
        cli_bin,
        daemon_exe,
        alias=alias_val,
        ai_quota_home=os.environ.get("AI_QUOTA_HOME"),
    )
    try:
        fd = os.open(script_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(script_body)
        os.chmod(script_path, 0o700)
        cp = subprocess.run(
            [str(open_bin), "-a", "Terminal", str(script_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        script_path.unlink(missing_ok=True)
        remove_managed_slot(resolved_home, provider, slot_dir)
        result["accounts_error"] = "launch_failed"
        result["message"] = f"无法打开终端完成 {display_name} 登录，请重试"
        return result

    if cp.returncode != 0:
        script_path.unlink(missing_ok=True)
        remove_managed_slot(resolved_home, provider, slot_dir)
        result["accounts_error"] = "launch_failed"
        result["message"] = f"无法打开终端完成 {display_name} 登录，请重试"
        return result

    result["launched"] = True
    result["method"] = "terminal"
    result["message"] = "已打开终端登录窗口，完成授权后将自动登记"
    return result
