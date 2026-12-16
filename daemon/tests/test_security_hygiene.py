from __future__ import annotations

import ast
from pathlib import Path
import re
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
