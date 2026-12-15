"""Background automation scheduler — a lightweight in-process loop that
runs due schedules through the same plan-execution path as /ai/task.

One coordinator instance owns it; a multi-replica deploy would want the
due-scan marked (a `claim` column or advisory lock) before scaling out.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.scheduler")

SWEEP_SECONDS = 30
_task: asyncio.Task | None = None


def start(store: DeviceStore) -> None:
    global _task
    if _task is None:
        _task = asyncio.create_task(_loop(store))
        log.info("automation scheduler started (sweep every %ds)", SWEEP_SECONDS)


async def _loop(store: DeviceStore) -> None:
    sweeps = 0
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await run_due(store)
        except Exception:
            log.exception("scheduler pass failed")
        # every ~10min: fail transfer rows whose live session is gone —
        # a restart leaves them showing "ongoing" forever
        sweeps += 1
        if sweeps >= 20:
            sweeps = 0
            try:
                from app.services import lan_transfers
                n = await store.fail_stale_transfers(
                    900, lan_transfers.live_ids())
                if n:
                    log.info("marked %d interrupted transfers as failed", n)
            except Exception:
                log.exception("stale-transfer reconcile failed")


async def run_due(store: DeviceStore) -> int:
    """Run every enabled schedule past its next_run_at. Returns how many
    fired — each runs the stored plan through the shared executor."""
    from app.api.ai import _execute_steps, _plan_context
    from app.ai.planner import PlanStep

    rows = await store.due_schedules()
    fired = 0
    for row in rows:
        try:
            devices, by_name, colleague_ids, _n, _d = await _plan_context(
                store, row["owner_id"])
            steps = [PlanStep(**s) for s in row["plan"]]
            out = await _execute_steps(
                store, row["owner_id"], steps, devices, by_name, colleague_ids)
            ok = bool(out) and all(s.ok for s in out)
            result = "ok" if ok else (
                "; ".join(
                    (s.error or "failed") for s in out if not s.ok)[:300]
                or "no steps ran")
        except Exception as exc:
            log.exception("schedule %s crashed", row.get("id"))
            ok = False
            result = f"{type(exc).__name__}: {exc}"[:300]
        next_at = (datetime.now(timezone.utc)
                   + timedelta(minutes=row["interval_minutes"])).isoformat()
        try:
            await store.update_schedule_after_run(row["id"], next_at, result)
        except Exception:
            log.exception("schedule %s post-run update failed", row.get("id"))
        try:
            from app.services.activity import log_activity
            await log_activity(
                store, row["owner_id"],
                "automation.ran" if ok else "automation.failed",
                target=row["prompt"][:200], metadata={"result": result})
        except Exception:
            pass
        fired += 1
    return fired
