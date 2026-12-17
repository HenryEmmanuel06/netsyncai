"""Colleague screen sharing by consent.

A viewer asks for a session; the device owner sees the request wherever
they are in the dashboard (AppShell polls `/screen-sessions`) and can
allow a 60-minute window, deny it, or revoke mid-view. The screenshot
endpoint in files.py authorizes non-owners through an active session.
"""

import logging
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import current_auth, get_device_store
from app.errors import http_404, http_409
from app.security.jwt import AuthContext
from app.services.device_registry import DeviceNotFound, DeviceStore

log = logging.getLogger("netsync.screenshare")
router = APIRouter(tags=["screenshare"])

SESSION_TTL_S = 3600          # granted sessions last up to an hour
PENDING_TTL_S = 300           # unanswered requests expire


class RespondRequest(BaseModel):
    approve: bool


@router.post("/devices/{device_id}/screen-request")
async def request_screen(
    device_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    try:
        dev = await store.get_device_by_id(device_id)
    except DeviceNotFound:
        raise http_404("device not found")
    if dev.owner_id == auth.user_id:
        raise http_409("that's your own device — open its screen directly")
    await store.expire_screen_sessions(PENDING_TTL_S)
    sess = await store.request_screen_session(
        auth.user_id, auth.email, dev.owner_id, dev.id, dev.name)
    return {"session": sess}


@router.get("/screen-sessions")
async def list_sessions(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """My requests + requests aimed at me + sessions I'm in — one poll
    drives the consent modal, the owner 'being watched' pill and the
    viewer's waiting dialog."""
    await store.expire_screen_sessions(PENDING_TTL_S)
    return {"sessions": await store.list_screen_sessions(auth.user_id)}


@router.get("/screen-sessions/{session_id}")
async def session_status(
    session_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    s = await store.get_screen_session(session_id)
    if (not s or (s["viewer_id"] != auth.user_id
                  and s["owner_id"] != auth.user_id)):
        raise http_404("session not found")
    return {"session": s}


@router.post("/screen-sessions/{session_id}/respond")
async def respond(
    session_id: str,
    body: RespondRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    ok = await store.respond_screen_session(
        auth.user_id, session_id, body.approve, SESSION_TTL_S)
    if not ok:
        raise http_409("request is no longer pending — or isn't yours")
    return {"session": await store.get_screen_session(session_id)}


@router.delete("/screen-sessions/{session_id}")
async def end_session(
    session_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    s = await store.get_screen_session(session_id)
    if (not s or (s["viewer_id"] != auth.user_id
                  and s["owner_id"] != auth.user_id)):
        raise http_404("session not found")
    # the owner cutting it = revoked; the viewer/creator closing = ended
    by_owner = s["owner_id"] == auth.user_id
    if not await store.end_screen_session(session_id, by_owner):
        raise http_409("session already finished")
    return {"ended": session_id}
