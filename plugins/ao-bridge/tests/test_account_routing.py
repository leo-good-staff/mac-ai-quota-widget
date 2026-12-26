"""Account routing regressions with separate AO directory and quota snapshot fixtures."""
import json
import os
from pathlib import Path
import time

import pytest

import ao_widget_snapshot as widget
from conftest import write_json
from helpers_quota import run_pool_cli
from test_account_links import anonymous_pool, ao, claim, execution, spawn_args


def member(key, pct, **extra):
    return dict(dict(account_key="acc_" + key[-1], identity_verified=True, source_kind="codex_home",
                     status="ok", is_default=key.endswith("a"), gen=1, updated_at=time.time(),
                     org_id="org", claim_digest=claim(key[-1]), account_fp8="abcd1234",
                     gauges=[dict(period="周", remaining_pct=pct)]), **extra)


def snapshot(**accounts):
    path = widget.daemon_snapshot_path()
    rows = [dict(id=k, accounts=v) for k, v in accounts.items()]
    write_json(path, dict(schema_version=2, generated_at=time.time(), channels=rows))
    return path


def registry():
    return Path(os.environ["AO_POOL_ACCOUNTS_FILE"])


def project(path, now):
    links = json.loads(Path(os.environ["AO_POOL_ACCOUNT_LINKS_FILE"]).read_text())["links"]
    return widget.daemon_bucket_quotas(path, now, links=links)


@pytest.fixture
def multi(iso_home, monkeypatch, ao, pool):
    ao.accounts[1].update(id="1a"*16, alias="第二号")
    ao.accounts.append(dict(execution("f"), provider="agy", id="agy-private-f"))
    write_json(registry(), dict(version=1, members=[
        dict(channel="ao-" + r["provider"], external_ref=r["id"], gen=1, ao_account_key="aoa_" + "0"*11 + k)
        for r, k in zip(ao.accounts, "abf")]))
    path = snapshot(codex=[member("a", 0), member("b", 60, alias="第二号")],
                    **{"agy-gemini": [member("f", 0)], "agy-claude": [member("f", 70)]})
    monkeypatch.setenv("AI_QUOTA_SNAPSHOT_FILE", str(path))
    pool.account_buckets()
    pools = iso_home / "pools.json"
    row = dict(channel="ao-codex", model="gpt-6.2-sol", harness="codex")
    write_json(pools, dict(version=1, pools=dict(worker=[row, dict(row, account="aoa_00000000000a"),
                                                        dict(row, account="aoa_00000000000b")])))
    monkeypatch.setenv("AI_QUOTA_POOLS", str(pools))
    return pools


def test_bucket_windows_and_identity(multi, ao, pool):
    views = project(widget.daemon_snapshot_path(), time.time())
    assert {k: v["remaining_pct"] for k, v in views.items()} == {
        "codex::aoa_00000000000a": 0, "codex::aoa_00000000000b": 60, "agy-gemini::aoa_00000000000f": 0, "agy-claude::aoa_00000000000f": 70}
    ao.accounts = [execution(k) for k in "abcdefg"]
    snapshot(codex=[member(k, 60) for k in "abcdefg"])
    pool.account_buckets()
    snapshot(codex=[member("a", 60, identity_verified=False), member("b", 60, org_id="other"),
                    member("c", 60, updated_at=time.time() - 901), member("d", None),
                    member("e", 65, status="signed_out"), member("f", 80, error_code="account_missing"),
                    member("g", 0, gauges=[{}, {"remaining_pct": 4}, {"remaining_pct": 70}])])
    buckets = pool.account_buckets()
    views = {k: buckets["codex::" + ao.key(k)] for k in "abcdefg"}
    for k in "abcdef":
        assert views[k]["remaining_pct"] is None
    assert views["d"]["error_code"] == "limits_missing"
    assert views["e"]["error_code"] == "auth_blocked"
    assert views["f"]["error_code"] == "account_missing"
    assert views["g"]["remaining_pct"] == 4


def test_editor_contract(pool, multi, monkeypatch):
    import account_routing as routing

    data = pool.pools_payload(multi, channel="ao-agy", model="claude-sonnet", async_catalog=True)
    assert data["pools_path"] == str(multi.resolve())
    assert data["model_capabilities"]["ao-agy"]["claude-sonnet"]["quota_provider"] == "agy-claude"
    assert pool.model_capability("ao-agy", "unclassified")["quota_provider"] == "unknown"
    assert pool.model_capability("ao-agy", "claude-code")["quota_provider"] == "unknown"
    agy, = data["channel_accounts"]["ao-agy"]
    assert "remaining_pct" not in agy
    assert agy["buckets"]["agy-claude"] == dict(status="ok", remaining_pct=70, error_code=None,
                                                   paired=True, link_state="paired", recommendation_eligible=True)
    assert agy["buckets"]["agy-gemini"]["remaining_pct"] == 0
    assert agy["runtime_lock_basis"] == "observable_only"
    assert not agy["runtime_lock_verified"] and not agy["exec_verified"]
    rows = data["roles"]["worker"]
    assert [r["account"] for r in rows] == ["default", "aoa_00000000000a", "aoa_00000000000b"]
    assert rows[0]["bucket_key"] == rows[2]["bucket_key"] == "codex::aoa_00000000000b"
    change = dict(role="worker", index=0, revision=data["revision"], pools_path=data["pools_path"])
    before = multi.read_bytes()
    for value in ("aoa_00000000000b", "a@invalid", "", None, "a"*16):
        with pytest.raises(ValueError):
            pool.update_pool_entry(multi, **change, account=value)
    assert multi.read_bytes() == before
    pool.update_pool_entry(multi, role="worker", index=1, weight=2, revision=data["revision"],
                           pools_path=data["pools_path"])
    with pytest.raises(ValueError):
        pool.update_pool_entry(multi, **change, action="delete")
    def edit(**fields):
        data = pool.pools_payload(multi, async_catalog=True)
        pool.update_pool_entry(multi, revision=data["revision"], pools_path=data["pools_path"],
                               role="worker", **fields)
    assert json.loads(multi.read_text())["pools"]["worker"][1]["account"] == "aoa_00000000000a"
    edit(index=0, action="delete")
    edit(index=0, account="default")
    native = routing.capability
    monkeypatch.setattr(routing, "capability", lambda p: dict(native(p), runtime_lock_verified=True,
                        exec_verified=True, runtime_lock_basis="platform_native_lock"))
    with pytest.raises(ValueError, match="重复"):
        edit(index=0, account="aoa_00000000000b")
    edit(index=0, account="aoa_00000000000a")
    assert json.loads(multi.read_text())["pools"]["worker"][0]["account"] == "aoa_00000000000a"
    with pytest.raises(ValueError, match="POOLS_SOURCE_MISMATCH"):
        pool.resolve_pools_path(str(multi.parent / "other.json"))


def test_strict_preview(multi, monkeypatch):
    import dashboard

    monkeypatch.setattr(dashboard, "alignment", lambda: "unknown")
    data = dashboard.snapshot()
    assert data["pools_path"] == str(multi.resolve())
    assert data["pools_revision"] == data["revision"]
    rows = data["rotation"]["candidates"]
    assert len(rows) == 2
    b, a = rows
    assert a["skip_reason"] == "exhausted" and a["merged_indices"] == [1] and b["merged_indices"] == [0, 2]
    assert a["binding_mode"] == b["binding_mode"] == "strict"
    assert b["candidate_key"] == "ao-codex|gpt-6.2-sol|aoa_00000000000b"
    assert all(p["candidate_key"] == b["candidate_key"] for p in data["rotation"]["preview"])
    assert data["rotation"]["preview"][0]["quota_pct"] == 60


def test_anonymous_readings_reach_dashboard_roles(ao, monkeypatch):
    import dashboard

    anonymous_pool(ao)
    monkeypatch.setattr(dashboard, "alignment", lambda: "unknown")
    role = dashboard.snapshot()["rotation_roles"]["worker"]
    # A nearly spent model no longer ranks beside the healthy one as an unknown reading.
    assert role["candidates"][0]["model"] == "gpt-6.3-astra"
    assert [pick["model"] for pick in role["preview"]] == ["gpt-6.3-astra"] * 3
    rows = {row["model"]: row for row in role["candidates"]}
    gemini = rows["gemini-helium-xhigh"]
    assert (gemini["quota_pct"], gemini["quota_state"], gemini["eligible"]) == (0.6, "measured", False)
    assert (gemini["skip_reason"], gemini["pacing"]["state"]) == ("low_quota", "deficit_severe")
    assert gemini["pacing"]["rho"] < 0.5 and gemini["pacing"]["mult"] == 0.25
    assert rows["gpt-6.3-astra"]["quota_pct"] == 59.0
    assert (rows["claude-sonnet"]["quota_pct"], rows["claude-sonnet"]["skip_reason"]) == (0.0, "exhausted")


@pytest.mark.parametrize("pct,expected", [(3, ["aoa_00000000000b"] * 3), (0, [])])
def test_zero_never_relaxed(multi, pct, expected):
    snapshot(codex=[member("a", 0), member("b", pct)])
    p = run_pool_cli(["rotation", "--dashboard", "--json", "--steps", "3"])
    assert p.returncode == 0, p.stderr
    role = json.loads(p.stdout)["roles"]["worker"]
    assert [item["resolved_account"] for item in role["next_picks"]] == expected
    assert all(item["skip_reason"] == "exhausted" for item in role["current"] if item["quota_pct"] == 0)


def test_http_account_writes(multi, monkeypatch):
    import dashboard
    import http.client
    import threading

    monkeypatch.setattr(dashboard, "snapshot", lambda: {})
    with dashboard.server(0) as srv:
        def call(body=None):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
            try:
                if body is None:
                    c.request("GET", "/v1/pools")
                else:
                    c.request("POST", "/v1/pools/update", json.dumps(body), {"Content-Type": "application/json"})
                resp = c.getresponse()
                return resp.status, json.loads(resp.read())
            finally:
                c.close()
        thread = threading.Thread(target=srv.serve_forever)
        thread.start()
        try:
            _, original = call()
            change = dict(role="worker", index=2, revision=original["revision"], pools_path=original["pools_path"])
            assert call(dict(change, account="aoa_00000000000b"))[0] == 400
            assert call(dict(change, pools_path="/wrong", weight=3))[1]["error"] == "POOLS_SOURCE_MISMATCH"
            assert call()[1]["revision"] == original["revision"]
            status, result = call(dict(change, weight=3))
            assert status == 200
            _, data = call()
            for key in ("pools_path", "revision"):
                assert result[key] == result["pools"][key] == data[key]
            assert data["roles"]["worker"][2]["account"] == "aoa_00000000000b"
        finally:
            srv.shutdown()
            thread.join()


def test_account_cli_pick_and_list(multi):
    result = run_pool_cli(["pick", "--role", "worker", "--peek", "--json", "--account", "第二号"])
    assert result.returncode == 0, result.stderr
    assert "1a"*16 not in result.stdout
    picked = json.loads(result.stdout)
    assert picked["binding_mode"] == "strict" and picked["resolved_account"] == "aoa_00000000000b"
    assert picked["command_hint"] is None
    listing = json.loads(run_pool_cli(["list", "--json"]).stdout)
    assert listing["pools_path"] == picked["pools_path"] == str(multi.resolve())
    assert listing["revision"] == picked["revision"]
    assert [r["quota_remaining_pct"] for r in listing["roles"]["worker"]] == [60, 0, 60]
    snapshot(codex=[member("a", 0), member("b", 0)])
    failed = run_pool_cli(["pick", "--role", "worker", "--json"])
    assert failed.returncode == 1 and "all_exhausted" in failed.stderr


def test_current_account_isolation(multi, ao, iso_home):

    snapshot(codex=[member("a", 85), member("b", 60)])
    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
echo "$@" >>"$HOME/observed"
case "$*" in
*working-one*) echo '{"accountId":"private-a"}';;
*) exit 1;;
esac
""")
    binary.chmod(0o700)
    sessions = [dict(id=name, harness="codex", model="gpt-6.2-sol", status=name.split("-")[0])
                for name in ["working-one", "working-unknown", "idle-one"]]
    ao.sessions = sessions
    result = run_pool_cli(["rotation", "--dashboard", "--json"])
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    role = out["roles"]["worker"]
    assert [r["active"] for r in role["current"]] == [1, 0]
    assert out["unattributed_active"] == 1
    assert role["next_picks"][0]["resolved_account"] == "aoa_00000000000b"
    assert "idle-one" not in (iso_home / "observed").read_text()
    assert "private-a" not in result.stdout


def test_cooldown_evidence_and_rotation(multi, iso_home, ao):
    state = iso_home / ".ao/state"
    model = "gpt-6.2-sol"
    snapshot(codex=[member("a", 90), member("b", 40)])
    path = state / "model-pool-cooldown.json"
    write_json(path, {model: dict(until=time.time()+60, identity_version=ao.members()["private-a"]["ao_identity_version"], account_key="aoa_00000000000a",
                                  channel="ao-codex"), "other": dict(until=time.time()+70)})
    command = ["pick", "--role", "worker", "--json"]
    picked = run_pool_cli(command)
    assert picked.returncode == 0, picked.stderr
    assert json.loads(picked.stdout)["resolved_account"] == "aoa_00000000000b"
    ledger = json.loads((state / "model-pool-rotation.json").read_text())["roles"]["worker"]
    assert ledger["events"][0]["bucket_key"] == ledger["last_bucket_key"] == "codex::aoa_00000000000b"
    assert "other" in json.loads(path.read_text())
    assert json.loads((state / "model-pool-rotation.json").read_text())["roles"]["worker"]["events"][0][
        "candidate_key"] == f"ao-codex|{model}|aoa_00000000000b"
    ao.accounts[0]["default"], ao.accounts[1]["default"] = False, True
    snapshot(codex=[member("a", 90, is_default=False), member("b", 45, is_default=True)])
    result = json.loads(run_pool_cli(["rotation", "--dashboard", "--json"]).stdout)
    rows = {r["resolved_account"]: r for r in result["roles"]["worker"]["current"]}
    assert rows["aoa_00000000000a"]["skip_reason"] == "cooldown" and not rows["aoa_00000000000a"]["used"]
    assert rows["aoa_00000000000b"]["skip_reason"] is None and rows["aoa_00000000000b"]["used"] == 1


@pytest.mark.parametrize("fast,setting,expected", [
    (True, "false", "STRICT_ACCOUNT_RUNTIME_LOCK_UNSUPPORTED"),
    (False, "true", "ACCOUNT_HANDOFF_ENABLED_FOR_STRICT_PIN"),
    (False, "null", "ACCOUNT_HANDOFF_STATE_UNKNOWN")])
def test_strict_retry_without_reselection(multi, iso_home, fast, setting, expected, ao):

    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
echo "$1 $2" >> "$HOME/calls"
case "$2" in
account.session) echo '{"accountId":"private-a"}';;
settings.get) echo '{"accountHandoff":%s}';;
*) echo '{"session":{"id":"demo-1"}}';;
esac
""" % setting)
    binary.chmod(0o700)
    row = dict(channel="ao-codex", harness="codex", model="gpt-6.2-sol")
    write_json(multi, dict(pools=dict(worker=[dict(row, account="aoa_00000000000b", fast=fast)])))
    ledger = iso_home / ".ao/state/model-pool-rotation.json"
    args = spawn_args()
    for i in range(2):
        result = run_pool_cli(args)
        assert result.returncode == 1 and expected in result.stderr
        assert ledger.stat().st_mode & 0o777 == 0o600
        data = json.loads(ledger.read_text())
        rec = data["dispatches"]["req-one"]
        assert rec["account_key"] == "aoa_00000000000b" and rec["binding_mode"] == "strict" and rec["fast"] == fast
        assert rec["state"] == "rejected_pregate" and rec["reject_code"] == expected
        assert not data["roles"] and not rec["rotation_recorded"]
        assert (iso_home / "calls").read_text().splitlines() == ["call settings.get"] * (i+1)
        for private in ["第二号", "1a"*16, args[-1], "private-a"]:
            assert private not in ledger.read_text() + result.stdout + result.stderr
        write_json(multi, dict(pools=dict(worker=[row])))
    before = ledger.read_bytes()
    conflict = run_pool_cli(args[:-1] + ["different task"])
    assert "REQUEST_ID_CONFLICT" in conflict.stderr and ledger.read_bytes() == before
    snapshot(codex=[member("a", 60)])
    auto = run_pool_cli(spawn_args("new-request") + ["--json"])
    assert auto.returncode == 0, auto.stderr
    assert json.loads(auto.stdout)["binding_mode"] == "auto"
    assert (iso_home / "calls").read_text().count("call account.session") == 1
    assert sum(p.endswith("/steer-or-send") for _, p, _ in ao.calls) == 1


def test_explicit_pin_and_merge_never_fall_through(multi, iso_home):
    # Give the merged default a strict lead without relying on the old quota tie-break.
    config = json.loads(multi.read_text())
    for row in config["pools"]["worker"][:2]:
        row["weight"] = 2
    write_json(multi, config)
    snapshot(codex=[member("a", 75), member("b", 60, alias="第二号")])
    for i, options in enumerate([[], ["--account", "第二号"], ["--account", "default"]]):
        p = run_pool_cli(spawn_args(f"request-{i}") + options)
        assert p.returncode != 0 and "第二号" not in p.stderr
    ledger = json.loads((iso_home / ".ao/state/model-pool-rotation.json").read_text())
    assert not ledger["roles"]
    assert ledger["dispatches"]["request-0"]["account_key"] == "aoa_00000000000a"
    assert ledger["dispatches"]["request-1"]["account_key"] == "aoa_00000000000b"


class LockedStub:
    """Hypothetical verified, independent runtime lock. No production transport."""
    def __init__(self):
        self.calls = []
        self.accepted = set()
        self.expected = "1a"*16
        self.fresh = True

    def capability(self, provider):
        import account_routing
        return dict(account_routing.capability(provider), runtime_lock_basis="platform_native_lock",
                    exec_verified=True, runtime_lock_verified=True, independent_lock=True)

    def create_locked_empty(self, request, target, model, effort):
        assert target == "1a"*16
        self.calls.append("create")
        return "demo-1", self.fresh

    def inspect(self, sid, request):
        self.calls.append("inspect")
        return self.expected, True, True, True  # actual ID, lock, owned, empty

    def kill(self, sid):
        self.calls.append("kill")

    def prepare_fast_and_verify(self, sid, effort):
        self.calls.append("fast")
        return True

    def delivered(self, sid, request):
        return request in self.accepted

    def send(self, sid, request, prompt):
        assert prompt == "sensitive test body"
        self.calls.append("send")
        self.accepted.add(request)
        return {"duplicate": True}


@pytest.fixture
def bound_spawn(multi, iso_home, pool):
    from argparse import Namespace
    config = json.loads(multi.read_text())
    config["pools"]["worker"][2]["fast"] = True
    write_json(multi, config)
    args = Namespace(client_request_id="req-one", prompt="sensitive test body", prompt_file=None, account=None,
                     project="demo", role="worker", name="demo", branch=None, base=None, parent_session="parent",
                     exclude_model=[], exclude_family=[], no_quota=False, no_rotate=False, window_min=60,
                     dry_run=False, pools=None, no_watchdog=True)
    return lambda platform: pool.cmd_spawn(args, platform=platform), iso_home / ".ao/state/model-pool-rotation.json"


def test_verified_concurrent_and_repair(bound_spawn, multi):
    from concurrent.futures import ThreadPoolExecutor
    run, path = bound_spawn
    platform = LockedStub()
    with ThreadPoolExecutor(3) as executor:
        assert list(executor.map(run, [platform]*3)) == [0, 0, 0]
    assert platform.calls == ["create", "inspect", "inspect", "fast", "inspect", "send"]
    data = json.loads(path.read_text())
    assert len(data["roles"]["worker"]["events"]) == 1
    role = data["roles"]["worker"]
    bucket = "codex::" + role["last_candidate_key"].split("|")[-1]
    assert role["events"][0]["bucket_key"] == role["last_bucket_key"] == bucket
    data["dispatches"]["req-one"]["rotation_recorded"] = False
    data["roles"] = {}
    write_json(path, data)
    multi.unlink()
    assert run(platform) == 0 and platform.calls.count("send") == 1
    repaired = json.loads(path.read_text())["roles"]["worker"]
    assert repaired["last_bucket_key"] == repaired["events"][0]["bucket_key"] == bucket
    assert len(json.loads(path.read_text())["roles"]["worker"]["events"]) == 1


def test_delivery_lost_then_reconcile(bound_spawn):
    run, path = bound_spawn
    platform = LockedStub()
    def lost(sid, request, prompt):
        platform.accepted.add(request)
        platform.calls.append("send")
        raise TimeoutError("private-a")
    platform.send = lost
    assert run(platform) == 1
    assert not json.loads(path.read_text())["roles"]
    assert run(platform) == 0 and platform.calls.count("send") == 1
    assert len(json.loads(path.read_text())["roles"]["worker"]["events"]) == 1


@pytest.mark.parametrize("mismatch,fresh,busy,kill", [
    (True, True, False, True), (True, False, False, False), (True, True, True, False),
    (False, True, True, False)])
def test_recheck_before_prepare_or_cleanup(bound_spawn, mismatch, fresh, busy, kill):
    run, path = bound_spawn
    platform = LockedStub()
    platform.fresh = fresh
    def inspect(sid, request):
        platform.calls.append("inspect")
        empty = not busy or platform.calls.count("inspect") == 1
        return "other" if mismatch else platform.expected, True, True, empty
    platform.inspect = inspect
    assert run(platform) == 1
    assert ("kill" in platform.calls) == kill
    assert not {"send", "fast"}.intersection(platform.calls)
    assert not json.loads(path.read_text())["roles"]


def test_retry_rechecks_mapping(bound_spawn, ao):
    run, path = bound_spawn
    assert run(None) == 1
    ao.accounts[1]["subjectId"] = "changed"
    platform = LockedStub()
    assert run(platform) == 1 and not platform.calls
    assert json.loads(path.read_text())["dispatches"]["req-one"]["reject_code"] == "ACCOUNT_MAPPING_CHANGED"


@pytest.mark.parametrize("state,expected", [("auth_blocked", "auth_blocked"),
                                            ("account_missing", "account_missing"),
                                            ("unknown", "unknown")])
def test_registry_revokes_old_reading(multi, state, expected):
    path = registry()
    data = json.loads(path.read_text())
    data["members"][0].update(state=state, identity_verified=False)
    write_json(path, data)
    views = project(widget.daemon_snapshot_path(), time.time())
    assert views["codex::aoa_00000000000a"]["error_code"] == expected
    assert views["codex::aoa_00000000000a"]["remaining_pct"] is None
    assert views["codex::aoa_00000000000b"]["remaining_pct"] == 60
    if expected != "unknown":
        assert views["codex::aoa_00000000000a"]["routing_effect"] == "blocked"


def test_no_identity_no_timestamp_still_blocks(multi):
    path = snapshot(codex=[member("a", None, identity_verified=False, updated_at=None, status="auth_required",
                                  error_code="auth_blocked"),
                           member("b", None, identity_verified=False, updated_at=None, status="unknown",
                                  error_code="account_missing")])
    views = project(path, time.time())
    codex = [v for k, v in views.items() if k.startswith("codex::")]
    assert [v["error_code"] for v in codex] == ["auth_blocked", "account_missing"]
    assert all(v["routing_effect"] == "blocked" for v in codex)


def test_invalid_registry_and_generation(multi):
    path = registry()
    data = json.loads(path.read_text())
    data["members"][0]["ao_identity_version"] = claim("changed")
    write_json(path, data)
    def views():
        return project(widget.daemon_snapshot_path(), time.time())
    assert views()["codex::aoa_00000000000a"]["remaining_pct"] is None
    assert views()["codex::aoa_00000000000b"]["remaining_pct"] == 60
    path.write_text("{")
    assert not views() and "codex" in views().managed
    path.unlink()
    assert not views() and "codex" in views().managed


def test_current_generation_only(multi, pool, monkeypatch):
    path = registry()
    data = json.loads(path.read_text())
    previous = dict(data["members"][0], ao_account_key="aoa_123456789abc", identity_verified=False, state="account_missing")
    data["members"].insert(0, previous)
    write_json(path, data)
    monkeypatch.setattr(pool, "read_ao_action", lambda *args: {"accounts": {"codex": "private-a", "agy": "unrelated"}})
    def current():
        return pool.session_account("codex", "demo", widget.registry_members("ao-codex"), time.monotonic()+1)
    assert current() == "aoa_00000000000a"
    previous.update(identity_verified=True, state="active")
    write_json(path, data)
    assert current() is None
    assert project(widget.daemon_snapshot_path(), time.time())["codex::aoa_00000000000b"]["remaining_pct"] == 60


def test_bucket_cache_override_and_cooldown(multi, iso_home):
    state = iso_home / ".ao/state"
    command = ["quota", "set", "codex", "40", "--account", "aoa_00000000000b"]
    result = run_pool_cli(command)
    assert result.returncode == 0, result.stderr
    quota = run_pool_cli(["quota", "--provider", "codex", "--json"])
    assert quota.returncode == 0, quota.stderr
    cache = json.loads((state / "model-pool-quota.v2.json").read_text())
    assert cache["buckets"]["codex::aoa_00000000000b"]["remaining_pct"] == 60
    assert cache["providers"]["codex"]["remaining_pct"] == 0
    result = json.loads(run_pool_cli(["list", "--json"]).stdout)
    assert [r["quota_remaining_pct"] for r in result["roles"]["worker"]] == [40, 0, 40]
    snapshot(codex=[member("a", 90), member("b", 0)])
    result = json.loads(run_pool_cli(["list", "--json"]).stdout)
    assert [r["quota_remaining_pct"] for r in result["roles"]["worker"]] == [90, 90, 0]
    args = ["--model", "gpt-6.2-sol", "--account", "aoa_00000000000b"]
    assert run_pool_cli(["cooldown", *args]).returncode == 0
    data = json.loads((state / "model-pool-cooldown.json").read_text())
    assert list(data) == ["ao-codex|gpt-6.2-sol|aoa_00000000000b"]
    assert run_pool_cli(["clear-cooldown", *args]).returncode == 0
    assert not json.loads((state / "model-pool-cooldown.json").read_text())


def test_bucket_clear_and_invalidation(multi, iso_home):
    before = widget.snapshot_inputs(iso_home)
    registry().touch()
    assert widget.snapshot_inputs(iso_home) != before
    assert not run_pool_cli(["quota", "set", "codex", "22", "--account", "aoa_00000000000b"]).returncode
    assert not run_pool_cli(["quota", "clear", "--all"]).returncode
    data = json.loads((iso_home / ".ao/state/model-pool-quota-overrides.v2.json").read_text())
    assert not data.get("buckets")


def test_pin_binds_before_exhaustion(multi, iso_home):
    result = run_pool_cli(spawn_args() + ["--account", "aoa_00000000000a"])
    assert result.returncode == 1
    ledger = json.loads((iso_home / ".ao/state/model-pool-rotation.json").read_text())
    intent = ledger["dispatches"]["req-one"]
    assert not ledger["roles"] and intent["state"] == "rejected_pregate"
    assert intent["explicit_pinned"] and intent["account_key"] == "aoa_00000000000a"


def test_bound_retry_missing_snapshot(bound_spawn):
    run, path = bound_spawn
    assert run(None) == 1
    widget.daemon_snapshot_path().unlink()
    platform = LockedStub()
    assert run(platform) == 1 and not platform.calls
    assert not json.loads(path.read_text())["roles"]


def test_confirm_delivered_before_rechecking_quota(bound_spawn):
    run, path = bound_spawn
    platform = LockedStub()
    def lost(sid, request, prompt):
        platform.accepted.add(request)
        raise TimeoutError()
    platform.send = lost
    assert run(platform) == 1
    registry().unlink()
    assert run(platform) == 0
    assert len(json.loads(path.read_text())["roles"]["worker"]["events"]) == 1


def test_fast_interrupted_retry_keeps_target(bound_spawn, multi):
    run, path = bound_spawn
    platform = LockedStub()
    platform.prepare_fast_and_verify = lambda *args: False
    assert run(platform) == 1 and "send" not in platform.calls
    multi.unlink()
    assert not json.loads(path.read_text())["roles"]
    del platform.prepare_fast_and_verify
    assert run(platform) == 0
    assert platform.calls.count("create") == platform.calls.count("send") == 1


def test_preview_no_quota_and_missing_account(multi):
    data = json.loads(run_pool_cli(["rotation", "--dashboard", "--no-quota", "--json"]).stdout)
    for row in data["roles"]["worker"]["current"]:
        pace = row["pacing"]
        assert (pace["mult"], pace["burst_mult"], pace["boost_preview"]) == (1, 1, None)
    assert any(r["skip_reason"] == "exhausted" for r in data["roles"]["worker"]["current"])
    registry().unlink()
    p = run_pool_cli(["pick", "--role", "worker", "--json"])
    assert p.returncode == 1 and "all_unavailable" in p.stderr


def test_default_projection_without_generation(multi):
    path = widget.daemon_snapshot_path()
    data = json.loads(path.read_text())
    channel = data["channels"][0]
    channel.update(account_key="acc_a", account_fp8="abcd1234", identity_verified=True)
    write_json(path, data)
    assert project(path, time.time())["codex::aoa_00000000000a"]["remaining_pct"] == 0
    channel["account_fp8"] = "abcd0000"
    write_json(path, data)
    views = project(path, time.time())
    assert views["codex::aoa_00000000000a"]["remaining_pct"] is None
    assert views["codex::aoa_00000000000b"]["remaining_pct"] == 60


def test_duplicate_registry_key_and_private_alias(multi):
    path = registry()
    data = json.loads(path.read_text())
    data["members"][1]["alias"] = data["members"][0]["external_ref"]
    data["members"].append(data["members"][0])
    write_json(path, data)
    views = project(widget.daemon_snapshot_path(), time.time())
    assert "codex::aoa_00000000000a" not in views
    assert views["codex::aoa_00000000000b"]["remaining_pct"] == 60
    assert not views["codex::aoa_00000000000b"]["alias"]


def test_same_millisecond_snapshot(multi, monkeypatch):
    stamp = 1800000000.0008
    monkeypatch.setattr(time, "time", lambda: stamp)
    path = snapshot(codex=[member("a", 0)])
    assert project(path, stamp)["codex::aoa_00000000000a"]["remaining_pct"] == 0


def test_managed_without_snapshot_does_not_probe(multi, pool, monkeypatch):
    widget.daemon_snapshot_path().unlink()
    data = json.loads(multi.read_text())
    data["pools"]["worker"] = data["pools"]["worker"][:1]
    write_json(multi, data)
    monkeypatch.setattr(pool, "load_quotas", lambda **kw: pytest.fail("direct lookup"))
    _, quotas, _ = pool.routing_inputs(multi)
    assert quotas["codex"]["routing_effect"] == "blocked"


def test_agy_strict_and_unmapped_model(multi, pool, iso_home):
    rows = [dict(channel="ao-agy", harness="agy", model=model, account="aoa_00000000000f")
            for model in ("gemini-pro", "claude-sonnet")]
    write_json(multi, dict(pools=dict(worker=rows)))
    assert run_pool_cli(spawn_args()).returncode == 1
    ledger = json.loads((iso_home / ".ao/state/model-pool-rotation.json").read_text())
    assert ledger["dispatches"]["req-one"]["candidate_key"] == "ao-agy|claude-sonnet|aoa_00000000000f"
    assert not ledger["roles"]
    for model in ("claude-code", "gpt-unknown", "other"):
        assert pool.model_capability("ao-agy", model)["quota_provider"] == "unknown"


def test_rollback_single_fixed_and_duplicate_defaults(multi, pool):
    row = dict(channel="ao-codex", harness="codex", model="gpt-6.2-sol")
    write_json(multi, dict(pools=dict(worker=[dict(row, account="aoa_00000000000b")],
                                      planner=[row, dict(row, account="default")])))
    original = multi.read_bytes()
    backup = multi.with_name(f"MODEL-POOLS.pre-rollback-{time.time_ns()}.json")
    pool.write_json_atomic(backup, json.loads(original))
    for role, index in [("worker", 0), ("planner", 1)]:
        data = pool.pools_payload(multi, async_catalog=True)
        pool.update_pool_entry(multi, role=role, index=index, revision=data["revision"],
                               pools_path=data["pools_path"], enabled=False)
    assert backup.stat().st_mode & 0o777 == 0o600
    assert json.loads(backup.read_bytes()) == json.loads(original)
    rows = json.loads(multi.read_text())["pools"]
    assert rows["worker"][0]["account"] == "aoa_00000000000b" and not rows["worker"][0]["enabled"]
    assert sum(r.get("enabled", True) for r in rows["planner"]) == 1
    result = run_pool_cli(["pick", "--role", "worker", "--json"])
    assert result.returncode == 1 and "NO_AVAILABLE_MODEL" in result.stderr


def test_session_wrong_provider_never_matches(multi, pool, monkeypatch):
    profiles = widget.registry_members("ao-codex")
    for i, reply in enumerate([{"provider": "agy", "accountId": "private-a"},
                               {"agy": "private-a"}, {"accounts": {"codex": 1}}, {}]):
        monkeypatch.setattr(pool, "read_ao_action", lambda *args: reply)
        assert pool.session_account("codex", str(i), profiles, time.monotonic() + 1) is None


def test_unconfirmed_empty_is_never_killed(bound_spawn):
    run, path = bound_spawn
    platform = LockedStub()
    checks = iter([("other", True, False, None), ("other", True, True, True)])
    platform.inspect = lambda *args: next(checks)
    assert run(platform) == 1
    assert platform.calls == ["create"]
    assert not json.loads(path.read_text())["roles"]


def test_malformed_account_key_and_sensitive_note(multi, pool):
    data = json.loads(multi.read_text())
    row = data["pools"]["worker"][0]
    row["note"] = "sk-testsecret user@example.invalid"
    write_json(multi, data)
    out = json.dumps(pool.pools_payload(multi, async_catalog=True))
    assert "sk-testsecret" not in out and "user@example.invalid" not in out
    row["account"] = "sk-testsecret"
    write_json(multi, data)
    with pytest.raises(ValueError):
        pool.pools_payload(multi, async_catalog=True)


def test_mixed_pool_keeps_kimi_calibration(multi, pool, monkeypatch, iso_home):
    from helpers_quota import write_kimi_creds
    write_kimi_creds(iso_home, "synthetic-kimi")
    data = json.loads(multi.read_text())
    data["pools"]["worker"].append(dict(channel="ao-kimi", model="kimi-code/k3", harness="kimi"))
    write_json(multi, data)
    def no_native(*args, **kw):
        pytest.fail("managed native probe")
    monkeypatch.setattr(pool.fp, "codex_account_info", no_native)
    monkeypatch.setattr(pool.fp, "antigravity_attributes", no_native)
    path = pool.DEFAULT_QUOTA_OVERRIDES_V2_PATH
    kimi = pool.fp.identity("kimi").fp_full
    write_json(path, dict(schema=2, overrides={"kimi-code": dict(remaining_pct=27, state="active",
               set_at=time.time(), until=time.time()+500, bound=True, account_fp=kimi)}))
    _, quotas, _ = pool.routing_inputs(multi, cache_only=True)
    assert quotas["kimi-code"]["remaining_pct"] == 27
    assert quotas["codex::aoa_00000000000b"]["remaining_pct"] == 60


def test_managed_provider_compatibility(multi, quota_fixtures, iso_home):
    import jsonschema
    schema = json.loads((quota_fixtures / "public_view_schema.json").read_text())
    for status in ("ok", "auth_blocked"):
        snapshot(codex=[member("a", 0, status=status)])
        result = run_pool_cli(["quota", "--provider", "codex", "--json"])
        data = json.loads(result.stdout)
        row, = data["providers"]
        jsonschema.validate(row, schema)
        assert row["remaining_pct"] == data["buckets"]["codex::aoa_00000000000a"]["remaining_pct"]
        assert "cache_file" in data and "tie_band_pct" in data
    widget.daemon_snapshot_path().unlink()
    assert run_pool_cli(["quota", "--provider", "codex", "--json"]).returncode == 0
    cache = json.loads((iso_home / ".ao/state/model-pool-quota.v2.json").read_text())
    assert "codex" not in cache["providers"] and not cache["buckets"]


def test_grouped_pool_revision_across_http_and_cli(multi, monkeypatch):
    import dashboard
    import hashlib
    import re
    import threading
    from urllib.error import HTTPError
    from urllib.request import build_opener, ProxyHandler, Request

    monkeypatch.setattr(dashboard, "alignment", lambda: "unknown")
    with dashboard.server(0) as server:
        base = f"http://127.0.0.1:{server.server_port}/v1/"
        local = build_opener(ProxyHandler({}))

        def request(route, **change):
            body = json.dumps(change).encode() if change else None
            req = Request(base + route, data=body, headers={"Content-Type": "application/json"})
            with local.open(req, timeout=5) as response:
                return json.load(response)

        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            original = request("pools")
            change = dict(role="worker", index=2, weight=3, revision=original["revision"],
                          pools_path=original["pools_path"])
            saved = request("pools/update", **change)
            content = multi.read_bytes()
            snap = request("snapshot")
            outputs = [saved, saved["pools"], request("pools"), snap]
            for args in (["list"], ["pick", "--role", "worker", "--peek", "--pools", str(multi)],
                         spawn_args() + ["--dry-run"]):
                result = run_pool_cli(args + ["--json"])
                assert result.returncode == 0, result.stderr
                outputs.append(json.loads(result.stdout))

            version = saved["revision"]
            assert re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{8}){7}", version)
            assert version.replace("-", "") == hashlib.sha256(content).hexdigest()
            assert snap["pools_revision"] == version != original["revision"]
            assert all(out["revision"] == version and out["pools_path"] == str(multi.resolve())
                       for out in outputs)
            for invalid in (change, dict(change, revision=version, pools_path=str(multi.parent / "other"))):
                with pytest.raises(HTTPError) as exc:
                    request("pools/update", **invalid)
                assert exc.value.code == 400
                assert multi.read_bytes() == content
        finally:
            server.shutdown()
            thread.join()


def test_managed_no_quota_missing_snapshot(multi):
    data = json.loads(multi.read_text())
    data["pools"]["worker"] = data["pools"]["worker"][:1]
    write_json(multi, data)
    widget.daemon_snapshot_path().unlink()
    result = run_pool_cli(["pick", "--role", "worker", "--no-quota", "--json"])
    assert result.returncode == 1 and "all_unavailable" in result.stderr


def test_stale_is_distinct_from_unknown(multi, quota_fixtures):
    import jsonschema

    now = time.time()
    path = snapshot(codex=[member("a", 25, updated_at=now - 901),
                           member("b", 33, identity_verified=False)])
    views = project(path, time.time())
    assert views["codex::aoa_00000000000a"]["quota_state"] == "stale"
    assert views["codex::aoa_00000000000b"]["quota_state"] == "unknown"
    for view in views.values():
        assert view["remaining_pct"] is None and view["routing_effect"] == "unknown"

    result = run_pool_cli(["quota", "--provider", "codex", "--json"])
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["buckets"]["codex::aoa_00000000000a"]["error_code"] == "stale"
    assert data["buckets"]["codex::aoa_00000000000b"]["error_code"] == "unknown"
    default, = data["providers"]
    assert default["remaining_pct"] is None
    jsonschema.validate(default, json.loads((quota_fixtures / "public_view_schema.json").read_text()))


def test_uncertain_without_history_does_not_resend(bound_spawn):
    run, path = bound_spawn
    platform = LockedStub()

    def lost(*args):
        platform.calls.append("send")
        raise TimeoutError()

    platform.send = lost
    platform.delivered = lambda *args: None
    assert run(platform) == 1
    assert run(platform) == 1
    assert platform.calls.count("send") == 1
    ledger = json.loads(path.read_text())
    assert ledger["dispatches"]["req-one"]["state"] == "delivery_uncertain"
    assert not ledger["roles"]


def test_idempotent_cache_and_account_writes_preserve_mtime(multi, pool, iso_home):
    import stat

    paths = (
        Path(os.environ["AO_POOL_QUOTA_CACHE_V2_FILE"]),
        Path(os.environ["AO_POOL_ACCOUNTS_FILE"]),
        Path(os.environ["AO_POOL_ACCOUNT_LINKS_FILE"]),
    )
    pool.account_buckets()
    pool._read_v2_cache()
    for p in paths:
        assert p.is_file(), f"missing {p}"
        assert stat.S_IMODE(p.stat().st_mode) == 0o600, f"unexpected mode for {p}"
    before = {p: (p.stat().st_mtime_ns, p.stat().st_ino) for p in paths}
    time.sleep(0.01)
    pool._read_v2_cache()
    pool.sync_execution_accounts()
    pool.account_buckets()
    after = {p: (p.stat().st_mtime_ns, p.stat().st_ino) for p in paths}
    assert after == before

    v2 = paths[0]
    os.chmod(v2, 0o644)
    pool._write_json_0600(v2, json.loads(v2.read_text(encoding="utf-8")))
    assert stat.S_IMODE(v2.stat().st_mode) == 0o600

    # A semantic change in the daemon snapshot must still update the mirrored v2 cache.
    old_bytes = v2.read_bytes()
    snapshot(codex=[member("a", 0), member("b", 55, alias="第二号")],
             **{"agy-gemini": [member("f", 0)], "agy-claude": [member("f", 70)]})
    pool.account_buckets()
    assert v2.read_bytes() != old_bytes
    assert json.loads(v2.read_text(encoding="utf-8"))["buckets"]["codex::aoa_00000000000b"]["remaining_pct"] == 55


def test_dashboard_get_snapshot_is_nonblocking_and_stabilizes_self_writes(multi, iso_home, monkeypatch):
    import dashboard
    import http.client
    import threading

    assert Path(os.environ["AO_POOL_ACCOUNTS_FILE"]).exists()
    calls = []
    monkeypatch.setattr(dashboard, "snapshot", lambda: calls.append(1) or {"version": 1, "rotation": {"state": "ok"}})
    with dashboard.server(0) as srv:
        assert len(calls) == 1
        thread = threading.Thread(target=srv.serve_forever)
        thread.start()
        try:
            for _ in range(5):
                t0 = time.monotonic()
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=2)
                try:
                    conn.request("GET", "/v1/snapshot")
                    resp = conn.getresponse()
                    assert resp.status == 200
                    assert json.loads(resp.read())["version"] == 1
                finally:
                    conn.close()
                assert (time.monotonic() - t0) < 0.05
            assert len(calls) == 1
        finally:
            srv.shutdown()
            thread.join()

    # Self-written artifacts updated during _build_snapshot must not retrigger periodic rebuilds.
    builds = []
    accounts_file = Path(os.environ["AO_POOL_ACCOUNTS_FILE"])
    links_file = Path(os.environ["AO_POOL_ACCOUNT_LINKS_FILE"])
    snap_file = widget.daemon_snapshot_path()
    with dashboard.server(0) as srv:
        def build_touching_self():
            builds.append(1)
            if len(builds) == 1:
                time.sleep(0.01)
                accounts_file.touch()
            elif len(builds) == 2:
                time.sleep(0.01)
                snap_file.touch()
            srv.payload = b'{"ok":true}'
            srv.next_refresh = time.monotonic() + 30
            return srv.payload

        monkeypatch.setattr(srv, "_build_snapshot", build_touching_self)
        srv.refresh()
        assert len(builds) == 1
        srv.refresh(periodic=True)
        assert len(builds) == 1
        srv.refresh()
        assert len(builds) == 2
        srv.refresh(periodic=True)
        assert len(builds) == 3
        srv.refresh(periodic=True)
        assert len(builds) == 3


def test_dashboard_periodic_rebuilds_on_mid_build_account_links_unlink(multi, monkeypatch):
    import dashboard

    monkeypatch.setattr(dashboard, "alignment", lambda: "unknown")
    links_file = Path(os.environ["AO_POOL_ACCOUNT_LINKS_FILE"])
    real_snapshot = dashboard.snapshot
    calls = []

    def racing_snapshot():
        result = real_snapshot()
        calls.append(1)
        if len(calls) == 2:
            # Simulate external `ao-pool accounts unlink` after build read old links.
            time.sleep(0.01)
            data = json.loads(links_file.read_text(encoding="utf-8"))
            data["links"] = [x for x in data["links"] if x.get("ao_account_key") != "aoa_00000000000b"]
            data["unlinked"] = sorted(set(data.get("unlinked", [])) | {"aoa_00000000000b"})
            tmp = links_file.with_suffix(".race-tmp")
            tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, links_file)
        return result

    monkeypatch.setattr(dashboard, "snapshot", racing_snapshot)
    with dashboard.server(0) as srv:
        assert len(calls) == 1
        assert json.loads(srv.payload)["rotation"]["preview"][0]["candidate_key"].endswith("|aoa_00000000000b")
        # Build 2 reads old links; external unlink lands before _build_snapshot returns.
        srv.refresh()
        assert len(calls) == 2
        assert json.loads(srv.payload)["rotation"]["preview"][0]["candidate_key"].endswith("|aoa_00000000000b")
        # Next periodic tick (well before 30s idle) must rebuild and revoke the stale preview.
        srv.refresh(periodic=True)
        assert len(calls) == 3
        rot = json.loads(srv.payload)["rotation"]
        assert not rot["preview"]
        cand = next(c for c in rot["candidates"] if c["resolved_account"] == "aoa_00000000000b")
        assert not cand["recommendation_eligible"] and cand["skip_reason"] == "unpaired"
        # Steady state: subsequent periodic tick does not rebuild.
        srv.refresh(periodic=True)
        assert len(calls) == 3
