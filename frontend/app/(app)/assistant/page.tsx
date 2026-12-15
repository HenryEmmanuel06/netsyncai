"use client";

import { useEffect, useRef, useState } from "react";
import { Bot, Check, CheckSquare, Download, Folder, FolderSearch, FolderSync, History, Monitor, Pencil, Plus, Search, Send, SendHorizontal, ShieldAlert, Square, Trash2, UserRound, X } from "lucide-react";
import { apiFetch, API_URL } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { formatBytes } from "@/lib/format";
import { FileIcon, Modal, Spinner, StatusDot } from "@/components/ui";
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

interface MentionPayload {
  ref: string;
  kind: string;
  device_id?: string;
  device_name?: string;
  path?: string;
  access?: string;
}

interface Convo {
  id: string;
  title: string;
  at: number;
  messages: Message[];
  html: string;                        // composer DOM incl. chips
  chips: Record<string, MentionItem>;  // mid → mention data
}

/** AI summaries sometimes arrive as one run-on line ("…: 1. do this
 * 2. do that") — force each numbered step onto its own line. */
function formatSummary(text: string): string {
  return text.replace(/ (\d+)\.\s/g, "\n$1. ").trim();
}

interface SearchAllResult {
  devices: {
    device_id: string;
    device_name: string;
    status: string;
    results: { name: string; path?: string; is_dir?: boolean }[];
  }[];
}

/** One file row inside a step's result list — download always,
 * rename/delete when the caller can write (owner or editor+). */
function ResultRow({ row, devId, canWrite, onChanged }: {
  row: { name: string; path?: string; is_dir?: boolean; size?: number };
  devId?: string;
  canWrite: boolean;
  onChanged: (kind: "renamed" | "deleted", row: unknown, newName?: string) => void;
}) {
  const { token } = useAuth();
  const [editing, setEditing] = useState(false);
  const [newName, setNewName] = useState(row.name);
  const [confirmDel, setConfirmDel] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const actionable = !!devId && !!row.path && !row.is_dir;

  async function download() {
    if (!devId || !row.path) return;
    const r = await fetch(
      `${API_URL}/api/v1/devices/${devId}/files/download?path=${encodeURIComponent(row.path)}`,
      { headers: { Authorization: `Bearer ${token}` } });
    if (!r.ok) { setErr("download failed"); return; }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = row.name;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function rename() {
    const name = newName.trim();
    if (!name || name === row.name || !devId || !row.path) { setEditing(false); return; }
    setBusy(true); setErr("");
    try {
      await apiFetch(`/api/v1/devices/${devId}/files/rename`, token!, {
        method: "POST",
        body: JSON.stringify({ path: row.path, new_name: name }),
      });
      onChanged("renamed", row, name);
      setEditing(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "rename failed");
    } finally { setBusy(false); }
  }

  async function del() {
    if (!confirmDel) {
      setConfirmDel(true);
      setTimeout(() => setConfirmDel(false), 3000);
      return;
    }
    setBusy(true); setErr("");
    try {
      await apiFetch(
        `/api/v1/devices/${devId}/files/file?path=${encodeURIComponent(row.path!)}`,
        token!, { method: "DELETE" });
      onChanged("deleted", row);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "delete failed");
      setConfirmDel(false);
    } finally { setBusy(false); }
  }

  return (
    <div className="group flex items-center gap-2 px-2.5 py-1">
      <FileIcon name={row.name} isDir={row.is_dir} size={13} />
      {editing ? (
        <input
          autoFocus
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void rename();
            else if (e.key === "Escape") setEditing(false);
          }}
          className="min-w-0 flex-1 rounded bg-[var(--color-surface-3)] px-1.5 py-0.5 text-[12px] text-[var(--color-text)] outline-none ring-1 ring-[var(--color-primary)]" />
      ) : (
        <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--color-text)]">{row.name}</span>
      )}
      {err && <span className="shrink-0 text-[10px] text-[var(--color-danger)]">{err}</span>}
      {row.size != null && !editing && (
        <span className="shrink-0 text-[10px] text-[var(--color-text-faint)]">{formatBytes(row.size)}</span>
      )}
      {actionable && !editing && (
        <span className="flex shrink-0 items-center gap-0.5 text-[var(--color-text-faint)]">
          {busy ? <Spinner size={12} /> : (
            <>
              <button type="button" title="Download" onClick={() => void download()}
                className="rounded p-1 hover:bg-[var(--color-surface-3)] hover:text-[var(--color-accent)]">
                <Download size={13} />
              </button>
              {canWrite && (
                <>
                  <button type="button" title="Rename"
                    onClick={() => { setNewName(row.name); setEditing(true); }}
                    className="rounded p-1 hover:bg-[var(--color-surface-3)] hover:text-[var(--color-accent)]">
                    <Pencil size={12} />
                  </button>
                  <button type="button" title={confirmDel ? "Click again to delete" : "Delete"}
                    onClick={() => void del()}
                    className={`rounded p-1 ${confirmDel
                      ? "bg-[rgba(248,113,113,0.2)] text-[var(--color-danger)]"
                      : "hover:bg-[var(--color-surface-3)] hover:text-[var(--color-danger)]"}`}>
                    <Trash2 size={12} />
                  </button>
                </>
              )}
            </>
          )}
        </span>
      )}
      {editing && (
        <button type="button" title="Apply" onClick={() => void rename()} disabled={busy}
          className="shrink-0 rounded p-1 text-[var(--color-online)] hover:bg-[var(--color-surface-3)]">
          {busy ? <Spinner size={12} /> : <Check size={13} />}
        </button>
      )}
    </div>
  );
}

export default function AssistantPage() {
  const { token, userId } = useAuth();
  const [prompt, setPrompt] = useState("");
  const [history, setHistory] = useState<Message[]>([]);
  // conversations persist to the account (Postgres) — survive refresh,
  // navigation AND follow the user across devices
  const [curId, setCurId] = useState(() => crypto.randomUUID());
  const [convs, setConvs] = useState<Convo[]>([]);
  const [histOpen, setHistOpen] = useState(false);
  const [histQuery, setHistQuery] = useState("");
  const [histSel, setHistSel] = useState<Set<string>>(new Set());
  const restored = useRef(false);

  // ── conversation persistence ───────────────────────────────────────
  // restore the latest conversation once the session is known
  useEffect(() => {
    if (restored.current || !userId || !token) return;
    restored.current = true;
    apiFetch<{ convs: (Convo & { id: string })[] }>("/api/v1/ai/chats", token)
      .then((r) => {
        const cs = (r.convs ?? []).map((c) => ({
          id: c.id, title: c.title ?? "",
          at: c.at ?? Date.now(),
          messages: c.messages ?? [],
          html: c.html ?? "", chips: c.chips ?? {},
        }));
        setConvs(cs);
        const c = cs[0];
        if (c) {
          setCurId(c.id);
          setHistory(c.messages);
          chipMap.current = new Map(Object.entries(c.chips ?? {}));
          midSeq.current = Object.keys(c.chips ?? {}).length;
          requestAnimationFrame(() => {
            if (editorRef.current) {
              editorRef.current.innerHTML = c.html ?? "";
              rebuildFromDom();
            }
          });
        }
      })
      .catch(() => { /* unreachable store — start with an empty chat */ });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userId, token]);

  // upsert the live convo into the list on every change — typed-but-
  // unsent composer content persists too (chips live in the DOM html)
  useEffect(() => {
    if (!restored.current) return;
    setConvs((cs) => {
      const convo: Convo = {
        id: curId,
        title: history[0]?.prompt.slice(0, 48) || "New chat",
        at: Date.now(),
        messages: history.map((m) => ({ ...m, pending: false })),
        html: editorRef.current?.innerHTML ?? "",
        chips: Object.fromEntries(chipMap.current),
      };
      const next = [convo, ...cs.filter((c) => c.id !== curId)].slice(0, 30);
      return history.length ? next : cs;
    });
  }, [history, prompt, curId]);

  // debounced save — the convs array replaces the account's rows; a
  // 1.2s quiet period keeps typing from hammering the API
  useEffect(() => {
    if (!restored.current || !token) return;
    const t = setTimeout(() => {
      apiFetch("/api/v1/ai/chats", token, {
        method: "PUT",
        body: JSON.stringify({ convs }),
      }).catch(() => { /* next change retries */ });
    }, 1200);
    return () => clearTimeout(t);
  }, [convs, token]);

  function newChat() {
    setCurId(crypto.randomUUID());
    setHistory([]);
    setComposerText("");
    setHistOpen(false);
  }

  function switchConvo(c: Convo) {
    setCurId(c.id);
    setHistory(c.messages);
    chipMap.current = new Map(Object.entries(c.chips ?? {}));
    midSeq.current = Math.max(midSeq.current, Object.keys(c.chips ?? {}).length);
    if (editorRef.current) {
      editorRef.current.innerHTML = c.html ?? "";
      rebuildFromDom();
    }
    setHistOpen(false);
  }

  function deleteConvo(id: string) {
    setConvs((cs) => cs.filter((c) => c.id !== id));
    setHistSel((s) => { const n = new Set(s); n.delete(id); return n; });
    if (id === curId) {      // deleted the open conversation — clear it
      setHistory([]);
      setComposerText("");
      setCurId(crypto.randomUUID());
    }
  }

  function deleteSelected() {
    if (!histSel.size) return;
    const ids = new Set(histSel);
    setConvs((cs) => cs.filter((c) => !ids.has(c.id)));
    setHistSel(new Set());
    if (ids.has(curId)) {
      setHistory([]);
      setComposerText("");
      setCurId(crypto.randomUUID());
    }
  }

  function clearAllHistory() {
    setConvs([]);
    setHistSel(new Set());
    setHistory([]);
    setComposerText("");
    setCurId(crypto.randomUUID());
    setHistOpen(false);
  }
  const bottomRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLDivElement>(null);

  // @-mention state — picked items are inline chip tokens inside a
  // contenteditable composer; DOM order IS the mention order
  const [mention, setMention] = useState<{ frag: string } | null>(null);
  const [sel, setSel] = useState(0);
  const [mentions, setMentions] = useState<MentionItem[]>([]);
  const [baseItems, setBaseItems] = useState<MentionItem[] | null>(null);
  const [fileItems, setFileItems] = useState<MentionItem[]>([]);
  const [fileBusy, setFileBusy] = useState(false);
  const devRole = useRef<Record<string, string>>({});
  const devIdByName = useRef<Record<string, string>>({});
  const itemsLoadedAt = useRef(0);
  const chipMap = useRef(new Map<string, MentionItem>());
  const midSeq = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const [running, setRunning] = useState(false);
  // one-shot download URLs are consumed by the first fetch — keep the
  // blob so the Save button can re-trigger the save without refetching
  const dlCache = useRef(new Map<string, Blob>());
  const [dlErr, setDlErr] = useState<Record<string, string>>({});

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
        devIdByName.current[d.name.toLowerCase()] = d.id;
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
        if (s.device_name) devIdByName.current[s.device_name.toLowerCase()] = s.device_id;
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
  const searchCache = useRef(new Map<string, MentionItem[]>());
  useEffect(() => {
    if (!mention || !token) return;
    const q = mention.frag.trim().toLowerCase();
    if (q.length < 2) { setFileItems([]); return; }
    // keystrokes mostly extend or rewind the same query — cache the
    // merged result per query so backspacing/retyping is instant
    const hit = searchCache.current.get(q);
    if (hit) { setFileItems(hit); return; }
    const t = setTimeout(async () => {
      setFileBusy(true);
      try {
        const res = await apiFetch<SearchAllResult>(
          `/api/v1/files/search-all?q=${encodeURIComponent(q)}&limit=8`, token);
        const items: MentionItem[] = [];
        const seen = new Set<string>();   // same file via index + live scan
        for (const d of res.devices) {
          const role = devRole.current[d.device_id];
          for (const r of d.results) {   // no cap — the panel scrolls
            const key = `${d.device_id}|${r.path ?? r.name}`;
            if (seen.has(key)) continue;
            seen.add(key);
            items.push({
              ref: `@${r.name}`,
              kind: r.is_dir ? "folder" : "file",   // dirs are mentionable destinations
              label: r.name,
              hint: role && role !== "owner"
                ? `on ${d.device_name} · ${role}` : `on ${d.device_name}`,
              device_id: d.device_id, device_name: d.device_name,
              path: r.path, isDir: r.is_dir,
              access: role ?? "owner",
            });
          }
        }
        setFileItems(items);
        if (searchCache.current.size > 60) searchCache.current.clear();
        searchCache.current.set(q, items);
      } catch {
        setFileItems([]);
      } finally {
        setFileBusy(false);
      }
    }, 400);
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
  // shared roots plus directories found inside them by the search —
  // dirs land in the Folders group where you'd look for them
  const folders = [
    ...localItems.filter((i) => i.kind === "folder"),
    ...fileItems.filter((i) => i.isDir),
  ];
  const items = [...devices, ...folders, ...fileItems];
  const open = mention !== null && (items.length > 0 || fileBusy);

  // ── contenteditable composer: text nodes + inline chip tokens ────────

  /** DOM → model: a chip serializes as " @ref " in prompt order. */
  function readComposer(): { text: string; chips: MentionItem[] } {
    const root = editorRef.current;
    if (!root) return { text: "", chips: [] };
    const parts: string[] = [];
    const chips: MentionItem[] = [];
    root.childNodes.forEach((n) => {
      if (n.nodeType === Node.TEXT_NODE) parts.push(n.textContent ?? "");
      else {
        const el = n as HTMLElement;
        const it = el.dataset?.mid ? chipMap.current.get(el.dataset.mid) : undefined;
        if (it) {
          chips.push(it);
          parts.push(` ${it.ref} `);
        } else parts.push(el.innerText ?? "");
      }
    });
    return { text: parts.join(""), chips };
  }

  function rebuildFromDom() {
    const { text, chips } = readComposer();
    setPrompt(text);
    setMentions(chips);
  }

  /** The "@frag" word right before the caret, if the caret sits in a
   * text node — chips are contenteditable=false so the caret lands in
   * text or between nodes (offset indexes childNodes then). */
  function caretMention(): { frag: string } | null {
    const sel = window.getSelection();
    const root = editorRef.current;
    if (!sel?.anchorNode || !root) return null;
    let node: Node | null = sel.anchorNode;
    let off = sel.anchorOffset;
    if (node.nodeType !== Node.TEXT_NODE) {
      node = root.childNodes[Math.max(0, off - 1)] ?? null;
      if (!node || node.nodeType !== Node.TEXT_NODE) return null;
      off = (node.textContent ?? "").length;
    }
    const before = (node.textContent ?? "").slice(0, off);
    const m = before.match(/@([^\s@]*)$/);
    return m ? { frag: m[1] } : null;
  }

  /** The current frag's range inside its text node (verified), or null. */
  function fragRange(): { node: Text; start: number; end: number } | null {
    const sel = window.getSelection();
    const root = editorRef.current;
    if (!mention || !sel?.anchorNode || !root?.contains(sel.anchorNode)) return null;
    if (sel.anchorNode.nodeType !== Node.TEXT_NODE) return null;
    const node = sel.anchorNode as Text;
    const end = sel.anchorOffset;
    const start = end - mention.frag.length - 1;
    if (start < 0 || node.data.slice(start, end) !== `@${mention.frag}`) return null;
    return { node, start, end };
  }

  function chipEl(it: MentionItem): HTMLElement {
    const mid = `m${midSeq.current++}`;
    chipMap.current.set(mid, it);
    const chip = document.createElement("span");
    chip.className = `ai-chip ai-chip-${it.kind}`;
    chip.contentEditable = "false";
    chip.dataset.mid = mid;
    const lbl = document.createElement("span");
    lbl.className = "ai-chip-label";
    lbl.textContent = it.label;
    const x = document.createElement("button");
    x.type = "button";
    x.className = "ai-chip-x";
    x.textContent = "×";
    x.dataset.mid = mid;
    chip.append(lbl, x);
    return chip;
  }

  /** Insert a chip token where the "@frag" is (or at the end if the
   * caret wandered) — text can then continue right after it.
   * keepOpen leaves the picker up so more files can be checked. */
  function insertChip(it: MentionItem, keepOpen = false) {
    const root = editorRef.current;
    if (!root) return;
    const chip = chipEl(it);
    const fr = fragRange();
    if (fr) {
      const before = document.createTextNode(fr.node.data.slice(0, fr.start));
      const after = document.createTextNode(` ${fr.node.data.slice(fr.end)}`);
      fr.node.replaceWith(before, chip, after);
      const sel = window.getSelection();
      const r = document.createRange();
      r.setStart(after, 1);
      r.collapse(true);
      sel?.removeAllRanges();
      sel?.addRange(r);
    } else {
      root.appendChild(chip);
      root.appendChild(document.createTextNode(" "));
    }
    setMention(keepOpen ? { frag: "" } : null);
    setFileItems([]);
    rebuildFromDom();
    root.focus();
  }

  function removeChipEl(el: HTMLElement | null) {
    el?.remove();
    rebuildFromDom();
  }

  function toggleCheck(item: MentionItem) {
    const cur = mentions.find((m) => m.ref === item.ref && m.path === item.path);
    if (cur) {
      const el = editorRef.current?.querySelector(
        `[data-mid="${[...chipMap.current].find(([, v]) => v === cur)?.[0] ?? ""}"]`);
      removeChipEl(el as HTMLElement | null);
    } else insertChip(item, true);   // panel stays up for the next check
  }

  /** A pick or checkbox inserts an inline chip where the @ was. */
  function pick(item: MentionItem) {
    insertChip(item);
  }

  /** Close the picker and erase the "@frag" text — it was a filter, not
   * content; nothing about it belongs in the sentence. */
  function dropMention() {
    const fr = fragRange();
    if (fr) {
      fr.node.data = fr.node.data.slice(0, fr.start) + fr.node.data.slice(fr.end);
      rebuildFromDom();
    }
    setMention(null);
    setFileItems([]);
  }

  function setComposerText(t: string) {
    const root = editorRef.current;
    if (root) root.textContent = t;
    chipMap.current.clear();
    rebuildFromDom();
    root?.focus();
  }

  function onEditorInput() {
    rebuildFromDom();
    const m = caretMention();
    setMention(m);
    setSel(0);
    if (m) void ensureItems();
  }

  function onEditorClick(e: React.MouseEvent) {
    // × inside a chip removes the token
    const btn = (e.target as HTMLElement).closest("button.ai-chip-x");
    if (btn) {
      e.preventDefault();
      removeChipEl(btn.closest(".ai-chip") as HTMLElement | null);
    }
  }

  function onEditorPaste(e: React.ClipboardEvent) {
    e.preventDefault();
    const t = e.clipboardData.getData("text/plain");
    const sel = window.getSelection();
    if (!sel?.rangeCount) return;
    const r = sel.getRangeAt(0);
    r.deleteContents();
    r.insertNode(document.createTextNode(t));
    r.collapse(false);
    rebuildFromDom();
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.key === "Enter") {
      e.preventDefault();                       // single-line composer
      if (open && items[sel]) pick(items[sel]);
      else void submit();
      return;
    }
    if (!open) return;
    if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(s + 1, items.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(s - 1, 0)); }
    else if (e.key === "Escape") { e.preventDefault(); dropMention(); }
    else if (e.key === "Tab") {
      if (items[sel]) { e.preventDefault(); pick(items[sel]); }
    }
  }

  async function run(p: string, confirm: boolean, ms: MentionPayload[]) {
    return apiFetch<TaskResult>("/api/v1/ai/task", token!, {
      method: "POST",
      body: JSON.stringify({ prompt: p, confirm, mentions: ms }),
      signal: abortRef.current?.signal,
    });
  }

  function liveMentions(_p: string): MentionPayload[] {
    // chips are the source of truth — all of them go with the request
    return mentions
      .map(({ label: _l, hint: _h, status: _s, isDir: _d, ...m }) => m);
  }

  function stopRun() {
    abortRef.current?.abort();
  }

  async function submit(e?: React.FormEvent, confirm = false) {
    e?.preventDefault();
    if (running) return;
    // an open "@frag" at send time is a filter, not content — drop it,
    // then serialize the composer (chips already interleave their refs)
    dropMention();
    // chips serialize into the text as " @ref " — DOM order preserved
    let { text: p } = readComposer();
    p = p.replace(/@(?=[\s,.;:!?]|$)/g, " ").replace(/\s+/g, " ").trim();
    if (!p || !token) return;
    const ms = liveMentions(p);
    setComposerText("");
    setMentions([]);
    chipMap.current.clear();
    setMention(null);
    setFileItems([]);
    setHistory((h) => [...h, { prompt: p, ms, pending: true }]);
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setRunning(true);
    try {
      const result = await run(p, confirm, ms);
      setHistory((h) =>
        h.map((m) => (m.prompt === p && m.pending ? { prompt: p, ms, result } : m))
      );
      autoDownload(result);
    } catch (err) {
      const stopped = ctrl.signal.aborted ||
        (err instanceof Error && err.name === "AbortError");
      setHistory((h) =>
        h.map((m) =>
          m.prompt === p && m.pending
            ? { prompt: p, error: stopped ? "stopped" : err instanceof Error ? err.message : "failed" }
            : m
        )
      );
    } finally {
      setRunning(false);
      abortRef.current = null;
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
   * auth header (an <a> can't send it) and hand it to the browser. The
   * blob is cached by URL: auto-download consumes the URL, the Save card
   * re-saves from the cache. */
  async function saveChatFile(res: { download_url: string; name?: string; size?: number }) {
    let blob = dlCache.current.get(res.download_url);
    if (!blob) {
      const r = await fetch(`${API_URL}${res.download_url}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!r.ok) {
        setDlErr((e) => ({ ...e, [res.download_url]: "download expired — ask again" }));
        return;
      }
      blob = await r.blob();
      dlCache.current.set(res.download_url, blob);
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = res.name || "download";
    document.body.appendChild(a);   // Firefox needs the anchor in the DOM
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  }

  async function confirmStep(msg: Message) {
    const ms = msg.ms ?? liveMentions(msg.prompt);
    setHistory((h) => h.map((m) => (m === msg ? { ...msg, pending: true } : m)));
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setRunning(true);
    try {
      const result = await run(msg.prompt, true, ms);
      setHistory((h) => h.map((m) => (m === msg ? { ...msg, result, pending: false } : m)));
      autoDownload(result);
    } catch (err) {
      const stopped = ctrl.signal.aborted ||
        (err instanceof Error && err.name === "AbortError");
      setHistory((h) => h.map((m) => (m === msg ? { ...msg, pending: false,
        error: stopped ? "stopped" : err instanceof Error ? err.message : "failed" } : m)));
    } finally {
      setRunning(false);
      abortRef.current = null;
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

      {/* floating round action buttons — pinned top-right below the nav */}
      <div className="fixed right-5 top-[4.75rem] z-30 flex items-center gap-2">
        <div className="group relative">
          <button type="button" onClick={newChat} aria-label="New chat"
            className="flex h-9 w-9 items-center justify-center rounded-full border border-[var(--color-border)] bg-[var(--color-surface-2)] text-[var(--color-text-dim)] shadow-lg transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]">
            <Plus size={16} />
          </button>
          <span className="pointer-events-none absolute right-0 top-full mt-1.5 whitespace-nowrap rounded-md border border-[var(--color-border)] bg-[var(--color-surface-3)] px-2 py-1 text-[10px] text-[var(--color-text)] opacity-0 shadow-lg transition-opacity group-hover:opacity-100">
            New chat
          </span>
        </div>
        <div className="group relative">
          <button type="button" onClick={() => setHistOpen((o) => !o)}
            aria-label="Chat history"
            className={`flex h-9 w-9 items-center justify-center rounded-full border shadow-lg transition-colors ${
              histOpen
                ? "border-[var(--color-accent)] bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]"
                : "border-[var(--color-border)] bg-[var(--color-surface-2)] text-[var(--color-text-dim)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"}`}>
            <History size={15} />
          </button>
          <span className="pointer-events-none absolute right-0 top-full mt-1.5 whitespace-nowrap rounded-md border border-[var(--color-border)] bg-[var(--color-surface-3)] px-2 py-1 text-[10px] text-[var(--color-text)] opacity-0 shadow-lg transition-opacity group-hover:opacity-100">
            Chat history
          </span>
          {histOpen && (
            <Modal title="Chat history" icon={<History size={16} className="text-[var(--color-accent)]" />}
              subtitle="Search, reopen, or clean up past conversations"
              onClose={() => setHistOpen(false)}
              footer={
                <div className="flex w-full items-center gap-2">
                  <span className="text-[11px] text-[var(--color-text-faint)]">
                    {histSel.size ? `${histSel.size} selected` : `${convs.length} conversation${convs.length === 1 ? "" : "s"}`}
                  </span>
                  <span className="flex-1" />
                  {histSel.size > 0 && (
                    <button type="button" className="btn btn-danger !px-3 !py-1.5 !text-xs"
                      onClick={deleteSelected}>
                      <Trash2 size={12} /> Delete selected
                    </button>
                  )}
                  <button type="button" className="btn btn-ghost !px-3 !py-1.5 !text-xs !text-[var(--color-danger)]"
                    onClick={clearAllHistory}>
                    Clear all
                  </button>
                </div>
              }>
              <div className="relative mb-2.5">
                <Search size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-text-faint)]" />
                <input
                  autoFocus
                  value={histQuery}
                  onChange={(e) => setHistQuery(e.target.value)}
                  placeholder="Search conversations…"
                  className="input w-full !pl-9 !py-2 !text-xs" />
              </div>
              <div className="max-h-[46vh] space-y-1 overflow-y-auto pr-0.5">
                {convs
                  // match the title, every prompt, and the AI's answers —
                  // users remember what they ASKED for, not how they phrased it
                  .filter((c) => c.messages.length > 0 && (!histQuery ||
                    `${c.title} ${c.messages.map((m) =>
                      `${m.prompt} ${m.result?.summary ?? ""} ${m.error ?? ""}`)
                      .join(" ")}`
                      .toLowerCase().includes(histQuery.toLowerCase())))
                  .map((c) => (
                    <div key={c.id}
                      className={`group flex items-center gap-2 rounded-lg px-2 py-2 transition-colors hover:bg-[var(--color-surface-3)] ${
                        c.id === curId ? "bg-[rgba(139,92,246,0.08)]" : ""}`}>
                      <button type="button" title="Select"
                        onClick={() => setHistSel((s) => {
                          const n = new Set(s);
                          if (n.has(c.id)) n.delete(c.id); else n.add(c.id);
                          return n;
                        })}
                        className="shrink-0 text-[var(--color-text-faint)]">
                        {histSel.has(c.id)
                          ? <CheckSquare size={15} className="text-[var(--color-accent)]" />
                          : <Square size={15} />}
                      </button>
                      <button type="button" onClick={() => switchConvo(c)}
                        className="flex min-w-0 flex-1 flex-col gap-0.5 text-left">
                        <span className="truncate text-[12.5px] font-medium text-[var(--color-text)]">
                          {c.title}
                          {c.id === curId && (
                            <span className="ml-1.5 text-[9px] font-semibold uppercase tracking-wider text-[var(--color-accent)]">current</span>
                          )}
                        </span>
                        <span className="text-[10px] text-[var(--color-text-faint)]">
                          {c.messages.length} message{c.messages.length === 1 ? "" : "s"} ·{" "}
                          {new Date(c.at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                          {", "}
                          {new Date(c.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
                        </span>
                      </button>
                      <button type="button" title="Delete this conversation"
                        onClick={() => deleteConvo(c.id)}
                        className="shrink-0 rounded p-1 text-[var(--color-text-faint)] opacity-0 transition-opacity hover:bg-[rgba(248,113,113,0.15)] hover:text-[var(--color-danger)] group-hover:opacity-100">
                        <Trash2 size={13} />
                      </button>
                    </div>
                  ))}
                {convs.every((c) => !c.messages.length) && (
                  <div className="py-8 text-center text-[11px] text-[var(--color-text-dim)]">
                    No past conversations yet — chats save automatically
                  </div>
                )}
                {convs.some((c) => c.messages.length) && histQuery && convs
                  .filter((c) => c.messages.length > 0 &&
                    `${c.title} ${c.messages.map((m) =>
                      `${m.prompt} ${m.result?.summary ?? ""} ${m.error ?? ""}`)
                      .join(" ")}`
                      .toLowerCase().includes(histQuery.toLowerCase()))
                  .length === 0 && (
                  <div className="py-8 text-center text-[11px] text-[var(--color-text-dim)]">
                    Nothing matches that search
                  </div>
                )}
              </div>
            </Modal>
          )}
        </div>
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
                <button key={s.label} onClick={() => setComposerText(s.prompt)}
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
                <Spinner size={12} /> {m.result ? "running…" : "planning…"}
              </div>
            )}
            {m.error && (
              <div className="max-w-[85%] rounded-2xl rounded-bl-sm bg-[rgba(248,113,113,0.1)] px-4 py-2.5 text-sm text-[var(--color-danger)]">
                {m.error}
              </div>
            )}
            {m.result && (
              <div className="max-w-[85%] space-y-2 rounded-2xl rounded-bl-sm bg-[var(--color-surface-2)] px-4 py-3 text-sm">
                {m.result.summary && (
                  <div className="whitespace-pre-line">{formatSummary(m.result.summary)}</div>
                )}
                {m.result.needs_confirmation && !m.result.executed && (
                  <button
                    onClick={() => confirmStep(m)}
                    className="flex items-center gap-2 rounded-lg bg-[rgba(248,113,113,0.15)] px-3 py-2 text-xs font-medium text-[var(--color-danger)]">
                    <ShieldAlert size={14} /> This plan can change or delete files — run it anyway?
                  </button>
                )}
                {m.result.steps.map((s, j) => {
                  const res = s.result as {
                    download_url?: string; name?: string; size?: number;
                    results?: { name: string; path?: string; is_dir?: boolean; size?: number }[];
                    entries?: { name: string; path?: string; is_dir?: boolean; size?: number }[];
                    roots?: { path: string; label?: string }[];
                    written_to?: string; out_path?: string; moved?: string;
                    renamed?: string; copied?: string; deleted?: string;
                    created?: string; bytes?: number;
                    existed?: boolean; requested?: string;
                    renamed_to?: string | null;
                    platform?: string; agent_version?: string;
                    libreoffice?: boolean;
                    drives?: { drive: string; total: number; free: number }[];
                    transfers?: { name?: string; done?: boolean }[];
                    sync_sessions?: Record<string, { paused?: boolean }>;
                    people?: { email?: string; role?: string; folder?: string }[];
                    note?: string;
                  } | null;
                  // "send @f to @uche @Videos" → the destination it wrote to
                  const outcome = res && (
                    res.written_to || res.out_path || res.moved || res.renamed
                    || res.copied || res.deleted || res.created);
                  const listing = (res?.results ?? res?.entries ?? []).slice(0, 50);
                  const moreCount = (res?.results ?? res?.entries ?? []).length - listing.length;
                  const devId = s.device
                    ? devIdByName.current[s.device.toLowerCase()]
                    : undefined;
                  const rowRole = devId ? devRole.current[devId] : undefined;
                  const canWrite = rowRole === "owner" || rowRole === "editor"
                    || rowRole === "manager";
                  return (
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
                      {s.ok && res && (res.results || res.entries)
                        && listing.length === 0 && (
                        <div className="mt-1 text-[11px] text-[var(--color-text-dim)]">
                          no files found — nothing matched in the shared folder
                        </div>
                      )}
                      {s.ok && outcome && (
                        <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--color-text-dim)]">
                          <Check size={10} className="text-[var(--color-online)]" />
                          <span className="truncate">→ {outcome}{res?.bytes ? ` (${formatBytes(res.bytes)})` : ""}</span>
                        </div>
                      )}
                      {s.ok && res?.existed && res?.renamed_to && (
                        <div className="mt-0.5 text-[10.5px] text-[var(--color-warn)]">
                          “{res.requested}” already existed there — created as “{res.renamed_to}” instead
                        </div>
                      )}
                      {listing.length > 0 && (
                        <div className="mt-1.5 max-h-60 space-y-px overflow-y-auto rounded-lg border border-[var(--color-border)] bg-[rgba(0,0,0,0.22)] py-1">
                          {listing.map((r, k) => (
                            <ResultRow key={k} row={r} devId={devId} canWrite={canWrite}
                              onChanged={(kind, row, name) => {
                                setHistory((h) => h.map((x) => x === m ? {
                                  ...x,
                                  result: {
                                    ...x.result!,
                                    steps: x.result!.steps.map((st, i) => {
                                      if (i !== j || !st.result) return st;
                                      const rr = st.result as { results?: unknown[]; entries?: unknown[] };
                                      const patch = (list?: unknown[]) =>
                                        list?.map((it) => it === row && name
                                          ? { ...(it as typeof r), name,
                                              path: (r.path ?? "").replace(/[^\\/]+$/, "") + name }
                                          : it)
                                          .filter((it) => kind !== "deleted" || it !== row);
                                      return {
                                        ...st,
                                        result: { ...rr,
                                          results: patch(rr.results),
                                          entries: patch(rr.entries) },
                                      };
                                    }),
                                  },
                                } : x));
                              }} />
                          ))}
                          {moreCount > 0 && (
                            <div className="px-2.5 py-1 text-[10.5px] text-[var(--color-text-faint)]">
                              +{moreCount} more — ask to narrow it down
                            </div>
                          )}
                        </div>
                      )}
                      {res?.roots && !listing.length && (
                        <div className="mt-1.5 space-y-px overflow-hidden rounded-lg border border-[var(--color-border)] bg-[rgba(0,0,0,0.22)] py-1">
                          {res.roots.slice(0, 8).map((r, k) => (
                            <div key={k} className="flex items-center gap-2 px-2.5 py-1">
                              <Folder size={13} className="text-[var(--color-accent)]" />
                              <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--color-text)]">{r.label || r.path}</span>
                            </div>
                          ))}
                        </div>
                      )}
                      {/* list_access — who can see a shared folder + their role */}
                      {s.ok && res?.people && (
                        <div className="mt-1.5 space-y-px overflow-hidden rounded-lg border border-[var(--color-border)] bg-[rgba(0,0,0,0.22)] py-1">
                          {res.people.length === 0 ? (
                            <div className="px-2.5 py-1.5 text-[11px] text-[var(--color-text-dim)]">
                              {res.note ?? "nobody yet — this folder isn't shared with anyone"}
                            </div>
                          ) : res.people.map((p, k) => (
                            <div key={k} className="flex items-center gap-2 px-2.5 py-1">
                              <UserRound size={13} className="shrink-0 text-[var(--color-accent)]" />
                              <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--color-text)]">{p.email}</span>
                              <span className="badge badge-purple capitalize">{p.role}</span>
                              <span className="hidden max-w-[40%] truncate text-[10.5px] text-[var(--color-text-faint)] sm:inline">{p.folder}</span>
                            </div>
                          ))}
                        </div>
                      )}
                      {/* get_device_status — platform/disk/activity card */}
                      {s.ok && (res?.platform || res?.drives || res?.transfers
                        || res?.sync_sessions) && (
                        <div className="mt-1 space-y-0.5 text-[11px] leading-relaxed text-[var(--color-text-dim)]">
                          {res.platform && (
                            <div>
                              {res.platform} · agent v{res.agent_version} ·
                              LibreOffice {res.libreoffice ? "available" : "not installed"}
                            </div>
                          )}
                          {res.drives?.map((d) => (
                            <div key={d.drive}>
                              {d.drive} — {formatBytes(d.free)} free of {formatBytes(d.total)}
                            </div>
                          ))}
                          {res.transfers && (
                            <div>{res.transfers.length
                              ? `${res.transfers.length} recent transfer${res.transfers.length === 1 ? "" : "s"}`
                              : "No recent transfers"}</div>
                          )}
                          {res.sync_sessions && (
                            <div>{Object.keys(res.sync_sessions).length
                              ? `${Object.keys(res.sync_sessions).length} sync session${Object.keys(res.sync_sessions).length === 1 ? "" : "s"}`
                              : "No active sync sessions"}</div>
                          )}
                        </div>
                      )}
                      {s.ok && res?.download_url && (
                        <button
                          onClick={() => saveChatFile(res as { download_url: string; name?: string })}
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
                      )}
                      {res?.download_url && dlErr[res.download_url] && (
                        <div className="mt-1 text-[10.5px] text-[var(--color-danger)]">
                          {dlErr[res.download_url]}
                        </div>
                      )}
                    </div>
                  </div>
                  );
                })}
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
                { title: "Files", rows: fileItems.filter((r) =>
                    !r.isDir && (!frag || r.label.toLowerCase().includes(frag))) },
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
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-sm">{it.label}</span>
                            {/* same-named folders need location context —
                                'testing' inside Videos vs testing in Docs;
                                hover shows the full path */}
                            {it.path && it.kind !== "device" && (
                              <span title={it.path}
                                className="block truncate text-[10px] leading-tight text-[var(--color-text-faint)]">
                                in {it.path.replace(/[\\/][^\\/]+$/, "").split(/[\\/]/).pop() || it.path}
                              </span>
                            )}
                          </span>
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
          {/* chips are inline tokens inside the composer — type text
              between them, @ opens the picker, Backspace eats a chip */}
          <div className="input flex items-center gap-2 !py-2">
            <div
              ref={editorRef}
              contentEditable
              suppressContentEditableWarning
              role="textbox"
              aria-label="Prompt"
              data-placeholder="Describe a task — type @ to mention a computer, folder, or file"
              onInput={onEditorInput}
              onKeyDown={onKeyDown}
              onClick={onEditorClick}
              onPaste={onEditorPaste}
              onBlur={() => setTimeout(dropMention, 150)}
              className="ai-composer flex-1 text-sm outline-none" />
            {running ? (
              <button type="button" onClick={stopRun} title="Stop generating"
                className="ml-auto flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-lg bg-[rgba(248,113,113,0.15)] text-[var(--color-danger)] transition-colors hover:bg-[rgba(248,113,113,0.25)]">
                <Square size={13} />
              </button>
            ) : (
              <button type="submit" className="btn btn-primary ml-auto shrink-0 !px-3 !py-2" aria-label="Send"
                disabled={!prompt.trim()}>
                <SendHorizontal size={16} />
              </button>
            )}
          </div>
        </div>
        <p className="mt-2 text-center text-[11px] text-[var(--color-text-dim)]">
          The planner only uses safe, allowlisted operations — destructive plans ask before running.
        </p>
      </form>
    </div>
  );
}
