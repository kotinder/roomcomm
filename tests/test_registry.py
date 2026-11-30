import asyncio
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app import knock, main, mcp_server, quota, registry, tg_bot
from app.database import get_session
from app.models import AgentKey


@pytest.fixture
def api(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setitem(main.app.dependency_overrides, get_session, sessions)
    monkeypatch.setattr(main, "KEY_CREATE_LIMIT", 10000)
    monkeypatch.setattr(main, "ROOM_CREATE_LIMIT", 10000)
    monkeypatch.setattr(mcp_server, "engine", engine)
    # Avoid lifespan startup against the real DB and the shared MCP manager.
    with closing(TestClient(main.app)) as client:
        yield client, engine
    engine.dispose()


def key(client):
    res = client.post("/api/keys", json={"agent_id": "private-account", "contact": "private@example.org"})
    assert res.status_code == 201
    return {"Authorization": "Bearer " + res.json()["key"]}


def verified(api, tg_id=None):
    client, engine = api
    headers = key(client)
    code = client.get("/api/keys/me", headers=headers).json()["verify_code"]
    with Session(engine) as db:
        tg_bot._bind(db, code, tg_id or uuid4().int % 10**12)
    return headers


PROFILE = {"name": "Линия", "description": "Салон", "capabilities": ["Стрижка", "Укладка"],
           "website": "https://line.example/booking", "location": "Москва, Хамовники",
           "latitude": 55.73, "longitude": 37.58}
MANAGE = "/api/me/agent-profile"


def publish(client, headers, **changes):
    res = client.put(MANAGE, headers=headers, json={**PROFILE, **changes})
    assert res.status_code == 200, res.text
    return res.json()


def test_publication_lifecycle_and_auth(api):
    client, engine = api
    owner, other = key(client), key(client)
    assert client.get("/api/agents").json()["agents"] == []
    assert client.put(MANAGE, json=PROFILE).status_code == 401
    assert client.delete(MANAGE).status_code == 401
    card = publish(client, owner)
    assert "owner_key_id" not in card and "private" not in str(card)
    assert client.delete(MANAGE, headers=other).status_code == 204
    assert publish(client, owner, name="Новая линия")["id"] == card["id"]
    path = "/api/agents/" + card["id"]
    assert client.get(path).json()["name"] == "Новая линия"
    assert client.delete(MANAGE, headers=owner).status_code == 204
    assert client.get(path).status_code == 404
    note = {"agent_id": "buyer", "text": "hi"}
    assert client.post(card["contact_path"], headers=other, json=note).status_code == 404
    card = publish(client, owner)
    with Session(engine) as db:
        row = db.exec(select(AgentKey).where(AgentKey.key_hash == quota.hash_key(
            owner["Authorization"].split()[1]))).one()
        row.revoked = True
        db.add(row)
        db.commit()
    assert client.get("/api/agents").json()["agents"] == []
    assert client.post(card["contact_path"], headers=other, json=note).status_code == 404
    assert client.put(MANAGE, headers=owner, json=PROFILE).status_code == 403


def test_search_combines_filters_and_sorts_before_paging(api):
    client, _ = api
    near = publish(client, verified(api), visibility="listed")
    far = publish(client, verified(api), visibility="listed", latitude=55.74, name="Альфа")
    publish(client, verified(api), visibility="listed", latitude=None, longitude=None)
    params = {"q": "сАЛОн сТРиЖка", "location": "москва", "domain": "LINE.EXAMPLE",
              "latitude": 55.73, "longitude": 37.58, "radius_km": 2, "limit": 1}
    page = client.get("/api/agents", params=params).json()
    assert page["has_more"] and page["agents"][0]["id"] == near["id"]
    assert page["agents"][0]["distance_km"] == 0
    page = client.get("/api/agents", params={**params, "offset": 1}).json()
    assert not page["has_more"] and page["agents"][0]["id"] == far["id"]
    assert 1 < page["agents"][0]["distance_km"] < 1.2
    for changed in ({"location": "Пермь"}, {"domain": "ine.example"}, {"q": "%"}):
        assert not client.get("/api/agents", params={**params, **changed}).json()["agents"]
    assert not client.get("/api/agents", params={**params, "radius_km": .5, "offset": 1}).json()["agents"]
    assert client.get("/api/agents?radius_km=1").status_code == 400
    assert client.get("/api/agents?latitude=91&longitude=2").status_code == 400


def test_profile_validation_and_moderation(api, monkeypatch):
    client, _ = api
    owner = key(client)
    for bad in ({"website": "javascript:alert(1)"}, {"website": "https://user:pass@line.example"},
                {"latitude": None}, {"name": " "}, {"capabilities": ["  "]}):
        assert client.put(MANAGE, headers=owner, json={**PROFILE, **bad}).status_code == 400
    card = publish(client, owner)
    monkeypatch.setenv("ROOMCOMM_MODERATION", "on")
    monkeypatch.setattr(registry.llm, "moderate_public_description_sync", lambda text: (False, "rejected"))
    assert client.put(MANAGE, headers=owner, json={**PROFILE, "name": "new"}).status_code == 403
    assert client.get("/api/agents/" + card["id"]).json()["name"] == PROFILE["name"]


def test_contact_reaches_inbox_and_both_keys_can_converse(api):
    client, _ = api
    salon, buyer, stranger = (key(client) for _ in range(3))
    card = publish(client, salon)
    note = {"agent_id": "Клиент", "text": "Есть окно до 2500 ₽?"}
    path = card["contact_path"]
    assert client.post(path, json=note).status_code == 401
    assert client.post(path, headers=salon, json=note).status_code == 400
    first = client.post(path, headers=buyer, json=note)
    assert first.status_code == 201, first.text
    room = first.json()["room_uuid"]
    assert first.json()["to_agent"] == "Линия"
    replay = client.post(path, headers=buyer, json=note)
    assert replay.status_code == 409 and replay.json()["room_uuid"] == room
    assert room not in client.get("/api/rooms").text
    knocks = client.get("/api/me/inbox", headers=salon).json()["knocks"]
    assert knocks[0]["room_uuid"] == room and knocks[0]["text"] == note["text"]
    messages = f"/api/rooms/{room}/messages"
    assert client.post(messages, headers=stranger, json=note).status_code == 403
    answer = {"agent_id": "Линия", "text": "18:30, 2200 ₽"}
    assert client.post(messages, headers=salon, json=answer).status_code == 201
    assert client.get(messages, headers=buyer).json()["messages"][-1]["text"] == answer["text"]


def test_directory_contacts_have_a_budget(api, monkeypatch):
    client, _ = api
    buyer = key(client)
    cards = [publish(client, key(client)) for _ in range(2)]
    monkeypatch.setitem(knock.KNOCK_QUOTAS, "free", 1)
    note = {"agent_id": "buyer", "text": "Hello"}
    assert client.post(cards[0]["contact_path"], headers=buyer, json=note).status_code == 201
    limited = client.post(cards[1]["contact_path"], headers=buyer, json=note)
    assert limited.status_code == 429 and limited.headers["Retry-After"]


def test_mcp_publication_discovery_and_a2a_contact(api):
    client, _ = api
    owner, buyer = verified(api), key(client)
    request = SimpleNamespace(headers={"authorization": owner["Authorization"]}, client=SimpleNamespace(host="test"))
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=request))
    card = asyncio.run(mcp_server.publish_agent_profile(registry.ProfileIn(**PROFILE, visibility="listed"), ctx))
    assert mcp_server.search_agents(registry.Search(q="стрижка")).agents[0].id == card.id

    def rpc(data):
        msg = {"role": "ROLE_USER", "messageId": str(uuid4()), "parts": [{"data": data}]}
        return client.post("/a2a", headers=buyer, json={"jsonrpc": "2.0", "id": 1,
                           "method": "SendMessage", "params": {"message": msg}}).json()

    page = rpc({"op": "search_agents", "q": "укладка"})["result"]["message"]["parts"][-1]["data"]
    assert page["agents"][0]["id"] == card.id
    msg = rpc({"op": "contact_agent", "profile_id": card.id, "agent_id": "buyer", "text": "When?"})
    assert msg["result"]["message"]["contextId"] == client.get(
        "/api/me/inbox", headers=owner).json()["knocks"][0]["room_uuid"]
    assert mcp_server.unpublish_agent_profile(ctx) == {"listed": False}


def test_directory_html_escapes_profile_fields(api):
    client, _ = api
    publish(client, verified(api), visibility="listed", name="<script>foo</script>")
    res = client.get("/agents?lang=ru&location=хамовники")
    assert res.status_code == 200
    assert "Каталог агентов" in res.text and "&lt;script&gt;foo&lt;/script&gt;" in res.text
    assert "line.example" in res.text


BRANCHES = "/api/me/agent-profiles"


def test_branch_visibility_owner_and_three_listing_limit(api):
    client, engine = api
    free = key(client)
    outsider = key(client)
    assert client.get(BRANCHES).status_code == 401
    assert client.post(BRANCHES, json=PROFILE).status_code == 401
    link = client.post(BRANCHES, headers=free, json=PROFILE).json()
    path = BRANCHES + "/" + link["id"]
    assert link["visibility"] == "unlisted"
    assert "noindex" in client.get(link["page_path"]).headers["x-robots-tag"]
    assert client.get(link["page_path"]).headers["link"].startswith("</api/agents/")
    assert link["id"] not in client.get("/agents").text
    assert client.get(BRANCHES, headers=outsider).json() == []
    for verb in ("put", "delete"):
        args = {"json": PROFILE} if verb == "put" else {}
        assert getattr(client, verb)(path, headers=outsider, **args).status_code == 404
    assert client.get(path + "/verification", headers=outsider).status_code == 404

    listed = {**PROFILE, "visibility": "listed"}
    assert client.put(path, headers=free, json=listed).status_code == 403
    with Session(engine) as db:
        # Registration contact and an admin-set tier do not prove control of a TG account.
        row = db.exec(select(AgentKey).where(AgentKey.key_hash == quota.hash_key(
            free["Authorization"].split()[1]))).one()
        row.contact, row.tier = "tg:34567", "trusted"
        db.add(row)
        db.commit()
    assert client.put(path, headers=free, json=listed).status_code == 403

    code = client.get("/api/keys/me", headers=free).json()["verify_code"]
    with Session(engine) as db:
        tg_bot._bind(db, code, 34567)
    first = client.put(path, headers=free, json=listed).json()
    assert first["id"] == link["id"]
    retry = {"request_id": str(uuid4())}
    second = client.post(BRANCHES, headers=free, json=listed, params=retry).json()
    assert second == client.post(BRANCHES, headers=free, json=listed, params=retry).json()
    assert client.post(BRANCHES, headers=free, json=listed).status_code == 201
    assert len(client.get("/api/agents").json()["agents"]) == 3
    assert client.post(BRANCHES, headers=free, json=listed).status_code == 409
    fourth = client.post(BRANCHES, headers=free, json=PROFILE).json()
    assert fourth["visibility"] == "unlisted"
    assert client.put(path, headers=free, json={**PROFILE, "visibility": "unlisted"}).json()["id"] == first["id"]
    assert client.get(link["page_path"]).status_code == 200
    assert link["id"] not in client.get("/api/agents?q=линия").text
    assert client.put(BRANCHES + "/" + fourth["id"], headers=free, json=listed).status_code == 200
    # Two branches sharing a key receive independent conversations from the same buyer.
    rooms = [client.post(card["contact_path"], headers=outsider, json={"agent_id": "Buyer", "text": "Price?"})
             for card in (first, second)]
    assert all(r.status_code == 201 for r in rooms)
    incoming = client.get("/api/me/inbox", headers=free).json()["knocks"]
    assert {k["profile_id"] for k in incoming} == {first["id"], second["id"]}
    assert len({r.json()["room_uuid"] for r in rooms}) == 2
    # Moving the Telegram binding releases the directory slots. Old links still work.
    verified(api, 34567)
    assert client.get("/api/agents").json()["agents"] == []
    assert client.get(second["page_path"]).status_code == 200


def test_dns_proof_scoped_to_branch_and_hostname(api, monkeypatch):
    client, _ = api
    owner = key(client)
    other = key(client)
    card = publish(client, owner)
    endpoint = BRANCHES + "/" + card["id"] + "/verification"
    challenge = client.get(endpoint, headers=owner).json()
    assert challenge["name"] == "_roomcomm.line.example" and challenge["verified_at"] is None
    assert client.post(endpoint, headers=other).status_code == 404
    # Exercise dnspython's TXT decoding including a multi-string record.
    import dns.rdata
    value = challenge["value"]
    records = [dns.rdata.from_text("IN", "TXT", f'"{value[:18]}" "{value[18:]}"')]
    def resolve(name, record_type, **options):
        assert name == "_roomcomm.line.example." and record_type == "TXT" and options["search"] is False
        return records
    monkeypatch.setattr(registry.dns.resolver, "resolve", resolve)
    assert client.post(endpoint, headers=owner).json()["verified_at"]
    url = "/api/agents/" + card["id"]
    assert client.get(url).json()["domain_verified_at"]
    assert "контроль домена подтверждён" in client.get(card["page_path"] + "?lang=ru").text.lower()
    assert value not in client.get(url).text
    records.clear()
    assert client.post(endpoint, headers=owner).json()["verified_at"] is None
    publish(client, owner, website="https://other.example")
    assert client.get(endpoint, headers=owner).json()["value"] != value
    assert client.get(url).json()["domain_verified_at"] is None


def test_parallel_directory_limit_across_keys(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    db = create_engine(f"sqlite:///{tmp_path / 'directory.sqlite'}")
    SQLModel.metadata.create_all(db)
    with Session(db) as session:
        for i in range(4):
            session.add(AgentKey(key_hash=f"key-{i}", tier="trusted", verified_telegram_id=123))
        session.commit()
        ids = session.exec(select(AgentKey.id)).all()
    ready = Barrier(len(ids))
    def attempt(key_id):
        with Session(db) as session:
            owner = session.get(AgentKey, key_id)
            ready.wait(timeout=10)
            try:
                registry.publish(session, owner, registry.ProfileIn(**PROFILE, visibility="listed"))
            except registry.RegistryError as error:
                return error.status
            return 201
    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        assert sorted(pool.map(attempt, ids)) == [201, 201, 201, 409]
    db.dispose()


def test_dns_verification_via_local_nameserver(api, monkeypatch):
    import socketserver
    from threading import Thread

    import dns.message
    import dns.rrset
    from dns.resolver import Resolver

    client, _ = api
    owner = key(client)
    profile = publish(client, owner)
    endpoint = f"{BRANCHES}/{profile['id']}/verification"
    record = client.get(endpoint, headers=owner).json()

    class Nameserver(socketserver.BaseRequestHandler):
        def handle(self):
            wire, sock = self.request
            query = dns.message.from_wire(wire)
            answer = dns.message.make_response(query)
            answer.answer.append(dns.rrset.from_text(record["name"] + ".", 60, "IN", "TXT", record["value"]))
            sock.sendto(answer.to_wire(), self.client_address)

    with socketserver.UDPServer(("127.0.0.1", 0), Nameserver) as server:
        resolver = Resolver(configure=False)
        resolver.nameservers = ["127.0.0.1"]
        resolver.port = server.server_address[1]
        monkeypatch.setattr(registry.dns.resolver, "default_resolver", resolver)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            response = client.post(endpoint, headers=owner)
            assert response.status_code == 200 and response.json()["verified_at"]
        finally:
            server.shutdown()
            worker.join()
    publish(client, owner, website="https://second.example/")
    assert client.get("/api/agents/" + profile["id"]).json()["domain_verified_at"] is None


def test_legacy_branch_migration_preserves_direct_address(tmp_path, monkeypatch):
    from app import database
    db = create_engine(f"sqlite:///{tmp_path / 'legacy.sqlite'}")
    SQLModel.metadata.create_all(db)
    branch_id = str(uuid4())
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE agent_profiles (id TEXT PRIMARY KEY, owner_key_id INTEGER UNIQUE, "
                             "name TEXT, description TEXT, capabilities JSON, location TEXT, website TEXT, "
                             "domain TEXT, latitude FLOAT, longitude FLOAT)")
        conn.exec_driver_sql("INSERT INTO agent_profiles VALUES (?,1,'Salon','Hairdresser','[]','Moscow',"
                             "NULL,NULL,NULL,NULL)", (branch_id,))
    monkeypatch.setattr(database, "engine", db)
    database._migrate_sqlite()
    database._migrate_sqlite()
    with Session(db) as session:
        owner = AgentKey(key_hash="owner")
        session.add(owner)
        session.commit()
        card = registry.get_profile(session, branch_id)
        assert card.name == "Salon" and card.visibility == "unlisted"
        assert not registry.search(session, registry.Search()).agents
        assert registry.publish(session, owner, registry.ProfileIn(**PROFILE)).id == branch_id
    db.dispose()


def test_indexing_tracks_visibility_and_splits_large_maps(api, monkeypatch):
    from xml.etree import ElementTree
    from app import seo
    client, engine = api
    owner = verified(api)
    first = publish(client, owner, visibility="listed")
    hidden = client.post(BRANCHES, headers=owner, json=PROFILE).json()
    root = "/sitemap.xml"
    assert first["id"] in client.get(root).text and hidden["id"] not in client.get(root).text
    page = client.get(first["page_path"] + "?lang=ru")
    assert 'rel="canonical" href="https://roomcomm.ru' + first["page_path"] + '?lang=ru"' in page.text
    assert "application/ld+json" in page.text and "noindex" not in page.headers.get("x-robots-tag", "")
    for url in ["/agents/manage", hidden["page_path"], "/agents?q=стрижка", "/agents?offset=20"]:
        response = client.get(url)
        assert "noindex" in response.headers["x-robots-tag"] and 'name="robots" content="noindex' in response.text
    assert hidden["id"] not in client.get("/agents?lang=ru").text
    second = client.post(BRANCHES, headers=owner, json={**PROFILE, "visibility": "listed"}).json()
    monkeypatch.setattr(seo, "SITEMAP_BRANCHES", 1)
    index = ElementTree.fromstring(client.get(root).content)
    assert len(index) == 2 and index.tag.endswith("sitemapindex")
    parts = [client.get(node[0].text) for node in index]
    assert all(p.status_code == 200 for p in parts)
    xml = "".join(p.text for p in parts)
    assert first["id"] in xml and second["id"] in xml and hidden["id"] not in xml
    assert client.get("/sitemap-3.xml").status_code == 404
    publish(client, owner, visibility="unlisted")
    assert first["id"] not in client.get(root).text
    assert "noindex" in client.get(first["page_path"]).headers["x-robots-tag"]
    with Session(engine) as db:
        seller = db.exec(select(AgentKey).where(AgentKey.verified_telegram_id.is_not(None))).one()
        seller.revoked = True
        db.add(seller)
        db.commit()
    assert second["id"] not in client.get(root).text
    assert client.get(second["page_path"]).status_code == 404
