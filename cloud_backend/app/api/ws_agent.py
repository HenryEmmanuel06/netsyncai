"""Agent WebSocket endpoint — the persistent agent-initiated link.

Handshake: agent connects → sends Envelope(agent.hello) with device_id +
credential within 10s → verified → session opens, device goes online.
Then: agent pings (heartbeat) and can send presence.update; the server
may push command.dispatch (Phase 3+). Any disconnect → device offline.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app.api.deps import get_device_store
from app.networking.connections import manager
from app.networking import transfers
from app.orchestration import dispatcher
from app.schemas.devices import DeviceResponse
from app.services.activity import log_activity
from app.services.device_registry import DeviceNotFound, DeviceStore
from app.protocol import (
    AgentHello,
    CommandDispatch,
    Envelope,
    ErrorPayload,
    MessageType,
    PresenceUpdate,
)

log = logging.getLogger("netsync.ws_agent")

router = APIRouter()

HELLO_TIMEOUT = 10.0


def _env(msg_type: MessageType, payload: dict) -> str:
    return Envelope(type=msg_type, payload=payload).model_dump_json()


def _resolve_binary(data: bytes) -> None:
    """Binary command result: b"NSB1" + 4-byte header length + JSON
    payload + raw bytes (screen frames skip base64 this way). The bytes
    land in result["jpeg_bytes"]."""
    if len(data) < 8 or data[:4] != b"NSB1":
        log.warning("dropping unknown binary frame (%d bytes)", len(data))
        return
    n = int.from_bytes(data[4:8], "big")
    payload = json.loads(data[8:8 + n])
    if isinstance(payload.get("result"), dict):
        payload["result"]["jpeg_bytes"] = data[8 + n:]
    dispatcher.resolve(payload.get("step_id", ""), payload)


async def _reconcile_shares(store: DeviceStore, device: DeviceResponse) -> None:
    """On connect: drop cloud shares whose roots the agent no longer has.

    Covers folders removed while the device was offline (or by older app
    versions) — the cloud must not ghost-share what the agent won't serve.
    Runs as a task: dispatch results resolve inside the socket read loop.
    """
    try:
        res = await dispatcher.dispatch(
            device.id, "list_folders", {}, timeout=15)
    except Exception as exc:
        log.debug("share reconcile skipped for %s: %s", device.id, exc)
        return
    live = {
        f.get("path", "").replace("/", "\\").lower().rstrip("\\")
        for f in res.get("folders", [])
    }
    for s in await store.list_shares_owned(device.owner_id):
        if s["device_id"] != device.id:
            continue
        if s["root_path"].replace("/", "\\").lower().rstrip("\\") in live:
            continue
        try:
            n = await store.delete_shares_for_root(
                device.owner_id, device.id, s["root_path"])
            if n:
                log.info("reconciled %d ghost share(s) at %s on %s",
                         n, s["root_path"], device.id)
        except Exception:
            log.warning("could not reconcile share %s", s.get("id"))


async def _close(ws: WebSocket, code: int, error_code: str, message: str) -> None:
    try:
        await ws.send_text(_env(
            MessageType.ERROR,
            ErrorPayload(code=error_code, message=message).model_dump(),
        ))
    finally:
        await ws.close(code=code)


@router.websocket("/ws/agent")
async def agent_socket(
    ws: WebSocket,
    store: DeviceStore = Depends(get_device_store),
) -> None:
    await ws.accept()
    device: DeviceResponse | None = None
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=HELLO_TIMEOUT)
        env = Envelope.model_validate_json(raw)
        if env.type is not MessageType.AGENT_HELLO:
            await _close(ws, 4400, "protocol_error", "first message must be agent.hello")
            return
        hello = AgentHello.model_validate(env.payload)

        try:
            device = await store.get_device_by_id(hello.device_id)
        except DeviceNotFound:
            await _close(ws, 4401, "auth_failed", "unknown device")
            return
        if device.revoked_at is not None:
            await _close(ws, 4403, "revoked", "device has been revoked")
            return
        if not await store.verify_device_credential(hello.device_id, hello.device_credential):
            await _close(ws, 4401, "auth_failed", "invalid device credential")
            return

        # the public IP decides LAN eligibility: two agents behind the same
        # NAT (office / hotspot) share it. Render proxies the socket, so the
        # real client address rides in x-forwarded-for.
        public_ip = (ws.headers.get("x-forwarded-for") or "").split(",")[0].strip() \
            or (ws.client.host if ws.client else "")
        # bind before marking online: a previous socket for this device may
        # still be tearing down (proxy flap, deploy) — its cleanup must find
        # this socket already registered so it can't evict it or re-mark
        # the device offline
        superseded = manager.register(device.id, ws, meta={
            "public_ip": public_ip,
            "lan_address": hello.lan_address,
            "lan_port": hello.lan_port,
        })
        if superseded is not None:
            try:
                await superseded.close(code=1012)  # replaced by a newer session
            except Exception:
                pass
        await store.agent_connected(
            device.id, hello.status.value, hello.agent_version,
            hello.lan_address, hello.lan_port, machine_id=hello.machine_id,
        )
        await ws.send_text(_env(MessageType.PONG, {"session": "ready"}))
        log.info("device %s connected (%s)", device.id, device.name)
        await log_activity(store, device.owner_id, "device.online",
                           device_id=device.id, target=device.name)

        # prune share records for roots the agent no longer shares
        asyncio.create_task(_reconcile_shares(store, device))

        # deliver any sends queued while this device was offline — rows
        # only move once BOTH endpoints are connected
        from app.api.queued_sends import flush_pending_sends
        asyncio.create_task(flush_pending_sends(store, device.id))

        # re-issue active sync sessions — agents drop watchers on disconnect
        for s in await store.get_active_syncs_for_device(device.id):
            try:
                await manager.send(device.id, _env(
                    MessageType.COMMAND_DISPATCH,
                    CommandDispatch(
                        task_id="sync-rejoin", step_id=str(uuid.uuid4()),
                        tool="start_sync", args=s,
                    ).model_dump(),
                ))
            except Exception:
                pass

        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(msg.get("code", 1000))
            if msg.get("bytes") is not None:
                _resolve_binary(msg["bytes"])
                continue
            raw = msg["text"]
            env = Envelope.model_validate_json(raw)
            if env.type is MessageType.PING:
                await ws.send_text(_env(MessageType.PONG, {}))
            elif env.type is MessageType.PRESENCE_UPDATE:
                upd = PresenceUpdate.model_validate(env.payload)
                await store.set_status(device.owner_id, device.id, upd.status.value)
            elif env.type is MessageType.COMMAND_RESULT:
                dispatcher.resolve(
                    env.payload.get("step_id", ""), env.payload
                )
            elif env.type in (
                MessageType.TRANSFER_BEGIN,
                MessageType.TRANSFER_CHUNK,
                MessageType.TRANSFER_END,
                MessageType.TRANSFER_ABORT,
            ):
                await transfers.route(env, raw)
            elif env.type is MessageType.LAN_PROGRESS:
                from app.services import lan_transfers
                lan_transfers.progress(env.payload)
            elif env.type is MessageType.SYNC_EVENT:
                # relay to every other participant device in the session
                for p in await store.get_sync_participants(env.payload["session_id"]):
                    if p["device_id"] != env.payload["from_device"]:
                        await manager.send(p["device_id"], raw)
            elif env.type is MessageType.SCREEN_RESPOND:
                # tray Allow/Deny from the machine being watched — the
                # device's owner must match the session owner (the store
                # method enforces it, so spoofing another device fails)
                from app.api.screenshare import SESSION_TTL_S
                await store.respond_screen_session(
                    device.owner_id,
                    str(env.payload.get("session_id", "")),
                    bool(env.payload.get("approve")),
                    SESSION_TTL_S)
            elif env.type is MessageType.SYNC_REQUEST:
                await manager.send(env.payload["origin_device"], raw)
            else:
                await ws.send_text(_env(
                    MessageType.ERROR,
                    ErrorPayload(
                        code="unsupported_type",
                        message=f"unhandled message type {env.type}",
                    ).model_dump(),
                ))

    except WebSocketDisconnect:
        pass
    except (asyncio.TimeoutError, json.JSONDecodeError, ValueError):
        await _close(ws, 4400, "protocol_error", "invalid handshake")
    finally:
        # only mark offline when this socket was still the live binding —
        # a superseded handler cleaning up must not flip the newer session
        if device is not None and manager.unregister(device.id, ws):
            await store.agent_disconnected(device.id)
            log.info("device %s disconnected", device.id)
            await log_activity(store, device.owner_id, "device.offline",
                               device_id=device.id, target=device.name)
