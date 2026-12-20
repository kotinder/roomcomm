"""Task state, authorization and concurrent claims over the actual REST routes."""
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app import coordination, main, quota, tasks
from app.database import get_session
from app.models import AgentKey, Room, utcnow


def _success(response):
    assert response.is_success, response.text
    return response.json()


class Team:
    def __init__(self, client, db):
        self.client = client
        self.headers = {}
        keys = {}
        for name in ("lead", "one", "two"):
            raw = quota.generate_key()
            keys[name] = AgentKey(key_hash=quota.hash_key(raw))
            db.add(keys[name])
            self.headers[name] = {"Authorization": f"Bearer {raw}"}
        db.flush()
        self.room, self.other = str(uuid4()), str(uuid4())
        for uuid in (self.room, self.other):
            db.add(Room(uuid=uuid, owner_key_id=keys["lead"].id))
        db.commit()
        self.url = f"/api/rooms/{self.room}/tasks"
        for name in keys:
            self.register(name, name)

    def register(self, key, instance, role="worker", room=None, **extra):
        _success(self.client.post(f"/api/rooms/{room or self.room}/heartbeat",
                                  headers=self.headers[key],
                                  json={"instance_id": instance, "agent_id": key,
                                        "role": role, "status": "idle", "has_context": True, **extra}))

    def create(self, **fields):
        return _success(self.client.post(self.url, headers=self.headers["lead"],
                                         json={"title": "Check figures", **fields}))

    def post(self, task, action, actor="one", **fields):
        return self.client.post(f"{self.url}/{task['id']}/{action}",
                                headers=self.headers[actor],
                                json={"instance_id": actor, **fields})

    def tasks(self):
        return _success(self.client.get(self.url))["tasks"]

    def active(self, actor="one"):
        page = _success(self.client.get(f"/api/rooms/{self.room}/presence"))
        row = next(i for i in page["instances"] if i["instance_id"] == actor)
        return row["status"], row["current_task"]


@pytest.fixture
def team(monkeypatch, tmp_path):
    # File-backed SQLite lets two TestClient requests hold separate connections.
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}",
                           connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setitem(main.app.dependency_overrides, get_session, sessions)
    monkeypatch.setattr(coordination, "_buckets", defaultdict(deque))
    with closing(TestClient(main.app)) as client, Session(engine) as db:
        yield Team(client, db)
    engine.dispose()


def test_assignment_dependencies_and_review(team):
    first = team.create(assignee="one", requires_review=True)
    second = team.create(depends_on=[first["id"]])
    assert first["creator_is_owner"] and first["ready"] and not second["ready"]
    assert team.post(first, "claim", "two").status_code == 403
    assert team.post(second, "claim", "two").status_code == 409
    claim = _success(team.post(first, "claim"))
    assert claim["status"] == "claimed" and claim["lease_until"].endswith("Z")
    assert team.active() == ("working", first["id"])
    assert team.post(first, "complete", "two", result="incorrect").status_code == 403
    review = _success(team.post(first, "complete", result="report.md"))
    assert review["status"] == "review" and review["result"] == "report.md"
    assert team.active() == ("idle", None)
    assert team.post(first, "update", status="done").status_code == 403
    assert team.post(second, "claim").status_code == 409
    done = _success(team.post(first, "update", "lead", status="done", note="Checked"))
    assert done["result"] == "report.md" and done["status"] == "done"
    assert team.tasks()[1]["ready"]
    _success(team.post(second, "claim", "two"))
    assert team.post(first, "update", "lead", status="open").status_code == 409


def test_simultaneous_claims_have_exactly_one_winner(team):
    task = team.create()
    gate = Barrier(2, timeout=10)

    def claim(name):
        gate.wait()
        return team.post(task, "claim", name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(claim, ("one", "two")))
    assert sorted(r.status_code for r in replies) == [200, 409]
    assigned = team.tasks()[0]
    assert assigned["instance_id"] == next(r.json()["instance_id"] for r in replies if r.is_success)
    assert assigned["claim_version"] == 1


def test_shared_key_workers_are_distinct_and_primary_reserves_decisions(team):
    team.register("lead", "lead", primary=True)
    team.register("lead", "second-session")
    team.register("one", "other-run")
    task = team.create(requires_review=True)
    _success(team.post(task, "claim"))
    assert team.post(task, "complete", instance_id="other-run", result="late").status_code == 403
    _success(team.post(task, "complete", result="ok"))
    secondary = {"instance_id": "second-session", "status": "done"}
    assert team.post(task, "update", "lead", **secondary).status_code == 403
    team.register("lead", "lead", status="sleeping")
    assert team.post(task, "update", "lead", **secondary).status_code == 403
    assert team.post(task, "update", "lead", status="done").status_code == 409
    team.register("lead", "second-session", primary=True)
    assert _success(team.post(task, "update", "lead", **secondary))["status"] == "done"


def test_safe_lease_recovery_fences_the_previous_run(team, monkeypatch):
    task = team.create(retry_safe=True)
    first = _success(team.post(task, "claim"))
    later = utcnow() + timedelta(seconds=tasks.LEASE_SECONDS + 1)
    monkeypatch.setattr(tasks, "utcnow", lambda: later)
    assert team.tasks()[0]["ready"]
    assert team.active() == ("idle", None)
    assert team.post(task, "complete", result="late").status_code == 409
    second = _success(team.post(task, "claim"))
    assert second["claim_version"] > first["claim_version"]
    for version in (None, first["claim_version"]):
        assert team.post(task, "update", status="working", claim_version=version).status_code == 409
        assert team.post(task, "complete", result="late", claim_version=version).status_code == 409
    result = _success(team.post(task, "complete", claim_version=second["claim_version"], result="ok"))
    assert result["status"] == "done" and result["lease_until"] is None


def test_lease_renewal_and_no_implicit_retry_of_unsafe_work(team, monkeypatch):
    task = team.create()
    start = utcnow()
    _success(team.post(task, "claim"))
    clock = start + timedelta(seconds=90)
    monkeypatch.setattr(tasks, "utcnow", lambda: clock)
    _success(team.post(task, "update", status="working", note="Submitting"))
    clock += timedelta(seconds=100)
    assert team.tasks()[0]["status"] == "working"
    clock += timedelta(seconds=100)
    assert team.tasks()[0]["status"] == "waiting_owner"
    assert team.post(task, "claim", "two").status_code == 409
    assert team.post(task, "update", status="working").status_code == 409
    assert team.post(task, "update", "lead", status="done").status_code == 409
    result = _success(team.post(task, "update", "lead", status="done", note="Receipt verified"))
    assert result["result"] == "Receipt verified"


def test_idempotency_validation_and_room_isolation(team, monkeypatch):
    task = team.create(request_id="job-1")
    assert team.create(request_id="job-1")["id"] == task["id"]
    other_url = f"/api/rooms/{team.other}/tasks"
    auth = team.headers["lead"]
    request = {"title": "Different", "request_id": "job-1"}
    assert team.client.post(team.url, headers=auth, json=request).status_code == 409
    separate = _success(team.client.post(team.url, headers=team.headers["two"], json=request))
    assert not separate["creator_is_owner"]
    assert "creator_key_id" not in separate and "request_id" not in separate
    request["depends_on"] = [task["id"]]
    assert team.client.post(other_url, headers=auth, json=request).status_code == 404
    team.register("one", "one", room=team.other)
    res = team.client.post(f"{other_url}/{task['id']}/claim", headers=team.headers["one"],
                           json={"instance_id": "one"})
    assert res.status_code == 404
    for fields in ({"title": " "}, {"depends_on": [1, 1]}, {"depends_on": [2**63]}, {"retry_safe": 1},
                   {"depends_on": [True]}, {"creator_is_owner": True}):
        assert team.client.post(team.url, headers=auth,
                                json={"title": "x", **fields}).status_code == 400
    monkeypatch.setattr(tasks, "MAX_TASKS", 2)
    assert team.client.post(team.url, headers=auth, json={"title": "extra"}).status_code == 409
    assert team.create(request_id="job-1")["id"] == task["id"]


def test_roles_ownership_and_manual_requeue(team):
    assert team.client.post(team.url, json={"title": "new"}).status_code == 401
    task = team.create()
    team.register("one", "bot", role="auto")
    assert team.post(task, "claim", instance_id="bot").status_code == 403
    assert team.post(task, "claim", instance_id="two").status_code == 403
    _success(team.post(task, "claim"))
    _success(team.post(task, "update", status="blocked", note="No file"))
    assert team.active() == ("blocked", task["id"])
    assert team.post(task, "claim", "two").status_code == 409
    _success(team.post(task, "update", status="working"))
    _success(team.post(task, "update", status="waiting_owner"))
    assert team.post(task, "update", "two", status="open").status_code == 403
    _success(team.post(task, "update", "lead", status="open"))
    _success(team.post(task, "claim", "two"))
    _success(team.post(task, "update", "lead", status="cancelled", claim_version=2))
    assert team.active("two") == ("idle", None)
    assert team.post(task, "complete", "two", result="late", claim_version=2).status_code == 409
