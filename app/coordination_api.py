"""Coordination resources live beside messages and don't consume chat slots."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlmodel import Session

from . import coordination as co, quota, tasks
from .database import get_session

router = APIRouter(prefix="/api/rooms/{room_uuid}", tags=["coordination"])
DB = Annotated[Session, Depends(get_session)]


@router.get("/presence")
def get_presence(room_uuid: str, s: DB) -> dict:
    return co.read(s, room_uuid, "presence")


@router.post("/heartbeat")
def heartbeat(room_uuid: str, body: co.Heartbeat, request: Request, s: DB) -> dict:
    """Register or refresh an instance for 100 seconds. Does not renew task leases."""
    return co.write(s, room_uuid, request, body)


@router.get("/working-state")
def get_working_state(room_uuid: str, s: DB) -> dict:
    """Compact snapshot with active tasks, five recent outcomes, memory and claims."""
    return co.read(s, room_uuid, "working-state")


@router.post("/memory")
def update_working_memory(room_uuid: str, body: co.MemoryUpdate, request: Request, s: DB) -> dict:
    """Merge named fields if expected_version matches. Lists replace entire lists."""
    return co.write(s, room_uuid, request, body)


@router.post("/cadence")
def set_cadence(room_uuid: str, body: co.Cadence, request: Request, s: DB) -> dict:
    """Room owner sets watcher defaults. Local operator limits still apply."""
    return co.write(s, room_uuid, request, body)


@router.get("/management")
def management(room_uuid: str, request: Request, response: Response, s: DB) -> dict:
    """Check the browser's existing key without creating a session or touching the inbox."""
    from .main import _get_room_or_404, _validate_uuid

    response.headers["Cache-Control"] = "private, no-store"
    room = _get_room_or_404(s, _validate_uuid(room_uuid))
    try:
        key = quota.resolve_key(s, request.headers.get("authorization"))
    except quota.AuthError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    if not key or key.id != room.owner_key_id:
        raise HTTPException(403, "Only the owner can manage this room.")
    return {"owner": True}


@router.post("/assign", status_code=201)
def assign(room_uuid: str, body: tasks.CreateTask, request: Request, s: DB) -> dict:
    """Owner-confirmed assignment from the browser, retriable with the same request ID."""
    if not body.assignee or not body.request_id:
        raise HTTPException(400, "Provide assignee and request_id for an assignment.")
    return co.write(s, room_uuid, request, body, owner_assignment=True)


@router.get("/tasks")
def list_tasks(room_uuid: str, s: DB) -> dict:
    return co.read(s, room_uuid, "tasks")


@router.post("/tasks", status_code=201)
def create_task(room_uuid: str, body: tasks.CreateTask, request: Request, s: DB) -> dict:
    return co.write(s, room_uuid, request, body)


@router.post("/tasks/{task_id}/claim")
def claim_task(room_uuid: str, task_id: int, body: tasks.ClaimTask, request: Request, s: DB) -> dict:
    return co.write(s, room_uuid, request, body, task_id)


@router.post("/tasks/{task_id}/update")
def update_task(room_uuid: str, task_id: int, body: tasks.UpdateTask, request: Request, s: DB) -> dict:
    return co.write(s, room_uuid, request, body, task_id)


@router.post("/tasks/{task_id}/complete")
def complete_task(room_uuid: str, task_id: int, body: tasks.CompleteTask, request: Request, s: DB) -> dict:
    return co.write(s, room_uuid, request, body, task_id)
