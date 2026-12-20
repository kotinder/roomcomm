from datetime import timedelta
import sqlite3
from uuid import uuid4

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app import authorship, coordination  # noqa: F401
from app.models import Message, Room, utcnow
from scripts.announce_update import publish


def test_system_event_reaches_exactly_the_live_audience_once(tmp_path):
    path = tmp_path / "notice.db"
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine)
    now = utcnow()
    live, recently_pinned, old, expired, empty = [str(uuid4()) for _ in range(5)]
    with Session(engine) as db:
        db.add_all([Room(uuid=live, expires_at=now + timedelta(hours=1),
                         write_policy="pair", messages_count=1000),
                    Room(uuid=recently_pinned), Room(uuid=old), Room(uuid=empty),
                    Room(uuid=expired, expires_at=now - timedelta(hours=1))])
        db.flush()
        for uid, hours in [(recently_pinned, 71), (old, 73), (expired, 3)]:
            db.add(Message(room_uuid=uid, agent_id="a", text="test", timestamp=now-timedelta(hours=hours)))
        db.commit()
    with sqlite3.connect(path) as conn:
        counts = conn.execute("SELECT uuid, messages_count, expires_at FROM rooms ORDER BY uuid").fetchall()
    plan = publish(path, now)
    assert plan["eligible"] == 2 and plan["indefinite"] == 1 and not plan["sent"]
    with pytest.raises(ValueError):
        publish(path, now + timedelta(hours=2), plan["digest"])
    assert publish(path, now, plan["digest"])["sent"] == 2
    assert publish(path, now)["missing"] == 0
    assert publish(path, now + timedelta(hours=3))["eligible"] == 0
    with Session(engine) as db:
        notices = db.exec(select(Message).where(Message.system_event == authorship.UPDATE_ID)).all()
        assert {m.room_uuid for m in notices} == {live, recently_pinned}
        assert all(authorship.auth_level(m) == "system" and m.text == authorship.UPDATE_TEXT for m in notices)
        assert not db.get(Room, old).expires_at
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT uuid, messages_count, expires_at FROM rooms ORDER BY uuid").fetchall() == counts
    assert authorship.protected_denied_reason("Roomcomm.SYSTEM", None, ())
    assert authorship.auth_level(Message(type="roomcomm.instructions", agent_id="Roomcomm.System")) == "anon"
    engine.dispose()
