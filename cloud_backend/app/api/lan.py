"""LAN-direct transfer orchestration.

When the requesting user has an online agent on the SAME LAN as the target
agent (both behind the same public IP — office NAT or hotspot), file bytes
flow directly between the two machines instead of through this relay:

- no internet data is consumed on either side
- LAN speeds (typically 10-50x the office uplink)

The cloud only orchestrates: permission checks, a single-use token issued
to both agents over their encrypted sessions, and progress tracking. The
file bytes never touch the server. Any failure or ineligibility falls back
to the normal relay download — the client decides.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid

from fastapi import APIRouter, Depends

from app.api.deps import current_auth, get_device_store
from app.api.files import _authorize, _map_errors, _owner_args
from app.errors import http_403, http_404
from app.orchestration import dispatcher
from app.orchestration.dispatcher import (
    CommandFailed,
    CommandTimeout,
    DeviceOffline,
)
from app.networking import transfers
from app.networking.connections import manager
from app.protocol import PERM_DOWNLOAD, PERM_UPLOAD
from app.schemas.files import PathRequest
from app.security.jwt import AuthContext
from app.services import lan_transfers
from app.services import transfer_log
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.lan")
router = APIRouter(tags=["lan"])

LAN_PUSH_TIMEOUT = 3600.0   # LAN is fast; the ceiling is only a safety net


def _basename(p: str) -> str:
    return p.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "download"


def _lan_capable(device_id: str) -> dict | None:
    """Live connection facts for a device — only when it is online AND
    reported a LAN listener."""
    if not manager.is_connected(device_id):
        return None
    meta = manager.meta(device_id)
    if not meta.get("lan_address") or not meta.get("lan_port") or not meta.get("public_ip"):
        return None
    return meta


async def _push_then_finish(source_device: str, args: dict, transfer_id: str) -> None:
    try:
        await dispatcher.dispatch(
            source_device, "lan_push", args, timeout=LAN_PUSH_TIMEOUT)
        lan_transfers.finish(transfer_id, ok=True)
    except (CommandFailed, CommandTimeout, DeviceOffline) as exc:
        lan_transfers.finish(transfer_id, ok=False,
                             error=getattr(exc, "error", str(exc)))
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("lan push task crashed")
        lan_transfers.finish(transfer_id, ok=False, error=str(exc))


@router.post("/devices/{device_id}/lan-download")
@_map_errors
async def lan_download(
    device_id: str,
    body: PathRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Try to start a direct machine-to-machine transfer. Returns
    {"mode": "relay"} when impossible — the client then downloads through
    the cloud relay as usual."""
    await _authorize(device_id, auth, store, body.path, PERM_DOWNLOAD)
    relay = {"mode": "relay"}

    target = _lan_capable(device_id)
    if target is None:
        return relay

    # the requester's own online devices on the same LAN — the file lands
    # in that machine's Downloads folder
    receiver = None
    for dev in await store.list_devices(auth.user_id):
        if dev.id == device_id or dev.revoked_at is not None:
            continue
        meta = _lan_capable(dev.id)
        if meta is None:
            continue
        if meta["public_ip"] == target["public_ip"]:
            receiver = (dev, meta)
            break
    if receiver is None:
        return relay

    rdev, rmeta = receiver
    transfer_id = str(uuid.uuid4())
    token = secrets.token_hex(32)
    name = _basename(body.path)

    # receiver must be expecting the push before the sender dials —
    # an old agent without LAN support fails here and we fall back
    try:
        await dispatcher.dispatch(
            rdev.id, "lan_receive",
            {"transfer_id": transfer_id, "token": token},
            timeout=10,
        )
    except (CommandFailed, CommandTimeout, DeviceOffline):
        return relay

    src_name = None
    try:
        src_name = (await store.get_device(auth.user_id, device_id)).name
    except Exception:
        pass
    lan_transfers.create(
        transfer_id, auth.user_id, device_id, rdev.id, rdev.name, body.path, name,
    )
    await store.record_transfer(
        transfer_id, auth.user_id, name, src_device_id=device_id,
        src_name=src_name,
        dst_device_id=rdev.id, dst_name=rdev.name,
        dst_owner_id=rdev.owner_id, mode="lan",
        status="starting")
    asyncio.create_task(transfer_log.watch_and_record(store, transfer_id))
    asyncio.create_task(_push_then_finish(device_id, {
        "transfer_id": transfer_id,
        "token": token,
        "hosts": [rmeta["lan_address"]],
        "port": rmeta["lan_port"],
        "path": body.path,
    }, transfer_id))
    await log_activity(store, auth.user_id, "file.lan_download",
                       device_id=device_id, target=body.path,
                       metadata={"receiver": rdev.name})
    return {
        "mode": "lan",
        "transfer_id": transfer_id,
        "name": name,
        "receiver_device": rdev.name,
    }


@router.get("/lan-transfers/{transfer_id}")
async def lan_transfer_status(
    transfer_id: str,
    auth: AuthContext = Depends(current_auth),
):
    """Progress snapshot for the polling client."""
    s = lan_transfers.get(transfer_id)
    if s is None or s["user_id"] != auth.user_id:
        raise http_404("transfer not found")
    return {
        "transfer_id": s["transfer_id"],
        "name": s["name"],
        "size": s["size"],
        "received": s["received"],
        "status": s["status"],
        "error": s["error"],
        "receiver_name": s["receiver_name"],
        "mode": s.get("mode", "lan"),
    }


# ── save-to-PC destinations & orchestration ─────────────────────────────────

async def _receivers_for(device_id: str, auth: AuthContext, store: DeviceStore):
    """The user's own online devices that could receive a file from
    `device_id` — excluding the source itself, since a machine pulling its
    own file back onto itself is meaningless. Each row carries whether the
    direct LAN path is available right now."""
    target_meta = manager.meta(device_id) if manager.is_connected(device_id) else {}
    out = []
    for dev in await store.list_devices(auth.user_id):
        if dev.id == device_id or dev.revoked_at is not None:
            continue
        if not manager.is_connected(dev.id):
            # offline receivers are still listed — sends to them get
            # queued and delivered when they come back online
            out.append({"device_id": dev.id, "name": dev.name,
                        "lan": False, "offline": True,
                        "agent_version": dev.agent_version})
            continue
        meta = manager.meta(dev.id)
        lan = bool(
            meta.get("lan_address") and meta.get("lan_port")
            and target_meta.get("public_ip")
            and meta.get("public_ip") == target_meta["public_ip"]
        )
        out.append({
            "device_id": dev.id,
            "name": dev.name,
            "lan": lan,
            "agent_version": dev.agent_version,
        })

    # colleague devices reachable through folders shared TO the caller
    # with editor access — each shared root is a destination (sends to
    # an offline one queue and deliver when it comes back online)
    for s in await store.list_shares_granted(auth.user_id):
        if not (s["permissions"] & PERM_UPLOAD):
            continue
        online = manager.is_connected(s["device_id"])
        try:
            dev = await store.get_device_by_id(s["device_id"])
            if (await store.get_preferences(dev.owner_id)).get("hide_presence"):
                online = False    # invisible mode — show offline to senders
        except Exception:
            pass
        out.append({
            "device_id": s["device_id"],
            "name": f"{s.get('device_name') or s['label']} → "
                    f"{_basename(s['root_path'])}",
            "lan": False,
            "shared": True,
            "root_path": s["root_path"],
            "offline": not online,
        })
    return out


@router.get("/devices/{device_id}/download-destinations")
@_map_errors
async def download_destinations(
    device_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Where a download could be saved: the user's online PCs, each flagged
    with whether a direct LAN transfer (no internet data) is possible."""
    return {"receivers": await _receivers_for(device_id, auth, store)}


async def _relay_transfer(source_device: str, receiver_id: str, transfer_id: str,
                          path: str, name: str,
                          *, owner_dst: bool = False,
                          dst_path: str | None = None) -> None:
    """Agent→agent through the cloud relay: the receiver waits on send_file
    while the source streams download_file with meta.dest_device set — the
    coordinator forwards every chunk straight to the receiver's socket.
    `owner_dst` marks the receive as an owner op (the requester owns the
    receiving machine — colleague destinations keep their access gating);
    `dst_path` routes the drop inside a colleague's shared folder instead
    of their Downloads directory."""
    try:
        recv = asyncio.create_task(dispatcher.dispatch(
            receiver_id, "send_file",
            _owner_args({"transfer_id": transfer_id,
                         "path": dst_path or name,
                         "name": name,
                         "to_downloads": dst_path is None}, owner_dst),
            timeout=LAN_PUSH_TIMEOUT))
        send = asyncio.create_task(dispatcher.dispatch(
            source_device, "download_file",
            {"transfer_id": transfer_id, "path": path, "dest_device": receiver_id},
            timeout=LAN_PUSH_TIMEOUT))
        results = await asyncio.gather(recv, send, return_exceptions=True)
        errors = [r for r in results if isinstance(r, Exception)]
        if errors:
            exc = errors[0]
            lan_transfers.finish(transfer_id, ok=False,
                                 error=getattr(exc, "error", str(exc)))
        else:
            lan_transfers.finish(transfer_id, ok=True)
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("relay transfer task crashed")
        lan_transfers.finish(transfer_id, ok=False, error=str(exc))
    finally:
        transfers.unlisten(transfer_id)


class TransferToRequest(PathRequest):
    receiver_device_id: str
    dest_path: str | None = None    # shared-root dir on a colleague PC


@router.post("/devices/{device_id}/transfer-to")
@_map_errors
async def transfer_to(
    device_id: str,
    body: TransferToRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Save a remote file onto one of the user's own PCs. Direct LAN when
    both ends share a network; otherwise the cloud relays agent→agent. The
    file lands in the receiver's Downloads folder either way. An offline
    receiver queues the send — it delivers when the machine comes back."""
    await _authorize(device_id, auth, store, body.path, PERM_DOWNLOAD)

    receivers = await _receivers_for(device_id, auth, store)
    receiver = next((r for r in receivers if r["device_id"] == body.receiver_device_id
                     and (r.get("root_path") or "") == (body.dest_path or "")), None)
    # fall back to any row for that device when dest_path isn't shared-rooted
    receiver = receiver or next((r for r in receivers
                                 if r["device_id"] == body.receiver_device_id
                                 and not r.get("shared")), None)
    if receiver is None:
        raise http_404("receiver is not one of your devices")

    transfer_id = str(uuid.uuid4())
    name = _basename(body.path)

    # history metadata — the receiver's account sees the incoming row too
    src_name = None
    dst_owner_id = None
    try:
        src_name = (await store.get_device(auth.user_id, device_id)).name
    except Exception:
        pass
    try:
        dst_owner_id = (
            await store.get_device_by_id(receiver["device_id"])).owner_id
    except Exception:
        pass

    # colleague destination — the send writes INSIDE the shared folder
    # (not Downloads) and keeps the recipient's share gating
    shared = bool(receiver.get("shared"))
    dst_path = None
    if shared:
        root = (body.dest_path or receiver["root_path"]).rstrip("/\\")
        dst_path = f"{root}/{name}"
        bits = await store.effective_permissions(
            auth.user_id, receiver["device_id"], dst_path)
        if not (bits & PERM_UPLOAD):
            raise http_403("you don't have editor access to that folder")

    if receiver.get("offline"):
        # park the send — an agent-connect flush delivers it later
        row = await store.queue_pending_send(
            auth.user_id, device_id, body.receiver_device_id,
            body.path, name, dst_path=dst_path)
        await log_activity(store, auth.user_id, "file.send_queued",
                           device_id=device_id, target=body.path,
                           metadata={"receiver": receiver["name"]})
        return {"mode": "queued", "queue_id": row["id"], "name": name,
                "receiver_device": receiver["name"]}

    if receiver["lan"] and not shared:
        # direct machine-to-machine — same dance as lan-download
        token = secrets.token_hex(32)
        rmeta = manager.meta(receiver["device_id"])
        try:
            await dispatcher.dispatch(
                receiver["device_id"], "lan_receive",
                {"transfer_id": transfer_id, "token": token}, timeout=10,
            )
        except (CommandFailed, CommandTimeout, DeviceOffline):
            receiver = {**receiver, "lan": False}   # fall through to relay
        else:
            lan_transfers.create(
                transfer_id, auth.user_id, device_id, receiver["device_id"],
                receiver["name"], body.path, name, mode="lan",
            )
            await store.record_transfer(
                transfer_id, auth.user_id, name, src_device_id=device_id,
                src_name=src_name,
                dst_device_id=receiver["device_id"], dst_name=receiver["name"],
                dst_owner_id=dst_owner_id,
                mode="lan", status="starting")
            asyncio.create_task(transfer_log.watch_and_record(store, transfer_id))
            asyncio.create_task(_push_then_finish(device_id, {
                "transfer_id": transfer_id,
                "token": token,
                "hosts": [rmeta["lan_address"]],
                "port": rmeta["lan_port"],
                "path": body.path,
            }, transfer_id))
            await log_activity(store, auth.user_id, "file.lan_download",
                               device_id=device_id, target=body.path,
                               metadata={"receiver": receiver["name"]})
            return {"mode": "lan", "transfer_id": transfer_id, "name": name,
                    "receiver_device": receiver["name"]}

    # cloud relay agent→agent — the coordinator watches chunks for progress
    lan_transfers.create(
        transfer_id, auth.user_id, device_id, receiver["device_id"],
        receiver["name"], body.path, name, mode="relay",
    )
    await store.record_transfer(
        transfer_id, auth.user_id, name, src_device_id=device_id,
        src_name=src_name,
        dst_device_id=receiver["device_id"], dst_name=receiver["name"],
        dst_owner_id=dst_owner_id,
        mode="relay", status="starting")
    asyncio.create_task(transfer_log.watch_and_record(store, transfer_id))
    transfers.listen(
        transfer_id,
        lambda env: lan_transfers.observe(transfer_id, env.type.value, env.payload),
    )
    asyncio.create_task(_relay_transfer(
        device_id, receiver["device_id"], transfer_id, body.path, name,
        owner_dst=not shared, dst_path=dst_path))
    await log_activity(store, auth.user_id, "file.relay_download",
                       device_id=device_id, target=body.path,
                       metadata={"receiver": receiver["name"]})
    return {"mode": "relay", "transfer_id": transfer_id, "name": name,
            "receiver_device": receiver["name"]}
