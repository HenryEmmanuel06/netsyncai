"use client";

import {
  Activity, Bot, ClipboardList, Folder, FolderSync, LogOut, Monitor,
  ShieldCheck, Users,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { formatDate, initials, timeAgo } from "@/lib/format";
import { StatusDot, Spinner } from "@/components/ui";

interface Overview {
  users: number;
  users_online: number;
  devices: number;
  devices_online: number;
  shared_folders: number;
  access_grants: number;
  sync_sessions: number;
  clipboard_items: number;
  ai_chats: number;
  activity: { action: string; target?: string; created_at: string }[];
}

interface AdminUser {
  id: string;
  email?: string;
  display_name?: string;
  created_at?: string;
  devices: number;
  devices_online: number;
}

/** Admin-only observability — usage analytics across the whole
 * platform. Admins land here instead of the normal app. */
export default function AdminPage() {
  const auth = useAuth();
  const router = useRouter();
  const [gate, setGate] = useState<"loading" | "ok" | "deny">("loading");
  const [ov, setOv] = useState<Overview | null>(null);
  const [users, setUsers] = useState<AdminUser[] | null>(null);

  // gate: admins only — everyone else goes back to the app
  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    apiFetch<{ is_admin?: boolean }>("/api/v1/me/preferences", auth.token)
      .then((r) => setGate(r.is_admin ? "ok" : "deny"))
      .catch(() => setGate("deny"));
  }, [auth.ready, auth.token]);

  useEffect(() => {
    if (gate === "deny") router.replace("/");
  }, [gate, router]);

  // live-ish stats — refresh the counters every 15s
  useEffect(() => {
    if (gate !== "ok" || !auth.token) return;
    let dead = false;
    async function load() {
      try {
        const [o, u] = await Promise.all([
          apiFetch<Overview>("/api/v1/admin/overview", auth.token!),
          apiFetch<{ users: AdminUser[] }>("/api/v1/admin/users", auth.token!),
        ]);
        if (!dead) { setOv(o); setUsers(u.users); }
      } catch { if (!dead) setGate("deny"); }
    }
    load();
    const t = setInterval(load, 15000);
    return () => { dead = true; clearInterval(t); };
  }, [gate, auth.token]);

  if (gate !== "ok") {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner size={22} />
      </div>
    );
  }

  const stats = ov ? [
    { icon: <Users size={15} />, label: "Users online",
      value: `${ov.users_online}`, sub: `${ov.users} total accounts` },
    { icon: <Monitor size={15} />, label: "Devices connected",
      value: `${ov.devices_online}`, sub: `${ov.devices} paired total` },
    { icon: <Folder size={15} />, label: "Managed folders",
      value: `${ov.shared_folders}`, sub: "roots shared by devices" },
    { icon: <ShieldCheck size={15} />, label: "Access grants",
      value: `${ov.access_grants}`, sub: "people given folder access" },
    { icon: <FolderSync size={15} />, label: "Sync sessions",
      value: `${ov.sync_sessions}`, sub: "created across all users" },
    { icon: <ClipboardList size={15} />, label: "Clipboard items",
      value: `${ov.clipboard_items}`, sub: "snippets saved" },
    { icon: <Bot size={15} />, label: "AI conversations",
      value: `${ov.ai_chats}`, sub: "assistant chats stored" },
  ] : [];

  return (
    <div className="min-h-screen">
      {/* slim admin header — no normal-app nav */}
      <header className="sticky top-0 z-30 border-b border-[var(--color-border)] bg-[rgba(11,11,16,0.8)] backdrop-blur">
        <div className="mx-auto flex max-w-[1200px] items-center gap-3 px-4 py-3 sm:px-6">
          <img src="/icon.png" alt="" className="h-8 w-8 rounded-lg" />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold">NetSync AI</span>
              <span className="pill !border-[rgba(139,92,246,0.5)] !text-[var(--color-accent)]">Admin</span>
            </div>
            <div className="text-[10px] text-[var(--color-text-faint)]">Platform analytics — read only</div>
          </div>
          <span className="hidden truncate text-xs text-[var(--color-text-dim)] sm:inline">{auth.email}</span>
          <button onClick={auth.signOut} className="btn btn-ghost !px-3 !py-1.5 text-xs">
            <LogOut size={13} /> Sign out
          </button>
        </div>
      </header>

      <main className="mx-auto max-w-[1200px] space-y-4 p-4 sm:p-6">
        {/* stat cards */}
        {!ov ? (
          <div className="flex justify-center py-16"><Spinner size={20} /></div>
        ) : (
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-4">
            {stats.map((s) => (
              <div key={s.label} className="card flex items-center gap-3 !p-3.5">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[rgba(139,92,246,0.12)] text-[var(--color-accent)]">
                  {s.icon}
                </span>
                <span className="min-w-0">
                  <span className="block text-lg font-bold leading-tight">{s.value}</span>
                  <span className="block truncate text-[10.5px] text-[var(--color-text-dim)]">
                    {s.label} · {s.sub}
                  </span>
                </span>
              </div>
            ))}
          </div>
        )}

        <div className="grid gap-4 lg:grid-cols-[1.4fr_1fr]">
          {/* users */}
          <div className="card !p-0">
            <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-4 py-3">
              <Users size={14} className="text-[var(--color-accent)]" />
              <span className="text-[13px] font-semibold">Users</span>
              {users && <span className="pill">{users.length}</span>}
            </div>
            <div className="max-h-[420px] overflow-y-auto">
              {users === null && <div className="flex justify-center py-10"><Spinner size={16} /></div>}
              {users?.length === 0 && (
                <div className="py-10 text-center text-[11px] text-[var(--color-text-dim)]">No accounts yet</div>
              )}
              {users?.map((u) => (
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

          {/* recent activity across the platform */}
          <div className="card !p-0">
            <div className="flex items-center gap-2 border-b border-[var(--color-border)] px-4 py-3">
              <Activity size={14} className="text-[var(--color-accent)]" />
              <span className="text-[13px] font-semibold">Recent activity</span>
            </div>
            <div className="max-h-[420px] overflow-y-auto">
              {ov?.activity.length === 0 && (
                <div className="py-10 text-center text-[11px] text-[var(--color-text-dim)]">No activity recorded yet</div>
              )}
              {ov?.activity.map((a, i) => (
                <div key={i}
                  className="border-b border-[var(--color-border)] px-4 py-2.5 last:border-0">
                  <div className="truncate text-[12px] font-medium">{a.action}</div>
                  <div className="flex items-center gap-2 text-[10.5px] text-[var(--color-text-faint)]">
                    {a.target && <span className="min-w-0 truncate">{a.target}</span>}
                    <span className="ml-auto shrink-0">{timeAgo(a.created_at)}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
