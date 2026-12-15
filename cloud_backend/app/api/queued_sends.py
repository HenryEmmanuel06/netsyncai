"""Offline send queue — presence-aware delivery.

A send requested while the receiver is offline waits in `pending_sends`.
Every agent connect (ws_agent) drains the queue: a row only moves once
BOTH the source and the destination agent are online, and the bytes then
flow through the normal agent→agent relay (or LAN) with full progress
tracking — the requester doesn't have to keep the page open.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.deps import current_auth, get_device_store
from app.api.files import _authorize, _map_errors, _owner_args
from app.api.lan import _push_then_finish, _relay_transfer
from app.errors import http_403, http_404
from app.networking import transfers
from app.networking.connections import manager
from app.orchestration import dispatcher
from app.orchestration.dispatcher import (
    CommandFailed, CommandTimeout, DeviceOffline,
)
from app.protocol import PERM_DOWNLOAD, PERM_UPLOAD
from app.security.jwt import AuthContext
from app.services import lan_transfers
from app.services import transfer_log
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.queued_sends")
router = APIRouter(tags=["queued-sends"])


class QueueSendRequest(BaseModel):
    src_device_id: str
    src_path: str
    dst_device_id: str
    dst_path: str | None = None   # shared-root dir on a colleague PC


@router.post("/queued-sends")
@_map_errors
async def queue_send(
    body: QueueSendRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Park a device→device send until both ends are online. Permissions
    are validated now; the delivery happens later without the user."""
    await _authorize(body.src_device_id, auth, store, body.src_path, PERM_DOWNLOAD)
    # own device → plain upload auth; a colleague destination must sit
    # inside a folder shared to the caller with editor access
    try:
        await store.get_device(auth.user_id, body.dst_device_id)
        dst_owned = True
    except Exception:
        dst_owned = False
    if dst_owned:
        await _authorize(body.dst_device_id, auth, store, "", PERM_UPLOAD)
    else:
        bits = await store.effective_permissions(
            auth.user_id, body.dst_device_id, body.dst_path or "")
        if not (bits & PERM_UPLOAD):
            raise http_403(
                "the destination isn't inside a folder shared with you "
                "for editing")
    name = body.src_path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    row = await store.queue_pending_send(
        auth.user_id, body.src_device_id, body.dst_device_id,
        body.src_path, name, dst_path=body.dst_path)
    await log_activity(store, auth.user_id, "file.send_queued",
                       device_id=body.src_device_id, target=body.src_path,
                       metadata={"receiver_device": body.dst_device_id})
    # both already online? drain immediately — no need to wait
    if (manager.is_connected(body.src_device_id)
            and manager.is_connected(body.dst_device_id)):
        asyncio.create_task(_deliver(store, row))
    return {"id": row["id"], "status": row["status"], "name": name}


@router.get("/queued-sends")
@_map_errors
async def list_sends(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"sends": await store.list_pending_sends(auth.user_id)}


@router.get("/queued-sends/{send_id}")
@_map_errors
async def send_status(
    send_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Queue row + live byte progress once a delivery is in flight."""
    row = next(
        (r for r in await store.list_pending_sends(auth.user_id)
         if r["id"] == send_id), None)
    if row is None:
        raise http_404("queued send not found")
    out = dict(row)
    if row.get("transfer_id"):
        s = lan_transfers.get(row["transfer_id"])
        if s is not None:
            out.update({"received": s["received"], "size": s["size"],
                        "error": s["error"] or out.get("error")})
    return out


@router.delete("/queued-sends/{send_id}")
@_map_errors
async def cancel_send(
    send_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not await store.delete_pending_send(auth.user_id, send_id):
        raise http_404("queued send not found")
    return {"cancelled": send_id}


# ── transfer history (every orchestrated move, persistent) ───────────────────

@router.get("/transfer-history")
@_map_errors
async def transfer_history(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Persistent transfer log — rows + live in-flight progress merged +
    pending sends surfaced as 'waiting for the PC to come online'."""
    rows = await store.list_transfer_history(auth.user_id)
    for row in rows:
        if row["status"] in ("starting", "active"):
            s = lan_transfers.get(row["id"])
            if s is not None:
                row.update({"received": s["received"], "size": s["size"],
                            "status": s["status"], "error": s["error"]})
    # queued sends that haven't started delivering read as waiting —
    # once delivering they exist as history rows already
    for q in await store.list_pending_sends(auth.user_id):
        if q["status"] != "queued":
            continue
        try:
            dst = await store.get_device_by_id(q["dst_device_id"])
            dst_name = dst.name
        except Exception:
            dst_name = q["dst_device_id"]
        rows.insert(0, {
            "id": f"queue-{q['id']}", "name": q["name"], "mode": "queued",
            "status": "waiting", "size": 0, "received": 0,
            "src_device_id": q["src_device_id"],
            "dst_device_id": q["dst_device_id"], "dst_name": dst_name,
            "created_at": q["created_at"], "queue_id": q["id"],
        })
    return {"history": rows}


@router.delete("/transfer-history")
@_map_errors
async def clear_history(
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    return {"cleared": await store.clear_transfer_history(auth.user_id)}


# ── delivery ─────────────────────────────────────────────────────────────────

async def flush_pending_sends(store: DeviceStore, device_id: str) -> None:
    """Drain the queue for a device that just connected — deliver every
    pending send whose other endpoint is also online right now."""
    try:
        rows = await store.pending_sends_touching(device_id)
    except Exception:
        log.exception("pending_sends list failed")
        return
    for row in rows:
        if (manager.is_connected(row["src_device_id"])
                and manager.is_connected(row["dst_device_id"])):
            asyncio.create_task(_deliver(store, row))


async def _deliver(store: DeviceStore, row: dict) -> None:
    """Run one queued send through the normal agent→agent relay."""
    tid = str(uuid.uuid4())
    try:
        await store.set_pending_send_transfer(row["id"], tid)
    except Exception:
        pass
    # the queued send was authorised by its owner — a receiver on THEIR
    # own device counts as an owner op (read-access folders still open
    # to the owner); a colleague-grant dst stays subject to its access
    dst_owned = False
    try:
        await store.get_device(row["owner_id"], row["dst_device_id"])
        dst_owned = True
    except Exception:
        pass
    try:
        dst = await store.get_device_by_id(row["dst_device_id"])
        dst_name, dst_owner_id = dst.name, dst.owner_id
    except Exception:
        dst_name, dst_owner_id = row["dst_device_id"], None
    try:
        src_name = (
            await store.get_device_by_id(row["src_device_id"])).name
    except Exception:
        src_name = None
    # same-office endpoints — upgrade the parked send to a direct LAN
    # transfer instead of hairpinning the bytes through the cloud
    smeta = manager.meta(row["src_device_id"])
    dmeta = manager.meta(row["dst_device_id"])
    use_lan = (
        dst_owned and not row.get("dst_path")
        and dmeta.get("lan_address") and dmeta.get("lan_port")
        and smeta.get("public_ip")
        and smeta["public_ip"] == dmeta.get("public_ip"))
    token = None
    if use_lan:
        token = secrets.token_hex(32)
        try:
            await dispatcher.dispatch(
                row["dst_device_id"], "lan_receive",
                {"transfer_id": tid, "token": token}, timeout=10)
        except (DeviceOffline, CommandTimeout, CommandFailed):
            use_lan = False
    lan_transfers.create(
        tid, row["owner_id"], row["src_device_id"], row["dst_device_id"],
        dst_name, row["src_path"], row["name"],
        mode="lan" if use_lan else "relay")
    try:
        await store.record_transfer(
            tid, row["owner_id"], row["name"],
            src_device_id=row["src_device_id"], src_name=src_name,
            dst_device_id=row["dst_device_id"], dst_name=dst_name,
            dst_owner_id=dst_owner_id,
            mode="lan" if use_lan else "relay", status="starting")
        asyncio.create_task(transfer_log.watch_and_record(store, tid))
    except Exception:
        log.exception("record_transfer failed")
    if use_lan:
        await _push_then_finish(row["src_device_id"], {
            "transfer_id": tid, "token": token,
            "hosts": [dmeta["lan_address"]], "port": dmeta["lan_port"],
            "path": row["src_path"]}, tid)
    else:
        transfers.listen(
            tid, lambda env: lan_transfers.observe(
                tid, env.type.value, env.payload))
        await _relay_transfer(row["src_device_id"], row["dst_device_id"], tid,
                              row["src_path"], row["name"], owner_dst=dst_owned,
                              dst_path=row.get("dst_path"))
    s = lan_transfers.get(tid)
    ok = s is not None and s["status"] == "done"
    try:
        await store.finish_pending_send(
            row["id"], ok, None if ok else (s or {}).get("error"))
    except Exception:
        log.exception("finish_pending_send failed")
    if ok:
        try:
            await log_activity(store, row["owner_id"], "file.send_delivered",
                               device_id=row["src_device_id"],
                               target=row["src_path"],
                               metadata={"receiver_device": row["dst_device_id"]})
        except Exception:
            pass
