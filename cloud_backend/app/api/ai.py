"""AI task endpoint: prompt → validated plan → (optionally) executed.

Two-call flow for destructive plans: first call returns the plan with
needs_confirmation=true; the client re-submits with confirm=true to run
it. Read-only plans execute immediately.

@-mentions: the client resolves @refs to concrete entities (device,
folder, file — with the caller's access level) and the planner sees them
as ground truth. Steps are still permission-checked here: on a colleague's
device every path arg must sit under a share granted to the caller, and
write ops need the matching bit — "viewer" grants get a clear refusal.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from app.ai.planner import PlanError, generate_plan, needs_confirmation
from app.api.deps import current_auth, get_device_store
from app.errors import http_422
from app.orchestration.dispatcher import (
    CommandFailed,
    CommandTimeout,
    DeviceOffline,
    dispatch,
)
from app.protocol import (
    PERM_BROWSE, PERM_CREATE_FOLDER, PERM_DELETE, PERM_DOWNLOAD, PERM_MOVE,
    PERM_RENAME, PERM_START_SYNC, PERM_UPLOAD,
)
from app.schemas.ai import PlanStepOut, TaskRequest, TaskResponse
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.ai")
router = APIRouter(prefix="/ai", tags=["ai"])

# permission bit each path arg needs when the step targets a COLLEAGUE's
# device (own devices skip this — the agent's own ACLs apply there)
STEP_PATH_PERMS: dict[str, dict[str, int]] = {
    "browse_folder": {"path": PERM_BROWSE},
    "download_file": {"path": PERM_DOWNLOAD},
    "rename_file": {"path": PERM_RENAME},
    "move_file": {"src": PERM_MOVE, "dst": PERM_MOVE},
    "copy_file": {"src": PERM_DOWNLOAD, "dst": PERM_UPLOAD},
    "delete_file": {"path": PERM_DELETE},
    "create_folder": {"path": PERM_CREATE_FOLDER},
    "start_sync": {"root": PERM_START_SYNC},
}
SYNC_CONTROL = {"start_sync", "pause_sync", "resume_sync", "stop_sync"}


def _role_label(bits: int) -> str:
    if bits & PERM_START_SYNC:
        return "manager"
    if bits & (PERM_UPLOAD | PERM_RENAME | PERM_MOVE | PERM_DELETE):
        return "editor"
    return "viewer"


def _under(path: str, root: str) -> bool:
    p = path.replace("/", "\\").lower().rstrip("\\")
    r = root.replace("/", "\\").lower().rstrip("\\")
    return p == r or p.startswith(r + "\\")


async def _check_step_permissions(
    store: DeviceStore, user_id: str, step, device_id: str,
    colleague_ids: set[str],
) -> tuple[str | None, list[dict]]:
    """(error_text, granted_roots) — error when a step on a colleague's
    device exceeds the caller's grants; roots are also used to scope the
    step's results afterwards."""
    if device_id not in colleague_ids:
        return None, []
    roots = await store.granted_roots(user_id, device_id)
    if not roots:
        return (f"nothing on '{step.device or 'that device'}' is shared "
                "with you"), roots
    if step.tool in SYNC_CONTROL:
        return "sync control is only available on your own computers", roots
    for arg, bit in STEP_PATH_PERMS.get(step.tool, {}).items():
        path = step.args.get(arg)
        if not path:
            continue
        bits = await store.effective_permissions(user_id, device_id, path)
        if bits & bit:
            continue
        if bits:
            return (f"you don't have editor access to this folder "
                    f"(your role: {_role_label(bits)}) — ask the owner "
                    "to upgrade you"), roots
        return ("you don't have access to that path — it isn't inside a "
                "folder shared with you"), roots
    return None, roots


def _scope_to_grants(result, tool: str, roots: list[dict]):
    """On a colleague's device the agent answers from its whole index —
    cut results down to roots actually shared with the caller."""
    if not isinstance(result, dict) or not roots:
        return result
    if tool == "search_files":
        result = dict(result)
        result["results"] = [
            r for r in result.get("results", [])
            if any(_under(r.get("path", ""), s["root_path"]) for s in roots)
        ]
    elif tool == "browse_folder" and result.get("roots"):
        result = dict(result)
        result["roots"] = [
            r for r in result["roots"]
            if any(_under(r.get("path", ""), s["root_path"]) for s in roots)
        ]
    return result


@router.post("/task", response_model=TaskResponse)
async def run_task(
    req: TaskRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    devices = [d for d in await store.list_devices(auth.user_id) if not d.revoked_at]
    by_name = {d.name.lower(): d.id for d in devices}

    # colleague computers reachable through shares granted to the caller —
    # "@uche" resolves to uche's device just like "@my-pc" resolves to mine
    grants = await store.list_shares_granted(auth.user_id)
    colleague_ids: set[str] = set()
    colleague_names: set[str] = set()
    for s in grants:
        if not (s["permissions"] & PERM_BROWSE):
            continue
        colleague_ids.add(s["device_id"])
        if s.get("device_name"):
            colleague_names.add(s["device_name"])
            by_name.setdefault(s["device_name"].lower(), s["device_id"])

    try:
        plan = await generate_plan(
            req.prompt,
            [d.name for d in devices],
            sorted(colleague_names),
            [m.model_dump() for m in req.mentions],
        )
    except PlanError as exc:
        raise http_422(str(exc))

    destructive = needs_confirmation(plan)
    execute = not destructive or req.confirm
    if destructive and not req.confirm:
        return TaskResponse(
            summary=plan.summary, needs_confirmation=True, executed=False,
            steps=[PlanStepOut(device=s.device, tool=s.tool, args=s.args,
                               description=s.description) for s in plan.steps],
        )

    out: list[PlanStepOut] = []
    for step in plan.steps:
        device_id = (
            by_name.get(step.device.lower()) if step.device
            else (devices[0].id if devices else None)
        )
        entry = PlanStepOut(device=step.device, tool=step.tool,
                            args=step.args, description=step.description)
        if device_id is None:
            entry.ok, entry.error = False, "no matching device"
            out.append(entry)
            break
        denial, roots = await _check_step_permissions(
            store, auth.user_id, step, device_id, colleague_ids)
        if denial:
            entry.ok, entry.error = False, denial
            out.append(entry)
            break
        try:
            entry.result = await dispatch(device_id, step.tool, step.args, timeout=60)
            entry.result = _scope_to_grants(entry.result, step.tool, roots)
            entry.ok = True
        except (DeviceOffline, CommandTimeout, CommandFailed) as exc:
            entry.ok = False
            entry.error = getattr(exc, "error", str(exc))
            out.append(entry)
            break  # stop the chain on first failure
        out.append(entry)

    await log_activity(store, auth.user_id, "ai.task", target=req.prompt[:200],
                       metadata={"steps": len(out),
                                 "ok": all(s.ok for s in out) if out else False})
    return TaskResponse(
        summary=plan.summary,
        needs_confirmation=destructive,
        executed=execute,
        steps=out,
    )
