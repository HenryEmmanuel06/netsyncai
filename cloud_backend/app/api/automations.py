"""Scheduled AI automations — recurring natural-language tasks.

The prompt is planned ONCE at creation (same planner as /ai/task); the
validated step list is stored, so every run is deterministic and costs
no model calls. Destructive plans can't be scheduled — nothing is there
to confirm a delete at 3am.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.ai.planner import PlanError, generate_plan, needs_confirmation
from app.api.deps import current_auth, get_device_store
from app.api.files import _map_errors
from app.errors import http_404, http_422
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["automations"])

MIN_INTERVAL_MINUTES = 15


class CreateAutomation(BaseModel):
    prompt: str
    interval_minutes: int


@router.post("/automations")
@_map_errors
async def create_automation(
    body: CreateAutomation,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if body.interval_minutes < MIN_INTERVAL_MINUTES:
        raise http_422(f"interval must be at least {MIN_INTERVAL_MINUTES} minutes")
    from app.api.ai import _plan_context
    devices, _by_name, _col_ids, colleague_names, colleague_details = (
        await _plan_context(store, auth.user_id))
    try:
        plan = await generate_plan(
            body.prompt,
            [d.name for d in devices],
            sorted(colleague_names),
            [],
            colleague_details,
        )
    except PlanError as exc:
        raise http_422(str(exc))
    if not plan.steps:
        raise http_422("the assistant couldn't turn that into actions")
    if needs_confirmation(plan):
        raise http_422(
            "destructive tasks can't be scheduled unattended — rename, "
            "copy, compress and search run fine, deletes don't")
    next_run = datetime.now(timezone.utc) + timedelta(
        minutes=body.interval_minutes)
    row = await store.create_schedule(
        auth.user_id, body.prompt,
        [s.model_dump() for s in plan.steps],
        body.interval_minutes, next_run.isoformat())
    await log_activity(store, auth.user_id, "automation.created",
                       target=body.prompt[:200],
                       metadata={"interval_minutes": body.interval_minutes})
    return {"schedule": row, "summary": plan.summary}


@router.get("/automations")
@_map_errors
async def list_automations(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"schedules": await store.list_schedules(auth.user_id)}


@router.patch("/automations/{schedule_id}")
@_map_errors
async def toggle_automation(
    schedule_id: str,
    body: dict,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.set_schedule_enabled(
            auth.user_id, schedule_id, bool(body.get("enabled", True))):
        raise http_404("automation not found")
    return {"id": schedule_id, "enabled": bool(body.get("enabled", True))}


@router.delete("/automations/{schedule_id}")
@_map_errors
async def delete_automation(
    schedule_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.delete_schedule(auth.user_id, schedule_id):
        raise http_404("automation not found")
    return {"deleted": schedule_id}
