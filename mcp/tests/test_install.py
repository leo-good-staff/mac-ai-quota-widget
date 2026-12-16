"""Run the suite installer only inside a private home with a fake HUD build."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def isolated(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bin = tmp_path / "bin"
    bin.mkdir()
    marker = tmp_path / "launchctl-called"
    stub = bin / "launchctl"
    stub.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 100\n')
    stub.chmod(0o755)
    env = dict(
        os.environ,
        HOME=str(home),
        PATH=str(bin) + ":" + os.environ["PATH"],
        AIQUOTA_APP_DIR=str(home / "Apps"),
        AI_QUOTA_HOME=str(home / ".config/ai-quota-hud"),
    )

    def run(root, *args, script="install.sh"):
        out = subprocess.run(
            [root / script, "--no-launchd", *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=40,
        )
        assert not marker.exists()
        return out.stdout

    return home, run


def test_options(isolated):
    home, run = isolated
    default = run(ROOT, "--dry-run")
    assert (
        "ai-quota-daemon" in default
        and "ai-quota-mcp" not in default
        and "ao-bridge" not in default
    )
    all_ = run(ROOT, "--dry-run", "--all")
    assert (
        "ai-quota-mcp" in all_
        and "skills/mac-ai-quota-widget" in all_
        and "ao-bridge" not in all_
    )
    assert "ao-bridge" in run(ROOT, "--dry-run", "--with-ao-bridge")
    assert "ai-quota-mcp" in run(ROOT, "--dry-run", script="uninstall.sh")
    assert not list(home.iterdir())


def test_install_and_remove(isolated, tmp_path):
    home, run = isolated
    root = tmp_path / "release"
    root.mkdir()
    for src, dest in (
        ("ai-quota-daemon", "daemon"),
        ("ai-quota-tui", "tui"),
        ("mcp", "mcp"),
        ("skills", "skills"),
        ("plugins", "plugins"),
    ):
        shutil.copytree(
            ROOT / src if (ROOT / src).exists() else ROOT / dest,
            root / dest,
            ignore=shutil.ignore_patterns(".build", "__pycache__", ".pytest_cache"),
        )
    for script in ("install.sh", "uninstall.sh"):
        shutil.copy2(ROOT / script, root / script)
    (root / "hud").mkdir()
    (root / "hud/build.sh").write_text(
        '#!/bin/sh\nmkdir -p "$AIQUOTA_APP_DIR/AIQuotaHUD.app"\n'
    )
    skill = home / "My Skill"
    text = run(root, "--all", "--skill-dir", str(skill), "--with-ao-bridge")
    assert all(k in text for k in ("Claude Desktop", "Claude Code", "Codex", "Cursor"))
    mcp = home / ".local/bin/ai-quota-mcp"
    assert mcp.is_symlink() and (skill / "references/tool-development.md").is_file()
    assert (home / ".local/bin/ao-quota-bridge").is_symlink()
    wire = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    assert "result" in subprocess.check_output(
        [mcp], input=wire, text=True, env=dict(os.environ, HOME=str(home))
    )
    run(root, script="uninstall.sh")
    assert not mcp.is_symlink() and not (home / ".local/share/ai-quota-mcp").exists()
    assert (home / ".config/ai-quota-hud/MODEL-POOLS.json").is_file()
