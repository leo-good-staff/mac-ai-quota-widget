"""Offline bridge: AO's directory, daemon snapshots and session ownership vary independently."""
import hashlib
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import ao_widget_snapshot as widget
from conftest import write_json
from helpers_quota import run_pool_cli


def spawn_args(request="req-one"):
    return ["spawn", "--project", "demo", "--role", "worker", "--name", "demo",
            "--client-request-id", request, "--parent-session", "parent", "--no-watchdog",
            "--prompt", "sensitive test body"]


def claim(name):
    return "v1:" + hashlib.sha256(name.encode()).digest()[:16].hex("-", 4)


def execution(name):
    return dict(provider="codex", id="private-" + name, subjectId="subject-" + name,
                orgId="org", signedIn=True, default=name == "a", claim_digest=claim(name))


def quota(name, pct):
    return dict(account_key="acc_" + name, claim_digest=claim(name), org_id="org", gen=1,
                identity_verified=True, status="ok", updated_at=int(time.time()),
                gauges=[dict(remaining_pct=pct)])


class Stub:
    def __init__(self, home):
        self.home = home
        self.accounts = [execution("a"), execution("b")]
        self.calls = []
        self.online = self.fresh = True
        self.messages = []
        self.sessions = []
        self.path = widget.daemon_snapshot_path()
        self.directory = home / "state/ao-accounts.json"
        self.links = home / "state/account-links.json"
        self.pools = home / "pools.json"
        self.snapshot = dict(schema_version=2, generated_at=int(time.time()), channels=[
            dict(id="codex", accounts=[quota("a", 0), quota("b", 80)])])
        self.rows = self.snapshot["channels"][0]["accounts"]
        self.row = dict(channel="ao-codex", model="gpt-6.2-sol", harness="codex")
        self.save()
        write_json(self.pools, dict(pools=dict(worker=[self.row])))

    def save(self):
        write_json(self.path, self.snapshot)

    def request(self, method, path, data):
        self.calls.append((method, path, data))
        if path == "/api/v1/agents/accounts?cached=true":
            return {"accounts": self.accounts} if self.online else {}
        if path.startswith("/api/v1/sessions?"):
            return {"sessions": self.sessions}
        if method == "POST" and path == "/api/v1/sessions":
            return {"session": {"id": "demo-1"}, "created": self.fresh}
        if path.endswith("/conversation"):
            return {"messages": self.messages, "inFlight": False}
        if path.endswith("/settings"):
            return {"fastMode": True, "private": "private-b"}
        if path.endswith("/steer-or-send"):
            return {"outcome": "sent"}
        return {}

    def members(self):
        return {m["external_ref"]: m for m in json.loads(self.directory.read_text())["members"]}

    def key(self, name):
        return self.members()["private-" + name]["ao_account_key"]

    def command(self, action, e, q):
        return run_pool_cli(["accounts", action, "--channel", "ao-codex", "--ao-account",
                             self.key(e), "--quota-account", "acc_" + q, "--json"])


@pytest.fixture
def ao(iso_home, monkeypatch):
    stub = Stub(iso_home)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            data = stub.request(self.command, self.path, json.loads(raw) if raw else None)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        do_POST = do_PATCH = do_GET

        def log_message(self, *args):
            pass

    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
echo "$1 $2" >> "$HOME/actions"
case "$2" in
settings.get) echo '{"accountHandoff":true}';;
account.session) head -1 "$HOME/owners"; sed '1d' "$HOME/owners" > "$HOME/rest"; mv "$HOME/rest" "$HOME/owners";;
*) exit 1;;
esac
""")
    binary.chmod(0o700)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setenv("AO_POOL_ACCOUNTS_FILE", str(stub.directory))
        monkeypatch.setenv("AO_POOL_ACCOUNT_LINKS_FILE", str(stub.links))
        monkeypatch.setenv("AI_QUOTA_POOLS", str(stub.pools))
        monkeypatch.setenv("AO_API_BASE", f"http://127.0.0.1:{server.server_port}")
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield stub
        finally:
            server.shutdown()
            thread.join()


def test_no_registration_access(pool, ao):
    opened = []
    paths = {"registry.json", "local-registry.json"}

    def audit(event, args):
        if paths and event == "open" and Path(str(args[0])).name in paths:
            opened.append(args[0])

    for name in paths:
        write_json(ao.path.parent / "accounts/codex" / name, {})
    sys.addaudithook(audit)
    pool.routing_inputs(ao.pools, dashboard=True)
    pool.pools_payload(ao.pools, async_catalog=True)
    before = widget.snapshot_inputs(ao.home)
    assert len(before) == 3
    for name in paths:
        (ao.path.parent / "accounts/codex" / name).unlink()
    assert before == widget.snapshot_inputs(ao.home)
    paths.clear()
    assert not opened


@pytest.mark.parametrize("reverse", [False, True])
def test_cache_rereads_after_lock(pool, ao, reverse, monkeypatch):
    import fcntl
    from concurrent.futures import ThreadPoolExecutor

    pool.account_buckets(mirror=True)
    cache = pool.DEFAULT_QUOTA_CACHE_V2_PATH
    lock = cache.with_name(cache.name + ".lock")
    assert cache.exists() and lock.exists()
    waiting = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    flock = fcntl.flock
    caller = threading.local()

    def observe(fd, mode):
        if mode == fcntl.LOCK_EX and os.fstat(fd).st_ino == lock.stat().st_ino:
            waiting[caller.index].set()
            assert release[caller.index].wait(5)
        return flock(fd, mode)

    def project(index):
        caller.index = index
        return pool.account_buckets(mirror=True)

    with monkeypatch.context() as patch, ThreadPoolExecutor(2) as executor:
        patch.setattr(fcntl, "flock", observe)
        try:
            futures = [executor.submit(project, 0)]
            assert waiting[0].wait(3)
            ao.rows.pop(0)
            ao.rows[0]["gauges"][0]["remaining_pct"] = 31
            ao.save()
            futures.append(executor.submit(project, 1))
            assert waiting[1].wait(3)
            for index in ((1, 0) if reverse else (0, 1)):
                release[index].set()
                result = futures[index].result(timeout=3)
                assert [v["remaining_pct"] for v in result.values() if v["paired"]] == [31]
                data = json.loads(cache.read_text())
                assert list(data["buckets"]) == ["codex::" + ao.key("b")]
                assert "codex" not in data["providers"]
        finally:
            for event in release:
                event.set()
    for broken in (None, "{", "[]"):
        ao.save()
        pool.account_buckets(mirror=True)
        if broken is None:
            ao.path.unlink()
        else:
            ao.path.write_text(broken)
        pool.routing_inputs(ao.pools, dashboard=True)
        data = json.loads(cache.read_text())
        assert not data["buckets"] and "codex" not in data["providers"]


@pytest.mark.parametrize("change", ["subject", "org", "missing", "offline", "generation", "claim",
                                    "unverified", "expired", "duplicate_e", "duplicate_q", "disk_conflict"])
def test_current_proofs(pool, ao, change):
    buckets = pool.account_buckets()
    key = "codex::" + ao.key("b")
    assert buckets[key]["recommendation_eligible"]
    for path in (ao.links, ao.directory):
        assert path.stat().st_mode & 0o777 == 0o600
    links = json.loads(ao.links.read_text())
    link = next(x for x in links["links"] if x["ao_account_key"] == ao.key("b"))
    assert re.fullmatch(r"v1:[a-f0-9]{8}(?:-[a-f0-9]{8}){3}", link["ao_identity_version"])
    assert link["quota_identity_version"] == dict(claim_digest=claim("b"), org_id="org", gen=1)
    if change == "offline":
        ao.online = False
        assert not pool.account_buckets()[key]["recommendation_eligible"]
        ao.online = True
    if change in ("offline", "subject"):
        ao.accounts[1]["subjectId"] = "reused"
    elif change == "org":
        ao.accounts[1]["orgId"] = "other"
    elif change == "missing":
        del ao.accounts[1]["subjectId"]
    elif change == "generation":
        ao.rows[1]["gen"] += 1
    elif change == "claim":
        ao.rows[1]["claim_digest"] = claim("other")
    elif change == "unverified":
        ao.rows[1]["identity_verified"] = False
    elif change == "expired":
        ao.rows[1]["updated_at"] -= 901
    elif change == "duplicate_e":
        ao.accounts.append(dict(ao.accounts[1], id="third"))
    elif change == "duplicate_q":
        ao.rows.append(dict(ao.rows[1], account_key="acc_c"))
    elif change == "disk_conflict":
        links["links"].append(dict(link, ao_account_key=ao.key("a")))
        write_json(ao.links, links)
    ao.save()
    view = pool.account_buckets()[key]
    assert not view["recommendation_eligible"] and not view["paired"]
    assert view["remaining_pct"] is None and view["routing_effect"] == "unknown"
    assert run_pool_cli(["pick", "--peek", "--role", "worker", "--json"]).returncode == 1


def test_manual_cli(pool, ao):
    for row in ao.accounts:
        del row["claim_digest"]
    assert all(not v["paired"] for v in pool.account_buckets().values())
    assert ao.command("link", "b", "b").returncode == 0
    assert pool.account_buckets()["codex::" + ao.key("b")]["remaining_pct"] == 80
    for e, q in (("a", "b"), ("b", "a")):
        p = ao.command("link", e, q)
        assert p.returncode == 2 and "LINK_CONFLICT" in p.stderr
    p = run_pool_cli(["accounts", "links", "--json"])
    assert p.returncode == 0 and "user_confirmed_link" in p.stdout
    assert "private-" not in p.stdout
    assert ao.command("unlink", "b", "b").returncode == 0
    for fields in (dict(orgId="other"), dict(orgId="org", claim_digest=claim("other"))):
        ao.accounts[1].update(fields)
        p = ao.command("link", "b", "b")
        assert p.returncode == 2 and "LINK_IDENTITY_CONFLICT" in p.stderr


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_merge_before_gate(pool, ao, fast, legacy):
    pool.account_buckets()
    key = ao.key("b")
    if legacy:
        data = json.loads(ao.directory.read_text())
        member = next(x for x in data["members"] if x["ao_account_key"] == key)
        member["legacy_key_bindings"] = [dict(account_key="acc_old", ao_identity_version=member["ao_identity_version"])]
        write_json(ao.directory, data)
    row = dict(ao.row, fast=fast)
    write_json(ao.pools, dict(pools=dict(worker=[row, dict(row, account="acc_old" if legacy else key)])))
    entries, _, _ = pool.routing_inputs(ao.pools)
    merged, = entries["worker"]
    assert merged["binding_mode"] == "strict" and merged["intended_ao_account_key"] == key
    for _ in range(2):
        result = run_pool_cli(spawn_args())
        assert result.returncode == 1 and "ACCOUNT_HANDOFF_ENABLED_FOR_STRICT_PIN" in result.stderr
        write_json(ao.pools, dict(pools=dict(worker=[row])))
    ledger = json.loads(pool.DEFAULT_ROTATION_PATH.read_text())
    assert not ledger["roles"] and ledger["dispatches"]["req-one"]["account_key"] == key
    assert all(method == "GET" for method, _, _ in ao.calls)


def test_legacy_overlap_only(pool, ao):
    row = ao.row
    write_json(ao.pools, dict(pools=dict(worker=[row, dict(row, account="acc_unknown"),
                                                 dict(row, model="gpt-6.2-other")], planner=[row])))
    result = run_pool_cli(["rotation", "--dashboard", "--json"])
    roles = json.loads(result.stdout)["roles"]
    worker = roles["worker"]
    assert {e["model"] for e in worker["next_picks"]} == {"gpt-6.2-other"}
    assert {e["skip_reason"] for e in worker["current"] if e["model"] == row["model"]} == {"ACCOUNT_REBIND_REQUIRED"}
    assert roles["planner"]["next_picks"][0]["model"] == row["model"]


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("owner", ["b", "a", "missing", "busy", "existing"])
def test_auto_startup(pool, ao, fast, owner):
    write_json(ao.pools, dict(pools=dict(worker=[dict(ao.row, fast=fast)])))
    if owner == "busy":
        ao.messages = [{"text": "in use"}]
    if owner == "existing":
        ao.fresh = False
    reply = {} if owner == "missing" else dict(accountId="private-" + ("b" if owner in ("b", "busy") else "a"))
    (ao.home / "owners").write_text((json.dumps(reply) + "\n") * 5)
    result = run_pool_cli(spawn_args() + ["--json"])
    create, = [data for method, path, data in ao.calls if method == "POST" and path.endswith("/sessions")]
    assert create["accountId"] == "private-b" and "prompt" not in create
    assert "private-" not in result.stdout + result.stderr
    actions = (ao.home / "actions").read_text()
    assert "delete" not in actions and "default" not in actions
    writes = [path.split("/")[-1] for method, path, _ in ao.calls if method != "GET"]
    if owner == "b":
        assert result.returncode == 0, result.stderr
        assert writes == (["sessions", "settings", "steer-or-send"] if fast else ["sessions", "steer-or-send"])
        assert actions.count("account.session") >= (2 if fast else 1)
        assert json.loads(result.stdout)["respects_native_handoff"]
    else:
        assert result.returncode == 1 and "AUTO_STARTUP_ACCOUNT_UNVERIFIED" in result.stderr
        assert writes == ["sessions"]
        assert ("session kill" in actions) == (owner in ("a", "missing"))
        assert not json.loads(pool.DEFAULT_ROTATION_PATH.read_text())["roles"]


def test_unlink_retains_other_pairs(pool, ao):
    pool.account_buckets()
    result = ao.command("unlink", "b", "b")
    assert result.returncode == 0
    assert [link["paired"] for link in json.loads(result.stdout)["links"]] == [True]
    assert not pool.account_buckets()["codex::" + ao.key("b")]["paired"]
    assert ao.command("link", "b", "b").returncode == 0
    assert pool.account_buckets()["codex::" + ao.key("b")]["paired"]


@pytest.mark.parametrize("failure", ["create", "switch", "busy", "reused"])
def test_startup_interleaving(ao, failure):
    write_json(ao.pools, dict(pools=dict(worker=[dict(ao.row, fast=True)])))
    original = ao.request

    def request(method, path, data):
        result = original(method, path, data)
        if failure == "create" and path.endswith("/sessions"):
            return {}
        if failure == "busy" and path.endswith("/settings"):
            ao.messages.append({"text": "other task"})
        return result

    ao.request = request
    ao.fresh = failure != "reused"
    (ao.home / "owners").write_text('{"accountId":"private-b"}\n{"accountId":"private-a"}\n')
    result = run_pool_cli(spawn_args())
    assert result.returncode == 1 and "AUTO_STARTUP_ACCOUNT_UNVERIFIED" in result.stderr
    assert not any(path.endswith("/steer-or-send") for _, path, _ in ao.calls)
    assert ("session kill" in (ao.home / "actions").read_text()) == (failure == "switch")


def test_manual_current_and_ambiguous(pool, ao):
    del ao.accounts[1]["claim_digest"]
    ao.accounts[1]["alias"] = ao.rows[1]["alias"] = "same"
    ao.accounts[1]["email"] = "fake@example.invalid"
    pool.account_buckets()
    assert ao.command("link", "b", "b").returncode == 0
    ao.accounts[1]["subjectId"] = "other"
    assert not pool.account_buckets()["codex::" + ao.key("b")]["paired"]
    ao.accounts[1]["subjectId"] = "subject-b"
    ao.rows[1].pop("claim_digest")
    ao.save()
    assert not pool.account_buckets()["codex::" + ao.key("b")]["paired"]


def test_malformed_and_short_legacy_proof(pool, ao):
    pool.account_buckets()
    data = json.loads(ao.directory.read_text())
    data["members"][1]["legacy_key_bindings"] = [
        dict(account_key="acc_old", ao_identity_version="abcd1234", external_ref="private-b", ao_fp8="abcd1234")]
    write_json(ao.directory, data)
    write_json(ao.pools, dict(pools=dict(worker=[ao.row, dict(ao.row, account="acc_old")])))
    result = run_pool_cli(spawn_args())
    assert result.returncode == 1 and "ACCOUNT_REBIND_REQUIRED" in result.stderr
    assert all(method == "GET" for method, _, _ in ao.calls)
    ao.links.write_text("{")
    assert all(not v["recommendation_eligible"] for v in pool.account_buckets().values())


def test_no_raw_identity_or_digest_in_dispatch(ao, pool):
    pool.account_buckets()
    write_json(ao.pools, dict(pools=dict(worker=[dict(ao.row, account=ao.key("b"))])))
    p = run_pool_cli(spawn_args())
    assert p.returncode == 1
    output = p.stdout + p.stderr + pool.DEFAULT_ROTATION_PATH.read_text()
    assert not re.search(r"private-b|subject-b|[a-f0-9]{16}", output)


def test_other_provider_refresh_cannot_revive_managed(pool, ao):
    pool.account_buckets()
    ao.path.unlink()
    pool.load_quotas(providers=["kimi-code"], cache_only=True, non_native=True)
    data = json.loads(pool.DEFAULT_QUOTA_CACHE_V2_PATH.read_text())
    assert not data["buckets"] and "codex" not in data["providers"]


@pytest.mark.parametrize("change", ["revoked", "slot", "exhausted"])
def test_recheck_at_delivery(ao, change):
    write_json(ao.pools, dict(pools=dict(worker=[dict(ao.row, fast=True)])))
    original = ao.request

    def request(method, path, data):
        result = original(method, path, data)
        if path.endswith("/settings"):
            if change == "revoked":
                ao.path.unlink()
            elif change == "slot":
                ao.accounts[1]["subjectId"] = "replacement"
            else:
                ao.rows[1]["gauges"][0]["remaining_pct"] = 0
                ao.save()
        return result

    ao.request = request
    (ao.home / "owners").write_text('{"accountId":"private-b"}\n' * 4)
    result = run_pool_cli(spawn_args())
    assert result.returncode == 1 and "AUTO_STARTUP_ACCOUNT_UNVERIFIED" in result.stderr
    assert not any(path.endswith("/steer-or-send") for _, path, _ in ao.calls)


def test_agy_auto_and_expiry(ao, pool):
    for row in ao.accounts:
        row["provider"] = "agy"
    ao.snapshot["channels"][0]["id"] = "agy-claude"
    ao.rows[1]["updated_at"] -= 1700
    ao.save()
    write_json(ao.pools, dict(pools=dict(worker=[dict(channel="ao-agy", model="claude-sonnet", harness="agy")])))
    (ao.home / "owners").write_text('{"accounts":{"agy":"private-b"}}\n')
    result = run_pool_cli(spawn_args())
    assert result.returncode == 0, result.stderr
    payload, = [d for m, p, d in ao.calls if m == "POST" and p.endswith("/sessions")]
    assert payload["accountId"] == "private-b" and payload["harness"] == "agy"
    ao.rows[1]["updated_at"] -= 101
    ao.save()
    assert not pool.account_buckets()["agy-claude::" + ao.key("b")]["recommendation_eligible"]


def test_partial_overlap_only_one_recommended(pool, ao):
    ao.accounts[0] = dict(execution("c"), alias="same")
    ao.rows[0].update(alias="same", gauges=[dict(remaining_pct=95)])
    ao.save()
    data = pool.pools_payload(ao.pools, async_catalog=True)
    profiles = {x["account_key"]: x["buckets"]["codex"] for x in data["channel_accounts"]["ao-codex"]}
    assert set(profiles) == {ao.key("b"), ao.key("c")}
    assert not profiles[ao.key("c")]["recommendation_eligible"]
    assert profiles[ao.key("c")]["remaining_pct"] is None
    assert data["roles"]["worker"][0]["resolved_account"] == ao.key("b")


def test_invalid_links_cannot_supply_cycle(pool, ao):
    ao.rows[1]["gauges"][0]["period"] = "周"
    ao.save()
    pool.account_buckets()
    key = "codex::" + ao.key("b")
    assert pool.account_buckets()[key]["cycle_remaining_pct"] == 80
    ao.links.write_text("{")
    view = pool.account_buckets()[key]
    assert not view["paired"] and view["remaining_pct"] is None
    assert view.get("cycle_remaining_pct") is None
    assert ao.links.read_text() == "{"


def test_invalid_legacy_list_is_unproven(pool, ao):
    pool.account_buckets()
    directory = json.loads(ao.directory.read_text())
    directory["members"][1]["legacy_key_bindings"] = None
    write_json(ao.directory, directory)
    write_json(ao.pools, dict(pools=dict(worker=[ao.row, dict(ao.row, account="acc_old")])))
    result = run_pool_cli(["pick", "--role", "worker", "--peek", "--json"])
    assert result.returncode == 1 and "ACCOUNT_REBIND_REQUIRED" in result.stderr


def real_account(provider, name="real"):
    row = dict(id="private-" + name, provider=provider, device=True, kind="subscription",
               email=" Person@Example.Invalid ", plan="test-plan", default=True,
               signedIn=True, loggedIn=True)
    if provider == "codex":
        row["orgId"] = "org"
    return row


@pytest.mark.parametrize("provider,quota_provider,channel,model,harness", [
    ("codex", "codex", "ao-codex", "gpt-6.3-astra", "codex"),
    ("agy", "agy-gemini", "ao-agy", "gemini-helium-xhigh", "agy"),
])
def test_real_account_identity_manual_link_and_online_switch(
        pool, ao, provider, quota_provider, channel, model, harness):
    ao.accounts = [real_account(provider)]
    ao.snapshot["channels"] = [dict(id=quota_provider, accounts=[quota("real", 70)])]
    ao.rows = ao.snapshot["channels"][0]["accounts"]
    ao.save()
    write_json(ao.pools, dict(pools=dict(worker=[dict(channel=channel, model=model, harness=harness)])))

    buckets = pool.account_buckets()
    key = ao.key("real")
    member = ao.members()["private-real"]
    proof = member["ao_identity_version"]
    assert member["identity_verified"] and member["state"] == "active"
    assert re.fullmatch(r"v1:[a-f0-9]{8}(?:-[a-f0-9]{8}){3}", proof)
    assert "person@example.invalid" not in ao.directory.read_text().lower()
    assert not buckets[f"{quota_provider}::{key}"]["paired"]

    linked = run_pool_cli(["accounts", "link", "--channel", channel, "--ao-account", key,
                           "--quota-account", "acc_real", "--json"])
    assert linked.returncode == 0, linked.stderr
    assert pool.account_buckets()[f"{quota_provider}::{key}"]["paired"]

    ao.accounts[0]["email"] = "Other@Example.Invalid"
    changed = pool.account_buckets()[f"{quota_provider}::{key}"]
    assert ao.members()["private-real"]["ao_identity_version"] != proof
    assert changed["link_state"] == "link_stale" and not changed["paired"]
    assert not changed["recommendation_eligible"] and changed["remaining_pct"] is None


@pytest.mark.parametrize("field,value", [
    ("subjectId", "person@example.invalid"),
    ("userId", "private-real"),
    ("accountId", ""),
])
def test_explicit_invalid_subject_never_falls_back_to_email(field, value):
    row = real_account("codex")
    row[field] = value
    member, = widget.accounts.reconcile([], [row])
    assert not member["identity_verified"]
    assert member["ao_identity_version"] is None and member["state"] == "unknown"


def test_none_subject_keys_allow_real_account_identity():
    row = dict(real_account("codex"), subjectId=None, userId=None, accountId=None)
    member, = widget.accounts.reconcile([], [row])
    assert member["identity_verified"] and member["state"] == "active"


@pytest.mark.parametrize("provider,quota_provider,channel,model,harness", [
    ("codex", "codex", "ao-codex", "gpt-6.3-astra", "codex"),
    ("agy", "agy-gemini", "ao-agy", "gemini-helium-xhigh", "agy"),
])
def test_healthy_unpaired_anonymous_default_uses_normal_startup(
        pool, ao, provider, quota_provider, channel, model, harness):
    ao.accounts = [real_account(provider)]
    ao.snapshot["channels"] = [dict(id=quota_provider, status="ok", detected=True,
                                    updated_at=time.time(), gauges=[dict(remaining_pct=65)])]
    ao.rows = []
    ao.save()
    ao.links.unlink(missing_ok=True)
    write_json(ao.pools, dict(pools=dict(worker=[dict(channel=channel, model=model, harness=harness)])))

    preview = run_pool_cli(spawn_args("req-preview") + ["--dry-run", "--json"])
    assert preview.returncode == 0, preview.stderr
    selected = json.loads(preview.stdout)
    assert selected["model"] == model and selected["quota"]["auth_blocked"] == []
    assert selected["quota"]["chosen_remaining_pct"] == 65

    key = ao.key("real")
    view = pool.account_buckets()[f"{quota_provider}::{key}"]
    assert not view["paired"] and view["link_state"] == "unpaired" and view["identity_version"] is None
    # The real reading passes through without turning the default into a paired identity.
    assert (view["remaining_pct"], view["quota_state"], view["routing_effect"]) == (65, "measured", "normal")
    assert view["recommendation_eligible"] is True and view["unpaired_default"] is True

    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$HOME/ao-args"
if [ "$1" = spawn ]; then
  echo '{"session":{"id":"demo-1"}}'
elif [ "$2" = settings.get ]; then
  echo '{"accountHandoff":true}'
elif [ "$2" = account.session ]; then
  echo '{}'
else
  exit 1
fi
""")
    binary.chmod(0o700)
    result = run_pool_cli(spawn_args("req-default") + ["--json"])
    assert result.returncode == 0, result.stderr
    actions = (ao.home / "ao-args").read_text()
    assert "account.session" not in actions and "private-real" not in actions
    assert not any(method == "POST" and path.endswith("/sessions") for method, path, _ in ao.calls)


def prepare_anonymous(ao, gauges, *, default=True, **channel_change):
    ao.accounts = [dict(real_account("codex"), default=default)]
    channel = dict(id="codex", status="ok", detected=True, updated_at=time.time(), gauges=gauges)
    ao.snapshot["channels"] = [{**channel, **channel_change}]
    ao.rows = []
    ao.save()
    ao.links.unlink(missing_ok=True)
    write_json(ao.pools, dict(pools=dict(worker=[dict(channel="ao-codex", model="gpt-6.3-astra", harness="codex")])))


def test_anonymous_limiting_zero_cannot_dispatch(pool, ao):
    prepare_anonymous(ao, [dict(remaining_pct=0), dict(remaining_pct=65)])
    view = pool.account_buckets()["codex::" + ao.key("real")]
    # Zero is a measured reading and is refused as exhausted, never treated as unknown.
    assert (view["remaining_pct"], view["quota_state"]) == (0, "measured")
    assert not view["unpaired_default"] and not view["recommendation_eligible"]
    assert widget.routing.skip_reason(view, None) == "exhausted"
    result = run_pool_cli(spawn_args("req-zero"))
    assert result.returncode == 1 and "all_exhausted" in result.stderr
    assert not any(method == "POST" and path.endswith("/sessions") for method, path, _ in ao.calls)


def test_nondefault_unpaired_is_not_default_candidate(pool, ao):
    prepare_anonymous(ao, [dict(remaining_pct=65)], default=False)
    view = pool.account_buckets()["codex::" + ao.key("real")]
    preview = run_pool_cli(spawn_args("req-nondefault") + ["--dry-run"])
    assert not view["unpaired_default"] and widget.routing.unavailable(view)
    assert view["remaining_pct"] is None and preview.returncode == 1


def test_anonymous_error_code_is_not_healthy():
    now = time.time()
    root = dict(generated_at=now, channels=[dict(id="codex", status="ok", error_code="limits_missing",
                                                  detected=True, updated_at=now,
                                                  gauges=[dict(remaining_pct=65)])])
    assert not widget._anonymous_defaults(root, now)


def test_anonymous_channel_states():
    # The projection compares against a millisecond clock, as daemon_bucket_quotas does.
    now = round(time.time(), 3)
    week = dict(remaining_pct=0.6, period="周", window_minutes=10080, resets_at=now + 3 * 86400)
    base = dict(id="agy-gemini", status="ok", detected=True, updated_at=now,
                gauges=[week, dict(remaining_pct=87.8, period="5h")])

    def read(**change):
        return widget._anonymous_defaults(dict(generated_at=now, channels=[dict(base, **change)]), now)

    error, values = read()["agy-gemini"]
    # The limiting bucket wins and the cycle fields travel with it.
    assert error is None and values["remaining_pct"] == 0.6
    assert (values["cycle_period"], values["cycle_remaining_pct"]) == ("weekly", 0.6)
    assert values["cycle_reset_at"] == pytest.approx(week["resets_at"], abs=1)
    assert values["fetched_at"] == pytest.approx(now, abs=1)
    assert read(gauges=[dict(remaining_pct=0)])["agy-gemini"][1]["remaining_pct"] == 0
    # Gauges kept from a failed or expired refresh are never a fresh healthy reading.
    for change in (dict(status="stale"), dict(error_code="stale"), dict(error_code="network"),
                  dict(error_code="timeout"), dict(updated_at=now - 1801)):
        assert read(**change) == {"agy-gemini": ("stale", {})}
    assert read(detected=False) == {"agy-gemini": ("auth_blocked", {})}
    assert read(status="auth_required", error_code="auth_blocked") == {"agy-gemini": ("auth_blocked", {})}
    assert read(error_code="unsupported") == {"agy-gemini": ("unsupported", {})}
    codex = widget._anonymous_defaults(dict(generated_at=now, channels=[dict(base, id="codex", updated_at=now - 901)]), now)
    assert codex == {"codex": ("stale", {})}
    # Multi-account snapshots, unreadable timestamps and unclassified states keep the fallback off.
    assert not read(accounts=[dict(account_key="acc_a", gauges=[week])])
    assert not read(updated_at=now + 60) and not read(updated_at=None)
    assert not read(status="error", error_code="parse") and not read(gauges=[])


@pytest.mark.parametrize("change,expected", [
    (dict(status="stale", error_code="network"), ("stale", "stale", "unknown")),
    (dict(status="auth_required", error_code="auth_blocked"), ("auth_blocked", "blocked", "blocked")),
])
def test_unhealthy_anonymous_default_is_never_relaxed(pool, ao, change, expected):
    prepare_anonymous(ao, [dict(remaining_pct=65)], **change)
    view = pool.account_buckets()["codex::" + ao.key("real")]
    assert (view["error_code"], view["quota_state"], view["routing_effect"]) == expected
    assert view["remaining_pct"] is None and view["status"] == "unknown"
    assert not view["unpaired_default"] and widget.routing.unavailable(view)
    result = run_pool_cli(["rotation", "--dashboard", "--json"])
    assert result.returncode == 0, result.stderr
    role = json.loads(result.stdout)["roles"]["worker"]
    row, = role["current"]
    assert (row["quota_state"], row["routing_effect"], row["quota_pct"]) == (expected[1], expected[2], None)
    assert not row["eligible"] and not role["next_picks"]
    refused = run_pool_cli(spawn_args("req-unhealthy") + ["--dry-run"])
    assert refused.returncode == 1 and not refused.stdout


def test_anonymous_auth_required_blocks_unpaired_default(pool, ao):
    prepare_anonymous(ao, [dict(remaining_pct=65)], status="auth_required", error_code="auth_required")
    view = pool.account_buckets()["codex::" + ao.key("real")]
    assert view["routing_effect"] == "blocked"
    assert view["quota_state"] == "blocked"
    assert view["unpaired_default"] is False
    assert view["remaining_pct"] is None


def test_anonymous_reading_stops_at_links_or_second_account(pool, ao):
    prepare_anonymous(ao, [dict(remaining_pct=65)])
    buckets = pool.account_buckets()
    key = "codex::" + ao.key("real")
    assert buckets[key]["remaining_pct"] == 65
    # A second AO account never inherits the anonymous reading, whichever is default.
    ao.accounts.append(dict(real_account("codex", "second"), default=False))
    buckets = pool.account_buckets()
    assert buckets[key]["remaining_pct"] == 65
    second = buckets["codex::" + ao.key("second")]
    assert second["remaining_pct"] is None and not second["unpaired_default"]
    assert widget.routing.unavailable(second)
    ao.accounts.pop()
    # A saved link ends the fallback even when its quota account is absent.
    write_json(ao.links, dict(version=1, unlinked=[], links=[dict(
        channel="ao-codex", ao_account_key=ao.key("real"), quota_account_key="acc_old",
        basis="user_confirmed_link")]))
    view = pool.account_buckets()[key]
    assert view["link_state"] == "link_stale" and view["remaining_pct"] is None
    assert not view["unpaired_default"] and widget.routing.unavailable(view)


def anonymous_pool(ao, gemini=None):
    """Anonymous Quota snapshot: a nearly spent agy-gemini, a healthy codex and an exhausted agy-claude."""
    now = time.time()

    def week(pct, days):
        return dict(remaining_pct=pct, period="周", window_minutes=10080, resets_at=now + days * 86400)

    gemini = gemini or [week(0.6, 3), dict(remaining_pct=87.8, period="5h", window_minutes=300, resets_at=now + 3600)]
    ao.accounts = [real_account("codex", "codex-real"), real_account("agy", "agy-real")]
    ao.snapshot["channels"] = [
        dict(id="agy-gemini", status="ok", detected=True, updated_at=now, gauges=gemini),
        dict(id="codex", status="ok", detected=True, updated_at=now, gauges=[week(59.0, 5)]),
        dict(id="agy-claude", status="ok", detected=True, updated_at=now, gauges=[week(0.0, 2)]),
    ]
    ao.rows = []
    ao.save()
    ao.links.unlink(missing_ok=True)
    write_json(ao.pools, dict(pools=dict(worker=[
        dict(channel="ao-agy", model="gemini-helium-xhigh", harness="agy"),
        dict(channel="ao-codex", model="gpt-6.3-astra", harness="codex"),
        dict(channel="ao-agy", model="claude-sonnet", harness="agy")])))
    return gemini


def test_anonymous_readings_reach_rotation_list_and_spawn(pool, ao, quota_fixtures):
    import jsonschema

    gemini = anonymous_pool(ao)
    buckets = pool.account_buckets()
    gemini_key, codex_key = "agy-gemini::" + ao.key("agy-real"), "codex::" + ao.key("codex-real")
    assert buckets[gemini_key]["cycle_remaining_pct"] == 0.6 and buckets[gemini_key]["unpaired_default"]
    assert (buckets[codex_key]["remaining_pct"], buckets[codex_key]["paired"]) == (59.0, False)

    result = run_pool_cli(["rotation", "--dashboard", "--json", "--steps", "3"])
    assert result.returncode == 0, result.stderr
    role = json.loads(result.stdout)["roles"]["worker"]
    current = {row["model"]: row for row in role["current"]}
    assert {model: row["quota_pct"] for model, row in current.items()} == {
        "gemini-helium-xhigh": 0.6, "gpt-6.3-astra": 59.0, "claude-sonnet": 0.0}
    assert {row["quota_state"] for row in current.values()} == {"measured"}
    assert current["gemini-helium-xhigh"]["skip_reason"] == "low_quota"
    assert current["claude-sonnet"]["skip_reason"] == "exhausted"
    assert current["gpt-6.3-astra"]["skip_reason"] is None
    # Real weekly pacing replaces the neutral score the unknown reading used to get.
    pace = current["gemini-helium-xhigh"]["pacing"]
    assert pace["state"] == "deficit_severe"
    assert pace["mult"] == 0.25 and pace["score_delta"] == 0
    assert (current["gpt-6.3-astra"]["pacing"]["surplus_pct"],
            current["gpt-6.3-astra"]["pacing"]["days_left"]) == (-12.4, 5.0)
    assert [pick["model"] for pick in role["next_picks"]] == ["gpt-6.3-astra"] * 3
    listing = json.loads(run_pool_cli(["list", "--json"]).stdout)
    assert [row["quota_remaining_pct"] for row in listing["roles"]["worker"]] == [0.6, 59.0, 0.0]
    providers = {view["provider"]: view
                 for view in json.loads(run_pool_cli(["quota", "--json"]).stdout)["providers"]}
    assert (providers["codex"]["remaining_pct"], providers["codex"]["quota_state"]) == (59.0, "measured")
    # A carried reading is not a proven identity.
    assert providers["codex"]["identity_state"] == "unverified"
    jsonschema.validate(providers["codex"], json.loads((quota_fixtures / "public_view_schema.json").read_text()))

    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$HOME/ao-args"
if [ "$1" = spawn ]; then
  echo '{"session":{"id":"demo-1"}}'
elif [ "$2" = settings.get ]; then
  echo '{"accountHandoff":true}'
elif [ "$2" = account.session ]; then
  echo '{}'
else
  exit 1
fi
""")
    binary.chmod(0o700)
    # 59% is measured and healthy: the default startup stays allowed for dispatch.
    delivered = run_pool_cli(spawn_args("req-healthy") + ["--json"])
    assert delivered.returncode == 0, delivered.stderr
    assert "gpt-6.3-astra" in delivered.stdout

    gemini_only = dict(pools=dict(worker=[dict(channel="ao-agy", model="gemini-helium-xhigh", harness="agy")]))
    anonymous_pool(ao, [dict(gemini[0], remaining_pct=0.0), gemini[1]])
    write_json(ao.pools, gemini_only)
    refused = run_pool_cli(spawn_args("req-zero") + ["--dry-run"])
    assert refused.returncode == 1 and "all_exhausted" in refused.stderr
    anonymous_pool(ao, gemini)
    ao.snapshot["channels"][0].update(status="stale", error_code="network")
    ao.save()
    write_json(ao.pools, gemini_only)
    view = pool.account_buckets()[gemini_key]
    assert (view["quota_state"], view["routing_effect"], view["unpaired_default"]) == ("stale", "unknown", False)
    assert view["remaining_pct"] is None and widget.routing.unavailable(view)
    role = json.loads(run_pool_cli(["rotation", "--dashboard", "--json"]).stdout)["roles"]["worker"]
    row, = role["current"]
    assert (row["quota_state"], row["skip_reason"], row["pacing"]["state"]) == ("stale", "unpaired", "neutral")
    assert not role["next_picks"]
    refused = run_pool_cli(spawn_args("req-stale") + ["--dry-run"])
    assert refused.returncode == 1 and "all_unavailable" in refused.stderr

    # A multi-account Quota snapshot switches the fallback off for every member.
    anonymous_pool(ao, gemini)
    for channel in ao.snapshot["channels"]:
        channel["accounts"] = []
    ao.save()
    assert all(view["remaining_pct"] is None and not view["unpaired_default"]
               for view in pool.account_buckets().values())
