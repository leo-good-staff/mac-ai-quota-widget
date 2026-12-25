import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_quota_tui as tui


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    def cap(mode, values, fast=False):
        return dict(effort_mode=mode, allowed_efforts=values, supports_fast=fast, effort_hint="模型决定")
    caps = {"source-a": {"a": cap("none", []), "b": cap("binary", ["no", "yes"])},
            "source-b": {"c": cap("levels", ["tiny", "normal", "big"], True)}}
    rows = [dict(index=i, channel=ch, model=m, weight=1, enabled=True, effort=None, fast=False, **schema)
            for i, (ch, m, schema) in enumerate((ch, m, v) for ch, models in caps.items()
                                                for m, v in models.items())]
    payload = dict(ok=True, revision="v", roles=dict(worker=rows, planner=[], reviewer=[]),
                   channels=[dict(channel=ch, models=list(models)) for ch, models in caps.items()],
                   model_capabilities=caps)
    changes = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, data):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            if self.path == "/v1/pools":
                self.respond(200 if payload["ok"] else 404, payload)
            else:
                self.respond(200, payload.get("snapshot", {"ok": True, "rotation": {}}))

        def do_POST(self):
            assert self.path == "/v1/pools/update"
            change = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            changes.append(change)
            if change.get("weight") == 0.5:
                self.respond(400, {"error": payload.get("error", "权重冲突")})
                return
            target = payload["roles"][change["role"]]
            if change["action"] == "delete":
                target.pop(change["index"])
                for index, row in enumerate(target):
                    row["index"] = index
            else:
                if change["action"] == "add":
                    assert "index" not in change
                    target.append(dict(index=len(target)))
                    row = target[-1]
                else:
                    row = target[change["index"]]
                row.update(change)
                row.update(caps[row["channel"]][row["model"]])
                if payload.get("ignore_account"):
                    row.pop("account", None)
                if "account" in change and "account" in row:
                    row["resolved_account"] = "acc_a" if row["account"] == "default" else row["account"]
            if "channel_accounts" in payload:
                payload["revision"] += "x"
            self.respond(200, {"ok": True, "pools": payload})

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield (lambda: tui.TUIController(tmp_path / "stub", f"http://127.0.0.1:{server.server_port}", 1, False),
                   payload, changes)
        finally:
            server.shutdown()
            thread.join()


def screen(controller):
    console = Console(width=160, record=True)
    console.print(controller.snapshot_renderable(160))
    return console.export_text()


def test_pool_modes_and_return(api):
    create, _, changes = api
    c = create()
    assert "[m] 模型池" in screen(c)
    c.handle_key("m")
    assert "模型池配置" in screen(c)
    c.handle_key("e")
    c.handle_key("f")
    assert not changes and "模型决定" in screen(c)
    c.handle_key("DOWN")
    for value in ("no", "yes", "no"):
        c.handle_key("e")
        assert changes[-1]["effort"] == value
    c.handle_key("j")
    for value in ("tiny", "normal", "big", "tiny"):
        c.handle_key("e")
        assert changes[-1]["effort"] == value
    c.handle_key("f")
    assert changes[-1]["fast"] is True
    c.handle_key("]")
    assert "Planner" in screen(c)
    c.handle_key("[")
    for key in ("m", "q", "ESC"):
        assert c.handle_key(key)
        assert "[m] 模型池" in screen(c)
        c.handle_key("m")


def test_model_source_weight_and_enabled(api):
    create, _, changes = api
    c = create()
    c.handle_key("m")
    c.handle_key("-")
    assert "权重冲突" in screen(c)
    c.handle_key("+")
    assert changes[-1]["weight"] == 1.5
    c.handle_key(" ")
    assert changes[-1]["enabled"] is False
    c.handle_key("n")
    assert changes[-1]["model"] == "b" and changes[-1]["effort"] == "no"
    c.handle_key("c")
    assert changes[-1]["model"] == "c" and changes[-1]["channel"] == "source-b"
    assert changes[-1]["effort"] == "tiny" and changes[-1]["revision"] == "v"
    c.handle_key("c")
    assert not changes[-1].get("effort") and not changes[-1].get("fast")


def test_old_plugin(api):
    create, payload, changes = api
    payload["ok"] = False
    c = create()
    c.handle_key("m")
    assert "模型池配置" not in screen(c) and "[m] 模型池" not in screen(c) and not changes


def test_once_discovers_editing(api, capsys, monkeypatch):
    create, payload, _ = api
    controller = create()
    monkeypatch.setenv("COLUMNS", "180")
    args = ["--once", "--ao-url", controller.ao_url, "--snapshot", str(controller.snapshot_path)]
    assert tui.main(args) == 0
    assert "[m] 模型池" in capsys.readouterr().out
    payload["ok"] = False
    assert tui.main(args) == 0
    assert "[m] 模型池" not in capsys.readouterr().out


@pytest.fixture
def accounts_api(api):
    create, payload, changes = api
    rows = payload["roles"]["worker"]
    rows[:] = [dict(rows[0], resolved_account="acc_a")]
    payload.update(pools_path="pool-a", snapshot={"pools_path": "pool-a"})
    payload["model_capabilities"]["source-a"]["a"]["quota_provider"] = "agy-claude"
    payload["model_capabilities"]["source-a"]["b"]["quota_provider"] = "agy-gemini"
    payload["channel_accounts"] = {"source-a": [
        dict(account_key=f"acc_{key}", alias=alias, is_default=key == "a", auth_state="ok",
             exec_scope="native_selectable", runtime_lock_basis="platform_native_lock",
             runtime_lock_verified=True, exec_verified=True,
             buckets={"agy-claude": dict(remaining_pct=pct, status="ok", error_code=None),
                      "agy-gemini": dict(remaining_pct=31, status="ok", error_code=None)})
        for key, alias, pct in [("a", "研发", 0), ("b", "设计", 70)]
    ]}
    return create, payload, changes


def test_account_cycle_add_delete_and_readback(accounts_api):
    create, payload, changes = accounts_api
    c = create()
    c.handle_key("m")
    out = screen(c)
    assert "账号" in out and "自动" in out and "研发" in out and "0%" in out and "31%" not in out
    c.handle_key("a")
    assert changes == [dict(action="update", role="worker", pools_path="pool-a", revision="v", index=0, account="acc_a")]
    c.handle_key("A")
    assert changes[-1] == dict(action="add", role="worker", pools_path="pool-a", revision="vx", account="acc_b",
                               model="a", channel="source-a", weight=1, enabled=True, effort=None, fast=False)
    out = screen(c)
    assert "研发" in out and "设计" in out and "70%" in out and "31%" not in out
    c.handle_key("a")
    assert changes[-1] == dict(action="update", role="worker", pools_path="pool-a", revision="vxx", index=1, account="default")
    c.handle_key("+")
    assert changes[-1]["index"] == 1 and "account" not in changes[-1]
    rows = payload["roles"]["worker"]
    assert [(r["account"], r["weight"]) for r in rows] == [("acc_a", 1), ("default", 1.5)]
    c.handle_key("UP")
    c.handle_key("d")
    assert len(changes) == 4
    c.handle_key("d")
    assert changes[-1] == dict(action="delete", role="worker", pools_path="pool-a", revision="vxxxx", index=0)
    assert len(rows) == 1 and "自动" in screen(c)
    c.handle_key("n")
    assert "31%" in screen(c) and "70%" not in screen(c)


@pytest.mark.parametrize("capability,reason", [
    (dict(runtime_lock_basis="observable_only"), "全程锁定"),
    (dict(runtime_lock_verified=False), "全程锁定"),
    (dict(exec_verified=False), "执行"),
    (dict(exec_scope="inspect_only"), "仅查看"),
    (dict(quota_scope="single_only"), "单账号"),
])
def test_account_refusal_keeps_default_editable(accounts_api, capability, reason):
    create, payload, changes = accounts_api
    for account in payload["channel_accounts"]["source-a"]:
        account.update(capability)
    c = create()
    c.handle_key("m")
    for key in ("a", "A"):
        c.handle_key(key)
        assert reason in screen(c)
    assert changes == []
    c.handle_key("+")
    assert len(changes) == 1 and "account" not in changes[0]


def test_no_bucket_guess_and_old_pool(api, accounts_api):
    create, payload, changes = accounts_api
    del payload["model_capabilities"]["source-a"]["a"]["quota_provider"]
    c = create()
    c.handle_key("m")
    assert "未知" in screen(c) and "%" not in screen(c)
    del payload["channel_accounts"]
    c = create()
    c.handle_key("m")
    assert "账号" not in screen(c)
    c.handle_key("A")
    assert not changes and "不支持" in screen(c)


def test_unconfirmed_save_and_different_source(accounts_api):
    create, payload, changes = accounts_api
    payload["ignore_account"] = True
    c = create()
    c.handle_key("m")
    c.handle_key("a")
    assert len(changes) == 1 and "回读不一致" in screen(c) and "已保存" not in screen(c)
    payload.update(pools_path="pool-a", snapshot={"pools_path": "pool-b", "pools_revision": "vx"})
    c = create()
    c.handle_key("m")
    c.handle_key("a")
    assert len(changes) == 1 and "来源不一致" in screen(c)


def test_runtime_preview_uses_candidate_identity(accounts_api):
    create, payload, _ = accounts_api
    a, b = [dict(model="same", provider="codex", candidate_key="ao-codex|same|acc_" + key,
                 account_alias=alias, eligible=True, quota_pct=pct)
            for key, alias, pct in [("a", "研发", 0), ("b", "设计", 70)]]
    payload["snapshot"] = {"rotation": {
        "candidates": [dict(a, eligible=False, skip_reason="exhausted"), b],
        "preview": [dict(b, account_alias=None), dict(a, account_alias=None)]}}
    out = screen(create())
    line = next(line for line in out.splitlines() if "Next 5" in line)
    assert "设计" in line and "研发" in line and line.index("设计") < line.index("研发")
    assert "研发" in next(line for line in out.splitlines() if "exhausted" in line)


def test_refuse_fixed_channel_move_or_unverified_write(accounts_api):
    create, payload, changes = accounts_api
    row = payload["roles"]["worker"][0]
    row["account"] = "acc_a"
    c = create()
    c.handle_key("m")
    c.handle_key("c")
    assert not changes and "跨来源" in screen(c)
    payload["channel_accounts"]["source-a"][0]["runtime_lock_verified"] = False
    c = create()
    c.handle_key("m")
    c.handle_key("+")
    assert not changes and "全程锁定" in screen(c)
    c.handle_key(" ")
    assert changes[-1]["enabled"] is False and "account" not in changes[-1]


def test_duplicate_labels_and_stale_pool_source(accounts_api):
    create, payload, changes = accounts_api
    for member in payload["channel_accounts"]["source-a"]:
        member["alias"] = "重复"
    payload.update(pools_path="pool-a", snapshot={"pools_path": "pool-a"})
    c = create()
    c.handle_key("m")
    c.handle_key("A")
    assert changes[-1]["account"] == "acc_b"
    out = screen(c)
    assert "acc_a" in out and "acc_b" in out
    payload["snapshot"]["pools_path"] = "pool-b"
    c.refresh_data()
    c.handle_key("a")
    assert len(changes) == 1 and "来源不一致" in screen(c)


def test_sensitive_bridge_messages_not_rendered(accounts_api):
    create, payload, _ = accounts_api
    payload["error"] = "external_ref " + "e" * 16 + " fake" + "@example.test"
    c = create()
    c.handle_key("m")
    c.handle_key("-")
    out = screen(c)
    assert "提交失败" in out and not any(x in out for x in ("@", "external_ref", "e" * 16))


@pytest.mark.parametrize("preview", [
    {"error": "POOLS_SOURCE_MISMATCH", "rotation": {"state": "unavailable"}},
    {"rotation": {"state": "unavailable"}},
    {"pools_path": "pool-b", "pools_revision": "v"},
    {"pools_path": "pool-a", "pools_revision": "v", "error": "POOLS_SOURCE_MISMATCH"},
])
@pytest.mark.parametrize("already_open", [False, True])
def test_pool_source_checked_at_entry_and_before_post(api, preview, already_open):
    create, payload, changes = api
    good = {"pools_path": "pool-a", "pools_revision": "v"}
    payload.update(pools_path="pool-a", snapshot=good if already_open else preview)
    controller = create()
    controller.handle_key("m")
    if already_open:
        assert "模型池配置" in screen(controller)
        payload["snapshot"] = preview
    controller.handle_key("+")
    assert changes == []
    out = screen(controller)
    assert "来源不一致" in out and "已保存" not in out
    assert "pool-a" not in out and "pool-b" not in out


def test_pool_source_post_and_switched_file(api):
    create, payload, changes = api
    payload.update(pools_path="pool-a", snapshot={"pools_path": "pool-a", "pools_revision": "v"})
    c = create()
    c.handle_key("m")
    c.handle_key("+")
    assert changes == [dict(action="update", role="worker", index=0, weight=1.5,
                            pools_path="pool-a", revision="v")]
    payload["pools_path"] = "pool-b"
    c.handle_key("+")
    assert len(changes) == 1 and "来源不一致" in screen(c)


def test_only_legacy_single_account_may_omit_both_sources(api):
    create, payload, changes = api
    c = create()
    c.handle_key("m")
    c.handle_key("+")
    assert len(changes) == 1 and "pools_path" not in changes[0]
    payload["snapshot"] = {"error": "POOLS_SOURCE_MISMATCH", "rotation": {"state": "unavailable"}}
    c = create()
    c.handle_key("m")
    c.handle_key("+")
    assert len(changes) == 1 and "来源不一致" in screen(c)
    payload.update(channel_accounts={}, snapshot={"rotation": {}})
    c = create()
    c.handle_key("m")
    c.handle_key("+")
    assert len(changes) == 1 and "来源不一致" in screen(c)
