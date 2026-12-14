"use client";

import { useCallback, useEffect, useState } from "react";
import { Pause, Play, Plus, Sparkles, Trash2, Zap } from "lucide-react";
import { useAuth } from "@/lib/useAuth";
import { apiFetch } from "@/lib/api";
import { Dropdown, EmptyState, PageHeader, Spinner } from "@/components/ui";

interface Schedule {
  id: string;
  prompt: string;
  interval_minutes: number;
  enabled: boolean;
  next_run_at?: string | null;
  last_run_at?: string | null;
  last_result?: string | null;
  created_at?: string;
}

const INTERVALS = [
  { value: "60", label: "every hour" },
  { value: "360", label: "every 6 hours" },
  { value: "1440", label: "daily" },
  { value: "10080", label: "weekly" },
];

function everyLabel(minutes: number): string {
  return INTERVALS.find((i) => Number(i.value) === minutes)?.label
    ?? `every ${minutes} min`;
}

function fmt(iso?: string | null): string {
  if (!iso) return "never";
  const d = new Date(iso);
  return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ", " +
    d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

export default function AutomationsPage() {
  const { token } = useAuth();
  const [rows, setRows] = useState<Schedule[] | null>(null);
  const [prompt, setPrompt] = useState("");
  const [interval, setInterval_] = useState("1440");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const r = await apiFetch<{ schedules: Schedule[] }>("/api/v1/automations", token);
      setRows(r.schedules);
    } catch (e) {
      setError(e instanceof Error ? e.message : "failed to load");
      setRows([]);
    }
  }, [token]);

  useEffect(() => { void load(); }, [load]);

  async function create() {
    if (!token || busy || !prompt.trim()) return;
    setBusy(true); setError(null); setNotice(null);
    try {
      const r = await apiFetch<{ summary?: string }>("/api/v1/automations", token, {
        method: "POST",
        body: JSON.stringify({ prompt: prompt.trim(), interval_minutes: Number(interval) }),
      });
      setNotice(r.summary ? `Scheduled: ${r.summary}` : "Automation scheduled");
      setPrompt("");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "couldn't schedule that");
    } finally { setBusy(false); }
  }

  async function toggle(s: Schedule) {
    if (!token) return;
    await apiFetch(`/api/v1/automations/${s.id}`, token, {
      method: "PATCH", body: JSON.stringify({ enabled: !s.enabled }),
    });
    await load();
  }

  async function remove(s: Schedule) {
    if (!token) return;
    await apiFetch(`/api/v1/automations/${s.id}`, token, { method: "DELETE" });
    await load();
  }

  return (
    <div>
      <PageHeader title="Automations"
        subtitle="Recurring tasks the assistant runs for you on a schedule — plan once, run forever." />

      {error && <div className="mb-3 rounded-lg bg-[rgba(248,113,113,0.1)] px-3 py-2 text-xs text-[var(--color-danger)]">{error}</div>}
      {notice && <div className="mb-3 rounded-lg bg-[rgba(52,211,153,0.1)] px-3 py-2 text-xs text-[var(--color-online)]">{notice}</div>}

      <div className="card mb-6 p-4">
        <label className="mb-2 block text-xs font-medium text-[var(--color-text-dim)]">
          Describe a recurring task
        </label>
        <div className="flex flex-col gap-2 sm:flex-row">
          <input className="input flex-1" value={prompt}
            placeholder="e.g. compress today's screenshots in Downloads — keep the originals"
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && create()} />
          <Dropdown className="w-40" value={interval}
            onChange={setInterval_} options={INTERVALS} />
          <button className="btn btn-primary shrink-0" disabled={busy || !prompt.trim()}
            onClick={create}>
            {busy ? <Spinner size={13} /> : <><Plus size={14} /> Schedule</>}
          </button>
        </div>
        <p className="mt-2 flex items-start gap-1.5 text-[11px] text-[var(--color-text-faint)]">
          <Sparkles size={11} className="mt-0.5 shrink-0" />
          The assistant plans it once, then it runs unattended at every interval —
          copy, compress, rename, search and organize work; destructive tasks can't be scheduled.
        </p>
      </div>

      {rows === null ? (
        <div className="py-16 text-center"><Spinner /></div>
      ) : rows.length === 0 ? (
        <EmptyState icon={<Zap size={20} />} title="No automations yet"
          hint="Schedule a recurring task above — like weekly screenshot cleanup or daily photo compression." />
      ) : (
        <div className="card divide-y divide-[var(--color-border)]">
          {rows.map((s) => (
            <div key={s.id} className="flex items-center gap-4 px-4 py-3.5">
              <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${
                s.enabled ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
                  : "bg-[var(--color-surface-2)] text-[var(--color-text-dim)]"}`}>
                <Zap size={16} />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className={`truncate text-sm font-medium ${s.enabled ? "" : "text-[var(--color-text-dim)]"}`}>
                    {s.prompt}
                  </span>
                  <span className="badge badge-purple shrink-0">{everyLabel(s.interval_minutes)}</span>
                  {!s.enabled && <span className="badge badge-gray shrink-0">paused</span>}
                </div>
                <div className="mt-0.5 truncate text-[11px] text-[var(--color-text-faint)]">
                  next run {fmt(s.next_run_at)} · last run {fmt(s.last_run_at)}
                  {s.last_result && s.last_result !== "ok" && (
                    <span className="text-[var(--color-danger)]"> — {s.last_result}</span>
                  )}
                </div>
              </div>
              <button className="btn btn-ghost !px-2.5 !py-1.5 text-xs" onClick={() => toggle(s)}
                title={s.enabled ? "Pause" : "Resume"}>
                {s.enabled ? <Pause size={13} /> : <Play size={13} />}
                {s.enabled ? "Pause" : "Resume"}
              </button>
              <button className="btn btn-ghost !p-2 text-[var(--color-danger)]" title="Delete"
                onClick={() => remove(s)}>
                <Trash2 size={14} />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
