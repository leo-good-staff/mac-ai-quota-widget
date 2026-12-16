"""Kimi CLI-compatible OAuth rotation, with synthetic credentials and no network."""
import io
import json
import time
import urllib.error
import urllib.parse

import pytest

from helpers_quota import write_kimi_creds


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
