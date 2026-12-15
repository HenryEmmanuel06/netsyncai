"""Persist transfer lifecycle to transfer_history — the DB stores start
and terminal state; in-flight progress is merged from the live tracker
at read time, so the DB stays light (2 writes per transfer)."""

from __future__ import annotations

import asyncio
import logging

from app.services import lan_transfers
from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.transfer_log")


async def watch_and_record(store: DeviceStore, transfer_id: str) -> None:
    """Poll the in-memory tracker until the transfer reaches a terminal
    state, then persist it — runs as a fire-and-forget task next to the
    delivery task."""
    try:
        for _ in range(1200):                    # ~1h ceiling, matches LAN_PUSH_TIMEOUT
            s = lan_transfers.get(transfer_id)
            if s is None:
                # the in-memory session vanished (TTL purge / restart
                # boundary) — don't leave the row in "starting" forever
                await store.update_transfer(
                    transfer_id, status="failed",
                    error="transfer was interrupted")
                return
            if s["status"] in ("done", "failed"):
                await store.update_transfer(
                    transfer_id, status=s["status"],
                    received=s["received"], size=s["size"],
                    error=s["error"])
                return
            await asyncio.sleep(3)
    except Exception:
        log.exception("watch_and_record %s failed", transfer_id)
