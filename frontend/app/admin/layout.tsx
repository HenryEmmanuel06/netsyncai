"use client";

import {
  Activity, LayoutDashboard, LogOut, Monitor, Users,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { Spinner } from "@/components/ui";

const NAV = [
  { href: "/admin", label: "Overview", icon: LayoutDashboard },
  { href: "/admin/users", label: "Users", icon: Users },
  { href: "/admin/devices", label: "Devices", icon: Monitor },
  { href: "/admin/activity", label: "Activity", icon: Activity },
];

/** Admin shell — gated sidebar layout. Non-admins are sent back to
 * the app; the backend 403s the data either way. */
export default function AdminLayout({ children }: { children: React.ReactNode }) {
  const auth = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [gate, setGate] = useState<"loading" | "ok" | "deny">("loading");

  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    apiFetch<{ is_admin?: boolean }>("/api/v1/me/preferences", auth.token)
      .then((r) => setGate(r.is_admin ? "ok" : "deny"))
      .catch(() => setGate("deny"));
  }, [auth.ready, auth.token]);

  useEffect(() => {
    if (gate === "deny") router.replace("/");
  }, [gate, router]);

  if (gate !== "ok") {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner size={22} />
      </div>
    );
  }

  const navItem = (item: (typeof NAV)[number]) => {
    const active = pathname === item.href;
    return (
      <Link
        key={item.href}
        href={item.href}
        className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-[12.5px] font-medium transition ${
          active
            ? "bg-[rgba(139,92,246,0.14)] text-[var(--color-accent)]"
            : "text-[var(--color-text-dim)] hover:bg-[rgba(255,255,255,0.04)] hover:text-[var(--color-text)]"
        }`}
      >
        <item.icon size={15} />
        {item.label}
      </Link>
    );
  };

  return (
    <div className="min-h-screen">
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

      {/* mobile nav strip */}
      <nav className="mx-auto flex max-w-[1200px] gap-1 overflow-x-auto px-4 pt-3 md:hidden">
        {NAV.map(navItem)}
      </nav>

      <div className="mx-auto flex max-w-[1200px] gap-5 p-4 sm:p-6">
        {/* desktop sidebar */}
        <aside className="sticky top-20 hidden h-fit w-44 shrink-0 flex-col gap-1 rounded-2xl border border-[var(--color-border)] bg-[var(--color-card)] p-2 md:flex">
          {NAV.map(navItem)}
        </aside>
        <main className="min-w-0 flex-1">{children}</main>
      </div>
    </div>
  );
}
