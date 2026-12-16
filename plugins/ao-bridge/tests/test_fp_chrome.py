"""C1.4 workbuddy_chrome：mode=ro 元信息、统计名过滤、last_update_utc、多档案、locked。"""
from __future__ import annotations

import pathlib
import sqlite3

import pytest

from helpers_quota import make_chrome_cookies

ROWS_A = [
    ("workbuddy.cn", "session", "/", 1000, 2000, 9000),
    (".workbuddy.cn", "token", "/", 1001, 2001, 9001),
    ("workbuddy.cn", "_ga", "/", 1002, 2002, 9002),
    ("workbuddy.cn", "_gcl_aw", "/", 1003, 2003, 9003),
    ("workbuddy.cn", "sensorsdata2015", "/", 1004, 2004, 9004),
    ("workbuddy.cn", "qcloud_sid", "/", 1005, 2005, 9005),
    ("workbuddy.cn", "trafficParams", "/", 1006, 2006, 9006),
    ("workbuddy.cn", "tgw_l7_route", "/", 1007, 2007, 9007),
    ("other.example.com", "session", "/", 1008, 2008, 9008),
]


def test_chrome_identity_filters_and_binds(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f = fp.identity("workbuddy_chrome")
    assert f.status == "ok"
    assert f.fp_full is not None
    assert len(f.fp_full) == 16


def test_chrome_stats_names_excluded(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f1 = fp.identity("workbuddy_chrome")
    # 仅改统计名 cookie 的 last_update → 指纹不变
    db = iso_home / "Library/Application Support/Google/Chrome/Default/Cookies"
    conn = sqlite3.connect(db)
    conn.execute("UPDATE cookies SET last_update_utc=99999 WHERE name LIKE '\\_%' ESCAPE '\\' OR name IN ('sensorsdata2015','qcloud_sid','trafficParams','tgw_l7_route')")
    conn.commit()
    conn.close()
    f2 = fp.identity("workbuddy_chrome")
    assert f1.fp_full == f2.fp_full


def test_chrome_last_update_utc_change_detected(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f1 = fp.identity("workbuddy_chrome")
    db = iso_home / "Library/Application Support/Google/Chrome/Default/Cookies"
    conn = sqlite3.connect(db)
    conn.execute("UPDATE cookies SET last_update_utc=3000 WHERE name='session' AND host_key='workbuddy.cn'")
    conn.commit()
    conn.close()
    f2 = fp.identity("workbuddy_chrome")
    assert f1.fp_full != f2.fp_full


def test_chrome_delete_and_create_detected(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f1 = fp.identity("workbuddy_chrome")
    db = iso_home / "Library/Application Support/Google/Chrome/Default/Cookies"
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM cookies WHERE name='token'")
    conn.commit()
    conn.close()
    f2 = fp.identity("workbuddy_chrome")
    assert f1.fp_full != f2.fp_full
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO cookies VALUES ('workbuddy.cn','new_sess','/',1,2,3,'x',X'79')")
    conn.commit()
    conn.close()
    f3 = fp.identity("workbuddy_chrome")
    assert f3.fp_full != f2.fp_full


def test_chrome_multi_profile(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f1 = fp.identity("workbuddy_chrome")
    make_chrome_cookies(iso_home, "Profile 1", [("workbuddy.cn", "session", "/", 1, 2, 3)])
    f2 = fp.identity("workbuddy_chrome")
    assert f1.fp_full != f2.fp_full


def test_chrome_missing_is_missing(fp, iso_home):
    f = fp.identity("workbuddy_chrome")
    assert f.fp_full is None
    assert f.status == "missing"


def test_chrome_locked(fp, iso_home):
    db = make_chrome_cookies(iso_home, "Default", ROWS_A)
    conn = sqlite3.connect(db)
    conn.execute("BEGIN EXCLUSIVE")
    try:
        f = fp.identity("workbuddy_chrome")
        assert f.fp_full is None
        assert f.status == "locked"
    finally:
        conn.rollback()
        conn.close()


def test_chrome_never_reads_secret_columns(fp, iso_home):
    make_chrome_cookies(iso_home, "Default", ROWS_A)
    f = fp.identity("workbuddy_chrome")
    # 哨兵密文不得出现在任何公开输出；指纹本身不泄露原料
    assert "SENTINEL" not in (f.fp_full or "")
    assert "SENTINEL" not in f.source
    # 静态断言：模块内所有 cookies SELECT 只选六元组，绝不选 value/encrypted_value
    import re

    src = pathlib.Path(fp.__file__).read_text()
    selects = re.findall(r"SELECT\s+(.+?)\s+FROM\s+cookies", src, re.I | re.S)
    assert selects, "应存在 cookies 查询"
    for cols in selects:
        assert "value" not in cols.lower()


def test_chrome_watch_sig_includes_journal(fp, iso_home):
    db = make_chrome_cookies(iso_home, "Default", ROWS_A)
    s1 = fp.watch_signature("workbuddy_chrome")
    wal = db.parent / "Cookies-wal"
    wal.write_bytes(b"wal")
    s2 = fp.watch_signature("workbuddy_chrome")
    assert s1 != s2