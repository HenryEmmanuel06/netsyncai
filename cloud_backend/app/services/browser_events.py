"""In-process browser event bus — one SSE queue per logged-in user.

REST is pull-only, so anything that must reach a dashboard *immediately*
(screen-share consent, session ends, later: chat pings, transfer done)
goes through /api/v1/events. Agents have websockets; browsers get this.
"""

import asyncio
import logging
from collections import defaultdict

log = logging.getLogger("netsync.events")

_subs: dict[str, set[asyncio.Queue]] = defaultdict(set)


def subscribe(user_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    _subs[user_id].add(q)
    return q


def unsubscribe(user_id: str, q: asyncio.Queue) -> None:
    _subs[user_id].discard(q)
    if not _subs[user_id]:
        _subs.pop(user_id, None)


def notify(user_id: str, kind: str, payload: dict | None = None) -> None:
    """Fire-and-forget — a full queue just drops the event; the client
    also polls as a backstop so nothing important is lost."""
    for q in list(_subs.get(user_id, ())):
        try:
            q.put_nowait({"type": kind, **(payload or {})})
        except asyncio.QueueFull:
            log.warning("dropping %s for %s — queue full", kind, user_id)
