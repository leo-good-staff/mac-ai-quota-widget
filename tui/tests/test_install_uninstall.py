from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import subprocess

import pytest


def _repo_root() -> Path:
    # Works both in project repo (code/ai-quota-tui/tests) and GitHub repo (tui/tests).
    tui_dir = Path(__file__).resolve().parent.parent
    return tui_dir.parent


def test_install_dry_run_exits_zero() -> None:
    root = _repo_root()
    install_sh = root / "install.sh"
    assert install_sh.is_file()
    cp = subprocess.run(
        ["bash", str(install_sh), "--dry-run"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert cp.returncode == 0, cp.stderr
    assert "[dry-run]" in cp.stdout
    assert "ai-quota-daemon" in cp.stdout
    assert "AIQuotaHUD.app" in cp.stdout
    assert "ai-quota-tui" in cp.stdout


def test_isolated_home_install_and_uninstall(tmp_path: Path) -> None:
    root = _repo_root()
    install_sh = root / "install.sh"
    uninstall_sh = root / "uninstall.sh"
    assert install_sh.is_file() and uninstall_sh.is_file()

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_apps = tmp_path / "Applications"

    # Pre-seed user config to verify default uninstall preserves it.
    cfg_dir = fake_home / ".config" / "ai-quota-hud"
    cfg_dir.mkdir(parents=True)
    cfg_marker = cfg_dir / "workbuddy-session.json"
    cfg_marker.write_text('{"cookie": "demo=1"}\n', encoding="utf-8")

    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env.pop("AI_QUOTA_HOME", None)

    cp_inst = subprocess.run(
        [
            "bash",
            str(install_sh),
            "--no-launchd",
            "--skip-hud-tests",
            "--app-dir",
            str(fake_apps),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert cp_inst.returncode == 0, f"stdout:\n{cp_inst.stdout}\nstderr:\n{cp_inst.stderr}"

    daemon_link = fake_home / ".local" / "bin" / "ai-quota-daemon"
    tui_link = fake_home / ".local" / "bin" / "ai-quota-tui"
    app_bundle = fake_apps / "AIQuotaHUD.app"
    daemon_plist = fake_home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-daemon.plist"
    hud_plist = fake_home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-hud.plist"

    assert daemon_link.is_symlink() and daemon_link.resolve().exists()
    assert tui_link.is_symlink() and tui_link.resolve().exists()
    assert (app_bundle / "Contents" / "MacOS" / "AIQuotaHUD").is_file()
    defaults = json.loads((app_bundle / "Contents/Resources/provider-registry.json").read_text())
    assert defaults == json.loads((tui_link.resolve().parent / "provider-registry.json").read_text())
    assert len(defaults["provider_registry"]) == 6
    assert len({ch["icon"] for p in defaults["provider_registry"] for ch in p["channels"]}) == 7
    assert not (daemon_link.resolve().parent / "ai_quota_daemon/providers/orbit.py").exists()
    assert daemon_plist.is_file()
    assert hud_plist.is_file()

    d_plist = plistlib.loads(daemon_plist.read_bytes())
    assert d_plist["ProcessType"] == "Standard"
    h_plist = plistlib.loads(hud_plist.read_bytes())
    assert h_plist["KeepAlive"] is True
    assert h_plist["ProcessType"] == "Interactive"
    assert h_plist["ProgramArguments"] == [str(app_bundle / "Contents" / "MacOS" / "AIQuotaHUD")]

    # Uninstall without --purge-config: removes binaries/app/plists, preserves ~/.config/ai-quota-hud
    cp_uninst = subprocess.run(
        ["bash", str(uninstall_sh), "--no-launchd", "--app-dir", str(fake_apps)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp_uninst.returncode == 0, cp_uninst.stderr
    assert not daemon_link.exists()
    assert not tui_link.exists()
    assert not app_bundle.exists()
    assert not daemon_plist.exists()
    assert not hud_plist.exists()
    assert not (fake_home / ".local" / "share" / "ai-quota-daemon").exists()
    assert not (fake_home / ".local" / "share" / "ai-quota-tui").exists()
    assert cfg_marker.is_file()

    # Uninstall with --purge-config removes ~/.config/ai-quota-hud
    cp_purge = subprocess.run(
        ["bash", str(uninstall_sh), "--no-launchd", "--app-dir", str(fake_apps), "--purge-config"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert cp_purge.returncode == 0, cp_purge.stderr
    assert not cfg_dir.exists()
