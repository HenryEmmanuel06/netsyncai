"use client";

import { Activity } from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { timeAgo } from "@/lib/format";
import { Spinner } from "@/components/ui";

interface ActivityRow {
  id?: string;
  action: string;
  target?: string;
  actor_email?: string;
  created_at: string;
}

export default function AdminActivity() {
  const auth = useAuth();
  const [rows, setRows] = useState<ActivityRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    let dead = false;
    const load = () =>
      apiFetch<{ activity: ActivityRow[] }>(
        "/api/v1/admin/activity?limit=200", auth.token!)
        .then((r) => { if (!dead) setRows(r.activity); })
        .catch((e) => { if (!dead) setErr(e.message); });
    load();
    const t = setInterval(load, 15000);
    return () => { dead = true; clearInterval(t); };
  }, [auth.ready, auth.token]);

  return (
    <div className="card !p-0">
      <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-4 py-3">
        <Activity size={14} className="text-[var(--color-accent)]" />
        <span className="text-[13px] font-semibold">Platform activity</span>
        <span className="ml-auto text-[10px] text-[var(--color-text-faint)]">refreshes every 15s</span>
      </div>
      <div className="max-h-[70vh] overflow-y-auto">
        {err && <div className="py-10 text-center text-[11.5px] text-[var(--color-danger)]">{err}</div>}
        {rows === null && !err && <div className="flex justify-center py-10"><Spinner size={16} /></div>}
        {rows?.length === 0 && (
          <div className="py-10 text-center text-[11px] text-[var(--color-text-dim)]">No activity recorded yet</div>
        )}
        {rows?.map((a, i) => (
          <div key={a.id ?? i}
            className="flex items-center gap-3 border-b border-[var(--color-border)] px-4 py-2.5 last:border-0">
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[12px] font-medium">{a.action}</span>
              <span className="block truncate text-[10.5px] text-[var(--color-text-faint)]">
                {a.actor_email ?? "system"}
                {a.target && ` · ${a.target}`}
              </span>
            </span>
            <span className="shrink-0 text-[10.5px] text-[var(--color-text-faint)]">
              {timeAgo(a.created_at)}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
