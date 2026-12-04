"use client";

import {
  Check, ClipboardList, Copy, Pencil, Pin, PinOff, Plus, Save, Trash2, X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { Modal, Spinner } from "@/components/ui";

interface Clip {
  id: string;
  content: string;
  pinned: boolean;
  updated_at: string;
}

/** Sticky shared-clipboard button — bottom-right on every app page.
 *
 * Opens a centred history of text snippets synced to your account:
 * paste on this device, copy on your phone. Each row can be pinned,
 * edited, copied, or deleted.
 */
export function ClipboardFab() {
  const { token } = useAuth();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Clip[] | null>(null);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [editId, setEditId] = useState<string | null>(null);
  const [editText, setEditText] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !token) return;
    setItems(null);
    apiFetch<{ items: Clip[] }>("/api/v1/clipboard", token)
      .then((r) => setItems(r.items))
      .catch(() => setItems([]));
  }, [open, token]);

  async function refresh() {
    const r = await apiFetch<{ items: Clip[] }>("/api/v1/clipboard", token!);
    setItems(r.items);
  }

  async function add() {
    const text = draft.trim();
    if (!token || saving || !text) return;
    setSaving(true);
    try {
      await apiFetch("/api/v1/clipboard", token,
        { method: "POST", body: JSON.stringify({ content: text }) });
      setDraft("");
      await refresh();
    } catch { /* keep the draft */ }
    finally { setSaving(false); }
  }

  async function togglePin(it: Clip) {
    if (!token || busyId) return;
    setBusyId(it.id);
    try {
      await apiFetch(`/api/v1/clipboard/${it.id}`, token, {
        method: "PATCH", body: JSON.stringify({ pinned: !it.pinned }) });
      await refresh();
    } catch {}
    finally { setBusyId(null); }
  }

  async function saveEdit() {
    const text = editText.trim();
    if (!token || !editId || !text) { setEditId(null); return; }
    setBusyId(editId);
    try {
      await apiFetch(`/api/v1/clipboard/${editId}`, token, {
        method: "PATCH", body: JSON.stringify({ content: text }) });
      setEditId(null);
      await refresh();
    } catch {}
    finally { setBusyId(null); }
  }

  async function remove(id: string) {
    if (!token || busyId) return;
    setBusyId(id);
    try {
      await apiFetch(`/api/v1/clipboard/${id}`, token,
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

  return (
    <>
      {open && (
        <Modal
          title="Shared clipboard"
          icon={<ClipboardList size={16} className="text-[var(--color-accent)]" />}
          subtitle="Synced to every device you're signed into — pin, edit, copy"
          onClose={() => { setOpen(false); setEditId(null); }}
          wide
        >
          {/* compose — new snippet lands at the top of the history */}
          <div className="mb-3 flex items-end gap-2">
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); add(); }
              }}
              placeholder="Paste or type — links, notes, code…"
              rows={2}
              className="input min-h-[3.4rem] flex-1 resize-y !rounded-xl !text-[13px] leading-relaxed" />
            <button type="button" onClick={add} disabled={saving || !draft.trim()}
              className="btn btn-primary shrink-0 !rounded-xl !px-4 !py-2.5 !text-xs">
              {saving ? <Spinner size={13} /> : <Plus size={14} />} Add
            </button>
          </div>

          <div className="max-h-[48vh] space-y-1.5 overflow-y-auto pr-0.5">
            {items === null && (
              <div className="flex justify-center py-8"><Spinner size={16} /></div>
            )}
            {items?.length === 0 && (
              <div className="py-8 text-center text-[11px] leading-relaxed text-[var(--color-text-dim)]">
                Nothing saved yet — add a snippet above and it appears
                on every device you're signed into.
              </div>
            )}
            {items?.map((it) => (
              <div key={it.id}
                className={`well group flex items-start gap-2 !rounded-xl px-3 py-2.5 ${
                  it.pinned ? "!border-[rgba(139,92,246,0.45)]" : ""}`}>
                <button type="button" title={it.pinned ? "Unpin" : "Pin to top"}
                  onClick={() => togglePin(it)}
                  className={`mt-0.5 shrink-0 rounded p-1 transition-colors hover:bg-[var(--color-surface-3)] ${
                    it.pinned ? "text-[var(--color-accent)]" : "text-[var(--color-text-faint)]"}`}>
                  {it.pinned ? <PinOff size={13} /> : <Pin size={13} />}
                </button>

                {editId === it.id ? (
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <textarea autoFocus value={editText}
                      onChange={(e) => setEditText(e.target.value)}
                      rows={3}
                      className="input w-full resize-y !rounded-lg !text-[12.5px] leading-relaxed" />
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
                  {editId !== it.id && (
                    <button type="button" title="Edit"
                      onClick={() => { setEditId(it.id); setEditText(it.content); }}
                      className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[var(--color-surface-3)] hover:text-[var(--color-text)]">
                      <Pencil size={13} />
                    </button>
                  )}
                  <button type="button" title="Delete" disabled={busyId === it.id}
                    onClick={() => remove(it.id)}
                    className="rounded p-1 text-[var(--color-text-faint)] transition-colors hover:bg-[rgba(248,113,113,0.15)] hover:text-[var(--color-danger)]">
                    {busyId === it.id ? <Spinner size={12} /> : <Trash2 size={13} />}
                  </button>
                </div>
              </div>
            ))}
          </div>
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
