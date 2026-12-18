"""Remote file-operation handlers — the agent's local command engine.

Every remote command lands here. The agent is the FINAL authority:
- paths must resolve under a registered root (PathSecurityError otherwise)
- the containing folder's `access` level decides read vs write ops
- destructive ops are denied outright on read-only folders
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import platform
import shutil
import sqlite3
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from indexing.indexer import (
    index_folder, live_search_files, match_tier, search_files,
)
from security.paths import AllowedRoots, PathSecurityError

log = logging.getLogger("netsync.ops")

READ_OPS = {"browse_folder", "search_files", "download_file"}
WRITE_OPS = {
    "rename_file", "move_file", "copy_file", "delete_file",
    "create_folder", "send_file", "compress_image",
}

CHUNK = 64 * 1024
PARTIAL_DIR = ".netsync-partial"


def _hide_win(path: Path) -> None:
    """Mark a dir hidden on Windows — dot-folders aren't hidden there,
    so the staging dir would otherwise sit visible in Explorer."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
        except Exception:
            pass


def sweep_partials(roots: list, stale_after_s: float = 6 * 3600) -> int:
    """Drop .netsync-partial leftovers under shared roots — empty dirs
    and .part files older than the cutoff are dead state from crashed
    transfers. Returns the number of entries removed."""
    removed = 0
    now = time.time()
    for root in roots:
        try:
            walk = os.walk(root)
        except OSError:
            continue
        for dirpath, dirnames, _ in walk:
            for d in list(dirnames):
                if d != PARTIAL_DIR:
                    continue
                p = Path(dirpath) / d
                _hide_win(p)
                try:
                    for f in p.iterdir():
                        try:
                            if f.suffix == ".part" and f.is_file() and \
                                    now - f.stat().st_mtime > stale_after_s:
                                f.unlink()
                                removed += 1
                        except OSError:
                            continue
                except OSError:
                    continue
                try:
                    p.rmdir()
                    removed += 1
                except OSError:
                    pass  # a live transfer still needs it
    return removed


class OpDenied(Exception):
    """Permission or path denial — reported to the coordinator as a failed
    command result, never as a crash."""


@dataclass
class IncomingTransfer:
    transfer_id: str
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    dest: Path | None = None
    # progress metadata for the dashboard Transfers page
    name: str = ""
    size: int = 0
    received: int = 0
    rel_path: str = ""
    direction: str = "in"          # in = arriving on this PC, out = sending
    meta: dict = field(default_factory=dict)


class AgentContext:
    """Per-connection state shared by all op handlers."""

    def __init__(self, conn: sqlite3.Connection, send: Callable[[str], Awaitable[None]]):
        self.conn = conn
        self.send = send
        self.incoming: dict[str, IncomingTransfer] = {}
        self.recent_transfers: list[dict] = []   # finished rows for the UI
        self.indexing: set[int] = set()          # folder ids being indexed
        self.index_progress: dict[int, dict] = {}  # id → {done, total}
        # screen-share consent — set by the app layer; the cloud pushes
        # screen.notify envelopes which this callback turns into a popup
        self.on_screen_request = None
        self.background: set[asyncio.Task] = set()
        db_file = conn.execute("PRAGMA database_list").fetchone()["file"]
        self.data_dir = Path(db_file).parent if db_file else None

    def roots_for(self, write: bool) -> AllowedRoots:
        """Allowed roots = registered folders with sufficient access.
        The _owner_op flag (set by the coordinator per command) bypasses
        write gating — access levels are for colleagues, not the owner."""
        level = (("read", "readwrite")
                 if not write or getattr(self, "owner_op", False)
                 else ("readwrite",))
        rows = self.conn.execute(
            f"SELECT path FROM indexed_folders WHERE access IN ({','.join('?'*len(level))})",
            level,
        ).fetchall()
        roots = AllowedRoots()
        for r in rows:
            try:
                roots.add(r["path"])
            except PathSecurityError:
                continue
        return roots

    def check_path(self, raw: str, write: bool = False) -> Path:
        roots = self.roots_for(write)
        try:
            return roots.safe_resolve(raw)
        except PathSecurityError as exc:
            if write:
                try:
                    self.roots_for(write=False).safe_resolve(raw)
                except PathSecurityError:
                    pass
                else:
                    raise OpDenied(
                        "this folder is shared read-only — the owner must set "
                        "it to Full access before you can change things inside"
                    ) from exc
            raise OpDenied(str(exc)) from exc

    def transfer_state(self, transfer_id: str) -> IncomingTransfer:
        return self.incoming.setdefault(
            transfer_id, IncomingTransfer(transfer_id)
        )

    def note_transfer(self, st: IncomingTransfer, ok: bool) -> None:
        """Move a finished transfer to the recent list the dashboard polls."""
        self.recent_transfers.append({
            "id": st.transfer_id, "name": st.name, "size": st.size,
            "received": st.received, "direction": st.direction,
            "rel_path": st.rel_path,
            "dest": str(st.dest) if st.dest else "",
            "session_id": (st.meta or {}).get("session_id", ""),
            "done": True, "ok": ok,
        })
        del self.recent_transfers[:-25]
        self.incoming.pop(st.transfer_id, None)


# ── read ops ─────────────────────────────────────────────────────────────────

async def op_browse_folder(ctx: AgentContext, args: dict) -> dict:
    path = args.get("path", "")
    if not path:
        rows = ctx.conn.execute(
            "SELECT id, path, label, access FROM indexed_folders WHERE access != 'none'"
        ).fetchall()
        return {
            "roots": [
                {"id": r["id"], "path": r["path"], "label": r["label"], "access": r["access"]}
                for r in rows
            ],
            "entries": [],
        }
    target = ctx.check_path(path)
    if target.is_file():
        st = target.stat()
        return {"path": str(target), "entries": [{
            "name": target.name, "rel_path": str(target), "path": str(target),
            "size": st.st_size, "mtime": st.st_mtime, "is_dir": False,
            "ext": target.suffix.lower(),
        }]}
    if not target.is_dir():
        raise OpDenied("not a directory")
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        try:
            st = child.stat()
        except OSError:
            continue
        entries.append({
            "name": child.name,
            "path": str(child),
            "rel_path": str(child),
            "is_dir": child.is_dir(),
            "ext": child.suffix.lower() if child.is_file() else None,
            "size": None if child.is_dir() else st.st_size,
            "mtime": st.st_mtime,
        })
    return {"entries": entries, "roots": None}


async def op_search_files(ctx: AgentContext, args: dict) -> dict:
    query = args.get("query", "")
    ext = args.get("ext")
    limit = args.get("limit", 50)
    hits = search_files(ctx.conn, query, ext=ext, limit=limit)
    q = query.strip().lower()
    if not q:
        return {"results": hits}
    # the index only refreshes periodically — merge a live disk scan so a
    # file just dropped or uploaded into a share is searchable right away
    seen = {os.path.normcase(r["path"]) for r in hits}
    for r in live_search_files(ctx.conn, query, ext=ext):
        if os.path.normcase(r["path"]) not in seen:
            seen.add(os.path.normcase(r["path"]))
            hits.append(r)

    def _key(r: dict):
        t = match_tier(r["name"], r["rel_path"], r["ext"], q)
        return (2 if t is None else t, len(r["name"]), r["name"].lower())

    hits.sort(key=_key)
    return {"results": hits[:limit]}


def _zip_dir(root: Path, dest: Path) -> None:
    """Zip a directory for transfer. The top folder is included in the
    archive names; hidden/partial artefacts are skipped."""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                d for d in dirnames
                if d != PARTIAL_DIR and not d.startswith(("$", "."))
            ]
            for fn in filenames:
                if fn.startswith(("$", ".")):
                    continue
                full = Path(dirpath) / fn
                try:
                    z.write(full, full.relative_to(root.parent))
                except OSError:
                    continue


async def _transferable_source(ctx: AgentContext, transfer_id: str, path: Path):
    """Resolve a file/folder for sending — folders become a zip in the data
    dir. Returns (src_file, download_name, tmp_zip_or_None)."""
    src, name, tmp = path, path.name, None
    if path.is_dir():
        base = ctx.data_dir if ctx.data_dir and ctx.data_dir.is_dir() \
            else Path(tempfile.gettempdir())
        tmp = base / f".netsync-{transfer_id}.zip"
        try:
            await asyncio.to_thread(_zip_dir, path, tmp)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            raise OpDenied(f"could not zip folder: {exc}") from exc
        src, name = tmp, f"{path.name}.zip"
    if not src.is_file():
        raise OpDenied("not a file or folder")
    return src, name, tmp


async def op_download_file(ctx: AgentContext, args: dict) -> dict:
    from protocol import Envelope, MessageType, TransferBegin, TransferChunk, TransferEnd

    transfer_id = args["transfer_id"]
    path = ctx.check_path(args["path"])
    src, name, tmp = await _transferable_source(ctx, transfer_id, path)

    try:
        # pre-hash so BEGIN announces the real digest (verified by receiver)
        size = src.stat().st_size
        h = hashlib.sha256()
        with src.open("rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        digest = h.hexdigest()

        meta = {}
        if args.get("dest_device"):
            # agent→agent through the cloud relay: the coordinator forwards
            # every chunk of this transfer straight to the named device
            meta["dest_device"] = args["dest_device"]
        await ctx.send(Envelope(
            type=MessageType.TRANSFER_BEGIN,
            payload=TransferBegin(
                transfer_id=transfer_id, direction="pull",
                name=name, size=size, sha256=digest, meta=meta,
            ).model_dump(),
        ).model_dump_json())

        seq = 0
        with src.open("rb") as f:
            while chunk := f.read(CHUNK):
                await ctx.send(Envelope(
                    type=MessageType.TRANSFER_CHUNK,
                    payload=TransferChunk(
                        transfer_id=transfer_id, seq=seq,
                        data=base64.b64encode(chunk).decode(),
                    ).model_dump(),
                ).model_dump_json())
                seq += 1
        await ctx.send(Envelope(
            type=MessageType.TRANSFER_END,
            payload=TransferEnd(transfer_id=transfer_id, seq=seq, sha256=digest).model_dump(),
        ).model_dump_json())
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return {"transfer_id": transfer_id, "size": size, "sha256": digest}


# ── write ops ────────────────────────────────────────────────────────────────

async def op_rename_file(ctx: AgentContext, args: dict) -> dict:
    src = ctx.check_path(args["path"], write=True)
    new_name = args["new_name"]
    if "/" in new_name or "\\" in new_name or new_name in (".", ".."):
        raise OpDenied("invalid new_name")
    if not src.exists():
        raise OpDenied("source does not exist")
    if src.is_file():
        # a rename may only change the stem — the extension is immutable:
        # omitted → original appended; different → refused outright
        old_ext = src.suffix
        new_ext = Path(new_name).suffix
        if not new_ext:
            new_name += old_ext
        elif new_ext.lower() != old_ext.lower():
            raise OpDenied(
                f"file extensions cannot be changed — keep '{old_ext}'")
    dst = src.with_name(new_name)
    os.rename(src, dst)
    _update_index_path(ctx, src, dst)
    return {"renamed": str(dst)}


async def op_move_file(ctx: AgentContext, args: dict) -> dict:
    src = ctx.check_path(args["src"], write=True)
    dst = ctx.check_path(args["dst"], write=True)
    if dst.is_dir():
        dst = dst / src.name
    shutil.move(str(src), str(dst))
    _update_index_path(ctx, src, dst)
    return {"moved": str(dst)}


async def op_copy_file(ctx: AgentContext, args: dict) -> dict:
    src = ctx.check_path(args["src"], write=True)
    dst = ctx.check_path(args["dst"], write=True)
    if dst.is_dir():
        dst = dst / src.name
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return {"copied": str(dst)}


async def op_delete_file(ctx: AgentContext, args: dict) -> dict:
    target = ctx.check_path(args["path"], write=True)
    if target.is_dir():
        target.rmdir()  # empty dirs only — no recursive delete remotely
    else:
        target.unlink()
    ctx.conn.execute(
        "UPDATE files SET deleted = 1 WHERE rel_path = ? OR name = ?",
        (str(target), target.name),
    )
    ctx.conn.commit()
    return {"deleted": str(target)}


async def op_create_folder(ctx: AgentContext, args: dict) -> dict:
    target = ctx.check_path(args["path"], write=True)
    # collision naming like a manual "New folder" — 'testing' exists →
    # 'testing (1)', '(2)'… so an existing folder is never silently
    # re-reported as created
    existed = target.exists()
    final, n = target, 1
    while final.exists():
        final = target.with_name(f"{target.name} ({n})")
        n += 1
    final.mkdir(parents=True)
    return {"created": str(final), "requested": target.name,
            "existed": existed,
            "renamed_to": final.name if final != target else None}


async def op_send_file(ctx: AgentContext, args: dict) -> dict:
    """Receive a push transfer: dest path + chunks via incoming queue."""
    if args.get("to_downloads"):
        # owner-initiated "save to this PC" — the destination is the machine's
        # own Downloads folder, which is not necessarily an indexed root. The
        # backend only sets this flag for owner-to-own-device transfers.
        from networking.lan import downloads_dir
        dest = downloads_dir() / (Path(args.get("name") or "").name or "download")
    else:
        dest = ctx.check_path(args["path"], write=True)
        if dest.is_dir():
            dest = dest / (Path(args.get("name") or "").name or "upload")
    transfer_id = args["transfer_id"]
    state = ctx.transfer_state(transfer_id)
    state.dest = dest
    state.name = args.get("name", "")
    state.direction = "in"

    tmp_dir = dest.parent / PARTIAL_DIR
    tmp_dir.mkdir(exist_ok=True)
    _hide_win(tmp_dir)
    tmp = tmp_dir / f"{transfer_id}.part"

    h = hashlib.sha256()
    received_end: dict | None = None
    try:
        with tmp.open("wb") as f:
            while True:
                env = await asyncio.wait_for(state.queue.get(), timeout=300)
                if env.type.value == "transfer.chunk":
                    data = base64.b64decode(env.payload["data"])
                    h.update(data)
                    f.write(data)
                elif env.type.value == "transfer.end":
                    received_end = env.payload
                    break
                elif env.type.value == "transfer.abort":
                    raise OpDenied("transfer aborted by sender")
    except Exception:
        tmp.unlink(missing_ok=True)
        ctx.note_transfer(state, ok=False)
        try:
            tmp_dir.rmdir()   # empty staging dir served its turn
        except OSError:
            pass
        raise

    if h.hexdigest() != received_end["sha256"]:
        tmp.unlink(missing_ok=True)
        ctx.note_transfer(state, ok=False)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass
        raise OpDenied("sha256 mismatch — transfer corrupted")

    # collision handling: don't silently overwrite — unless the caller
    # asked for a replace (upload `overwrite=1`), which keeps the old name
    final = dest
    if args.get("overwrite"):
        os.replace(tmp, final)
    else:
        n = 1
        while final.exists():
            final = dest.with_name(f"{dest.stem} ({n}){dest.suffix}")
            n += 1
        os.replace(tmp, final)
    ctx.note_transfer(state, ok=True)
    try:
        # another in-flight transfer to the same folder may still need
        # it — rmdir only succeeds when it's actually empty
        tmp_dir.rmdir()
    except OSError:
        pass
    return {"written": str(final), "size": final.stat().st_size, "sha256": h.hexdigest()}


def _soffice() -> str | None:
    from conversion.converter import find_soffice
    return find_soffice()


async def op_sys_info(ctx: AgentContext, args: dict) -> dict:
    """Local hardware/software facts for the dashboard — disk free per
    indexed drive, agent version, whether LibreOffice is available."""
    from agent_config import AGENT_VERSION
    drives: dict[str, dict] = {}
    for row in ctx.conn.execute(
            "SELECT path FROM indexed_folders WHERE access != 'none'").fetchall():
        drive = (Path(row["path"]).anchor or row["path"])[:3] or row["path"]
        try:
            du = shutil.disk_usage(drive if drive else "/")
        except OSError:
            continue
        drives[drive] = {"drive": drive, "total": du.total, "free": du.free}
    return {
        "platform": platform.system(),
        "agent_version": AGENT_VERSION,
        "drives": sorted(drives.values(), key=lambda d: d["drive"]),
        "libreoffice": _soffice() is not None,
    }


async def op_convert_document(ctx: AgentContext, args: dict) -> dict:
    """Convert a file to another format next to the original (agent-side —
    the file never leaves the machine). Images use Pillow; documents and
    PDFs use LibreOffice headless. Never overwrites an existing file."""
    from conversion.converter import (
        IMAGE_EXTS, ConversionError, convert_image, convert_with_soffice,
        ext_of, targets_for, unique_dest,
    )

    src = ctx.check_path(args["path"], write=True)
    if not src.is_file():
        raise OpDenied("not a file")
    to = str(args.get("to") or "pdf").lower().lstrip(".")
    allowed = targets_for(src)
    # unknown source types still get the historical "anything → pdf" path
    if to not in allowed and not (to == "pdf" and not allowed):
        raise OpDenied(f"can't convert .{ext_of(src) or '?'} to .{to}")
    dest = unique_dest(src.parent, src.stem, to)
    try:
        if ext_of(src) in IMAGE_EXTS:
            try:
                await asyncio.to_thread(convert_image, src, to, dest)
            except Exception as exc:
                dest.unlink(missing_ok=True)
                raise OpDenied(f"conversion failed: {exc}") from exc
        else:
            exe = _soffice()
            if not exe:
                raise OpDenied("LibreOffice is not installed on this computer — "
                               "install it (free, libreoffice.org) to convert documents")
            await convert_with_soffice(exe, src, to, dest)
    except ConversionError as exc:
        raise OpDenied(str(exc)) from exc
    return {"created": str(dest), "name": dest.name, "size": dest.stat().st_size}


# ── image compression ────────────────────────────────────────────────────────

async def _tinify(raw: bytes, key: str) -> bytes:
    """TinyPNG's /shrink API — POST the file, GET the result URL. The
    bytes go straight from this machine to tinify.com; the key rides in
    the coordinator-supplied args (never persisted on the agent)."""
    import httpx

    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post("https://api.tinify.com/shrink", content=raw,
                         auth=("api", key))
        r.raise_for_status()
        out = await c.get(r.headers["location"])
        out.raise_for_status()
        return out.content


def _pillow_shrink(src: Path) -> bytes:
    """Always-available local squeeze — lossy quality for jpg/webp,
    optimized re-encode for png and the rest. Two passes on the lossy
    formats: a conservative encode, then a stronger squeeze if the first
    one didn't beat the original's size."""
    import io
    from PIL import Image

    ext = src.suffix.lower()
    img = Image.open(src)
    img.load()
    before = src.stat().st_size
    best = b""

    def _try(save) -> bytes:
        buf = io.BytesIO()
        save(buf)
        return buf.getvalue()

    if ext in (".jpg", ".jpeg"):
        for q in (72, 60):
            data = _try(lambda b, q=q: img.convert("RGB").save(
                b, "JPEG", quality=q, optimize=True, progressive=True,
                subsampling=2))
            if not best or len(data) < len(best):
                best = data
            if len(best) < before:
                break
    elif ext == ".webp":
        for q in (72, 60):
            data = _try(lambda b, q=q: img.save(
                b, "WEBP", quality=q, method=6))
            if not best or len(data) < len(best):
                best = data
            if len(best) < before:
                break
    else:
        # PNG & friends — lossless re-encode only (no quality knob);
        # a 8-bit palette conversion helps photos saved as png
        data = _try(lambda b: img.save(
            b, img.format or "PNG", optimize=True))
        try:
            pal = img.convert("P", palette=Image.ADAPTIVE, colors=256)
            pal.save(buf2 := io.BytesIO(), "PNG", optimize=True)
            if len(buf2.getvalue()) < len(data):
                data = buf2.getvalue()
        except Exception:
            pass
        best = data
    return best


async def op_compress_image(ctx: AgentContext, args: dict) -> dict:
    """Shrink an image. TinyPNG when a key was supplied, Pillow locally
    otherwise. Default replaces the original file in place; with
    keep_original the compressed copy lands as 'name (1).ext' beside it."""
    from conversion.converter import IMAGE_EXTS, unique_dest

    src = ctx.check_path(args["path"], write=True)
    if not src.is_file():
        raise OpDenied("not a file")
    ext = src.suffix.lower().lstrip(".")
    if ext not in IMAGE_EXTS:
        raise OpDenied(f".{ext} isn't a compressible image")
    before = src.stat().st_size

    data, engine = None, "tinypng"
    if args.get("api_key"):
        try:
            data = await _tinify(src.read_bytes(), args["api_key"])
        except Exception as exc:
            log.warning("tinify failed — local fallback: %s", exc)
    if data is None:
        engine = "pillow"
        try:
            data = await asyncio.to_thread(_pillow_shrink, src)
        except Exception as exc:
            raise OpDenied(f"compression failed: {exc}") from exc
    if not data or len(data) >= before:
        raise OpDenied("already as small as it gets — nothing saved")

    dest = (unique_dest(src.parent, src.stem, ext)
            if args.get("keep_original") else src)
    dest.write_bytes(data)
    return {"path": str(dest), "name": dest.name, "engine": engine,
            "before": before, "after": len(data),
            "saved_pct": round(100.0 - 100.0 * len(data) / before, 1)}


# ── open on the device ───────────────────────────────────────────────────────

async def op_open_file(ctx: AgentContext, args: dict) -> dict:
    """Launch a file with the OS default app — the remote double-click.
    Restricted to owner-issued ops (_owner_op): letting a colleague
    launch paths on this machine would be remote code execution."""
    if not getattr(ctx, "owner_op", False):
        raise OpDenied("only the device owner can open files on this computer")
    src = ctx.check_path(args["path"])
    if not src.is_file():
        raise OpDenied("not a file")
    if os.name == "nt":
        os.startfile(str(src))  # noqa: S606 — the point IS launching the file
    else:
        import subprocess
        subprocess.Popen(
            ["open" if platform.system() == "Darwin" else "xdg-open",
             str(src)])
    return {"opened": str(src)}


# ── LAN-direct transfers ─────────────────────────────────────────────────────

async def op_lan_receive(ctx: AgentContext, args: dict) -> dict:
    """Register a single-use receive token for an inbound LAN push. The
    cloud issues the token to both agents; without it a random LAN peer
    cannot drop files on this machine."""
    lan = getattr(ctx, "lan", None)
    if lan is None or lan.port is None:
        raise OpDenied("LAN listener unavailable on this machine")
    # the receiver's WSS send is captured so progress can reach the cloud
    lan.expect(args["transfer_id"], args["token"], send=ctx.send)
    return {"port": lan.port, "ok": True}


async def op_lan_push(ctx: AgentContext, args: dict) -> dict:
    """Push a local file/folder straight to a nearby agent over the LAN —
    the bytes never touch the internet."""
    from networking.lan import push_file

    transfer_id = args["transfer_id"]
    path = ctx.check_path(args["path"])
    src, name, tmp = await _transferable_source(ctx, transfer_id, path)
    hosts = [h for h in args.get("hosts") or [] if isinstance(h, str) and h]
    if not hosts:
        raise OpDenied("no receiver address")
    try:
        result = await push_file(
            hosts, int(args["port"]), args["token"], transfer_id, src,
        )
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    st = ctx.transfer_state(transfer_id)
    st.name = name
    st.size = result["sent"]
    st.received = result["sent"]
    st.direction = "out"
    st.dest = Path(result.get("written", "") or "")
    ctx.note_transfer(st, ok=True)
    return {"sent": result["sent"], "sha256": result["sha256"], "name": name}


def _update_index_path(ctx: AgentContext, old: Path, new: Path) -> None:
    ctx.conn.execute(
        "UPDATE files SET rel_path = ?, name = ? WHERE name = ? AND deleted = 0",
        (str(new), new.name, old.name),
    )
    ctx.conn.commit()


def _draw_cursor(im, origin: tuple[int, int],
                 tinted: bool = False) -> tuple[int, int] | None:
    """Overlay a recognizable cursor glyph at the real pointer position —
    PIL's ImageGrab doesn't include the cursor. Returns the image-space
    position so the caller can fold it into the frame hash (movement must
    look 'changed'). Windows only; macOS uses `screencapture -C` which
    captures the real cursor. `tinted` = NetSync-purple, shown when the
    session grants remote control so the watched PC can tell."""
    if platform.system() != "Windows":
        return None
    import ctypes
    from ctypes import wintypes
    from PIL import ImageDraw
    pt = wintypes.POINT()
    # physical coords — must match ImageGrab's physical-pixel capture, or
    # display scaling (125%/150%) shifts the pointer off its real spot
    get = getattr(ctypes.windll.user32, "GetPhysicalCursorPos", None) \
        or ctypes.windll.user32.GetCursorPos
    if not get(ctypes.byref(pt)):
        return None
    px, py = pt.x - origin[0], pt.y - origin[1]
    draw = ImageDraw.Draw(im)
    # classic arrow, dark outline + white fill — sized to the display so it
    # stays the same visual size on 1080p and 4K panels
    s = max(1.0, im.height / 1080)
    outer = [(0, 0), (0, 20), (5, 15.5), (8.5, 22), (10.8, 21),
             (8.4, 15), (15.5, 15)]
    inner = [(1.2, 1.6), (2.6, 13.5), (5.4, 10.9), (8.2, 16.2),
             (9.6, 15.5), (7.9, 10.5), (12.5, 10.5)]
    outline = (91, 51, 214) if tinted else (10, 10, 10)
    fill = (167, 139, 250) if tinted else (255, 255, 255)
    draw.polygon([(x * s + px, y * s + py) for x, y in outer],
                 fill=outline, outline=(0, 0, 0))
    draw.polygon([(x * s + px, y * s + py) for x, y in inner],
                 fill=fill)
    return (px, py)


class _DpiAware:
    """Per-monitor-v2 DPI awareness for the capture thread. Without it,
    monitor rects + cursor come back in *scaled* coords while ImageGrab
    captures physical pixels — the cursor lands in the wrong place on any
    display that isn't at 100%."""

    def __enter__(self):
        self.prev = self.fn = None
        if platform.system() == "Windows":
            import ctypes
            fn = getattr(ctypes.windll.user32,
                         "SetThreadDpiAwarenessContext", None)
            if fn:
                fn.restype = ctypes.c_void_p
                fn.argtypes = [ctypes.c_void_p]
                self.fn = fn
                self.prev = fn(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        return self

    def __exit__(self, *exc):
        if self.fn and self.prev:
            self.fn(self.prev)
        return False


def _monitors() -> list[dict]:
    """Virtual-screen rectangles, primary first (Windows). Other platforms
    report nothing — the caller falls back to a full-desktop grab."""
    if platform.system() != "Windows":
        return []
    import ctypes
    from ctypes import wintypes
    rects: list[dict] = []
    Proc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def _cb(hm, hdc, r, lp):
        x = r.contents
        rects.append({"l": x.left, "t": x.top, "r": x.right, "b": x.bottom})
        return True

    ctypes.windll.user32.EnumDisplayMonitors(0, 0, Proc(_cb), 0)
    rects.sort(key=lambda m: not (m["l"] == 0 and m["t"] == 0))  # primary first
    return rects


def _grab_frame(args: dict) -> dict:
    """One JPEG frame of the desktop — all monitors stitched together, or
    a single one when `monitor` selects it. `prev_hash` = the viewer's
    last frame fingerprint — when the screen hasn't visibly changed we
    send back ~200 bytes instead of a ~100 KB jpeg, so an idle desktop
    costs almost nothing to watch."""
    with _DpiAware():
        return _grab_frame_inner(args)


def _caret_active() -> bool:
    """Is the foreground app showing a blinking text caret? = a text
    field is focused — the phone viewer uses this to summon its soft
    keyboard only when typing is actually possible. Windows only;
    GetGUIThreadInfo on the foreground thread, GUI_CARETBLINKING=1."""
    if platform.system() != "Windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class GUITHREADINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD),
                        ("flags", wintypes.DWORD),
                        ("hwndActive", wintypes.HWND),
                        ("hwndFocus", wintypes.HWND),
                        ("hwndCapture", wintypes.HWND),
                        ("hwndMenuOwner", wintypes.HWND),
                        ("hwndMoveSize", wintypes.HWND),
                        ("hwndCaret", wintypes.HWND),
                        ("rcCaret", wintypes.RECT)]

        u32 = ctypes.windll.user32
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(gti)
        fg = u32.GetForegroundWindow()
        tid = u32.GetWindowThreadProcessId(fg, None)
        if not u32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            return False
        return bool(gti.flags & 1)
    except Exception:
        return False


def _grab_frame_inner(args: dict) -> dict:
    import io
    from PIL import Image, ImageGrab
    mons = _monitors()
    idx = -1
    try:
        idx = int(args["monitor"]) if args.get("monitor") is not None else -1
    except (TypeError, ValueError):
        idx = -1
    if platform.system() == "Darwin":
        # screencapture -C draws the real cursor into the shot for free
        try:
            import subprocess
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp = tf.name
            subprocess.run(["screencapture", "-x", "-C", tmp],
                           check=True, timeout=15)
            im = Image.open(tmp); im.load()
            os.unlink(tmp)
        except Exception:
            im = ImageGrab.grab()
        origin = (0, 0)
        cursor_pos = None
    else:
        if 0 <= idx < len(mons):
            m = mons[idx]
            try:
                im = ImageGrab.grab(bbox=(m["l"], m["t"], m["r"], m["b"]),
                                    all_screens=True)
            except TypeError:
                im = ImageGrab.grab()
            origin = (m["l"], m["t"])
        else:
            idx = -1
            try:
                im = ImageGrab.grab(all_screens=True)
            except TypeError:
                im = ImageGrab.grab()
            # the stitched image starts at the union of the display
            # rects — GetSystemMetrics reports logical coords that don't
            # match the physical-pixel capture under display scaling
            origin = (min(m["l"] for m in mons),
                      min(m["t"] for m in mons)) if mons else (0, 0)
        cursor_pos = _draw_cursor(im, origin, tinted=bool(args.get("control")))
    # fingerprint the visible content at tiny res — catches window/text
    # changes, ignores compression noise. The cursor position goes in too,
    # or a moving pointer on a static desktop would look "unchanged".
    # reduce() is an integer box-average, ~4x cheaper than resize(), and
    # still catches a single typed character (it shifts a block's average)
    small = im.reduce(max(1, im.width // 120))
    key = small.tobytes() + (
        f"{cursor_pos[0]},{cursor_pos[1]}".encode() if cursor_pos else b"")
    h = hashlib.md5(key).hexdigest()
    monitors = [{"index": i,
                 "primary": m["l"] == 0 and m["t"] == 0,
                 "width": m["r"] - m["l"], "height": m["b"] - m["t"]}
                for i, m in enumerate(mons)]
    caret = _caret_active()
    if h == args.get("prev_hash"):
        return {"unchanged": True, "hash": h, "caret": caret,
                "monitor": idx, "monitors": monitors}
    max_w = int(args.get("max_width") or 1280)
    if im.width > max_w:
        # BOX (area average) keeps text crisp on small downscales and is the
        # cheapest smooth filter — resize was the biggest CPU slice
        im = im.resize(
            (max_w, max(1, round(im.height * max_w / im.width))),
            Image.BOX)
    buf = io.BytesIO()
    # no optimize=True: it's a second Huffman pass for ~3% smaller files
    im.convert("RGB").save(buf, "JPEG",
                           quality=int(args.get("quality") or 50))
    payload = buf.getvalue()
    # binary=True: the coordinator ships the bytes as a raw WebSocket frame
    # instead of base64-in-JSON (-25% on the upload leg). Only set by
    # backends that understand binary frames.
    body = ({"jpeg_bytes": payload} if args.get("binary")
            else {"jpeg": base64.b64encode(payload).decode()})
    return {**body,
            "hash": h, "caret": caret, "monitor": idx,
            "monitors": monitors,
            "width": im.width, "height": im.height,
            "size": len(payload)}


async def op_screenshot(ctx: AgentContext, args: dict) -> dict:
    """Dashboard live-view frame — ImageGrab blocks, so it runs off the
    event loop to keep the WS heartbeat alive."""
    try:
        return await asyncio.to_thread(_grab_frame, args)
    except Exception as exc:
        raise OpDenied(f"screen capture failed: {exc}")


# ── remote input injection ───────────────────────────────────────────────────
# The viewer sends pointer/key events in *capture-image* pixels plus the
# monitor index that produced the frame; we map them back onto the virtual
# desktop. Consent already happened in the cloud — if this op runs, the
# owner allowed it.

_WIN_HELD: set[int] = set()   # VKs held via remote keydown
_WIN_PMODS: set[int] = set()  # VKs held via pointer/scroll event flags


def _win_held() -> set[int]:
    return _WIN_HELD


def _win_pmods() -> set[int]:
    return _WIN_PMODS


# letters/digits → their VK, for modifier chords (Ctrl+C etc.) — a unicode
# send can't participate in a chord, it just types the letter
_CHAR_VK: dict[str, int] = {**{chr(c): 0x41 + i for i, c in enumerate(range(ord("A"), ord("Z") + 1))},
                            **{str(d): 0x30 + d for d in range(10)}}


_VK = {  # browser key names → Windows virtual keys
    "Enter": 0x0D, "Backspace": 0x08, "Tab": 0x09, "Escape": 0x1B,
    "Delete": 0x2E, "Home": 0x24, "End": 0x23, "PageUp": 0x21,
    "PageDown": 0x22, "ArrowLeft": 0x25, "ArrowUp": 0x26,
    "ArrowRight": 0x27, "ArrowDown": 0x28, " ": 0x20,
    "Shift": 0x10, "Control": 0x11, "Alt": 0x12, "Meta": 0x5B,
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74,
    "F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79,
    "F11": 0x7A, "F12": 0x7B,
}


def _input_region(args: dict) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the area the frame covers — the selected monitor,
    or the whole virtual desktop."""
    mons = _monitors()
    try:
        idx = int(args["monitor"]) if args.get("monitor") is not None else -1
    except (TypeError, ValueError):
        idx = -1
    if 0 <= idx < len(mons):
        m = mons[idx]
        return m["l"], m["t"], m["r"] - m["l"], m["b"] - m["t"]
    if mons:
        # union of every display — GetSystemMetrics(78/79) reports
        # logical coords even under DPI awareness, which breaks the
        # capture→desktop mapping on scaled screens
        return (min(m["l"] for m in mons), min(m["t"] for m in mons),
                max(m["r"] for m in mons) - min(m["l"] for m in mons),
                max(m["b"] for m in mons) - min(m["t"] for m in mons))
    # non-Windows fallback: the capture covers the primary display
    from PIL import ImageGrab
    try:
        im = ImageGrab.grab()
        return 0, 0, im.width, im.height
    except Exception:
        return 0, 0, 1920, 1080


def _inject_events(events: list, args: dict) -> int:
    rx, ry, rw, rh = _input_region(args)
    fw = float(args.get("frame_width") or rw) or 1
    fh = float(args.get("frame_height") or rh) or 1
    sx, sy = rw / fw, rh / fh

    def px(e):
        return round(rx + float(e.get("x", 0)) * sx), \
               round(ry + float(e.get("y", 0)) * sy)

    n = 0
    if platform.system() == "Windows":
        import ctypes
        u32 = ctypes.windll.user32
        BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010),
                   "middle": (0x0020, 0x0040)}
        held = _win_held()          # VKs held by remote keydown
        pmods = _win_pmods()        # VKs held by pointer/scroll flags

        def sync_mods(e):
            """Reconcile flag modifiers with the remote side — press ones
            newly flagged, release ones dropped. Lives across batches so
            Ctrl+wheel zoom and Shift+click-drag work."""
            for flag, mvk in (("ctrl", 0x11), ("alt", 0x12),
                              ("shift", 0x10), ("meta", 0x5B)):
                if e.get(flag):
                    if mvk not in held and mvk not in pmods:
                        u32.keybd_event(mvk, 0, 0, 0)
                    pmods.add(mvk)
                elif mvk in pmods:
                    pmods.discard(mvk)
                    if mvk not in held:
                        u32.keybd_event(mvk, 0, 0x0002, 0)

        for e in events:
            t = e.get("t")
            x, y = px(e)
            if t != "keyup" and t != "release_all":
                sync_mods(e)
            if t == "move":
                u32.SetCursorPos(x, y)
            elif t in ("click", "doubleclick", "down", "up"):
                u32.SetCursorPos(x, y)
                dn, up = BUTTONS.get(e.get("button", "left"),
                                     BUTTONS["left"])
                if t == "down":
                    u32.mouse_event(dn, 0, 0, 0, 0)
                elif t == "up":
                    u32.mouse_event(up, 0, 0, 0, 0)
                else:
                    times = 2 if t == "doubleclick" else 1
                    for _ in range(times):
                        u32.mouse_event(dn, 0, 0, 0, 0)
                        u32.mouse_event(up, 0, 0, 0, 0)
            elif t == "scroll":
                u32.SetCursorPos(x, y)
                dy = float(e.get("dy", 0))
                if dy:
                    u32.mouse_event(0x0800, 0, 0,
                                    int(round(-dy / 40) * 120), 0)
                dx = float(e.get("dx", 0))
                if dx:
                    u32.mouse_event(0x01000, 0, 0,
                                    int(round(dx / 40) * 120), 0)
            elif t == "keydown":
                key = str(e.get("key", ""))
                vk = _VK.get(key)
                if (vk is None and len(key) == 1
                        and (e.get("ctrl") or e.get("alt") or e.get("meta"))):
                    # chords like Ctrl+C need a real VK, not a unicode char
                    vk = _CHAR_VK.get(key.upper())
                if vk is not None:
                    u32.keybd_event(vk, 0, 0, 0)
                    held.add(vk)      # stays down until keyup
                elif len(key) == 1:
                    _send_unicode(key)  # characters can't be "held"
            elif t == "keyup":
                vk = _VK.get(str(e.get("key", "")))
                if vk is not None and vk in held:
                    held.discard(vk)
                    u32.keybd_event(vk, 0, 0x0002, 0)
            elif t == "key":
                # legacy single-shot path (older viewers): tap with mods
                key = str(e.get("key", ""))
                vk = _VK.get(key)
                if vk is not None:
                    u32.keybd_event(vk, 0, 0, 0)
                    u32.keybd_event(vk, 0, 0x0002, 0)
                elif len(key) == 1:
                    _send_unicode(key)
            elif t == "release_all":
                for vk in list(held) + list(pmods):
                    u32.keybd_event(vk, 0, 0x0002, 0)
                held.clear()
                pmods.clear()
            n += 1
        return n

    if platform.system() == "Darwin":
        return _inject_mac(events, px)
    raise OpDenied("remote input is not supported on this OS")


def _send_unicode(ch: str) -> None:
    """One Unicode character via SendInput (Windows). The INPUT union must
    span the largest member (MOUSEINPUT=32B) — SendInput silently drops
    events when cbSize is undersized, which is why keys 'failed' quietly."""
    import ctypes
    from ctypes import wintypes

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class INPUT_I(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT),
                    ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("ii", INPUT_I)]

    KEYEVENTF_UNICODE, KEYEVENTF_KEYUP = 0x0004, 0x0002
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = INPUT(type=1)
        inp.ii.ki = KEYBDINPUT(0, ord(ch), flags, 0, 0)
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp),
                                     ctypes.sizeof(inp))


def _inject_mac(events: list, px) -> int:
    """CGEvent injection (macOS) — requires Accessibility permission."""
    import ctypes
    cf = ctypes.CDLL("/System/Library/Frameworks/Quartz.framework/"
                     "Quartz")
    cf.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cf.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
    cf.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p

    class P(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]

    kPost = 0   # kCGHIDEventTap
    kMove, kLDn, kLUp, kRDn, kRUp = 5, 1, 2, 3, 4
    # CGEventSetFlags modifier masks — applied directly to each event so
    # chords (Ctrl+drag, Shift+click, Cmd+wheel) need no held key state
    MODF = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000,
            "meta": 0x100000}

    def flags(e):
        m = 0
        for f, v in MODF.items():
            if e.get(f):
                m |= v
        return m

    held = _mac_held()
    n = 0
    for e in events:
        t = e.get("t")
        x, y = px(e)
        pt = P(x, y)
        if t == "move":
            ev = cf.CGEventCreateMouseEvent(None, kMove, pt, 0)
            cf.CGEventSetFlags(ev, flags(e))
        elif t in ("down", "up"):
            btn = e.get("button", "left")
            et = kRDn if (btn == "right" and t == "down") else \
                 kRUp if (btn == "right" and t == "up") else \
                 kLDn if t == "down" else kLUp
            ev = cf.CGEventCreateMouseEvent(None, et, pt, 0)
            cf.CGEventSetFlags(ev, flags(e))
        elif t in ("click", "doubleclick"):
            btn = e.get("button", "left")
            dn, up = (kRDn, kRUp) if btn == "right" else (kLDn, kLUp)
            ev1 = cf.CGEventCreateMouseEvent(None, dn, pt, 0)
            ev2 = cf.CGEventCreateMouseEvent(None, up, pt, 0)
            cf.CGEventSetFlags(ev1, flags(e)); cf.CGEventSetFlags(ev2, flags(e))
            cf.CGEventPost(kPost, ev1); cf.CGEventPost(kPost, ev2)
            cf.CFRelease(ev1); cf.CFRelease(ev2)
            n += 1
            continue
        elif t == "scroll":
            ev = cf.CGEventCreateScrollWheelEvent(
                None, 1, 1, int(-float(e.get("dy", 0)) / 40))
            cf.CGEventSetFlags(ev, flags(e))
            cf.CGEventPost(kPost, ev); cf.CFRelease(ev)
            n += 1
            continue
        elif t == "keydown":
            _mac_key(str(e.get("key", "")), cf, e, held, down=True)
            n += 1
            continue
        elif t == "keyup":
            _mac_key(str(e.get("key", "")), cf, e, held, down=False)
            n += 1
            continue
        elif t == "key":
            # legacy single-shot: tap with flag modifiers attached
            _mac_key(str(e.get("key", "")), cf, e, held, down=True)
            _mac_key(str(e.get("key", "")), cf, e, held, down=False)
            n += 1
            continue
        elif t == "release_all":
            for k in list(held):
                ev = cf.CGEventCreateKeyboardEvent(None, k, False)
                cf.CGEventPost(kPost, ev); cf.CFRelease(ev)
            held.clear()
            n += 1
            continue
        else:
            continue
        cf.CGEventPost(kPost, ev)
        cf.CFRelease(ev)
        n += 1
    return n


_MAC_VK = {"Enter": 36, "Tab": 48, "Backspace": 51, "Escape": 53,
           "Delete": 117, "Home": 115, "End": 119, "PageUp": 116,
           "PageDown": 121, "ArrowLeft": 123, "ArrowRight": 124,
           "ArrowDown": 125, "ArrowUp": 126, " ": 49, "Shift": 56,
           "Control": 59, "Alt": 58, "Meta": 55}


_MAC_HELD: set[int] = set()   # CGKeyCodes held via remote keydown


def _mac_held() -> set[int]:
    return _MAC_HELD


# letters/digits → macOS keycodes for modifier chords (Cmd+C etc.)
_MAC_CHAR = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5,
             "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
             "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18,
             "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24,
             "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30,
             "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37,
             "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
             "/": 44, "n": 45, "m": 46, ".": 47, "`": 50}


def _mac_flags(e) -> int:
    m = 0
    for f, v in (("shift", 0x20000), ("ctrl", 0x40000),
                 ("alt", 0x80000), ("meta", 0x100000)):
        if e.get(f):
            m |= v
    return m


def _mac_key(key: str, cf, e, held: set[int], down: bool) -> None:
    vk = _MAC_VK.get(key)
    if vk is None and len(key) == 1:
        vk = _MAC_CHAR.get(key.lower())
    if vk is None:
        return
    ev = cf.CGEventCreateKeyboardEvent(None, vk, down)
    if ev:
        cf.CGEventSetFlags(ev, _mac_flags(e))
        cf.CGEventPost(0, ev)
        cf.CFRelease(ev)
    if down:
        held.add(vk)
    else:
        held.discard(vk)


def _inject_safe(events: list, args: dict) -> int:
    with _DpiAware():
        return _inject_events(events, args)


async def op_screen_input(ctx: AgentContext, args: dict) -> dict:
    """Remote-control events — pointer moves/clicks/scrolls and keys —
    executed off the event loop. Cloud enforces consent before this op is
    ever dispatched to the machine."""
    events = args.get("events")
    if not isinstance(events, list) or not events:
        raise OpDenied("events must be a non-empty list")
    try:
        applied = await asyncio.to_thread(_inject_safe, events[:100], args)
    except OpDenied:
        raise
    except Exception as exc:
        raise OpDenied(f"input injection failed: {exc}")
    return {"applied": applied}


HANDLERS: dict[str, Callable[[AgentContext, dict], Awaitable[dict]]] = {
    "browse_folder": op_browse_folder,
    "search_files": op_search_files,
    "download_file": op_download_file,
    "rename_file": op_rename_file,
    "move_file": op_move_file,
    "copy_file": op_copy_file,
    "delete_file": op_delete_file,
    "create_folder": op_create_folder,
    "send_file": op_send_file,
    "sys_info": op_sys_info,
    "convert_document": op_convert_document,
    "compress_image": op_compress_image,
    "open_file": op_open_file,
    "screenshot": op_screenshot,
    "screen_input": op_screen_input,
    "lan_receive": op_lan_receive,
    "lan_push": op_lan_push,
}
