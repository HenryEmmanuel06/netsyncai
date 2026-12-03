"""Local folder indexing into SQLite FTS5.

Only folders the local user explicitly registers are indexed — indexing is
never implicit. Reindexing reconciles on-disk state (adds, modifies, marks
missing files deleted) and preserves stable file_ids across renames.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

# Software-project defaults per spec; user-configurable via agent_settings.
DEFAULT_IGNORES: frozenset[str] = frozenset({
    "node_modules", ".next", ".git", ".vercel", "__pycache__",
    ".env", ".env.local", ".env.development", ".env.production",
    "dist", "build", ".turbo", ".cache", ".netsync-partial",
})


def ignored_file_name(name: str) -> bool:
    """File names that are editor locks or partial transfers — never indexed
    or synced. Office writes `~$`/`~WRL` scratch locks while a document is
    open; browsers leave .crdownload/.part while downloading."""
    if name.startswith(("~$", "~WRL", "~", ".~lock.")) and (
        name.startswith(("~$", "~WRL", ".~lock.")) or name.endswith(".tmp")
    ):
        return True
    return name.endswith((".crdownload", ".part", ".partial"))

CHUNK = 1024 * 1024
HASH_MAX_SIZE = 200 * 1024 * 1024  # skip hashing files >200MB at index time


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class IndexStats:
    added: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0


def register_folder(
    conn: sqlite3.Connection,
    path: str | Path,
    label: str = "",
    access: str = "read",
) -> int:
    if access not in ("none", "read", "readwrite"):
        raise ValueError(f"bad access level: {access}")
    p = str(Path(path).resolve())
    conn.execute(
        "INSERT INTO indexed_folders (path, label, access) VALUES (?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET label = excluded.label, access = excluded.access",
        (p, label, access),
    )
    conn.commit()
    return conn.execute(
        "SELECT id FROM indexed_folders WHERE path = ?", (p,)
    ).fetchone()["id"]


def index_folder(
    conn: sqlite3.Connection,
    folder_id: int,
    ignores: frozenset[str] = DEFAULT_IGNORES,
    progress: dict | None = None,
) -> IndexStats:
    """Walk a registered folder and reconcile the `files` table."""
    row = conn.execute(
        "SELECT path FROM indexed_folders WHERE id = ?", (folder_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"unknown folder_id {folder_id}")
    root = Path(row["path"])
    stats = IndexStats()
    seen: set[str] = set()
    pending = 0  # writes since last commit — batch so other ops aren't starved

    if progress is not None:
        # quick pre-scan so the UI can show a real percentage — listing names
        # is a fraction of the stat/hash/index work below
        total = 0
        if root.is_file():
            total = 1
        else:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in ignores]
                total += len([f for f in filenames if f not in ignores])
        progress["total"], progress["done"] = total, 0

    if root.is_file():
        # a registered "folder" may be a single shared file — index just it
        try:
            st = root.stat()
            digest = sha256_file(root) if st.st_size <= HASH_MAX_SIZE else None
            existing = conn.execute(
                "SELECT id FROM files WHERE folder_id = ? AND rel_path = ? AND deleted = 0",
                (folder_id, root.name),
            ).fetchone()
            if not existing:
                conn.execute(
                    "INSERT INTO files (folder_id, file_id, rel_path, name, ext, size, mtime, sha256) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (folder_id, str(uuid.uuid4()), root.name, root.name,
                     root.suffix.lower(), st.st_size, st.st_mtime, digest),
                )
                conn.commit()
                stats.added += 1
        except OSError:
            stats.skipped += 1
        return stats

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ignores]
        for fname in filenames:
            if fname in ignores or ignored_file_name(fname):
                stats.skipped += 1
                continue
            if progress is not None:
                progress["done"] += 1
            full = Path(dirpath) / fname
            try:
                rel = str(full.relative_to(root))
                st = full.stat()
            except (OSError, ValueError):
                stats.skipped += 1
                continue
            seen.add(rel)

            existing = conn.execute(
                "SELECT id, size, mtime FROM files "
                "WHERE folder_id = ? AND rel_path = ? AND deleted = 0",
                (folder_id, rel),
            ).fetchone()

            digest = None
            if st.st_size <= HASH_MAX_SIZE:
                try:
                    digest = sha256_file(full)
                except OSError:
                    pass

            if existing and existing["size"] == st.st_size and existing["mtime"] == st.st_mtime:
                continue  # unchanged

            if existing:
                conn.execute(
                    "UPDATE files SET name=?, ext=?, size=?, mtime=?, sha256=?, deleted=0 "
                    "WHERE id=?",
                    (fname, full.suffix.lower(), st.st_size, st.st_mtime, digest, existing["id"]),
                )
                _record_revision(conn, existing["id"], digest, st.st_size, st.st_mtime)
                stats.updated += 1
            else:
                conn.execute(
                    "INSERT INTO files (folder_id, file_id, rel_path, name, ext, size, mtime, sha256) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (folder_id, str(uuid.uuid4()), rel, fname, full.suffix.lower(),
                     st.st_size, st.st_mtime, digest),
                )
                new_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                _record_revision(conn, new_id, digest, st.st_size, st.st_mtime)
                stats.added += 1

            pending += 1
            if pending >= 200:
                conn.commit()
                pending = 0

    # anything indexed but not seen on disk is gone
    stale = conn.execute(
        "SELECT id FROM files WHERE folder_id = ? AND deleted = 0", (folder_id,)
    ).fetchall()
    for s in stale:
        rel = conn.execute("SELECT rel_path FROM files WHERE id = ?", (s["id"],)).fetchone()["rel_path"]
        if rel not in seen:
            conn.execute("UPDATE files SET deleted = 1 WHERE id = ?", (s["id"],))
            stats.deleted += 1

    conn.commit()
    return stats


def _record_revision(conn, file_row_id: int, digest: str | None, size: int, mtime: float) -> None:
    conn.execute(
        "INSERT INTO file_revisions (file_row_id, sha256, size, mtime) VALUES (?,?,?,?)",
        (file_row_id, digest or "", size, mtime),
    )


def _fts_query(user_query: str) -> str:
    """Turn free text into a safe FTS5 query: quoted tokens, prefix match."""
    tokens = [t for t in user_query.replace('"', " ").split() if t]
    if not tokens:
        return '""'
    return " ".join(f'"{t}"*' for t in tokens)


def search_files(
    conn: sqlite3.Connection,
    query: str,
    ext: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """FTS5 prefix search over name/rel_path/ext. Returns metadata only.

    `rel_path` is relative to its indexed folder; `path` is absolute and is
    what remote operations (download/rename/…) must be given."""
    q = query.strip()
    cols = """
        SELECT f.file_id, f.rel_path, f.name, f.ext, f.size, f.mtime,
               f.sha256, f.folder_id, d.path AS root
        FROM files f JOIN indexed_folders d ON d.id = f.folder_id
        WHERE f.deleted = 0 AND d.access != 'none'
    """
    if q:
        # three tiers, best first:
        #   0  name starts with the query        "am" → "Amazon.pdf"
        #   1  a word in the name/path starts with it (FTS prefix)
        #   2  name merely contains it anywhere   "am" → "program.txt"
        # LIKE is case-insensitive for ASCII in SQLite.
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        fts_ids = "SELECT rowid FROM files_fts WHERE files_fts MATCH ?"
        sql = cols + f"""
            AND (f.name LIKE ? ESCAPE '\\' OR f.id IN ({fts_ids}))
        """
        params: list = [f"%{like}%", _fts_query(q)]
        order = f"""
            ORDER BY CASE
                WHEN f.name LIKE ? ESCAPE '\\' THEN 0
                WHEN f.id IN ({fts_ids}) THEN 1
                ELSE 2 END,
              length(f.name), f.name
        """
        order_params: list = [f"{like}%", _fts_query(q)]
    else:
        sql, params = cols, []
        order, order_params = " ORDER BY f.name", []
    if ext:
        sql += " AND f.ext = ?"
        params.append(ext if ext.startswith(".") else f".{ext}")
    sql += order + " LIMIT ? OFFSET ?"
    params += order_params + [limit, offset]
    out = []
    for r in conn.execute(sql, params).fetchall():
        row = dict(r)
        row["path"] = str(Path(row.pop("root")) / row["rel_path"])
        out.append(row)
    return out


_TOKEN_SPLIT = re.compile(r"[^0-9a-z]+")


def match_tier(name: str, rel_path: str, ext: str, q: str) -> int | None:
    """Rank like search_files' SQL ordering: 0 = name starts with q,
    1 = a word in the FTS columns (name/rel_path/ext) starts with q,
    2 = name merely contains q. None = no match."""
    n = name.lower()
    if n.startswith(q):
        return 0
    if any(t.startswith(q)
           for t in _TOKEN_SPLIT.split(f"{n}\\{rel_path.lower()}\\{ext.lower()}")):
        return 1
    return 2 if q in n else None


def live_search_files(
    conn: sqlite3.Connection,
    query: str,
    ext: str | None = None,
) -> list[dict]:
    """Filesystem scan over shared roots for query hits the index hasn't
    seen yet — a file dropped or uploaded between reindex passes (~10 min)
    stays searchable. Same row shape as search_files; file_id/sha256 are
    None until the periodic index picks the file up."""
    q = query.strip().lower()
    if not q:
        return []
    want_ext = (
        (ext if ext.startswith(".") else f".{ext}").lower() if ext else None
    )
    out: list[dict] = []

    def _hit(root_path: Path, folder_id: int, full: Path, rel: str) -> None:
        suffix = full.suffix.lower()
        if want_ext and suffix != want_ext:
            return
        if match_tier(full.name, rel, suffix, q) is None:
            return
        try:
            st = full.stat()
        except OSError:
            return
        out.append({
            "file_id": None, "rel_path": rel, "name": full.name, "ext": suffix,
            "size": st.st_size, "mtime": st.st_mtime, "sha256": None,
            "folder_id": folder_id, "path": str(full),
        })

    for f in conn.execute(
        "SELECT id, path FROM indexed_folders WHERE access != 'none'"
    ).fetchall():
        root = Path(f["path"])
        if root.is_file():
            _hit(root, f["id"], root, root.name)
            continue
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in DEFAULT_IGNORES]
            for fn in filenames:
                if fn in DEFAULT_IGNORES or ignored_file_name(fn):
                    continue
                full = Path(dirpath) / fn
                try:
                    rel = str(full.relative_to(root))
                except ValueError:
                    continue
                _hit(root, f["id"], full, rel)
    return out


def list_folder_children(conn: sqlite3.Connection, folder_id: int, prefix: str = "") -> list[dict]:
    """Direct children of a path prefix inside an indexed folder."""
    like = f"{prefix}%" if prefix else "%"
    rows = conn.execute(
        "SELECT rel_path, name, ext, size, mtime, file_id FROM files "
        "WHERE folder_id = ? AND deleted = 0 AND rel_path LIKE ?",
        (folder_id, like),
    ).fetchall()
    depth = prefix.count(os.sep) + (1 if prefix else 0)
    out, dirs = [], set()
    for r in rows:
        parts = r["rel_path"].split(os.sep)
        if len(parts) == depth + 1:
            out.append(dict(r))
        else:
            dirs.add(os.sep.join(parts[: depth + 1]))
    for d in sorted(dirs):
        out.append({"rel_path": d, "name": Path(d).name, "is_dir": True})
    return out
