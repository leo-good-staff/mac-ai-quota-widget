"""C1.1 盐与指纹计算：32 字节 0600、原子建盐、read_only 无盐、损坏隔离、命名空间。"""
from __future__ import annotations

import hashlib
import hmac
import os
import pathlib
import stat
import threading

import pytest


def test_fp_from_material_matches_hmac_definition(fp, iso_home):
    material = "synthetic-key-material"
    got = fp.fp_from_material("minimax", material)
    salt = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"]).read_bytes()
    assert len(salt) == 32
    want = hmac.new(salt, b"minimax-key\x00" + material.encode(), hashlib.sha256).hexdigest()[:16]
    assert got == want
    assert len(got) == 16


def test_salt_file_permissions_and_location(fp, iso_home):
    fp.fp_from_material("kimi", "m")
    p = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    assert p.is_file()
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert str(p).startswith(str(iso_home))


def test_minimax_namespace_equality(fp, iso_home):
    key = "same-synthetic-key"
    a = fp.fp_from_material("minimax", key)
    b = fp.fp_from_material("minimax_exec", key)
    c = fp.fp_from_material("minimax_harness", key)
    assert a == b == c


def test_cross_namespace_never_equal(fp, iso_home):
    material = "identical-raw-material"
    a = fp.fp_from_material("minimax", material)
    b = fp.fp_from_material("kimi", material)
    assert a != b


def test_read_only_no_salt_returns_none_and_creates_nothing(fp, iso_home):
    p = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    assert not p.exists()
    assert fp.fp_from_material("minimax", "k", salt_mode="read_only") is None
    assert not p.exists()
    f = fp.identity("minimax_exec", salt_mode="read_only")
    assert f.fp_full is None
    assert f.status == "no_salt"
    assert not p.exists()


def test_create_mode_is_idempotent(fp, iso_home):
    a = fp.fp_from_material("kimi", "m")
    b = fp.fp_from_material("kimi", "m")
    assert a == b


def test_concurrent_salt_creation_single_salt(fp, iso_home):
    results: list[str] = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(fp.fp_from_material("codex", "fixed-material"))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results)) == 1
    p = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    assert len(p.read_bytes()) == 32
    # 无临时文件残留（锁文件按契约永不删除）
    names = sorted(x.name for x in p.parent.iterdir())
    assert "account-fp.salt" in names
    assert not any(n.startswith(".account-fp-salt-") for n in names)


def test_corrupt_salt_isolated_and_recreated_in_create_mode(fp, iso_home):
    p = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    p.write_bytes(b"too-short")
    os.chmod(p, 0o600)
    got = fp.fp_from_material("kimi", "m")
    assert got is not None
    assert len(p.read_bytes()) == 32
    corrupt = list(p.parent.glob("account-fp.salt.corrupt-*"))
    assert len(corrupt) == 1
    assert corrupt[0].read_bytes() == b"too-short"


def test_corrupt_salt_read_only_does_not_recreate(fp, iso_home):
    p = pathlib.Path(os.environ["AO_ACCOUNT_FP_SALT_FILE"])
    p.write_bytes(b"bad")
    assert fp.fp_from_material("kimi", "m", salt_mode="read_only") is None
    assert p.read_bytes() == b"bad"
    assert not list(p.parent.glob("account-fp.salt.corrupt-*"))


def test_null_material_never_provable(fp, iso_home):
    assert fp.fp_from_material("kimi", None) is None


def test_alias_entrypoints(fp, iso_home):
    assert fp.fingerprint_from_secret("minimax", "k") == fp.fp_from_material("minimax", "k")
    f1 = fp.fingerprint("minimax_exec")
    f2 = fp.identity("minimax_exec")
    assert f1.fp_full == f2.fp_full


def test_stat_signature_alias(fp, iso_home):
    assert fp.stat_signature("minimax_exec") == fp.watch_signature("minimax_exec")