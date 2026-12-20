"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  ArrowDownToLine, ArrowUpToLine, Check, Clock, Download, RefreshCw,
  Send, Smartphone, Trash2,
} from "lucide-react";
import { useTransfers, type Transfer } from "@/components/TransferCenter";
import { useAuth } from "@/lib/useAuth";
import { EmptyState, FileIcon, Modal, PageHeader, PageSkeleton, Spinner } from "@/components/ui";
import { apiFetch } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { webDeviceId, webShareDownload, webShareSend, type WebSend } from "@/lib/webshare";
import type { Device, SyncSession } from "@/types";

const TABS = [
  { key: "ongoing", label: "Ongoing", filter: (t: Transfer) => t.status === "active" },
  { key: "completed", label: "Completed", filter: (t: Transfer) => t.status === "done" },
  { key: "failed", label: "Failed / Cancelled", filter: (t: Transfer) => t.status === "error" || t.status === "cancelled" },
];

interface AgentTransfer {
  id: string; name: string; size: number; received: number;
  direction: "in" | "out"; rel_path: string; dest: string;
  session_id: string; done: boolean; ok: boolean;
}

interface LiveSide {
  device_id: string; root: string; online: boolean;
  transfers?: AgentTransfer[];
}

interface SyncRow {
  key: string;
  t: AgentTransfer;
  sessionName: string;
  deviceName: string;
}

interface HistoryRow {
  id: string; name: string; mode: string; status: string;
  size: number; received: number; error?: string;
  src_device_id?: string; dst_device_id?: string; dst_name?: string;
  src_name?: string; dst_owner_id?: string;
  created_at?: string; queue_id?: string;
}

export default function TransfersPage() {
  return (
    <Suspense fallback={<div className="py-16 text-center"><Spinner /></div>}>
      <TransfersInner />
    </Suspense>
  );
}

function TransfersInner() {
  const { token, userId } = useAuth();
  const { transfers, cancel, dismiss, clearFinished } = useTransfers();
  const [tab, setTab] = useState("ongoing");
  const [syncRows, setSyncRows] = useState<SyncRow[]>([]);
  const [hist, setHist] = useState<HistoryRow[]>([]);
  const [devNames, setDevNames] = useState<Map<string, string>>(new Map());
  // skeleton until the first poll lands — the tab list + "no transfers"
  // empty state otherwise flash before real rows arrive
  const [loaded, setLoaded] = useState(false);
  // staged sends between browsers/phones — no agent needed
  const [webSends, setWebSends] = useState<{ incoming: WebSend[]; outgoing: WebSend[] }>({ incoming: [], outgoing: [] });
  const [sendOpen, setSendOpen] = useState(false);
  const [sendFile, setSendFile] = useState<File | null>(null);
  const [sendEmail, setSendEmail] = useState("");
  const [lookupBusy, setLookupBusy] = useState(false);
  const [lookup, setLookup] = useState<{ user_id: string; email: string | null;
    devices: { id: string; name: string; platform: string }[]; self?: boolean } | null>(null);
  const [lookupTried, setLookupTried] = useState(false);
  const [sendTo, setSendTo] = useState("");
  const [sendBusy, setSendBusy] = useState(false);
  const [sendMsg, setSendMsg] = useState<string | null>(null);
  const sendInputRef = useRef<HTMLInputElement>(null);
  const params = useSearchParams();
  const activeTab = TABS.find((t) => t.key === tab)!;
  const rows = [...transfers].reverse().filter(activeTab.filter);
  const counts = Object.fromEntries(TABS.map((t) => [t.key, transfers.filter(t.filter).length]));

  // agent-reported computer-to-computer sync transfers
  useEffect(() => {
    if (!token) return;
    let dead = false;
    const tick = async () => {
      try {
        const [sessions, devices] = await Promise.all([
          apiFetch<SyncSession[]>("/api/v1/sync", token),
          apiFetch<Device[]>("/api/v1/devices", token),
        ]);
        const names = new Map(devices.map((d) => [d.id, d.name]));
        if (!dead) setDevNames(names);
        // persistent history — survives refreshes; queued sends ride
        // along as "waiting" rows so a parked send is always visible
        apiFetch<{ history: HistoryRow[] }>("/api/v1/transfer-history", token)
          .then((h) => { if (!dead) setHist(h.history); })
          .catch(() => {});
        apiFetch<{ incoming: WebSend[]; outgoing: WebSend[] }>(
          `/api/v1/webshare${webDeviceId() ? `?device_id=${webDeviceId()}` : ""}`, token)
          .then((w) => { if (!dead) setWebSends(w); })
          .catch(() => {});
        const lives = await Promise.all(
          sessions.filter((s) => s.state === "active").map((s) =>
            apiFetch<{ sides: LiveSide[] }>(`/api/v1/sync/${s.id}/live`, token)
              .then((l) => ({ s, l })).catch(() => null)),
        );
        if (dead) return;
        // both agents report the same transfer_id — dedupe, preferring the
        // receiver's row since it carries the local drop location
        const byId = new Map<string, SyncRow>();
        for (const item of lives) {
          if (!item) continue;
          for (const side of item.l.sides) {
            for (const t of side.transfers ?? []) {
              if (t.session_id !== item.s.id || !t.name) continue;
              const existing = byId.get(t.id);
              if (existing && existing.t.direction !== "out") continue;
              byId.set(t.id, {
                key: t.id, t,
                sessionName: item.s.name,
                deviceName: names.get(side.device_id) ?? "colleague's PC",
              });
            }
          }
        }
        setSyncRows([...byId.values()]);
        setLoaded(true);
      } catch { /* backend unreachable — leave the last snapshot */ }
    };
    void tick();
    const iv = setInterval(tick, 4000);
    return () => { dead = true; clearInterval(iv); };
  }, [token]);

  // files a colleague's share sheet dropped here (Android PWA) —
  // the service worker stashed them; open the send modal prefilled
  useEffect(() => {
    if (params.get("shared") !== "1") return;
    void (async () => {
      try {
        const cache = await caches.open("netsync-share");
        const keys = await cache.keys();
        const files: File[] = [];
        for (const k of keys) {
          const res = await cache.match(k);
          if (!res) continue;
          const name = res.headers.get("x-name") ?? "shared-file";
          const blob = await res.blob();
          files.push(new File([blob], name, { type: blob.type }));
          await cache.delete(k);
        }
        if (files.length) { setSendFile(files[0]); setSendOpen(true); }
      } catch { /* no share stash */ }
    })();
  }, [params]);

  // staged web sends — waiting = ongoing, delivered = done, expired = dead.
  // A send to your own account appears in BOTH lists — dedupe by id,
  // preferring the incoming view (that's the one with the Download button)
  const seenSends = new Set<string>();
  const allSends = webSends.incoming.map((s) => ({ s, incoming: true }))
    .concat(webSends.outgoing.map((s) => ({ s, incoming: false })))
    .filter(({ s }) => !seenSends.has(s.id) && !!seenSends.add(s.id));
  const shownSends = allSends.filter(({ s }) =>
    activeTab.key === "ongoing" ? s.status === "waiting"
      : activeTab.key === "completed" ? s.status === "delivered"
      : s.status === "expired");
  const sendCounts = {
    ongoing: allSends.filter(({ s }) => s.status === "waiting").length,
    completed: allSends.filter(({ s }) => s.status === "delivered").length,
    failed: allSends.filter(({ s }) => s.status === "expired").length,
  } as Record<string, number>;

  async function lookupRecipient() {
    if (!sendEmail.trim() || !token) return;
    setLookupBusy(true); setLookup(null); setLookupTried(false); setSendTo("");
    try {
      const r = await apiFetch<{
        found: boolean; user_id?: string; email?: string | null;
        devices?: { id: string; name: string; platform: string }[];
        self?: boolean;
      }>(`/api/v1/webshare/lookup?email=${encodeURIComponent(sendEmail.trim())}`, token);
      if (r.found) setLookup({ user_id: r.user_id!, email: r.email ?? null,
                               devices: r.devices ?? [], self: r.self });
    } catch { /* treated as not-found */ }
    setLookupTried(true);
    setLookupBusy(false);
  }

  async function doWebSend() {
    if (!sendFile || !sendTo || !token) return;
    setSendBusy(true); setSendMsg(null);
    try {
      const target = sendTo.startsWith("dev:")
        ? { to_device_id: sendTo.slice(4) }
        : { to_user_id: sendTo.slice(5) };
      await webShareSend(token, sendFile, target);
      setSendOpen(false); setSendFile(null); setSendTo("");
      setSendEmail(""); setLookup(null); setLookupTried(false);
      setSendMsg("Sent — they'll see it in Transfers");
    } catch (e) {
      setSendMsg(e instanceof Error ? e.message : "send failed");
    } finally {
      setSendBusy(false);
    }
  }

  const shownSync = syncRows.filter((r) =>
    activeTab.key === "ongoing" ? !r.t.done
      : activeTab.key === "completed" ? r.t.done && r.t.ok
      : r.t.done && !r.t.ok);
  const syncCounts = {
    ongoing: syncRows.filter((r) => !r.t.done).length,
    completed: syncRows.filter((r) => r.t.done && r.t.ok).length,
    failed: syncRows.filter((r) => r.t.done && !r.t.ok).length,
  } as Record<string, number>;

  // server-side history — deduped against this session's live rows
  // (a browser download shows in both; the live row wins)
  const localNames = new Set(transfers.map((t) => t.name));
  const histTab = (h: HistoryRow) =>
    activeTab.key === "ongoing"
      ? ["starting", "active", "waiting", "delivering"].includes(h.status)
      : activeTab.key === "completed" ? h.status === "done"
      : h.status === "failed";
  const histRows = hist.filter((h) => histTab(h)
    && !(h.mode.startsWith("browser") && localNames.has(h.name)));
  const histCounts = {
    ongoing: hist.filter((h) => ["starting", "active", "waiting", "delivering"].includes(h.status)).length,
    completed: hist.filter((h) => h.status === "done").length,
    failed: hist.filter((h) => h.status === "failed").length,
  } as Record<string, number>;

  return (
    <div>
      <PageHeader title="Transfers"
        subtitle="Downloads and uploads between your browser and connected computers."
        actions={
          <div className="flex gap-2">
            <button className="btn btn-primary" onClick={() => setSendOpen(true)}>
              <Send size={14} /> Send a file
            </button>
            <button className="btn btn-ghost" onClick={clearFinished}
              disabled={!transfers.some((t) => t.status !== "active")}>
              <Trash2 size={14} /> Clear finished
            </button>
          </div>
        }
      />

      {!loaded ? <PageSkeleton cards={0} rows={5} /> : (<>
      <div className="segmented mb-5">
        {TABS.map((t) => (
          <button key={t.key} onClick={() => setTab(t.key)}
            className={`tab ${tab === t.key ? "tab-active" : ""}`}>
            {t.label} ({counts[t.key] + (syncCounts[t.key] ?? 0) + (histCounts[t.key] ?? 0) + (sendCounts[t.key] ?? 0)})
          </button>
        ))}
      </div>

      {rows.length === 0 && shownSync.length === 0 && histRows.length === 0 && shownSends.length === 0 ? (
        <EmptyState icon={<ArrowDownToLine size={20} />} title={`No ${activeTab.label.toLowerCase()} transfers`}
          hint="Downloads and uploads from the Files page, and files moving between synced computers, appear here." />
      ) : (
        <div className="card divide-y divide-[var(--color-border)]">
          {rows.map((t) => <Row key={t.id} t={t}
            onCancel={() => cancel(t.id)} onDismiss={() => dismiss(t.id)} />)}
          {shownSync.map((r) => <SyncTransferRow key={r.key} r={r} />)}
          {histRows.map((h) => <HistoryRowView key={h.id} h={h}
            srcName={h.src_name ?? devNames.get(h.src_device_id ?? "") ?? "a PC"}
            incoming={!!h.dst_owner_id && h.dst_owner_id === userId}
            token={token} />)}
          {shownSends.map(({ s, incoming }) => (
            <WebSendRow key={s.id} s={s} incoming={incoming} token={token} />
          ))}
        </div>
      )}
      </>)}
      {sendMsg && (
        <p className="mt-3 text-xs text-[var(--color-text-dim)]">{sendMsg}</p>
      )}

      {sendOpen && (
        <Modal title="Send a file" onClose={() => setSendOpen(false)}>
          <p className="mb-3 text-xs text-[var(--color-text-dim)]">
            Pick a file on this device — it uploads to the cloud and lands in
            the recipient's Transfers, ready to download. Works phone-to-phone.
          </p>
          <input type="file" ref={sendInputRef} className="hidden"
            onChange={(e) => setSendFile(e.target.files?.[0] ?? null)} />
          <button className="input flex w-full items-center gap-2 text-left"
            onClick={() => sendInputRef.current?.click()}>
            <FileIcon name={sendFile?.name ?? "file"} size={14} />
            <span className="min-w-0 flex-1 truncate">
              {sendFile ? sendFile.name : "Choose a file…"}
            </span>
            {sendFile && <span className="text-[11px] text-[var(--color-text-faint)]">{formatBytes(sendFile.size)}</span>}
          </button>
          <div className="mt-3 flex gap-2">
            <input className="input min-w-0 flex-1" type="email"
              placeholder="Recipient's email…"
              value={sendEmail}
              onChange={(e) => { setSendEmail(e.target.value); setLookup(null); setLookupTried(false); setSendTo(""); }}
              onKeyDown={(e) => e.key === "Enter" && lookupRecipient()} />
            <button className="btn btn-ghost shrink-0" disabled={lookupBusy || !sendEmail.trim()}
              onClick={lookupRecipient}>
              {lookupBusy ? <Spinner size={14} /> : "Find"}
            </button>
          </div>
          {lookup && (
            <div className="mt-3 space-y-1.5">
              {lookup.devices.map((d) => (
                <button key={d.id}
                  onClick={() => setSendTo(`dev:${d.id}`)}
                  className={`flex w-full items-center gap-3 rounded-xl border p-2.5 text-left transition-colors ${
                    sendTo === `dev:${d.id}`
                      ? "border-[var(--color-accent)] bg-[rgba(139,92,246,0.08)]"
                      : "border-[var(--color-border)] hover:border-[var(--color-accent)]"}`}>
                  <Smartphone size={15} className="shrink-0 text-[var(--color-text-dim)]" />
                  <span className="min-w-0 flex-1 truncate text-[13px] font-medium">{d.name}</span>
                  {sendTo === `dev:${d.id}` && <Check size={14} className="shrink-0 text-[var(--color-accent)]" />}
                </button>
              ))}
              <button
                onClick={() => setSendTo(`user:${lookup.user_id}`)}
                className={`flex w-full items-center gap-3 rounded-xl border p-2.5 text-left transition-colors ${
                  sendTo === `user:${lookup.user_id}`
                    ? "border-[var(--color-accent)] bg-[rgba(139,92,246,0.08)]"
                    : "border-[var(--color-border)] hover:border-[var(--color-accent)]"}`}>
                <Send size={15} className="shrink-0 text-[var(--color-text-dim)]" />
                <span className="min-w-0 flex-1 truncate text-[13px] font-medium">
                  {lookup.self ? "My account — any of my devices" : `${lookup.email} — any device`}
                </span>
                {sendTo === `user:${lookup.user_id}` && <Check size={14} className="shrink-0 text-[var(--color-accent)]" />}
              </button>
            </div>
          )}
          {!lookup && lookupTried && !lookupBusy && (
            <p className="mt-3 text-[11px] text-[var(--color-warn)]">
              No account with that email — check the spelling. If they
              have an account, their devices show up here once they open
              the app in a browser.
            </p>
          )}
          <div className="mt-4 flex gap-2">
            <button className="btn btn-ghost flex-1" onClick={() => setSendOpen(false)}>Cancel</button>
            <button className="btn btn-primary flex-1" disabled={!sendFile || !sendTo || sendBusy}
              onClick={doWebSend}>
              {sendBusy ? <Spinner size={14} /> : <Send size={14} />} Send
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function WebSendRow({ s, incoming, token }: { s: WebSend; incoming: boolean; token: string | null }) {
  const [busy, setBusy] = useState(false);
  const Icon = incoming ? ArrowDownToLine : ArrowUpToLine;
  const waiting = s.status === "waiting";
  async function save() {
    if (!token) return;
    setBusy(true);
    try {
      const blob = await webShareDownload(token, s);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = s.name; a.click();
      URL.revokeObjectURL(url);
    } catch { /* toast-free: row state stays waiting */ }
    setBusy(false);
  }
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 py-3.5 sm:gap-4">
      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${
        waiting ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
          : s.status === "delivered" ? "bg-[rgba(52,211,153,0.12)] text-[var(--color-online)]"
          : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"}`}>
        {s.status === "delivered" ? <Check size={16} /> : waiting ? <Icon size={16} /> : <Clock size={16} />}
      </span>
      <div className="min-w-0 flex-1 basis-[200px]">
        <div className="flex items-center gap-2">
          <FileIcon name={s.name} size={14} />
          <span className="truncate text-sm font-medium">{s.name}</span>
          <span className="badge badge-purple shrink-0">phone</span>
          <span className="badge badge-gray min-w-0 truncate">
            {incoming ? `from ${s.from_email ?? "colleague"}` : `to ${s.to_email ?? "colleague"}`}
          </span>
        </div>
        <div className="mt-1 truncate text-xs text-[var(--color-text-dim)]">
          {waiting
            ? (incoming ? `${formatBytes(s.size)} waiting — download to keep it` : `${formatBytes(s.size)} waiting for download`)
            : s.status === "delivered" ? "delivered" : "expired"}
        </div>
      </div>
      {incoming && waiting && (
        <button className="btn btn-primary !px-3 !py-1.5 text-xs shrink-0" disabled={busy} onClick={save}>
          {busy ? <Spinner size={13} /> : <Download size={13} />} Download
        </button>
      )}
      <div className="hidden w-24 shrink-0 text-right text-xs text-[var(--color-text-dim)] sm:block">
        {formatBytes(s.size)}
      </div>
    </div>
  );
}

function SyncTransferRow({ r }: { r: SyncRow }) {
  const { t } = r;
  const pct = t.size > 0 ? Math.min(100, Math.round((t.received / t.size) * 100)) : null;
  const incoming = t.direction !== "out";
  const Icon = incoming ? ArrowDownToLine : ArrowUpToLine;
  const active = !t.done;
  return (
    <div className="flex items-center gap-4 px-4 py-3.5">
      <span className={`flex h-9 w-9 items-center justify-center rounded-lg ${
        active ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
          : t.ok ? "bg-[rgba(52,211,153,0.12)] text-[var(--color-online)]"
          : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"}`}>
        {active ? <Icon size={16} /> : t.ok ? <Check size={16} /> : <Clock size={16} />}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <FileIcon name={t.name} size={14} />
          <span className="min-w-0 truncate text-sm font-medium">{t.name || t.rel_path}</span>
          <span className="badge badge-gray min-w-0 truncate">
            {incoming ? `receiving on ${r.deviceName}` : `sending from ${r.deviceName}`}
          </span>
          <span className="badge badge-purple shrink-0">sync</span>
        </div>
        <div className="mt-1.5 flex items-center gap-3">
          {active ? (
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--color-surface-3)]">
              <div className="h-full rounded-full bg-[var(--color-primary)] transition-all"
                style={{ width: `${pct ?? 15}%` }} />
            </div>
          ) : (
            <span className="text-xs text-[var(--color-text-dim)]">
              {t.ok ? `${formatBytes(t.received || t.size)} completed` : "transfer failed"}
            </span>
          )}
        </div>
        <div className="mt-0.5 flex items-center gap-1.5 truncate text-[11px] text-[var(--color-text-faint)]">
          <RefreshCw size={10} className="shrink-0" />
          <span className="truncate">
            {t.dest ? `dropping to ${t.dest}` : t.rel_path || r.sessionName}
          </span>
        </div>
      </div>
      <div className="hidden w-24 shrink-0 text-right text-xs text-[var(--color-text-dim)] sm:block">
        {active ? (pct !== null ? `${pct}%` : formatBytes(t.received))
                : formatBytes(t.received || t.size)}
      </div>
    </div>
  );
}

function Row({ t, onCancel, onDismiss }: { t: Transfer; onCancel: () => void; onDismiss: () => void }) {
  const pct = t.size > 0 ? Math.round((t.received / t.size) * 100) : null;
  const Icon = t.direction === "down" ? ArrowDownToLine : ArrowUpToLine;
  return (
    <div className="flex items-center gap-4 px-4 py-3.5">
      <span className={`flex h-9 w-9 items-center justify-center rounded-lg ${
        t.status === "active" ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
          : t.status === "done" ? "bg-[rgba(52,211,153,0.12)] text-[var(--color-online)]"
          : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"}`}>
        {t.status === "done" ? <Check size={16} /> : t.status === "active" ? <Icon size={16} /> : <Clock size={16} />}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <FileIcon name={t.name} size={14} />
          <span className="min-w-0 truncate text-sm font-medium">{t.name}</span>
          <span className="badge badge-gray shrink-0 capitalize">{t.direction === "down" ? "download" : "upload"}</span>
        </div>
        <div className="mt-1.5 flex items-center gap-3">
          {t.status === "active" ? (
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--color-surface-3)]">
              <div className="h-full rounded-full bg-[var(--color-primary)] transition-all"
                style={{ width: `${pct ?? 15}%` }} />
            </div>
          ) : (
            <span className="text-xs text-[var(--color-text-dim)]">
              {t.status === "done" && `${formatBytes(t.received || t.size)} completed`}
              {t.status === "error" && (t.error ?? "transfer failed")}
              {t.status === "cancelled" && "cancelled"}
            </span>
          )}
        </div>
      </div>
      <div className="hidden w-24 shrink-0 text-right text-xs text-[var(--color-text-dim)] sm:block">
        {t.status === "active" ? (pct !== null ? `${pct}%` : formatBytes(t.received)) : formatBytes(t.received || t.size)}
      </div>
      {t.status === "active" ? (
        <button className="btn btn-ghost !px-2.5 !py-1 text-xs" onClick={onCancel}>Cancel</button>
      ) : (
        <button className="btn btn-ghost !px-2.5 !py-1 text-xs" onClick={onDismiss}>Dismiss</button>
      )}
    </div>
  );
}

function HistoryRowView({ h, srcName, incoming, token }: {
  h: HistoryRow; srcName: string; incoming?: boolean; token: string | null;
}) {
  const waiting = h.status === "waiting";
  const active = h.status === "active" || h.status === "starting" || h.status === "delivering";
  const done = h.status === "done";
  const pct = h.size > 0 ? Math.min(100, Math.round((h.received / h.size) * 100)) : null;
  const Icon = done ? Check : waiting ? Clock
    : incoming ? ArrowDownToLine
    : h.mode === "browser-up" ? ArrowUpToLine : ArrowDownToLine;
  const when = h.created_at
    ? new Date(h.created_at).toLocaleString([], {
        month: "short", day: "numeric",
        hour: "numeric", minute: "2-digit" })
    : "";
  return (
    <div className="flex items-center gap-4 px-4 py-3.5">
      <span className={`flex h-9 w-9 items-center justify-center rounded-lg ${
        active ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
          : done ? "bg-[rgba(52,211,153,0.12)] text-[var(--color-online)]"
          : waiting ? "bg-[rgba(251,191,36,0.12)] text-[var(--color-warn)]"
          : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"}`}>
        <Icon size={16} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <FileIcon name={h.name} size={14} />
          <span className="min-w-0 truncate text-sm font-medium">{h.name}</span>
          {incoming && <span className="badge badge-green shrink-0">incoming</span>}
          {h.mode === "lan" && <span className="badge badge-purple shrink-0">PC-to-PC</span>}
          {h.mode === "relay" && <span className="badge badge-gray shrink-0">cloud relay</span>}
          {h.mode === "browser-down" && <span className="badge badge-gray shrink-0">download</span>}
          {h.mode === "browser-up" && <span className="badge badge-gray shrink-0">upload</span>}
          {waiting && <span className="badge badge-gray shrink-0">queued</span>}
        </div>
        <div className="mt-1.5 flex items-center gap-3">
          {active ? (
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--color-surface-3)]">
              <div className="h-full rounded-full bg-[var(--color-primary)] transition-all"
                style={{ width: `${pct ?? 15}%` }} />
            </div>
          ) : (
            <span className="truncate text-xs text-[var(--color-text-dim)]">
              {waiting && h.dst_name
                ? `waiting for ${h.dst_name} to come online`
                : done ? `${formatBytes(h.received || h.size)} completed`
                : (h.error ?? "transfer failed")}
            </span>
          )}
        </div>
        <div className="mt-0.5 flex items-center gap-1.5 truncate text-[11px] text-[var(--color-text-faint)]">
          <span className="truncate">
            {h.dst_name
              ? `${srcName} → ${h.dst_name}${when ? ` · ${when}` : ""}`
              : when}
          </span>
        </div>
      </div>
      <div className="hidden w-24 shrink-0 text-right text-xs text-[var(--color-text-dim)] sm:block">
        {active ? (pct !== null ? `${pct}%` : formatBytes(h.received))
                : formatBytes(h.received || h.size)}
      </div>
      {waiting && h.queue_id && token && (
        <button className="btn btn-ghost !px-2.5 !py-1 text-xs"
          onClick={() => apiFetch(`/api/v1/queued-sends/${h.queue_id}`, token, { method: "DELETE" })}>
          Cancel
        </button>
      )}
    </div>
  );
}
