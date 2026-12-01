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
from app.api.files import _authorize, _map_errors
from app.errors import http_404
from app.orchestration import dispatcher
from app.orchestration.dispatcher import (
    CommandFailed,
    CommandTimeout,
    DeviceOffline,
)
from app.networking.connections import manager
from app.protocol import PERM_DOWNLOAD
from app.schemas.files import PathRequest
from app.security.jwt import AuthContext
from app.services import lan_transfers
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

    lan_transfers.create(
        transfer_id, auth.user_id, device_id, rdev.id, rdev.name, body.path, name,
    )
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
    }
