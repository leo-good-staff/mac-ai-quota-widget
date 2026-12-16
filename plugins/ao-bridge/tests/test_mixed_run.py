"""G03 混跑：新进程只写 v2、v1 只读种子；旧进程写 v1 仍合法；互不覆盖。"""
from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

from conftest import write_json
from helpers_quota import mk_obs


def test_new_process_never_writes_v1(pool, iso_home, quota_fixtures):
    v1_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_FILE"])
    v1 = json.loads((quota_fixtures / "v1_cache_real.json").read_text())
    write_json(v1_path, v1)
    original = v1_path.read_bytes()
    writes = []
    target = str(v1_path)

    def hook(event, args):
        if event == "open" and isinstance(args[0], (str, bytes)) and str(args[0]) == target:
            mode = args[1] if len(args) > 1 else None
            if isinstance(mode, str) and any(c in mode for c in "wax+") or (isinstance(mode, int) and mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
                writes.append(args)
        if event in ("os.rename", "os.remove", "os.unlink"):
            for a in args:
                if isinstance(a, (str, bytes)) and str(a) == target:
                    writes.append(args)

    sys.addaudithook(hook)
    pool.load_quotas(cache_only=True)
    pool.load_quotas(cache_only=True)  # 第二次不再种子
    assert writes == []
    assert v1_path.read_bytes() == original


def test_old_process_v1_write_still_legal(pool, iso_home, quota_fixtures):
    v1_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_FILE"])
    v1 = json.loads((quota_fixtures / "v1_cache_real.json").read_text())
    write_json(v1_path, v1)
    pool.load_quotas(cache_only=True)  # 新进程建 v2
    # 旧进程继续写 v1（合法 JSON）
    v1["minimax"]["remaining_pct"] = 12.0
    write_json(v1_path, v1)
    assert json.loads(v1_path.read_text())["minimax"]["remaining_pct"] == 12.0
    # 新进程 v2 不受 v1 后续变化影响（已种子过）
    pool.load_quotas(cache_only=True)
    v2 = json.loads(pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"]).read_text())
    assert v2["providers"]["minimax"]["remaining_pct"] == 62.5


def test_v2_corrupt_does_not_touch_v1(pool, iso_home, quota_fixtures):
    v1_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_FILE"])
    v1 = json.loads((quota_fixtures / "v1_cache_real.json").read_text())
    write_json(v1_path, v1)
    original = v1_path.read_bytes()
    v2_path = pathlib.Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"])
    v2_path.write_text("{corrupt")
    pool.load_quotas(cache_only=True)
    assert v1_path.read_bytes() == original
    assert json.loads(v2_path.read_text())["schema"] == 2


def test_override_vars_isolation_assertion(iso_home):
    from conftest import REAL_STATE

    for key in ("AO_POOL_QUOTA_CACHE_FILE", "AO_POOL_QUOTA_OVERRIDES_FILE", "AO_POOL_QUOTA_CACHE_V2_FILE", "AO_POOL_QUOTA_OVERRIDES_V2_FILE", "AO_ACCOUNT_FP_SALT_FILE"):
        assert not str(pathlib.Path(os.environ[key])).startswith(str(REAL_STATE))