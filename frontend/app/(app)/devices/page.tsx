"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowLeft, Check, ChevronRight, Copy, Download, Folder,
  FolderPlus, HardDrive, Laptop, Monitor, MonitorPlay, Plus, RefreshCcw, Search,
  Share2, ShieldCheck, Trash2,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import {
  ConfirmDialog, Dropdown, EmptyState, Modal, PageHeader, PageSkeleton, Spinner,
  StatusDot,
} from "@/components/ui";
import { basename, formatBytes, formatDate, timeAgo } from "@/lib/format";
import type { Device, LocalDirEntry, SharedFolderInfo } from "@/types";

import { useAgentDownload } from "@/lib/download";
import { ScreenViewer, WatchWaiter } from "@/components/ScreenViewer";

const AGENT_DOWNLOAD_URL = process.env.NEXT_PUBLIC_AGENT_DOWNLOAD_URL ?? "";

const ACCESS_OPTIONS = [
  { value: "read", label: "Read only" },
  { value: "readwrite", label: "Read & write" },
];

function platformLabel(p?: string | null): string {
  const k = (p ?? "").toLowerCase();
  if (k.startsWith("win")) return "Windows";
  if (k === "darwin" || k.startsWith("mac")) return "macOS";
  if (k.startsWith("linux")) return "Linux";
  return p || "Unknown platform";
}

interface DeviceStats {
  platform: string;
  agent_version: string;
  libreoffice: boolean;
  drives: { drive: string; total: number; free: number }[];
}

function DriveStats({ deviceId, token }: { deviceId: string; token: string }) {
  const [stats, setStats] = useState<DeviceStats | null>(null);
  useEffect(() => {
    apiFetch<DeviceStats>(`/api/v1/devices/${deviceId}/stats`, token)
      .then(setStats).catch(() => {});
  }, [deviceId, token]);
  if (!stats || stats.drives.length === 0) return null;
  const d = stats.drives[0];
  const usedPct = Math.round(((d.total - d.free) / d.total) * 100);
  return (
    <div className="mt-3.5 text-xs">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[var(--color-text-faint)]">Storage <span className="text-[var(--color-text-dim)]">{d.drive}</span></span>
        <span className="truncate tabular-nums text-[var(--color-text-dim)]">
          <span className="text-[var(--color-text)]">{formatBytes(d.free)}</span> free of {formatBytes(d.total)}
        </span>
      </div>
      <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-[var(--color-surface-3)]">
        <div className={`h-full rounded-full ${usedPct > 90 ? "bg-[var(--color-danger)]" : "bg-[var(--color-primary)]"}`}
          style={{ width: `${usedPct}%` }} />
      </div>
    </div>
  );
}

function PairModal({ token, onClose }: { token: string; onClose: () => void }) {
  const [name, setName] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dl = useAgentDownload();

  async function create() {
    if (!name.trim()) return;
    setBusy(true); setError(null);
    try {
      const r = await apiFetch<{ code: string }>("/api/v1/pairing", token, {
        method: "POST",
        body: JSON.stringify({ device_name: name.trim() }),
      });
      setCode(r.code);
    } catch (e) {
      setError(e instanceof Error ? e.message : "failed");
    } finally { setBusy(false); }
  }

  return (
    <Modal title="Connect a computer" onClose={onClose}>
      {AGENT_DOWNLOAD_URL ? (
        <>
          <a href={dl.url}
            className="btn btn-ghost mb-4 w-full justify-center">
            <Download size={15} /> {dl.label}
          </a>
          {dl.note && (
            <div className="mb-4 -mt-2 whitespace-pre-line rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-2)] p-2.5 text-[11px] leading-relaxed text-[var(--color-text-dim)]">
              {dl.note}
            </div>
          )}
        </>
      ) : (
        <div className="mb-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-2)] p-3 text-xs text-[var(--color-text-dim)]">
          1. Download the NetSync AI app on the computer you want to add,
          then run it.
        </div>
      )}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-2)] p-3 text-xs text-[var(--color-text-dim)]">
        {AGENT_DOWNLOAD_URL ? "2." : "1."} Name the computer — the name is
        what you'll see across NetSync.
      </div>
      <div className="mt-3 flex gap-2">
        <input className="input flex-1" placeholder="e.g. Office Laptop"
          value={name} onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && create()} />
        <button className="btn btn-primary" onClick={create}
          disabled={busy || !name.trim()}>
          {busy ? <Spinner size={14} /> : <Plus size={14} />} Get code
        </button>
      </div>
      {error && <p className="mt-2 text-xs text-[var(--color-danger)]">{error}</p>}

      {code && (
        <div className="fade-up mt-4">
          <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-2)] p-3 text-xs text-[var(--color-text-dim)]">
            {AGENT_DOWNLOAD_URL ? "3." : "2."} Approve on that computer —
            click below if the app is already installed there:
          </div>
          <div className="mt-3 flex items-center justify-center gap-3">
            <span className="rounded-lg bg-[var(--color-surface-3)] px-5 py-2.5 font-mono text-2xl font-bold tracking-[0.3em] text-[var(--color-accent)]">
              {code}
            </span>
            <button className="btn btn-ghost" onClick={() => {
              navigator.clipboard.writeText(code); setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            }}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
            </button>
          </div>
          <a href={`netsync://pair?code=${code}`}
            className="btn btn-primary mt-4 w-full justify-center">
            <Monitor size={15} /> Open on the other computer (approve)
          </a>
          <p className="mt-2 text-center text-[11px] text-[var(--color-text-dim)]">
            The link opens the app with the code filled in — the person at that
            computer confirms. Valid for 10 minutes.
          </p>
        </div>
      )}
    </Modal>
  );
}

function FolderManager({ device, token, onClose }: {
  device: Device; token: string; onClose: () => void;
}) {
  const [folders, setFolders] = useState<SharedFolderInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picker, setPicker] = useState(false);
  const [dirPath, setDirPath] = useState("");
  const [dirs, setDirs] = useState<LocalDirEntry[]>([]);
  const [parent, setParent] = useState<string | null>(null);
  const [curBlocked, setCurBlocked] = useState<string | null>(null);
  const [access, setAccess] = useState<"read" | "readwrite">("read");
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [confirmRemove, setConfirmRemove] = useState<SharedFolderInfo | null>(null);
  // folder search inside the picker — finds dirs by name on this PC
  const [q, setQ] = useState("");
  const [qRes, setQRes] = useState<LocalDirEntry[] | null>(null);
  const [qBusy, setQBusy] = useState(false);

  useEffect(() => {
    const term = q.trim();
    if (!term) { setQRes(null); return; }
    const t = setTimeout(async () => {
      setQBusy(true);
      try {
        const r = await apiFetch<{ results: { name: string; path: string; is_dir?: boolean }[] }>(
          `/api/v1/devices/${device.id}/search?q=${encodeURIComponent(term)}&limit=40`, token);
        setQRes((r.results ?? [])
          .filter((x) => x.is_dir)
          .map((x) => ({ name: x.name, path: x.path, kind: "dir" })));
      } catch { setQRes([]); }
      finally { setQBusy(false); }
    }, 300);
    return () => clearTimeout(t);
  }, [q, device.id, token]);

  // paths already under management — the "Manage" button shouldn't
  // offer a re-add (compare separator/case-insensitively for Windows)
  const managed = new Set((folders ?? [])
    .map((f) => f.path.replace(/\\/g, "/").toLowerCase()));
  const isManaged = (p: string) =>
    managed.has(p.replace(/\\/g, "/").toLowerCase());

  const load = useCallback(async () => {
    try {
      const r = await apiFetch<{ folders: SharedFolderInfo[] }>(
        `/api/v1/devices/${device.id}/folders`, token);
      setFolders(r.folders);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "failed");
      setFolders([]);
    }
  }, [device.id, token]);

  const loadDir = useCallback(async (path: string) => {
    try {
      const r = await apiFetch<{ path: string; parent: string | null; entries: LocalDirEntry[]; blocked?: string | null }>(
        `/api/v1/devices/${device.id}/local-dirs?path=${encodeURIComponent(path)}&files=1`, token);
      setDirPath(r.path); setParent(r.parent); setDirs(r.entries);
      setCurBlocked(r.blocked ?? null);
      setError(null);
    } catch (e) { setError(e instanceof Error ? e.message : "failed"); }
  }, [device.id, token]);

  useEffect(() => { load(); loadDir(""); }, [load, loadDir]);

  // poll faster while a folder is indexing so the % actually moves
  const anyIndexing = folders?.some((f) => f.indexing) ?? false;
  useEffect(() => {
    if (!anyIndexing) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [anyIndexing, load]);

  async function add(path: string) {
    setBusyPath(path);
    try {
      await apiFetch(`/api/v1/devices/${device.id}/folders`, token, {
        method: "POST",
        body: JSON.stringify({ path, access }),
      });
      await load();
      setPicker(false);
    } catch (e) { setError(e instanceof Error ? e.message : "failed"); }
    finally { setBusyPath(null); }
  }

  async function changeAccess(path: string, next: string) {
    await apiFetch(`/api/v1/devices/${device.id}/folders`, token, {
      method: "PATCH",
      body: JSON.stringify({ path, access: next }),
    });
    await load();
  }

  async function remove(f: SharedFolderInfo) {
    setConfirmRemove(null);
    await apiFetch(`/api/v1/devices/${device.id}/folders/remove`, token, {
      method: "POST", body: JSON.stringify({ path: f.path }),
    });
    await load();
  }

  async function rescan(path: string) {
    setBusyPath(path);
    try {
      await apiFetch(`/api/v1/devices/${device.id}/folders/reindex`, token, {
        method: "POST", body: JSON.stringify({ path }),
      });
      await load();
    } finally { setBusyPath(null); }
  }

  return (
    <Modal title={`Managed folders — ${device.name}`} onClose={onClose} wide>
      <p className="-mt-2 mb-4 text-xs text-[var(--color-text-dim)]">
        Folders you manage here are browsable (and writable with read & write)
        by you — share them to other users on the Permissions page.
      </p>
      {error && <div className="mb-3 rounded-lg bg-[rgba(248,113,113,0.1)] px-3 py-2 text-xs text-[var(--color-danger)]">{error}</div>}

      {folders === null ? (
        <div className="py-8 text-center"><Spinner /></div>
      ) : (
        <div className="space-y-2">
          {folders.map((f) => (
            <div key={f.id} className="flex items-center gap-3 rounded-lg border border-[var(--color-border)] px-3 py-2.5">
              <HardDrive size={16} className="shrink-0 text-[var(--color-accent)]" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{f.label || basename(f.path)}</div>
                <div className="truncate text-xs text-[var(--color-text-dim)]">
                  {f.path} · {f.file_count} files · {formatBytes(f.total_size)}
                  {f.indexing ? (
                    <>
                      {" · indexing… "}
                      {f.index_total
                        ? <span className="font-medium text-[var(--color-accent)]">
                            {Math.round(((f.index_done ?? 0) / f.index_total) * 100)}%
                          </span>
                        : <span className="text-[var(--color-accent)]">{f.index_done ?? 0} files</span>}
                    </>
                  ) : ""}
                </div>
                {f.indexing && f.index_total ? (
                  <div className="mt-1 h-1 overflow-hidden rounded-full bg-[var(--color-surface-3)]">
                    <div className="h-full rounded-full bg-[var(--color-accent)] transition-all"
                      style={{ width: `${Math.round(((f.index_done ?? 0) / f.index_total) * 100)}%` }} />
                  </div>
                ) : null}
              </div>
              <Dropdown className="w-36" value={f.access}
                onChange={(v) => changeAccess(f.path, v)}
                options={ACCESS_OPTIONS} />
              <button className="btn btn-ghost !p-2" title="Rescan index"
                disabled={busyPath === f.path} onClick={() => rescan(f.path)}>
                {busyPath === f.path ? <Spinner size={13} /> : <RefreshCcw size={13} />}
              </button>
              <button className="btn btn-danger !p-2" title="Stop sharing"
                onClick={() => setConfirmRemove(f)}>
                <Trash2 size={13} />
              </button>
            </div>
          ))}
          {folders.length === 0 && (
            <div className="rounded-lg border border-dashed border-[var(--color-border)] p-6 text-center text-xs text-[var(--color-text-dim)]">
              No folders shared from this computer yet.
            </div>
          )}
        </div>
      )}

      <div className="mt-4 border-t border-[var(--color-border)] pt-4">
        {!picker ? (
          <button className="btn btn-primary" onClick={() => setPicker(true)}>
            <FolderPlus size={15} /> Manage a folder on {device.name}
          </button>
        ) : (
          <div className="fade-up">
            <div className="mb-2 flex items-center gap-2">
              <button className="btn btn-ghost !p-2" title="Up"
                disabled={!dirPath && !parent} onClick={() => loadDir(parent ?? "")}>
                <ArrowLeft size={14} />
              </button>
              <code className="flex-1 truncate text-xs text-[var(--color-text-dim)]">
                {dirPath || "Quick locations & drives"}
              </code>
              {dirPath && (
                <button className="btn btn-primary !px-3 !py-1 text-xs"
                  disabled={!!curBlocked || busyPath === dirPath || isManaged(dirPath)}
                  title={isManaged(dirPath) ? "Already managed"
                    : (curBlocked ?? "Manage the folder you're inside")}
                  onClick={() => add(dirPath)}>
                  {busyPath === dirPath ? <Spinner size={12} />
                    : isManaged(dirPath) ? "Managed" : "Manage this folder"}
                </button>
              )}
              <Dropdown className="w-36" value={access}
                onChange={(v) => setAccess(v as typeof access)}
                options={ACCESS_OPTIONS} />
            </div>
            {/* search across the whole PC — jumps past manual browsing */}
            <div className="relative mb-2">
              <Search size={13} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-text-faint)]" />
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search for a folder on this PC…"
                className="input w-full !py-2 !pl-9 text-xs" />
              {qBusy && (
                <span className="absolute right-3 top-1/2 -translate-y-1/2"><Spinner size={11} /></span>
              )}
            </div>
            <div className="max-h-56 overflow-y-auto rounded-lg border border-[var(--color-border)]">
              {(q.trim() ? qRes ?? [] : dirs).map((d) => (
                <div key={d.path}
                  className="flex items-center gap-2 border-b border-[var(--color-border)] px-3 py-2 text-sm last:border-0">
                  <button className="flex flex-1 items-center gap-2 text-left hover:text-[var(--color-accent)]"
                    onClick={() => d.kind === "file" ? add(d.path) : loadDir(d.path)}
                    disabled={!!d.blocked && d.kind === "file"}
                    title={d.kind !== "file" ? `Open ${d.path}` : d.blocked ?? undefined}>
                    <HardDrive size={14} className={d.kind === "file" ? "text-[var(--color-text-dim)]" : "text-[var(--color-warn)]"} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate">{d.name}</span>
                      {q.trim() && (
                        <span className="block truncate text-[10px] text-[var(--color-text-faint)]">{d.path}</span>
                      )}
                    </span>
                    {d.kind !== "file" &&
                      <ChevronRight size={14} className="ml-auto shrink-0 text-[var(--color-text-dim)]" />}
                  </button>
                  {d.kind !== "drive" && (
                    <button className="btn btn-ghost !px-2 !py-1 text-xs"
                      disabled={!!d.blocked || busyPath === d.path || isManaged(d.path)}
                      title={isManaged(d.path) ? "Already managed"
                        : (d.blocked ?? (d.kind === "file" ? "Manage this file" : "Manage this folder"))}
                      onClick={() => add(d.path)}>
                      {busyPath === d.path ? <Spinner size={12} />
                        : isManaged(d.path) ? "Managed" : "Manage"}
                    </button>
                  )}
                  {d.blocked && <ShieldCheck size={13} className="text-[var(--color-text-dim)]" />}
                </div>
              ))}
              {(q.trim() ? (qRes ?? []).length === 0 && !qBusy : dirs.length === 0) && (
                <div className="p-4 text-center text-xs text-[var(--color-text-dim)]">
                  {q.trim() ? "No folders match that search" : "Empty folder"}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {confirmRemove && (
        <ConfirmDialog
          title="Stop sharing this folder?"
          body={`“${confirmRemove.path}” will no longer be browsable remotely. The files themselves are not deleted.`}
          confirmLabel="Stop sharing" danger
          onConfirm={() => remove(confirmRemove)}
          onCancel={() => setConfirmRemove(null)}
        />
      )}
    </Modal>
  );
}

function OfferScreenModal({ device, token, onClose }: {
  device: Device; token: string; onClose: () => void;
}) {
  const [who, setWho] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  async function offer() {
    if (!who.trim()) return;
    setBusy(true); setErr(null);
    try {
      await apiFetch(`/api/v1/devices/${device.id}/screen-offer`, token, {
        method: "POST",
        body: JSON.stringify({ viewer: who.trim() }),
      });
      setSent(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "failed");
    } finally { setBusy(false); }
  }

  return (
    <Modal title={`Share ${device.name}'s screen`} onClose={onClose}>
      {sent ? (
        <div className="py-5 text-center">
          <Check size={26} className="mx-auto text-[var(--color-online)]" />
          <p className="mt-3 text-sm">Offer sent to {who.trim()}</p>
          <p className="mt-1.5 text-xs leading-relaxed text-[var(--color-text-dim)]">
            They'll see an accept prompt in their dashboard — your screen
            goes live to them the moment they agree.
          </p>
          <button className="btn btn-primary mt-4" onClick={onClose}>Done</button>
        </div>
      ) : (
        <>
          <p className="mb-3 text-xs leading-relaxed text-[var(--color-text-dim)]">
            Offer your screen to any colleague by email — no shared folder
            needed. They accept once, then watch for up to an hour — you can
            stop it anytime.
          </p>
          <div className="flex gap-2">
            <input className="input flex-1" placeholder="colleague@company.com"
              value={who} onChange={(e) => setWho(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && offer()} />
            <button className="btn btn-primary" onClick={offer}
              disabled={busy || !who.trim()}>
              {busy ? <Spinner size={14} /> : <MonitorPlay size={14} />} Offer
            </button>
          </div>
          {err && <p className="mt-2 text-xs text-[var(--color-danger)]">{err}</p>}
        </>
      )}
    </Modal>
  );
}

function ScreenPickModal({ device, token, onOwn, onSent, onActive, onClose }: {
  device: Device; token: string; onOwn: () => void; onClose: () => void;
  /** request sent and waiting for the colleague */
  onSent: (req: { sessionId: string; deviceId: string; name: string;
                  status: string; error?: string }) => void;
  /** a still-live session answered instantly */
  onActive: (req: { sessionId: string; deviceId: string; name: string }) => void;
}) {
  const [mode, setMode] = useState<"pick" | "email" | "device">("pick");
  const [who, setWho] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [theirDevices, setTheirDevices] = useState<{
    id: string; name: string; online: boolean;
  }[]>([]);

  async function ask(deviceId?: string, name?: string) {
    if (!who.trim()) return;
    setBusy(true); setErr(null);
    try {
      const r = await apiFetch<{
        session?: { id: string; status: string;
                    device_id?: string; device_name?: string };
        devices?: { id: string; name: string; online: boolean }[];
      }>("/api/v1/screen-request-by-email", token, {
        method: "POST",
        body: JSON.stringify(
          deviceId ? { email: who.trim(), device_id: deviceId }
                   : { email: who.trim() }),
      });
      if (r.devices) { setTheirDevices(r.devices); setMode("device"); return; }
      const s = r.session!;
      const req = { sessionId: s.id,
                    deviceId: s.device_id ?? deviceId ?? "",
                    name: s.device_name ?? name ?? who.trim(),
                    status: s.status };
      if (s.status === "active") onActive(req); else onSent(req);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "request failed");
    } finally { setBusy(false); }
  }

  return (
    <Modal title="Watch a screen" onClose={onClose}>
      {mode === "pick" && (
        <div className="grid gap-2">
          <button className="card flex items-center gap-3 p-3.5 text-left transition hover:border-[var(--color-border-strong)]"
            onClick={onOwn}>
            <Monitor size={18} className="shrink-0 text-[var(--color-accent)]" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{device.name}</p>
              <p className="text-xs text-[var(--color-text-dim)]">
                This computer — yours, no permission needed
              </p>
            </div>
          </button>
          <button className="card flex items-center gap-3 p-3.5 text-left transition hover:border-[var(--color-border-strong)]"
            onClick={() => setMode("email")}>
            <MonitorPlay size={18} className="shrink-0 text-[var(--color-accent)]" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">A colleague's computer</p>
              <p className="text-xs text-[var(--color-text-dim)]">
                Ask with their email — they consent first
              </p>
            </div>
          </button>
        </div>
      )}

      {mode === "email" && (
        <>
          <p className="mb-3 text-xs leading-relaxed text-[var(--color-text-dim)]">
            Their dashboard and tray get an Allow/Deny prompt instantly —
            nothing shows until they agree.
          </p>
          <div className="flex gap-2">
            <input className="input flex-1" placeholder="colleague@company.com"
              value={who} onChange={(e) => setWho(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && ask()} />
            <button className="btn btn-primary" onClick={() => ask()}
              disabled={busy || !who.trim()}>
              {busy ? <Spinner size={14} /> : <MonitorPlay size={14} />} Ask
            </button>
          </div>
          {err && <p className="mt-2 text-xs text-[var(--color-danger)]">{err}</p>}
        </>
      )}

      {mode === "device" && (
        <>
          <p className="mb-3 text-xs text-[var(--color-text-dim)]">
            {who.trim()} has {theirDevices.length} computers — pick one:
          </p>
          <div className="grid gap-2">
            {theirDevices.map((d) => (
              <button key={d.id}
                className="card flex items-center gap-3 p-3 text-left transition hover:border-[var(--color-border-strong)] disabled:opacity-50"
                disabled={busy || !d.online}
                onClick={() => ask(d.id, d.name)}>
                <StatusDot status={d.online ? "online" : "offline"} />
                <span className="min-w-0 flex-1 truncate text-sm font-medium">{d.name}</span>
                {!d.online && (
                  <span className="text-[11px] text-[var(--color-text-faint)]">offline</span>)}
              </button>
            ))}
          </div>
          {err && <p className="mt-2 text-xs text-[var(--color-danger)]">{err}</p>}
        </>
      )}
    </Modal>
  );
}

export default function DevicesPage() {
  const { token } = useAuth();
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [pairOpen, setPairOpen] = useState(false);
  const [manage, setManage] = useState<Device | null>(null);
  const [watching, setWatching] = useState<{
    device: Device; sessionId?: string;
  } | null>(null);
  const [watchReq, setWatchReq] = useState<{
    sessionId: string; deviceId: string; name: string;
    status: string; error?: string;
  } | null>(null);
  const [screenPick, setScreenPick] = useState<Device | null>(null);
  const [offerFor, setOfferFor] = useState<Device | null>(null);
  const [revoking, setRevoking] = useState<Device | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    const d = await apiFetch<Device[]>("/api/v1/devices", token);
    setDevices(d.filter((x) => !x.revoked_at));
  }, [token]);

  useEffect(() => {
    load();
    const t = setInterval(load, 12000);
    return () => clearInterval(t);
  }, [load]);

  const online = useMemo(
    () => (devices ?? []).filter((d) => d.status === "online").length,
    [devices],
  );

  async function revoke(d: Device) {
    setRevoking(null);
    await apiFetch(`/api/v1/devices/${d.id}/revoke`, token!, { method: "POST" });
    await load();
  }

  return (
    <div>
      <PageHeader
        title="Devices"
        subtitle={`${online} of ${devices?.length ?? 0} computers online`}
        actions={
          <button className="btn btn-primary" onClick={() => setPairOpen(true)}>
            <Monitor size={15} /> Add this computer
          </button>
        }
      />

      {devices === null ? (
        <PageSkeleton cards={3} rows={2} />
      ) : devices.length === 0 ? (
        <EmptyState
          icon={<Monitor size={20} />}
          title="No computers connected yet"
          hint="Install the NetSync AI app on a Windows PC, then pair it from here. It stays connected in the background."
          action={<button className="btn btn-primary" onClick={() => setPairOpen(true)}>Add this computer</button>}
        />
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {devices.map((d) => {
            const on = d.status === "online";
            return (
              <div key={d.id} className="card card-hover flex flex-col">
                <div className="flex items-center gap-3.5 px-5 pt-5">
                  <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-2)]">
                    <Laptop size={18} className="text-[var(--color-text-dim)]" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[15px] font-semibold leading-tight" title={d.name}>{d.name}</div>
                    <div className="mt-1 truncate text-xs text-[var(--color-text-faint)]">
                      {platformLabel(d.platform)}
                    </div>
                  </div>
                  <span className={`inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-0.5 text-[11px] font-medium ${
                    on
                      ? "bg-[rgba(34,197,94,0.1)] text-[var(--color-online)]"
                      : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"
                  }`}>
                    <span className={`h-1.5 w-1.5 rounded-full ${on ? "bg-[var(--color-online)]" : "bg-[var(--color-text-faint)]"}`} />
                    {on ? "Online" : "Offline"}
                  </span>
                </div>

                <dl className="mx-5 mt-5 grid grid-cols-2 gap-x-6 gap-y-3.5 border-t border-[var(--color-border)] pt-4 text-xs">
                  <div className="min-w-0">
                    <dt className="text-[var(--color-text-faint)]">{on ? "Status" : "Last seen"}</dt>
                    <dd className="mt-0.5 truncate text-[var(--color-text)]">
                      {on ? "Connected" : timeAgo(d.last_seen_at)}
                    </dd>
                  </div>
                  <div className="min-w-0">
                    <dt className="text-[var(--color-text-faint)]">Agent version</dt>
                    <dd className="mt-0.5 truncate tabular-nums text-[var(--color-text)]">
                      {d.platform === "web" ? "—" : d.agent_version ? `v${d.agent_version}` : "—"}
                    </dd>
                  </div>
                  <div className="col-span-2 min-w-0">
                    <dt className="text-[var(--color-text-faint)]">Added</dt>
                    <dd className="mt-0.5 truncate text-[var(--color-text)]">{formatDate(d.created_at)}</dd>
                  </div>
                </dl>

                {on && d.platform !== "web" && (
                  <div className="mx-5"><DriveStats deviceId={d.id} token={token!} /></div>
                )}

                <div className="flex-1" />
                <div className="mt-5 flex flex-wrap items-center gap-1.5 border-t border-[var(--color-border)] px-3 py-2.5">
                  {d.platform === "web" ? (
                    <span className="flex-1 text-[12px] text-[var(--color-text-faint)]">
                      Browser device — files reach it through staged sends, no browsing or screens.
                    </span>
                  ) : (<>
                  <button className="btn btn-ghost flex-1 basis-[48%] justify-center !px-2.5 !py-1.5 text-[13px] disabled:opacity-50 sm:flex-none sm:basis-auto"
                    disabled={!on} onClick={() => setManage(d)}
                    title={!on ? "Computer is offline" : "Manage shared folders"}>
                    <Folder size={14} /> Manage folders
                  </button>
                  <button className="btn btn-ghost flex-1 basis-[48%] justify-center !px-2.5 !py-1.5 text-[13px] disabled:opacity-50 sm:flex-none sm:basis-auto"
                    disabled={!on} onClick={() => setScreenPick(d)}
                    title={!on ? "Computer is offline" : "Watch a live screen — yours or a colleague's"}>
                    <MonitorPlay size={14} /> Screen
                  </button>
                  <button className="btn btn-ghost flex-1 basis-[48%] justify-center !px-2.5 !py-1.5 text-[13px] disabled:opacity-50 sm:flex-none sm:basis-auto"
                    disabled={!on} onClick={() => setOfferFor(d)}
                    title={!on ? "Computer is offline" : "Offer your screen to a colleague"}>
                    <Share2 size={14} /> Share
                  </button>
                  </>)}
                  <button title="Remove device" aria-label="Remove device" onClick={() => setRevoking(d)}
                    className="inline-flex flex-1 basis-[48%] items-center justify-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[13px] text-[var(--color-text-dim)] transition-colors hover:bg-[rgba(248,113,113,0.1)] hover:text-[var(--color-danger)] sm:ml-auto sm:flex-none sm:basis-auto">
                    <Trash2 size={14} /> Remove
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {pairOpen && <PairModal token={token!} onClose={() => setPairOpen(false)} />}
      {manage && token && (
        <FolderManager device={manage} token={token} onClose={() => setManage(null)} />
      )}
      {screenPick && token && (
        <ScreenPickModal device={screenPick} token={token}
          onOwn={() => { setWatching({ device: screenPick }); setScreenPick(null); }}
          onSent={(req) => { setWatchReq(req); setScreenPick(null); }}
          onActive={(req) => {
            setWatching({ device: { id: req.deviceId, name: req.name } as Device,
                          sessionId: req.sessionId });
            setWatchReq(null); setScreenPick(null);
          }}
          onClose={() => setScreenPick(null)} />
      )}
      {watchReq && token && (
        <WatchWaiter req={watchReq} token={token}
          onActive={(req) => {
            setWatching({ device: { id: req.deviceId, name: req.name } as Device,
                          sessionId: req.sessionId });
            setWatchReq(null);
          }}
          onDone={() => setWatchReq(null)} />
      )}
      {watching && token && (
        <ScreenViewer device={watching.device} token={token}
          sessionId={watching.sessionId}
          onClose={() => setWatching(null)} />
      )}
      {offerFor && token && (
        <OfferScreenModal device={offerFor} token={token}
          onClose={() => setOfferFor(null)} />
      )}
      {revoking && (
        <ConfirmDialog
          title={`Remove ${revoking.name}?`}
          body="The app on that computer will be disconnected and show “removed from account”. You can pair it again later."
          confirmLabel="Remove device" danger
          onConfirm={() => revoke(revoking)}
          onCancel={() => setRevoking(null)}
        />
      )}
    </div>
  );
}
