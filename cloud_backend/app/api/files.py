"""Remote file operations — REST façade over agent command dispatch.

Every route: verify the caller owns the device → dispatch tool command →
the agent enforces its own local permissions/path security. Downloads and
uploads stream base64 chunks over the agent's existing WSS connection
(relay transport; direct LAN P2P plugs into the same envelope later).
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import inspect
import json
import logging
import typing
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from app.api.deps import current_auth, get_device_store
from app.core.config import settings
from app.errors import http_404, http_409
from app.protocol import (
    PERM_BROWSE, PERM_CREATE_FOLDER, PERM_DELETE, PERM_DOWNLOAD,
    PERM_MOVE, PERM_RENAME, PERM_UPLOAD,
)
from app.networking import transfers
from app.networking.connections import manager
from app.orchestration import dispatcher
from app.orchestration.dispatcher import (
    CommandFailed,
    CommandTimeout,
    DeviceOffline,
    dispatch,
)
from app.protocol import Envelope, MessageType, TransferBegin, TransferEnd
from app.schemas.devices import DeviceResponse
from app.schemas.files import (
    BrowseResponse,
    CompressRequest,
    ConvertRequest,
    MkdirRequest,
    MoveCopyRequest,
    PathRequest,
    RenameRequest,
    SearchResponse,
)
from app.security.jwt import AuthContext
from app.services.activity import log_activity
from app.services.device_registry import DeviceNotFound, DeviceStore
from app.services.reconcile import dedupe_shares, prune_ghost_shares

log = logging.getLogger("netsync.files")
router = APIRouter(prefix="/devices/{device_id}", tags=["files"])

TRANSFER_TIMEOUT = 300.0


async def _owned_device(
    device_id: str, auth: AuthContext, store: DeviceStore
) -> DeviceResponse:
    try:
        return await store.get_device(auth.user_id, device_id)
    except DeviceNotFound:
        raise http_404("device not found")


async def _authorize(
    device_id: str, auth: AuthContext, store: DeviceStore,
    path: str, required_bit: int,
) -> tuple[DeviceResponse, bool]:
    """Owner → (device, True). Collaborator → (device, False) iff a grant
    on a shared folder covering `path` includes required_bit. Denials are
    404s — device existence is not leaked."""
    try:
        return await store.get_device(auth.user_id, device_id), True
    except DeviceNotFound:
        pass
    try:
        dev = await store.get_device_by_id(device_id)
    except DeviceNotFound:
        raise http_404("device not found")
    bits = await store.effective_permissions(auth.user_id, device_id, path)
    if not bits or not (bits & required_bit):
        raise http_404("device not found")
    return dev, False


def _under_roots(path: str, roots: list[dict]) -> bool:
    norm = path.replace("/", "\\").lower().rstrip("\\")
    for r in roots:
        root = r["root_path"].replace("/", "\\").lower().rstrip("\\")
        if norm == root or norm.startswith(root + "\\"):
            return True
    return False


def _map_errors(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except DeviceOffline:
            raise http_409("device is offline")
        except CommandTimeout:
            raise http_409("agent did not respond in time")
        except CommandFailed as exc:
            raise http_409(exc.error)
    # the wrapper's globals are files.py's — when FastAPI resolves string
    # annotations it can't see request models defined in OTHER modules
    # (lan.py's TransferToRequest) and silently degrades the body to a
    # query param → every call 422s. Pin the fully-resolved signature.
    sig = inspect.signature(fn)
    hints = typing.get_type_hints(fn)
    wrapper.__signature__ = sig.replace(
        parameters=[p.replace(annotation=hints.get(p.name, p.annotation))
                    for p in sig.parameters.values()],
        return_annotation=hints.get("return", sig.return_annotation))
    return wrapper


@router.get("/screenshot")
@_map_errors
async def screenshot(
    device_id: str,
    max_width: int = 1280,
    quality: int = 50,
    prev_hash: str = "",
    session_id: str = "",
    monitor: int | None = None,
    format: str = "json",
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """One JPEG frame of the remote desktop for the live-view modal.
    Own devices work directly; a colleague's device requires an active
    consent session (the owner approved it — folder grants never imply
    screen access). `prev_hash` skips the payload when nothing changed.

    format=bin returns the raw image/jpeg (204 when unchanged) with the
    frame metadata in an X-Frame-Meta JSON header — no base64, no JSON
    parse in the browser. Default JSON stays for older dashboards."""
    try:
        await store.get_device(auth.user_id, device_id)
        own = True
    except DeviceNotFound:
        own = False
    ctrl = False
    if not own:
        sess = await store.active_screen_session(
            auth.user_id, device_id, session_id or None)
        if sess is None:
            raise http_404("no active screen-share session")
        ctrl = sess.get("control") == "granted"
    if not manager.is_connected(device_id):
        raise http_409("device is offline")
    args = {
        "max_width": min(max(max_width, 320), 3840),
        "quality": min(max(quality, 10), 95),
        "prev_hash": prev_hash,
        # tints the drawn cursor NetSync-purple when a remote viewer is
        # allowed to inject input — the watched PC can see who's driving
        "control": own or ctrl,
        # raw WebSocket frame instead of base64 (older agents ignore it)
        "binary": True,
        # marks the command as owner-issued — the colleague granted screen
        # access, not path access; the op itself touches no files
        "_owner_op": True,
    }
    if monitor is not None:
        args["monitor"] = monitor
    res = await dispatch(device_id, "screenshot", args, timeout=30)
    jpeg = res.pop("jpeg_bytes", None)
    if jpeg is None and res.get("jpeg"):
        jpeg = base64.b64decode(res.pop("jpeg"))
    if format == "bin":
        meta = {k: res.get(k) for k in
                ("hash", "unchanged", "monitor", "monitors", "width", "height")}
        headers = {"X-Frame-Meta": json.dumps(meta, separators=(",", ":")),
                   "Cache-Control": "no-store"}
        if jpeg is None:
            return Response(status_code=204, headers=headers)
        return Response(content=jpeg, media_type="image/jpeg", headers=headers)
    if jpeg is not None:
        res["jpeg"] = base64.b64encode(jpeg).decode()
        res.setdefault("size", len(jpeg))
    return res


@router.get("/browse", response_model=BrowseResponse)
@_map_errors
async def browse(
    device_id: str,
    path: str = "",
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    if not path:
        # roots listing: owners see all; collaborators see only granted roots
        try:
            await store.get_device(auth.user_id, device_id)
            is_owner = True
        except DeviceNotFound:
            is_owner = False
        if is_owner:
            result = await dispatch(device_id, "browse_folder", {"path": ""})
        else:
            shares = [
                s for s in dedupe_shares(await prune_ghost_shares(
                    store, await store.list_shares_granted(auth.user_id)))
                if s["device_id"] == device_id
            ]
            roots = [s for s in shares if s["permissions"] & PERM_BROWSE]
            if not roots:
                raise http_404("device not found")
            return BrowseResponse(path="", entries=[], roots=[
                {"id": 0, "path": r["root_path"], "label": "shared",
                 "access": "granted"} for r in roots
            ])
    else:
        await _authorize(device_id, auth, store, path, PERM_BROWSE)
        result = await dispatch(device_id, "browse_folder", {"path": path})
    return BrowseResponse(
        path=path,
        entries=result.get("entries", []),
        roots=result.get("roots"),
    )


@router.get("/stats")
@_map_errors
async def device_stats(
    device_id: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Owner-only local stats — disk free on indexed drives, agent
    version, LibreOffice availability."""
    await _owned_device(device_id, auth, store)
    return await dispatch(device_id, "sys_info", {})


@router.post("/convert")
@_map_errors
async def convert_document(
    device_id: str,
    body: ConvertRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Ask the agent to convert a file to another format (images via
    Pillow, documents via LibreOffice). Writes a sibling file — requires
    upload-level permission."""
    _, owned = await _authorize(device_id, auth, store, body.path, PERM_UPLOAD)
    to = body.to.lower()
    result = await dispatch(device_id, "convert_document",
                            _owner_args({"path": body.path, "to": to}, owned),
                            timeout=200)
    await log_activity(store, auth.user_id, "file.converted",
                       device_id=device_id, target=body.path,
                       metadata={"to": to})
    return result


async def _shared_roots(device_id: str) -> list[str]:
    """Paths of the folders this device's agent shares — an empty-path
    browse returns the root listing instead of directory entries."""
    try:
        res = await dispatch(device_id, "browse_folder", {"path": ""}, timeout=20)
    except (DeviceOffline, CommandTimeout, CommandFailed):
        return []
    return [r["path"] for r in res.get("roots", []) if r.get("path")]


async def _browse_search(device_id: str, root: str, q: str,
                         ext: str | None) -> list[dict]:
    """Fallback for a colleague device whose index missed the file — the
    share root itself is definitely browseable, so walk up to 3 levels /
    ~40 dirs of it and match names live (like the Files page does)."""
    ql = q.strip().lower()
    if not ql:
        return []
    want_ext = f".{ext.lstrip('.').lower()}" if ext else None
    out: list[dict] = []
    pending = [(root, 0)]
    seen_dirs = 0
    while pending and seen_dirs < 40 and len(out) < 60:
        d, depth = pending.pop(0)
        seen_dirs += 1
        try:
            res = await dispatch(
                device_id, "browse_folder", {"path": d}, timeout=20)
        except (DeviceOffline, CommandTimeout, CommandFailed):
            continue
        for e in res.get("entries", []):
            name = (e.get("name") or "").lower()
            if e.get("is_dir"):
                if depth < 3 and e.get("path"):
                    pending.append((e["path"], depth + 1))
                if ql in name:      # matching folders are mentionable too
                    out.append({
                        "name": e["name"],
                        "path": e.get("path") or f"{d}\\{e['name']}",
                        "is_dir": True, "size": None,
                        "mtime": e.get("mtime"),
                    })
                continue
            if want_ext and not name.endswith(want_ext):
                continue
            if ql in name:
                out.append({
                    "name": e["name"],
                    "path": e.get("path") or f"{d}\\{e['name']}",
                    "is_dir": False, "size": e.get("size"),
                    "mtime": e.get("mtime"),
                })
    return out


@router.get("/search", response_model=SearchResponse)
@_map_errors
async def search(
    device_id: str,
    q: str = "",
    ext: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    try:
        await store.get_device(auth.user_id, device_id)
        allowed_roots = None
    except DeviceNotFound:
        allowed_roots = [
            r for r in await store.granted_roots(auth.user_id, device_id)
            if r["permissions"] & PERM_BROWSE
        ]
        if not allowed_roots:
            raise http_404("device not found")
    # a colleague only sees results inside their granted roots — ask the
    # agent for a larger pool so filtering doesn't leave them with nothing
    pool = limit if allowed_roots is None else min(limit * 4, 400)
    result = await dispatch(
        device_id, "search_files", {"query": q, "ext": ext, "limit": pool}
    )
    results = result.get("results", [])
    if allowed_roots is not None:
        results = [
            r for r in results
            if _under_roots(r.get("path", ""), allowed_roots)
        ]
        roots = [r["root_path"] for r in allowed_roots]
    else:
        # own device — discover its shared roots so folders appear too
        roots = await _shared_roots(device_id)
    # the index can lag behind disk (and holds no folders) — merge a
    # bounded live browse of the accessible roots
    if roots:
        browsed = await asyncio.gather(
            *[_browse_search(device_id, r, q, ext) for r in roots[:4]])
        seen_p = {r.get("path") for r in results}
        results += [
            r for r in (x for group in browsed for x in group)
            if not (r["path"] in seen_p or seen_p.add(r["path"]))
        ]
    return SearchResponse(query=q, results=results[:limit])


def _owner_args(args: dict, owned: bool) -> dict:
    """Mark ops the device OWNER issued — the agent bypasses the
    colleague-level read/write gate for them. A colleague-issued op
    still respects the folder's access level."""
    return {**args, "_owner_op": True} if owned else args


def _guard_rename(path: str, new_name: str) -> str:
    """Renames change the stem only — the extension is immutable.
    Omitted → the original suffix is appended; different → CommandFailed
    (mapped to 409 by @_map_errors, or a step error for AI tasks)."""
    old = Path(path).suffix.lower()
    new = Path(new_name).suffix.lower()
    if old and not new:
        return new_name + old
    if old and new != old:
        raise CommandFailed(
            f"file extensions cannot be changed — keep '{old}'")
    return new_name


@router.post("/rename")
@_map_errors
async def rename(
    device_id: str,
    req: RenameRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    _, owned = await _authorize(device_id, auth, store, req.path, PERM_RENAME)
    new_name = _guard_rename(req.path, req.new_name.strip())
    result = await dispatch(
        device_id, "rename_file",
        _owner_args({"path": req.path, "new_name": new_name}, owned),
    )
    await log_activity(store, auth.user_id, "file.renamed", device_id=device_id,
                       target=req.path, metadata={"new_name": new_name})
    return result


@router.post("/open")
@_map_errors
async def open_file(
    device_id: str,
    req: PathRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Launch a file on the device itself — owner-only: opening a path
    on someone's machine can execute whatever it is."""
    await _owned_device(device_id, auth, store)
    result = await dispatch(
        device_id, "open_file", _owner_args({"path": req.path}, True))
    await log_activity(store, auth.user_id, "file.opened",
                       device_id=device_id, target=req.path)
    return result


@router.post("/compress")
@_map_errors
async def compress(
    device_id: str,
    req: CompressRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    # write-op — replaces (or copies) the file's bytes on the device
    _, owned = await _authorize(
        device_id, auth, store, req.path, PERM_UPLOAD)
    result = await dispatch(
        device_id, "compress_image",
        _owner_args(
            {"path": req.path, "keep_original": req.keep_original,
             # the key rides to any platform-registered agent whose
             # device authorized the op — a colleague compressing on a
             # shared device gets the real engine too, not the fallback
             "api_key": settings.tinify_api_key},
            owned),
    )
    await log_activity(store, auth.user_id, "file.compressed",
                       device_id=device_id, target=req.path)
    return result


@router.post("/move")
@_map_errors
async def move(
    device_id: str,
    req: MoveCopyRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    _, owned = await _authorize(device_id, auth, store, req.src, PERM_MOVE)
    await _authorize(device_id, auth, store, req.dst, PERM_MOVE)
    result = await dispatch(
        device_id, "move_file",
        _owner_args({"src": req.src, "dst": req.dst}, owned)
    )
    await log_activity(store, auth.user_id, "file.moved", device_id=device_id,
                       target=req.src, metadata={"to": req.dst})
    return result


@router.post("/copy")
@_map_errors
async def copy(
    device_id: str,
    req: MoveCopyRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    _, owned = await _authorize(device_id, auth, store, req.src, PERM_DOWNLOAD)
    await _authorize(device_id, auth, store, req.dst, PERM_UPLOAD)
    result = await dispatch(
        device_id, "copy_file",
        _owner_args({"src": req.src, "dst": req.dst}, owned)
    )
    await log_activity(store, auth.user_id, "file.copied", device_id=device_id,
                       target=req.src, metadata={"to": req.dst})
    return result


@router.post("/mkdir")
@_map_errors
async def mkdir(
    device_id: str,
    req: MkdirRequest,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    _, owned = await _authorize(
        device_id, auth, store, req.path, PERM_CREATE_FOLDER)
    result = await dispatch(device_id, "create_folder",
                            _owner_args({"path": req.path}, owned))
    await log_activity(store, auth.user_id, "file.folder_created",
                       device_id=device_id, target=req.path)
    return result


@router.delete("/file")
@_map_errors
async def delete(
    device_id: str,
    path: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    _, owned = await _authorize(device_id, auth, store, path, PERM_DELETE)
    result = await dispatch(device_id, "delete_file",
                            _owner_args({"path": path}, owned))
    await log_activity(store, auth.user_id, "file.deleted",
                       device_id=device_id, target=path)
    return result


# ── transfers ────────────────────────────────────────────────────────────────

@router.get("/download")
@_map_errors
async def download(
    device_id: str,
    path: str,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Agent → relay → browser. Agent sends TRANSFER_BEGIN/CHUNK/END; we
    stream to the client and verify the SHA-256 announced in BEGIN."""
    await _authorize(device_id, auth, store, path, PERM_DOWNLOAD)
    await log_activity(store, auth.user_id, "file.downloaded",
                       device_id=device_id, target=path)
    transfer_id = str(uuid.uuid4())
    queue = transfers.register(transfer_id)

    # dispatch in background; the agent streams into `queue`
    import asyncio
    dispatch_task = asyncio.create_task(
        dispatch(device_id, "download_file",
                 {"path": path, "transfer_id": transfer_id},
                 timeout=TRANSFER_TIMEOUT)
    )

    return await _download_response(
        queue, dispatch_task, transfer_id,
        store=store, user_id=auth.user_id, src_device_id=device_id)


async def _next_envelope(queue, dispatch_task) -> Envelope:
    """Next transfer envelope — but a dispatch that already failed wins.

    A failed download_file op (denied path, missing file, dead agent) puts
    nothing in the queue; without this the request would hang for the whole
    transfer timeout while the browser shows 0 bytes.
    """
    import asyncio
    get_task = asyncio.ensure_future(queue.get())
    done, pending = await asyncio.wait(
        {get_task, dispatch_task}, timeout=TRANSFER_TIMEOUT,
        return_when=asyncio.FIRST_COMPLETED)
    if not done:
        get_task.cancel()
        raise CommandTimeout("transfer timed out")
    if dispatch_task in done:
        dispatch_task.result()          # surfaces the real error
        if not get_task.done():          # op ended without streaming
            get_task.cancel()
            raise CommandFailed("agent ended the transfer early")
        return get_task.result()
    return get_task.result()


async def _download_response(queue, dispatch_task, transfer_id,
                             store=None, user_id=None, src_device_id=None):
    """Wait for TRANSFER_BEGIN so we can set filename/size headers.
    `store`+`user_id` are present for user-initiated downloads so the
    move lands in transfer history; link downloads pass None (the
    owner's record lives in share_links.downloads instead)."""
    try:
        first = await _next_envelope(queue, dispatch_task)
    except (CommandFailed, CommandTimeout):
        transfers.unregister(transfer_id)
        raise
    if first.type is not MessageType.TRANSFER_BEGIN:
        transfers.unregister(transfer_id)
        raise CommandFailed("agent did not begin transfer")
    begin = TransferBegin.model_validate(first.payload)
    hasher = hashlib.sha256()
    if store is not None and user_id is not None:
        try:
            await store.record_transfer(
                transfer_id, user_id, begin.name, src_device_id=src_device_id,
                mode="browser-down", status="active")
        except Exception:
            pass

    async def body():
        try:
            while True:
                env = await _next_envelope(queue, dispatch_task)
                if env.type is MessageType.TRANSFER_CHUNK:
                    data = transfers.decode_chunk(env)
                    hasher.update(data)
                    yield data
                elif env.type is MessageType.TRANSFER_END:
                    if hasher.hexdigest() != begin.sha256:
                        raise CommandFailed("sha256 mismatch")
                    break
                elif env.type is MessageType.TRANSFER_ABORT:
                    raise CommandFailed(env.payload.get("reason", "aborted"))
            try:
                if store is not None:
                    await store.update_transfer(
                        transfer_id, status="done",
                        received=begin.size, size=begin.size)
            except Exception:
                pass
        except Exception as exc:
            try:
                if store is not None:
                    await store.update_transfer(
                        transfer_id, status="failed",
                        error=getattr(exc, "error", str(exc)))
            except Exception:
                pass
            raise
        finally:
            transfers.unregister(transfer_id)
            await dispatch_task

    return StreamingResponse(
        body(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{begin.name}"',
            "X-Content-Sha256": begin.sha256,
            "X-Content-Size": str(begin.size),
        },
    )


@router.post("/upload")
@_map_errors
async def upload(
    device_id: str,
    path: str,
    file: UploadFile,
    overwrite: bool = False,
    auth: AuthContext = Depends(current_auth),
    store: DeviceStore = Depends(get_device_store),
):
    """Browser → relay → agent. Chunks the upload body over the WSS; the
    agent writes to a partial file, verifies, and atomically renames."""
    _, owned = await _authorize(device_id, auth, store, path, PERM_UPLOAD)
    transfer_id = str(uuid.uuid4())
    hasher = hashlib.sha256()
    # multipart filename is attacker-controlled input — keep the basename
    # only so it can't escape the destination directory
    filename = Path(file.filename or "upload").name or "upload"

    # 1. command first — the agent registers the pending write + dest path
    step_id = await dispatcher.send_command(
        device_id, "send_file",
        _owner_args({"path": path, "transfer_id": transfer_id,
                     "name": filename, "overwrite": overwrite}, owned),
    )

    # 2. then stream the payload
    await manager.send(device_id, Envelope(
        type=MessageType.TRANSFER_BEGIN,
        payload=TransferBegin(
            transfer_id=transfer_id, direction="push",
            name=file.filename or "upload", size=0, sha256="",
        ).model_dump(),
    ).model_dump_json())

    seq = 0
    total = 0
    while chunk := await file.read(transfers.CHUNK_SIZE):
        hasher.update(chunk)
        total += len(chunk)
        await manager.send(
            device_id,
            transfers.chunk_envelope(transfer_id, seq, chunk).model_dump_json(),
        )
        seq += 1

    digest = hasher.hexdigest()
    await manager.send(device_id, Envelope(
        type=MessageType.TRANSFER_END,
        payload=TransferEnd(transfer_id=transfer_id, seq=seq, sha256=digest).model_dump(),
    ).model_dump_json())

    # 3. agent verifies sha256 + atomically renames, then returns result.
    # A flat timeout kills large uploads: the bytes still draining through
    # the relay to the agent scale with the file size, so the budget must
    # too — floor at TRANSFER_TIMEOUT, then ~100 KB/s worst case on top.
    try:
        await store.record_transfer(
            transfer_id, auth.user_id, filename,
            dst_device_id=device_id, mode="browser-up", status="active")
    except Exception:
        pass
    try:
        result = await dispatcher.await_result(
            step_id, timeout=max(TRANSFER_TIMEOUT, total / (100 * 1024)))
        try:
            await store.update_transfer(
                transfer_id, status="done",
                received=result.get("size") or total, size=total)
        except Exception:
            pass
    except Exception as exc:
        try:
            await store.update_transfer(
                transfer_id, status="failed",
                error=getattr(exc, "error", str(exc)))
        except Exception:
            pass
        raise
    await log_activity(store, auth.user_id, "file.uploaded", device_id=device_id,
                       target=result.get("written", path), metadata={"size": total})
    return result
