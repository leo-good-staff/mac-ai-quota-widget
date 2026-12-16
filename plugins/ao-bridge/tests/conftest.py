"""批次 1（M1/M2/M5-A）测试共享夹具。

隔离红线：所有测试的 HOME 与全部状态/缓存/盐/锁覆盖变量一律指向 pytest tmp_path，
严禁读写真实 ~/.ao/state/。每个用例开始前断言覆盖变量均不在真实 HOME 下。
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys

import pytest

TESTS_DIR = pathlib.Path(__file__).resolve().parent
MODULE_DIR = TESTS_DIR.parent
SCRIPTS_DIR = MODULE_DIR / "scripts"
REAL_HOME = pathlib.Path(os.path.expanduser("~"))
REAL_STATE = REAL_HOME / ".ao" / "state"

sys.path.insert(0, str(SCRIPTS_DIR))


def _load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def iso_home(tmp_path, monkeypatch):
    """完全隔离的 HOME 与全部覆盖变量；返回隔离根目录。"""
    home = tmp_path / "home"
    state = home / ".ao" / "state"
    state.mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env = {
        "HOME": str(home),
        "AI_QUOTA_HOME": str(home / ".config/ai-quota-hud"),
        "AO_POOL_QUOTA_CACHE_FILE": str(state / "model-pool-quota.json"),
        "AO_POOL_QUOTA_OVERRIDES_FILE": str(state / "model-pool-quota-overrides.json"),
        "AO_POOL_QUOTA_CACHE_V2_FILE": str(state / "model-pool-quota.v2.json"),
        "AO_POOL_QUOTA_OVERRIDES_V2_FILE": str(state / "model-pool-quota-overrides.v2.json"),
        "AO_ACCOUNT_FP_SALT_FILE": str(state / "account-fp.salt"),
        "AO_POOL_ACCOUNT_FP_SALT_FILE": str(state / "account-fp.salt"),
        "AO_POOL_FP_PROBES_FILE": str(state / "account-fp-probes.json"),
        "AO_POOL_COOLDOWN_FILE": str(state / "model-pool-cooldown.json"),
        "AO_POOL_ROTATION_FILE": str(state / "model-pool-rotation.json"),
        "AO_POOL_ROTATION_LOCK_FILE": str(state / "model-pool-rotation.lock"),
        "AO_POOL_WATCHDOG_DIR": str(state / "watchdogs"),
        "AO_API_BASE": "http://127.0.0.1:9",
        "AO_BIN": str(bin_dir / "ao"),
        "AGY_BIN": str(bin_dir / "agy"),
        "BL_BIN": str(bin_dir / "bl"),
        "AO_POOL_SECURITY_BIN": str(bin_dir / "security"),
        "AO_POOL_USE_LOCAL": "0",
        "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for key in (
        "AO_POOL_QUOTA_CACHE_FILE",
        "AO_POOL_QUOTA_OVERRIDES_FILE",
        "AO_POOL_QUOTA_CACHE_V2_FILE",
        "AO_POOL_QUOTA_OVERRIDES_V2_FILE",
        "AO_ACCOUNT_FP_SALT_FILE",
    ):
        val = pathlib.Path(os.environ[key])
        assert not str(val).startswith(str(REAL_STATE)), f"{key} 指向真实状态目录: {val}"
        assert str(val).startswith(str(tmp_path)), f"{key} 不在 tmp_path 下: {val}"
    assert pathlib.Path(os.environ["HOME"]) == home
    return home


@pytest.fixture()
def fp(iso_home):
    """每个用例重新加载身份模块，确保 import 期常量取隔离环境。"""
    return _load_module("ao_account_fp", SCRIPTS_DIR / "ao_account_fp.py")


@pytest.fixture()
def pool(iso_home, fp):
    """每个用例重新加载 ao-pool，确保 import 期路径常量取隔离环境。

    依赖 fp 夹具：先把真实 scripts/ao_account_fp.py 注册进 sys.modules，
    防止桥测试遗留的 fixtures/bridge 桩模块被 ao-pool 的裸 import 绑定（G4 集成修复）。
    """
    return _load_module("ao_pool", SCRIPTS_DIR / "ao-pool.py")


@pytest.fixture()
def pools_file(tmp_path):
    """最小模型池：worker 含 codex / minimax / kimi-code / codebuddy / agy 各一。"""
    data = {
        "version": 1,
        "pools": {
            "worker": [
                {"channel": "ao-codex", "harness": "codex", "model": "gpt-test-sol", "effort": "high", "family": "openai", "weight": 3, "enabled": True},
                {"channel": "ao-kimi", "harness": "kimi", "model": "minimax/minimax-m4", "effort": "medium", "family": "minimax", "weight": 3, "enabled": True},
                {"channel": "ao-kimi", "harness": "kimi", "model": "kimi-code/k3.1-pro", "effort": "high", "family": "kimi", "weight": 3, "enabled": True},
                {"channel": "codebuddy-cli", "model": "kimi-k3.1-pro", "effort": "max", "family": "kimi", "weight": 2, "enabled": True},
                {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-hydrogen-high", "family": "gemini", "weight": 2, "enabled": True},
            ],
            "reviewer": [
                {"channel": "ao-codex", "harness": "codex", "model": "gpt-test-sol", "effort": "ultra", "fast": True, "family": "openai", "weight": 2, "enabled": True},
            ],
        },
    }
    p = tmp_path / "MODEL-POOLS.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def write_json(path: pathlib.Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.chmod(path, 0o600)


def make_jwt(user_id: str) -> str:
    """合成 JWT（仅测试用，非真实凭据）。"""
    import base64

    payload = base64.urlsafe_b64encode(json.dumps({"user_id": user_id}).encode()).decode().rstrip("=")
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    return f"{header}.{payload}.sig"


@pytest.fixture()
def quota_fixtures():
    return TESTS_DIR / "fixtures" / "quota"