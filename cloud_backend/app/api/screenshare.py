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
from app.errors import http_404, http_409, http_422
from app.networking.connections import manager
from app.protocol import Envelope, MessageType
from app.security.jwt import AuthContext
from app.services import browser_events
from app.services.device_registry import DeviceNotFound, DeviceStore

log = logging.getLogger("netsync.screenshare")
router = APIRouter(tags=["screenshare"])

SESSION_TTL_S = 3600          # granted sessions last up to an hour
PENDING_TTL_S = 300           # unanswered requests expire


class RespondRequest(BaseModel):
    approve: bool


class OfferRequest(BaseModel):
    viewer: str          # email / user id / @handle of the colleague


class EmailRequest(BaseModel):
    email: str           # the colleague whose screen you want to see
    device_id: str | None = None   # picked when they run several PCs


@router.post("/screen-request-by-email")
async def request_by_email(
    body: EmailRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Ask for a screen without any folder sharing — the colleague's
    consent IS the permission. Email resolves the user; a single-PC
    colleague is targeted automatically, several PCs come back as a
    device picker."""
    await store.expire_screen_sessions(PENDING_TTL_S)
    owner_id = await store.resolve_user(body.email.strip())
    if owner_id is None:
        raise http_422(f"cannot resolve user '{body.email}'")
    if owner_id == auth.user_id:
        raise http_409("that's you — open your own screen instead")
    devices = [d for d in await store.list_devices(owner_id)
               if not d.revoked_at]
    if body.device_id:
        target = next((d for d in devices if d.id == body.device_id), None)
        if target is None:
            raise http_404("device not found")
    elif not devices:
        raise http_404("no computers found for that user")
    elif len(devices) == 1:
        target = devices[0]
    else:
        return {"devices": [{"id": d.id, "name": d.name,
                             "online": manager.is_connected(d.id)}
                            for d in devices]}
    sess = await store.request_screen_session(
        auth.user_id, auth.email, target.owner_id, target.id, target.name)
    if sess["status"] == "pending":
        await manager.send(target.id, Envelope(
            type=MessageType.SCREEN_NOTIFY,
            payload={"session_id": sess["id"],
                     "viewer_email": sess.get("viewer_email") or auth.email,
                     "device_name": target.name},
        ).model_dump_json())
    browser_events.notify(target.owner_id, "screen.request",
                          {"session_id": sess["id"]})
    return {"session": sess}


@router.post("/devices/{device_id}/screen-offer")
async def offer_screen(
    device_id: str,
    body: OfferRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Owner pushes their screen to a colleague — the colleague consents,
    then watches. No folder sharing needed: the owner is choosing to show
    their own screen, and the colleague still has to accept."""
    try:
        dev = await store.get_device(auth.user_id, device_id)
    except DeviceNotFound:
        raise http_404("device not found")
    viewer_id = await store.resolve_user(body.viewer.strip())
    if viewer_id is None:
        raise http_422(f"cannot resolve user '{body.viewer}'")
    if viewer_id == auth.user_id:
        raise http_409("that's you — just open the screen directly")
    await store.expire_screen_sessions(PENDING_TTL_S)
    sess = await store.request_screen_session(
        viewer_id,
        body.viewer if "@" in body.viewer else None,
        auth.user_id, dev.id, dev.name, kind="offer")
    browser_events.notify(viewer_id, "screen.request",
                          {"session_id": sess["id"]})
    return {"session": sess}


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
    if sess["status"] == "pending":
        # wake the agent on that machine — tray popup with Allow/Deny, so
        # the colleague doesn't have to be watching the dashboard
        await manager.send(dev.id, Envelope(
            type=MessageType.SCREEN_NOTIFY,
            payload={"session_id": sess["id"],
                     "viewer_email": sess.get("viewer_email") or auth.email,
                     "device_name": dev.name},
        ).model_dump_json())
    browser_events.notify(dev.owner_id, "screen.request",
                          {"session_id": sess["id"]})
    return {"session": sess}


@router.post("/screen-sessions/{session_id}/control-request")
async def request_control(
    session_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Viewer asks the owner for remote control — watching stays allowed
    while pending; input only flows after 'granted'."""
    s = await store.request_control(auth.user_id, session_id)
    if s is None:
        raise http_409("no live session to take control of")
    browser_events.notify(s["owner_id"], "screen.session",
                          {"session_id": session_id, "control": True})
    return {"session": s}


@router.post("/screen-sessions/{session_id}/control-respond")
async def respond_control(
    session_id: str,
    body: RespondRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Owner answers the control ask. Denying keeps the view session."""
    s = await store.respond_control(auth.user_id, session_id, body.approve)
    if s is None:
        raise http_409("request is no longer pending — or isn't yours")
    browser_events.notify(s["viewer_id"], "screen.session",
                          {"session_id": session_id, "control": True})
    return {"session": s}


@router.post("/devices/{device_id}/screen-input")
async def screen_input(
    device_id: str,
    body: dict,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Relay pointer/keyboard events to the agent. Own device: free (you
    already control it). Colleague device: the active session must have
    control='granted' — a view-only session can't inject input."""
    try:
        await store.get_device(auth.user_id, device_id)
        own = True
    except DeviceNotFound:
        own = False
    if not own:
        sess = await store.active_screen_session(
            auth.user_id, device_id, body.get("session_id") or None)
        if sess is None or sess.get("control") != "granted":
            raise http_404("no active screen-control session")
    if not manager.is_connected(device_id):
        raise http_409("device is offline")
    events = body.get("events")
    if not isinstance(events, list) or not events or len(events) > 100:
        raise http_422("events must be a non-empty list (max 100)")
    await _dispatch_input(
        device_id, events, body.get("monitor"),
        body.get("frame_width"), body.get("frame_height"))
    return {"applied": len(events)}


async def _dispatch_input(device_id: str, events: list, monitor,
                          frame_width, frame_height) -> dict:
    from app.orchestration.dispatcher import (
        CommandFailed, CommandTimeout, DeviceOffline, dispatch)
    try:
        return await dispatch(
            device_id, "screen_input",
            {"events": events, "monitor": monitor,
             "frame_width": frame_width, "frame_height": frame_height,
             "_owner_op": True}, timeout=15)
    except DeviceOffline:
        raise http_409("device is offline")
    except CommandTimeout:
        raise http_409("agent did not respond in time")
    except CommandFailed as exc:
        raise http_409(exc.error)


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
    sess = await store.get_screen_session(session_id)
    if body.approve and sess:
        # the tray on the watched machine gets a "you're being watched"
        # notification too — even when approval came from the dashboard
        await manager.send(sess["device_id"], Envelope(
            type=MessageType.SCREEN_NOTIFY,
            payload={"session_id": sess["id"], "kind": "watching",
                     "viewer_email": sess.get("viewer_email")},
        ).model_dump_json())
    # the other party hears the answer instantly — no waiting on the poll
    if sess:
        browser_events.notify(
            sess["viewer_id"] if auth.user_id == sess["owner_id"]
            else sess["owner_id"],
            "screen.session", {"session_id": session_id})
    return {"session": sess}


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
    await manager.send(s["device_id"], Envelope(
        type=MessageType.SCREEN_NOTIFY,
        payload={"session_id": session_id, "kind": "stopped",
                 "viewer_email": s.get("viewer_email")},
    ).model_dump_json())
    browser_events.notify(
        s["viewer_id"] if by_owner else s["owner_id"],
        "screen.session", {"session_id": session_id})
    return {"ended": session_id}
