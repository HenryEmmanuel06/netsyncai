"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, MouseEvent as ReactMouseEvent } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  ArrowLeft, Check, ChevronDown, ChevronRight, CloudOff, Download, ExternalLink, Eye, FileText, Folder,
  FolderPlus, FolderX, HardDrive, LayoutGrid, List, ListChecks, Monitor, MonitorPlay, MonitorSmartphone, MoreHorizontal, Pencil, Plus,
  Link2, Minimize2, Replace, Search, Share2, Tag, Trash2, Upload, X,
} from "lucide-react";
import { API_URL_BACKUP, activeUrl, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { useTransfers } from "@/components/TransferCenter";
import {
  ConfirmDialog, Dropdown, EmptyState, FileIcon, FolderArt, Modal, PageHeader, PageSkeleton, Spinner, StatusDot,
} from "@/components/ui";
import { basename, formatBytes, formatDate, parentPath, timeAgo } from "@/lib/format";
import { ScreenViewer } from "@/components/ScreenViewer";
import type { Device, RemoteFileEntry, SharedFolder } from "@/types";

interface Root { path: string; label: string; access: string }

interface Picker {
  id: string;             // device id or `shared:<shareId>`
  label: string;
  deviceId: string;
  status: string;
  startPath: string;
  shared?: SharedFolder;
}

function filesFetch<T>(path: string, token: string, init?: RequestInit) {
  return apiFetch<T>(path, token, init);
}

const SORT_OPTIONS = [
  { value: "name-asc", label: "Name A → Z" },
  { value: "name-desc", label: "Name Z → A" },
  { value: "date-new", label: "Newest first" },
  { value: "date-old", label: "Oldest first" },
  { value: "size-big", label: "Largest first" },
  { value: "size-small", label: "Smallest first" },
];

const ACCESS_META: Record<string, { label: string; desc: string }> = {
  read: { label: "View only", desc: "Colleagues can browse and download" },
  readwrite: { label: "Full access", desc: "Colleagues can also add, rename and delete" },
  granted: { label: "Shared with you", desc: "" },
};

const FILE_ROOT_RE = /\.[A-Za-z0-9]{1,8}$/;

/** ".png" for "photo.png"; "" for "README", ".env" or "folder." */
function fileExt(name: string): string {
  const i = name.lastIndexOf(".");
  return i > 0 && i < name.length - 1 ? name.slice(i) : "";
}

/** What a file can be converted to — mirrors the agent's table in
 * desktop_agent/conversion/converter.py (the agent re-validates). */
const IMG_TARGETS = ["png", "jpg", "webp", "bmp", "gif", "tiff", "pdf"];
const DOC_TARGETS = ["pdf", "docx", "odt", "rtf", "txt", "html"];
const SHEET_TARGETS = ["pdf", "xlsx", "ods", "csv", "html"];
const SLIDE_TARGETS = ["pdf", "pptx", "odp"];
const CONVERT_TABLE: Record<string, string[]> = {
  ...Object.fromEntries(["png", "jpg", "jpeg", "webp", "bmp", "gif", "tiff", "tif"].map((e) => [e, IMG_TARGETS])),
  ...Object.fromEntries(["doc", "docx", "odt", "rtf", "txt", "md", "html", "htm"].map((e) => [e, DOC_TARGETS])),
  ...Object.fromEntries(["xls", "xlsx", "ods", "csv"].map((e) => [e, SHEET_TARGETS])),
  ...Object.fromEntries(["ppt", "pptx", "odp"].map((e) => [e, SLIDE_TARGETS])),
  pdf: ["docx", "odt", "pptx", "png", "jpg"],
};
const EXT_ALIAS: Record<string, string> = { jpeg: "jpg", tif: "tiff", htm: "html" };

function convertTargets(name: string): string[] {
  const ext = fileExt(name).slice(1).toLowerCase();
  const self = EXT_ALIAS[ext] ?? ext;
  return (CONVERT_TABLE[ext] ?? []).filter((t) => t !== self);
}

// share-sheet targets (WhatsApp, Photos…) key off the MIME type
const MIME: Record<string, string> = {
  png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp",
  heic: "image/heic", bmp: "image/bmp", svg: "image/svg+xml",
  mp4: "video/mp4", mov: "video/quicktime", webm: "video/webm",
  mp3: "audio/mpeg", m4a: "audio/mp4", wav: "audio/wav", ogg: "audio/ogg",
  pdf: "application/pdf", txt: "text/plain", csv: "text/csv", md: "text/markdown",
  zip: "application/zip", json: "application/json", html: "text/html",
  doc: "application/msword",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  xls: "application/vnd.ms-excel",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ppt: "application/vnd.ms-powerpoint",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
};

const FORMAT_LABEL: Record<string, string> = {
  pdf: "PDF document", docx: "Word document", odt: "OpenDocument text", rtf: "Rich text",
  txt: "Plain text", html: "Web page", xlsx: "Excel workbook", ods: "OpenDocument sheet",
  csv: "CSV spreadsheet", pptx: "PowerPoint", odp: "OpenDocument slides",
  png: "PNG image", jpg: "JPG image", webp: "WebP image", bmp: "Bitmap image",
  gif: "GIF image", tiff: "TIFF image",
};

/** Bold the part of `text` that matches the search query. */
function Highlight({ text, q }: { text: string; q: string }) {
  const i = q ? text.toLowerCase().indexOf(q.toLowerCase()) : -1;
  if (i < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, i)}
      <span className="font-semibold text-[var(--color-accent)]">{text.slice(i, i + q.length)}</span>
      {text.slice(i + q.length)}
    </>
  );
}

function FilesEmpty({ kind, query, deviceName, canWrite, onClearSearch, onNewFolder }: {
  kind: "search" | "folder" | "unshared" | "offline" | "none";
  query: string; deviceName?: string; canWrite: boolean;
  onClearSearch: () => void; onNewFolder: () => void;
}) {
  const c = {
    search: {
      icon: <Search size={18} />,
      title: `No results for “${query}”`,
      hint: "Check the spelling or try part of the file name. Search covers every shared folder on this computer.",
      action: <button className="btn btn-ghost" onClick={onClearSearch}>Clear search</button>,
    },
    folder: {
      icon: <Folder size={18} />,
      title: "This folder is empty",
      hint: canWrite ? "Upload files or create a folder to get started." : "Files added here will show up automatically.",
      action: canWrite
        ? <button className="btn btn-ghost" onClick={onNewFolder}><FolderPlus size={14} /> New folder</button>
        : null,
    },
    unshared: {
      icon: <FolderPlus size={18} />,
      title: "No folders shared from this computer",
      hint: "Choose which folders on this computer NetSync can access. Only folders you pick are visible — to you and anyone you share them with.",
      action: <Link href="/devices" className="btn btn-primary"><FolderPlus size={14} /> Share a folder</Link>,
    },
    offline: {
      icon: <CloudOff size={18} />,
      title: `${deviceName ?? "This computer"} is offline`,
      hint: "Browsing, uploads and edits are paused. Files reappear here automatically as soon as the NetSync app on that computer reconnects.",
      action: null,
    },
    none: {
      icon: <Monitor size={18} />,
      title: "No computer selected",
      hint: "Connect a computer to start browsing its files.",
      action: <Link href="/devices" className="btn btn-primary">Add a computer</Link>,
    },
  }[kind];
  return (
    <div className="flex flex-col items-center px-6 py-16 text-center">
      <span className="flex h-11 w-11 items-center justify-center rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-2)] text-[var(--color-text-dim)]">
        {c.icon}
      </span>
      <h3 className="mt-4 text-sm font-semibold">{c.title}</h3>
      <p className="mt-1.5 max-w-sm text-xs leading-relaxed text-[var(--color-text-dim)]">{c.hint}</p>
      {c.action && <div className="mt-5">{c.action}</div>}
    </div>
  );
}

function FilesInner() {
  const params = useSearchParams();
  const { token } = useAuth();
  const transfers = useTransfers();
  // null until the first picker load — the skeleton stands in so the
  // page doesn't flash the "all shared folders" empty state
  const [pickers, setPickers] = useState<Picker[] | null>(null);
  const [selected, setSelected] = useState<string>("");
  const [roots, setRoots] = useState<Root[]>([]);
  const [path, setPath] = useState("");
  const [entries, setEntries] = useState<RemoteFileEntry[]>([]);
  const [tags, setTags] = useState<Record<string, string[]>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [watchReq, setWatchReq] = useState<{
    sessionId: string; deviceId: string; name: string;
    status: string; error?: string;
  } | null>(null);
  const [watching, setWatching] = useState<{
    deviceId: string; name: string; sessionId: string;
  } | null>(null);
  // live consent sessions I hold — device_id → session_id. Drives the
  // button label: "Ask for screen" (none) → "View screen" (rejoin).
  const [watchSessions, setWatchSessions] = useState<Record<string, string>>({});
  const [savePicker, setSavePicker] = useState<{
    entry: RemoteFileEntry;
    receivers: { device_id: string; name: string; lan: boolean; offline?: boolean; agent_version?: string; shared?: boolean; root_path?: string }[];
  } | null>(null);
  const [searchQ, setSearchQ] = useState("");
  const [searchMode, setSearchMode] = useState(false);
  const [menu, setMenu] = useState<string | null>(null);
  const [tagEdit, setTagEdit] = useState<RemoteFileEntry | null>(null);
  const [newTag, setNewTag] = useState("");
  const [renaming, setRenaming] = useState<RemoteFileEntry | null>(null);
  const [renameTo, setRenameTo] = useState("");   // files: the name WITHOUT its extension
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [converting, setConverting] = useState<RemoteFileEntry | null>(null);
  const [compressing, setCompressing] = useState<RemoteFileEntry | null>(null);
  const [compressBusy, setCompressBusy] = useState(false);
  const [compressKeep, setCompressKeep] = useState(false);
  const [convertBusy, setConvertBusy] = useState<string | null>(null);
  const [shareReady, setShareReady] = useState<File | null>(null);
  const [suggest, setSuggest] = useState<RemoteFileEntry[]>([]);
  const [suggestOpen, setSuggestOpen] = useState(false);
  const [suggestIdx, setSuggestIdx] = useState(-1);
  const suggestSeq = useRef(0);
  const [mkdirOpen, setMkdirOpen] = useState(false);
  const [mkdirName, setMkdirName] = useState("");
  const [deleting, setDeleting] = useState<RemoteFileEntry | null>(null);
  const [uploading, setUploading] = useState(false);
  const uploadRef = useState<HTMLInputElement | null>(null);
  const replaceRef = useState<HTMLInputElement | null>(null);
  const [replacing, setReplacing] = useState<RemoteFileEntry | null>(null);
  const [viewMode, setViewMode] = useState<"list" | "grid">(() =>
    typeof window !== "undefined" &&
    (localStorage.getItem("netsync:view") as "list" | "grid") || "list");
  const [sortBy, setSortBy] = useState<string>(() =>
    typeof window !== "undefined" &&
    (localStorage.getItem("netsync:sort") as string) || "name-asc");

  // view + sort follow the account — saved server-side; localStorage is
  // only the pre-paint cache so a fresh tab doesn't flicker defaults
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  useEffect(() => {
    if (!token || prefsLoaded) return;
    apiFetch<{ files_view?: "list" | "grid"; files_sort?: string }>(
      "/api/v1/me/preferences", token)
      .then((p) => {
        if (p.files_view) { setViewMode(p.files_view); localStorage.setItem("netsync:view", p.files_view); }
        if (p.files_sort) { setSortBy(p.files_sort); localStorage.setItem("netsync:sort", p.files_sort); }
        setPrefsLoaded(true);
      }).catch(() => setPrefsLoaded(true));
  }, [token, prefsLoaded]);

  function saveUiPref(patch: { files_view?: string; files_sort?: string }) {
    if (!token) return;
    apiFetch("/api/v1/me/preferences", token,
      { method: "PUT", body: JSON.stringify(patch) }).catch(() => {});
  }
  const [selecting, setSelecting] = useState(false);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [batchDelete, setBatchDelete] = useState(false);
  const [treeRoots, setTreeRoots] = useState<Record<string, Root[]>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [accessMenu, setAccessMenu] = useState<string | null>(null);
  const [unshare, setUnshare] = useState<Root | null>(null);

  const picker = useMemo(
    () => (pickers ?? []).find((p) => p.id === selected),
    [pickers, selected],
  );

  // ── loading ──

  const browse = useCallback(async (deviceId: string, p: string) => {
    setLoading(true); setError(null);
    try {
      const r = await filesFetch<{ entries: RemoteFileEntry[]; roots?: Root[] }>(
        `/api/v1/devices/${deviceId}/browse?path=${encodeURIComponent(p)}`, token!,
      );
      setEntries(r.entries);
      if (r.roots) setRoots(r.roots.map((x) => ({ ...x, label: x.label || basename(x.path) })));
      if (p) setPath(p);
      const t = await filesFetch<Record<string, string[]>>(
        `/api/v1/devices/${deviceId}/tags`, token!).catch(() => ({}));
      setTags(t);
    } catch (e) {
      setError(e instanceof Error ? e.message : "browse failed");
      setEntries([]);
    } finally { setLoading(false); }
  }, [token]);

  const search = useCallback(async (deviceId: string, q: string) => {
    setLoading(true); setError(null);
    try {
      const r = await filesFetch<{ results: RemoteFileEntry[] }>(
        `/api/v1/devices/${deviceId}/search?q=${encodeURIComponent(q)}`, token!,
      );
      setEntries(r.results);
    } catch (e) { setError(e instanceof Error ? e.message : "search failed"); }
    finally { setLoading(false); }
  }, [token]);

  // live suggestions while typing: names starting with the query rank
  // first, then names containing it anywhere (ranking is agent-side)
  useEffect(() => {
    const q = searchQ.trim();
    if (!q || !picker || picker.status !== "online" || !token) {
      setSuggest([]);
      return;
    }
    const seq = ++suggestSeq.current;
    const t = setTimeout(async () => {
      try {
        const r = await filesFetch<{ results: RemoteFileEntry[] }>(
          `/api/v1/devices/${picker.deviceId}/search?q=${encodeURIComponent(q)}&limit=8`, token);
        if (seq === suggestSeq.current) { setSuggest(r.results); setSuggestIdx(-1); }
      } catch {
        if (seq === suggestSeq.current) setSuggest([]);
      }
    }, 180);
    return () => clearTimeout(t);
  }, [searchQ, picker, token]);

  const loadPickers = useCallback(async (): Promise<Picker[] | null> => {
    if (!token) return null;
    const [devs, shares] = await Promise.all([
      apiFetch<Device[]>("/api/v1/devices", token),
      apiFetch<{ granted: SharedFolder[] }>("/api/v1/sharing", token),
    ]).catch(() => [null, null] as const);
    if (!devs || !shares) return null;   // keep the current list on a blip
    const list: Picker[] = [
      ...devs.filter((d) => !d.revoked_at).map((d) => ({
        id: d.id, label: d.name, deviceId: d.id, status: d.status, startPath: "",
      })),
      ...(shares.granted ?? []).map((s) => ({
        id: `shared:${s.id}`, label: `${s.label || basename(s.root_path)} — ${s.device_name}`,
        deviceId: s.device_id, status: s.device_online ? "online" : "offline",
        startPath: s.root_path, shared: s,
      })),
    ];
    setPickers(list);
    return list;
  }, [token]);

  // presence + revocations change under us: an owner can go offline or stop
  // sharing while this page is open — refresh so neither goes unnoticed
  useEffect(() => {
    if (!token) return;
    const t = setInterval(loadPickers, 20000);
    return () => clearInterval(t);
  }, [token, loadPickers]);

  // refresh my active screen sessions alongside the picker poll —
  // a revoked/expired session drops the button back to "Ask for screen"
  useEffect(() => {
    if (!token) return;
    let dead = false;
    const refresh = async () => {
      try {
        const r = await apiFetch<{ sessions: {
          id: string; viewer_id: string; device_id: string; status: string;
        }[] }>("/api/v1/screen-sessions", token);
        if (dead) return;
        const map: Record<string, string> = {};
        for (const s of r.sessions)
          if (s.status === "active") map[s.device_id] = s.id;
        setWatchSessions(map);
      } catch { /* keep last */ }
    };
    void refresh();
    const t = setInterval(refresh, 20000);
    return () => { dead = true; clearInterval(t); };
  }, [token]);

  // the folder being viewed was unshared → drop it from view entirely
  useEffect(() => {
    if (!selected || !pickers?.length || pickers.some((p) => p.id === selected)) return;
    setSelected(""); setEntries([]); setRoots([]); setPath(""); setSearchMode(false);
    setError(null);
    setNotice("That folder is no longer shared with you.");
  }, [pickers, selected]);

  // selection is per-folder — switching folders or devices clears it
  useEffect(() => { setSel(new Set()); setSelecting(false); }, [selected, path]);

  // a colleague's computer came back online → reload what we were looking at
  const prevStatus = useRef<string>("");
  useEffect(() => {
    if (!picker) return;
    if (prevStatus.current === `${picker.id}:offline` && picker.status === "online") {
      setError(null);
      browse(picker.deviceId, path || picker.startPath);
    }
    prevStatus.current = `${picker.id}:${picker.status}`;
  }, [picker?.id, picker?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!token) return;
    (async () => {
      const list = await loadPickers();
      if (!list) return;
      const devParam = params.get("device");
      const pathParam = params.get("path");
      if (devParam) {
        const match = list.find((p) => p.deviceId === devParam);
        if (match) {
          setSelected(match.id);
          if (pathParam) browse(match.deviceId, pathParam);
          else browse(match.deviceId, match.startPath);
          return;
        }
      }
      const first = list.find((p) => p.status === "online") ?? list[0];
      if (first) { setSelected(first.id); browse(first.deviceId, first.startPath); }
    })();
  }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  function select(id: string) {
    setSelected(id);
    setEntries([]); setRoots([]); setPath(""); setSearchMode(false);
    const p = (pickers ?? []).find((x) => x.id === id);
    if (p) browse(p.deviceId, p.startPath);
  }

  function open(e: RemoteFileEntry) {
    if (!e.is_dir || !picker) return;
    browse(picker.deviceId, e.path ?? e.rel_path);
  }

  function breadcrumbs(): { label: string; path: string }[] {
    if (!path || !picker) return [];
    const root = roots.find((r) => path.toLowerCase().startsWith(r.path.toLowerCase()));
    const base = root?.path ?? picker.startPath;
    if (!base) return [{ label: basename(path), path }];
    const out = [{ label: (root?.label ?? basename(base)) || "Folder", path: base }];
    const rel = path.slice(base.length).replace(/^[/\\]+/, "");
    let acc = base;
    for (const part of rel.split(/[/\\]/).filter(Boolean)) {
      acc = acc.replace(/[/\\]+$/, "") + "\\" + part;
      out.push({ label: part, path: acc });
    }
    return out;
  }

  // ── actions ──

  function runFullSearch() {
    if (!searchQ.trim() || !picker) return;
    setSuggestOpen(false);
    setSearchMode(true);
    search(picker.deviceId, searchQ);
  }

  /** Jump to a suggestion: folders open directly, files open the folder
   * that holds them. */
  function openSuggestion(s: RemoteFileEntry) {
    if (!picker) return;
    const p = s.path ?? s.rel_path;
    setSuggestOpen(false);
    setSearchMode(false);
    setSearchQ("");
    setSuggest([]);
    browse(picker.deviceId, s.is_dir ? p : (parentPath(p) ?? ""));
  }

  function startRename(e: RemoteFileEntry) {
    const ext = e.is_dir ? "" : fileExt(e.name);
    setRenaming(e);
    setRenameTo(ext ? e.name.slice(0, -ext.length) : e.name);
  }

  /** Files keep their extension automatically: the input edits only the
   * name part. Typing the extension anyway ("holiday.png") is tolerated. */
  function renameTarget(e: RemoteFileEntry, typed: string): string {
    const stem = typed.trim();
    const ext = e.is_dir ? "" : fileExt(e.name);
    if (!ext) return stem;
    return stem.toLowerCase().endsWith(ext.toLowerCase()) ? stem : stem + ext;
  }

  async function doRename() {
    if (!picker || !renaming || !renameTo.trim() || renameBusy) return;
    const e = renaming;
    setRenameBusy(true); setRenameError(null);
    try {
      await filesFetch(`/api/v1/devices/${picker.deviceId}/rename`, token!, {
        method: "POST",
        body: JSON.stringify({ path: e.path ?? e.rel_path, new_name: renameTarget(e, renameTo) }),
      });
      setRenaming(null);
      searchMode ? search(picker.deviceId, searchQ) : browse(picker.deviceId, path);
    } catch (err) {
      // stay open with the reason — a silent throw left the dialog up
      // looking 'stuck' while every retry just 409'd again
      setRenameError(err instanceof Error ? err.message : "rename failed");
    } finally {
      setRenameBusy(false);
    }
  }

  // ask a colleague's machine for a screen-view session — the owner
  // approves/denies from their dashboard; we poll until they answer
  async function requestScreen() {
    if (!picker?.shared || !token) return;
    const deviceId = picker.deviceId;
    const name = picker.shared.device_name || picker.label;
    // a live session already covers this device — straight in, no ask
    const existing = watchSessions[deviceId];
    if (existing) {
      setWatching({ deviceId, name, sessionId: existing });
      return;
    }
    try {
      const r = await apiFetch<{ session: { id: string; status: string } }>(
        `/api/v1/devices/${deviceId}/screen-request`, token,
        { method: "POST" });
      // a still-active consent from before rejoins instantly — no modal
      if (r.session.status === "active") {
        setWatching({ deviceId, name, sessionId: r.session.id });
      } else {
        setWatchReq({ sessionId: r.session.id, deviceId, name,
                      status: r.session.status });
      }
    } catch (e) {
      setWatchReq({ sessionId: "", deviceId, name, status: "error",
                    error: e instanceof Error ? e.message : "request failed" });
    }
  }

  useEffect(() => {
    if (!watchReq?.sessionId || watchReq.status !== "pending") return;
    let dead = false;
    const poll = async () => {
      try {
        const r = await apiFetch<{ session: { status: string } }>(
          `/api/v1/screen-sessions/${watchReq.sessionId}`, token!);
        if (dead) return;
        if (r.session.status === "active") {
          setWatching({ deviceId: watchReq.deviceId,
                        name: watchReq.name,
                        sessionId: watchReq.sessionId });
          setWatchSessions((w) => ({ ...w, [watchReq.deviceId]: watchReq.sessionId }));
          setWatchReq(null);
        } else if (r.session.status !== "pending") {
          setWatchReq((w) => w && { ...w, status: r.session.status });
        }
      } catch { /* keep polling */ }
    };
    const t = setInterval(poll, 2500);
    poll();
    return () => { dead = true; clearInterval(t); };
  }, [watchReq?.sessionId, watchReq?.status, watchReq?.deviceId,
      watchReq?.name, token]);

  async function doDelete() {
    if (!picker || !deleting) return;
    const e = deleting;
    await filesFetch(`/api/v1/devices/${picker.deviceId}/file?path=${encodeURIComponent(e.path ?? e.rel_path)}`,
      token!, { method: "DELETE" });
    setDeleting(null);
    searchMode ? search(picker.deviceId, searchQ) : browse(picker.deviceId, path);
  }

  async function doMkdir() {
    if (!picker || !mkdirName.trim()) return;
    // remote paths use the target OS's separator — '\' breaks POSIX agents
    const sep = path.startsWith("/") ? "/" : "\\";
    await filesFetch(`/api/v1/devices/${picker.deviceId}/mkdir`, token!, {
      method: "POST", body: JSON.stringify({ path: path.replace(/[/\\]+$/, "") + sep + mkdirName.trim() }),
    });
    setMkdirOpen(false); setMkdirName("");
    browse(picker.deviceId, path);
  }

  async function setAccess(r: Root, access: "read" | "readwrite") {
    setAccessMenu(null);
    if (!picker || access === r.access) return;
    setError(null); setNotice(null);
    try {
      await filesFetch(`/api/v1/devices/${picker.deviceId}/folders`, token!, {
        method: "PATCH", body: JSON.stringify({ path: r.path, access }),
      });
      const upd = (rs: Root[]) => rs.map((x) => (x.path === r.path ? { ...x, access } : x));
      setRoots(upd);
      setTreeRoots((t) => ({ ...t, [picker.deviceId]: upd(t[picker.deviceId] ?? []) }));
      setNotice(`${r.label} is now ${ACCESS_META[access].label.toLowerCase()} for colleagues.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "could not change access");
    }
  }

  async function doUnshare() {
    if (!picker || !unshare) return;
    const r = unshare;
    setUnshare(null); setError(null);
    try {
      await filesFetch(`/api/v1/devices/${picker.deviceId}/folders/remove`, token!, {
        method: "POST", body: JSON.stringify({ path: r.path }),
      });
      setRoots((rs) => rs.filter((x) => x.path !== r.path));
      setTreeRoots((t) => ({
        ...t,
        [picker.deviceId]: (t[picker.deviceId] ?? []).filter((x) => x.path !== r.path),
      }));
      if (path.toLowerCase().startsWith(r.path.toLowerCase())) {
        setPath("");
        browse(picker.deviceId, "");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "could not stop sharing");
    }
  }

  async function doUpload(fileList: FileList | null) {
    if (!picker || !fileList?.length || !token) return;
    setUploading(true);
    const base = activeUrl();
    try {
      for (const f of Array.from(fileList)) {
        const t = transfers.begin(f.name, f.size, "up");
        await new Promise<void>((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST",
            `${base}/api/v1/devices/${picker.deviceId}/upload?path=${encodeURIComponent(path)}`);
          xhr.setRequestHeader("Authorization", `Bearer ${token}`);
          xhr.upload.onprogress = (ev) => transfers.progress(t.id, ev.loaded);
          xhr.onload = () => (xhr.status < 300 ? resolve() : reject(new Error(`upload failed (${xhr.status})`)));
          xhr.onerror = () => reject(new Error("upload failed — check your connection"));
          xhr.ontimeout = () => reject(new Error("upload timed out"));
          xhr.onabort = () => reject(new DOMException("aborted", "AbortError"));
          const abort = () => { xhr.abort(); reject(new DOMException("aborted", "AbortError")); };
          t.signal.addEventListener("abort", abort, { once: true });
          const fd = new FormData();
          fd.append("file", f, f.name);
          xhr.send(fd);
        }).then(() => transfers.finish(t.id))
          .catch((err) => { if (!t.signal.aborted) transfers.fail(t.id, err instanceof Error ? err.message : "failed"); });
      }
      browse(picker.deviceId, path);
    } finally { setUploading(false); }
  }

  /** Swap a remote file for a local one — same extension required, the
   *  incoming file takes the old name and the old copy is overwritten. */
  async function doReplace(fileList: FileList | null) {
    const target = replacing;
    setReplacing(null);
    const f = fileList?.[0];
    if (!picker || !f || !target || !token) return;
    const extOf = (n: string) => (n.includes(".") ? n.split(".").pop()! : "");
    if (extOf(f.name).toLowerCase() !== extOf(target.name).toLowerCase()) {
      setError(`"${f.name}" isn't a ${extOf(target.name).toUpperCase()} file — replace must use the same type.`);
      return;
    }
    setError(null); setNotice(null); setUploading(true);
    const base = activeUrl();
    try {
      const t = transfers.begin(target.name, f.size, "up");
      await new Promise<void>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST",
          `${base}/api/v1/devices/${picker.deviceId}/upload?path=${encodeURIComponent(path)}&overwrite=1`);
        xhr.setRequestHeader("Authorization", `Bearer ${token}`);
        xhr.upload.onprogress = (ev) => transfers.progress(t.id, ev.loaded);
        xhr.onload = () => (xhr.status < 300 ? resolve() : reject(new Error(`replace failed (${xhr.status})`)));
        xhr.onerror = () => reject(new Error("replace failed — check your connection"));
        xhr.ontimeout = () => reject(new Error("replace timed out"));
        xhr.onabort = () => reject(new DOMException("aborted", "AbortError"));
        const abort = () => { xhr.abort(); reject(new DOMException("aborted", "AbortError")); };
        t.signal.addEventListener("abort", abort, { once: true });
        const fd = new FormData();
        // the new file is stored under the OLD name — the backend only
        // keeps the basename, so this can't escape the destination dir
        fd.append("file", f, target.name);
        xhr.send(fd);
      }).then(() => transfers.finish(t.id))
        .catch((err) => { if (!t.signal.aborted) transfers.fail(t.id, err instanceof Error ? err.message : "failed"); });
      setNotice(`Replaced ${target.name}`);
      browse(picker.deviceId, path);
    } finally { setUploading(false); }
  }

  async function convert(e: RemoteFileEntry, to: string) {
    if (!picker) return;
    setError(null); setNotice(null);
    setConvertBusy(to);
    try {
      const r = await apiFetch<{ name: string }>(
        `/api/v1/devices/${picker.deviceId}/convert`, token!, {
          method: "POST", body: JSON.stringify({ path: e.path ?? e.rel_path, to }),
        });
      setConverting(null);
      setNotice(`Converted — ${r.name} created next to the original.`);
      searchMode ? search(picker.deviceId, searchQ) : browse(picker.deviceId, path);
    } catch (err) {
      setConverting(null);
      setError(err instanceof Error ? err.message : "conversion failed");
    } finally { setConvertBusy(null); }
  }

  const PREVIEW_RE = /\.(png|jpe?g|gif|webp|svg|bmp|pdf|mp4|webm|mov|mp3|wav|ogg|m4a|txt|md|json|csv|html?|log)$/i;
  // the relay serves octet-stream — an untyped blob URL gets DOWNLOADED
  // (uuid-named file) instead of rendered, so stamp the real type on
  const PREVIEW_MIME: Record<string, string> = {
    png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
    gif: "image/gif", webp: "image/webp", svg: "image/svg+xml",
    bmp: "image/bmp", pdf: "application/pdf",
    mp4: "video/mp4", webm: "video/webm", mov: "video/quicktime",
    mp3: "audio/mpeg", wav: "audio/wav", ogg: "audio/ogg", m4a: "audio/mp4",
    txt: "text/plain", md: "text/plain", json: "text/plain",
    csv: "text/plain", html: "text/plain", htm: "text/plain",
    log: "text/plain",
  };
  const [openConfirm, setOpenConfirm] = useState<RemoteFileEntry | null>(null);
  const [linkEntry, setLinkEntry] = useState<RemoteFileEntry | null>(null);
  const [linkResult, setLinkResult] = useState<string | null>(null);
  const [linkHours, setLinkHours] = useState("168");
  const [linkPwd, setLinkPwd] = useState("");
  const [linkOnce, setLinkOnce] = useState(false);
  const [linkBusy, setLinkBusy] = useState(false);

  /** Mint a public link — anyone holding it can download the file
   * straight off the device, no NetSync account required. */
  async function createLink() {
    if (!picker || !linkEntry || linkBusy) return;
    setLinkBusy(true); setError(null);
    try {
      const r = await apiFetch<{ id: string; expires_at: string }>(
        `/api/v1/devices/${picker.deviceId}/share-links`, token!, {
          method: "POST",
          body: JSON.stringify({
            path: linkEntry.path ?? linkEntry.rel_path,
            expires_hours: Number(linkHours) || 168,
            password: linkPwd || undefined,
            one_time: linkOnce,
          }),
        });
      // the password is deliberately NOT embedded in the URL — share it
      // separately or anyone holding the link has it too
      setLinkResult(`${activeUrl()}/api/v1/public/share/${r.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "couldn't create the link");
    } finally { setLinkBusy(false); }
  }
  interface Preview { e: RemoteFileEntry; url: string;
    kind: "image" | "video" | "audio" | "pdf" | "text"; text?: string }
  const [preview, setPreview] = useState<Preview | null>(null);

  async function previewEntry(e: RemoteFileEntry) {
    const blob = await fetchBlob(e);
    if (!blob) return;
    const ext = fileExt(e.name).slice(1).toLowerCase();
    const mime = PREVIEW_MIME[ext] ?? "application/octet-stream";
    const kind = mime.startsWith("image/") ? "image"
      : mime.startsWith("video/") ? "video"
      : mime.startsWith("audio/") ? "audio"
      : mime === "application/pdf" ? "pdf" : "text";
    const typed = new Blob([blob], { type: mime });
    const text = kind === "text" ? await typed.text() : undefined;
    setPreview({ e, url: URL.createObjectURL(typed), kind, text });
  }

  function closePreview() {
    if (preview) URL.revokeObjectURL(preview.url);
    setPreview(null);
  }

  async function openEntry(e: RemoteFileEntry) {
    if (e.is_dir) return open(e);
    if (!picker) return;
    // a browser-click previewable file always previews in-app — even on
    // your own PC's files, since the click may be coming from a phone
    // where "open on the laptop" is useless. "Open on {PC}" lives in
    // the ⋯ menu for when opening it there is what you want.
    if (PREVIEW_RE.test(e.name)) {
      await previewEntry(e);
      return;
    }
    if (!picker.shared) {
      // own device, not browser-viewable — open it right on that PC's
      // screen through its agent
      setError(null);
      try {
        await apiFetch(`/api/v1/devices/${picker.deviceId}/open`, token!, {
          method: "POST", body: JSON.stringify({ path: e.path ?? e.rel_path }),
        });
        setNotice(`Opening ${e.name} on ${picker.label}…`);
      } catch (err) {
        setError(err instanceof Error ? err.message : "couldn't open the file");
      }
      return;
    }
    // colleague's file the browser can't show — ask before downloading
    setOpenConfirm(e);
  }

  async function doOpenDownload() {
    const e = openConfirm;
    setOpenConfirm(null);
    if (e) await download(e);
  }

  async function doCompress() {
    if (!picker || !compressing) return;
    const e = compressing;
    setError(null); setNotice(null);
    setCompressBusy(true);
    try {
      const r = await apiFetch<{ name: string; saved_pct?: number; engine?: string }>(
        `/api/v1/devices/${picker.deviceId}/compress`, token!, {
          method: "POST",
          body: JSON.stringify({ path: e.path ?? e.rel_path, keep_original: compressKeep }),
        });
      setCompressing(null); setCompressKeep(false);
      setNotice(`Compressed ${r.name}${r.saved_pct ? ` — ${r.saved_pct}% smaller` : ""}.`);
      searchMode ? search(picker.deviceId, searchQ) : browse(picker.deviceId, path);
    } catch (err) {
      setCompressing(null);
      setError(err instanceof Error ? err.message : "compression failed");
    } finally { setCompressBusy(false); }
  }

  /** Share to WhatsApp, Mail, AirDrop… via the OS share sheet. The file
   * has to be fetched first, and browsers only open the share sheet from a
   * fresh tap — so the download ends in a "ready to share" dialog whose
   * button makes the actual navigator.share() call. */
  async function share(e: RemoteFileEntry) {
    const blob = await fetchBlob(e);
    if (!blob) return;
    const name = e.is_dir ? `${e.name}.zip` : e.name;
    const ext = fileExt(name).slice(1).toLowerCase();
    setShareReady(new File([blob], name, { type: MIME[ext] ?? "application/octet-stream" }));
  }

  async function doShare() {
    const f = shareReady;
    if (!f) return;
    const nav = navigator as Navigator & { canShare?: (d: ShareData) => boolean };
    if (nav.share && nav.canShare?.({ files: [f] })) {
      try {
        await nav.share({ files: [f], title: f.name });
        setShareReady(null);
      } catch (err) {
        // AbortError = user closed the share sheet; keep the dialog open
        if ((err as DOMException)?.name !== "AbortError") {
          saveBlob(f, f.name);
          setShareReady(null);
          setNotice("Sharing isn't available here — the file was downloaded instead.");
        }
      }
      return;
    }
    saveBlob(f, f.name);
    setShareReady(null);
    setNotice("This browser can't share files directly — the file was downloaded so you can share it from your device.");
  }

  function saveBlob(blob: Blob, name: string) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  /** Receiver destinations for the send/save picker — the user's own
   * PCs (online AND offline) plus every folder shared with editor
   * access on a colleague's machine. */
  async function fetchReceivers() {
    const d = await apiFetch<{
      receivers: { device_id: string; name: string; lan: boolean; offline?: boolean; agent_version?: string; shared?: boolean; root_path?: string }[];
    }>(`/api/v1/devices/${picker!.deviceId}/download-destinations`, token!);
    return d.receivers;
  }

  async function download(e: RemoteFileEntry) {
    if (!picker || !token) return;
    // offer a save destination whenever one exists — with none there's
    // nothing to choose: straight to browser download.
    try {
      const receivers = await fetchReceivers();
      if (receivers.length > 0) {
        setSavePicker({ entry: e, receivers });
        return;
      }
    } catch { /* destination lookup failed — the browser path still works */ }
    await relayDownload(e);
  }

  /** Explicit "Send to…" — same picker as download's, but errors say so
   * out loud instead of silently falling back to a browser download. */
  async function sendTo(e: RemoteFileEntry) {
    if (!picker || !token) return;
    setError(null);
    try {
      const receivers = await fetchReceivers();
      if (receivers.length > 0) {
        setSavePicker({ entry: e, receivers });
      } else {
        setError("nothing to send to — your other PCs and any folders "
          + "shared with you for editing will show here");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "couldn't check destinations");
    }
  }

  /** Send the file straight to one of the user's PCs — direct LAN when the
   * machines share a network, cloud relay otherwise. Either way the bytes
   * never touch this browser. */
  async function saveToPc(receiver: { device_id: string; name: string; lan: boolean; root_path?: string }) {
    if (!picker || !token || !savePicker) return;
    const e = savePicker.entry;
    setSavePicker(null);
    try {
      const r = await apiFetch<{ mode: string; transfer_id?: string; queue_id?: string }>(
        `/api/v1/devices/${picker.deviceId}/transfer-to`, token, {
          method: "POST",
          body: JSON.stringify({ path: e.path ?? e.rel_path, receiver_device_id: receiver.device_id, dest_path: receiver.root_path ?? undefined }),
        });
      if (r.mode === "queued" && r.queue_id) {
        trackQueuedSend(r.queue_id, e, receiver.name);
        return;
      }
      trackPcTransfer(r.transfer_id!, e, receiver.name, r.mode === "lan");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "transfer failed");
    }
  }

  /** Watch a machine-to-machine transfer the cloud is orchestrating; the
   * bytes never touch this browser. If the transfer fails before any bytes
   * move, silently fall back to the normal browser download. */
  async function trackPcTransfer(transferId: string, e: RemoteFileEntry, receiverName: string, lan: boolean) {
    const t = transfers.begin(
      e.is_dir ? `${e.name}.zip` : e.name, e.size ?? 0, "down",
      { lan, uncancellable: true });
    const deadline = Date.now() + 3600_000;
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 1000));
      let s: { status: string; received: number; size: number; error?: string; name?: string };
      try {
        s = await apiFetch(`/api/v1/lan-transfers/${transferId}`, token!);
      } catch { continue; }   // transient poll failure — keep watching
      if (s.size > 0) transfers.progress(t.id, s.received);
      if (s.status === "done") {
        transfers.progress(t.id, s.size || s.received);
        transfers.finish(t.id);
        setNotice(`${s.name ?? e.name} saved to ${receiverName}'s Downloads${
          lan ? " — direct transfer, no internet data used." : "."}`);
        return;
      }
      if (s.status === "failed") {
        if (!s.received) {
          transfers.dismiss(t.id);
          await relayDownload(e);
        } else {
          transfers.fail(t.id, s.error ?? "transfer failed");
        }
        return;
      }
    }
    transfers.fail(t.id, "transfer timed out");
  }

  /** A send parked server-side until the receiver comes online — the
   * transfer row shows "waiting" until the delivery actually moves. */
  async function trackQueuedSend(queueId: string, e: RemoteFileEntry, receiverName: string) {
    const t = transfers.begin(
      e.is_dir ? `${e.name}.zip` : e.name, e.size ?? 0, "down",
      { uncancellable: true });
    const deadline = Date.now() + 24 * 3600_000;   // offline receivers can take a while
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 3000));
      let s: { status: string; received?: number; size?: number; error?: string; name?: string };
      try {
        s = await apiFetch(`/api/v1/queued-sends/${queueId}`, token!);
      } catch { continue; }
      if (s.size) transfers.progress(t.id, s.received ?? 0);
      if (s.status === "done") {
        transfers.progress(t.id, s.size ?? e.size ?? 0);
        transfers.finish(t.id);
        setNotice(`${e.name} delivered to ${receiverName}'s Downloads.`);
        return;
      }
      if (s.status === "failed") {
        transfers.fail(t.id, s.error ?? "delivery failed");
        return;
      }
    }
    transfers.fail(t.id, "still queued — the receiver hasn't come online");
  }

  async function relayDownload(e: RemoteFileEntry) {
    const blob = await fetchBlob(e);
    if (blob) saveBlob(blob, e.is_dir ? `${e.name}.zip` : e.name);
  }

  /** Pull a file through the cloud relay into memory, with progress in
   * the transfer center. Resolves null on failure/cancel (already shown). */
  async function fetchBlob(e: RemoteFileEntry): Promise<Blob | null> {
    if (!picker || !token) return null;
    const base = activeUrl();
    const t = transfers.begin(e.name, e.size ?? 0, "down");
    try {
      const dl = `${base}/api/v1/devices/${picker.deviceId}/download?path=${encodeURIComponent(e.path ?? e.rel_path)}`;
      const headers = { Authorization: `Bearer ${token}` };
      let res: Response;
      try {
        res = await fetch(dl, { headers, signal: t.signal });
      } catch (err) {
        if (!API_URL_BACKUP || base === API_URL_BACKUP || t.signal.aborted) throw err;
        res = await fetch(
          `${API_URL_BACKUP}/api/v1/devices/${picker.deviceId}/download?path=${encodeURIComponent(e.path ?? e.rel_path)}`,
          { headers, signal: t.signal });
      }
      if (!res.ok || !res.body) throw new Error(`download failed (${res.status})`);
      const reader = res.body.getReader();
      const chunks: Uint8Array[] = [];
      let received = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        received += value.length;
        transfers.progress(t.id, received);
      }
      transfers.finish(t.id);
      return new Blob(chunks as BlobPart[], { type: res.headers.get("content-type") ?? "" });
    } catch (err) {
      if (!t.signal.aborted) // a cancelled row is already marked cancelled
        transfers.fail(t.id, err instanceof Error ? err.message : "download failed");
      return null;
    }
  }

  async function saveTag() {
    if (!picker || !tagEdit || !newTag.trim()) return;
    const p = tagEdit.path ?? tagEdit.rel_path;
    await filesFetch(`/api/v1/devices/${picker.deviceId}/tags`, token!, {
      method: "PUT", body: JSON.stringify({ path: p, tag: newTag.trim() }),
    });
    setTags((t) => ({ ...t, [p]: [...new Set([...(t[p] ?? []), newTag.trim()])] }));
    setNewTag(""); setTagEdit(null);
  }

  async function removeTag(p: string, tag: string) {
    if (!picker) return;
    await filesFetch(`/api/v1/devices/${picker.deviceId}/tags?path=${encodeURIComponent(p)}&tag=${encodeURIComponent(tag)}`,
      token!, { method: "DELETE" });
    setTags((t) => ({ ...t, [p]: (t[p] ?? []).filter((x) => x !== tag) }));
  }

  // the action menu is positioned fixed against the viewport: absolute
  // positioning inside the scrollable entries card clipped it at container
  // edges and let it overflow off-screen in grid view
  const [menuPos, setMenuPos] = useState<{ x: number; y: number; flip: boolean } | null>(null);

  function toggleMenu(ev: ReactMouseEvent, p: string) {
    ev.stopPropagation();
    if (menu === p) { setMenu(null); return; }
    const r = (ev.currentTarget as HTMLElement).getBoundingClientRect();
    const W = 208;           // w-52
    const H = 480;           // ~12 actions + header + offline banner
    const x = Math.max(8, Math.min(r.right - W, window.innerWidth - W - 8));
    const roomBelow = window.innerHeight - r.bottom - 14;
    const flip = roomBelow < H && r.top > window.innerHeight / 2;
    setMenuPos(flip
      ? { x, y: window.innerHeight - r.top + 6, flip: true }
      : { x, y: r.bottom + 6, flip: false });
    setMenu(p);
  }

  // scrolling or resizing detaches a fixed menu from its button — close it
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const esc = (ev: KeyboardEvent) => { if (ev.key === "Escape") close(); };
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    window.addEventListener("keydown", esc);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", esc);
    };
  }, [menu]);

  function entryMenu(e: RemoteFileEntry, p: string, dir: boolean) {
    if (!menuPos) return null;
    const item = "menu-item !gap-2.5 !py-2 [&>svg]:shrink-0 [&>svg]:text-[var(--color-text-dim)] hover:[&>svg]:text-[var(--color-text)] disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:!bg-transparent";
    // cap height at the space actually available on the open side —
    // the menu scrolls instead of clipping past the viewport edge
    const pos: CSSProperties = menuPos.flip
      ? { left: menuPos.x, bottom: menuPos.y,
          maxHeight: window.innerHeight - menuPos.y - 8 }
      : { left: menuPos.x, top: menuPos.y,
          maxHeight: window.innerHeight - menuPos.y - 8 };
    return (
      <>
        <div className="fixed inset-0 z-20" onClick={() => setMenu(null)} />
        <div style={pos} className="pop-in fixed z-30 max-h-[calc(100dvh-16px)] w-52 overflow-y-auto rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface-2)] p-1.5 text-left shadow-[0_18px_48px_-10px_rgba(0,0,0,0.8)]">
          <div className="truncate px-2.5 pb-1.5 pt-1 text-[11px] font-medium text-[var(--color-text-faint)]" title={e.name}>
            {e.name}
          </div>
          {offline && (
            <div className="mx-1 mb-1 flex items-center gap-1.5 rounded-md bg-[rgba(251,191,36,0.08)] px-2 py-1.5 text-[11px] text-[var(--color-warn)]">
              <CloudOff size={12} className="shrink-0" /> <span className="truncate">{offlineTip}</span>
            </div>
          )}
          {!dir && PREVIEW_RE.test(e.name) && (
            <button className={item} disabled={offline} onClick={() => { previewEntry(e); setMenu(null); }}>
              <Eye size={14} /> Preview
            </button>
          )}
          {!dir && !picker?.shared && (
            <button className={item} disabled={offline} onClick={() => { openEntry(e); setMenu(null); }}>
              <ExternalLink size={14} /> Open on {picker?.label}
            </button>
          )}
          <button className={item} disabled={offline} onClick={() => { download(e); setMenu(null); }}>
            <Download size={14} /> {dir ? "Download as ZIP" : "Download"}
          </button>
          <button className={item} disabled={offline} onClick={() => { sendTo(e); setMenu(null); }}>
            <MonitorSmartphone size={14} /> Send to…
          </button>
          <button className={item} disabled={offline} onClick={() => { share(e); setMenu(null); }}>
            <Share2 size={14} /> Share…
          </button>
          {!dir && (
            <button className={item} disabled={offline}
              onClick={() => { setLinkEntry(e); setLinkResult(null); setLinkHours("168"); setLinkPwd(""); setLinkOnce(false); setMenu(null); }}>
              <Link2 size={14} /> Copy link…
            </button>
          )}
          {!dir && convertTargets(e.name).length > 0 && (
            <button className={item} disabled={offline} onClick={() => { setConverting(e); setMenu(null); }}>
              <FileText size={14} /> Convert…
            </button>
          )}
          <button className={item} onClick={() => { setTagEdit(e); setNewTag(""); setMenu(null); }}>
            <Tag size={14} /> Add tag
          </button>
          {canWrite && (
            <>
              <div className="my-1 h-px bg-[var(--color-border)]" />
              <button className={item} disabled={!canEdit} onClick={() => { startRename(e); setMenu(null); }}>
                <Pencil size={14} /> Rename
              </button>
              {!dir && /\.(png|jpe?g|webp|bmp|gif|tiff?)$/i.test(e.name) && (
                <button className={item} disabled={!canEdit} onClick={() => { setCompressing(e); setCompressKeep(false); setMenu(null); }}>
                  <Minimize2 size={14} /> Compress…
                </button>
              )}
              {!dir && (
                <button className={item} disabled={!canEdit} onClick={() => { setReplacing(e); replaceRef[0]?.click(); setMenu(null); }}>
                  <Replace size={14} /> Replace
                </button>
              )}
              <div className="my-1 h-px bg-[var(--color-border)]" />
              <button className={`${item} !text-[var(--color-danger)] hover:!bg-[rgba(248,113,113,0.1)] [&>svg]:!text-[var(--color-danger)]`}
                disabled={!canEdit} onClick={() => { setDeleting(e); setMenu(null); }}>
                <Trash2 size={14} /> Delete
              </button>
            </>
          )}
        </div>
      </>
    );
  }

  const currentRoot = roots.find((r) => path.toLowerCase().startsWith(r.path.toLowerCase()));
  // must be a real boolean — a bare `perms & 4` of 0 renders a literal "0" in JSX
  // the owner always has write rights on their own device — the
  // "access" level on a root gates COLLEAGUES, not the owner (gating
  // it here hid Rename/Replace/Delete/Compress whenever a folder was
  // shared "View only" or never shared at all)
  const canWrite = !picker?.shared
    ? !!picker
    : ((picker.shared.permissions ?? 0) & 4) !== 0;
  // nothing can reach an offline computer — keep edit controls visible
  // (so editors know they have the right) but disabled
  const offline = !!picker && picker.status !== "online";
  const canEdit = canWrite && !offline;
  const offlineTip = `${picker?.shared?.device_name ?? picker?.label ?? "This computer"} is offline`;

  // explorer-style sort — folders always sit above files first
  const shown = useMemo(() => {
    const list = [...entries];
    const dirFirst = (a: RemoteFileEntry, b: RemoteFileEntry) =>
      (!!a.is_dir === !!b.is_dir) ? 0 : a.is_dir ? -1 : 1;
    list.sort((a, b) => {
      const d = dirFirst(a, b);
      if (d) return d;
      switch (sortBy) {
        case "name-desc": return b.name.localeCompare(a.name);
        case "date-new": return (b.mtime ?? 0) - (a.mtime ?? 0);
        case "date-old": return (a.mtime ?? 0) - (b.mtime ?? 0);
        case "size-big": return (b.size ?? 0) - (a.size ?? 0);
        case "size-small": return (a.size ?? 0) - (b.size ?? 0);
        default: return a.name.localeCompare(b.name);
      }
    });
    return list;
  }, [entries, sortBy]);

  // check-select mode for batch actions
  function toggleSel(p: string) {
    setSel((s) => {
      const n = new Set(s);
      n.has(p) ? n.delete(p) : n.add(p);
      return n;
    });
  }
  const selFiles = shown.filter((e) => sel.has(e.path ?? e.rel_path));

  async function downloadSelected() {
    const picks = selFiles;
    setSel(new Set()); setSelecting(false);
    for (const e of picks) {
      try { await relayDownload(e); }
      catch (err) { setError(err instanceof Error ? err.message : "download failed"); }
    }
  }

  async function deleteSelected() {
    const picks = selFiles;
    setSel(new Set()); setSelecting(false); setBatchDelete(false);
    for (const e of picks) {
      try {
        await filesFetch(`/api/v1/devices/${picker!.deviceId}/file?path=${encodeURIComponent(e.path ?? e.rel_path)}`,
          token!, { method: "DELETE" });
      } catch (err) { setError(err instanceof Error ? err.message : "delete failed"); }
    }
    picker && (searchMode ? search(picker.deviceId, searchQ) : browse(picker.deviceId, path));
  }

  // ── device tree (left pane) ──

  async function toggleDevice(p: Picker) {
    setExpanded((e) => ({ ...e, [p.id]: !e[p.id] }));
    if (expanded[p.id] || p.shared || treeRoots[p.deviceId] !== undefined) return;
    const r = await filesFetch<{ roots?: Root[] }>(
      `/api/v1/devices/${p.deviceId}/browse?path=`, token!,
    ).catch(() => null);
    setTreeRoots((t) => ({
      ...t,
      [p.deviceId]: (r?.roots ?? []).map((x) => ({ ...x, label: x.label || basename(x.path) })),
    }));
  }

  function chooseFolder(p: Picker, r: Root) {
    if (p.id !== selected) setSelected(p.id);
    setEntries([]); setRoots([]); setSearchMode(false);
    browse(p.deviceId, r.path);
  }

  // group colleague shares by their owning device for the tree
  const sharedGroups = useMemo(() => {
    const g = new Map<string, { deviceId: string; name: string; items: Picker[] }>();
    for (const p of (pickers ?? []).filter((x) => x.shared)) {
      const cur = g.get(p.deviceId) ?? {
        deviceId: p.deviceId, name: p.shared!.device_name, items: [],
      };
      cur.items.push(p);
      g.set(p.deviceId, cur);
    }
    return [...g.values()];
  }, [pickers]);

  return (
    <div>
      <PageHeader title="Files"
        subtitle={picker ? `${picker.label}${picker.shared ? " · shared with you" : ""}` : "Browse, download and organize files on connected computers."}
        actions={
          <>
            <Dropdown className="w-full sm:w-auto sm:min-w-[220px]" align="right" value={selected} onChange={select}
              placeholder="Choose a computer…"
              options={(pickers ?? []).map((p) => ({
                value: p.id,
                label: p.shared ? (p.shared.label || basename(p.shared.root_path)) : p.label,
                hint: p.shared
                  ? `${p.shared.device_name}${p.status === "online" ? "" : " · offline"}`
                  : p.status === "online" ? "online" : "offline",
                group: p.shared ? "Shared with me" : "My computers",
                icon: p.shared
                  ? <FolderArt size={16} tone="purple" />
                  : <span className="flex w-4 justify-center"><StatusDot status={p.status} /></span>,
              }))} />
            {picker?.shared && (
              <button className="btn btn-ghost flex-1 justify-center sm:flex-none"
                disabled={picker.status !== "online"}
                title={picker.status !== "online" ? "Computer is offline"
                  : watchSessions[picker.deviceId]
                    ? "Continue watching — your earlier consent is still live"
                    : `Ask ${picker.shared.device_name} to let you watch their screen`}
                onClick={requestScreen}>
                <MonitorPlay size={14} /> {watchSessions[picker.deviceId] ? "View screen" : "Ask for screen"}
              </button>
            )}
            {canWrite && (
              <>
                <button className="btn btn-ghost flex-1 justify-center sm:flex-none"
                  disabled={offline} title={offline ? offlineTip : undefined}
                  onClick={() => setMkdirOpen(true)}>
                  <FolderPlus size={14} /> New folder
                </button>
                <label aria-disabled={offline} title={offline ? offlineTip : undefined}
                  className={`btn btn-primary flex-1 justify-center sm:flex-none ${
                    offline ? "cursor-not-allowed opacity-50" : "cursor-pointer"}`}>
                  {uploading ? <Spinner size={14} /> : <Upload size={14} />} Upload
                  <input type="file" multiple className="hidden" disabled={offline}
                    ref={(el) => uploadRef[1](el)}
                    onChange={(e) => { doUpload(e.target.files); e.target.value = ""; }} />
                  <input type="file" className="hidden"
                    ref={(el) => replaceRef[1](el)}
                    accept={replacing?.name.includes(".") ? `.${replacing.name.split(".").pop()}` : undefined}
                    onChange={(e) => { doReplace(e.target.files); e.target.value = ""; }} />
                </label>
              </>
            )}
          </>
        }
      />

      {pickers === null ? <PageSkeleton cards={2} rows={5} /> : (<>
      {/* toolbar: path bar + search + view toggle */}
      <div className="card mb-4 flex flex-wrap items-center gap-2 p-2">
        <div className="flex min-w-0 flex-1 items-center gap-1.5 pl-1">
          {searchMode ? (
            <button className="icon-btn" title="Back to folder"
              onClick={() => { setSearchMode(false); setSearchQ(""); browse(picker!.deviceId, path); }}>
              <ArrowLeft size={14} />
            </button>
          ) : (
            <button className="icon-btn" title="Up one level"
              disabled={!path || !parentPath(path)}
              onClick={() => picker && path && parentPath(path) && browse(picker.deviceId, parentPath(path)!)}>
              <ArrowLeft size={14} />
            </button>
          )}
          <nav className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto whitespace-nowrap text-[13px]">
            <HardDrive size={14} className="mx-1.5 shrink-0 text-[var(--color-text-faint)]" />
            {searchMode ? (
              <span className="text-[var(--color-text-dim)]">
                Results for <span className="font-medium text-[var(--color-text)]">“{searchQ}”</span>
                <span className="pill ml-2">{entries.length}</span>
              </span>
            ) : !path ? (
              <span className="text-[var(--color-text-dim)]">All shared folders</span>
            ) : (
              breadcrumbs().map((b, i, arr) => (
                <span key={b.path} className="flex items-center gap-0.5">
                  {i > 0 && <ChevronRight size={13} className="shrink-0 text-[var(--color-text-faint)]" />}
                  <button
                    className={`rounded-md px-1.5 py-1 transition-colors ${
                      i === arr.length - 1
                        ? "font-medium text-[var(--color-text)]"
                        : "text-[var(--color-text-dim)] hover:bg-[var(--color-surface-3)] hover:text-[var(--color-text)]"
                    }`}
                    onClick={() => picker && browse(picker.deviceId, b.path)}>
                    {b.label}
                  </button>
                </span>
              ))
            )}
          </nav>
        </div>

        <div className="relative order-3 w-full sm:order-2 sm:w-64 lg:w-72">
          <form className="input flex w-full items-center gap-2 !py-[7px]"
            onSubmit={(e) => {
              e.preventDefault();
              if (suggestOpen && suggestIdx >= 0 && suggest[suggestIdx]) { openSuggestion(suggest[suggestIdx]); return; }
              runFullSearch();
            }}>
            <Search size={14} className="shrink-0 text-[var(--color-text-faint)]" />
            <input className="min-w-0 flex-1 bg-transparent text-[13px] outline-none"
              placeholder={`Search ${picker?.label ?? "files"}…`}
              value={searchQ}
              onChange={(e) => { setSearchQ(e.target.value); setSuggestOpen(true); }}
              onFocus={() => setSuggestOpen(true)}
              onBlur={() => setSuggestOpen(false)}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") { e.preventDefault(); setSuggestOpen(true); setSuggestIdx((i) => Math.min(i + 1, suggest.length - 1)); }
                else if (e.key === "ArrowUp") { e.preventDefault(); setSuggestIdx((i) => Math.max(i - 1, -1)); }
                else if (e.key === "Escape") setSuggestOpen(false);
              }}
              role="combobox" aria-expanded={suggestOpen && suggest.length > 0} aria-autocomplete="list" />
            {searchQ ? (
              <button type="button" className="shrink-0 rounded p-0.5 text-[var(--color-text-faint)] hover:text-[var(--color-text)]"
                title="Clear" onClick={() => {
                  setSearchQ(""); setSuggest([]);
                  if (searchMode && picker) { setSearchMode(false); browse(picker.deviceId, path); }
                }}>
                <X size={13} />
              </button>
            ) : <kbd>Enter</kbd>}
          </form>
          {suggestOpen && searchQ.trim() && suggest.length > 0 && (
            <div role="listbox"
              className="pop-in absolute left-0 right-0 top-full z-30 mt-1.5 overflow-hidden rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface-2)] p-1 shadow-[0_18px_48px_-10px_rgba(0,0,0,0.8)]"
              // mousedown would blur the input (closing the list) before click lands
              onMouseDown={(ev) => ev.preventDefault()}>
              {suggest.map((s, i) => (
                <button key={s.path ?? s.rel_path} type="button" role="option" aria-selected={i === suggestIdx}
                  onClick={() => openSuggestion(s)}
                  onMouseEnter={() => setSuggestIdx(i)}
                  className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left ${
                    i === suggestIdx ? "bg-[var(--color-surface-3)]" : ""}`}>
                  <FileIcon name={s.name} isDir={s.is_dir} size={16} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px]"><Highlight text={s.name} q={searchQ.trim()} /></span>
                    <span className="block truncate text-[10px] text-[var(--color-text-faint)]">
                      {parentPath(s.path ?? s.rel_path)}
                    </span>
                  </span>
                </button>
              ))}
              <button type="button" onClick={runFullSearch}
                className="mt-0.5 flex w-full items-center gap-2 rounded-lg border-t border-[var(--color-border)] px-2.5 py-2 text-left text-[12px] text-[var(--color-accent)] hover:bg-[var(--color-surface-3)]">
                <Search size={13} /> See all results for “{searchQ.trim()}”
              </button>
            </div>
          )}
        </div>

        <div className="order-2 flex items-center gap-2 sm:order-3">
          <button
            className={`icon-btn !h-8 !w-8 ${selecting ? "!text-[var(--color-accent)] bg-[rgba(139,92,246,0.12)]" : ""}`}
            title={selecting ? "Done selecting" : "Select files"}
            onClick={() => { setSelecting((v) => !v); setSel(new Set()); }}>
            <ListChecks size={16} />
          </button>
          <Dropdown className="w-36" value={sortBy}
            options={SORT_OPTIONS}
            onChange={(v) => { setSortBy(v); localStorage.setItem("netsync:sort", v);
              saveUiPref({ files_sort: v }); }} />
          <div className="segmented !p-0.5">
            <button className={`tab !px-2 !py-1.5 ${viewMode === "grid" ? "tab-active" : ""}`}
              title="Grid view" onClick={() => { setViewMode("grid"); localStorage.setItem("netsync:view", "grid");
                saveUiPref({ files_view: "grid" }); }}>
              <LayoutGrid size={14} />
            </button>
            <button className={`tab !px-2 !py-1.5 ${viewMode === "list" ? "tab-active" : ""}`}
              title="List view" onClick={() => { setViewMode("list"); localStorage.setItem("netsync:view", "list");
                saveUiPref({ files_view: "list" }); }}>
              <List size={14} />
            </button>
          </div>
        </div>
      </div>

      {error && !offline && (
        <div className="card mb-4 flex items-center gap-2 px-4 py-3 text-sm text-[var(--color-danger)]">
          <CloudOff size={15} /> {error}
        </div>
      )}
      {notice && (
        <div className="card mb-4 flex items-center gap-2 px-4 py-3 text-sm text-[var(--color-online)]">
          <Check size={15} /> {notice}
        </div>
      )}

      {/* two-pane: device tree + entries */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[230px_1fr]">
        <div className="card hidden max-h-[calc(100vh-15.5rem)] self-start overflow-y-auto p-2 lg:block">
          {pickers.filter((p) => !p.shared).map((p) => (
            <div key={p.id}>
              <button
                className="flex w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-[var(--color-surface-2)]"
                onClick={() => toggleDevice(p)}>
                <ChevronRight size={12}
                  className={`shrink-0 text-[var(--color-text-dim)] transition-transform ${expanded[p.id] ? "rotate-90" : ""}`} />
                <Monitor size={14} className="shrink-0 text-[var(--color-text-dim)]" />
                <span className="min-w-0 flex-1 truncate font-medium">{p.label}</span>
                <span className={`flex shrink-0 items-center gap-1 text-[9px] font-semibold uppercase tracking-wide ${
                  p.status === "online" ? "text-[var(--color-online)]" : "text-[var(--color-text-faint)]"}`}>
                  <StatusDot status={p.status} />
                  {p.status === "online" ? "Online" : "Offline"}
                </span>
              </button>
              {expanded[p.id] && (
                <div className="mb-1 ml-5 space-y-0.5 border-l border-[var(--color-border)] pl-2">
                  {(treeRoots[p.deviceId] ?? []).map((r) => (
                    <button key={r.path}
                      className={`flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm ${
                        selected === p.id && path.toLowerCase().startsWith(r.path.toLowerCase())
                          ? "bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]"
                          : "text-[var(--color-text-dim)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-text)]"
                      }`}
                      onClick={() => chooseFolder(p, r)}>
                      <Folder size={13} className="shrink-0" />
                      <span className="truncate">{r.label}</span>
                    </button>
                  ))}
                  {treeRoots[p.deviceId] === undefined && (
                    <div className="px-2 py-1.5 text-xs text-[var(--color-text-dim)]"><Spinner size={11} /></div>
                  )}
                  {(treeRoots[p.deviceId] ?? []).length === 0 && treeRoots[p.deviceId] !== undefined && (
                    <div className="px-2 py-1.5 text-[11px] text-[var(--color-text-dim)]">
                      {p.status === "online" ? "No shared folders" : "Offline"}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}

          {sharedGroups.length > 0 && (
            <div className="mt-3 border-t border-[var(--color-border)] pt-2">
              <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-dim)]">
                Colleagues
              </div>
              {sharedGroups.map((g) => {
                const key = `cg:${g.deviceId}`;
                const open = expanded[key] ?? true;
                const online = g.items[0]?.status === "online";
                return (
                <div key={g.deviceId}>
                  <button
                    className="flex w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-[var(--color-surface-2)]"
                    title={`${g.name} is ${online ? "online" : "offline"} — click to ${open ? "collapse" : "expand"}`}
                    onClick={() => setExpanded((e) => ({ ...e, [key]: !open }))}>
                    <ChevronRight size={12}
                      className={`shrink-0 text-[var(--color-text-dim)] transition-transform ${open ? "rotate-90" : ""}`} />
                    <Monitor size={14} className="shrink-0 text-[var(--color-text-dim)]" />
                    <span className="min-w-0 flex-1 truncate font-medium">{g.name}</span>
                    <span className={`flex shrink-0 items-center gap-1 text-[9px] font-semibold uppercase tracking-wide ${
                      online ? "text-[var(--color-online)]" : "text-[var(--color-text-faint)]"}`}>
                      <StatusDot status={online ? "online" : "offline"} />
                      {online ? "Online"
                        : g.items[0]?.shared?.device_last_seen
                          ? `seen ${timeAgo(g.items[0].shared.device_last_seen)}`
                          : "Offline"}
                    </span>
                  </button>
                  {open && (
                  <div className="mb-1 ml-5 space-y-0.5 border-l border-[var(--color-border)] pl-2">
                    {g.items.map((p) => (
                      <button key={p.id}
                        className={`flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm ${
                          selected === p.id
                            ? "bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]"
                            : "text-[var(--color-text-dim)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-text)]"
                        }`}
                        onClick={() => select(p.id)}>
                        <Folder size={13} className="shrink-0" />
                        <span className="truncate">{p.shared!.label || basename(p.shared!.root_path)}</span>
                      </button>
                    ))}
                  </div>
                  )}
                </div>
                );
              })}
            </div>
          )}
          {pickers.length === 0 && (
            <div className="px-2.5 py-3 text-xs text-[var(--color-text-dim)]">
              No computers — pair one first.
            </div>
          )}
        </div>

        <div className="card min-h-[260px] lg:max-h-[calc(100dvh-15.5rem)] lg:overflow-y-auto">
        {loading ? (
          <div className="p-10 text-center"><Spinner /></div>
        ) : entries.length === 0 ? (
          // at a device's root the entries list is always empty — the shared
          // folders live in the cards below. Only claim "nothing shared" when
          // there genuinely are no roots; otherwise point the user at them.
          !picker || offline || searchMode || path || picker.shared || roots.length === 0 ? (
          <FilesEmpty
            kind={!picker ? "none" : offline ? "offline" : searchMode ? "search"
              : path || picker.shared ? "folder" : "unshared"}
            query={searchQ}
            deviceName={picker?.shared?.device_name ?? picker?.label}
            canWrite={canEdit}
            onClearSearch={() => { setSearchMode(false); setSearchQ(""); if (picker) browse(picker.deviceId, path); }}
            onNewFolder={() => setMkdirOpen(true)}
          />
          ) : (
          <div className="flex items-center gap-2.5 px-5 py-6 text-sm text-[var(--color-text-dim)]">
            <Folder size={15} className="shrink-0 text-[var(--color-text-faint)]" />
            <span>
              {roots.length === 1 ? "1 folder is" : `${roots.length} folders are`} shared
              from this computer — {roots.length === 1 ? "open it" : "open one"} below.
            </span>
          </div>
          )
        ) : viewMode === "grid" ? (
          <div className="grid grid-cols-2 gap-3 p-3 sm:grid-cols-3 xl:grid-cols-4">
            {shown.map((e) => {
              const p = e.path ?? e.rel_path;
              const dir = !!e.is_dir;
              const checked = sel.has(p);
              return (
                <div key={p}
                  className={`group relative overflow-visible rounded-xl border bg-[var(--color-surface-2)] shadow-[inset_0_1px_0_var(--sheen-2)] transition-all hover:border-[var(--color-border-strong)] hover:shadow-[0_8px_24px_-12px_rgba(0,0,0,0.7)] ${
                    checked ? "border-[var(--color-accent)] ring-1 ring-[var(--color-accent)]" : "border-[var(--color-border)]"}`}>
                  {selecting ? (
                    <div className="absolute left-2 top-2 z-10">
                      <span className={`flex h-5 w-5 items-center justify-center rounded-md border text-[10px] ${
                        checked ? "border-[var(--color-primary)] bg-[var(--color-primary)] text-white"
                                : "border-[var(--color-border-strong)] bg-[var(--color-surface)]"}`}>
                        {checked ? <Check size={12} /> : null}
                      </span>
                    </div>
                  ) : null}
                  <div className={`absolute right-1.5 top-1.5 ${menu === p ? "z-30" : "z-10"}`}>
                    <button aria-label="More actions"
                      className={`icon-btn !h-7 !w-7 transition-opacity lg:opacity-0 lg:group-hover:opacity-100 ${menu === p ? "lg:!opacity-100" : ""}`}
                      onClick={(ev) => toggleMenu(ev, p)}>
                      <MoreHorizontal size={14} />
                    </button>
                  </div>
                  <button className="flex w-full flex-col items-center px-3 pb-3.5 pt-5"
                    onClick={() => selecting ? toggleSel(p) : dir ? open(e) : openEntry(e)}>
                    <div className="flex h-[60px] items-center transition-transform duration-200 group-hover:-translate-y-0.5 group-hover:scale-[1.04]">
                      {dir ? <FolderArt size={64} /> : <FileIcon name={e.name} size={48} />}
                    </div>
                    <span className="mt-3 w-full truncate text-center text-[13px] font-medium">{e.name}</span>
                    <span className="pill mt-1.5">
                      {dir ? "Folder" : formatBytes(e.size ?? 0)}
                    </span>
                  </button>
                  {(tags[p] ?? []).length > 0 && (
                    <div className="flex flex-wrap justify-center gap-1 border-t border-[var(--color-border)] px-2 py-2">
                      {(tags[p] ?? []).slice(0, 3).map((t) => <span key={t} className="chip">{t}</span>)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <table className="w-full table-fixed text-sm">
            <thead className="sticky top-0 z-10">
              <tr className="bg-[var(--color-surface-2)] text-left text-[11px] font-medium uppercase tracking-wider text-[var(--color-text-faint)] shadow-[0_1px_0_var(--color-border)]">
                <th className="px-3 py-2.5 font-medium sm:px-4">Name</th>
                <th className="hidden w-[24%] px-4 py-2.5 font-medium xl:table-cell">Tags</th>
                <th className="hidden w-24 px-4 py-2.5 font-medium md:table-cell">Size</th>
                <th className="hidden w-44 px-4 py-2.5 font-medium md:table-cell">Modified</th>
                <th className="w-14 px-3 py-2.5"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {shown.map((e) => {
                const p = e.path ?? e.rel_path;
                const t = tags[p] ?? [];
                const dir = !!e.is_dir;
                const active = menu === p;
                const checked = sel.has(p);
                return (
                  <tr key={p} className={`group border-t border-[var(--color-border)] transition-colors hover:bg-[var(--color-surface-2)] ${
                    checked ? "bg-[rgba(139,92,246,0.08)]" : active ? "bg-[var(--color-surface-2)]" : ""}`}>
                    <td className="px-3 py-2.5 sm:px-4">
                      <button className="flex w-full min-w-0 items-center gap-3 text-left"
                        onClick={() => selecting ? toggleSel(p) : dir ? open(e) : openEntry(e)} title={e.name}>
                        {selecting && (
                          <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-md border ${
                            checked ? "border-[var(--color-primary)] bg-[var(--color-primary)] text-white"
                                    : "border-[var(--color-border-strong)]"}`}>
                            {checked ? <Check size={12} /> : null}
                          </span>
                        )}
                        <span className="shrink-0"><FileIcon name={e.name} isDir={dir} /></span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate font-medium text-[var(--color-text)]">{e.name}</span>
                          {/* phones/tablets: the hidden columns collapse into a meta line */}
                          <span className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[11px] text-[var(--color-text-faint)] md:hidden">
                            <span className="shrink-0">{dir ? "Folder" : formatBytes(e.size ?? 0)}</span>
                            {e.mtime ? <><span>·</span><span className="truncate">{formatDate(e.mtime)}</span></> : null}
                          </span>
                          {t.length > 0 && (
                            <span className="mt-1 flex flex-wrap gap-1 xl:hidden">
                              {t.slice(0, 3).map((tag) => <span key={tag} className="chip"><Tag size={9} /> {tag}</span>)}
                              {t.length > 3 && <span className="chip">+{t.length - 3}</span>}
                            </span>
                          )}
                        </span>
                      </button>
                    </td>
                    <td className="hidden px-4 py-2.5 xl:table-cell">
                      <div className="flex flex-wrap items-center gap-1">
                        {t.map((tag) => (
                          <button key={tag} className="chip group/tag" title="Remove tag"
                            onClick={() => removeTag(p, tag)}>
                            <Tag size={9} /> {tag}
                            <X size={9} className="opacity-50 group-hover/tag:opacity-100" />
                          </button>
                        ))}
                        <button className="chip !border-dashed !bg-transparent opacity-0 transition-opacity focus:opacity-100 group-hover:opacity-100"
                          title="Add tag" onClick={() => { setTagEdit(e); setNewTag(""); }}>
                          <Plus size={10} /> Tag
                        </button>
                      </div>
                    </td>
                    <td className="hidden whitespace-nowrap px-4 py-2.5 text-xs tabular-nums text-[var(--color-text-dim)] md:table-cell">
                      {dir ? <span className="text-[var(--color-text-faint)]">—</span> : formatBytes(e.size ?? 0)}
                    </td>
                    <td className="hidden whitespace-nowrap px-4 py-2.5 text-xs tabular-nums text-[var(--color-text-dim)] md:table-cell">
                      {e.mtime ? formatDate(e.mtime) : <span className="text-[var(--color-text-faint)]">—</span>}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className={`relative flex justify-end ${active ? "z-30" : ""}`}>
                        <button aria-label="More actions"
                          className={`icon-btn !h-8 !w-8 transition-opacity lg:opacity-0 lg:group-hover:opacity-100 lg:focus:opacity-100 ${
                            active ? "lg:!opacity-100 !border-[rgba(139,92,246,0.5)] !text-[var(--color-text)]" : ""}`}
                          onClick={(ev) => toggleMenu(ev, p)}>
                          <MoreHorizontal size={15} />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        </div>
      </div>

      {/* the entry action menu renders here at page level: it is positioned
          fixed against the viewport so neither the scrollable entries card
          nor the grid cards can clip it */}
      {menu && (() => {
        const e = entries.find((x) => (x.path ?? x.rel_path) === menu);
        return e ? entryMenu(e, menu, !!e.is_dir) : null;
      })()}

      {roots.length > 0 && (
        <div className="mt-5">
          <div className="mb-3 flex items-center gap-2">
            <h2 className="text-sm font-semibold">{picker?.shared ? "Shared with you" : "Shared folders"}</h2>
            <span className="pill">{roots.length}</span>
          </div>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {roots.map((r) => {
              const own = !picker?.shared && r.access !== "granted";
              const meta = ACCESS_META[r.access];
              return (
                <div key={r.path}
                  className="card group relative flex flex-col items-center px-4 pb-0 pt-6 text-center">
                  {own && (
                    <button
                      className="icon-btn absolute right-2.5 top-2.5 !h-7 !w-7 text-[var(--color-text-faint)] opacity-0 transition-opacity hover:!text-[var(--color-danger)] group-hover:opacity-100"
                      title="Stop sharing this folder"
                      onClick={() => setUnshare(r)}>
                      <FolderX size={14} />
                    </button>
                  )}
                  <button className="flex w-full min-w-0 flex-col items-center"
                    onClick={() => picker && browse(picker.deviceId, r.path)}>
                    <div className="flex h-[72px] items-center transition-transform duration-200 group-hover:-translate-y-0.5 group-hover:scale-[1.04]">
                      {FILE_ROOT_RE.test(r.label)
                        ? <FileIcon name={r.label} size={56} />
                        : <FolderArt size={76} />}
                    </div>
                    <span className="mt-3 max-w-full truncate text-[15px] font-semibold">{r.label}</span>
                    <span className="pill mt-2">
                      {picker?.shared ? picker.shared.device_name : picker?.label}
                    </span>
                    <span className="mt-1.5 max-w-full truncate text-[11px] text-[var(--color-text-faint)]"
                      title={r.path}>
                      {r.path}
                    </span>
                  </button>
                  <div className="mt-4 w-full space-y-2 border-t border-[var(--color-border)] py-3 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="text-[var(--color-text-dim)]">Owner</span>
                      <span className="font-medium">
                        {own ? "You" : picker?.shared?.owner_email ?? picker?.shared?.device_name ?? "Colleague"}
                      </span>
                    </div>
                    <div className="flex items-center justify-between">
                      <span className="text-[var(--color-text-dim)]">Access</span>
                      {own ? (
                        <div className="relative">
                          <button
                            className={`flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                              r.access === "readwrite"
                                ? "border-[rgba(139,92,246,0.45)] bg-[rgba(139,92,246,0.12)] text-[var(--color-accent)]"
                                : "border-[var(--color-border)] bg-[var(--color-surface-2)] text-[var(--color-text-dim)] hover:text-[var(--color-text)]"
                            }`}
                            onClick={() => setAccessMenu(accessMenu === r.path ? null : r.path)}>
                            {r.access === "readwrite" ? <Pencil size={10} /> : <Eye size={10} />}
                            {meta?.label ?? r.access}
                            <ChevronDown size={11} />
                          </button>
                          {accessMenu === r.path && (
                            <>
                              <div className="fixed inset-0 z-20" onClick={() => setAccessMenu(null)} />
                              <div className="card pop-in absolute right-0 bottom-full z-30 mb-1.5 w-60 p-1.5 text-left">
                                {(["read", "readwrite"] as const).map((a) => (
                                  <button key={a} className="menu-item" onClick={() => setAccess(r, a)}>
                                    {a === "read"
                                      ? <Eye size={13} className="shrink-0 text-[var(--color-text-dim)]" />
                                      : <Pencil size={13} className="shrink-0 text-[var(--color-accent)]" />}
                                    <span className="min-w-0 flex-1">
                                      <span className="block">{ACCESS_META[a].label}</span>
                                      <span className="block text-[10px] text-[var(--color-text-faint)]">
                                        {ACCESS_META[a].desc}
                                      </span>
                                    </span>
                                    <Check size={13}
                                      className={`shrink-0 text-[var(--color-accent)] ${r.access === a ? "" : "invisible"}`} />
                                  </button>
                                ))}
                              </div>
                            </>
                          )}
                        </div>
                      ) : (
                        <span className="rounded-full border border-[var(--color-border)] bg-[var(--color-surface-2)] px-2.5 py-1 text-[11px] font-medium text-[var(--color-text-dim)]">
                          {meta?.label ?? r.access}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* dialogs */}
      {savePicker && (
        <Modal sheet title="Where should this file go?" onClose={() => setSavePicker(null)}>
          <p className="mb-3 truncate text-xs text-[var(--color-text-dim)]">{savePicker.entry.name}</p>
          <div className="space-y-2">
            <button
              className="flex w-full items-center gap-3 rounded-xl border border-[var(--color-border)] p-3 text-left transition-colors hover:border-[var(--color-accent)] hover:bg-[rgba(139,92,246,0.06)]"
              onClick={() => { const e = savePicker.entry; setSavePicker(null); relayDownload(e); }}>
              <Download size={17} className="shrink-0 text-[var(--color-text-dim)]" />
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium">This device</span>
                <span className="block text-[11px] text-[var(--color-text-faint)]">
                  Downloads through the cloud into this browser
                </span>
              </span>
            </button>
            {savePicker.receivers.map((r) => (
              <button key={r.device_id}
                className={`flex w-full items-center gap-3 rounded-xl border border-[var(--color-border)] p-3 text-left transition-colors hover:border-[var(--color-accent)] hover:bg-[rgba(139,92,246,0.06)]${r.offline ? " opacity-80" : ""}`}
                onClick={() => saveToPc(r)}>
                <MonitorSmartphone size={17} className="shrink-0 text-[var(--color-text-dim)]" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px] font-medium">
                    {r.shared ? r.name : `${r.name} → Downloads`}
                  </span>
                  {r.offline ? (
                    <span className="block text-[11px] font-medium text-[var(--color-warn)]">
                      Offline — queues and delivers when it comes online
                    </span>
                  ) : r.shared ? (
                    <span className="block text-[11px] font-medium text-[var(--color-accent)]">
                      Shared folder — drops inside it via cloud relay
                    </span>
                  ) : r.lan ? (
                    <span className="block text-[11px] font-medium text-[var(--color-online)]">
                      LAN connection detected — saves internet data
                    </span>
                  ) : (
                    <span className="block text-[11px] text-[var(--color-text-faint)]">
                      Via cloud — uses internet data on both ends
                    </span>
                  )}
                </span>
                {r.lan && (
                  <span className="shrink-0 rounded-full border border-[rgba(52,211,153,0.35)] bg-[rgba(52,211,153,0.1)] px-1.5 py-px text-[9px] font-semibold text-[var(--color-online)]">
                    PC-to-PC
                  </span>
                )}
              </button>
            ))}
          </div>
        </Modal>
      )}
      {converting && (
        <Modal title="Convert to…" onClose={() => !convertBusy && setConverting(null)}
          subtitle="A converted copy is saved next to the original — the original is not changed.">
          <p className="mb-3 flex items-center gap-2 truncate text-xs text-[var(--color-text-dim)]">
            <FileIcon name={converting.name} size={16} /> <span className="truncate">{converting.name}</span>
          </p>
          <div className="grid grid-cols-2 gap-2">
            {convertTargets(converting.name).map((fmt) => (
              <button key={fmt} disabled={!!convertBusy}
                onClick={() => convert(converting, fmt)}
                className="flex items-center gap-2.5 rounded-xl border border-[var(--color-border)] p-2.5 text-left transition-colors hover:border-[var(--color-accent)] hover:bg-[rgba(139,92,246,0.06)] disabled:opacity-50">
                {convertBusy === fmt ? <Spinner size={16} /> : <FileIcon name={`x.${fmt}`} size={18} />}
                <span className="min-w-0">
                  <span className="block text-[13px] font-semibold uppercase">{fmt}</span>
                  <span className="block truncate text-[10px] text-[var(--color-text-faint)]">
                    {convertBusy === fmt ? "Converting…" : FORMAT_LABEL[fmt] ?? fmt}
                  </span>
                </span>
              </button>
            ))}
          </div>
          {!/\.(png|jpe?g|webp|bmp|gif|tiff?)$/i.test(converting.name) && (
            <p className="mt-3 text-[11px] leading-snug text-[var(--color-text-faint)]">
              Document conversion uses LibreOffice on that computer (free from libreoffice.org).
            </p>
          )}
        </Modal>
      )}
      {preview && (
        <>
          <div className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm" onClick={closePreview} />
          <div className="fade-in fixed inset-y-0 right-0 z-50 flex w-full flex-col border-l border-[var(--color-border)] bg-[var(--color-surface-1)] sm:w-[560px]">
            <div className="flex items-center gap-3 border-b border-[var(--color-border)] px-4 py-3">
              <FileIcon name={preview.e.name} size={20} />
              <span className="min-w-0 flex-1 truncate text-sm font-semibold" title={preview.e.name}>
                {preview.e.name}
              </span>
              <button className="btn btn-ghost !px-2.5 !py-1.5 text-xs" title="Download"
                onClick={() => download(preview.e)}>
                <Download size={14} /> Save
              </button>
              <button className="btn btn-ghost !p-1.5" title="Close" onClick={closePreview}>
                <X size={16} />
              </button>
            </div>
            <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto p-4">
              {preview.kind === "image" && (
                <img src={preview.url} alt={preview.e.name}
                  className="max-h-full max-w-full rounded-lg object-contain" />
              )}
              {preview.kind === "video" && (
                <video src={preview.url} controls autoPlay
                  className="max-h-full w-full rounded-lg" />
              )}
              {preview.kind === "audio" && (
                <audio src={preview.url} controls autoPlay className="w-full" />
              )}
              {preview.kind === "pdf" && (
                <iframe src={preview.url} title={preview.e.name}
                  className="h-full w-full rounded-lg border border-[var(--color-border)] bg-white" />
              )}
              {preview.kind === "text" && (
                <pre className="w-full whitespace-pre-wrap break-words text-[12px] leading-relaxed text-[var(--color-text)]">
                  {preview.text}
                </pre>
              )}
            </div>
          </div>
        </>
      )}
      {openConfirm && (
        <ConfirmDialog
          title={`Open ${openConfirm.name}?`}
          body="This file lives on another computer — it must be downloaded to this device before it can open."
          confirmLabel="Download & open"
          onConfirm={doOpenDownload}
          onCancel={() => setOpenConfirm(null)}
        />
      )}
      {compressing && (
        <Modal title="Compress image" onClose={() => !compressBusy && setCompressing(null)}
          subtitle="TinyPNG's optimizer when available, otherwise local compression — same folder, same file."
          footer={
            <>
              <button className="btn btn-ghost" disabled={compressBusy}
                onClick={() => setCompressing(null)}>Cancel</button>
              <button className="btn btn-primary" disabled={compressBusy} onClick={doCompress}>
                {compressBusy ? <Spinner size={15} /> : <Minimize2 size={14} />} Compress
              </button>
            </>
          }>
          <p className="mb-3 flex items-center gap-2 truncate text-xs text-[var(--color-text-dim)]">
            <FileIcon name={compressing.name} size={16} /> <span className="truncate">{compressing.name}</span>
          </p>
          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-[var(--color-text-dim)]">
            <input type="checkbox" checked={compressKeep}
              onChange={(e) => setCompressKeep(e.target.checked)} />
            Keep the original — write “{compressing.name.replace(/(\.[^.]+)?$/, " (1)$1")}” instead
          </label>
        </Modal>
      )}
      {shareReady && (
        <Modal title="Ready to share" onClose={() => setShareReady(null)}
          footer={
            <>
              <button className="btn btn-ghost" onClick={() => setShareReady(null)}>Cancel</button>
              <button className="btn btn-primary" onClick={doShare}>
                <Share2 size={14} /> Share
              </button>
            </>
          }>
          <div className="flex items-center gap-3">
            <FileIcon name={shareReady.name} size={28} />
            <div className="min-w-0">
              <div className="truncate text-sm font-medium">{shareReady.name}</div>
              <div className="text-[11px] text-[var(--color-text-faint)]">
                {formatBytes(shareReady.size)} · send it to WhatsApp, Mail, AirDrop and more
              </div>
            </div>
          </div>
        </Modal>
      )}
      {linkEntry && (
        <Modal title="Share link" onClose={() => setLinkEntry(null)}>
          <p className="mb-3 truncate text-xs text-[var(--color-text-dim)]">{linkEntry.name}</p>
          {linkResult ? (
            <>
              <div className="flex gap-2">
                <input className="input min-w-0 flex-1 text-xs" readOnly
                  value={linkResult} onFocus={(e) => e.currentTarget.select()} />
                <button className="btn btn-primary !px-3"
                  onClick={() => navigator.clipboard.writeText(linkResult)}>
                  Copy
                </button>
              </div>
              <p className="mt-2 text-[11px] text-[var(--color-text-faint)]">
                Anyone with this link can download the file — no account needed.
                The source device must be online when they use it.
                {linkPwd ? " Send them the password separately — it isn't in the link." : ""}
              </p>
            </>
          ) : (
            <>
              <div className="mb-3 flex items-center gap-3">
                <label className="text-xs text-[var(--color-text-dim)]">Expires after</label>
                <Dropdown className="w-32" value={linkHours}
                  onChange={setLinkHours}
                  options={[
                    { value: "24", label: "1 day" },
                    { value: "168", label: "7 days" },
                    { value: "720", label: "30 days" },
                  ]} />
              </div>
              <input className="input mb-3 w-full text-xs" type="password"
                placeholder="Password (optional — share it separately)"
                value={linkPwd} onChange={(e) => setLinkPwd(e.target.value)} />
              <label className="mb-3 flex cursor-pointer items-center gap-2 text-xs text-[var(--color-text-dim)]">
                <input type="checkbox" className="h-3.5 w-3.5 accent-[var(--color-primary)]"
                  checked={linkOnce} onChange={(e) => setLinkOnce(e.target.checked)} />
                One-time use — the link dies after the first download
              </label>
              <button className="btn btn-primary w-full justify-center"
                disabled={linkBusy} onClick={createLink}>
                {linkBusy ? <Spinner size={13} /> : <><Link2 size={14} /> Create link</>}
              </button>
            </>
          )}
        </Modal>
      )}
      {tagEdit && (
        <Modal title="Add tag" onClose={() => setTagEdit(null)}>
          <p className="mb-3 truncate text-xs text-[var(--color-text-dim)]">{tagEdit.name}</p>
          <div className="flex gap-2">
            <input className="input flex-1" autoFocus placeholder="e.g. urgent, fyp, client-a"
              value={newTag} onChange={(e) => setNewTag(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && saveTag()} />
            <button className="btn btn-primary" onClick={saveTag} disabled={!newTag.trim()}>Add</button>
          </div>
        </Modal>
      )}
      {renaming && (
        <Modal title="Rename" onClose={() => { setRenaming(null); setRenameError(null); }}>
          <p className="mb-3 truncate text-xs text-[var(--color-text-dim)]">{renaming.name}</p>
          <div className="flex gap-2">
            <label className="input flex min-w-0 flex-1 cursor-text items-center gap-1">
              <input className="min-w-0 flex-1 bg-transparent outline-none" autoFocus value={renameTo}
                onFocus={(e) => e.currentTarget.select()}
                onChange={(e) => { setRenameTo(e.target.value); setRenameError(null); }}
                onKeyDown={(e) => e.key === "Enter" && doRename()} />
              {!renaming.is_dir && fileExt(renaming.name) && (
                // the extension is kept automatically — shown, not editable
                <span className="shrink-0 text-[var(--color-text-faint)]" title="The file type is kept automatically">
                  {fileExt(renaming.name)}
                </span>
              )}
            </label>
            <button className="btn btn-primary" onClick={doRename}
              disabled={!renameTo.trim() || renameBusy}>
              {renameBusy ? <Spinner size={14} /> : null} Rename
            </button>
          </div>
          {renameError && (
            <p className="mt-2.5 text-xs text-[var(--color-danger)]">{renameError}</p>
          )}
        </Modal>
      )}
      {/* screen-share request — waits for the colleague's consent */}
      {watchReq && (
        <Modal title={`${watchReq.name} — screen request`}
          onClose={() => setWatchReq(null)}>
          {watchReq.status === "pending" && (
            <div className="flex flex-col items-center gap-3 py-6 text-center">
              <MonitorPlay size={26} className="text-[var(--color-accent)]" />
              <p className="text-sm">Waiting for {watchReq.name}…</p>
              <p className="max-w-xs text-xs leading-relaxed text-[var(--color-text-dim)]">
                They'll see a request in their dashboard — the stream starts
                automatically when they approve. Requests expire after 5 minutes.
              </p>
              <Spinner size={16} />
            </div>
          )}
          {watchReq.status === "denied" && (
            <p className="py-4 text-center text-sm text-[var(--color-text-dim)]">
              {watchReq.name} declined the request.
            </p>
          )}
          {watchReq.status === "expired" && (
            <p className="py-4 text-center text-sm text-[var(--color-text-dim)]">
              The request timed out — try again when they're around.
            </p>
          )}
          {watchReq.status === "error" && (
            <p className="py-4 text-center text-sm text-[var(--color-danger)]">
              {watchReq.error ?? "request failed"}
            </p>
          )}
        </Modal>
      )}
      {watching && token && (
        <ScreenViewer
          device={{ id: watching.deviceId, name: watching.name } as Device}
          token={token}
          sessionId={watching.sessionId}
          onClose={() => setWatching(null)} />
      )}
      {mkdirOpen && (
        <Modal title="New folder" onClose={() => setMkdirOpen(false)}>
          <div className="flex gap-2">
            <input className="input flex-1" autoFocus placeholder="Folder name"
              value={mkdirName} onChange={(e) => setMkdirName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && doMkdir()} />
            <button className="btn btn-primary" onClick={doMkdir} disabled={!mkdirName.trim()}>Create</button>
          </div>
        </Modal>
      )}
      {/* batch selection bar */}
      {selecting && sel.size > 0 && (
        <div className="card pop-in fixed inset-x-3 bottom-3 z-40 mx-auto flex max-w-lg items-center gap-3 px-4 py-3 !shadow-[0_18px_48px_-10px_rgba(0,0,0,0.8)]">
          <span className="text-[13px] font-medium">{sel.size} selected</span>
          <div className="flex-1" />
          <button className="btn btn-ghost !py-1.5" onClick={downloadSelected}>
            <Download size={14} /> Download
          </button>
          {canEdit && (
            <button className="btn btn-ghost !py-1.5 !text-[var(--color-danger)]"
              onClick={() => setBatchDelete(true)}>
              <Trash2 size={14} /> Delete
            </button>
          )}
          <button className="icon-btn !h-8 !w-8"
            onClick={() => { setSel(new Set()); setSelecting(false); }}>
            <X size={15} />
          </button>
        </div>
      )}
      {batchDelete && (
        <ConfirmDialog
          title={`Delete ${sel.size} item${sel.size === 1 ? "" : "s"}?`}
          body="This permanently deletes the selected files on that computer — they are not moved to the recycle bin."
          confirmLabel="Delete all" danger
          onConfirm={deleteSelected} onCancel={() => setBatchDelete(false)}
        />
      )}
      {deleting && (
        <ConfirmDialog
          title={`Delete ${deleting.name}?`}
          body="This permanently deletes the file on that computer — it is not moved to the recycle bin."
          confirmLabel="Delete" danger
          onConfirm={doDelete} onCancel={() => setDeleting(null)}
        />
      )}
      {unshare && (
        <ConfirmDialog
          title={`Stop sharing ${unshare.label}?`}
          body="The folder stays on this computer, but colleagues immediately lose access to it."
          confirmLabel="Stop sharing" danger
          onConfirm={doUnshare} onCancel={() => setUnshare(null)}
        />
      )}
      <style jsx global>{`
        .menu-item { display: flex; align-items: center; gap: 0.5rem; width: 100%;
          border-radius: 0.4rem; padding: 0.4rem 0.6rem; font-size: 0.8rem; text-align: left; }
        .menu-item:hover { background: var(--color-surface-2); }
      `}</style>
      </>)}
    </div>
  );
}

export default function FilesPage() {
  return (
    <Suspense fallback={<div className="py-16 text-center"><Spinner /></div>}>
      <FilesInner />
    </Suspense>
  );
}
