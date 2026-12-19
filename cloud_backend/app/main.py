"""NetSync AI cloud coordination backend.

Phase 1: health, Supabase JWT auth, device registry.
Phase 2 adds: pairing, agent WebSocket (/ws/agent), presence.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    activity, admin, ai, automations, chats, clipboard, devices, files,
    events, folders, health, lan, me, pairing, queued_sends, screenshare,
    share_links, sharing, sync, webshare, ws_agent,
)
from app.core.config import settings

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # this process owns every agent socket — a (re)start proves all prior
    # connections died, so clear any presence the last process left behind
    from app.api.deps import get_device_store
    try:
        store = get_device_store()
        # every in-memory session died with the last process — any row
        # still "starting" was interrupted; mark it so it stops showing
        # as an ongoing transfer
        failed = await store.fail_stale_transfers(0, set())
        if failed:
            log.info("marked %d interrupted transfers as failed", failed)
        n = await store.reset_presence()
        if n:
            logging.getLogger("netsync").info(
                "reset %d stale online device(s) on startup", n)
    except Exception:
        logging.getLogger("netsync").warning(
            "presence reset failed", exc_info=True)
    # background loop: run scheduled AI automations when they come due
    from app.services import scheduler
    scheduler.start(get_device_store())
    # staged-send hygiene — expire overdue sends hourly + drop their files
    from app.api.webshare import sweep_expired
    async def _sweep():
        while True:
            try:
                n = await sweep_expired(get_device_store())
                if n:
                    log.info("expired %d staged web send(s)", n)
            except Exception:
                log.exception("web-send sweep failed")
            await asyncio.sleep(3600)
    sweep_task = asyncio.create_task(_sweep())
    yield
    sweep_task.cancel()


app = FastAPI(
    title="NetSync AI Coordinator",
    version="0.1.0",
    docs_url="/docs" if settings.debug else None,
    lifespan=lifespan,
)

@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    """Agents + the dashboard always get a JSON error body — a bare-text
    500 breaks the desktop pairing UI (it can't parse the response)."""
    logging.getLogger("netsync.api").exception("unhandled %s %s",
                                             request.method, request.url.path)
    return JSONResponse(status_code=500,
                        content={"detail": {"error": "internal error"}})


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # binary screen frames carry their metadata in this header
    expose_headers=["X-Frame-Meta"],
)

app.include_router(health.router)
app.include_router(devices.router, prefix="/api/v1")
app.include_router(pairing.router, prefix="/api/v1")
app.include_router(files.router, prefix="/api/v1")
app.include_router(lan.router, prefix="/api/v1")
app.include_router(sync.router, prefix="/api/v1")
app.include_router(ai.router, prefix="/api/v1")
app.include_router(sharing.router, prefix="/api/v1")
app.include_router(folders.router, prefix="/api/v1")
app.include_router(activity.router, prefix="/api/v1")
app.include_router(me.router, prefix="/api/v1")
app.include_router(clipboard.router, prefix="/api/v1")
app.include_router(chats.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")
app.include_router(queued_sends.router, prefix="/api/v1")
app.include_router(share_links.router, prefix="/api/v1")
app.include_router(screenshare.router, prefix="/api/v1")
app.include_router(events.router, prefix="/api/v1")
app.include_router(automations.router, prefix="/api/v1")
app.include_router(webshare.router, prefix="/api/v1")
app.include_router(ws_agent.router)
