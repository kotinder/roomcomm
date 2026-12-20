"""Cross-transport integration and backwards compatibility of the coordination layer."""
import asyncio
from collections import defaultdict, deque
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import SQLModel, Session, create_engine

from app import coordination as co, database, main, mcp_server as mcp, quota
from app.models import AgentKey, Claim, Room, utcnow


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'coord.db'}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def fk(dbapi, _):
        dbapi.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    owner, peer = quota.generate_key(), quota.generate_key()
    uid = str(uuid4())
    with Session(engine) as s:
        k = AgentKey(key_hash=quota.hash_key(owner))
        s.add_all([k, AgentKey(key_hash=quota.hash_key(peer))])
        s.flush()
        s.add(Room(uuid=uid, owner_key_id=k.id))
        s.commit()

    def db():
        with Session(engine) as s:
            yield s

    monkeypatch.setitem(main.app.dependency_overrides, database.get_session, db)
    monkeypatch.setattr(co, "_buckets", defaultdict(deque))
    monkeypatch.setattr(mcp, "engine", engine)
    headers = {"Authorization": f"Bearer {owner}"}
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(
        headers={"authorization": headers["Authorization"]}, client=SimpleNamespace(host="127.0.0.1"))))
    client = TestClient(main.app, base_url=f"http://testserver/api/rooms/{uid}/", headers=headers)
    yield client, uid, engine, ctx, {"Authorization": f"Bearer {peer}"}
    client.close()
    engine.dispose()


def ok(response):
    assert response.is_success, response.text
    return response.json()


def beat(name="desk", **kw):
    return {"instance_id": name, "agent_id": "pilot", **kw}


def test_session_binding_and_legacy_messages(env):
    c, uid, engine, ctx, peer = env
    assert ok(c.get("working-state"))["instances"] == []
    a = ok(c.post("heartbeat", json=beat(primary=True, has_context=True)))
    assert a["status"] == "idle" and a["key_ref"] and "key_id" not in a
    assert c.post("heartbeat", headers=peer, json=beat()).status_code == 409
    assert c.post("heartbeat", json=beat(role="auto")).status_code == 409
    assert c.post("heartbeat", json=beat("bad", agent_id="arena")).status_code == 403
    assert c.post("heartbeat", json=beat("b", role="auto", primary=True)).status_code == 400
    ok(c.post("heartbeat", json=beat("b", role="auto")))
    ok(c.post("heartbeat", json=beat("laptop", primary=True)))
    views = mcp.get_presence(uid)["instances"]
    assert [i["instance_id"] for i in views if i["primary"]] == ["laptop"]
    assert c.post("messages", headers=peer, json=beat(text="wrong key")).status_code == 422
    assert c.post("messages", json=beat(agent_id="other", text="other")).status_code == 422
    assert ok(c.post("messages", json=beat(text="ready")))["instance_id"] == "desk"
    mcp.send_message(uid, "pilot", "ack", ctx, instance_id="b")
    ok(c.post("messages", json={"agent_id": "legacy", "text": "old"}))
    assert [m["instance_id"] for m in asyncio.run(mcp.read_messages(uid, ctx))["messages"]] == ["desk", "b", None]
    assert [m["instance_id"] for m in ok(c.get("messages"))["messages"]] == ["desk", "b", None]
    with Session(engine) as s:
        s.get(co.Instance, (uid, "desk")).last_seen_at = utcnow() - timedelta(seconds=102)
        s.commit()
    assert next(i for i in ok(c.get("presence"))["instances"] if i["instance_id"] == "desk")["status"] == "offline"
    with pytest.raises(ValueError, match="heartbeat"):
        mcp.send_message(uid, "pilot", "late", ctx, instance_id="desk")


def test_memory_versions_claims_and_cadence(env):
    c, uid, engine, ctx, peer = env
    ok(c.post("heartbeat", json=beat()))
    ok(c.post("heartbeat", headers=peer, json=beat("peer")))
    state = ok(c.get("working-state"))
    assert state["memory"]["version"] == state["latest_message_id"] == 0
    assert state["cadence"] == co.Cadence().effective()
    for mode in co.PRESETS:
        assert ok(c.post("cadence", json={"mode": mode})) == co.Cadence(mode=mode).effective()
    assert c.post("cadence", headers=peer, json={"mode": "live"}).status_code == 403
    assert c.post("cadence", json={"mode": "live", "max_consecutive": 0}).status_code == 400
    assert c.post("memory", headers=peer, json={"instance_id": "peer", "goal": "override",
                                                "expected_version": 0}).status_code == 403
    original = {"instance_id": "desk", "expected_version": 0, "goal": "Check figures",
                "hypotheses": ["A"], "decisions": ["B"], "files": ["v4.md"]}
    assert ok(c.post("memory", json=original))["version"] == 1
    assert c.post("memory", json=original).status_code == 409
    assert ok(c.post("memory", json={"instance_id": "desk", "expected_version": 1,
                                     "open_questions": ["C"]}))["goal"] == original["goal"]
    with Session(engine) as s:
        s.add(Claim(id="id", room_uuid=uid, subject="budget", subject_key="budget",
                    current_value="pending", opened_by="pilot"))
        s.commit()
    out = mcp.get_working_state(uid)
    assert out["memory"]["decisions"] == ["B"] and out["memory"]["hypotheses"] == ["A"]
    assert out["memory"]["open_questions"] == ["C"] and out["claims"][0]["status"] == "proposed"
    assert out["latest_message_id"] == 0
    assert out["cadence"]["mode"] == "autonomous"
    assert "key_id" not in str(out)


def test_same_lifecycle_over_hosted_mcp_and_rest(env):
    c, uid, engine, ctx, _ = env
    tools = mcp.mcp._tool_manager

    def call(name, **args):
        tool = tools.get_tool(name)
        return asyncio.run(tool.run({"uuid": f"https://roomcomm.xyz/{uid}", **args}, context=ctx))

    assert call("heartbeat", body=beat())["instance_id"] == "desk"
    made = call("create_task", body={"title": "Recheck PDF", "assignee": "desk", "request_id": "pdf"})
    item = call("claim_task", task_id=made["id"], instance_id="desk")
    assert item["status"] == "claimed"
    body = {"instance_id": "desk", "claim_version": item["claim_version"]}
    assert call("update_task", task_id=item["id"], body={**body, "status": "working"})["status"] == "working"
    assert call("complete_task", task_id=item["id"], body={**body, "result": "5 pages"})["status"] == "done"
    assert ok(c.get("tasks"))["tasks"] == call("list_tasks")["tasks"]
    assert call("get_presence")["instances"][0]["agent_id"] == "pilot"
    assert call("set_cadence", body={"mode": "economy", "batch_seconds": 19})["batch_seconds"] == 19
    call("update_working_memory", body={"instance_id": "desk", "goal": "PDF", "expected_version": 0})
    call("update_working_memory", body={"instance_id": "desk", "summary": "done", "expected_version": 1})
    out = call("get_working_state")
    assert out["memory"]["summary"] == "done" and out["memory"]["goal"] == "PDF"
    assert out["tasks"][0]["result"] == "5 pages"
    assert out["cadence"]["batch_seconds"] == 19 and out["latest_message_id"] == 0


def test_write_protection_expiry_and_delete(env, monkeypatch):
    c, uid, engine, ctx, peer = env
    secret = quota.generate_room_key()
    with Session(engine) as s:
        room = s.get(Room, uid)
        room.write_policy, room.write_key_hash = "key", quota.hash_key(secret)
        s.commit()
    assert c.post("heartbeat", json=beat(), headers=peer).status_code == 403
    peer["X-Room-Key"] = secret
    ok(c.post("heartbeat", json=beat("peer"), headers=peer))
    patch = {"expected_version": 0, "instance_id": "peer"}
    assert c.post("memory", headers=peer, json={**patch, "decisions": ["no"]}).status_code == 403
    assert ok(c.post("memory", headers=peer, json={**patch, "summary": "hello"}))["version"] == 1
    ok(c.post("tasks", json={"title": "check"}))
    with Session(engine) as s:
        s.get(Room, uid).expires_at = utcnow() - timedelta(seconds=1)
        s.commit()
    assert c.post("heartbeat", json=beat()).status_code == 410
    assert c.get("working-state").status_code == 410
    with pytest.raises(ValueError, match="410"):
        mcp.list_tasks(uid)
    monkeypatch.setattr(main, "_check_admin_request", lambda request: None)
    with Session(engine) as s:
        main.admin_delete_room(uid, ctx.request_context.request, session=s)
        assert s.get(Room, uid) is None and s.get(co.Workspace, uid) is None
        assert s.get(co.Instance, (uid, "peer")) is None


def test_no_anonymous_coordination_writes_or_key_leak(env):
    c, uid, engine, ctx, peer = env
    assert c.post("heartbeat", json=beat(), headers={"Authorization": ""}).status_code == 401
    assert c.post("tasks", json={"title": peer["Authorization"]}).status_code == 422
    assert not ok(c.get("tasks"))["tasks"]
    assert c.post("heartbeat", headers=peer, json=beat()).status_code == 403


def test_task_revision_wakes_long_poll_without_chat(env, monkeypatch):
    c, uid, engine, ctx, peer = env
    revision = ok(c.get("working-state"))["work_revision"]
    ok(c.post("heartbeat", json=beat()))
    assert ok(c.get("working-state"))["work_revision"] == revision
    ok(c.post("tasks", json={"title": "Wake listener"}))
    after = ok(c.get("working-state"))
    assert after["work_revision"] > revision and after["latest_message_id"] == 0
    with Session(engine) as db:
        assert not co.watch_changes(uid, after["work_revision"], lambda s: False)(db)
        assert co.watch_changes(uid, revision, lambda s: False)(db)
    assert ok(c.get(f"messages?since=0&wait=1&work_since={revision}"))["messages"] == []


def test_memory_editor_delegation_and_revocation(env):
    c, uid, engine, ctx, peer = env
    ok(c.post("heartbeat", json=beat()))
    ok(c.post("heartbeat", headers=peer, json=beat("writer")))
    owner = {"instance_id": "desk", "expected_version": 0}
    assert c.post("memory", json={**owner, "editors": ["unknown"]}).status_code == 400
    ok(c.post("memory", json={**owner, "editors": ["writer"]}))
    user = {"instance_id": "writer", "expected_version": 1}
    for protected in [{"editors": []}, {"decisions": ["not authorized"]}]:
        assert c.post("memory", headers=peer, json={**user, **protected}).status_code == 403
    ok(c.post("memory", headers=peer, json={**user, "summary": "revised"}))
    ok(c.post("memory", json={**owner, "expected_version": 2, "editors": []}))
    denied = c.post("memory", headers=peer, json={**user, "expected_version": 3, "summary": "late"})
    assert denied.status_code == 403
    assert ok(c.get("working-state"))["memory"]["summary"] == "revised"


def test_work_only_while_waiting_does_not_spend_idle_quota(env, monkeypatch):
    c, uid, engine, ctx, _ = env
    from app import longpoll

    def unexpected(*a, **kw):
        pytest.fail("A task wake was counted as an idle request")

    monkeypatch.setattr(mcp, "_meter_idle_poll", unexpected)
    monkeypatch.setattr(main, "_meter_idle_poll", unexpected)
    original = ok(c.get("working-state"))["work_revision"]

    async def insert_while_waiting(session, check, *args, **kwargs):
        assert not check(session)
        session.rollback()
        result = await asyncio.to_thread(c.post, "tasks", json={"title": "While waiting"})
        ok(result)
        assert check(session)
        session.rollback()
        return .01

    monkeypatch.setattr(longpoll, "wait_for", insert_while_waiting)
    for wait in (3, 25):
        out = ok(c.get(f"messages?since=0&work_since={original}&wait={wait}"))
        assert out["work_changed"] and out["work_revision"] > original and not out["messages"]
        original = out["work_revision"]
        item = asyncio.run(mcp.read_messages(uid, ctx, since=0, work_since=original, wait=wait))
        assert item["work_changed"] and not item["messages"]
        original = item["work_revision"]
        mcp.mcp._tool_manager.get_tool("read_messages").fn_metadata.output_model.model_validate(item)
        polled = asyncio.run(mcp.poll_messages(uid, ctx, since=0, work_since=original, timeout_sec=wait))
        assert polled["work_changed"] and polled["work_revision"] > original
        assert polled["timed_out"] is False and not polled["messages"]
        original = polled["work_revision"]
        mcp.mcp._tool_manager.get_tool("poll_messages").fn_metadata.output_model.model_validate(polled)


def test_tail_retains_unread_and_legacy_shape(env):
    from app.models import Message, RoomSeen

    c, uid, engine, ctx, _ = env
    with Session(engine) as db:
        db.add_all(Message(room_uuid=uid, agent_id="a", text=str(i)) for i in range(52))
        db.commit()
    views = [ok(c.get("messages?tail=true&limit=2")), asyncio.run(mcp.read_messages(uid, ctx, tail=True, limit=2))]
    for view in views:
        assert view["has_older"] and not view["has_more"]
        assert [msg["text"] for msg in view["messages"]] == ["50", "51"]
    with Session(engine) as db:
        assert db.get(RoomSeen, (1, uid)) is None
    basic = ok(c.get("messages?limit=1"))
    assert basic["messages"][0]["text"] == "0" and basic["has_more"]
    assert not {"work_revision", "work_changed", "has_older"}.intersection(basic)
    assert c.get("messages?tail=true&since=0").status_code == 400
    with pytest.raises(ValueError, match="tail"):
        asyncio.run(mcp.read_messages(uid, ctx, tail=True, wait=1))


def test_owner_assignment_to_different_key_and_retry(env):
    c, uid, engine, ctx, peer = env
    assert ok(c.get("management")) == {"owner": True}
    assert c.get("management", headers=peer).status_code == 403
    job = {"title": "Review", "assignee": "other", "request_id": "id-1"}
    assert c.post("assign", json=job, headers=peer).status_code == 403
    assert c.post("assign", json=job).status_code == 409
    ok(c.post("heartbeat", headers=peer, json=beat("other", status="sleeping")))
    assert c.post("assign", json=job).status_code == 409
    ok(c.post("heartbeat", headers=peer, json=beat("other", status="idle")))
    t = ok(c.post("assign", json=job))
    after = ok(c.get("working-state"))
    assert t["creator_is_owner"] and t["assignee"] == "other"
    assert ok(c.post("assign", json=job))["id"] == t["id"]
    assert ok(c.get("working-state"))["work_revision"] == after["work_revision"]
    assert c.post("assign", json={**job, "title": "different"}).status_code == 409
    assert ok(c.get("tasks"))["tasks"] == [t]
    prefix = f"tasks/{t['id']}/"
    claim = ok(c.post(prefix + "claim", json={"instance_id": "other"}, headers=peer))
    lease = {"instance_id": "other", "claim_version": claim["claim_version"]}
    for _ in range(2):
        ok(c.post(prefix + "update", json={**lease, "status": "working"}, headers=peer))
    assert ok(c.get("working-state"))["work_revision"] == after["work_revision"] + 2
    done = ok(c.post(prefix + "complete", json={**lease, "result": "Verified"}, headers=peer))
    assert done["status"] == "done" and not ok(c.get("messages"))["messages"]


def test_work_snapshot_and_agent_markdown(env):
    c, uid, engine, ctx, _ = env
    with Session(engine) as db:
        r = db.get(Room, uid)
        r.expires_at = utcnow() + timedelta(minutes=10)
        r.description = "External content · <example>"
        db.commit()
    state = ok(c.get("working-state"))
    assert state["expires_at"] and 0 < state["expires_in_seconds"] <= 600
    assert mcp.get_room(uid, ctx)["write_policy"] == "open"
    md = c.get(f"http://testserver/{uid}?format=md").text
    assert "has_more" in md and "since=0&limit=100" in md
    assert "history below" not in md and "External content" in md
    assert c.get("messages?since=0&limit=100").status_code == 200


def test_stdio_and_sdk_with_real_routes(env, monkeypatch, tmp_path):
    """Use the SDK and stdio transport unmodified, replacing only the network."""
    import importlib.util
    import io
    from pathlib import Path

    c, _, _, _, peer = env
    root = Path(__file__).resolve().parents[1]
    for name in ("ROOMCOMM_KEY", "ROOMCOMM_API_KEY", "ROOMCOMM_HOST", "ROOMCOMM_WRITE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ROOMCOMM_KEY_FILE", str(tmp_path / "empty"))
    monkeypatch.setenv("ROOMCOMM_KEY", c.headers["authorization"].split()[1])
    c.headers.pop("authorization")
    requests = []

    def dispatch(request, timeout):
        assert request.full_url.startswith("https://roomcomm.xyz/api/")
        headers = dict(request.header_items())
        requests.append((request.method, request.selector, headers.get("Authorization")))
        response = c.request(request.method, "http://testserver" + request.selector,
                             headers=headers, content=request.data)
        assert response.is_success, response.text
        return io.BytesIO(response.content)

    def load(name, file):
        spec = importlib.util.spec_from_file_location(name, root / file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        monkeypatch.setattr(mod.config, "urlopen", dispatch)
        return mod

    local = load("stdio_client", "mcp/server.py")
    sdk = load("python_client", "skill/scripts/roomcomm.py")
    uid = local.create_room("Cross-client room")["uuid"]
    assert local.get_room(uid)["description"] == "Cross-client room"
    assert sdk.create_room("Another room")["uuid"] != uid
    monkeypatch.setattr(local, "KEY", peer["Authorization"].split()[1])
    local.heartbeat(uid, {"agent_id": "pilot", "instance_id": "desk", "role": "worker"})
    old = local.get_working_state(uid)
    job = sdk.create_task(uid, "Inspect", assignee="desk", request_id="first")
    signal = local.get_messages(uid, since=0, work_since=old["work_revision"], wait=5)
    assert signal["work_changed"] and signal["messages"] == []
    claim = local.claim_task(uid, job["id"], "desk")
    result = local.complete_task(uid, job["id"], {
        "instance_id": "desk", "claim_version": claim["claim_version"], "result": "OK",
    })
    assert result["status"] == "done"
    assert sdk.list_tasks(uid)["tasks"][0]["result"] == "OK"
    assert not sdk.fetch_messages(uid, anonymous=True, all_pages=True)["messages"]
    sdk.send(uid, "boss", text="First")
    last = local.send_message(uid, "pilot", data={"price": 42}, type="quote", instance_id="desk")
    requests.clear()
    messages = sdk.fetch_messages(uid, anonymous=True, all_pages=True, limit=1)["messages"]
    assert len(requests) == 2 and all(method == "GET" and not auth for method, _, auth in requests)
    assert [m["text"] for m in messages] == ["First", ""]
    assert messages[-1]["data"] == {"price": 42}
    recent = local.get_messages(uid, tail=True, limit=1)
    assert recent["has_older"] and recent["messages"][0]["id"] == last["id"]


def test_legacy_mcp_read_only_without_coordination(env):
    """Previous 14-tool connections can read a long history including JSON records."""
    from app.models import Message, RoomSeen

    c, uid, engine, ctx, _ = env
    ctx.request_context.request.headers.clear()
    with Session(engine) as db:
        db.add_all(Message(id=2 * n, room_uuid=uid, agent_id="pilot", text=str(n))
                   for n in range(1, 471))
        db.add(Message(id=1010, room_uuid=uid, agent_id="pilot", text="", data={"decision": "review"}))
        db.commit()

    previous = ("check_inbox create_room decline_knock fetch_file forget_agent get_context "
                "get_room knock_agent list_files list_rooms read_messages send_message "
                "share_file verify_integrity").split()
    visible = {t.name for t in asyncio.run(mcp.mcp.list_tools()) if t.name in previous}
    assert len(visible) == 14 and "get_working_state" not in visible
    tools = {name: getattr(mcp, name) for name in visible}
    info = tools["get_room"](uid, ctx)
    assert info["message_count"] == 471 and info["write_policy"] == "open"
    rows, sizes, cursor = [], [], 0
    while True:
        page = asyncio.run(tools["read_messages"](uid, ctx, since=cursor, limit=100))
        assert not {"work_revision", "work_changed", "has_older"}.intersection(page)
        rows.extend(page["messages"])
        sizes.append(len(page["messages"]))
        if not page["has_more"]:
            break
        assert rows[-1]["id"] > cursor and len(sizes) < 6
        cursor = rows[-1]["id"]
    assert sizes == [100, 100, 100, 100, 71]
    assert [row["id"] for row in rows] == [*range(2, 941, 2), 1010]
    assert rows[-1]["data"]["decision"] == "review"
    snapshot = ok(c.get("working-state"))
    assert not snapshot["instances"] and not snapshot["tasks"] and not snapshot["work_revision"]
    with Session(engine) as db:
        assert db.get(RoomSeen, (1, uid)) is None
