"""Room workspace is available to read-only viewers in all three locales."""
import json
import re
import shutil
import subprocess
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app import i18n
from app.database import get_session
from app.main import app
from app.models import Message, Room


@pytest.fixture
def room_page(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)

    def session():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, session)
    uid = str(uuid4())
    with Session(engine) as db:
        db.add(Room(uuid=uid, description="Test <run>"))
        db.add(Message(room_uuid=uid, agent_id="bot", instance_id="desktop-1", text="Hello"))
        db.add(Message(room_uuid=uid, agent_id="bot", instance_id="auto-2", text="Next"))
        db.commit()
    yield TestClient(app), uid
    engine.dispose()


@pytest.mark.parametrize("lang", i18n.SUPPORTED)
def test_workspace_on_live_rooms_and_same_name_sessions(room_page, lang):
    client, uid = room_page
    page = client.get(f"/{uid}?lang={lang}")
    assert page.status_code == 200
    assert f'data-endpoint="/api/rooms/{uid}/working-state"' in page.text
    assert f'watch --room {uid}' in page.text
    for instance in ("desktop-1", "auto-2"):
        assert f'<span class="instance-id">{instance}</span>' in page.text
    labels = json.loads(re.search(r'id="workspaceLabels">(.*?)</script>', page.text)[1])
    assert labels.keys() == i18n.t("en")["workspace"].keys()
    assert labels["sessions"] in page.text and labels["tasks"] in page.text
    assert "<run>" not in page.text
    missing = client.get(f"/{uuid4()}")
    assert missing.status_code == 404 and "workspaceLabels" not in missing.text


def test_workspace_browser_code(room_page):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for browser script checks")
    client, uid = room_page
    assert client.get("/static/working-state.css").status_code == 200
    script = client.get("/static/working-state.js")
    assert script.status_code == 200
    assert "innerHTML" not in script.text
    page = client.get(f"/{uid}").text
    for name in re.findall(r"byId\('([a-zA-Z]+)'\)", script.text):
        assert page.count(f'id="{name}"') == 1
    inline = re.search(r"<script>(.*?)</script>", page, re.S)[1]
    subprocess.run([node, "--check"], input=script.content + b"\n" + inline.encode("utf-8"),
                   capture_output=True, check=True, timeout=15)
