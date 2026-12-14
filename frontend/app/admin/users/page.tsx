"use client";

import { Users } from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { formatDate, initials } from "@/lib/format";
import { Spinner, StatusDot } from "@/components/ui";

interface AdminUser {
  id: string;
  email?: string;
  display_name?: string;
  created_at?: string;
  devices: number;
  devices_online: number;
}

export default function AdminUsers() {
  const auth = useAuth();
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [q, setQ] = useState("");

  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    apiFetch<{ users: AdminUser[] }>("/api/v1/admin/users", auth.token)
      .then((r) => setUsers(r.users))
      .catch((e) => setErr(e.message));
  }, [auth.ready, auth.token]);

  const filtered = (users ?? []).filter((u) =>
    !q || (u.email ?? "").toLowerCase().includes(q.toLowerCase())
      || (u.display_name ?? "").toLowerCase().includes(q.toLowerCase()));

  return (
    <div className="card !p-0">
      <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-4 py-3">
        <Users size={14} className="text-[var(--color-accent)]" />
        <span className="text-[13px] font-semibold">Users</span>
        {users && <span className="pill">{users.length}</span>}
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search by email or name…"
          className="input ml-auto w-52 !py-1.5 !text-[12px]" />
      </div>
      <div className="max-h-[70vh] overflow-y-auto">
        {err && <div className="py-10 text-center text-[11.5px] text-[var(--color-danger)]">{err}</div>}
        {users === null && !err && <div className="flex justify-center py-10"><Spinner size={16} /></div>}
        {users?.length === 0 && (
          <div className="py-10 text-center text-[11px] text-[var(--color-text-dim)]">No accounts yet</div>
        )}
        {filtered.map((u) => (
          <div key={u.id}
            className="flex items-center gap-3 border-b border-[var(--color-border)] px-4 py-2.5 last:border-0">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-[#a07bff] to-[#7c4dff] text-[11px] font-bold text-white">
              {initials(u.email ?? "U")}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[13px] font-medium">{u.email ?? u.id}</span>
              <span className="text-[10.5px] text-[var(--color-text-faint)]">
                {u.display_name && `${u.display_name} · `}
                joined {u.created_at ? formatDate(u.created_at) : "—"}
              </span>
            </span>
            <span className="flex shrink-0 items-center gap-1.5 text-[11px] text-[var(--color-text-dim)]">
              <StatusDot status={u.devices_online > 0 ? "online" : "offline"} />
              {u.devices_online}/{u.devices} devices
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
