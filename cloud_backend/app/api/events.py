"""Server-sent events — the browser's push channel.

One stream per user session; producers call browser_events.notify and
every open tab gets the event in well under a second. The 15s REST polls
stay as the backstop for anything the stream misses.
"""

import asyncio
import json
import logging

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.api.deps import current_auth
from app.security.jwt import AuthContext
from app.services import browser_events

log = logging.getLogger("netsync.events")
router = APIRouter(tags=["events"])

KEEPALIVE_S = 20


@router.get("/events")
async def stream_events(auth: AuthContext = Depends(current_auth)):
    q = browser_events.subscribe(auth.user_id)

    async def gen():
        try:
            # let the client reattach listeners before anything lands
            yield ": connected\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=KEEPALIVE_S)
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            browser_events.unsubscribe(auth.user_id, q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # stop any proxy from batching events
        },
    )
