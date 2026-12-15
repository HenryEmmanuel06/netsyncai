"""LAN-direct transfer sessions (process-local).

When two agents share a public IP — same office NAT, same hotspot — file
bytes can flow directly between them over the LAN instead of hairpinning
through this relay. The cloud's role is purely orchestration: it authenticates
both agents, issues the single-use transfer token, and tracks progress for
the dashboard. It never sees the file bytes.

Sessions are in-memory like the command dispatcher — they are ephemeral by
nature (a transfer either finishes in minutes or fails).
"""

from __future__ import annotations

import time

SESSION_TTL = 3600.0

# transfer_id -> session row
_sessions: dict[str, dict] = {}


def _purge() -> None:
    now = time.time()
    for tid in [t for t, s in _sessions.items()
                if now - s["created"] > SESSION_TTL]:
        _sessions.pop(tid, None)


def create(transfer_id: str, user_id: str, device_id: str, receiver_device_id: str,
           receiver_name: str, path: str, name: str, mode: str = "lan") -> dict:
    _purge()
    _sessions[transfer_id] = {
        "transfer_id": transfer_id,
        "user_id": user_id,
        "device_id": device_id,
        "receiver_device_id": receiver_device_id,
        "receiver_name": receiver_name,
        "path": path,
        "name": name,
        "mode": mode,              # "lan" (direct) or "relay" (through the cloud)
        "size": 0,
        "received": 0,
        "status": "starting",      # starting → active → done | failed
        "error": None,
        "created": time.time(),
    }
    return _sessions[transfer_id]


def observe(transfer_id: str, env_type: str, payload: dict) -> None:
    """Progress for relayed transfers — the coordinator sees every chunk."""
    s = _sessions.get(transfer_id)
    if s is None:
        return
    if env_type == "transfer.begin":
        s["size"] = int(payload.get("size") or 0)
        if payload.get("name"):
            s["name"] = payload["name"]
    elif env_type == "transfer.chunk":
        # base64 inflates by 4/3 — close enough for a progress bar
        s["received"] += (len(payload.get("data", "")) * 3) // 4
        if s["status"] == "starting":
            s["status"] = "active"


def get(transfer_id: str) -> dict | None:
    _purge()
    return _sessions.get(transfer_id)


def live_ids() -> set[str]:
    """Ids this process is still tracking — the stale-history reconciler
    must not mark these as failed."""
    _purge()
    return set(_sessions)


def progress(payload: dict) -> None:
    """lan.progress envelope from the receiving agent."""
    s = _sessions.get(str(payload.get("transfer_id", "")))
    if s is None:
        return
    s["received"] = int(payload.get("received") or 0)
    s["size"] = int(payload.get("size") or s["size"])
    if payload.get("name"):
        s["name"] = payload["name"]
    if payload.get("error"):
        s["status"] = "failed"
        s["error"] = str(payload["error"])
    elif payload.get("done"):
        s["status"] = "done"
    elif s["received"] > 0:
        s["status"] = "active"


def finish(transfer_id: str, ok: bool, error: str | None = None) -> None:
    """Terminal state from the sender's command result."""
    s = _sessions.get(transfer_id)
    if s is None or s["status"] in ("done", "failed"):
        return
    if ok:
        # the receiver's final progress report may lag the sender's result
        # by a moment — trust the sender's completion either way
        s["status"] = "done"
        if s["size"] and s["received"] < s["size"]:
            s["received"] = s["size"]
    else:
        s["status"] = "failed"
        s["error"] = error or "direct transfer failed"
