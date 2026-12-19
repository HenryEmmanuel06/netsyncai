"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowLeftRight, ChevronDown, ChevronLeft, ChevronRight, Eye, Folders, FolderSync, LayoutGrid, Monitor, MonitorPlay, MousePointer2,
  History, Settings, ShieldCheck, LogOut, Boxes, Search, HardDrive, Menu, Sparkles, X, Zap,
} from "lucide-react";
import { apiFetch, API_URL } from "@/lib/api";
import { useAuth, type Auth } from "@/lib/useAuth";
import { basename, formatBytes, initials } from "@/lib/format";
import { ConfirmDialog, FolderArt, Modal, StatusDot } from "@/components/ui";
import { ScreenViewer } from "@/components/ScreenViewer";
import { ClipboardFab } from "@/components/ClipboardFab";
import { AgentUpdateNag } from "@/components/AgentUpdateNag";
import { TransferProvider } from "@/components/TransferCenter";
import { registerWebDevice } from "@/lib/webshare";
import type { Device, SharedFolder } from "@/types";

type NavItem = { href: string; label: string; icon: typeof LayoutGrid; badge?: "sync" | "access" };

const NAV_SECTIONS: { title: string; items: NavItem[] }[] = [
  {
    title: "Main menu",
    items: [
      { href: "/dashboard", label: "Dashboard", icon: LayoutGrid },
      { href: "/assistant", label: "AI Assistant", icon: Sparkles },
      { href: "/files", label: "Files", icon: Folders },
      { href: "/automations", label: "Automations", icon: Zap },
      { href: "/sync", label: "Synchronization", icon: FolderSync, badge: "sync" },
      { href: "/transfers", label: "Transfers", icon: ArrowLeftRight },
    ],
  },
  {
    title: "Management",
    items: [
      { href: "/devices", label: "Devices", icon: Monitor },
      { href: "/permissions", label: "Permissions", icon: ShieldCheck, badge: "access" },
      { href: "/activity", label: "Activity & logs", icon: History },
    ],
  },
];

const ALL_NAV = [...NAV_SECTIONS.flatMap((s) => s.items),
  { href: "/settings", label: "Settings", icon: Settings }];

/** Install + offline-shell support — registers the service worker once. */
function usePWA() {
  useEffect(() => {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }, []);
}

/** The stored theme follows the account — apply it over the localStorage
 *  paint-cache as soon as preferences arrive. */
function useAccountTheme(token: string | null) {
  useEffect(() => {
    if (!token) return;
    apiFetch<{ theme?: string }>("/api/v1/me/preferences", token)
      .then((p) => {
        if (p.theme === "dark" || p.theme === "light") {
          document.documentElement.dataset.theme = p.theme;
          localStorage.setItem("netsync:theme", p.theme);
        }
      })
      .catch(() => {});
  }, [token]);
}

function BackendBadge() {
  const [state, setState] = useState<"checking" | "online" | "down">("checking");
  useEffect(() => {
    let alive = true;
    const check = async () => {
      try {
        const r = await fetch(`${API_URL}/health`, { cache: "no-store" });
        if (alive) setState(r.ok ? "online" : "down");
      } catch {
        if (alive) setState("down");
      }
    };
    check();
    const t = setInterval(check, 30000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  const cfg = {
    checking: { label: "Connecting…", cls: "badge-amber", dot: "bg-[var(--color-warn)]" },
    online: { label: "Connected", cls: "badge-green", dot: "bg-[var(--color-online)]" },
    down: { label: "Backend unreachable", cls: "badge-red", dot: "bg-[var(--color-danger)]" },
  }[state];
  return (
    <span className={`badge ${cfg.cls}`} title={`${cfg.label}\n${API_URL}\n${state === "down" ? "The page will retry every 30s — the service may still be starting." : ""}`}>
      <span className={`inline-block h-1.5 w-1.5 rounded-full ${cfg.dot} pulse-dot`} />
      <span className="hidden sm:inline">{cfg.label}</span>
    </span>
  );
}

function StorageCard({ device, token }: { device: Device; token: string }) {
  const [drive, setDrive] = useState<{ drive: string; total: number; free: number } | null>(null);
  useEffect(() => {
    apiFetch<{ drives: { drive: string; total: number; free: number }[] }>(
      `/api/v1/devices/${device.id}/stats`, token,
    ).then((s) => setDrive(s.drives[0] ?? null)).catch(() => {});
  }, [device.id, token]);
  if (!drive) return null;
  const used = drive.total - drive.free;
  const usedPct = Math.round((used / drive.total) * 100);
  return (
    <div className="card p-3.5">
      <div className="flex items-center gap-2">
        <HardDrive size={14} className="text-[var(--color-text-dim)]" />
        <span className="text-[13px] font-semibold">Storage</span>
        <span className="ml-auto truncate text-[11px] text-[var(--color-text-faint)]">{device.name} · {drive.drive}</span>
      </div>
      <p className="mt-0.5 text-[11px] text-[var(--color-text-faint)]">
        {usedPct > 90 ? "Running low — free up space" : "Local disk on your computer"}
      </p>
      <div className="mt-3 flex justify-between text-[11px] text-[var(--color-text-dim)]">
        <span>{formatBytes(used)} of {formatBytes(drive.total)}</span>
        <span className="font-medium text-[var(--color-text)]">{usedPct}%</span>
      </div>
      <div className="progress mt-1.5"><span style={{ width: `${usedPct}%` }} /></div>
    </div>
  );
}

function NavLink({ item, active, count, collapsed }: { item: NavItem; active: boolean; count?: number; collapsed?: boolean }) {
  const Icon = item.icon;
  return (
    <Link href={item.href}
      title={collapsed ? item.label : undefined}
      className={`group relative flex items-center gap-2.5 rounded-[0.65rem] px-2.5 py-[8px] text-[13px] transition-all ${
        collapsed ? "lg:justify-center lg:px-0 lg:py-2" : ""} ${
        active
          ? "bg-gradient-to-br from-[#a07bff] via-[#8b5cf6] to-[#7c4dff] font-semibold text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.22)]"
          : "text-[var(--color-text-dim)] hover:bg-[var(--sheen-2)] hover:text-[var(--color-text)]"
      }`}>
      <Icon size={16} className={`shrink-0 transition-colors ${
        active ? "text-white" : "text-[var(--color-text-faint)] group-hover:text-[var(--color-text)]"}`} />
      <span className={`truncate ${collapsed ? "lg:hidden" : ""}`}>{item.label}</span>
      {!!count && (
        <span className={`ml-auto flex h-[18px] min-w-[18px] items-center justify-center rounded-full px-1.5 text-[10px] font-bold ${
          active ? "bg-white/25 text-white" : "bg-[var(--color-primary)] text-white"
        } ${collapsed ? "lg:hidden" : ""}`}>
          {count}
        </span>
      )}
      {!!count && collapsed && (
        <span className="absolute -right-0.5 -top-0.5 hidden h-2 w-2 rounded-full bg-white/90 lg:block" />
      )}
    </Link>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const auth = useAuth();
  usePWA();
  useAccountTheme(auth.token);
  const [devices, setDevices] = useState<Device[]>([]);
  const [shared, setShared] = useState<SharedFolder[]>([]);
  const [counts, setCounts] = useState<{ sync: number; access: number }>({ sync: 0, access: 0 });
  const [menuOpen, setMenuOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  // desktop icon-rail collapse — persisted; the mobile drawer is always full
  const [collapsed, setCollapsed] = useState(false);
  const [q, setQ] = useState("");
  // screen-share consent — pending requests aimed at me + live sessions
  // someone is watching on my devices
  const [scrSess, setScrSess] = useState<{
    id: string; status: string; kind?: string;
    viewer_id: string; owner_id: string; control?: string;
    viewer_email?: string; owner_email?: string;
    device_id: string; device_name?: string; expires_at?: string | null;
  }[]>([]);
  // an accepted owner-offer opens the global viewer right from the shell
  const [watching, setWatching] = useState<{
    deviceId: string; name: string; sessionId: string;
  } | null>(null);
  const [confirmWatchedEnd, setConfirmWatchedEnd] = useState<string | null>(null);
  const [confirmViewEnd, setConfirmViewEnd] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const refreshAll = useCallback(async () => {
    const token = auth.token;
    if (!token) return;
    const [d, sh, syncReq, accessReq, scr] = await Promise.all([
      apiFetch<Device[]>("/api/v1/devices", token).catch(() => null),
      apiFetch<{ granted: SharedFolder[] }>("/api/v1/sharing", token).catch(() => null),
      apiFetch<{ requests: unknown[] }>("/api/v1/sync/requests", token).catch(() => null),
      apiFetch<{ incoming: { status: string }[] }>("/api/v1/sharing/requests", token).catch(() => null),
      apiFetch<{ sessions: typeof scrSess }>("/api/v1/screen-sessions", token).catch(() => null),
    ]);
    if (scr) setScrSess(scr.sessions);
    if (d) setDevices(d.filter((x) => !x.revoked_at));
    if (sh) setShared(sh.granted ?? []);
    setCounts({
      sync: syncReq?.requests.length ?? 0,
      access: (accessReq?.incoming ?? []).filter((r) => r.status === "pending").length,
    });
  }, [auth.token]);

  useEffect(() => {
    refreshAll();
    const t = setInterval(refreshAll, 15000);
    return () => clearInterval(t);
  }, [refreshAll]);

  // this browser is itself a "web" device — a named target colleagues
  // can stage phone-to-phone sends to; registration is idempotent
  useEffect(() => {
    if (auth.token) void registerWebDevice(auth.token);
  }, [auth.token]);

  // server-sent events — a screen request/offer/session change pops the
  // consent modal the instant it lands instead of waiting for the poll
  useEffect(() => {
    const token = auth.token;
    if (!token) return;
    let dead = false;
    const run = async () => {
      while (!dead) {
        try {
          const res = await fetch(`${API_URL}/api/v1/events`, {
            headers: { Authorization: `Bearer ${token}` },
            cache: "no-store",
          });
          if (!res.ok || !res.body) throw new Error("no stream");
          const reader = res.body.getReader();
          const dec = new TextDecoder();
          let buf = "";
          while (!dead) {
            const { done, value } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            const chunks = buf.split("\n\n");
            buf = chunks.pop() ?? "";
            for (const c of chunks) {
              const line = c.split("\n").find((l) => l.startsWith("data:"));
              if (!line) continue;
              try {
                const ev = JSON.parse(line.slice(5).trim());
                if (typeof ev?.type === "string" && ev.type.startsWith("screen."))
                  refreshAll();
              } catch { /* malformed event */ }
            }
          }
        } catch { /* stream down — reconnect below */ }
        if (!dead) await new Promise((r) => setTimeout(r, 5000));
      }
    };
    void run();
    return () => { dead = true; };
  }, [auth.token, refreshAll]);

  // screen-share consent — requests aimed at my devices, offers aimed at
  // me, and sessions where someone is currently watching my screens
  const scrPending = scrSess.filter(
    (s) => s.status === "pending" && s.kind !== "offer"
        && s.owner_id === auth.userId);
  const scrOffers = scrSess.filter(
    (s) => s.status === "pending" && s.kind === "offer"
        && s.viewer_id === auth.userId);
  const scrWatched = scrSess.filter(
    (s) => s.status === "active" && s.owner_id === auth.userId);
  // someone asked to take remote control of one of my devices
  const scrCtrl = scrSess.filter(
    (s) => s.status === "active" && s.owner_id === auth.userId
        && s.control === "pending");
  // sessions where I'm the one watching — kept reachable after the viewer
  // closes (skip expired rows the server hasn't swept yet)
  const scrViewing = scrSess.filter(
    (s) => s.status === "active" && s.viewer_id === auth.userId
        && s.owner_id !== auth.userId
        && (!s.expires_at || new Date(s.expires_at).getTime() > Date.now()));

  async function respondScreen(id: string, approve: boolean) {
    const sess = scrSess.find((x) => x.id === id);
    try {
      await apiFetch(`/api/v1/screen-sessions/${id}/respond`, auth.token!, {
        method: "POST", body: JSON.stringify({ approve }) });
      // accepted an owner's offer → the stream opens right here
      if (approve && sess?.kind === "offer") {
        setWatching({ deviceId: sess.device_id,
                      name: sess.device_name ?? "remote screen",
                      sessionId: sess.id });
      }
    } catch { /* already resolved */ }
    setScrSess((xs) => xs.filter((x) => x.id !== id));
  }

  async function endWatched(id: string) {
    try {
      await apiFetch(`/api/v1/screen-sessions/${id}`, auth.token!, {
        method: "DELETE" });
    } catch { /* already finished */ }
    setScrSess((xs) => xs.filter((x) => x.id !== id));
  }

  async function respondControl(id: string, approve: boolean) {
    try {
      await apiFetch(`/api/v1/screen-sessions/${id}/control-respond`,
        auth.token!,
        { method: "POST", body: JSON.stringify({ approve }) });
    } catch { /* already resolved */ }
    setScrSess((xs) => xs.map((x) => x.id === id
      ? { ...x, control: approve ? "granted" : "denied" } : x));
  }

  useEffect(() => {
    const close = (e: MouseEvent) =>
      !menuRef.current?.contains(e.target as Node) && setMenuOpen(false);
    window.addEventListener("mousedown", close);
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", onKey);
    };
  }, []);

  useEffect(() => {
    setCollapsed(localStorage.getItem("netsync.navCollapsed") === "1");
  }, []);

  function toggleCollapsed() {
    setCollapsed((c) => {
      localStorage.setItem("netsync.navCollapsed", c ? "0" : "1");
      return !c;
    });
  }

  // the drawer is a phone/tablet overlay — close it whenever we navigate
  useEffect(() => { setNavOpen(false); }, [pathname]);
  useEffect(() => {
    if (!navOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setNavOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navOpen]);

  function submitSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!q.trim()) return;
    router.push(`/dashboard?q=${encodeURIComponent(q.trim())}`);
    searchRef.current?.blur();
  }

  const firstOnline = devices.find((d) => d.status === "online");
  const current = ALL_NAV.find((n) => n.href === pathname);
  const CurrentIcon = current?.icon ?? Boxes;

  return (
    <div className="flex h-[100dvh] overflow-hidden">
      {navOpen && (
        <div className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm lg:hidden"
          onClick={() => setNavOpen(false)} />
      )}
      <aside className={`fixed inset-y-0 left-0 z-50 flex w-[272px] max-w-[85vw] shrink-0 flex-col border-r border-[var(--color-border)] bg-[var(--color-sidebar)] shadow-[16px_0_40px_-12px_rgba(0,0,0,0.6)] transition-[width,transform] duration-200 lg:relative lg:z-auto lg:translate-x-0 lg:shadow-none ${
        collapsed ? "lg:w-[72px]" : "lg:w-[244px]"} ${
        navOpen ? "translate-x-0" : "-translate-x-full"}`}>
        {/* desktop collapse toggle — straddles the sidebar edge like a drawer pull */}
        <button
          className={`absolute -right-3.5 top-16 z-10 hidden h-7 w-7 items-center justify-center rounded-full border border-[var(--color-border)] bg-[var(--color-sidebar)] text-[var(--color-text-dim)] shadow-[0_2px_10px_rgba(0,0,0,0.5)] transition-colors hover:text-[var(--color-text)] lg:flex`}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          onClick={toggleCollapsed}>
          {collapsed ? <ChevronRight size={13} /> : <ChevronLeft size={13} />}
        </button>
        <div className="flex items-center pr-3">
          <Link href="/dashboard" className={`flex flex-1 items-center gap-2.5 px-4 pb-4 pt-5 ${collapsed ? "lg:justify-center lg:px-0" : ""}`}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/icons/netsync.png" alt="NetSync AI"
              className="h-9 w-9 shrink-0 rounded-xl" />
            <div className={`leading-tight ${collapsed ? "lg:hidden" : ""}`}>
              <div className="text-[15px] font-semibold tracking-tight">NetSync AI</div>
              <div className="text-[10px] text-[var(--color-text-faint)]">Distributed file automation</div>
            </div>
          </Link>
          <button className="icon-btn !h-8 !w-8 lg:!hidden" aria-label="Close menu"
            onClick={() => setNavOpen(false)}>
            <X size={15} />
          </button>
        </div>

        <form onSubmit={submitSearch} className={`px-3 ${collapsed ? "lg:hidden" : ""}`}>
          <label className="input flex cursor-text items-center gap-2 !rounded-lg !py-[7px] !text-[13px]">
            <Search size={14} className="shrink-0 text-[var(--color-text-faint)]" />
            <input ref={searchRef} value={q} onChange={(e) => setQ(e.target.value)}
              placeholder="Search files…"
              className="min-w-0 flex-1 bg-transparent outline-none placeholder:text-[var(--color-text-faint)]" />
            <kbd>⌘K</kbd>
          </label>
        </form>

        <nav className={`mt-2 flex-1 overflow-y-auto px-3 pb-3 ${collapsed ? "lg:px-2" : ""}`}>
          {NAV_SECTIONS.map((section) => (
            <div key={section.title} className="mt-4">
              <div className={`section-label mb-1.5 px-2.5 ${collapsed ? "lg:hidden" : ""}`}>{section.title}</div>
              <div className="space-y-0.5">
                {section.items.map((item) => (
                  <NavLink key={item.href} item={item} active={pathname === item.href}
                    collapsed={collapsed}
                    count={item.badge ? counts[item.badge] : undefined} />
                ))}
              </div>
            </div>
          ))}

          {shared.length > 0 && (
            <div className="mt-5">
              <div className={`section-label mb-1.5 px-2.5 ${collapsed ? "lg:hidden" : ""}`}>Shared with me</div>
              <div className="space-y-0.5">
                {shared.slice(0, 6).map((s) => (
                  <Link key={s.grant_id ?? s.id}
                    href={`/files?device=${s.device_id}&path=${encodeURIComponent(s.root_path)}`}
                    title={collapsed ? (s.label || basename(s.root_path)) : undefined}
                    className={`flex items-center gap-2.5 rounded-lg px-2.5 py-[6px] text-[13px] text-[var(--color-text-dim)] transition-colors hover:bg-[rgba(255,255,255,0.03)] hover:text-[var(--color-text)] ${collapsed ? "lg:justify-center lg:px-0 lg:py-2" : ""}`}>
                    <FolderArt size={16} tone="purple" />
                    <span className={`truncate ${collapsed ? "lg:hidden" : ""}`}>{s.label || basename(s.root_path)}</span>
                  </Link>
                ))}
              </div>
            </div>
          )}

          <div className="mt-5">
            <div className={`section-label mb-1.5 flex items-center justify-between px-2.5 ${collapsed ? "lg:hidden" : ""}`}>
              <span>Computers</span>
              {devices.length > 0 && <span className="normal-case tracking-normal">{devices.length}</span>}
            </div>
            <div className="space-y-0.5">
              {devices.map((d) => (
                <Link key={d.id} href="/devices"
                  title={collapsed ? `${d.name} — ${d.status === "online" ? "online" : "offline"}` : undefined}
                  className={`flex items-center gap-2.5 rounded-lg px-2.5 py-[6px] text-[13px] text-[var(--color-text-dim)] transition-colors hover:bg-[rgba(255,255,255,0.03)] hover:text-[var(--color-text)] ${collapsed ? "lg:justify-center lg:px-0 lg:py-2" : ""}`}>
                  <StatusDot status={d.status} />
                  <span className={`truncate ${collapsed ? "lg:hidden" : ""}`}>{d.name}</span>
                  <span className={`ml-auto text-[10px] text-[var(--color-text-faint)] ${collapsed ? "lg:hidden" : ""}`}>
                    {d.status === "online" ? "online" : "offline"}
                  </span>
                </Link>
              ))}
              {devices.length === 0 && (
                <Link href="/devices" className="block px-2.5 py-1.5 text-xs text-[var(--color-accent)]">
                  + Connect a computer
                </Link>
              )}
            </div>
          </div>
        </nav>

        <div className={`space-y-2 border-t border-[var(--color-border)] p-3 ${collapsed ? "lg:p-2" : ""}`}>
          {auth.token && firstOnline && (
            // the wide storage card can't fit the icon rail — hidden only
            // on collapsed desktops, still shown in the mobile drawer
            <div className={collapsed ? "lg:hidden" : ""}>
              <StorageCard device={firstOnline} token={auth.token} />
            </div>
          )}
          <NavLink item={{ href: "/settings", label: "Settings", icon: Settings }}
            active={pathname === "/settings"} collapsed={collapsed} />
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="z-20 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[var(--color-border)] bg-[color-mix(in_srgb,var(--color-bg)_82%,transparent)] px-3 backdrop-blur-xl sm:px-6">
          <div className="flex min-w-0 items-center gap-2.5 text-sm">
            <button className="icon-btn !h-9 !w-9 shrink-0 lg:!hidden" aria-label="Open menu"
              onClick={() => setNavOpen(true)}>
              <Menu size={17} />
            </button>
            <CurrentIcon size={16} className="hidden shrink-0 text-[var(--color-text-dim)] sm:block" />
            <span className="truncate font-medium">{current?.label ?? "NetSync AI"}</span>
          </div>
          <div className="flex shrink-0 items-center gap-2 sm:gap-3">
            <BackendBadge />
            <div className="relative" ref={menuRef}>
              <button onClick={() => setMenuOpen((o) => !o)}
                className="flex items-center gap-2 rounded-full border border-[var(--color-border)] bg-[var(--color-surface)] py-1 pl-1 pr-2 transition-colors hover:border-[var(--color-border-strong)] sm:pr-3">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-[#a07bff] to-[#7c4dff] text-[11px] font-bold text-white">
                  {initials(auth.email ?? "U")}
                </span>
                <span className="hidden max-w-[160px] truncate text-[13px] sm:inline">{auth.email?.split("@")[0] ?? ""}</span>
                <ChevronDown size={13} className="text-[var(--color-text-dim)]" />
              </button>
              {menuOpen && (
                <div className="card pop-in absolute right-0 top-full mt-2 w-56 p-1.5">
                  <div className="truncate px-2.5 pb-2 pt-1.5 text-xs text-[var(--color-text-faint)]">{auth.email}</div>
                  <Link href="/settings" onClick={() => setMenuOpen(false)} className="menu-item">
                    <Settings size={14} /> Settings
                  </Link>
                  <button onClick={auth.signOut} className="menu-item !text-[var(--color-danger)]">
                    <LogOut size={14} /> Sign out
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>
        <main className="flex-1 overflow-y-auto">
          {/* min-h-full + flex lets full-height pages (chat/assistant) claim
              the viewport with flex-1 while taller content still scrolls */}
          <div className="mx-auto flex min-h-full w-full max-w-[1400px] flex-col p-4 sm:p-6 lg:p-8">{children}</div>
        </main>
        <ClipboardFab />

        {/* live-session cards, stacked above the clipboard button:
            - "you're viewing X" — the way back into a screen after closing
              the viewer (a colleague with no shared folder has no other
              entry point on the Files page)
            - "X is watching you" — End goes through a confirmation */}
        {(scrViewing.length > 0 || scrWatched.length > 0) && (
          <div className="fixed bottom-20 right-4 z-40 flex w-[min(18rem,calc(100vw-2rem))] flex-col gap-2 sm:right-6">
            {scrViewing.map((s) => (
              <div key={s.id}
                className="flex items-center gap-3 rounded-xl border border-[rgba(139,92,246,0.45)] bg-[var(--color-surface-2)] p-3 shadow-[0_18px_48px_-10px_rgba(0,0,0,0.55)]">
                <MonitorPlay size={16} className="shrink-0 text-[var(--color-accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-xs font-medium">
                    Viewing {s.device_name ?? "a screen"}
                  </p>
                  <p className="truncate text-[11px] text-[var(--color-text-dim)]">
                    {watching?.sessionId === s.id ? "open now" : "session still live"}
                  </p>
                </div>
                {watching?.sessionId !== s.id && (
                  <button className="btn btn-primary !px-2.5 !py-1 text-xs"
                    onClick={() => setWatching({
                      deviceId: s.device_id,
                      name: s.device_name ?? "remote screen",
                      sessionId: s.id })}>
                    Open
                  </button>
                )}
                <button className="btn btn-ghost !px-2.5 !py-1 text-xs"
                  title="End this session"
                  onClick={() => setConfirmViewEnd(s.id)}>
                  End
                </button>
              </div>
            ))}
            {scrWatched.length > 0 && (
              <div className="flex items-center gap-3 rounded-xl border border-[rgba(248,113,113,0.4)] bg-[var(--color-surface-2)] p-3 shadow-[0_18px_48px_-10px_rgba(0,0,0,0.55)]">
                <span className="relative flex h-2.5 w-2.5 shrink-0">
                  <span className="absolute inset-0 animate-ping rounded-full bg-[var(--color-danger)] opacity-50" />
                  <span className="relative h-2.5 w-2.5 rounded-full bg-[var(--color-danger)]" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-xs font-medium">
                    {scrWatched[0].viewer_email ?? "A colleague"}
                    {scrWatched[0].control === "granted"
                      ? " is controlling"
                      : " is watching"}
                  </p>
                  <p className="truncate text-[11px] text-[var(--color-text-dim)]">
                    {scrWatched[0].device_name ?? "your screen"}
                    {scrWatched.length > 1 ? ` +${scrWatched.length - 1} more` : ""}
                  </p>
                </div>
                <button className="btn btn-danger !px-2.5 !py-1 text-xs"
                  onClick={() => setConfirmWatchedEnd(scrWatched[0].id)}>
                  End
                </button>
              </div>
            )}
          </div>
        )}
        {confirmViewEnd && (
          <ConfirmDialog
            title="End this screen session?"
            body={`You'll stop viewing ${scrViewing.find((s) => s.id === confirmViewEnd)?.device_name ?? "this screen"} — seeing it again will need a new request.`}
            confirmLabel="End session" danger
            onConfirm={() => {
              const id = confirmViewEnd;
              setConfirmViewEnd(null);
              if (watching?.sessionId === id) setWatching(null);
              endWatched(id);
            }}
            onCancel={() => setConfirmViewEnd(null)} />
        )}
        {confirmWatchedEnd && (
          <ConfirmDialog
            title="Stop screen sharing?"
            body={`${scrWatched.find((s) => s.id === confirmWatchedEnd)?.viewer_email ?? "They"} will immediately lose the live view and would have to ask again.`}
            confirmLabel="Stop sharing" danger
            onConfirm={() => { endWatched(confirmWatchedEnd); setConfirmWatchedEnd(null); }}
            onCancel={() => setConfirmWatchedEnd(null)} />
        )}

        {/* owner offered their screen — I get the consent modal instead */}
        {scrOffers.length > 0 && (
          <Modal title="Screen-share offer"
            onClose={() => respondScreen(scrOffers[0].id, false)}>
            <p className="text-sm">
              <span className="font-medium">{scrOffers[0].device_name ?? "A colleague"}</span>
              {" is offering to show you their screen."}
            </p>
            <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-dim)]">
              Live view to start — you'd approve remote control separately
              if they ask. The share runs up to 60 minutes and either of
              you can end it anytime.
            </p>
            <div className="mt-4 flex gap-2">
              <button className="btn btn-ghost flex-1"
                onClick={() => respondScreen(scrOffers[0].id, false)}>
                Decline
              </button>
              <button className="btn btn-primary flex-1"
                onClick={() => respondScreen(scrOffers[0].id, true)}>
                <Eye size={14} /> Watch
              </button>
            </div>
          </Modal>
        )}

        {/* remote-control ask — they can already watch; this upgrades it
            to real input on my machine, so it needs an explicit yes */}
        {scrCtrl.length > 0 && auth.token && (
          <Modal title="Remote-control request"
            icon={<MonitorPlay size={18} />}
            onClose={() => respondControl(scrCtrl[0].id, false)}>
            <p className="text-sm">
              <span className="font-medium">{scrCtrl[0].viewer_email ?? "A colleague"}</span>
              {" wants to "}
              <span className="font-medium">control</span>
              {" your screen on "}
              <span className="font-medium">{scrCtrl[0].device_name ?? "this computer"}</span>.
            </p>
            <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-dim)]">
              They'll be able to move the mouse, click, and type — as if
              sitting at this PC. Declining keeps them on view-only.
            </p>
            <div className="mt-4 flex gap-2">
              <button className="btn btn-ghost flex-1"
                onClick={() => respondControl(scrCtrl[0].id, false)}>
                View only
              </button>
              <button className="btn btn-primary flex-1"
                onClick={() => respondControl(scrCtrl[0].id, true)}>
                <MousePointer2 size={14} /> Allow control
              </button>
            </div>
          </Modal>
        )}

        <AgentUpdateNag devices={devices} />

        {watching && auth.token && (
          <ScreenViewer
            device={{ id: watching.deviceId, name: watching.name } as Device}
            token={auth.token}
            sessionId={watching.sessionId}
            onClose={() => setWatching(null)} />
        )}

        {scrPending.length > 0 && auth.token && (
          <Modal title="Screen-share request"
            onClose={() => respondScreen(scrPending[0].id, false)}>
            <p className="text-sm">
              <span className="font-medium">{scrPending[0].viewer_email ?? "A colleague"}</span>
              {" wants to watch your screen on "}
              <span className="font-medium">{scrPending[0].device_name ?? "this computer"}</span>.
            </p>
            <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-dim)]">
              It starts as a live view only — if they ask for remote
              control you'll get a separate yes/no ask. You can stop it
              anytime from the watched indicator.
            </p>
            <div className="mt-4 flex gap-2">
              <button className="btn btn-ghost flex-1"
                onClick={() => respondScreen(scrPending[0].id, false)}>
                Deny
              </button>
              <button className="btn btn-primary flex-1"
                onClick={() => respondScreen(scrPending[0].id, true)}>
                <Eye size={14} /> Allow 60 min
              </button>
            </div>
          </Modal>
        )}
      </div>
    </div>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <TransferProvider>
      <AppShell>{children}</AppShell>
    </TransferProvider>
  );
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const auth = useAuth();
  const router = useRouter();
  // admins get a dedicated dashboard, not the normal app shell
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null);
  useEffect(() => {
    if (!auth.ready || !auth.token) return;
    apiFetch<{ is_admin?: boolean }>("/api/v1/me/preferences", auth.token)
      .then((r) => setIsAdmin(!!r.is_admin))
      .catch(() => setIsAdmin(false));
  }, [auth.ready, auth.token]);
  useEffect(() => {
    if (isAdmin) router.replace("/admin");
  }, [isAdmin, router]);
  if (!auth.configured) {
    return (
      <div className="flex min-h-screen items-center justify-center p-8">
        <div className="card max-w-md p-6 text-sm text-[var(--color-text-dim)]">
          Supabase is not configured. Set NEXT_PUBLIC_SUPABASE_URL and
          NEXT_PUBLIC_SUPABASE_ANON_KEY.
        </div>
      </div>
    );
  }
  if (!auth.ready || isAdmin === null || isAdmin) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <span className="inline-block h-6 w-6 animate-spin rounded-full border-2 border-[var(--color-border)] border-t-[var(--color-primary)]" />
      </div>
    );
  }
  return <Shell>{children}</Shell>;
}

export type { Auth };
