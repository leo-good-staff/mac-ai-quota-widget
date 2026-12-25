from __future__ import annotations

import ast
from pathlib import Path
import re
import subprocess
import sys

DAEMON_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_SUBSTRINGS = (
    "181" + "00",
    "ao-pool",
    "ao_pool",
    "ao_account_fp",
    "ao-quota-bridge",
    "ao_quota_bridge",
    "Codex" + "Bar",
    "codex" + "bar",
    "luban-ao-orchestrator",
)

FORBIDDEN_RUNTIME_AO_SUBSTRINGS = (
    "AO_API_" + "BASE",
    "find_ao_api_" + "base",
    "ao_desktop_" + "managed",
    "/api/v1/" + "agents/",
    ".ao/running" + ".json",
    "running" + ".json",
)

SECRET_REGEXES = (
    re.compile(r"/Us" r"ers/[^/\s]+/"),
    re.compile(r"\b(?:gitlab|intranet)\.[a-z0-9.-]+\.(?:work|internal|local)\b", re.I),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


def _iter_source_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(DAEMON_ROOT.rglob("*")):
        if any(part in {"__pycache__", ".pytest_cache", ".ruff_cache", ".git"} for part in path.parts):
            continue
        if path.suffix in {".pyc", ".pyo"}:
            continue
        if path.is_file():
            files.append(path)
    return files


def test_no_secrets_personal_paths_or_external_dashboard_dependencies() -> None:
    files = _iter_source_files()
    assert files
    self_path = Path(__file__).resolve()
    for path in files:
        if path.resolve() == self_path:
            continue
        text = path.read_text(encoding="utf-8")
        for forbidden in FORBIDDEN_SUBSTRINGS:
            assert forbidden not in text, f"Forbidden reference {forbidden!r} in {path}"
        for rx in SECRET_REGEXES:
            match = rx.search(text)
            assert match is None, f"Potential secret/email pattern in {path.name}"


def test_no_runtime_ao_dependencies_in_daemon_package() -> None:
    pkg_dir = DAEMON_ROOT / "ai_quota_daemon"
    py_files = sorted(pkg_dir.rglob("*.py"))
    assert py_files
    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for forbidden in FORBIDDEN_RUNTIME_AO_SUBSTRINGS:
            assert forbidden not in text, f"Forbidden runtime AO reference {forbidden!r} in {py_file}"


def test_import_and_plugin_construction_have_zero_side_effects(tmp_path: Path) -> None:
    script = f"""
import os, sys

TEMP_HOME = {str(tmp_path.resolve())!r}
RAW_HOME = {str(tmp_path)!r}
TEMP_AO = {str((tmp_path / ".ao").resolve())!r}
TEMP_CODEX = {str((tmp_path / ".codex").resolve())!r}
TEMP_CONFIG = {str((tmp_path / ".config").resolve())!r}
BLOCKED_BASENAMES = {{"auth.json", "kimi-code.json", "workbuddy-session.json", "minimax.json", "running.json", "MODEL-POOLS.json", "local-registry.json", "registry.json"}}
violations = []
BLOCKED_EVENTS = (
    "socket.connect",
    "socket.getaddrinfo",
    "subprocess.Popen",
    "os.system",
    "os.posix_spawn",
    "os.mkdir",
    "os.remove",
    "os.rename",
    "os.replace",
    "os.unlink",
)

def audit(event, args):
    if event in BLOCKED_EVENTS:
        violations.append((event, str(args)[:120]))
    elif event == "open":
        name, _, flags = args
        if not isinstance(name, int):
            s = str(name)
            base = os.path.basename(s)
            if (
                s.startswith(TEMP_AO) or s.startswith(TEMP_CODEX) or s.startswith(TEMP_CONFIG)
                or s.startswith(RAW_HOME + "/.ao") or s.startswith(RAW_HOME + "/.codex") or s.startswith(RAW_HOME + "/.config")
                or base in BLOCKED_BASENAMES
                or "/.ao/state/" in s or "/.ao/data/codex" in s or "/.ao/data/kimi" in s
            ):
                violations.append(("open_sensitive", s))
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                violations.append(("open_write", s))

sys.addaudithook(audit)
import ai_quota_daemon
from ai_quota_daemon import account_registry, account_runtime, base, cli, config, credentials, runner, scheduler, schema, store
from ai_quota_daemon.providers import builtin_plugins

plugins = builtin_plugins()
assert plugins
for p in plugins:
    cls_copy = type(p)()
    cls_copy.validate()

if violations:
    raise SystemExit(f"SIDE_EFFECTS={{violations!r}}")
"""
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(DAEMON_ROOT),
    }
    cp = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=10)
    assert cp.returncode == 0, f"stdout={cp.stdout} stderr={cp.stderr}"


def test_pure_stdlib_imports_only() -> None:
    stdlib_names = set(sys.stdlib_module_names) | {"ai_quota_daemon"}
    pkg_dir = DAEMON_ROOT / "ai_quota_daemon"
    for py_file in sorted(pkg_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names, f"Non-stdlib import {top!r} in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                if node.module:
                    top = node.module.split(".")[0]
                    assert top in stdlib_names, f"Non-stdlib import {top!r} in {py_file}"
