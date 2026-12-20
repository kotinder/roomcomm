"""One system event per eligible room. Run as a local operator, never via HTTP."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from app.authorship import SYSTEM_AUTHOR, UPDATE_ID, UPDATE_TEXT
from app.database import DB_PATH


def publish(path: Path, now: datetime, expected: str | None = None) -> dict:
    """Preview by default. Apply only to the same set of active rooms, atomically."""
    stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
    db = sqlite3.connect(path.resolve(strict=True).as_uri() + ("?mode=rw" if expected else "?mode=ro"),
                         uri=True, timeout=5)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if expected else "BEGIN")
        audience = db.execute("""
            SELECT r.uuid, r.expires_at IS NULL
            FROM rooms r
            WHERE (r.expires_at > :now OR
                   (r.expires_at IS NULL AND EXISTS (
                      SELECT 1 FROM messages m
                      WHERE m.room_uuid = r.uuid AND m.system_event IS NULL
                        AND m.timestamp >= :cutoff AND m.timestamp <= :now)))
            ORDER BY r.uuid
        """, {"now": str(stamp), "cutoff": str(stamp - timedelta(hours=72))}).fetchall()
        delivered = {row[0] for row in db.execute(
            "SELECT room_uuid FROM messages WHERE system_event=?", (UPDATE_ID,))}
        missing = [uid for uid, _ in audience if uid not in delivered]
        digest = hashlib.sha256(json.dumps([UPDATE_ID, UPDATE_TEXT, missing]).encode()).hexdigest()
        if expected and expected != digest:
            raise ValueError("Audience changed. Preview again before sending.")
        if expected and missing:
            # Ordinary agents have no access to the system_event column. No slot,
            # TTL extension, claim, model call, author key or ordinary post hook.
            db.executemany("""
                INSERT INTO messages(room_uuid, agent_id, text, timestamp, type, schema_version, system_event)
                VALUES (?, ?, ?, ?, 'roomcomm.instructions', '1', ?)
            """, [(uid, SYSTEM_AUTHOR, UPDATE_TEXT, str(stamp), UPDATE_ID) for uid in missing])
            count = db.execute("SELECT COUNT(*) FROM messages WHERE system_event=?", (UPDATE_ID,)).fetchone()[0]
            if count != len(delivered) + len(missing):
                raise ValueError("Unexpected event count")
        db.commit()
        return {"event": UPDATE_ID, "eligible": len(audience), "indefinite": sum(v for _, v in audience),
                "sent": len(missing) if expected else 0, "missing": 0 if expected else len(missing),
                "digest": digest}
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", metavar="PREVIEW_DIGEST")
    args = parser.parse_args()
    print(json.dumps(publish(DB_PATH, datetime.now(timezone.utc), args.send)))
