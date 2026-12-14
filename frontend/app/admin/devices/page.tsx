"use client";

import { Monitor } from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { timeAgo } from "@/lib/format";
import { Spinner, StatusDot } from "@/components/ui";

interface AdminDevice {
  id: string;
  name?: string;
  platform?: string;
  agent_version?: string;
  status?: string;
  last_seen_at?: string;
  created_at?: string;
  owner_email?: string;
}

export default function AdminDevices() {
  const auth = useAuth();
  const [devices, setDevices] = useState<AdminDevice[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState("");

  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    apiFetch<{ devices: AdminDevice[] }>("/api/v1/admin/devices", auth.token)
      .then((r) => setDevices(r.devices))
      .catch((e) => setErr(e.message));
  }, [auth.ready, auth.token]);

  const filtered = (devices ?? []).filter((d) =>
    !q || (d.name ?? "").toLowerCase().includes(q.toLowerCase())
      || (d.owner_email ?? "").toLowerCase().includes(q.toLowerCase()));

  const online = devices?.filter((d) => d.status === "online").length ?? 0;

  return (
    <div className="card !p-0">
      <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-4 py-3">
        <Monitor size={14} className="text-[var(--color-accent)]" />
        <span className="text-[13px] font-semibold">Devices</span>
        {devices && (
          <span className="pill">
            {online} online · {devices.length} total
          </span>
        )}
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search device or owner…"
          className="input ml-auto w-52 !py-1.5 !text-[12px]" />
      </div>
      <div className="max-h-[70vh] overflow-y-auto">
        {err && <div className="py-10 text-center text-[11.5px] text-[var(--color-danger)]">{err}</div>}
        {devices === null && !err && <div className="flex justify-center py-10"><Spinner size={16} /></div>}
        {devices?.length === 0 && (
          <div className="py-10 text-center text-[11px] text-[var(--color-text-dim)]">No devices paired yet</div>
        )}
        {filtered.map((d) => (
          <div key={d.id}
            className="flex items-center gap-3 border-b border-[var(--color-border)] px-4 py-2.5 last:border-0">
            <StatusDot status={d.status ?? "offline"} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[13px] font-medium">{d.name ?? "Unnamed"}</span>
              <span className="block truncate text-[10.5px] text-[var(--color-text-faint)]">
                {d.owner_email ?? "unknown owner"}
                {d.platform && ` · ${d.platform}`}
                {d.agent_version && ` · v${d.agent_version}`}
              </span>
            </span>
            <span className="shrink-0 text-[10.5px] text-[var(--color-text-faint)]">
              {d.last_seen_at ? `seen ${timeAgo(d.last_seen_at)}` : "never online"}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
