"""Kimi quota reads and OAuth rotation, with synthetic credentials and no network."""
import io
import json
import time
import urllib.error
import urllib.parse

import jsonschema
import pytest
from conftest import write_json
from helpers_quota import mk_obs, seed_v2, write_kimi_creds


@pytest.fixture
def kimi_usage(pool, iso_home, monkeypatch):
    write_kimi_creds(iso_home, "synthetic-account")
    usages = {
        "limit_5h": {"used_ratio": 0, "reset_time": "2027-01-02T01:00:00Z"},
        "limit_7d": {"used_ratio": 0.2, "reset_time": "2027-01-08T00:00:00Z"},
        "limit_month_total": {"used_ratio": 1, "reset_time": "2027-02-01T00:00:00+08:00"},
        "limit_month_code": {"used_ratio": 0.1},
    }
    calls = []

    def respond(req, timeout):
        calls.append(req.full_url)
        assert req.full_url == "https://api.kimi.com/coding/v1/usages"
        return io.BytesIO(json.dumps({"usages": usages}).encode())

    monkeypatch.setattr(pool.urllib.request, "urlopen", respond)
    return usages, calls


@pytest.fixture
def legacy_month(iso_home, monkeypatch):
    path = iso_home / ".config/ai-quota-hud/widget-snapshot.json"
    monkeypatch.setenv("AO_POOL_WIDGET_SNAPSHOT_FILE", str(path))
    write_json(path, {"entries": [{
        "provider": "kimi", "usageRows": [{"id": "kimi-monthly", "percentLeft": 22.7,
                                            "window": {"resetsAt": "2027-01-28T00:00:00Z"}}],
    }]})
    return path


@pytest.fixture
def bound_month(pool, kimi_usage, legacy_month):
    snapshot = json.loads(legacy_month.read_text())
    snapshot["entries"][0]["account_fp8"] = pool.fp.identity("kimi").fp_full[:8]
    write_json(legacy_month, snapshot)


def write_zero_snapshot(iso_home, monkeypatch, *, fresh=True):
    now = time.time()
    path = iso_home / "quota-snapshot.json"
    monkeypatch.setenv("AI_QUOTA_SNAPSHOT_FILE", str(path))
    write_json(path, {"schema_version": 2, "generated_at": now, "channels": [{
        "id": "kimi", "status": "ok", "updated_at": now - (10 if fresh else 1801),
        "gauges": [
            {"period": "月", "remaining_pct": 0, "resets_at": "2027-02-01T00:00:00+08:00"},
            {"period": "周", "remaining_pct": 80, "resets_at": "2027-01-08T00:00:00Z"},
            {"period": "5h", "remaining_pct": 100},
        ],
    }]})


@pytest.mark.parametrize("fresh", [True, False])
def test_kimi_month_exhausted_on_snapshot_and_direct_read(pool, iso_home, monkeypatch, kimi_usage, bound_month, fresh):
    usages, calls = kimi_usage
    usages["limit_month_total"]["remaining_ratio"] = 0.227
    write_zero_snapshot(iso_home, monkeypatch, fresh=fresh)
    if fresh:
        snapshot = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
        assert not calls and snapshot["source"] == "daemon_snapshot"
        assert snapshot["remaining_pct"] == snapshot["monthly_remaining_pct"] == 0
        assert snapshot["cycle_remaining_pct"] == 80 and snapshot["reset_local"] == "02-01 00:00"

    row = pool.load_quotas(force_refresh=fresh, providers=["kimi-code"])["kimi-code"]
    assert row["source"] == "api.kimi.com/coding/v1/usages" and row["fp_match"] is True
    assert row["remaining_pct"] == row["display_pct"] == row["monthly_remaining_pct"] == 0
    assert row["cycle_period"] == "weekly" and row["cycle_remaining_pct"] == 80
    assert row["cycle_reset_at"] == 1799366400
    assert row["monthly_reset_at"] == 1801411200 and row["reset_local"] == "02-01 00:00"
    cached = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert cached["last_ok"]["remaining_pct"] == cached["last_ok"]["monthly_remaining_pct"] == 0
    assert len(calls) == 1


@pytest.fixture
def old_direct(pool, iso_home, kimi_usage, monkeypatch):
    # a2813605 的真实形状：周和 5h 取低，旧组件补的月值只用于配速。
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    obs = mk_obs("kimi-code", now=now, account_fp=pool.fp.identity("kimi").fp_full,
                 identity_source="ao", evidence_sig=pool.fp.sig_from_watch(pool.fp.watch_signature("kimi")),
                 source="api.kimi.com/coding/v1/usages")
    for value in (obs, obs["last_ok"]):
        value.update(remaining_pct=80, detail="5h=100.0% / 7d=80.0%", reset_local="01-08 08:00",
                     cycle_period="weekly", cycle_remaining_pct=80, cycle_reset_at=1799366400,
                     monthly_remaining_pct=22.7, monthly_reset_at=1801094400)
    return seed_v2(iso_home, {"kimi-code": obs})


@pytest.mark.parametrize("cache_only", [False, True])
def test_old_direct_cannot_mask_zero_snapshot(pool, iso_home, monkeypatch, kimi_usage, old_direct, cache_only):
    _, calls = kimi_usage
    write_zero_snapshot(iso_home, monkeypatch)
    before = old_direct.read_bytes()
    row = pool.load_quotas(providers=["kimi-code"], cache_only=cache_only)["kimi-code"]
    assert row["remaining_pct"] == row["display_pct"] == row["monthly_remaining_pct"] == 0
    assert row["source"] == "daemon_snapshot" and row["cycle_remaining_pct"] == 80
    assert row["reset_local"] == "02-01 00:00" and row["monthly_reset_at"] == 1801411200
    assert not calls and old_direct.read_bytes() == before


@pytest.mark.parametrize("mode", [{"cache_only": True}, {"refresh_fast": False}])
def test_old_direct_without_snapshot_is_unknown_readonly(pool, kimi_usage, old_direct, mode):
    _, calls = kimi_usage
    before = old_direct.read_bytes()
    row = pool.load_quotas(providers=["kimi-code"], **mode)["kimi-code"]
    assert row["remaining_pct"] is None and row["display_pct"] is None and row["last_ok"] is None
    assert row["monthly_remaining_pct"] is None and row["monthly_reset_at"] is None
    assert row["quota_state"] == row["routing_effect"] == "unknown"
    assert not calls and old_direct.read_bytes() == before


@pytest.mark.parametrize("age", [0, 120, 121])
def test_old_direct_refreshes_once_without_waiting_for_ttl(pool, kimi_usage, old_direct, monkeypatch, age):
    usages, calls = kimi_usage
    now = time.time() + age
    monkeypatch.setattr(time, "time", lambda: now)
    row = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert row["remaining_pct"] == row["monthly_remaining_pct"] == 0
    assert row["fp_match"] is True and row["monthly_reset_at"] == 1801411200
    jsonschema.validate(json.loads(old_direct.read_text()), pool.V2_CACHE_SCHEMA)
    usages["limit_month_total"]["used_ratio"] = 0
    cached = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert cached["remaining_pct"] == 0 and len(calls) == 1


def test_failed_refresh_never_revives_old_direct(pool, kimi_usage, old_direct):
    usages, calls = kimi_usage
    usages["limit_month_total"]["used_ratio"] = "0_1"
    row = pool.load_quotas(providers=["kimi-code"], force_refresh=True)["kimi-code"]
    assert row["status"] == "parse_error" and len(calls) == 1
    assert row["remaining_pct"] is None and row["last_ok"] is None
    assert pool.load_quotas(cache_only=True)["kimi-code"]["monthly_remaining_pct"] is None


def test_new_direct_can_confirm_monthly_reset(pool, iso_home, monkeypatch, kimi_usage, bound_month):
    usages, calls = kimi_usage
    monkeypatch.setattr(time, "time", lambda: 1801411199)
    write_zero_snapshot(iso_home, monkeypatch)
    del usages["limit_month_total"]
    partial = pool.load_quotas(providers=["kimi-code"], force_refresh=True)["kimi-code"]
    assert partial["source"] == "daemon_snapshot" and partial["remaining_pct"] == 0
    monkeypatch.setattr(time, "time", lambda: 1801411201)
    usages["limit_month_total"] = {"used_ratio": 0, "reset_time": "2027-03-01T00:00:00Z"}
    usages["limit_7d"]["reset_time"] = "2027-02-08T00:00:00Z"
    usages["limit_5h"]["reset_time"] = "2027-02-01T01:00:00Z"
    row = pool.load_quotas(providers=["kimi-code"], force_refresh=True)["kimi-code"]
    assert row["burst_remaining_pct"] == 100
    assert (row["weekly_remaining_pct"], row["weekly_reset_at"]) == (80, 1802044800)
    assert row["monthly_remaining_pct"] == 100 and row["remaining_pct"] == 80
    assert row["reset_local"] == "02-08 08:00" and row["fp_match"] is True
    cached = pool.load_quotas(cache_only=True)["kimi-code"]
    assert cached["remaining_pct"] == 80 and cached["monthly_remaining_pct"] == 100 and len(calls) == 2


def test_old_direct_does_not_displace_bound_override(pool, iso_home, monkeypatch, kimi_usage, old_direct):
    _, calls = kimi_usage
    write_zero_snapshot(iso_home, monkeypatch)
    write_json(pool.DEFAULT_QUOTA_OVERRIDES_V2_PATH, {"schema": 2, "overrides": {
        "kimi-code": {"bound": True, "account_fp": pool.fp.identity("kimi").fp_full, "remaining_pct": 45},
    }})
    row = pool.load_quotas(cache_only=True)["kimi-code"]
    assert row["quota_state"] == "override" and row["remaining_pct"] == 45 and not calls
    assert row["monthly_remaining_pct"] is None and row["monthly_reset_at"] is None


@pytest.mark.parametrize("five,week,month_used,month_pct,expected,reset", [
    (1, 0, 0.3, 70, 0, "01-08 08:00"),
    (0.1, 0.6, 0.25, 75, 10, "01-02 09:00"),
    (1, 0.8, 0.7, 30, 30, "02-01 00:00"),
    (1, 0.8, 1, 0, 0, "02-01 00:00"),
])
def test_kimi_limiting_window_and_reset(pool, kimi_usage, five, week, month_used, month_pct, expected, reset):
    usages, _ = kimi_usage
    usages.update(limit_5h={"remaining_ratio": five, "reset_time": 1798851600000},
                  limit_7d={"remaining_ratio": str(week), "reset_time": 1799366400},
                  limit_month_total={"used_ratio": month_used, "reset_time": "1801411200000"},
                  limit_month_code={"remaining_ratio": 0})
    row = pool._fetch_quota_kimi()
    assert row["status"] == "ok" and row["remaining_pct"] == expected
    assert row["cycle_remaining_pct"] == round(week * 100, 1) and row["cycle_reset_at"] == 1799366400
    assert row["monthly_remaining_pct"] == month_pct and row["monthly_reset_at"] == 1801411200
    assert row["reset_local"] == reset


@pytest.mark.parametrize("key,used,remaining,week_pct,expected,reset", [
    ("limit_month_total", 0, 0, 80, 80, "01-08 08:00"),
    ("limit_7d", 1, 0.8, 0, 0, "01-08 08:00"),
    ("limit_5h", 1, 1, 80, 0, "01-02 09:00"),
    ("limit_5h", 0, 0, 80, 80, "01-08 08:00"),
])
def test_kimi_used_ratio_wins_conflicts(pool, kimi_usage, key, used, remaining, week_pct, expected, reset):
    usages, _ = kimi_usage
    usages["limit_month_total"]["used_ratio"] = 0
    usages[key].update(used_ratio=used, remaining_ratio=remaining)
    row = pool._fetch_quota_kimi()
    assert row["monthly_remaining_pct"] == 100 and row["cycle_remaining_pct"] == week_pct
    assert row["remaining_pct"] == expected and row["reset_local"] == reset


@pytest.mark.parametrize("key,bad", [
    ("limit_month_total", {"used_ratio": True}),
    ("limit_month_total", {"used_ratio": "nan"}),
    ("limit_month_total", {"used_ratio": "0_1", "remaining_ratio": 0.5}),
    ("limit_month_total", {"used_ratio": 1.1}),
    ("limit_month_total", "bad"),
    ("limit_5h", {"used_ratio": "bad"}),
    ("limit_5h", {"used_ratio": "0_1", "remaining_ratio": 1}),
    ("limit_7d", {"remaining_ratio": "0_1"}),
    ("limit_7d", {"remaining_ratio": "nan"}),
    ("limit_7d", {"remaining_ratio": -0.1}),
])
def test_kimi_invalid_ratio_is_parse_failure(pool, kimi_usage, key, bad):
    usages, _ = kimi_usage
    usages[key] = bad
    row = pool._fetch_quota_kimi()
    assert (row["status"], row["status_class"], row["error_class"]) == ("parse_error", "transient", "parse")
    assert row["remaining_pct"] is None and row["last_ok"] is None


def test_kimi_legacy_without_total_never_uses_code_subtotal(pool, kimi_usage):
    usages, _ = kimi_usage
    del usages["limit_month_total"]
    usages["limit_month_code"] = {"used_ratio": 1}
    row = pool._fetch_quota_kimi()
    assert row["remaining_pct"] == 80 and row["reset_local"] == "01-08 08:00"
    assert row["monthly_remaining_pct"] is None and row["monthly_reset_at"] is None
    del usages["limit_7d"]
    row = pool._fetch_quota_kimi()
    assert row["status"] == "no_quota_data" and row["remaining_pct"] is None


def test_kimi_same_account_widget_is_only_for_pacing(pool, iso_home, kimi_usage, bound_month):
    usages, _ = kimi_usage
    del usages["limit_month_total"]
    write_json(iso_home / ".ao/state/quota-bridge/provider-resets.json", {"kimi_monthly": "2027-02-01T00:00:00Z"})
    row = pool._fetch_quota_kimi()
    assert row["monthly_remaining_pct"] == 22.7 and row["monthly_reset_at"] == 1801094400
    assert row["remaining_pct"] == 80 and row["reset_local"] == "01-08 08:00"


def test_kimi_matching_reset_does_not_bind_unowned_widget(pool, iso_home, kimi_usage, legacy_month):
    usages, _ = kimi_usage
    del usages["limit_month_total"]
    write_json(iso_home / ".ao/state/quota-bridge/provider-resets.json", {
        "kimi_fp8": pool.fp.identity("kimi").fp_full[:8], "kimi_monthly": "2027-02-01T00:00:00+08:00",
    })
    row = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert row["monthly_remaining_pct"] is None and row["monthly_reset_at"] == 1801411200
    assert row["remaining_pct"] == 80 and row["reset_local"] == "01-08 08:00"


@pytest.mark.parametrize("owner", ["missing", "other"])
def test_switch_rejects_unbound_or_other_widget(pool, iso_home, kimi_usage, legacy_month, owner):
    usages, calls = kimi_usage
    first = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    resets = {"kimi_monthly": "2027-01-28T00:00:00Z"}
    if owner == "other":
        snapshot = json.loads(legacy_month.read_text())
        snapshot["entries"][0]["account_fp8"] = resets["kimi_fp8"] = first["account_fp8"]
        write_json(legacy_month, snapshot)
    write_json(iso_home / ".ao/state/quota-bridge/provider-resets.json", resets)
    write_kimi_creds(iso_home, "second-account")
    del usages["limit_month_total"]
    usages["limit_month_code"] = {"used_ratio": 1}
    row = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert row["fp_match"] and row["account_fp8"] != first["account_fp8"]
    assert row["remaining_pct"] == row["cycle_remaining_pct"] == 80 and len(calls) == 2
    for rec in (row, row["last_ok"]):
        assert rec["monthly_remaining_pct"] is None and rec["monthly_reset_at"] is None
    cached = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert cached["remaining_pct"] == 80 and cached["monthly_remaining_pct"] is None and len(calls) == 2


@pytest.mark.parametrize("remaining", [0, 0.227, 1])
def test_kimi_remaining_only_month_never_reuses_widget_or_cache(pool, kimi_usage, bound_month, remaining):
    usages, _ = kimi_usage
    first = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert first["monthly_remaining_pct"] == 0 and first["monthly_reset_at"] == 1801411200
    usages["limit_month_total"] = {"remaining_ratio": remaining, "reset_time": 1801411200}
    row = pool.load_quotas(providers=["kimi-code"], force_refresh=True)["kimi-code"]
    assert row["quota_state"] == "measured" and row["remaining_pct"] == row["cycle_remaining_pct"] == 80
    assert row["reset_local"] == "01-08 08:00"
    for record in (row, row["last_ok"]):
        assert record["monthly_remaining_pct"] is None and record["monthly_reset_at"] is None


@pytest.mark.parametrize("reset", [{"reset_time": "unknown"}, {"resetTime": 1801411200}, {}])
def test_kimi_new_total_does_not_inherit_previous_reset(pool, kimi_usage, bound_month, reset):
    usages, _ = kimi_usage
    usages["limit_month_total"]["used_ratio"] = "0.773"
    previous = pool.load_quotas(providers=["kimi-code"])["kimi-code"]
    assert previous["monthly_remaining_pct"] == 22.7 and previous["monthly_reset_at"] == 1801411200
    usages["limit_month_total"] = {"used_ratio": 1, **reset}
    row = pool.load_quotas(providers=["kimi-code"], force_refresh=True)["kimi-code"]
    assert row["remaining_pct"] == row["monthly_remaining_pct"] == 0
    assert row["monthly_reset_at"] is None and row["last_ok"]["monthly_reset_at"] is None
    assert row["reset_local"] == "-"


def test_kimi_bound_override_still_wins_and_does_not_follow_switch(pool, iso_home, kimi_usage):
    account = pool.fp.identity("kimi").fp_full
    write_json(pool.DEFAULT_QUOTA_OVERRIDES_V2_PATH, {"schema": 2, "overrides": {
        "kimi-code": {"bound": True, "account_fp": account, "remaining_pct": 45},
    }})
    row = pool.load_quotas(force_refresh=True, providers=["kimi-code"])["kimi-code"]
    assert row["quota_state"] == "override" and row["remaining_pct"] == 45
    assert row["last_ok"]["remaining_pct"] == 0
    write_kimi_creds(iso_home, "another-account")
    other = pool.load_quotas(cache_only=True)["kimi-code"]
    assert other["remaining_pct"] is None and other["monthly_remaining_pct"] is None
    assert other["override"]["state"] == "mismatch"


@pytest.mark.parametrize("early,rotated,denied", [
    (True, True, False), (False, False, False), (False, False, True), (True, False, True),
])
def test_refresh_and_usage(pool, iso_home, monkeypatch, early, rotated, denied):
    path = write_kimi_creds(iso_home, "synthetic-account", ao=early)
    creds = json.loads(path.read_text())
    creds.update(expires_at=time.time() + (25 if early else 3000), scope="keep")
    path.write_text(json.dumps(creds))
    before = path.stat()
    new_access = creds["access_token"] + "new"
    calls = []

    def respond(req, timeout):
        if req.full_url == "https://auth.kimi.com/api/oauth/token":
            calls.append("refresh")
            assert req.get_method() == "POST"
            form = urllib.parse.parse_qs(req.data.decode())
            assert form == {"grant_type": ["refresh_token"], "refresh_token": ["fake-refresh"],
                            "client_id": ["17e5f671-d194-4dfb-9706-5516cb48c098"]}
            if denied:
                raise urllib.error.HTTPError(req.full_url, 400, "invalid_grant", {}, None)
            result = {"access_token": new_access, "expires_in": 900}
            if rotated:
                result["refresh_token"] = "rotated-fixture"
        else:
            assert req.full_url == "https://api.kimi.com/coding/v1/usages"
            calls.append("usage")
            if req.get_header("Authorization") != "Bearer " + new_access:
                raise urllib.error.HTTPError(req.full_url, 401, "expired", {}, None)
            result = {"usages": {"limit_5h": {"used_ratio": 0.25}, "limit_7d": {"used_ratio": 0.1}}}
        return io.BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(pool.urllib.request, "urlopen", respond)
    rec = pool._fetch_quota_kimi()
    assert calls == ([] if early else ["usage"]) + ["refresh"] + ([] if denied else ["usage"])
    stored = json.loads(path.read_text())
    if denied:
        assert (rec["status"], rec["status_class"]) == ("token_expired", "auth_exec")
        assert "kimi login" in rec["detail"] and stored == creds
    else:
        assert rec["status"] == "ok" and rec["remaining_pct"] == 75
        assert path.stat().st_ino != before.st_ino
        assert path.stat().st_mode & 0o777 == 0o600
        assert stored["access_token"] == new_access and stored["scope"] == "keep"
        assert stored["expires_in"] == 900 and abs(stored["expires_at"] - time.time() - 900) < 3
        assert stored["refresh_token"] == ("rotated-fixture" if rotated else "fake-refresh")
        assert rec["_watch_sig"] == pool.fp.watch_signature("kimi")


def test_concurrent_refresh_reuses_winner_and_leaves_other_home_alone(pool, iso_home, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    path = write_kimi_creds(iso_home, "selected")
    alternate = write_kimi_creds(iso_home, "other", ao=False)
    untouched = alternate.read_bytes()
    base = json.loads(path.read_text())["access_token"]
    entered, release = Event(), Event()
    calls = []

    def exchange(req, timeout):
        calls.append(req.full_url)
        entered.set()
        assert release.wait(2)
        return io.BytesIO(json.dumps({"access_token": base + "new", "expires_in": 900}).encode())

    monkeypatch.setattr(pool.urllib.request, "urlopen", exchange)
    with ThreadPoolExecutor(2) as executor:
        first = executor.submit(pool._refresh_kimi_oauth_token, iso_home, expected_token=base)
        assert entered.wait(2)
        second = executor.submit(pool._refresh_kimi_oauth_token, iso_home, expected_token=base)
        release.set()
        assert first.result() == second.result() == base + "new"
    assert len(calls) == 1 and alternate.read_bytes() == untouched


def test_retry_401_is_terminal(pool, iso_home, monkeypatch):
    path = write_kimi_creds(iso_home, "fixture")
    base = json.loads(path.read_text())["access_token"]
    calls = []

    def deny_usage(req, timeout):
        calls.append(req.get_method())
        if req.get_method() == "POST":
            return io.BytesIO(json.dumps({"access_token": base + "new", "expires_in": 120}).encode())
        raise urllib.error.HTTPError(req.full_url, 401, "expired", {}, None)

    monkeypatch.setattr(pool.urllib.request, "urlopen", deny_usage)
    rec = pool._fetch_quota_kimi()
    assert calls == ["GET", "POST", "GET"]
    assert rec["status"] == "token_expired" and "kimi login" in rec["detail"]
