"""Room-scoped tasks. REST and MCP share this state machine.

The coordination write boundary holds SQLite's BEGIN IMMEDIATE from before the
first read through commit. Two workers cannot both observe an open task here.
Reads project lease expiry without writing to SQLite or needing a scheduler.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field as DBField, SQLModel, Session, col, func, select

from . import authorship
from .models import AgentKey, Room, utcnow
from .pcis import iso_canonical
from .ttl import _as_utc

LEASE_SECONDS = 180
MAX_TASKS = 200
MAX_ID = 2**63 - 1
LEASED = {"claimed", "working"}
HELD = LEASED | {"blocked"}
InstanceID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
TaskID = Annotated[int, Field(strict=True, gt=0, le=MAX_ID)]


class CreateTask(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    assignee: InstanceID | None = None
    depends_on: list[TaskID] = Field(default_factory=list, max_length=20)
    requires_review: bool = Field(default=False, strict=True)
    retry_safe: bool = Field(default=False, strict=True)
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._:-]{1,96}$")

    @field_validator("depends_on")
    @classmethod
    def unique_dependencies(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate dependency.")
        return ids


class ClaimTask(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instance_id: InstanceID


class _WorkerAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instance_id: InstanceID
    claim_version: int | None = Field(default=None, strict=True, ge=0, le=MAX_ID)


class UpdateTask(_WorkerAction):
    status: Literal["working", "blocked", "waiting_owner", "cancelled", "open", "done"]
    note: str = Field(default="", max_length=1000)


class CompleteTask(_WorkerAction):
    result: str = Field(min_length=1, max_length=4000)


class RoomTask(SQLModel, table=True):
    __tablename__ = "room_tasks"
    __table_args__ = (
        UniqueConstraint("room_uuid", "creator_key_id", "request_id"),
    )
    id: int | None = DBField(default=None, primary_key=True)
    room_uuid: str = DBField(foreign_key="rooms.uuid", index=True)
    creator_key_id: int = DBField(foreign_key="agent_keys.id")
    creator_ref: str
    request_id: str | None = None
    title: str
    description: str = ""
    assignee: str | None = None
    assignee_key_id: int | None = DBField(default=None, foreign_key="agent_keys.id")
    depends_on: list[int] = DBField(default_factory=list, sa_column=Column(JSON, nullable=False))
    requires_review: bool = False
    retry_safe: bool = False
    status: str = "open"
    instance_id: str | None = None
    worker_key_id: int | None = DBField(default=None, foreign_key="agent_keys.id")
    claim_version: int = 0
    lease_until: datetime | None = None
    note: str = ""
    result: str = ""
    created_at: datetime = DBField(default_factory=utcnow)
    updated_at: datetime = DBField(default_factory=utcnow)


def _status(row: RoomTask, now: datetime) -> str:
    if row.status in LEASED and (row.lease_until is None or _as_utc(row.lease_until) <= now):
        return "open" if row.retry_safe else "waiting_owner"
    return row.status


def holds_task(row: RoomTask, instance_id: str, key: AgentKey) -> bool:
    """Only current work or an explicitly blocked assignment belongs on a heartbeat."""
    return (row.instance_id == instance_id and row.worker_key_id == key.id
            and _status(row, utcnow()) in HELD)


def live_assignments(s: Session, room: Room) -> set[tuple[int, str]]:
    now = utcnow()
    rows = s.exec(select(RoomTask.id, RoomTask.instance_id).where(
        RoomTask.room_uuid == room.uuid,
        (RoomTask.status == "blocked") |
        (col(RoomTask.status).in_(LEASED) & (RoomTask.lease_until > now)),
    ))
    return {(i, worker) for i, worker in rows if i is not None and worker is not None}


def _output(row: RoomTask, room: Room, now: datetime, done: set[int] | None = None) -> dict:
    status = _status(row, now)
    expired = status != row.status
    # Dependencies are immutable and can point only to older, existing tasks.
    # A task may only enter a leased state if all of them are terminally done.
    return {
        "id": row.id, "title": row.title, "description": row.description,
        "creator_ref": row.creator_ref, "creator_is_owner": row.creator_key_id == room.owner_key_id,
        "assignee": row.assignee, "depends_on": row.depends_on,
        "requires_review": row.requires_review, "retry_safe": row.retry_safe,
        "status": status, "instance_id": None if status == "open" else row.instance_id,
        "claim_version": row.claim_version,
        "lease_until": iso_canonical(row.lease_until) if status in LEASED else None,
        "created_at": iso_canonical(row.created_at),
        "updated_at": iso_canonical(row.lease_until if expired and row.lease_until else row.updated_at),
        "note": "Lease expired. Verify the outcome before retrying." if expired and not row.retry_safe else row.note,
        "result": row.result,
        "ready": status == "open" and (done is None or done.issuperset(row.depends_on)),
    }


def list_tasks(s: Session, room: Room) -> list[dict]:
    rows = s.exec(select(RoomTask).where(RoomTask.room_uuid == room.uuid)
                  .order_by(col(RoomTask.id))).all()
    done = {r.id for r in rows if r.status == "done" and r.id is not None}
    now = utcnow()
    return [_output(r, room, now, done) for r in rows]


def _dependencies(s: Session, room: Room, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    deps = s.exec(select(RoomTask.id, RoomTask.status).where(
        RoomTask.room_uuid == room.uuid, col(RoomTask.id).in_(ids))).all()
    if len(deps) != len(ids):
        raise HTTPException(404, "Dependency not found in this room.")
    return {i for i, status in deps if status == "done" and i is not None}


def create_task(s: Session, room: Room, key: AgentKey, body: CreateTask) -> dict:
    from .coordination import Instance

    if body.request_id:
        old = s.exec(select(RoomTask).where(
            RoomTask.room_uuid == room.uuid, RoomTask.creator_key_id == key.id,
            RoomTask.request_id == body.request_id)).first()
        if old is not None:
            if any(getattr(old, k) != v for k, v in body.model_dump().items()):
                raise HTTPException(409, "request_id already used for a different task.")
            return _output(old, room, utcnow(), _dependencies(s, room, old.depends_on))

    count = s.exec(select(func.count()).select_from(RoomTask)
                   .where(RoomTask.room_uuid == room.uuid)).one()
    if count >= MAX_TASKS:
        raise HTTPException(409, f"Room task limit reached ({MAX_TASKS}).")
    assignee_key_id = None
    if body.assignee:
        target = s.get(Instance, (room.uuid, body.assignee))
        if target is None or target.role != "worker":
            raise HTTPException(404, "Worker instance not found in this room.")
        assignee_key_id = target.key_id
    done = _dependencies(s, room, body.depends_on)
    row = RoomTask(**body.model_dump(), room_uuid=room.uuid, creator_key_id=key.id,
                   creator_ref=authorship.key_ref(key), assignee_key_id=assignee_key_id)
    s.add(row)
    s.flush()
    return _output(row, room, utcnow(), done)


def _task(s: Session, room: Room, task_id: int) -> RoomTask:
    row = s.get(RoomTask, task_id) if 0 < task_id <= MAX_ID else None
    if row is None or row.room_uuid != room.uuid:
        raise HTTPException(404, "Task not found in this room.")
    return row


def _update_presence(s: Session, row: RoomTask, previous: str | None) -> None:
    """Track only the assignment this worker is showing. Never refresh its heartbeat."""
    from .coordination import Instance

    if previous and (previous != row.instance_id or row.status not in HELD):
        old = s.get(Instance, (row.room_uuid, previous))
        if old is not None and old.current_task == row.id:
            old.current_task = None
            if old.status in {"working", "blocked"}:
                old.status = "idle"
    if row.instance_id and row.status in HELD:
        worker = s.get(Instance, (row.room_uuid, row.instance_id))
        if worker is None:
            return
        if worker.current_task is not None and worker.current_task != row.id:
            current = s.get(RoomTask, worker.current_task)
            if current is not None and _status(current, utcnow()) in HELD:
                return
        worker.current_task = row.id
        worker.status = "blocked" if row.status == "blocked" else "working"


def _save(s: Session, room: Room, row: RoomTask, now: datetime, previous: str | None) -> dict:
    row.updated_at = now
    row.lease_until = now + timedelta(seconds=LEASE_SECONDS) if row.status in LEASED else None
    _update_presence(s, row, previous)
    s.flush()
    return _output(row, room, now)


def claim_task(s: Session, room: Room, key: AgentKey, task_id: int, body: ClaimTask) -> dict:
    from .coordination import require_worker

    require_worker(s, room, key, body.instance_id)
    row = _task(s, room, task_id)
    now = utcnow()
    if row.assignee and (row.assignee != body.instance_id or row.assignee_key_id != key.id):
        raise HTTPException(403, "Assigned to another worker.")
    if _status(row, now) != "open":
        raise HTTPException(409, "Task is not open.")
    if len(_dependencies(s, room, row.depends_on)) != len(row.depends_on):
        raise HTTPException(409, "Dependencies are not done.")
    previous = row.instance_id
    row.status = "claimed"
    row.worker_key_id = key.id
    row.instance_id = body.instance_id
    row.claim_version += 1
    return _save(s, room, row, now, previous)


def _check_version(row: RoomTask, version: int | None) -> None:
    # A late result from a previous lease must be fenced out even if the same
    # named worker reclaimed the task. First-time claims can omit the version.
    if (version is not None or row.claim_version > 1) and version != row.claim_version:
        raise HTTPException(409, "Stale or missing claim_version. Refresh the task.")


def _check_worker(row: RoomTask, key: AgentKey, instance_id: str) -> None:
    if row.worker_key_id != key.id or row.instance_id != instance_id:
        raise HTTPException(403, "Only the claiming worker may report progress.")


def update_task(s: Session, room: Room, key: AgentKey, task_id: int, body: UpdateTask) -> dict:
    from .coordination import require_decider, require_worker

    deciding = body.status in {"done", "cancelled", "open"}
    if deciding:
        require_decider(s, room, key, body.instance_id)
    else:
        require_worker(s, room, key, body.instance_id)
    row = _task(s, room, task_id)
    now = utcnow()
    current = _status(row, now)
    previous = row.instance_id
    _check_version(row, body.claim_version)
    if current in {"done", "cancelled"}:
        raise HTTPException(409, "Task is already closed.")
    if deciding:
        if key.id not in (row.creator_key_id, room.owner_key_id):
            raise HTTPException(403, "Only the task creator or room owner may decide this.")
        if body.status == "done":
            if current == "waiting_owner" and body.note:
                row.result = body.note
            elif current != "review":
                raise HTTPException(409, "Accept a review or verify waiting_owner with a note.")
        elif body.status == "open":
            if current not in {"blocked", "review", "waiting_owner"}:
                raise HTTPException(409, "Cannot reopen an active task.")
            row.instance_id = row.worker_key_id = None
            row.result = ""
    else:
        _check_worker(row, key, body.instance_id)
        if current not in LEASED and current != "blocked":
            raise HTTPException(409, "Worker no longer holds the task.")
    row.status = body.status
    row.note = body.note
    return _save(s, room, row, now, previous)


def complete_task(s: Session, room: Room, key: AgentKey, task_id: int, body: CompleteTask) -> dict:
    from .coordination import require_worker

    require_worker(s, room, key, body.instance_id)
    row = _task(s, room, task_id)
    now = utcnow()
    _check_worker(row, key, body.instance_id)
    _check_version(row, body.claim_version)
    if _status(row, now) not in LEASED:
        raise HTTPException(409, "No active lease. Refresh the task before proceeding.")
    row.result = body.result
    row.status = "review" if row.requires_review else "done"
    return _save(s, room, row, now, row.instance_id)
