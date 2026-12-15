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

import asyncio
import logging
import re
import time
import uuid
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Response

from app.ai.planner import (
    PlanError, dedupe_steps, generate_plan, needs_confirmation,
)
from app.api.deps import current_auth, get_device_store
from app.api.files import _guard_rename, _owner_args
from app.core.config import settings
from app.errors import http_404, http_422
from app.networking import transfers
from app.orchestration.dispatcher import (
    CommandFailed,
    CommandTimeout,
    DeviceOffline,
    dispatch,
)
from app.protocol import (
    PERM_BROWSE, PERM_CREATE_FOLDER, PERM_DELETE, PERM_DOWNLOAD, PERM_MOVE,
    PERM_RENAME, PERM_START_SYNC, PERM_UPLOAD,
    MessageType, TransferBegin,
)
from app.schemas.ai import PlanStepOut, TaskRequest, TaskResponse
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceStore

log = logging.getLogger("netsync.ai")
router = APIRouter(prefix="/ai", tags=["ai"])

TRANSFER_TIMEOUT = 300.0
# chat downloads ride through backend RAM — cap them; bigger files belong
# to the streaming Files-page download
MAX_CHAT_DOWNLOAD = 64 * 1024 * 1024
# transfer_id → (expires_at, user_id, filename, bytes); one-shot fetches
_chat_downloads: dict[str, tuple[float, str, str, bytes]] = {}
CHAT_DOWNLOAD_TTL = 15 * 60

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
    "compress_image": {"path": PERM_UPLOAD},
    "open_file": {"path": PERM_BROWSE},
    "convert_document": {"path": PERM_UPLOAD},   # writes the output next to the source
    "send_between": {"path": PERM_DOWNLOAD},     # source read; dest checked separately
    "start_sync": {"root": PERM_START_SYNC},
}
SYNC_CONTROL = {"start_sync", "pause_sync", "resume_sync", "stop_sync"}


_REF_RE = re.compile(r"\$(\d+|prev)\.(\w+)$")
# "$prev.results" / "$0.results" — batch ref: run the step once per
# hit an earlier search returned (copy/move every match)
_FAN_RE = re.compile(r"\$(\d+|prev)\.results$")


def _fan_key(args: dict) -> str | None:
    return next((k for k, v in args.items()
                 if isinstance(v, str) and _FAN_RE.fullmatch(v)), None)


def _match_device(by_name: dict[str, str], name: str) -> tuple[str | None, int]:
    """(device_id, candidate_count) — exact first, then a unique
    prefix/substring match: 'henry' resolves 'henry (2)' but not
    ambiguously between 'henry (2)' and 'henry (3)'."""
    low = re.sub(r"(^|\s)(the|my)\s+", " ", name.lower()).strip()
    low = re.sub(r"[’']s$", "", low).rstrip(".,!?")
    if low in by_name:
        return by_name[low], 1
    hits = [did for n, did in by_name.items() if low and (low in n or n.startswith(low))]
    if len(hits) == 1:
        return hits[0], 1
    # the model sometimes dumps its reasoning into `device` —
    # "uches laptop name is uche which is correct since…" — pick the
    # first device name that appears as a word inside the text
    best: tuple[int, str] | None = None
    for n, did in by_name.items():
        m = re.search(rf"\b{re.escape(n)}\b", low)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), did)
    if best:
        return best[1], 1
    return None, len(hits)


def _resolve_refs(args: dict, done: list[PlanStepOut]) -> dict:
    """"$prev.out_path" / "$0.sha256" pull a field out of an earlier step's
    result — lets a plan chain e.g. convert_document → download_file."""
    out = {}
    for k, v in args.items():
        if isinstance(v, str) and (m := _REF_RE.match(v)):
            idx = len(done) - 1 if m.group(1) == "prev" else int(m.group(1))
            src = done[idx].result if 0 <= idx < len(done) else None
            if not isinstance(src, dict) or src.get(m.group(2)) is None:
                raise PlanError(f"step {len(done)}: couldn't resolve {v}")
            v = src[m.group(2)]
        out[k] = v
    return out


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


async def _list_access(store: DeviceStore, user_id: str, device_id: str,
                       scope: str | None, colleague_ids: set[str]) -> dict:
    """People + roles on the caller's shared folders — server-side data,
    no agent round-trip. Grants belong to the owner, so on a colleague's
    device the honest answer is 'only the owner can see this'."""
    if device_id in colleague_ids:
        return {"people": [],
                "note": "only the folder's owner can see who has access"}
    people = []
    for s in await store.list_shares_owned(user_id):
        if device_id and s.get("device_id") not in (None, device_id):
            continue
        # a @folder mention scopes the listing; sub-paths and parents
        # both match the share that covers them
        if scope and not (_under(scope, s["root_path"])
                          or _under(s["root_path"], scope)):
            continue
        for g in await store.list_grants(s["id"]):
            bits = g.get("permissions_granted") or 0
            people.append({
                "email": (g.get("subject_email")
                          or g.get("subject_user_id") or "?"),
                "role": ("manager" if bits & PERM_START_SYNC else
                         "editor" if bits & PERM_UPLOAD else "viewer"),
                "folder": s.get("label") or s["root_path"]})
    return {"people": people}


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


async def _relay_file(src_id: str, dst_id: str, args: dict,
                      *, dst_owner: bool = False) -> dict:
    """Device→device copy: the source streams download_file chunks through
    the relay (meta.dest_device) while send_file on the target writes them.
    Chunks never sit in backend memory — pure forwarding."""
    tid = str(uuid.uuid4())
    name = args["path"].replace("\\", "/").rstrip("/").split("/")[-1]
    transfers.register(tid)
    recv = asyncio.create_task(dispatch(
        dst_id, "send_file",
        _owner_args({"path": args["dest_path"], "transfer_id": tid,
                     "name": name}, dst_owner),
        timeout=TRANSFER_TIMEOUT))
    send = asyncio.create_task(dispatch(
        src_id, "download_file",
        {"path": args["path"], "transfer_id": tid, "dest_device": dst_id},
        timeout=TRANSFER_TIMEOUT))
    try:
        _src_res, dst_res = await asyncio.gather(send, recv)
    finally:
        for t in (send, recv):
            if not t.done():
                t.cancel()
        transfers.unregister(tid)
    return {"bytes": dst_res.get("size"), "written_to": dst_res.get("written"),
            "sha256": dst_res.get("sha256")}


def _evict_downloads() -> None:
    now = time.time()
    for tid, (exp, *_rest) in list(_chat_downloads.items()):
        if exp < now:
            _chat_downloads.pop(tid, None)
    while len(_chat_downloads) > 20:            # memory bound
        _chat_downloads.pop(next(iter(_chat_downloads)))


async def _collect_chat_download(
    queue: asyncio.Queue, dispatch_task: asyncio.Task,
    transfer_id: str, user_id: str,
) -> dict:
    """Pull the agent's TRANSFER_* stream into a browser-fetchable buffer
    and hand the UI a one-shot URL — a chat reply can't stream bytes."""
    get_first = asyncio.ensure_future(queue.get())
    try:
        # a refused download (offline device, denied path) finishes the
        # dispatch with no transfer at all — race the queue against it or
        # we'd wait out the whole timeout on an empty queue
        done, _ = await asyncio.wait(
            {get_first, dispatch_task}, timeout=TRANSFER_TIMEOUT,
            return_when=asyncio.FIRST_COMPLETED)
        if not done:
            get_first.cancel()
            raise CommandTimeout()
        if dispatch_task in done:
            get_first.cancel()
            if dispatch_task.exception() is not None:
                raise dispatch_task.exception()
            raise CommandFailed("download failed — no transfer started")
        first = get_first.result()
        if first.type is not MessageType.TRANSFER_BEGIN:
            raise CommandFailed("download failed — the agent refused it")
        begin = TransferBegin.model_validate(first.payload)
        if begin.size and begin.size > MAX_CHAT_DOWNLOAD:
            raise CommandFailed(
                "file is too large to fetch through chat — "
                "use the Files page to download it")
        data = bytearray()
        while True:
            env = await asyncio.wait_for(queue.get(), TRANSFER_TIMEOUT)
            if env.type is MessageType.TRANSFER_CHUNK:
                data += transfers.decode_chunk(env)
            elif env.type is MessageType.TRANSFER_END:
                break
            elif env.type is MessageType.TRANSFER_ABORT:
                raise CommandFailed(
                    env.payload.get("reason") or "transfer aborted")
    except asyncio.TimeoutError as exc:
        raise CommandTimeout() from exc
    finally:
        transfers.unregister(transfer_id)
        try:
            await dispatch_task   # drain the agent's command.result
        except Exception:
            pass
    _evict_downloads()
    _chat_downloads[transfer_id] = (
        time.time() + CHAT_DOWNLOAD_TTL, user_id, begin.name, bytes(data))
    return {
        "download_url": f"/api/v1/ai/download/{transfer_id}",
        "name": begin.name,
        "size": len(data),
    }


@router.get("/download/{transfer_id}")
async def chat_download(
    transfer_id: str,
    auth: AuthContext = Depends(current_auth),
):
    item = _chat_downloads.pop(transfer_id, None)
    if item is None or item[1] != auth.user_id or item[0] < time.time():
        raise http_404("download expired")
    name = item[2].replace('"', "_")
    return Response(
        content=item[3],
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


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


async def _plan_context(store: DeviceStore, user_id: str):
    """Device/grant context a plan runs under — shared between the live
    /ai/task endpoint and scheduled automations (same user, same rules)."""
    devices = [d for d in await store.list_devices(user_id)
               if not d.revoked_at]
    by_name = {d.name.lower(): d.id for d in devices}

    # colleague computers reachable through shares granted to the caller —
    # "@uche" resolves to uche's device just like "@my-pc" resolves to mine
    grants = await store.list_shares_granted(user_id)
    colleague_ids: set[str] = set()
    colleague_names: set[str] = set()
    colleague_details: list[str] = []
    for s in grants:
        bits = s["permissions"]
        if not (bits & PERM_BROWSE):
            continue
        colleague_ids.add(s["device_id"])
        if s.get("device_name"):
            colleague_names.add(s["device_name"])
            by_name.setdefault(s["device_name"].lower(), s["device_id"])
        role = ("manager" if bits & PERM_START_SYNC else
                "editor" if bits & PERM_UPLOAD else "viewer")
        colleague_details.append(
            f"@{s['label']} on {s.get('device_name') or 'unknown'} "
            f"— your role: {role} ({s['root_path']})")
    return devices, by_name, colleague_ids, colleague_names, colleague_details


async def _execute_steps(
    store: DeviceStore, user_id: str, steps,
    devices: list, by_name: dict[str, str], colleague_ids: set[str],
) -> list[PlanStepOut]:
    """Run every plan step against its target device — permission-checked,
    fanned out on batch refs, stops at the first failure."""
    out: list[PlanStepOut] = []
    stop = False
    for step in steps:
        # expand the step into concrete device targets — an unnamed
        # get_device_status ("status of my devices") runs on every owned PC
        if step.device:
            did, n = _match_device(by_name, step.device)
            targets = [(did, step.device, n)]
        elif step.tool == "get_device_status" and devices:
            targets = [(d.id, d.name, 1) for d in devices]
        else:
            targets = [
                (devices[0].id, devices[0].name, 1) if devices
                else (None, None, 0)]
        for device_id, dev_name, n in targets:
            entry = PlanStepOut(device=dev_name or step.device, tool=step.tool,
                                args=step.args, description=step.description)
            try:
                # "$prev.results" / "$N.results" — batch ref: the step
                # runs once per hit an earlier search returned. Kept as
                # a literal here (it expands to a list of arg-sets, not
                # one path); each run is permission-checked + dispatched
                # in the fan branch below.
                fk = _fan_key(step.args)
                fan = None
                if fk:
                    mm = _FAN_RE.fullmatch(step.args[fk])
                    idx = (len(out) - 1 if mm.group(1) == "prev"
                           else int(mm.group(1)))
                    hits = ((out[idx].result or {}).get("results", [])
                            if 0 <= idx < len(out)
                            and isinstance(out[idx].result, dict) else [])
                    fan = [{**step.args, fk: h["path"]}
                           for h in hits if h.get("path")]
                # "$prev.out_path"-style refs resolve against earlier results —
                # before the permission check so it sees the real path
                if fan is None:
                    step.args = _resolve_refs(step.args, out)
                entry.args = step.args
            except PlanError as exc:
                entry.ok, entry.error = False, str(exc)
                out.append(entry)
                stop = True
                break
            if device_id is None:
                entry.ok, entry.error = False, (
                    f"'{step.device}' matches {n} devices — @mention the "
                    "exact one" if n else "no matching device")
                out.append(entry)
                stop = True
                break
            # batch steps are permission-checked per hit at dispatch
            denial, roots = ((None, []) if fan is not None
                             else await _check_step_permissions(
                                 store, user_id, step,
                                 device_id, colleague_ids))
            if denial:
                entry.ok, entry.error = False, denial
                out.append(entry)
                stop = True
                break
            try:
                if step.tool == "send_between":
                    dst_id, dn = _match_device(
                        by_name, step.args.get("dest_device", ""))
                    if dst_id is None:
                        raise CommandFailed(
                            f"destination '{step.args.get('dest_device')}' "
                            + ("matches multiple devices" if dn else "not found"))
                    if dst_id in colleague_ids:
                        bits = await store.effective_permissions(
                            auth.user_id, dst_id, step.args["dest_path"])
                        if not (bits & PERM_UPLOAD):
                            raise CommandFailed(
                                "you don't have editor access to the "
                                "destination folder" if bits else
                                "the destination isn't inside a folder "
                                "shared with you")
                    entry.result = await _relay_file(
                        device_id, dst_id, step.args,
                        dst_owner=dst_id not in colleague_ids)
                elif step.tool == "download_file":
                    # like the REST download: a transfer_id + queue ride
                    # along, but the bytes land in a one-shot chat link
                    # instead of an HTTP stream
                    tid = str(uuid.uuid4())
                    queue = transfers.register(tid)
                    task = asyncio.create_task(dispatch(
                        device_id, "download_file",
                        {**step.args, "transfer_id": tid},
                        timeout=TRANSFER_TIMEOUT))
                    entry.result = await _collect_chat_download(
                        queue, task, tid, user_id)
                elif step.tool == "list_access":
                    entry.result = await _list_access(
                        store, user_id, device_id,
                        step.args.get("path"), colleague_ids)
                else:
                    # path on search_files is a result-scope filter — the
                    # agent searches its whole index; we trim here.
                    # _exts/_ext_label are backend-only markers from the
                    # planner heal (category searches like "documents") —
                    # never sent to the agent; results are filtered here
                    args = _owner_args(
                        dict(step.args), device_id not in colleague_ids)
                    if step.tool == "rename_file":
                        args["new_name"] = _guard_rename(
                            args.get("path", ""), args.get("new_name", ""))
                        entry.args = args
                    if step.tool == "compress_image":
                        # key supplied for any authorized compress —
                        # destination gating stays enforced; TinyPNG
                        # parity for colleagues, not the weak fallback
                        args["api_key"] = settings.tinify_api_key
                    scope = (args.pop("path", None)
                             if step.tool == "search_files" else None)
                    exts = ({e.lower() for e in args.pop("_exts")}
                            if step.tool == "search_files"
                            and "_exts" in args else set())
                    if step.tool == "get_device_status":
                        # merge live session stats with system facts so
                        # the chat card shows the whole picture — agents
                        # predating sys_info just degrade to session stats
                        status = await dispatch(
                            device_id, "get_device_status", {}, timeout=60)
                        try:
                            info = await dispatch(
                                device_id, "sys_info", {}, timeout=60)
                        except CommandFailed:
                            info = {}
                        entry.result = {**status, **info}
                    elif fan is not None:
                        # batch run — every hit gets the op applied;
                        # failures land in "errors" alongside successes
                        items, errors = [], []
                        for run_args in fan:
                            try:
                                run_args = _resolve_refs(run_args, out)
                            except PlanError:
                                pass
                            run_args = _owner_args(
                                run_args,
                                device_id not in colleague_ids)
                            denial2, _ = await _check_step_permissions(
                                store, user_id,
                                SimpleNamespace(
                                    tool=step.tool, args=run_args),
                                device_id, colleague_ids)
                            if denial2:
                                errors.append(denial2)
                                continue
                            try:
                                items.append(await dispatch(
                                    device_id, step.tool, run_args,
                                    timeout=60))
                            except (DeviceOffline, CommandTimeout,
                                    CommandFailed) as exc2:
                                errors.append(
                                    getattr(exc2, "error", str(exc2)))
                        entry.result = {"count": len(items),
                                        "items": items,
                                        "errors": errors}
                        entry.ok = bool(items)
                        if not items:
                            entry.error = (errors[0] if errors
                                           else "no files matched — "
                                                "nothing to do")
                    else:
                        if (step.tool == "search_files" and exts
                                and "ext" not in args):
                            # category search ("videos") — a bare query=""
                            # only returns the first 50 names alphabetically,
                            # burying every hit past the limit. Ask the
                            # agent per extension instead and merge.
                            merged, seen = [], set()
                            for e in sorted(exts):
                                try:
                                    r = await dispatch(
                                        device_id, "search_files",
                                        {**args, "ext": e.lstrip(".")},
                                        timeout=60)
                                except (DeviceOffline, CommandTimeout,
                                        CommandFailed):
                                    continue
                                for hit in r.get("results", []):
                                    p = (hit.get("path")
                                         or hit.get("rel_path"))
                                    if p and p not in seen:
                                        seen.add(p)
                                        merged.append(hit)
                            entry.result = {"results": merged}
                        else:
                            entry.result = await dispatch(
                                device_id, step.tool, args, timeout=60)
                    entry.result = _scope_to_grants(
                        entry.result, step.tool, roots)
                    if scope and isinstance(entry.result, dict):
                        entry.result["results"] = [
                            r for r in entry.result.get("results", [])
                            if _under(r.get("path", ""), scope)]
                    if exts and isinstance(entry.result, dict):
                        entry.result["results"] = [
                            r for r in entry.result.get("results", [])
                            if (r.get("ext") or "").lower() in exts]
                entry.ok = True
                if fan is not None and not (
                        entry.result or {}).get("items"):
                    entry.ok = False
                    entry.error = (
                        (entry.result or {}).get("errors")
                        or ["no files matched — nothing to do"])[0]
            except DeviceOffline:
                entry.ok, entry.error = False, "device is offline"
                out.append(entry)
                stop = True
                break  # stop the chain on first failure
            except CommandTimeout:
                entry.ok, entry.error = False, "device took too long to respond"
                out.append(entry)
                stop = True
                break
            except CommandFailed as exc:
                entry.ok, entry.error = False, exc.error
                out.append(entry)
                stop = True
                break
            out.append(entry)
        if stop:
            break
    return out


@router.post("/task", response_model=TaskResponse)
async def run_task(
    req: TaskRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    devices, by_name, colleague_ids, colleague_names, colleague_details = (
        await _plan_context(store, auth.user_id))

    try:
        plan = await generate_plan(
            req.prompt,
            [d.name for d in devices],
            sorted(colleague_names),
            [m.model_dump() for m in req.mentions],
            colleague_details,
        )
    except PlanError as exc:
        raise http_422(str(exc))

    # the model occasionally emits the same step twice (usually a
    # search) — identical steps run once, or the UI shows every
    # result duplicated
    plan.steps = dedupe_steps(plan.steps)

    destructive = needs_confirmation(plan)
    execute = not destructive or req.confirm
    if destructive and not req.confirm:
        return TaskResponse(
            summary=plan.summary, needs_confirmation=True, executed=False,
            steps=[PlanStepOut(device=s.device, tool=s.tool, args=s.args,
                               description=s.description) for s in plan.steps],
        )

    out = await _execute_steps(
        store, auth.user_id, plan.steps, devices, by_name, colleague_ids)

    await log_activity(store, auth.user_id, "ai.task", target=req.prompt[:200],
                       metadata={"steps": len(out),
                                 "ok": all(s.ok for s in out) if out else False})

    # "how many pdfs in @Downloads" — the summary is authored before
    # execution so it can't know the count; compute it from the results
    # and state it plainly instead of leaving a wrong apology behind
    summary = plan.summary
    if re.search(r"\bhow many\b", req.prompt, re.I):
        counted = [s for s in out
                   if s.ok and isinstance(s.result, dict)
                   and "results" in s.result]
        if counted:
            n = sum(len(s.result["results"]) for s in counted)
            ext = next(
                (s.args.get("ext") or "" for s in counted), "").lstrip(".")
            cat = next(
                (s.args.get("_ext_label") or "" for s in counted), "")
            scope = next(
                (s.args.get("path") for s in counted if s.args.get("path")),
                "")
            label = (scope.replace("/", "\\").rstrip("\\")
                     .rsplit("\\", 1)[-1] if scope else "")
            word = (f"{ext.upper()} file" if ext
                    else f"{cat} file" if cat else "file")
            summary = (f"There {'is' if n == 1 else 'are'} {n} {word}"
                       + ("" if n == 1 else "s")
                       + (f" in {label}." if label else "."))

    return TaskResponse(
        summary=summary,
        needs_confirmation=destructive,
        executed=execute,
        steps=out,
    )
