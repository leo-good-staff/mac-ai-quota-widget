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
                self.respond(200, {"ok": True, "rotation": {}})

        def do_POST(self):
            assert self.path == "/v1/pools/update"
            change = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            changes.append(change)
            if change.get("weight") == 0.5:
                self.respond(400, {"error": "权重冲突"})
                return
            row = rows[change["index"]]
            row.update(change)
            row.update(caps[row["channel"]][row["model"]])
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
