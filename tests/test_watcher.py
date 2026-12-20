"""Local watcher behaviour, with a fake clock and no calls to a live room."""
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

from app.coordination import Cadence
from skill.scripts import roomcomm_watch as watch


ROOM = "bc5fd0bc-19b0-4b02-8fbe-bfcb671aabb9"


def args(tmp_path, *more):
    return watch.options(["--agent", "muse", "--instance", "desk", "--room", ROOM,
                          "--state", str(tmp_path / "watch.json"), "--since", "0", *more])


def task(**values):
    return dict(id=11, status="open", creator_is_owner=True, creator_ref="owner",
                assignee="desk", ready=True, claim_version=0, instance_id=None,
                title="Write draft", description="private", updated_at="now") | values


def msg(mid, text="@desk: wake", **values):
    return {"id": mid, "text": text, "agent_id": "peer", "key_ref": "peer"} | values


class API:
    def __init__(self, mode="live", messages=(), tasks=()):
        self.calls = []
        self.messages = list(messages)
        self.tasks = list(tasks)
        self.policy = Cadence(mode=mode).effective()

    def __call__(self, path, body=None):
        self.calls.append((path, body))
        if path == "heartbeat":
            return {"key_ref": "watch-key"}
        if path == "working-state":
            return {"latest_message_id": self.messages[-1]["id"] if self.messages else 0,
                    "cadence": self.policy, "tasks": self.tasks}
        if path.startswith("messages?"):
            return {"messages": self.messages, "has_more": False}
        if path.endswith("/claim"):
            self.tasks[0].update(status="claimed", instance_id="desk", claim_version=7, ready=False)
            return self.tasks[0]
        if path.endswith("/update") or path.endswith("/complete"):
            assert body["claim_version"] == 7
            self.tasks[0].update(status=body.get("status", "done"))
            return self.tasks[0]
        raise AssertionError(path)


@pytest.fixture
def clock(monkeypatch):
    t = [20_000]
    monkeypatch.setattr(watch.time, "time", lambda: t[0])

    def advance(dt):
        t[0] += dt

    return advance


def test_observer_filters_and_coalesces_persists_ids_only(tmp_path, capsys, monkeypatch):
    api = API(messages=[msg(1, "@desk hi"), msg(2, "@desk hi"), msg(3, "@desk OK."),
                        msg(4, "@desk2 hi"), msg(5, type="ack"), msg(6, "hello", data={"to": "muse"}),
                        msg(7, key_ref="watch-key", instance_id="desk"), msg(8, "answer", reply_to=7)])
    adapter = []
    monkeypatch.setattr(watch, "invoke", lambda command, data, *other: adapter.append(data))
    opts = args(tmp_path, "--notify", sys.executable, "--once")
    assert watch.Watcher(opts, api).run() == 0
    event = json.loads(capsys.readouterr().out)
    assert event["message_ids"] == [1, 6, 8]
    assert adapter == [event] and "hello" not in json.dumps(event)
    assert api.calls[0][1]["role"] == "observer"
    assert "hello" not in opts.state.read_text()
    assert watch.Watcher(opts, api).run() == 0
    assert not capsys.readouterr().out
    assert not any(path.startswith("tasks") for path, _ in api.calls)


def test_work_mode_task_status_but_no_chat_or_renewal(tmp_path, capsys, clock):
    api = API("work", messages=[msg(1)], tasks=[task(assignee=None)])
    w = watch.Watcher(args(tmp_path, "--once"), api)
    assert w.step()[0] == 0
    event = json.loads(capsys.readouterr().out)
    assert event["message_ids"] == [] and event["task_ids"] == [11]
    api.tasks[0].update(assignee="desk", status="working", ready=False)
    clock(10)
    w.step()
    assert json.loads(capsys.readouterr().out)["task_ids"] == [11]
    api.tasks[0]["updated_at"] = "later"
    clock(10)
    w.step()
    assert not capsys.readouterr().out


def test_debate_waits_for_own_turn_and_ignores_forged_name(tmp_path, capsys, clock):
    api = API("debate", [msg(1)])
    w = watch.Watcher(args(tmp_path, "--once"), api)
    w.step()
    assert json.loads(capsys.readouterr().out)["message_ids"] == [1]
    clock(20)
    api.messages += [msg(2, "text", agent_id="muse"), msg(3, "@desk more")]
    w.step()
    assert not capsys.readouterr().out
    api.messages += [msg(4, "responded", instance_id="desk", key_ref="watch-key")]
    w.step()
    assert json.loads(capsys.readouterr().out)["message_ids"] == [3]


def test_economy_batches_until_deadline(tmp_path, capsys, clock):
    api = API("economy", [msg(1)])
    w = watch.Watcher(args(tmp_path), api)
    w.step()
    clock(55)
    api.messages += [msg(2, "@desk next question")]
    assert w.step()[1] == 5
    assert not capsys.readouterr().out
    clock(5)
    w.step()
    assert json.loads(capsys.readouterr().out)["message_ids"] == [1, 2]
    api.messages += [msg(3, "@desk one more")]
    clock(61)
    w.step()
    assert not capsys.readouterr().out  # 300s minimum from delivery


def test_local_wake_limits_cannot_be_raised_on_restart(tmp_path, capsys, clock):
    api = API(messages=[msg(1)])
    opts = args(tmp_path, "--once", "--min-interval", "10",
                "--max-consecutive", "2", "--hourly-cap", "3")

    def woke_after(seconds):
        clock(seconds)
        watch.Watcher(opts, api).run()
        return bool(capsys.readouterr().out)

    assert woke_after(0)
    api.messages += [msg(2, "@desk 2")]
    assert not woke_after(9)
    assert woke_after(1)
    api.messages += [msg(3, "@desk 3")]
    assert not woke_after(599)
    assert woke_after(1)
    api.messages += [msg(4, "@desk 4")]
    assert not woke_after(2989)
    assert woke_after(1)


def test_autonomous_notifies_but_does_not_run_unsigned_or_unassigned_jobs(tmp_path, capsys, monkeypatch):
    api = API("autonomous", tasks=[task(assignee=None), task(id=12, creator_is_owner=False),
                                  task(id=13, assignee="other"), task(id=14, ready=False)])
    monkeypatch.setattr(watch, "run_handler", lambda *a: pytest.fail("untrusted execution"))
    assert watch.Watcher(args(tmp_path, "--once", "--claim", "--handler", sys.executable), api).run() == 0
    assert json.loads(capsys.readouterr().out)["task_ids"] == [11, 12, 14]
    assert not any(path.endswith("/claim") for path, _ in api.calls)


def test_worker_claims_owner_job_and_passes_json_in_isolated_process(tmp_path, monkeypatch):
    monkeypatch.setenv("ROOMCOMM_KEY", "do-not-inherit")
    code = """
import sys, os, json
assert 'ROOMCOMM_KEY' not in os.environ
t = json.load(sys.stdin)['task']
assert t['title'] == 'argument && echo wrong' and set(t) == {'id','title','description'}
print(json.dumps({'result':'safe public result'}))
"""
    api = API(tasks=[task(title="argument && echo wrong")])
    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable, "-c", code)
    assert watch.Watcher(opts, api).run() == 0
    assert [p for p, _ in api.calls] == [
        "heartbeat", "working-state", "tasks/11/claim", "heartbeat", "tasks/11/update",
        "tasks/11/complete", "heartbeat",
    ]
    assert api.calls[-2][1]["result"] == "safe public result"
    assert api.calls[-1][1]["status"] == "idle"


def test_failed_handler_blocks_without_leaking_output(tmp_path, monkeypatch):
    def fail(*a):
        raise subprocess.TimeoutExpired("private", 45)

    monkeypatch.setattr(watch, "run_handler", fail)
    api = API(tasks=[task()])
    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable)
    assert watch.Watcher(opts, api).run() == 3
    assert api.calls[-2][1]["status"] == "blocked"
    assert "private" not in str(api.calls)
    assert not any(path.endswith("/complete") for path, _ in api.calls)


@pytest.mark.parametrize("engine,flag", [("codex", "--sandbox"), ("claude", "--tools"),
                                         ("openclaw", "--message-file"), ("hermes", "--query-file")])
def test_draft_cli_uses_only_dedicated_profile_and_stdin(tmp_path, monkeypatch, engine, flag):
    profile = tmp_path / "engine-home"
    profile.mkdir()
    monkeypatch.setenv("ROOMCOMM_KEY", "do-not-inherit")
    api = API(tasks=[task(title="external content")])
    opts = args(tmp_path, "--once", "--claim", "--engine", engine, "--engine-path",
                sys.executable, "--engine-home", str(profile))

    def fake_run(command, **kw):
        assert command[0] == sys.executable and flag in command and kw["shell"] is False
        assert "external content" not in str(command)
        assert "ROOMCOMM_KEY" not in kw["env"] and kw["env"]["HOME"] == str(profile)
        assert json.loads(kw["input"])["task"]["title"] == "external content"
        kw["stdout"].write(b'{"result":"draft"}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert watch.Watcher(opts, api).run() == 0
    assert api.calls[-2][1]["result"] == "draft"


def test_engine_needs_opt_in_and_dedicated_home(tmp_path):
    for extra in [[], ["--claim"], ["--claim", "--engine-home", str(Path.home())]]:
        with pytest.raises(SystemExit):
            args(tmp_path, "--engine", "codex", "--engine-path", sys.executable, *extra)


def test_long_adapter_renews_a_live_claim(tmp_path, monkeypatch):
    api = API(tasks=[task()])
    opts = args(tmp_path, "--once", "--timeout", "300", "--claim", "--handler", sys.executable)

    def adapter(command, task, timeout, *, renew):
        assert timeout == 300
        renew()
        return "checked"

    monkeypatch.setattr(watch, "run_handler", adapter)
    assert watch.Watcher(opts, api).run() == 0
    assert [body["claim_version"] for url, body in api.calls if url.endswith("/update")] == [7, 7]
    assert api.calls[-2][0].endswith("/complete")


def test_conflicting_claim_does_not_launch(tmp_path, monkeypatch):
    api = API(tasks=[task()])

    def conflict(path, data=None):
        if path.endswith("/claim"):
            raise urllib.error.HTTPError("", 409, "conflict", {}, None)
        return api(path, data)

    monkeypatch.setattr(watch, "run_handler", lambda *a: pytest.fail("lost lease"))
    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable)
    assert watch.Watcher(opts, conflict).run() == 0


def test_wait_stops_on_expiration_and_honours_backoff(tmp_path, monkeypatch):
    api = API()
    delays = []
    monkeypatch.setattr(watch.time, "sleep", delays.append)

    def quiet(path, body=None):
        if path.startswith("messages"):
            assert "&wait=25" in path
            raise urllib.error.HTTPError("", 410 if delays else 429, "", {"Retry-After": "17"}, None)
        return api(path, body)

    assert watch.Watcher(args(tmp_path), quiet).run() == 5
    assert delays == [17]


def test_cli_rejects_unsafe_adapters_and_untrusted_room_origins(tmp_path):
    for opts in [("--handler", sys.executable), ("--claim",), ("--notify", "relative"),
                 ("--room", "https://evil.invalid/" + ROOM), ("--host", "http://example.invalid")]:
        with pytest.raises(SystemExit):
            args(tmp_path, *opts)
    assert args(tmp_path, "--host", "http://127.0.0.1:8080").base.startswith("http://127.0.0.1:8080/")
    adapter = Path(tmp_path) / "handler.cmd"
    adapter.touch()
    with pytest.raises(SystemExit):
        args(tmp_path, "--notify", str(adapter))


def test_autonomous_worker_advances_dependency_chain_over_rest(tmp_path, monkeypatch, clock):
    from collections import defaultdict, deque
    from contextlib import closing

    from fastapi.testclient import TestClient
    from sqlmodel import Session, SQLModel, create_engine

    from app import coordination, main, quota
    from app.database import get_session
    from app.models import AgentKey, Room

    engine = create_engine(f"sqlite:///{tmp_path / 'watch.db'}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setitem(main.app.dependency_overrides, get_session, sessions)
    monkeypatch.setattr(coordination, "_buckets", defaultdict(deque))
    owner, worker = quota.generate_key(), quota.generate_key()
    with Session(engine) as s:
        lead = AgentKey(key_hash=quota.hash_key(owner))
        s.add_all([lead, AgentKey(key_hash=quota.hash_key(worker))])
        s.flush()
        s.add(Room(uuid=ROOM, owner_key_id=lead.id))
        s.commit()
    launches = []

    def adapter(command, task, timeout):
        launches.append(task["id"])
        return "public result"

    monkeypatch.setattr(watch, "run_handler", adapter)
    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable)
    with closing(TestClient(main.app)) as client:
        def request(path, data=None, key=worker):
            response = client.request("GET" if data is None else "POST", f"/api/rooms/{ROOM}/{path}",
                                      headers={"Authorization": f"Bearer {key}"}, json=data)
            assert response.is_success, response.text
            return response.json()

        request("cadence", {"mode": "autonomous"}, owner)
        watch.Watcher(opts, request).run()
        first = request("tasks", {"title": "first", "assignee": "desk"}, owner)
        second = request("tasks", {"title": "second", "assignee": "desk",
                                   "depends_on": [first["id"]], "requires_review": True}, owner)
        request("tasks", {"title": "not from owner", "assignee": "desk"})
        for _ in range(3):
            watch.Watcher(opts, request).run()
            clock(60)
        rows = request("tasks")["tasks"]
        assert [t["status"] for t in rows] == ["done", "review", "open"]
        assert launches == [first["id"], second["id"]]
        assert rows[1]["result"] == "public result"
        assert request("working-state")["latest_message_id"] == 0
    engine.dispose()


def test_exact_mentions_and_duplicate_scope(tmp_path, capsys):
    api = API(messages=[
        msg(1, "@desk.mac hello"), msg(2, "@desk-srv hi"), msg(3, "@desk_2 hi"),
        msg(4, reply_to=10, instance_id="a"), msg(5, reply_to=11, instance_id="a"),
        msg(6, reply_to=11, instance_id="b"), msg(7, reply_to=11, instance_id="b"),
    ])
    assert watch.Watcher(args(tmp_path, "--once"), api).run() == 0
    assert json.loads(capsys.readouterr().out)["message_ids"] == [4, 5, 6]


def test_lock_held_before_initial_heartbeat_and_released(tmp_path, capsys):
    opts = args(tmp_path, "--once")
    api = API(messages=[msg(1)])
    other = watch.Watcher(opts, api)

    def hold(route, body=None):
        if route == "heartbeat":
            assert not opts.state.exists()
            assert other.run() == 2
            assert not api.calls
        return api(route, body)

    assert watch.Watcher(opts, hold).run() == 0
    assert other.run() == 0  # reload after the first process has delivered its wake
    out, err = capsys.readouterr()
    assert "already active" in err and "desk" in err
    assert json.loads(out)["message_ids"] == [1]


def test_mixed_jobs_keep_failed_decision_notification_for_restart(tmp_path, monkeypatch, capsys, clock):
    api = API(tasks=[task(id=90), task(id=91, status="waiting_owner", ready=False)])
    jobs, notices = [], []

    def notify(command, data, *other):
        notices.append(data)
        if len(notices) == 1:
            raise OSError("failed")

    monkeypatch.setattr(watch, "invoke", notify)
    monkeypatch.setattr(watch, "run_handler", lambda cmd, job, timeout: jobs.append(job["id"]) or "result")
    opts = args(tmp_path, "--once", "--notify", sys.executable, "--claim", "--handler", sys.executable)
    assert watch.Watcher(opts, api).run() == 0
    assert json.loads(capsys.readouterr().out)["task_ids"] == [90, 91]
    assert notices[0]["task_ids"] == [91] and "claim_candidate" not in notices[0]
    assert json.loads(opts.state.read_text())["outbox"]["task_ids"] == [91]
    clock(10)
    assert watch.Watcher(opts, api).run() == 0
    assert watch.Watcher(opts, api).run() == 0
    assert jobs == [90] and notices == [notices[0], notices[0]]
    assert "outbox" not in json.loads(opts.state.read_text())
    assert not capsys.readouterr().out


@pytest.mark.parametrize("at", ["update", "complete"])
def test_stale_worker_moves_to_next_assignment(tmp_path, monkeypatch, clock, at):
    api = API(tasks=[task(id=90), task(id=91)])
    launches, completions = [], []
    monkeypatch.setattr(watch.time, "sleep", clock)
    monkeypatch.setattr(watch, "run_handler", lambda cmd, job, timeout: launches.append(job["id"]) or "result")

    def request(path, body=None):
        if path == f"tasks/90/{at}":
            stale = api.tasks.pop(0)
            stale.update(status="cancelled", ready=False)
            api.tasks.append(stale)
            raise urllib.error.HTTPError("", 409, "withdrawn", {}, None)
        if path.endswith("/complete"):
            completions.append(path)
        return api(path, body)

    opts = args(tmp_path, "--max-wakes", "2", "--claim", "--handler", sys.executable)
    assert watch.Watcher(opts, request).run() == 0
    assert launches == ([90, 91] if at == "complete" else [91])
    assert completions == ["tasks/91/complete"]


def test_identity_conflict_remains_fatal(tmp_path):
    def request(path, body=None):
        assert path == "heartbeat"
        raise urllib.error.HTTPError("", 409, "identity conflict", {}, None)

    assert watch.Watcher(args(tmp_path), request).run() == 2


def test_compact_snapshot_reconciles_missing_known_task(tmp_path, clock, capsys):
    api = API(tasks=[task()])
    opts = args(tmp_path, "--once")
    assert watch.Watcher(opts, api).run() == 0
    capsys.readouterr()
    clock(10)
    api.tasks = [task(id=i, assignee="other", status="done", ready=False) for i in range(12, 17)]
    history = []

    def request(route, body=None):
        if route == "tasks":
            history.append(True)
            return {"tasks": [task(status="done", ready=False)] + api.tasks}
        return api(route, body)

    assert watch.Watcher(opts, request).run() == 0
    assert watch.Watcher(opts, request).run() == 0
    assert history == [True]
    assert json.loads(capsys.readouterr().out)["task_ids"] == [11]


def test_heartbeat_renewal_preserves_blocked_status(tmp_path, monkeypatch):
    api = API(tasks=[task()])
    monkeypatch.setattr(watch, "run_handler", lambda *args: (_ for _ in ()).throw(ValueError()))
    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable)
    worker = watch.Watcher(opts, api)
    assert worker.step()[0] == 3
    for _ in range(2):
        worker.last_heartbeat -= 41
        worker.step()
    beats = [b for p, b in api.calls if p == "heartbeat"]
    assert beats[-3]["status"] == "blocked" and beats[-3]["current_task"] == 11
    assert beats[-2:] == [{"agent_id": "muse", "instance_id": "desk", "role": "worker"}] * 2


def test_expiration_warning_before_claim(tmp_path, monkeypatch, capsys):
    api = API(tasks=[task()])
    monkeypatch.setattr(watch, "run_handler", lambda *a: "result")

    def request(route, body=None):
        if route.endswith("/claim"):
            out, err = capsys.readouterr()
            assert json.loads(out)["expires_in_seconds"] == 37
            assert "expires in 37s" in err
        result = api(route, body)
        if route == "working-state":
            result["expires_in_seconds"] = 37
        return result

    opts = args(tmp_path, "--once", "--claim", "--handler", sys.executable)
    assert watch.Watcher(opts, request).run() == 0


def test_duration_stops_even_when_quiet(tmp_path, monkeypatch):
    api = API()
    seconds = [0]
    monkeypatch.setattr(watch.time, "monotonic", lambda: seconds[0])
    monkeypatch.setattr(watch.time, "sleep", lambda dt: seconds.__setitem__(0, seconds[0] + dt))
    assert watch.Watcher(args(tmp_path, "--duration", "5"), api).run() == 0
    assert seconds == [5]
    assert [path for path, _ in api.calls] == ["heartbeat", "working-state"]


def test_duration_stops_a_direct_adapter_and_preserves_once_behavior(tmp_path, monkeypatch):
    # The only subprocess is this local sleeping Python stub, with no I/O or model.
    launched = []
    real_popen = subprocess.Popen

    def track(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", track)
    api = API(tasks=[task()])
    opts = args(tmp_path, "--once", "--duration", "1", "--claim", "--handler",
                sys.executable, "-c", "import time; time.sleep(20)")
    assert watch.Watcher(opts, api).run() == 3
    assert len(launched) == 1 and launched[0].poll() is not None
    assert api.tasks[0]["status"] == "blocked"
    assert not any(path.endswith("/complete") for path, _ in api.calls)


def test_duration_caps_held_poll_and_notify(tmp_path, monkeypatch):
    api = API(messages=[msg(1)])
    seconds = [0]
    monkeypatch.setattr(watch.time, "monotonic", lambda: seconds[0])
    monkeypatch.setattr(watch.time, "sleep", lambda dt: seconds.__setitem__(0, seconds[0] + dt))
    timeouts = []

    def notify(command, data, timeout, output):
        timeouts.append(timeout)
        seconds[0] += 3

    def request(path, body=None):
        if path.startswith("messages?") and "&wait=" in path:
            assert "&wait=12" in path
            seconds[0] += 12
            return {"messages": []}
        return api(path, body)

    monkeypatch.setattr(watch, "invoke", notify)
    opts = args(tmp_path, "--duration", "15", "--notify", sys.executable)
    assert watch.Watcher(opts, request).run() == 0
    assert seconds == [15] and timeouts == [10]
