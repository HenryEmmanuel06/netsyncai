"""Live agent connection registry (process-local).

Maps device_id -> active WebSocket so the orchestration layer can push
command.dispatch messages in Phase 3+. Durable state (sessions, status)
always goes to the store; this is only the live socket index.
"""

from __future__ import annotations

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self) -> None:
        self._sockets: dict[str, WebSocket] = {}
        self._meta: dict[str, dict] = {}

    def register(self, device_id: str, ws: WebSocket, meta: dict | None = None) -> WebSocket | None:
        """Bind the device to this socket. Returns the superseded socket (if
        any) so the caller can close it — the stale handler's cleanup then
        no-ops instead of unbinding the newer session."""
        old = self._sockets.get(device_id)
        self._sockets[device_id] = ws
        self._meta[device_id] = meta or {}
        return old if old is not ws else None

    def unregister(self, device_id: str, ws: WebSocket | None = None) -> bool:
        """Unbind the device. When `ws` is given it is only removed if it is
        still the live socket — a stale handler must not evict a newer
        connection. Returns True when a binding was actually removed."""
        if ws is not None and self._sockets.get(device_id) is not ws:
            return False
        removed = self._sockets.pop(device_id, None)
        if removed is not None:
            self._meta.pop(device_id, None)
        return removed is not None

    def is_connected(self, device_id: str) -> bool:
        return device_id in self._sockets

    def meta(self, device_id: str) -> dict:
        """Live connection facts — public_ip, lan_address, lan_port."""
        return self._meta.get(device_id, {})

    async def send(self, device_id: str, text: str) -> bool:
        ws = self._sockets.get(device_id)
        if ws is None:
            return False
        await ws.send_text(text)
        return True

    async def disconnect(self, device_id: str, code: int = 4403) -> None:
        """Force-close a device's socket (e.g. after revocation). The agent's
        reconnect is then rejected and it asks its user to pair again."""
        ws = self._sockets.pop(device_id, None)
        if ws is not None:
            try:
                await ws.close(code=code)
            except Exception:
                pass

    @property
    def connected_devices(self) -> list[str]:
        return list(self._sockets)


manager = ConnectionManager()
