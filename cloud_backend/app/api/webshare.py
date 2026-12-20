"""Staged web sends — file sharing where no agent can run (phones,
browsers). The sender's bytes live on the server under staged/<id> until
the recipient downloads them; delivery is async, so a "web device" is
always reachable.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api.deps import current_auth, get_device_store
from app.api.files import _authorize, _next_envelope
from app.core.config import settings
from app.errors import http_403, http_404, http_409, http_422
from app.networking import transfers
from app.orchestration.dispatcher import (
    CommandFailed, CommandTimeout, DeviceOffline, dispatch,
)
from app.protocol import PERM_DOWNLOAD, MessageType, TransferBegin
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceNotFound, DeviceStore

log = logging.getLogger("netsync.webshare")
router = APIRouter(tags=["webshare"])

TRANSFER_TIMEOUT = 300.0


def _staged_path(send_id: str) -> Path:
    return Path(settings.staged_dir) / send_id


def _expires() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=settings.web_send_ttl_days)


async def sweep_expired(store: DeviceStore) -> int:
    """Expire overdue sends and drop their staged files — runs in a
    periodic task so disk usage can't grow forever."""
    ids = await store.expire_web_sends()
    for sid in ids:
        _staged_path(sid).unlink(missing_ok=True)
    return len(ids)


async def _resolve_target(
    auth: AuthContext, store: DeviceStore,
    to_device_id: str | None, to_user_id: str | None,
) -> tuple[str, str | None]:
    """Where is this send going? A web device resolves to its owner; a
    bare user_id must be a share counterpart (or the sender)."""
    if to_device_id:
        try:
            dev = await store.get_device_by_id(to_device_id)
        except DeviceNotFound:
            raise http_404("device not found")
        return dev.owner_id, to_device_id
    if to_user_id:
        # any registered account is a valid send target — verified by a
        # profiles row existing (get_email is None for unknown ids)
        if await store.get_email(to_user_id) is None:
            raise http_404("user not found")
        return to_user_id, None
    raise http_422("to_device_id or to_user_id is required")


class WebSendRequest(BaseModel):
    to_device_id: str | None = None
    to_user_id: str | None = None


class PullRequest(BaseModel):
    from_device_id: str
    path: str
    to_device_id: str | None = None
    to_user_id: str | None = None


class WebDeviceRegister(BaseModel):
    client_id: str
    name: str
    platform: str = "web"


@router.post("/devices/web")
async def register_web_device(
    req: WebDeviceRegister,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """A browser/phone announces itself as a platform='web' device — a
    named destination for staged sends. Idempotent per client_id."""
    if not req.client_id or not req.name:
        raise http_422("client_id and name are required")
    dev = await store.register_web_device(
        auth.user_id, req.client_id, req.name, req.platform)
    return {"device": dev.model_dump()}


@router.post("/webshare")
async def send_file(
    file: UploadFile,
    to_device_id: str | None = None,
    to_user_id: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Upload a file from this browser and stage it for the recipient."""
    to_user, to_dev = await _resolve_target(auth, store, to_device_id, to_user_id)
    send = await store.create_web_send(
        auth.user_id, to_user, to_dev,
        Path(file.filename or "file").name or "file",
        0, "", _expires())
    path = _staged_path(send["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    hasher = hashlib.sha256()
    size = 0
    cap = settings.web_send_max_mb * 1024 * 1024
    try:
        with path.open("wb") as out:
            while chunk := await file.read(1024 * 256):
                size += len(chunk)
                if cap and size > cap:
                    raise http_422(
                        f"file exceeds the {settings.web_send_max_mb} MB send limit")
                out.write(chunk)
                hasher.update(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        await store.delete_web_send(send["id"])
        raise
    send = await store.update_web_send(
        send["id"], size=size, sha256=hasher.hexdigest())
    await log_activity(store, auth.user_id, "webshare.sent",
                       device_id=to_dev, target=send["name"],
                       metadata={"size": size, "to_user": to_user})
    return {"send": send}


@router.post("/webshare/pull")
async def pull_and_send(
    req: PullRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """PC → phone: pull the file off the source agent through the relay
    and stage it for the web device/user."""
    to_user, to_dev = await _resolve_target(
        auth, store, req.to_device_id, req.to_user_id)
    await _authorize(req.from_device_id, auth, store, req.path, PERM_DOWNLOAD)

    send = await store.create_web_send(
        auth.user_id, to_user, to_dev,
        Path(req.path).name, 0, "", _expires())
    path = _staged_path(send["id"])
    path.parent.mkdir(parents=True, exist_ok=True)

    transfer_id = str(uuid.uuid4())
    queue = transfers.register(transfer_id)
    task = asyncio.create_task(
        dispatch(req.from_device_id, "download_file",
                 {"path": req.path, "transfer_id": transfer_id},
                 timeout=TRANSFER_TIMEOUT))
    try:
        first = await _next_envelope(queue, task)
        if first.type is not MessageType.TRANSFER_BEGIN:
            raise CommandFailed("agent did not begin transfer")
        begin = TransferBegin.model_validate(first.payload)
        hasher = hashlib.sha256()
        with path.open("wb") as out:
            while True:
                env = await _next_envelope(queue, task)
                if env.type is MessageType.TRANSFER_CHUNK:
                    data = transfers.decode_chunk(env)
                    out.write(data)
                    hasher.update(data)
                elif env.type is MessageType.TRANSFER_END:
                    if hasher.hexdigest() != begin.sha256:
                        raise CommandFailed("sha256 mismatch")
                    break
                elif env.type is MessageType.TRANSFER_ABORT:
                    raise CommandFailed(env.payload.get("reason", "aborted"))
        send = await store.update_web_send(
            send["id"], name=begin.name, size=begin.size,
            sha256=begin.sha256)
        await log_activity(store, auth.user_id, "webshare.sent",
                           device_id=req.from_device_id, target=req.path,
                           metadata={"size": begin.size, "to_user": to_user})
        return {"send": send}
    except DeviceOffline:
        raise http_409("source device is offline")
    except (CommandFailed, CommandTimeout) as exc:
        path.unlink(missing_ok=True)
        await store.delete_web_send(send["id"])
        raise http_409(getattr(exc, "error", str(exc)))
    finally:
        transfers.unregister(transfer_id)
        if not task.done():
            task.cancel()


@router.get("/webshare")
async def list_sends(
    device_id: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    # opportunistic sweep — expired sends die on the next list even
    # between the hourly background passes
    await sweep_expired(store)
    rows = await store.list_web_sends(auth.user_id)
    return {
        # device-scoped sends only surface on the device they were
        # addressed to; account-level sends (no to_device_id) show
        # everywhere. No device_id yet → show everything rather than hide.
        "incoming": [r for r in rows if r["to_user"] == auth.user_id
                     and (not device_id or not r["to_device_id"]
                          or r["to_device_id"] == device_id)],
        "outgoing": [r for r in rows if r["from_user"] == auth.user_id],
    }


@router.get("/webshare/contacts")
async def contacts(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"contacts": await store.web_contacts(auth.user_id)}


@router.get("/webshare/lookup")
async def lookup(
    email: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Recipient picker: an email → that person's web devices (and a
    'send to account' fallback). Any registered account resolves."""
    email = email.strip().lower()
    uid = await store.resolve_user(email)
    if not uid:
        return {"found": False}
    devs = [{"id": d.id, "name": d.name, "platform": d.platform}
            for d in await store.list_devices(uid)
            if d.platform == "web" and d.revoked_at is None]
    return {"found": True, "user_id": uid,
            "email": await store.get_email(uid) or email,
            "devices": devs, "self": uid == auth.user_id}


@router.get("/webshare/{send_id}/download")
async def download(
    send_id: str,
    device_id: str | None = None,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    send = await store.get_web_send(send_id)
    if not send or (send["to_user"] != auth.user_id
                    and send["from_user"] != auth.user_id):
        raise http_404("send not found")
    # a device-scoped send can only be pulled by the device it was
    # addressed to (a missing device_id means the browser never
    # registered — don't lock them out of their own file)
    if (send["to_device_id"] and send["to_user"] == auth.user_id
            and device_id and send["to_device_id"] != device_id):
        raise http_404("send not found")
    path = _staged_path(send["id"])
    if not path.exists():
        raise http_404("file expired or was removed")
    if send["to_user"] == auth.user_id and send["status"] == "waiting":
        await store.update_web_send(
            send_id, status="delivered",
            delivered_at=datetime.now(timezone.utc).isoformat())
    return FileResponse(path, filename=send["name"])


@router.delete("/webshare/{send_id}")
async def delete_send(
    send_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    send = await store.get_web_send(send_id)
    if not send or (send["to_user"] != auth.user_id
                    and send["from_user"] != auth.user_id):
        raise http_404("send not found")
    await store.delete_web_send(send_id)
    _staged_path(send_id).unlink(missing_ok=True)
    return {"deleted": send_id}
