from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import stat
import subprocess
import time
import urllib.error

import pytest

from ai_quota_daemon.providers import antigravity as antigravity_mod
from ai_quota_daemon.providers.antigravity import AntigravityProvider
from ai_quota_daemon.providers.bailian import BailianProvider
from ai_quota_daemon.providers.codex import CodexProvider
from ai_quota_daemon.providers.kimi import KimiProvider
from ai_quota_daemon.providers.minimax import MiniMaxProvider
from ai_quota_daemon.providers.workbuddy import WorkBuddyProvider


class _FakeHTTPResp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _fake_jwt(sub: str) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig"


def test_codex_direct_and_ao_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AO_API_BASE", raising=False)
    prov = CodexProvider()
    assert prov.detect(tmp_path) is False

    auth_file = tmp_path / ".codex" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(
        json.dumps({"tokens": {"access_token": "tok-codex", "account_id": "acc-1"}}),
        encoding="utf-8",
    )
    assert prov.detect(tmp_path) is True

    monkeypatch.setattr("urllib.request.urlopen", _fake_run) if False else None
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=10: _FakeHTTPResp(
        {
            "rate_limit": {
                "primary_window": {"used_percent": 15, "limit_window_seconds": 18000, "reset_after_seconds": 3600},
                "secondary_window": {"used_percent": 60, "limit_window_seconds": 604800, "reset_at": 1797902033},
            }
        }
    ))
    res_dual = prov.fetch(tmp_path, 5.0)
    assert [(g.period, g.remaining_pct) for g in res_dual[0].gauges] == [("周", 40.0), ("5h", 85.0)]

    def _raise_to(req, timeout=10):
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", _raise_to)
    res_to = prov.fetch(tmp_path, 1.0)
    assert res_to[0].status == "timeout"
    assert res_to[0].error_code == "timeout"

    # Direct wham/usage with primary_window being 7d (604800s) and secondary_window=None
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _FakeHTTPResp(
            {
                "rate_limit": {
                    "primary_window": {
                        "used_percent": 60,
                        "limit_window_seconds": 604800,
                        "reset_at": 1797902033,
                    },
                    "secondary_window": None,
                }
            }
        ),
    )
    res = prov.fetch(tmp_path, 5.0)
    assert len(res) == 1
    assert res[0].status == "ok"
    assert res[0].gauges[0].period == "周"
    assert res[0].gauges[0].remaining_pct == 40.0
    assert res[0].gauges[0].resets_at == "2026-12-22T01:13:53Z"

    # Direct 401 without AO -> auth_required
    def _raise_401(req, timeout=10):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))

    monkeypatch.setattr("urllib.request.urlopen", _raise_401)
    res_unauth = prov.fetch(tmp_path, 5.0)
    assert res_unauth[0].status == "auth_required"
    assert res_unauth[0].error_code == "auth_required"

    # Direct 401 even with AO running.json and AO_API_BASE -> MUST NOT fall back to AO
    monkeypatch.setenv("AO_API_BASE", "http://127.0.0.1:3999")
    ao_dir = tmp_path / ".ao"
    ao_dir.mkdir()
    (ao_dir / "running.json").write_text(json.dumps({"port": 3999}), encoding="utf-8")

    def _forbid_opener(*a, **kw):
        raise AssertionError("CodexProvider must never contact AO")

    monkeypatch.setattr("urllib.request.build_opener", _forbid_opener)
    res_no_ao = prov.fetch(tmp_path, 5.0)
    assert res_no_ao[0].status == "auth_required"
    assert res_no_ao[0].error_code == "auth_required"

    # Without auth.json, AO running.json alone must NOT make CodexProvider detect True
    auth_file.unlink()
    assert prov.detect(tmp_path) is False


def test_antigravity_dual_cards_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    prov = AntigravityProvider()
    assert prov.detect(tmp_path) is False

    fake_agy = tmp_path / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_agy.chmod(0o755)
    assert prov.detect(tmp_path) is True

    sample_json = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.601},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.9, "reset_time": "2026-12-16T17:05:11Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.045, "reset_time": "2026-12-19T07:29:37Z"},
                                {"id": "3p-5h", "window": "5h", "disabled": True, "remaining_fraction": 1.0},
                            ],
                        },
                    ]
                },
            },
        }
    )

    class _FakeProc:
        def __init__(self, out: str, err: str = "", rc: int = 0, timeout_exc: bool = False) -> None:
            self._out = out
            self._err = err
            self.returncode = rc
            self._timeout_exc = timeout_exc

        def communicate(self, timeout: float = 35.0):
            if self._timeout_exc:
                raise subprocess.TimeoutExpired(["agy"], timeout)
            return self._out, self._err

        def kill(self) -> None:
            pass

        def wait(self) -> int:
            return self.returncode

        def poll(self):
            return self.returncode

    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: _FakeProc("\x1b[32m" + sample_json + "\x1b[0m"))
    res = prov.fetch(tmp_path, 10.0)
    assert [r.id for r in res] == ["agy-gemini", "agy-claude"]
    assert res[0].status == "ok"
    assert [(g.period, g.remaining_pct) for g in res[0].gauges] == [("周", 60.1), ("5h", 90.0)]
    assert res[0].gauges[0].resets_at is None
    assert res[1].status == "ok"
    assert [(g.period, g.remaining_pct) for g in res[1].gauges] == [("周", 4.5)]
    assert res[1].gauges[0].resets_at == "2026-12-19T07:29:37Z"

    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: _FakeProc("", timeout_exc=True))
    res_to = prov.fetch(tmp_path, 1.0)
    assert all(r.status == "timeout" and r.error_code == "timeout" for r in res_to)

    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: _FakeProc("", "Error: not logged in", rc=1))
    res_auth = prov.fetch(tmp_path, 5.0)
    assert all(r.status == "auth_required" and r.error_code == "auth_required" for r in res_auth)


def test_kimi_oauth_refresh_and_usages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prov = KimiProvider()
    assert prov.detect(tmp_path) is False

    cred_path = tmp_path / ".kimi" / "credentials" / "kimi-code.json"
    cred_path.parent.mkdir(parents=True)
    old_tok = _fake_jwt("user-42")
    new_tok = _fake_jwt("user-42") + "_new"
    cred_path.write_text(
        json.dumps(
            {
                "access_token": old_tok,
                "refresh_token": "rt-old",
                "expires_at": time.time() + 10,  # within 60s -> triggers preemptive refresh
            }
        ),
        encoding="utf-8",
    )
    assert prov.detect(tmp_path) is True

    calls: list[str] = []

    def _fake_urlopen(req, timeout=10):
        calls.append(req.full_url)
        if "oauth/token" in req.full_url:
            return _FakeHTTPResp({"access_token": new_tok, "refresh_token": "rt-new", "expires_in": 3600})
        assert req.get_header("Authorization") == f"Bearer {new_tok}"
        return _FakeHTTPResp(
            {
                "usages": {
                    "limit_30d": {"used_ratio": 0.75, "reset_time": "2026-12-28T04:44:44Z"},
                    "limit_7d": {"used_ratio": 0.40, "reset_time": "2026-12-17T04:44:44Z"},
                    "limit_5h": {"used_ratio": 0.0, "reset_time": "2026-12-16T16:44:44Z"},
                }
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    res = prov.fetch(tmp_path, 5.0)
    assert len(res) == 1
    assert res[0].status == "ok"
    assert [(g.period, g.remaining_pct) for g in res[0].gauges] == [
        ("月", 25.0),
        ("周", 60.0),
        ("5h", 100.0),
    ]
    assert any("oauth/token" in u for u in calls)
    saved = json.loads(cred_path.read_text(encoding="utf-8"))
    assert saved["access_token"] == new_tok
    assert saved["refresh_token"] == "rt-new"
    assert stat.S_IMODE(cred_path.stat().st_mode) == 0o600

    # Also test HTTP 401 retry path when expires_at is still far in the future
    tok_stale = _fake_jwt("user-42") + "_stale"
    tok_retried = _fake_jwt("user-42") + "_retried"
    cred_path.write_text(
        json.dumps({"access_token": tok_stale, "refresh_token": "rt-retry", "expires_at": time.time() + 3600}),
        encoding="utf-8",
    )

    def _fake_401_then_ok(req, timeout=10):
        if "oauth/token" in req.full_url:
            return _FakeHTTPResp({"access_token": tok_retried, "refresh_token": "rt-after", "expires_in": 3600})
        if req.get_header("Authorization") == f"Bearer {tok_stale}":
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))
        assert req.get_header("Authorization") == f"Bearer {tok_retried}"
        return _FakeHTTPResp({"usages": {"limit_7d": {"used_ratio": 0.25}, "limit_5h": {"used_ratio": 0.1}}})

    monkeypatch.setattr("urllib.request.urlopen", _fake_401_then_ok)
    res_retry = prov.fetch(tmp_path, 5.0)
    assert res_retry[0].status == "ok"
    assert [(g.period, g.remaining_pct) for g in res_retry[0].gauges] == [("周", 75.0), ("5h", 90.0)]


@pytest.fixture
def kimi_refresh(tmp_path, monkeypatch):
    from ai_quota_daemon.runner import run_refresh
    from ai_quota_daemon.store import snapshot_path

    cred = tmp_path / ".kimi/credentials/kimi-code.json"
    cred.parent.mkdir(parents=True)
    cred.write_text(json.dumps({"access_token": "fixture"}))
    monkeypatch.delenv("KIMI_AUTH_TOKEN", raising=False)

    def refresh(payload, *, stream=False):
        calls = []

        def respond(req, timeout):
            calls.append((req.get_method(), req.full_url))
            if isinstance(payload, Exception):
                raise payload
            return _FakeHTTPResp(payload)

        monkeypatch.setattr("urllib.request.urlopen", respond)
        out = io.StringIO()
        run_refresh(tmp_path, plugins=[KimiProvider()], provider_filter="kimi-code",
                    lock_checker=lambda: False, stream=stream, out_stream=out)
        assert calls == [("GET", "https://api.kimi.com/coding/v1/usages")]
        snapshot = json.loads(snapshot_path(tmp_path).read_text())
        assert snapshot["schema_version"] == 2
        row = next(c for c in snapshot["channels"] if c["id"] == "kimi")
        if stream:
            event = next(e for e in map(json.loads, out.getvalue().splitlines()) if e["event"] == "provider")
            assert event["channels"] == [row]
        return row

    return refresh


@pytest.mark.parametrize("total,week,expected,stream", [
    (1, 0.2, (0, 80), False),
    (1, 1, (0, 0), True),
    ("0.625", "1", (37.5, 0), False),
    (0, 0.2, (100, 80), True),
])
def test_kimi_shared_month_replaces_cached_month(kimi_refresh, total, week, expected, stream):
    from ai_quota_daemon.schema import utc_iso

    now = time.time()
    old, month, weekly, short = [utc_iso(now + t) for t in (86400, 864000, 172800, 3600)]
    previous = kimi_refresh({"usages": {"limit_30d": {"used_ratio": 0.773, "reset_time": old}}})
    assert previous["gauges"][0]["remaining_pct"] == 22.7
    row = kimi_refresh({"usages": {
        "limit_month_total": {"used_ratio": total, "reset_time": month},
        "limit_month_code": {"used_ratio": 0.25, "reset_time": old},
        "limit_7d": {"used_ratio": week, "reset_time": weekly},
        "limit_5h": {"used_ratio": 0, "reset_time": short},
    }}, stream=stream)
    assert row["status"] == "ok"
    assert [(g["period_id"], g["period"], g["window_minutes"], g["remaining_pct"], g["resets_at"])
            for g in row["gauges"]] == [
        ("month", "月", 43200, expected[0], month), ("week", "周", 10080, expected[1], weekly),
        ("5h", "5h", 300, 100, short),
    ]


@pytest.mark.parametrize("alias", ["limit_30d", "limit_1m", "limit_monthly", "monthly"])
def test_kimi_old_month_alias_only_without_shared_fields(kimi_refresh, alias):
    usages = {alias: {"remaining_ratio": 0.75}}
    assert kimi_refresh({"usages": usages})["gauges"][0]["remaining_pct"] == 75
    usages.update(limit_month_total={"used_ratio": 0.45}, limit_month_code={"used_ratio": 1})
    row = kimi_refresh({"usages": usages})
    assert [(g["period"], g["remaining_pct"], g["resets_at"]) for g in row["gauges"]] == [
        ("月", 55, None)]


@pytest.mark.parametrize("monthly", [
    {"limit_month_code": {"used_ratio": 0.9}},
    {"limit_month_total": None},
    {"limit_month_total": {"remaining_ratio": 0.8}},
    *({"limit_month_total": {"used_ratio": bad}} for bad in
      (None, True, -0.1, 1.1, "NaN", "inf", "75%", "0_1", "", {}, 10**400)),
])
def test_kimi_invalid_or_code_only_month_cannot_use_old_sources(kimi_refresh, monthly):
    row = kimi_refresh({
        "usages": {**monthly, "limit_30d": {"used_ratio": 0.25},
                   "limit_7d": {"used_ratio": 0.2}, "limit_5h": {"used_ratio": 0}},
        "limits": [{"window": {"duration": 30, "timeUnit": "DAY"},
                    "detail": {"limit": 100, "remaining": 40}}],
    })
    assert row["status"] == "ok"
    assert [(g["period"], g["remaining_pct"]) for g in row["gauges"]] == [("周", 80), ("5h", 100)]


@pytest.mark.parametrize("monthly", [{}, {"limit_month_code": {"used_ratio": 0.2}},
                                     {"limit_month_total": {"used_ratio": "invalid"}}])
@pytest.mark.parametrize("reset_offset", [86400, -60, None])
def test_kimi_missing_month_is_not_refreshed_from_history(kimi_refresh, monthly, reset_offset):
    from ai_quota_daemon.schema import utc_iso

    reset = utc_iso(time.time() + reset_offset) if reset_offset else None
    kimi_refresh({"usages": {"limit_30d": {"used_ratio": 0.773, "reset_time": reset}}})
    row = kimi_refresh({"usages": {**monthly, "limit_7d": {"used_ratio": 0.2}}}, stream=True)
    assert row["status"] == "ok"
    assert [(g["period"], g["remaining_pct"]) for g in row["gauges"]] == [("周", 80)]


def test_kimi_no_month_from_coding_scope_or_ambiguous_usage(kimi_refresh, monkeypatch):
    monkeypatch.setenv("KIMI_AUTH_TOKEN", "fixture")
    weekly = {"limit_7d": {"used_ratio": 0.5, "reset_time": "2030-01-07T00:00:00Z"}}
    row = kimi_refresh({"usages": weekly})
    assert [g["period"] for g in row["gauges"]] == ["周"]
    row = kimi_refresh({"usages": {**weekly, "limit_month_code": {"used_ratio": 0.2}},
                        "usage": {"limit": 100, "used": 60, "resetTime": "2030-02-01T00:00:00Z"}})
    assert [g["period"] for g in row["gauges"]] == ["周"]


def test_kimi_no_valid_window_preserves_only_stale_history(kimi_refresh):
    code_only = {"usages": {"limit_month_code": {"used_ratio": 0.1}}}
    missing = kimi_refresh(code_only)
    assert (missing["status"], missing["error_code"], missing["gauges"]) == ("error", "parse", [])
    old = kimi_refresh({"usages": {"limit_month_total": {"used_ratio": 1}}})
    for payload, error in [(code_only, "parse"), (TimeoutError(), "timeout")]:
        row = kimi_refresh(payload)
        assert (row["status"], row["error_code"]) == ("stale", error)
        assert row["gauges"] == old["gauges"] and row["updated_at"] == old["updated_at"]


def test_kimi_new_cycle_replaces_spent_month(kimi_refresh):
    from ai_quota_daemon.schema import utc_iso

    now = time.time()
    spent = {"used_ratio": 1, "reset_time": utc_iso(now - 60)}
    assert kimi_refresh({"usages": {"limit_month_total": spent}})["gauges"][0]["remaining_pct"] == 0
    reset = utc_iso(now + 30 * 86400)
    row = kimi_refresh({"usages": {"limit_month_total": {"used_ratio": "0", "reset_time": reset}}})
    assert [(g["period"], g["remaining_pct"], g["resets_at"]) for g in row["gauges"]] == [("月", 100, reset)]


def test_bailian_console_and_usage_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BL_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    prov = BailianProvider()
    assert prov.detect(tmp_path) is False

    bl_bin = tmp_path / ".local" / "bin" / "bl"
    bl_bin.parent.mkdir(parents=True)
    bl_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    bl_bin.chmod(0o755)
    assert prov.detect(tmp_path) is True

    # 1. Primary console call succeeds
    console_out = json.dumps(
        {
            "code": "200",
            "data": {
                "DataV2": {
                    "data": {
                        "data": {
                            "per1MonthPercentage": 0.25,
                            "per1MonthUsedCredits": 25000,
                            "per1MonthTotalCredits": 100000,
                            "per1MonthResetTime": 1798473600000,
                        }
                    }
                }
            },
        }
    )
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=console_out, stderr=""),
    )
    res = prov.fetch(tmp_path, 10.0)
    assert res[0].status == "ok"
    assert res[0].gauges[0].period == "月"
    assert res[0].gauges[0].remaining_pct == 75.0
    assert res[0].credits is not None
    assert res[0].credits.remaining == 75000.0

    # 2. Console fails -> fallback to `bl usage token-plan --output json`
    def _fake_run(cmd, **kw):
        if "console" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="err")
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps(
                {
                    "per1MonthPercentage": 1,
                    "per1MonthResetTime": 1798473600000,
                    "hasQuotaData": True,
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("subprocess.run", _fake_run)
    res_fb = prov.fetch(tmp_path, 10.0)
    assert res_fb[0].status == "ok"
    assert res_fb[0].gauges[0].remaining_pct == 0.0


def test_codex_and_antigravity_default_timeouts_keep_headroom() -> None:
    """Defaults must absorb slow real CLIs: `codex app-server` startup and 38-68s `agy` runs."""
    assert CodexProvider.default_timeout == 30.0
    assert CodexProvider.default_retries == 1
    assert AntigravityProvider.default_timeout == 75.0
    assert AntigravityProvider.default_retries == 1


def test_bailian_usage_fallback_passes_full_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The `bl usage token-plan` fallback must receive the caller timeout unclamped."""
    monkeypatch.delenv("BL_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    bl_bin = tmp_path / ".local" / "bin" / "bl"
    bl_bin.parent.mkdir(parents=True)
    bl_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    bl_bin.chmod(0o755)

    seen_timeouts: list[float | None] = []

    def _fake_run(cmd, **kw):
        seen_timeouts.append(kw.get("timeout"))
        if "console" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="err")
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps(
                {
                    "per1MonthPercentage": 1,
                    "per1MonthResetTime": 1798473600000,
                    "hasQuotaData": True,
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("subprocess.run", _fake_run)
    res = BailianProvider().fetch(tmp_path, 35.0)

    assert seen_timeouts == [35.0, 35.0]
    assert res[0].status == "ok"


def test_antigravity_passes_full_timeout_to_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quota fetch and the isolated account probe must hand `agy` the unclamped timeout."""
    monkeypatch.delenv("AGY_BIN", raising=False)
    fake_agy = tmp_path / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_agy.chmod(0o755)

    seen_timeouts: list[float | None] = []

    class _FakeProc:
        pid = 4242
        returncode = 1

        def communicate(self, timeout: float | None = None):
            seen_timeouts.append(timeout)
            return "", "Error: not logged in"

        def poll(self):
            return 1

        def wait(self) -> int:
            return 1

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _FakeProc())

    results = AntigravityProvider().fetch(tmp_path, 60.0)
    assert all(r.status == "auth_required" for r in results)
    assert seen_timeouts == [60.0]

    isolated = antigravity_mod._run_isolated_agy(fake_agy, tmp_path / ".gemini", 60.0)
    assert isolated["error_code"] == "auth_blocked"
    assert seen_timeouts == [60.0, 60.0]


def test_minimax_detect_fetch_and_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIMAX_CODING_API_KEY", raising=False)
    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    prov = MiniMaxProvider()
    assert prov.detect(tmp_path) is False

    cfg = tmp_path / ".config" / "ai-quota-hud" / "minimax.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"api_key": "mm-test-key"}), encoding="utf-8")
    assert prov.detect(tmp_path) is True

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _FakeHTTPResp(
            {
                "model_remains": [
                    {
                        "current_interval_remaining_percent": 95,
                        "end_time": 1797445713591,
                        "current_weekly_remaining_percent": 32.5,
                        "weekly_end_time": 1797589152567,
                    }
                ],
                "base_resp": {"status_code": 0, "status_msg": "success"},
            }
        ),
    )
    res = prov.fetch(tmp_path, 5.0)
    assert res[0].status == "ok"
    assert [(g.period, g.remaining_pct) for g in res[0].gauges] == [("周", 32.5), ("5h", 95.0)]

    def _raise_timeout(req, timeout=10):
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", _raise_timeout)
    res_to = prov.fetch(tmp_path, 1.0)
    assert res_to[0].status == "timeout"
    assert res_to[0].error_code == "timeout"


def test_workbuddy_detect_fetch_and_auth_expired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKBUDDY_COOKIE", raising=False)
    monkeypatch.delenv("WORKBUDDY_BEARER_TOKEN", raising=False)
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    prov = WorkBuddyProvider()
    assert prov.detect(tmp_path) is False

    wb_cfg = tmp_path / ".config" / "ai-quota-hud" / "workbuddy-session.json"
    wb_cfg.parent.mkdir(parents=True)
    wb_cfg.write_text(json.dumps({"cookie": "session=abc", "user_agent": "UA"}), encoding="utf-8")
    assert prov.detect(tmp_path) is True

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _FakeHTTPResp(
            {
                "code": 0,
                "data": {
                    "Packages": [
                        {
                            "CapacityUnit": "Credits",
                            "CycleTotalCapacity": 50000,
                            "CycleRemainCapacity": 12500,
                            "CycleEndTime": 1798104860,
                        }
                    ]
                },
            }
        ),
    )
    res = prov.fetch(tmp_path, 5.0)
    assert res[0].status == "ok"
    assert res[0].gauges[0].period == "月"
    assert res[0].gauges[0].remaining_pct == 25.0
    assert res[0].credits is not None
    assert res[0].credits.total == 50000.0
    assert res[0].credits.used == 37500.0
    assert res[0].credits.remaining == 12500.0

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=10: _FakeHTTPResp({"code": 401, "msg": "expired"}))
    res_exp = prov.fetch(tmp_path, 5.0)
    assert res_exp[0].status == "auth_required"
    assert res_exp[0].error_code == "auth_required"


def test_kimi_primary_month_and_distinct_week():
    from ai_quota_daemon.providers.kimi import _parse_kimi_usages_payload
    data = {
        "usage": {"limit": "100", "used": "75", "resetTime": "2027-02-01T00:00:00Z"},
        "limits": [
            {"window": {"duration": 7, "timeUnit": "DAY"},
             "detail": {"limit": "80", "remaining": "40", "resetTime": "2027-01-09T00:00:00Z"}},
            {"window": {"duration": 300, "timeUnit": "MINUTE"},
             "detail": {"limit": "10", "remaining": "9", "resetTime": "2027-01-05T01:00:00Z"}},
        ],
    }
    assert [(g.period, g.remaining_pct, g.resets_at) for g in _parse_kimi_usages_payload(data)] == [
        ("月", 25, "2027-02-01T00:00:00Z"), ("周", 50, "2027-01-09T00:00:00Z"),
        ("5h", 90, "2027-01-05T01:00:00Z")]
    data["limits"].pop(0)
    data["usages"] = {"limit_7d": {"used_ratio": 0.75, "reset_time": "2027-01-31T23:59:59Z"}}
    assert [g.period for g in _parse_kimi_usages_payload(data)] == ["周", "5h"]


@pytest.mark.parametrize("stamp,expected", [(None, None), ("1801440000000", "2027-02-01T00:00:00Z")])
def test_workbuddy_cycle_reset(stamp, expected, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKBUDDY_COOKIE", "sample=demo")
    package = {"CapacityUnit": "Credits", "CycleTotalCapacity": "52600", "CycleRemainCapacity": "197"}
    if stamp:
        package["CycleEndTime"] = stamp
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: _FakeHTTPResp(
        {"code": 0, "data": {"Packages": [package]}}))
    result = WorkBuddyProvider().fetch(tmp_path, 1)[0]
    assert result.gauges[0].resets_at == expected
    assert result.credits.remaining == 197
    assert result.credits.total == 52600
    package.clear()
    assert WorkBuddyProvider().fetch(tmp_path, 1)[0].status != "ok"


def test_workbuddy_paid_and_free_package_reset_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WORKBUDDY_COOKIE", "sample=demo")

    def fake_paid(req, timeout=10):
        url = req.full_url
        if url.endswith("get-user-resource-summary"):
            return _FakeHTTPResp(
                {
                    "code": 0,
                    "data": {
                        "SubscriptionPackageCode": "PKG_VIP",
                        "Packages": [
                            {"PackageCode": "PKG_BONUS", "CapacityUnit": "credits", "CycleTotalCapacity": "2600", "CycleRemainCapacity": "197.97"},
                            {"PackageCode": "PKG_VIP", "CapacityUnit": "credits", "CycleTotalCapacity": "50000", "CycleRemainCapacity": "0"},
                        ],
                    },
                }
            )
        if url.endswith("get-user-resource-paid-packages"):
            return _FakeHTTPResp(
                {
                    "code": 0,
                    "data": {
                        "Accounts": [
                            {
                                "PackageCode": "PKG_VIP",
                                "Status": 3,
                                "CycleEndTime": "2026-12-24 17:34:19",
                                "DeductionEndTime": 1798104859000,
                            }
                        ]
                    },
                }
            )
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr("urllib.request.urlopen", fake_paid)
    res = WorkBuddyProvider().fetch(tmp_path, 5.0)[0]
    assert res.status == "ok"
    assert res.gauges[0].resets_at == "2026-12-24T09:34:19Z"
    assert res.credits is not None
    assert res.credits.remaining == pytest.approx(197.97)
    assert res.credits.total == pytest.approx(52600.0)

    # Fallback: paid-packages HTTP 400 -> free-packages naive CST CycleEndTime
    def fake_free_fallback(req, timeout=10):
        url = req.full_url
        if url.endswith("get-user-resource-summary"):
            return _FakeHTTPResp(
                {
                    "code": 0,
                    "data": {
                        "Packages": [
                            {"PackageCode": "PKG_BONUS", "CapacityUnit": "credits", "CycleTotalCapacity": "200", "CycleRemainCapacity": "100"},
                        ],
                    },
                }
            )
        if url.endswith("get-user-resource-paid-packages"):
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b""))
        return _FakeHTTPResp(
            {
                "code": 0,
                "data": {
                    "Accounts": [
                        {"PackageCode": "PKG_BONUS", "Status": 3, "CycleEndTime": "2026-12-20 00:00:00"},
                        {"PackageCode": "PKG_BONUS", "Status": 0, "CycleEndTime": "2027-01-15 15:17:02"},
                        {"PackageCode": "PKG_BONUS", "Status": 0, "CycleEndTime": "2027-01-16 11:00:25"},
                    ]
                },
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_free_fallback)
    res_free = WorkBuddyProvider().fetch(tmp_path, 5.0)[0]
    assert res_free.status == "ok"
    assert res_free.gauges[0].resets_at == "2027-01-15T07:17:02Z"

    # Non-fatal secondary error still preserves credits
    def fake_secondary_down(req, timeout=10):
        if req.full_url.endswith("get-user-resource-summary"):
            return _FakeHTTPResp(
                {
                    "code": 0,
                    "data": {
                        "SubscriptionPackageCode": "PKG_VIP",
                        "Packages": [
                            {"PackageCode": "PKG_VIP", "CapacityUnit": "credits", "CycleTotalCapacity": "1000", "CycleRemainCapacity": "500"},
                        ],
                    },
                }
            )
        raise TimeoutError("timed out")

    monkeypatch.setattr("urllib.request.urlopen", fake_secondary_down)
    res_down = WorkBuddyProvider().fetch(tmp_path, 5.0)[0]
    assert res_down.status == "ok"
    assert res_down.gauges[0].resets_at is None
    assert res_down.credits is not None and res_down.credits.remaining == 500.0


@pytest.mark.parametrize("case", [
    "unconfigured", "unbound", "other-account", "wrong-window", "stale", "expired-reset",
])
def test_kimi_ignores_legacy_month_files(tmp_path, kimi_refresh, monkeypatch, case):
    from ai_quota_daemon.schema import utc_iso

    root = tmp_path / ".config/ai-quota-hud"
    root.mkdir(parents=True)
    now = time.time()
    week, short, month = [utc_iso(now + days * 86400) for days in (3, 0.1, 19)]
    config, widget, dates = root / "kimi-monthly-source.json", tmp_path / "widget", tmp_path / "dates"
    if case != "unconfigured":
        config.write_text(json.dumps({"snapshot": widget.name, "resets": dates.name}))
    row = {"provider": "kimi", "updatedAt": utc_iso(now - 7200 if case == "stale" else now),
           "primary": {"resetsAt": short if case == "wrong-window" else week},
           "secondary": {"resetsAt": short},
           "usageRows": [{"id": "kimi-monthly", "percentLeft": 22.7}]}
    resets = {"kimi_monthly": utc_iso(now - 100) if case == "expired-reset" else month}
    if case == "other-account":
        row["account_fp8"] = resets["kimi_fp8"] = "deadbeef"
        (tmp_path / ".kimi/credentials/kimi-code.json").write_text(
            json.dumps({"access_token": _fake_jwt("current")}))
    widget.write_text(json.dumps({"entries": [row]}))
    dates.write_text(json.dumps(resets))

    accesses = []

    def track(method):
        def record(path, *args, **kwargs):
            if path in (config, widget, dates):
                accesses.append(path.name)
            return method(path, *args, **kwargs)
        return record

    monkeypatch.setattr(Path, "stat", track(Path.stat))
    monkeypatch.setattr(Path, "open", track(Path.open))
    windows = {"limit_7d": {"used_ratio": 0.2, "reset_time": week},
               "limit_5h": {"used_ratio": 0, "reset_time": short}}
    for shared in ({}, {"limit_month_code": {"used_ratio": 0.3}}, {"limit_month_total": None},
                   {"limit_month_total": {"used_ratio": "0_1", "reset_time": month}}):
        kimi_refresh({"usages": {"limit_30d": {"used_ratio": 0.773, "reset_time": month}}})
        fresh = kimi_refresh({"usages": {**windows, **shared}}, stream=True)
        assert fresh["status"] == "ok"
        assert [(g["period"], g["remaining_pct"], g["resets_at"]) for g in fresh["gauges"]] == [
            ("周", 80, week), ("5h", 100, short)]
    assert accesses == []


@pytest.mark.parametrize("alias", ["resetTime", "resets_at"])
def test_kimi_shared_month_uses_only_its_own_reset(kimi_refresh, alias):
    from ai_quota_daemon.schema import utc_iso

    now = time.time()
    old, week, short, new = [utc_iso(now + t) for t in (86400, 172800, 3600, 864000)]
    windows = {"limit_7d": {"used_ratio": 0.2, alias: week}, "limit_5h": {"used_ratio": 0, alias: short}}

    def read(**monthly):
        row = kimi_refresh({"usages": {**windows, **monthly}}, stream=True)
        assert row["status"] == "ok"
        assert [(g["period"], g["remaining_pct"], g["resets_at"]) for g in row["gauges"][-2:]] == [
            ("周", 80, week), ("5h", 100, short)]
        return [(g["remaining_pct"], g["resets_at"]) for g in row["gauges"] if g["period"] == "月"]

    assert read(limit_30d={"used_ratio": 0.773, alias: old}) == [(22.7, old)]
    assert read(limit_month_total={"used_ratio": 1, alias: old}) == [(0, None)]
    assert read(limit_month_total={"used_ratio": "0_1", "reset_time": old}) == []
    assert read(limit_month_total={"used_ratio": 0, "reset_time": new, alias: old}) == [(100, new)]
