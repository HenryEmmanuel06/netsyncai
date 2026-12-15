"use client";

import {
  ArrowLeft, Check, ClipboardList, Copy, Eye, Pencil, Pin, PinOff,
  Plus, Save, Trash2, UserPlus, Users, X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { Modal, Spinner } from "@/components/ui";

interface Clip {
  id: string;
  content: string;
  pinned: boolean;
  updated_at: string;
}

interface ShareRow {
  id: string;
  owner_id: string;
  subject_user_id: string;
  access: "viewer" | "editor";
  email?: string | null;
}

type Tab = "mine" | "shared" | "grants";

/** Sticky shared-clipboard button — bottom-right on every app page.
 *
 * A centred history of text snippets synced to your account — paste on
 * this device, copy on your phone. You can also grant another account
 * viewer (read/copy) or editor (everything) access to your clipboard.
 */
export function ClipboardFab() {
  const { token } = useAuth();
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<Tab>("mine");
  // non-null = looking at a clipboard someone shared with me
  const [viewing, setViewing] = useState<
    { id: string; email: string; access: string } | null>(null);
  const [access, setAccess] = useState("owner");
  const [items, setItems] = useState<Clip[] | null>(null);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [shares, setShares] = useState<
    { granting: ShareRow[]; receiving: ShareRow[] } | null>(null);
  const [grantEmail, setGrantEmail] = useState("");
  const [grantAccess, setGrantAccess] = useState<"viewer" | "editor">("viewer");
  const [grantBusy, setGrantBusy] = useState(false);
  const [grantErr, setGrantErr] = useState<string | null>(null);

  const canWrite = access !== "viewer";
  const ownerQs = viewing ? `?owner=${viewing.id}` : "";

  const loadItems = useCallback(async (bg = false) => {
    if (!token) return;
    try {
      const r = await apiFetch<{ items: Clip[]; access?: string }>(
        `/api/v1/clipboard${ownerQs}`, token);
      setItems(r.items);
      if (r.access) setAccess(r.access);
    } catch {
      // a failed reload keeps what we already had — showing nothing
      // looked like the clipboard emptied itself
      if (items === null) setItems([]);
    }
  }, [token, ownerQs]); // eslint-disable-line react-hooks/exhaustive-deps

  // coming back to a tab that sat idle — refetch instead of trusting
  // whatever state was painted before the token expired
  useEffect(() => {
    if (!open) return;
    const onVisible = () => {
      if (document.visibilityState === "visible") loadItems(true);
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [open, loadItems]);

  const loadShares = useCallback(async () => {
    if (!token) return;
    try {
      const r = await apiFetch<{ granting: ShareRow[]; receiving: ShareRow[] }>(
        "/api/v1/clipboard/shares", token);
      setShares(r);
    } catch {}
  }, [token]);

  useEffect(() => {
    if (!open) { setViewing(null); setTab("mine"); setEditId(null); return; }
    loadItems();
    loadShares();
  }, [open, token, loadItems, loadShares]);

  // switching into a shared clipboard reloads items scoped to that owner
  useEffect(() => { if (open) loadItems(); }, [viewing?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // live-ish updates: poll while the panel is open so a colleague's
  // edits appear without reopening — paused while you're mid-edit,
  // composing or a row op is in flight so state doesn't vanish
  useEffect(() => {
    if (!open) return;
    const t = setInterval(() => {
      if (editId || saving || busyId) return;
      loadItems(true);
      loadShares();
    }, 4000);
    return () => clearInterval(t);
  }, [open, editId, saving, busyId, loadItems, loadShares]);

  async function add() {
    const text = draft.trim();
    if (!token || saving || !text) return;
    setSaving(true);
    try {
      await apiFetch(`/api/v1/clipboard${ownerQs}`, token,
        { method: "POST", body: JSON.stringify({ content: text }) });
      setDraft("");
      await loadItems();
    } catch { /* keep the draft */ }
    finally { setSaving(false); }
  }

  async function togglePin(it: Clip) {
    if (!token || busyId) return;
    setBusyId(it.id);
    try {
      await apiFetch(`/api/v1/clipboard/${it.id}${ownerQs}`, token, {
        method: "PATCH", body: JSON.stringify({ pinned: !it.pinned }) });
      await loadItems();
    } catch {}
    finally { setBusyId(null); }
  }

  async function saveEdit() {
    const text = editText.trim();
    if (!token || !editId || !text) { setEditId(null); return; }
    setBusyId(editId);
    try {
      await apiFetch(`/api/v1/clipboard/${editId}${ownerQs}`, token, {
        method: "PATCH", body: JSON.stringify({ content: text }) });
      setEditId(null);
      await loadItems();
    } catch {}
    finally { setBusyId(null); }
  }

  async function remove(id: string) {
    if (!token || busyId) return;
    setBusyId(id);
    try {
      await apiFetch(`/api/v1/clipboard/${id}${ownerQs}`, token,
        { method: "DELETE" });
      setItems((xs) => xs?.filter((x) => x.id !== id) ?? null);
    } catch {}
    finally { setBusyId(null); }
  }

  async function copy(it: Clip) {
    try {
      await navigator.clipboard.writeText(it.content);
      setCopiedId(it.id);
      setTimeout(() => setCopiedId((c) => (c === it.id ? null : c)), 1600);
    } catch {}
  }

  async function grant() {
    const email = grantEmail.trim();
    if (!token || grantBusy || !email) return;
    setGrantBusy(true); setGrantErr(null);
    try {
      await apiFetch("/api/v1/clipboard/shares", token, {
        method: "POST",
        body: JSON.stringify({ email, access: grantAccess }) });
      setGrantEmail("");
      await loadShares();
    } catch (e) {
      setGrantErr(e instanceof Error ? e.message : "failed");
    } finally { setGrantBusy(false); }
  }

  async function setGrantLevel(g: ShareRow, level: string) {
    try {
      await apiFetch(`/api/v1/clipboard/shares/${g.id}`, token!, {
        method: "PATCH", body: JSON.stringify({ access: level }) });
      await loadShares();
    } catch {}
  }

  async function revoke(g: ShareRow) {
    setBusyId(g.id);
    try {
      await apiFetch(`/api/v1/clipboard/shares/${g.id}`, token!,
        { method: "DELETE" });
      setShares((s) => s
        ? { granting: s.granting.filter((x) => x.id !== g.id), receiving: s.receiving }
        : s);
    } catch {}
    finally { setBusyId(null); }
  }

  const list = (
    <div className="max-h-[46vh] space-y-1.5 overflow-y-auto pr-0.5">
      {items === null && (
        <div className="flex justify-center py-8"><Spinner size={16} /></div>
      )}
      {items?.length === 0 && (
        <div className="py-8 text-center text-[11px] leading-relaxed text-[var(--color-text-dim)]">
          Nothing saved yet — {canWrite
            ? "add a snippet above and it syncs to every signed-in device."
            : "this clipboard is empty so far."}
        </div>
      )}
      {items?.map((it) => (
        <div key={it.id}
          className={`well group flex items-start gap-2 !rounded-xl px-3 py-2.5 ${
            it.pinned ? "!border-[rgba(139,92,246,0.45)]" : ""}`}>
          {canWrite && (
            <button type="button" title={it.pinned ? "Unpin" : "Pin to top"}
              onClick={() => togglePin(it)}
              className={`mt-0.5 shrink-0 rounded p-1 transition-colors hover:bg-[var(--color-surface-3)] ${
                it.pinned ? "text-[var(--color-accent)]" : "text-[var(--color-text-faint)]"}`}>
              {it.pinned ? <PinOff size={13} /> : <Pin size={13} />}
            </button>
          )}

          {editId === it.id ? (
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
              <textarea autoFocus value={editText}
                onChange={(e) => setEditText(e.target.value)}
                rows={3}
                className="input w-full resize-y !rounded-lg !text-base leading-relaxed" />
              <div className="flex gap-1.5">
                <button type="button" onClick={saveEdit}
                  className="btn btn-primary !rounded-lg !px-2.5 !py-1 !text-[11px]">
                  <Save size={11} /> Save
                </button>
                <button type="button" onClick={() => setEditId(null)}
                  className="btn btn-ghost !rounded-lg !px-2.5 !py-1 !text-[11px]">
                  <X size={11} /> Cancel
                </button>
              </div>
            </div>
          ) : (
            <button type="button" onClick={() => copy(it)}
              title="Copy"
              className="min-w-0 flex-1 text-left">
              <div className="whitespace-pre-wrap break-words text-[12.5px] leading-relaxed text-[var(--color-text)]">
                {it.content}
              </div>
              <div className="mt-1 text-[10px] text-[var(--color-text-faint)]">
                {it.pinned && "Pinned · "}
                {new Date(it.updated_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                {", "}
                {new Date(it.updated_at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
              </div>
            </button>
          )}

          <div className="flex shrink-0 items-center gap-0.5 pt-0.5">
            <button type="button" title="Copy" onClick={() => copy(it)}
              className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[var(--color-surface-3)] hover:text-[var(--color-text)]">
              {copiedId === it.id
                ? <Check size={13} className="text-[var(--color-online)]" />
                : <Copy size={13} />}
            </button>
            {canWrite && editId !== it.id && (
              <button type="button" title="Edit"
                onClick={() => { setEditId(it.id); setEditText(it.content); }}
                className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[var(--color-surface-3)] hover:text-[var(--color-text)]">
                <Pencil size={13} />
              </button>
            )}
            {canWrite && (
              <button type="button" title="Delete" disabled={busyId === it.id}
                onClick={() => remove(it.id)}
                className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[rgba(248,113,113,0.15)] hover:text-[var(--color-danger)]">
                {busyId === it.id ? <Spinner size={12} /> : <Trash2 size={13} />}
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  );

  return (
    <>
      {open && (
        <Modal
          title="Shared clipboard"
          icon={<ClipboardList size={16} className="text-[var(--color-accent)]" />}
          subtitle="Synced to every device you're signed into — and shareable"
          onClose={() => setOpen(false)}
          size="xl"
        >
          {/* tab bar — hidden while inside someone's shared clipboard */}
          {!viewing && (
            <div className="mb-3 flex gap-1 rounded-xl bg-[var(--color-surface-2)] p-1 text-xs">
              {([
                ["mine", "Yours"],
                ["shared", `Shared with me${shares?.receiving.length ? ` · ${shares.receiving.length}` : ""}`],
                ["grants", `Sharing${shares?.granting.length ? ` · ${shares.granting.length}` : ""}`],
              ] as [Tab, string][]).map(([k, label]) => (
                <button key={k} type="button" onClick={() => setTab(k)}
                  className={`flex-1 rounded-lg px-2 py-1.5 transition-colors ${
                    tab === k
                      ? "bg-[var(--color-surface-3)] font-semibold text-[var(--color-text)]"
                      : "text-[var(--color-text-dim)] hover:text-[var(--color-text)]"}`}>
                  {label}
                </button>
              ))}
            </div>
          )}

          {/* shared-clipboard context banner + back */}
          {viewing && (
            <div className="mb-3 flex items-center gap-2">
              <button type="button" onClick={() => setViewing(null)}
                className="btn btn-ghost !rounded-lg !px-2 !py-1 !text-[11px]">
                <ArrowLeft size={12} /> Back
              </button>
              <span className="min-w-0 flex-1 truncate text-[11.5px] text-[var(--color-text-dim)]">
                <span className="font-medium text-[var(--color-text)]">{viewing.email}</span>'s clipboard
              </span>
              <span className="pill shrink-0">{viewing.access}</span>
            </div>
          )}

          {(tab === "mine" || viewing) && (
            <>
              {canWrite && (
                <div className="mb-3 flex items-end gap-2">
                  <textarea
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); add(); }
                    }}
                    placeholder="Paste or type — links, notes, code…"
                    rows={2}
                    className="input min-h-[3.4rem] flex-1 resize-y !rounded-xl !text-base leading-relaxed" />
                  <button type="button" onClick={add} disabled={saving || !draft.trim()}
                    className="btn btn-primary shrink-0 !rounded-xl !px-4 !py-2.5 !text-xs">
                    {saving ? <Spinner size={13} /> : <Plus size={14} />} Add
                  </button>
                </div>
              )}
              {!canWrite && (
                <div className="well mb-3 flex items-center gap-2 !rounded-xl px-3 py-2 text-[11px] text-[var(--color-text-dim)]">
                  <Eye size={12} className="shrink-0 text-[var(--color-text-faint)]" />
                  View access — you can read and copy; ask the owner for editor.
                </div>
              )}
              {list}
            </>
          )}

          {tab === "shared" && !viewing && (
            <div className="max-h-[48vh] space-y-1.5 overflow-y-auto pr-0.5">
              {!shares && <div className="flex justify-center py-8"><Spinner size={16} /></div>}
              {shares?.receiving.length === 0 && (
                <div className="py-8 text-center text-[11px] leading-relaxed text-[var(--color-text-dim)]">
                  Nobody has shared a clipboard with you yet — ask a
                  colleague to add you under their Sharing tab.
                </div>
              )}
              {shares?.receiving.map((g) => (
                <button key={g.id} type="button"
                  onClick={() => setViewing({ id: g.owner_id, email: g.email ?? "shared", access: g.access })}
                  className="well group flex w-full items-center gap-2.5 !rounded-xl px-3 py-2.5 text-left transition-colors hover:!border-[rgba(139,92,246,0.45)]">
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]">
                    <Users size={13} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[12.5px] font-medium text-[var(--color-text)]">
                      {g.email ?? "Shared clipboard"}
                    </span>
                    <span className="text-[10px] text-[var(--color-text-faint)]">
                      tap to open their clipboard
                    </span>
                  </span>
                  <span className={`pill shrink-0 ${g.access === "editor" ? "!text-[var(--color-accent)]" : ""}`}>
                    {g.access}
                  </span>
                </button>
              ))}
            </div>
          )}

          {tab === "grants" && !viewing && (
            <div className="max-h-[48vh] space-y-1.5 overflow-y-auto pr-0.5">
              {/* grant form */}
              <div className="well mb-2 !rounded-xl p-3">
                <div className="mb-2 text-[11px] font-medium text-[var(--color-text-dim)]">
                  Let someone access your whole clipboard
                </div>
                <div className="flex gap-2">
                  <input
                    value={grantEmail}
                    onChange={(e) => { setGrantEmail(e.target.value); setGrantErr(null); }}
                    onKeyDown={(e) => e.key === "Enter" && grant()}
                    placeholder="their email or @handle"
                    className="input min-w-0 flex-1 !rounded-lg !text-base" />
                  <select value={grantAccess}
                    onChange={(e) => setGrantAccess(e.target.value as "viewer" | "editor")}
                    className="input shrink-0 !rounded-lg !px-2 !text-xs">
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                  </select>
                  <button type="button" onClick={grant}
                    disabled={grantBusy || !grantEmail.trim()}
                    className="btn btn-primary shrink-0 !rounded-lg !px-3 !py-1.5 !text-xs">
                    {grantBusy ? <Spinner size={12} /> : <UserPlus size={13} />} Share
                  </button>
                </div>
                {grantErr && <div className="mt-1.5 text-[11px] text-[var(--color-danger)]">{grantErr}</div>}
                <div className="mt-1.5 text-[10px] leading-relaxed text-[var(--color-text-faint)]">
                  Viewers can read + copy; editors can also add, edit, pin and delete.
                </div>
              </div>

              {shares?.granting.length === 0 && (
                <div className="py-6 text-center text-[11px] text-[var(--color-text-dim)]">
                  Your clipboard is private — nobody else can see it.
                </div>
              )}
              {shares?.granting.map((g) => (
                <div key={g.id}
                  className="well flex items-center gap-2.5 !rounded-xl px-3 py-2.5">
                  <span className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-[var(--color-text)]">
                    {g.email ?? g.subject_user_id}
                  </span>
                  <select value={g.access}
                    onChange={(e) => setGrantLevel(g, e.target.value)}
                    className="input shrink-0 !rounded-lg !px-1.5 !py-1 !text-[11px]">
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                  </select>
                  <button type="button" title="Remove access" disabled={busyId === g.id}
                    onClick={() => revoke(g)}
                    className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[rgba(248,113,113,0.15)] hover:text-[var(--color-danger)]">
                    {busyId === g.id ? <Spinner size={12} /> : <Trash2 size={13} />}
                  </button>
                </div>
              ))}
            </div>
          )}
        </Modal>
      )}

      {/* sticky launcher — bottom-right on every page */}
      <button type="button" onClick={() => setOpen((o) => !o)}
        title="Shared clipboard"
        className="fixed bottom-5 right-4 z-40 flex h-12 w-12 items-center justify-center rounded-full bg-gradient-to-br from-[#8b5cf6] to-[#5f32d6] text-white shadow-[0_10px_30px_rgba(139,92,246,0.45)] transition-transform hover:scale-105 sm:right-6">
        {open ? <X size={18} /> : <ClipboardList size={18} />}
      </button>
    </>
  );
}
