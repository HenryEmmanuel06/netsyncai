"use client";

import { useEffect, useRef, useState } from "react";
import { Bot, Check, CheckSquare, Download, Folder, FolderSearch, FolderSync, Monitor, Send, SendHorizontal, ShieldAlert, Square, X } from "lucide-react";
import { apiFetch, API_URL } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { formatBytes } from "@/lib/format";
import { FileIcon, Spinner, StatusDot } from "@/components/ui";
import type { Device, SharedFolder, TaskResult } from "@/types";

interface Message {
  prompt: string;
  ms?: MentionPayload[];          // chips sent with it — reused on confirm
  result?: TaskResult;
  error?: string;
  pending?: boolean;
}

interface MentionItem {
  ref: string;                 // "@uche" as inserted into the prompt
  at?: number;                 // prompt position of the @ that created it
  kind: "device" | "folder" | "file";
  label: string;
  hint: string;
  device_id?: string;
  device_name?: string;
  path?: string;
  access?: string;
  status?: string;
  isDir?: boolean;
}

const SUGGESTIONS = [
  { icon: <FolderSearch size={16} />, label: "Find and download a file",
    prompt: "Search my computers for files named proposal" },
  { icon: <FolderSync size={16} />, label: "Synchronize a folder",
    prompt: "Show my sync sessions" },
  { icon: <Send size={16} />, label: "Send a file to another device",
    prompt: "Copy report.pdf from this device to my laptop" },
  { icon: <Monitor size={16} />, label: "Show device status",
    prompt: "Show the status of my devices" },
];

function roleOf(bits?: number): string {
  const b = bits ?? 0;
  if (b & 256) return "manager";
  if (b & 252) return "editor";
  return "viewer";
}

/** Word being typed right before the caret — if it starts with @ the
 * user is mid-mention and gets suggestions. */
function activeMention(value: string, caret: number) {
  const m = value.slice(0, caret).match(/@([^\s@]*)$/);
  return m ? { frag: m[1], start: caret - m[0].length } : null;
}

interface MentionPayload {
  ref: string;
  kind: string;
  device_id?: string;
  device_name?: string;
  path?: string;
  access?: string;
}

interface SearchAllResult {
  devices: {
    device_id: string;
    device_name: string;
    status: string;
    results: { name: string; path?: string; is_dir?: boolean }[];
  }[];
}

export default function AssistantPage() {
  const { token } = useAuth();
  const [prompt, setPrompt] = useState("");
  const [history, setHistory] = useState<Message[]>([]);
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // @-mention state — picked items live as chips inside the input box;
  // the typed text itself never carries the refs
  const [mention, setMention] = useState<{ frag: string; start: number } | null>(null);
  const [sel, setSel] = useState(0);
  const [mentions, setMentions] = useState<MentionItem[]>([]);
  const [baseItems, setBaseItems] = useState<MentionItem[] | null>(null);
  const [fileItems, setFileItems] = useState<MentionItem[]>([]);
  const [fileBusy, setFileBusy] = useState(false);
  const devRole = useRef<Record<string, string>>({});
  const itemsLoadedAt = useRef(0);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [history]);

  async function ensureItems() {
    if (!token) return;
    // refresh every 30s — a share granted to you after the page loaded
    // must show up the next time you type @
    if (baseItems && Date.now() - itemsLoadedAt.current < 30_000) return;
    try {
      const [allDevices, shares] = await Promise.all([
        apiFetch<Device[]>("/api/v1/devices", token),
        apiFetch<{ owned: SharedFolder[]; granted: SharedFolder[] }>("/api/v1/sharing", token),
      ]);
      // revoked devices are deleted — never offer them as @-targets
      const devices = allDevices.filter((d) => !d.revoked_at);
      const items: MentionItem[] = [];
      const ownIds = new Set(devices.map((d) => d.id));
      for (const d of devices) {
        items.push({
          ref: `@${d.name}`, kind: "device", label: d.name,
          hint: `your computer`, device_id: d.id, device_name: d.name,
          access: "owner", status: d.status,
        });
        devRole.current[d.id] = "owner";
      }
      const seen = new Set(ownIds);
      for (const s of shares.granted) {
        const role = roleOf(s.permissions);
        const cur = devRole.current[s.device_id];
        devRole.current[s.device_id] =
          role === "manager" || cur === "manager" ? "manager"
          : role === "editor" || cur === "editor" ? "editor" : "viewer";
        if (!seen.has(s.device_id)) {
          seen.add(s.device_id);
          items.push({
            ref: `@${s.device_name}`, kind: "device", label: s.device_name,
            hint: s.owner_email ? `${s.owner_email}'s computer` : "colleague's computer",
            device_id: s.device_id, device_name: s.device_name,
            access: role, status: s.device_online ? "online" : "offline",
          });
        }
      }
      const base = (p: string) => p.replace(/[/\\]+$/, "").split(/[/\\]/).pop() || p;
      for (const s of shares.owned) {
        const label = s.label || base(s.root_path);
        items.push({
          ref: `@${label}`, kind: "folder", label,
          hint: `folder on ${s.device_name} · yours`,
          device_id: s.device_id, device_name: s.device_name,
          path: s.root_path, access: "owner",
        });
      }
      for (const s of shares.granted) {
        const label = s.label || base(s.root_path);
        items.push({
          ref: `@${label}`, kind: "folder", label,
          hint: `folder on ${s.device_name} · ${roleOf(s.permissions)}`,
          device_id: s.device_id, device_name: s.device_name,
          path: s.root_path, access: roleOf(s.permissions),
        });
      }
      setBaseItems(items);
      itemsLoadedAt.current = Date.now();
    } catch {
      setBaseItems([]);
    }
  }

  // live file suggestions — the "see all results" pool is the agent search
  useEffect(() => {
    if (!mention || !token) return;
    const q = mention.frag.trim();
    if (q.length < 2) { setFileItems([]); return; }
    const t = setTimeout(async () => {
      setFileBusy(true);
      try {
        const res = await apiFetch<SearchAllResult>(
          `/api/v1/files/search-all?q=${encodeURIComponent(q)}&limit=8`, token);
        const items: MentionItem[] = [];
        const seen = new Set<string>();   // same file via index + live scan
        for (const d of res.devices) {
          const role = devRole.current[d.device_id];
          for (const r of d.results.slice(0, 8)) {
            const key = `${d.device_id}|${r.path ?? r.name}`;
            if (seen.has(key)) continue;
            seen.add(key);
            items.push({
              ref: `@${r.name}`, kind: "file", label: r.name,
              hint: role && role !== "owner"
                ? `on ${d.device_name} · ${role}` : `on ${d.device_name}`,
              device_id: d.device_id, device_name: d.device_name,
              path: r.path, isDir: r.is_dir,
              access: role ?? "owner",
            });
          }
        }
        setFileItems(items.slice(0, 8));
      } catch {
        setFileItems([]);
      } finally {
        setFileBusy(false);
      }
    }, 250);
    return () => clearTimeout(t);
  }, [mention?.frag, token]);

  const frag = (mention?.frag ?? "").toLowerCase();
  const localItems = (baseItems ?? []).filter((i) =>
    !frag || i.label.toLowerCase().includes(frag)
  ).sort((a, b) =>
    Number(b.label.toLowerCase().startsWith(frag)) -
    Number(a.label.toLowerCase().startsWith(frag))
  );
  // no cap on devices/folders — a colleague's PCs and shared folders all
  // belong in the list (the panel scrolls); only files stay capped
  const devices = localItems.filter((i) => i.kind === "device");
  const folders = localItems.filter((i) => i.kind === "folder");
  const items = [...devices, ...folders, ...fileItems];
  const open = mention !== null && (items.length > 0 || fileBusy);

  function toggleCheck(item: MentionItem) {
    const has = mentions.some((m) => m.ref === item.ref && m.path === item.path);
    setMentions(has
      ? mentions.filter((m) => !(m.ref === item.ref && m.path === item.path))
      : [...mentions, { ...item, at: mention?.start }]);
  }

  /** A pick becomes a chip in the input — the "@frag" text is removed
   * and the chip carries the mention instead of inline text. */
  function pick(item: MentionItem) {
    const el = inputRef.current;
    const caret = el?.selectionStart ?? prompt.length;
    const next = prompt.slice(0, mention!.start) + prompt.slice(caret);
    setPrompt(next);
    setMentions((ms) => [...ms.filter((m) => !(m.ref === item.ref && m.path === item.path)),
                        { ...item, at: mention!.start }]);
    setMention(null);
    setFileItems([]);
    requestAnimationFrame(() => {
      const pos = mention!.start;
      el?.focus();
      el?.setSelectionRange(pos, pos);
    });
  }

  function removeChip(item: MentionItem) {
    setMentions((ms) => ms.filter((m) => !(m.ref === item.ref && m.path === item.path)));
    inputRef.current?.focus();
  }

  /** Close the picker and erase the "@frag" text — it was a filter, not
   * content; nothing about it belongs in the sentence. */
  function dropMention() {
    if (mention) {
      const caret = inputRef.current?.selectionStart ?? prompt.length;
      setPrompt((p) => p.slice(0, mention.start) + p.slice(caret));
    }
    setMention(null);
    setFileItems([]);
  }

  function onChange(e: React.ChangeEvent<HTMLInputElement>) {
    setPrompt(e.target.value);
    const m = activeMention(e.target.value, e.target.selectionStart ?? 0);
    setMention(m);
    setSel(0);
    if (m) void ensureItems();
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    // empty input + Backspace pops the last chip — email-style tokens
    if (e.key === "Backspace" && !prompt && mentions.length) {
      setMentions((ms) => ms.slice(0, -1));
      return;
    }
    if (!open) return;
    if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, items.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
    else if (e.key === "Escape") { e.preventDefault(); dropMention(); }
    else if (e.key === "Enter" || e.key === "Tab") {
      if (items[sel]) { e.preventDefault(); pick(items[sel]); }
    }
  }

  async function run(p: string, confirm: boolean, ms: MentionPayload[]) {
    return apiFetch<TaskResult>("/api/v1/ai/task", token!, {
      method: "POST",
      body: JSON.stringify({ prompt: p, confirm, mentions: ms }),
    });
  }

  function liveMentions(_p: string): MentionPayload[] {
    // chips are the source of truth — all of them go with the request
    return mentions
      .map(({ label: _l, hint: _h, status: _s, isDir: _d, at: _a, ...m }) => m);
  }

  async function submit(e: React.FormEvent, confirm = false) {
    e.preventDefault();
    // (Enter-with-open-panel picks instead — onKeyDown preventDefaults it,
    // so reaching here always means "send")
    // an open "@frag" at send time is a filter, not content — drop it and
    // shift later chip anchors left by its length
    let p = prompt;
    let dropAt = -1, dropLen = 0;
    if (mention) {
      const caret = inputRef.current?.selectionStart ?? prompt.length;
      dropAt = mention.start;
      dropLen = caret - mention.start;
      p = prompt.slice(0, dropAt) + prompt.slice(caret);
    }
    // splice each chip's ref back at the spot its @ was typed, so the
    // assembled prompt keeps the user's word order — descending anchors
    // keep earlier positions valid while we insert
    for (const m of [...mentions].sort((a, b) => (b.at ?? 0) - (a.at ?? 0))) {
      let at = m.at ?? p.length;
      if (dropAt >= 0 && at > dropAt) at -= dropLen;
      at = Math.max(0, Math.min(at, p.length));
      const pre = p.slice(0, at), post = p.slice(at);
      p = `${pre}${pre && !pre.endsWith(" ") ? " " : ""}${m.ref} ${post}`;
    }
    // strip stray "@" left over from mid-mention typing
    p = p.replace(/@(?=[\s,.;:!?]|$)/g, " ").replace(/\s+/g, " ").trim();
    if (!p || !token) return;
    const ms = liveMentions(p);
    setPrompt("");
    setMentions([]);
    setMention(null);
    setFileItems([]);
    setHistory((h) => [...h, { prompt: p, ms, pending: true }]);
    try {
      const result = await run(p, confirm, ms);
      setHistory((h) =>
        h.map((m) => (m.prompt === p && m.pending ? { prompt: p, ms, result } : m))
      );
      autoDownload(result);
    } catch (err) {
      setHistory((h) =>
        h.map((m) =>
          m.prompt === p && m.pending
            ? { prompt: p, error: err instanceof Error ? err.message : "failed" }
            : m
        )
      );
    }
  }

  /** Kick off the browser save for every finished download step — the
   * user asked to download, they shouldn't have to click twice. */
  function autoDownload(result: TaskResult | undefined) {
    for (const s of result?.steps ?? []) {
      const res = s.result as { download_url?: string; name?: string } | null;
      if (s.ok && res?.download_url) void saveChatFile(res as { download_url: string; name?: string });
    }
  }

  /** A finished download step carries a one-shot URL — blob-fetch with the
   * auth header (an <a> can't send it) and hand it to the browser. */
  async function saveChatFile(res: { download_url: string; name?: string; size?: number }) {
    const r = await fetch(`${API_URL}${res.download_url}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!r.ok) return;
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = res.name || "download";
    a.click();
    URL.revokeObjectURL(url);
  }

  async function confirmStep(msg: Message) {
    const ms = msg.ms ?? liveMentions(msg.prompt);
    setHistory((h) => h.map((m) => (m === msg ? { ...msg, pending: true } : m)));
    try {
      const result = await run(msg.prompt, true, ms);
      setHistory((h) => h.map((m) => (m === msg ? { ...msg, result, pending: false } : m)));
      autoDownload(result);
    } catch (err) {
      setHistory((h) => h.map((m) => (m === msg ? { ...msg, pending: false,
        error: err instanceof Error ? err.message : "failed" } : m)));
    }
  }

  return (
    <div className="mx-auto flex w-full min-h-0 max-w-3xl flex-1 flex-col">
      <div className="mb-4">
        <h1 className="text-xl font-semibold">AI Assistant</h1>
        <p className="text-xs text-[var(--color-text-dim)]">
          Use natural language to manage your files, devices, and synchronization.
          Type <span className="font-semibold text-[var(--color-accent)]">@</span> to
          mention a computer, shared folder, or file.
        </p>
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto pr-1">
        {history.length === 0 && (
          <div className="mx-auto mt-14 max-w-lg text-center">
            <span className="mx-auto flex h-16 w-16 items-center justify-center rounded-2xl bg-gradient-to-br from-[#8b5cf6] to-[#5f32d6] shadow-[0_0_50px_rgba(139,92,246,0.35)]">
              <Bot size={30} className="text-white" />
            </span>
            <h2 className="mt-5 text-2xl font-semibold">How can I help you today?</h2>
            <p className="mt-2 text-sm text-[var(--color-text-dim)]">
              Describe a file task — I plan validated steps across your computers.
            </p>
            <div className="mt-6 grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              {SUGGESTIONS.map((s) => (
                <button key={s.label} onClick={() => setPrompt(s.prompt)}
                  className="card card-hover flex items-center gap-3 p-3.5 text-left text-sm">
                  <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]">
                    {s.icon}
                  </span>
                  {s.label}
                </button>
              ))}
            </div>
          </div>
        )}

        {history.map((m, i) => (
          <div key={i} className="space-y-2">
            <div className="flex justify-end">
              <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-[var(--color-primary)] px-4 py-2.5 text-sm text-white">
                {m.prompt}
              </div>
            </div>
            {m.pending && (
              <div className="flex items-center gap-2 text-xs text-[var(--color-text-dim)]">
                <Spinner size={12} /> planning…
              </div>
            )}
            {m.error && (
              <div className="max-w-[85%] rounded-2xl rounded-bl-sm bg-[rgba(248,113,113,0.1)] px-4 py-2.5 text-sm text-[var(--color-danger)]">
                {m.error}
              </div>
            )}
            {m.result && (
              <div className="max-w-[85%] space-y-2 rounded-2xl rounded-bl-sm bg-[var(--color-surface-2)] px-4 py-3 text-sm">
                {m.result.summary && <div>{m.result.summary}</div>}
                {m.result.needs_confirmation && !m.result.executed && (
                  <button
                    onClick={() => confirmStep(m)}
                    className="flex items-center gap-2 rounded-lg bg-[rgba(248,113,113,0.15)] px-3 py-2 text-xs font-medium text-[var(--color-danger)]">
                    <ShieldAlert size={14} /> This plan can change or delete files — run it anyway?
                  </button>
                )}
                {m.result.steps.map((s, j) => (
                  <div key={j} className="flex items-start gap-2 text-xs">
                    <span className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full ${
                      s.ok === true ? "bg-[rgba(52,211,153,0.2)] text-[var(--color-online)]"
                        : s.ok === false ? "bg-[rgba(248,113,113,0.2)] text-[var(--color-danger)]"
                        : "bg-[var(--color-surface-3)] text-[var(--color-text-dim)]"}`}>
                      {s.ok === true ? <Check size={9} /> : s.ok === false ? <X size={9} /> : "•"}
                    </span>
                    <div className="min-w-0 flex-1">
                      <span className="font-mono">{s.tool}</span>
                      {s.device && <span className="text-[var(--color-text-dim)]"> on {s.device}</span>}
                      {s.error && <div className="text-[var(--color-danger)]">{s.error}</div>}
                      {s.ok && (s.result as { download_url?: string; name?: string; size?: number } | null)?.download_url && (() => {
                        const res = s.result as { download_url: string; name?: string; size?: number };
                        return (
                          <button
                            onClick={() => saveChatFile(res)}
                            title="Save again to your Downloads"
                            className="mt-1.5 flex w-full items-center gap-2.5 rounded-lg border border-[var(--color-border)] bg-[rgba(0,0,0,0.22)] p-2.5 text-left transition-colors hover:border-[rgba(139,92,246,0.6)]">
                            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]">
                              <Download size={15} />
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-[13px] font-medium text-[var(--color-text)]">{res.name || "file"}</span>
                              <span className="text-[10.5px] text-[var(--color-text-faint)]">
                                {res.size ? `${formatBytes(res.size)} · ` : ""}downloaded
                              </span>
                            </span>
                            <span className="shrink-0 rounded-md bg-[var(--color-primary)] px-2.5 py-1 text-[11px] font-semibold text-white">Save</span>
                          </button>
                        );
                      })()}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        ))}
        <div ref={bottomRef} />
      </div>

      <form onSubmit={submit} className="mt-4 pb-2">
        <div className="relative">
          {open && (
            <div className="card absolute bottom-full left-0 right-0 z-20 mb-2 max-h-72 overflow-y-auto p-1.5">
              {[
                { title: "Computers", rows: devices },
                { title: "Folders", rows: folders },
                { title: "Files", rows: fileItems },
              ].map((g) => g.rows.length > 0 && (
                <div key={g.title}>
                  <div className="px-2.5 pb-0.5 pt-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-dim)]">
                    {g.title}
                  </div>
                  {g.rows.map((it) => {
                    const idx = items.indexOf(it);
                    const isChecked = it.kind === "file"
                      && mentions.some((x) => x.ref === it.ref && x.path === it.path);
                    return (
                      <div
                        key={`${it.ref}-${it.path ?? it.device_id ?? ""}`}
                        onMouseEnter={() => setSel(idx)}
                        className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 ${
                          idx === sel ? "bg-[rgba(139,92,246,0.12)]" : ""}`}>
                        <button type="button"
                          onMouseDown={(e) => { e.preventDefault(); pick(it); }}
                          className="flex min-w-0 flex-1 items-center gap-2.5 text-left">
                          <span className="flex h-6 w-6 shrink-0 items-center justify-center">
                            {it.kind === "device"
                              ? <Monitor size={15} className="text-[var(--color-text-dim)]" />
                              : it.kind === "folder"
                              ? <Folder size={15} className="text-[var(--color-accent)]" />
                              : <FileIcon name={it.label} isDir={it.isDir} size={15} />}
                          </span>
                          <span className="min-w-0 flex-1 truncate text-sm">{it.label}</span>
                          {it.kind === "device" && it.status && <StatusDot status={it.status} />}
                        </button>
                        <span className="shrink-0 truncate text-[11px] text-[var(--color-text-dim)]">{it.hint}</span>
                        {it.kind === "file" && (
                          <button type="button" title="Select file — keeps the list open"
                            onMouseDown={(e) => { e.preventDefault(); toggleCheck(it); }}
                            className="shrink-0 text-[var(--color-text-faint)] transition-colors hover:text-[var(--color-accent)]">
                            {isChecked
                              ? <CheckSquare size={15} className="text-[var(--color-accent)]" />
                              : <Square size={15} />}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              ))}
              {fileBusy && (
                <div className="flex items-center gap-2 px-2.5 py-2 text-[11px] text-[var(--color-text-dim)]">
                  <Spinner size={11} /> searching files…
                </div>
              )}
            </div>
          )}
          {/* mentions are chips inside the composer — type text between
              them, @ opens the picker again, Backspace pops the last chip */}
          <div className="input flex flex-wrap items-center gap-1.5 !py-2">
            {mentions.map((c) => (
              <span key={`${c.ref}-${c.path ?? c.device_id ?? ""}`}
                title={c.path || c.device_name || c.ref}
                className={`flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ${
                  c.kind === "device"
                    ? "bg-[rgba(52,211,153,0.12)] text-[var(--color-online)]"
                    : c.kind === "folder"
                    ? "bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]"
                    : "bg-[var(--color-surface-3)] text-[var(--color-text)]"}`}>
                {c.kind === "device" ? <Monitor size={11} />
                  : c.kind === "folder" ? <Folder size={11} />
                  : <FileIcon name={c.label} size={11} />}
                <span className="max-w-[140px] truncate">{c.label}</span>
                <button type="button" title="Remove"
                  onMouseDown={(e) => { e.preventDefault(); removeChip(c); }}
                  className="opacity-60 hover:opacity-100">
                  <X size={10} />
                </button>
              </span>
            ))}
            <input
              ref={inputRef}
              value={prompt}
              onChange={onChange}
              onKeyDown={onKeyDown}
              onBlur={() => setTimeout(dropMention, 150)}
              placeholder={mentions.length ? "" : "e.g. 'add @report.pdf to @uche's @Videos folder'"}
              className="min-w-[90px] flex-1 bg-transparent text-sm outline-none" />
            <button type="submit" className="btn btn-primary ml-auto !px-3 !py-2" aria-label="Send"
              disabled={!prompt.trim() && !mentions.length}>
              <SendHorizontal size={16} />
            </button>
          </div>
        </div>
        <p className="mt-2 text-center text-[11px] text-[var(--color-text-dim)]">
          The planner only uses safe, allowlisted operations — destructive plans ask before running.
        </p>
      </form>
    </div>
  );
}
