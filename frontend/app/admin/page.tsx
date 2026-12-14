"use client";

import {
  Bot, ClipboardList, Folder, FolderSync, Monitor, ShieldCheck, Users,
} from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { Spinner } from "@/components/ui";
import {
  ActivityChart, DeviceStatusChart, FeatureUsageChart,
} from "./charts";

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
  activity: { action: string; created_at: string }[];
}

export default function AdminOverview() {
  const auth = useAuth();
  const [ov, setOv] = useState<Overview | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    let dead = false;
    const load = () => apiFetch<Overview>("/api/v1/admin/overview", auth.token!)
      .then((o) => { if (!dead) { setOv(o); setErr(null); } })
      .catch((e) => { if (!dead) setErr(e.message); });
    load();
    const t = setInterval(load, 15000);
    return () => { dead = true; clearInterval(t); };
  }, [auth.ready, auth.token]);

  if (err && !ov) {
    return (
      <div className="card mx-auto mt-10 max-w-md p-5 text-center text-[12.5px] text-[var(--color-danger)]">
        {err}
      </div>
    );
  }
  if (!ov) {
    return <div className="flex justify-center py-16"><Spinner size={20} /></div>;
  }

  const stats = [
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
  ];

  const usage = [
    { name: "Folders", count: ov.shared_folders },
    { name: "Access grants", count: ov.access_grants },
    { name: "Sync sessions", count: ov.sync_sessions },
    { name: "Clipboard", count: ov.clipboard_items },
    { name: "AI chats", count: ov.ai_chats },
  ];

  // group activity rows into broad categories for the bar chart
  const LABELS: [string, string][] = [
    ["file", "Files"], ["sync", "Sync"], ["device", "Devices"],
    ["folder", "Folders"], ["clipboard", "Clipboard"], ["share", "Sharing"],
    ["auth", "Auth"], ["ai", "Assistant"],
  ];
  const counts = new Map<string, number>();
  for (const a of ov.activity) {
    const key = LABELS.find(([k]) => a.action.startsWith(k + "."))?.[1]
      ?? "Other";
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const activity = [...counts.entries()]
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 8);

  return (
    <div className="space-y-4">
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

      <div className="grid gap-4 lg:grid-cols-2">
        <DeviceStatusChart
          online={ov.devices_online}
          offline={ov.devices - ov.devices_online} />
        <FeatureUsageChart rows={usage} />
      </div>
      <ActivityChart rows={activity} />
    </div>
  );
}
