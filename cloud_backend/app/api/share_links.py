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
from fastapi.responses import HTMLResponse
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
    one_time: bool = False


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
        if body.password else None,
        one_time=body.one_time)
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


def _password_page(*, bad: bool) -> HTMLResponse:
    """Standalone unlock page for password links — the copied URL keeps
    the secret OUT of itself, so this is how a recipient gets in."""
    return HTMLResponse(content=f"""<!doctype html><html><head>
<meta charset="utf-8"><title>NetSync link</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#0e0e13;color:#e4e4e7;display:grid;place-items:center;min-height:100vh;margin:0}}
.card{{background:#17171f;border:1px solid #27272f;border-radius:14px;padding:28px;width:min(380px,90vw)}}
h1{{font-size:16px;margin:0 0 6px}}p{{color:#8b8b98;font-size:13px;margin:0 0 18px}}
input{{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:8px;border:1px solid #2e2e38;background:#0e0e13;color:#fff;font-size:14px}}
button{{width:100%;margin-top:12px;padding:10px;border:0;border-radius:8px;background:#7c5cff;color:#fff;font-weight:600;cursor:pointer;font-size:14px}}
.err{{color:#f87171;font-size:12px;margin-top:10px}}
</style></head><body><div class="card">
<h1>This file is password protected</h1>
<p>Enter the password the owner gave you to download it.</p>
<form method="get">
  <input type="password" name="password" placeholder="Password" autofocus required>
  <button>Unlock &amp; download</button>
</form>{"<div class='err'>Wrong password — try again.</div>" if bad else ""}
</div></body></html>""", status_code=403 if bad else 200)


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
    if row.get("one_time") and (row.get("downloads") or 0) >= 1:
        # single-use link — the first successful fetch already spent it
        raise http_404("this link has already been used")
    try:
        exp = datetime.fromisoformat(row["expires_at"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        exp = datetime.now(timezone.utc)
    if exp < datetime.now(timezone.utc):
        raise http_404("link expired")
    if row.get("password_hash"):
        ok = bool(password) and (
            hashlib.sha256(password.encode()).hexdigest()
            == row["password_hash"])
        if not ok:
            # a browser hits this directly — show a password prompt
            # page, not a raw 403 body
            return _password_page(bad=bool(password))

    transfer_id = str(uuid.uuid4())
    queue = transfers.register(transfer_id)
    task = asyncio.create_task(dispatch(
        row["device_id"], "download_file",
        _owner_args({"path": row["path"], "transfer_id": transfer_id},
                    True),                 # the owner issued the link
        timeout=TRANSFER_TIMEOUT))
    await store.bump_share_link_downloads(link_id)
    return await _download_response(queue, task, transfer_id)
