"""Exercise detached CodeBuddy dispatch and the real global watchdog loop offline."""

import concurrent.futures
import datetime
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def executable(path, body):
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(0o700)


@pytest.fixture
def dispatch_job(pool, iso_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AO_SESSION_ID", "parent")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "--allow-empty",
        "-qm",
        "initial",
    )
    git(repo, "tag", "base")
    git(repo, "update-ref", "refs/remotes/origin/HEAD", "HEAD")
    git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "--allow-empty",
        "-qm",
        "newer",
    )
    state = iso_home / ".ao/state"
    lock = state / "dispatch-locks" / f"cb-worktree-{hashlib.sha1(str(repo).encode()).hexdigest()[:12]}.lock"
    executable(
        repo / ".git/hooks/post-checkout",
        f"""
import fcntl
with open({str(lock)!r}) as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(0)
    raise SystemExit('worktree created without lock')
""",
    )
    executable(
        Path(pool.AO_BIN),
        f"""
import json, sys
if sys.argv[1] == 'project':
    print(json.dumps({{'project': {{'path': {str(repo)!r}}}}}))
elif sys.argv[1] == 'send':
    with open({str(iso_home / "sent")!r}, 'a') as f:
        print(json.dumps(sys.argv[2:]), file=f)
""",
    )
    binary = tmp_path / "fake-codebuddy"
    executable(
        binary,
        """
import json, os, sys
print(json.dumps([os.getcwd(), os.getenv('AO_SESSION_ID'), os.getenv('AO_PARENT_SESSION_ID'), sys.argv[1:]]), flush=True)
if os.getcwd().endswith('crash'):
    print('fatal: simulated failure', file=sys.stderr)
    raise SystemExit(17)
""",
    )
    pools = tmp_path / "pool.json"
    pools.write_text(
        json.dumps(
            {
                "version": 1,
                "pools": {
                    "worker": [
                        {
                            "channel": "codebuddy-cli",
                            "model": "hy4-preview",
                            "family": "hy",
                            "weight": 2,
                            "binary": str(binary),
                        }
                    ]
                },
            }
        )
    )

    def command(name, *flags):
        return [
            str(pool.SCRIPT_REAL),
            "spawn",
            "--role",
            "worker",
            "--no-quota",
            "--pools",
            str(pools),
            "--project",
            "p",
            "--name",
            f"task-{name}",
            "--branch",
            name,
            "--prompt",
            "keep me: ao send --session parent",
            *flags,
        ]

    return repo, state, command


def finished(file):
    for _ in range(200):
        data = json.loads(file.read_text())
        if data["state"] != "running" and not data.get("notify_pending"):
            return data
        time.sleep(0.05)
    pytest.fail(f"wrapper did not exit: {file}")


def test_concurrent_dispatch(dispatch_job, iso_home):
    repo, state, command = dispatch_job

    def spawn(name):
        flags = ["--base", "HEAD"] if name == "crash" else []
        result = subprocess.run(
            [sys.executable, *command(name, "--no-watchdog", *flags)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with concurrent.futures.ThreadPoolExecutor(3) as executor:
        rows = list(executor.map(spawn, ["one", "two", "crash"]))
    for row in rows:
        name = row["worktreeName"]
        wt = repo / ".codebuddy/worktrees" / name
        assert wt.is_dir()
        assert git(wt, "branch", "--show-current") == "worktree-" + name
        assert git(wt, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD" if name == "crash" else "base")
        file = state / "codebuddy-jobs" / (row["jobId"] + ".json")
        job = finished(file)
        assert file.stat().st_mode & 0o777 == 0o600
        assert job["pid"] == row["pid"] and job["finished_at"] >= job["started_at"]
        assert job["state"] == ("failed" if name == "crash" else "completed")
        assert job["exit_code"] == (17 if name == "crash" else 0)
        assert job["notified"] and job["parent_sid"] == "parent" and job["wt_path"] == str(wt)
        cwd, session, parent, argv = json.loads(Path(job["log_path"]).read_text().splitlines()[0])
        assert (cwd, session, parent) == (str(wt), None, "parent")
        assert "--worktree" not in argv and "--worktree-branch" not in argv
        assert "-p" in argv and argv[argv.index("--output-format") + 1] == "stream-json"
        prompt = argv[-1]
        assert "keep me" in prompt and "ao report --done" not in prompt
        assert prompt.count("【完工回报（codebuddy-cli 专用）】") == 1
        assert "严禁调用" in prompt and "ao send --session parent --message" in prompt
        for field in ("状态", "基线", "实证", "未做/未验", "隐式决策/外溢", "下一步"):
            assert field in prompt
    sent = [json.loads(line) for line in (iso_home / "sent").read_text().splitlines()]
    assert len(sent) == 3
    assert all(
        args[:3] == ["--session", "parent", "--message"] and "[codebuddy-watchdog]" in args[3] for args in sent
    )
    assert any("17" in args[3] and "newer" in args[3] and "simulated failure" in args[3] for args in sent)


def test_git_failure_is_synchronous(dispatch_job):
    _, state, command = dispatch_job
    result = subprocess.run(
        [sys.executable, *command("bad", "--base", "missing", "--no-watchdog")],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0 and json.loads(result.stderr)["error"] == "CODEBUDDY_WORKTREE_FAILED"
    assert not list((state / "codebuddy-jobs").glob("*.json"))


def test_watchdog_attached_and_saved(dispatch_job, pool, monkeypatch, capsys):
    _, state, command = dispatch_job
    calls = []
    monkeypatch.setattr(pool, "ensure_global_watchdog_running", lambda **kw: calls.append(kw))
    monkeypatch.setattr(sys, "argv", command("watch"))
    assert pool.main() == 0
    row = json.loads(capsys.readouterr().out)
    assert len(calls) == 1
    finished(state / "codebuddy-jobs" / (row["jobId"] + ".json"))
    (record,) = json.loads(pool.DEFAULT_ROTATION_PATH.read_text())["dispatches"].values()
    assert record["state"] == "delivered" and record["session_id"] is None


def test_report_matching(pool):
    now = int(time.time())
    job = {"started_at": now, "wt_name": "cb-test", "display_name": "my job"}
    conv = {
        "messages": [
            {"role": "user", "text": "my job", "createdAt": iso(now - 30)},
            {"role": "user", "text": "my job", "createdAt": iso(now)},
            {"role": "user", "text": "[watchdog] cb-test", "createdAt": iso(now + 1)},
            {"role": "tool", "text": "my job", "createdAt": iso(now + 1)},
            {"role": "assistant", "text": "cb-test", "createdAt": iso(now + 1)},
            {"role": "user", "text": "[codebuddy-watchdog] cb-test", "createdAt": iso(now + 1)},
        ],
        "activities": [{"activityKind": "tool", "summary": "spawn my job", "createdAt": iso(now + 1)}],
    }
    assert not pool.codebuddy_report_received(conv, job)
    assert pool.codebuddy_report_received(
        {"messages": [{"role": "user", "createdAt": iso(now + 1), "text": "done: my job"}]}, job
    )
    assert not pool.codebuddy_report_received(
        {"activities": [{"createdAt": iso(now + 1), "detail": {"text": "done: my job"}}]}, job
    )
    conv["messages"].append({"role": "user", "text": "done: cb-test", "createdAt": iso(now + 1)})
    assert pool.codebuddy_report_received(conv, job)


def run_watchdog(pool, monkeypatch, sessions, turns):
    calls, sent, notices, handlers = [], [], [], {}

    def api(method, path, **kwargs):
        if path.startswith("sessions?"):
            return {"sessions": sessions}
        calls.append(path)
        return {"turns": turns[path] if isinstance(turns, dict) else turns}

    monkeypatch.setattr(pool, "request_ao_json", api)
    monkeypatch.setattr(pool, "send_watchdog_alert", lambda sid, msg: (True, sent.append((sid, msg)) or ""))
    monkeypatch.setattr(
        pool, "notify_macos", lambda title, msg: (True, notices.append(msg) or ""), raising=False
    )
    monkeypatch.setattr(pool, "WATCHDOG_HEALTH_POLL_SEC", 1e12, raising=False)
    monkeypatch.setattr(pool, "WATCHDOG_OVERLOAD_POLL_SEC", 1e12, raising=False)
    monkeypatch.setattr(pool.signal, "signal", lambda sig, fn: handlers.update({sig: fn}))
    monkeypatch.setattr(pool.time, "sleep", lambda _: handlers[signal.SIGTERM](None, None))
    monkeypatch.setattr(sys, "argv", ["ao-pool", "_watch-global"])
    for _ in range(2):
        assert pool.main() == 0
    return calls, sent, notices


def test_active_and_dead_cold_stall(pool, iso_home, monkeypatch):
    jobs = iso_home / ".ao/state/codebuddy-jobs"
    jobs.mkdir()
    old = time.time() - 3600
    key = "codebuddy-cli|hy4-preview|default"
    for name in ("done", "dead", "cold", "stall", "fresh"):
        log = iso_home / name
        if name in ("fresh", "stall"):
            log.write_text("progress")
        if name == "stall":
            os.utime(log, (old, old))
        job = {
            "job_id": name,
            "pid": 99999999 if name == "dead" else os.getpid(),
            "wt_name": name,
            "log_path": str(log),
            "started_at": old,
            "parent_sid": "parent",
            "candidate_key": key,
            "model": "hy4-preview",
            "state": "completed" if name == "done" else "running",
        }
        (jobs / (name + ".json")).write_text(json.dumps(job))
    assert pool._fetch_active_ao_counts()[key] == 3
    _, sent, _ = run_watchdog(pool, monkeypatch, [], [])
    assert len(sent) == 3
    for kind in ("dead", "cold_start", "stall"):
        assert any(
            sid == "parent" and kind in msg and "pid" in msg and str(iso_home) in msg for sid, msg in sent
        )
    assert json.loads((jobs / "dead.json").read_text())["state"] == "dead_alerted"


@pytest.mark.parametrize(
    "running,queued,expected", [(1200, 300, 1), (1199, 301, 0), (1300, 299, 0), (1500, 1600, 0)]
)
def test_orchestrator_queue(pool, monkeypatch, capsys, running, queued, expected):
    now = int(time.time())
    monkeypatch.setattr(pool.time, "time", lambda: now)
    orch = {
        "kind": "orchestrator",
        "id": "orch",
        "projectId": "p",
        "status": "working",
        "lastInteractionAt": iso(now - 2000),
    }
    sessions = [
        orch,
        dict(orch, id="idle", status="idle"),
        dict(orch, id="new", lastInteractionAt=iso(now - 60)),
    ]
    turns = [
        {"id": "turn", "state": "running", "startedAt": iso(now - running)},
        {"state": "queued", "requestedAt": iso(now - queued)},
    ]
    turns_by_path = {
        "sessions/orch/conversation": turns,
        "sessions/new/conversation": [{"state": "running", "startedAt": iso(now - 60)}],
    }
    calls, sent, notices = run_watchdog(pool, monkeypatch, sessions, turns_by_path)
    assert calls == ["sessions/orch/conversation", "sessions/new/conversation"] * 2
    assert not sent and len(notices) == expected
    assert capsys.readouterr().out.count("orch_turn_hung_queued") == expected


def test_prompt_preserves_task_text(pool):
    task = "keep **task**"
    prompt = pool.codebuddy_prompt(task, "parent", "task", "wt")
    assert prompt.startswith(task)
    assert pool.codebuddy_prompt(prompt, "parent", "task", "wt") == prompt
    assert (
        pool.codebuddy_prompt(
            task + "\n\n---\n\n**" + pool.REPORT_TEMPLATE_MARKER + "**\nao report --done",
            "parent",
            "task",
            "wt",
        )
        == prompt
    )


def test_wrapper_existing_report_and_failed_send_retry(pool, iso_home, monkeypatch):
    job_file = iso_home / ".ao/state/codebuddy-jobs/exit.json"
    job_file.parent.mkdir()
    job = {
        "started_at": time.time() - 30,
        "parent_sid": "parent",
        "display_name": "task",
        "wt_name": "cb-test",
        "wt_path": str(iso_home),
        "log_path": str(iso_home / "log"),
        "state": "running",
        "notified": False,
    }
    Path(job["log_path"]).write_text('{"error":{"message":"token=private-value"}}\n')
    monkeypatch.setattr(sys, "argv", ["ao-pool", "_run-codebuddy-job", "--job-file", str(job_file)])
    conv = {"messages": [{"role": "user", "createdAt": iso(time.time()), "text": "done cb-test"}]}
    monkeypatch.setattr(pool, "request_ao_json", lambda *args, **kwargs: conv)
    attempts = []
    monkeypatch.setattr(pool, "send_watchdog_alert", lambda sid, msg: (False, attempts.append(msg)))
    for rc in (0, 1):
        job_file.write_text(json.dumps(job))
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([sys.executable, "-c", f"exit({rc})"])))
        assert pool.main() == rc
        assert len(attempts) == rc
        assert json.loads(job_file.read_text())["notified"] is (rc == 0)
    _, sent, _ = run_watchdog(pool, monkeypatch, [], [])
    assert len(sent) == 1 and sent[0][0] == "parent"
    assert "private-value" not in sent[0][1] and "private-value" not in attempts[0]
    assert json.loads(job_file.read_text())["notified"]


@pytest.mark.parametrize("kind", ["command", "mcp_tool"])
def test_tool_activity_cannot_suppress_wrapper_fallback(pool, iso_home, monkeypatch, kind):
    now = int(time.time())
    job_file = iso_home / "job.json"
    job_file.write_text(json.dumps({
        "started_at": now - 30, "parent_sid": "parent", "display_name": "check status",
        "wt_name": "cb-test", "wt_path": str(iso_home), "log_path": str(iso_home / "log"),
        "state": "running", "notified": False,
    }))
    conv = {
        "activities": [{
            "activityKind": kind, "createdAt": iso(now), "summary": "check status",
            "detail": {"text": "git -C /repo/.codebuddy/worktrees/cb-test status"},
        }],
        "messages": [{"role": "assistant", "text": "check status cb-test", "createdAt": iso(now)}],
    }
    monkeypatch.setattr(pool, "request_ao_json", lambda *args, **kwargs: conv)
    sent = []
    monkeypatch.setattr(pool, "send_watchdog_alert", lambda sid, msg: (True, sent.append((sid, msg))))
    monkeypatch.setattr(sys, "argv", ["ao-pool", "_run-codebuddy-job", "--job-file", str(job_file)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([sys.executable, "-c", "pass"])))
    assert pool.main() == 0
    assert len(sent) == 1 and sent[0][0] == "parent" and "[codebuddy-watchdog]" in sent[0][1]
    assert json.loads(job_file.read_text())["notified"] is True


@pytest.mark.parametrize("age", [1800, 1190])
def test_orchestrator_first_poll_uses_running_turn_age(pool, monkeypatch, age):
    now = int(time.time())
    sessions = [{"id": "orch", "kind": "orchestrator", "status": "working", "lastInteractionAt": iso(now - 10)}]
    turns = [
        {"state": "running", "id": "current", "startedAt": iso(now - age)},
        {"state": "queued", "requestedAt": iso(now - 600)},
    ]
    calls, notices, logs = [], [], []
    cache, alerted = {}, {}
    monkeypatch.setattr(pool, "notify_macos", lambda title, msg: (True, notices.append(msg)))

    def read(sid):
        calls.append(sid)
        return {"turns": turns}

    pool.watch_orchestrator_queue(sessions, read, now, cache, alerted, logs.append)
    assert calls == ["orch"] and cache == {"orch": now - age}
    if age >= 1200:
        assert len(notices) == 1 and "orch_turn_hung_queued" in logs[0]
    else:
        assert not notices
        pool.watch_orchestrator_queue(sessions, read, now + 9, cache, alerted, logs.append)
        assert calls == ["orch"] and not notices
        pool.watch_orchestrator_queue(sessions, read, now + 10, cache, alerted, logs.append)
        assert calls == ["orch", "orch"] and len(notices) == 1


def test_strict_inbound_and_boundaries(pool):
    t = 1800000000
    job = dict(started_at=t-1, wt_name="cb-test", display_name="work")
    detail = dict(event="steer", origin="automation", senderSessionId="wid", providerInputText="cb-test")
    activity = dict(activityKind="system", summary="[via ao send]", createdAt=iso(t), detail=detail)
    conv = {"activities":[activity]}
    assert pool.codebuddy_report_received(conv, job)
    assert pool.parent_has_worker_report(conv, "wid", t)
    assert not pool.parent_has_worker_report(conv, "wid", t+1)
    assert not pool.parent_has_worker_report(conv, "wid", 0, before_ts=t)
    assert pool.parent_has_worker_report(conv, "wid", 0, before_ts=t+1)
    assert not pool.codebuddy_report_received(conv, dict(job, started_at=t))
    for bad in [dict(activity, activityKind=k) for k in ("command", "mcp_tool", "file_change")] + [
        dict(activity, summary="work [from wid]"), dict(activity, createdAt=None),
        dict(activity, detail=dict(detail, event="command")),
        dict(activity, detail=dict(detail, origin="daemon")),
        dict(activity, detail=dict(detail, text="[watchdog]")),
        dict(activity, summary="[via ao send] [codebuddy-watchdog] work"),
    ]:
        assert not pool.parent_has_worker_report({"activities":[bad]}, "wid", t)
        assert not pool.codebuddy_report_received({"activities":[bad]}, job)
    for role, ts, text, ok in (("user", iso(t), "[from wid]", True),
                               ("user", iso(t), "<ao-worker-reports> wid", True),
                               ("user", iso(t), "<ao-worker-reports> wid-2", False),
                               ("user", None, "[from wid]", False),
                               ("assistant", iso(t), "[from wid]", False),
                               ("user", iso(t-3), "[from wid]", False),
                               ("user", iso(t), "[watchdog] [from wid]", False)):
        assert pool.parent_has_worker_report(dict(messages=[dict(role=role,createdAt=ts,text=text)]), "wid", t) is ok


@pytest.mark.parametrize("case", ["done", "parent", "failed", "reassign", "reassign_failed", "first",
                                  "empty", "api_down", "same_time", "tool", "event", "missing_start",
                                  "provider", "daemon", "mixed", "sender", "no_id"])
def test_followup_global_loop(pool, monkeypatch, case):
    t = 1800000000
    now = [t]
    handlers, sent, polls = {}, [], []
    worker = dict(kind="worker", id="wid", projectId="p", parentSessionId="parent",
                  status="idle", lastInteractionAt=iso(t-4), lastEventAt=iso(t))
    turn = dict(id="cur", startedAt=iso(t), hasHumanPrompt=True, hasEventPrompt=case=="event",
                state="failed" if case in ("failed","reassign_failed") else "completed")
    if case == "missing_start":
        turn.pop("startedAt")
    msg = dict(role="user", text="why?", turnId="cur", createdAt=iso(t))
    if case == "no_id":
        msg.pop("turnId")
    if case in ("provider","daemon"):
        msg.update(origin=case)
    if case == "sender":
        msg.update(senderSessionId="parent")
    if case.startswith("reassign"):
        msg.update(text="[via ao send] next task")
    messages = [] if case=="empty" else [msg]
    if case == "mixed":
        messages.append(dict(msg, origin="automation"))
    conv = dict(turns=[turn] if case=="first" else [dict(id="old"), turn], messages=messages)
    parent = {}
    if case in ("parent","reassign","reassign_failed"):
        parent["messages"] = [dict(role="user", text="[from wid] done", createdAt=iso(t-3))]
    if case == "tool":
        parent["activities"] = [dict(activityKind="command", summary="echo [from wid]", createdAt=iso(t-60))]
    def api(method, path, **kw):
        if path.startswith("sessions?"):
            polls.append(now[0])
            return {"sessions":[worker]}
        if path == "sessions/wid/conversation":
            return conv
        if path == "sessions/parent/conversation":
            return parent
        if path == "reports?projectId=p&sessionId=wid":
            if case == "api_down":
                raise OSError("offline")
            if case in ("parent","tool"):
                return {"reports":[]}
            return {"reports":[dict(state="done", createdAt=iso(t if case=="same_time" else t-3))]}
        raise ValueError(path)
    def tick(_):
        now[0] = t + 120
        if len(polls) >= 2:
            handlers[signal.SIGTERM](None,None)
    monkeypatch.setattr(pool, "request_ao_json", api)
    monkeypatch.setattr(pool, "send_watchdog_alert", lambda sid,msg,**kw: (True, sent.append(msg) or ""))
    monkeypatch.setattr(pool, "WATCHDOG_HEALTH_POLL_SEC", 1e12, raising=False)
    monkeypatch.setattr(pool, "WATCHDOG_OVERLOAD_POLL_SEC", 1e12, raising=False)
    monkeypatch.setattr(pool.signal, "signal", lambda sig, fn: handlers.update({sig:fn}))
    monkeypatch.setattr(pool.time, "time", lambda: now[0])
    monkeypatch.setattr(pool.time, "sleep", tick)
    monkeypatch.setattr(sys, "argv", ["ao-pool","_watch-global"])
    assert pool.main() == 0
    assert polls == [t, t + 120]
    assert len(sent) == (0 if case in ("done","parent","no_id") else 1)
    if case in ("failed","reassign_failed"):
        assert "失败" in sent[0]


def test_bounded_watchdog_and_summary(pool, monkeypatch, tmp_path):
    from unittest.mock import Mock
    run = Mock(return_value=subprocess.CompletedProcess([],0,"ok",""))
    with monkeypatch.context() as mp:
        mp.setattr(pool.subprocess, "run", run)
        for text in ("汉"*2000, "😀"*1000 + "文"*2000):
            assert pool.send_watchdog_alert("p", text, timeout=5)[0]
            value = run.call_args.args[0][-1]
            assert len(value) <= 800 and len(value.encode()) <= 2400
            assert value.endswith("…[已截断]") and "�" not in value
            assert run.call_args.kwargs["timeout"] == 5
    log = tmp_path / "error.log"
    log.write_text("error " + "😀"*1000)
    summary = pool.codebuddy_exit_summary(dict(display_name="长"*650, wt_name="cb", wt_path=tmp_path,
                                              log_path=str(log), exit_code=1))
    assert summary.startswith("[codebuddy-watchdog]") and summary.endswith("log_path="+str(log))
    assert "exit_code=1" in summary and "HEAD=" in summary
    assert len(summary) <= 800 and len(summary.encode()) <= 2400
    prompt = pool.codebuddy_prompt("task","p","n","wt")
    assert "600" in prompt and "1800" in prompt and "绝对路径" in prompt
