"""Public share links — a file URL usable WITHOUT a NetSync account.

The owner mints a link (expiry + optional password); the link id itself
is the credential, so the public endpoint never takes a path — the file
is fixed at creation time and always streams straight off the owner's
agent through the relay.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import current_auth, get_device_store
from app.api.files import (
    TRANSFER_TIMEOUT, _authorize, _download_response, _map_errors,
    _owner_args,
)
from app.errors import http_403, http_404
from app.networking import transfers
from app.orchestration.dispatcher import dispatch
from app.protocol import PERM_DOWNLOAD
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

router = APIRouter(tags=["share-links"])

MAX_LINK_HOURS = 24 * 30      # links live at most a month


class CreateLinkRequest(BaseModel):
    path: str
    expires_hours: int = 24 * 7
    password: str | None = None


@router.post("/devices/{device_id}/share-links")
@_map_errors
async def create_link(
    device_id: str,
    body: CreateLinkRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    await _authorize(device_id, auth, store, body.path, PERM_DOWNLOAD)
    hours = max(1, min(body.expires_hours, MAX_LINK_HOURS))
    expires = datetime.now(timezone.utc) + timedelta(hours=hours)
    row = await store.create_share_link(
        auth.user_id, device_id, body.path, expires.isoformat(),
        hashlib.sha256(body.password.encode()).hexdigest()
        if body.password else None)
    await log_activity(store, auth.user_id, "file.link_created",
                       device_id=device_id, target=body.path,
                       metadata={"expires_at": expires.isoformat()})
    return {"id": row["id"], "expires_at": expires.isoformat()}


@router.get("/devices/{device_id}/share-links")
@_map_errors
async def list_links(
    device_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    await _authorize(device_id, auth, store, "", PERM_DOWNLOAD)
    rows = [r for r in await store.list_share_links(auth.user_id)
            if r["device_id"] == device_id]
    return {"links": rows}


@router.delete("/devices/{device_id}/share-links/{link_id}")
@_map_errors
async def revoke_link(
    device_id: str,
    link_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.delete_share_link(auth.user_id, link_id):
        raise http_404("link not found")
    return {"revoked": link_id}


@router.get("/public/share/{link_id}")
@_map_errors
async def public_download(
    link_id: str,
    password: str | None = None,
    store: DeviceStore = Depends(get_device_store),
):
    """No auth — the link id IS the credential. Bytes flow agent→relay→
    client with the same sha256 verification as an authed download."""
    row = await store.get_share_link(link_id)
    if row is None:
        raise http_404("link not found")
    try:
        exp = datetime.fromisoformat(row["expires_at"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        exp = datetime.now(timezone.utc)
    if exp < datetime.now(timezone.utc):
        raise http_404("link expired")
    if row.get("password_hash"):
        if not password:
            raise http_403("password required")
        if hashlib.sha256(password.encode()).hexdigest() != row["password_hash"]:
            raise http_403("wrong password")

    transfer_id = str(uuid.uuid4())
    queue = transfers.register(transfer_id)
    task = asyncio.create_task(dispatch(
        row["device_id"], "download_file",
        _owner_args({"path": row["path"], "transfer_id": transfer_id},
                    True),                 # the owner issued the link
        timeout=TRANSFER_TIMEOUT))
    await store.bump_share_link_downloads(link_id)
    return await _download_response(queue, task, transfer_id)
