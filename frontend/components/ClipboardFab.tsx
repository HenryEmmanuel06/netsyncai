"use client";

import { Check, ClipboardList, Copy, Save, X } from "lucide-react";
import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/useAuth";
import { Spinner } from "@/components/ui";

/** Sticky shared-clipboard button — bottom-right on every app page.
 *
 * Paste text on this device → it lands in your account's clipboard slot
 * → open the same panel on your phone (or any signed-in device) and copy.
 */
export function ClipboardFab() {
  const { token } = useAuth();
  const [open, setOpen] = useState(false);
  const [content, setContent] = useState("");
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [savedFlash, setSavedFlash] = useState(false);

  // refresh the slot each time the panel opens — another device may
  // have written since you last looked
  useEffect(() => {
    if (!open || !token) return;
    setLoaded(false);
    apiFetch<{ content: string; updated_at: string | null }>(
      "/api/v1/clipboard", token)
      .then((r) => {
        setContent(r.content ?? "");
        setUpdatedAt(r.updated_at);
      })
      .catch(() => {})
      .finally(() => setLoaded(true));
  }, [open, token]);

  async function save() {
    if (!token || busy || !content.trim()) return;
    setBusy(true);
    try {
      const r = await apiFetch<{ content: string; updated_at: string }>(
        "/api/v1/clipboard", token,
        { method: "PUT", body: JSON.stringify({ content }) });
      setUpdatedAt(r.updated_at);
      setSavedFlash(true);
      setTimeout(() => setSavedFlash(false), 1600);
    } catch { /* leave the text — retry on next save */ }
    finally { setBusy(false); }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {}
  }

  return (
    <>
      {open && (
        <div className="card pop-in fixed bottom-20 right-4 z-40 flex w-[21rem] max-w-[calc(100vw-2rem)] flex-col gap-2.5 !rounded-2xl p-3.5 sm:right-6">
          <div className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]">
              <ClipboardList size={14} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[13px] font-semibold">Shared clipboard</div>
              <div className="text-[10px] text-[var(--color-text-faint)]">
                {updatedAt
                  ? `saved ${new Date(updatedAt).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })} · synced to your other devices`
                  : "paste here — copy it on any device you're signed into"}
              </div>
            </div>
            <button onClick={() => setOpen(false)}
              className="rounded-md p-1 text-[var(--color-text-faint)] hover:bg-[var(--color-surface-3)] hover:text-[var(--color-text)]">
              <X size={14} />
            </button>
          </div>
          {!loaded
            ? <div className="flex h-24 items-center justify-center"><Spinner size={16} /></div>
            : (
              <textarea
                autoFocus
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="Paste or type something — links, notes, code…"
                rows={4}
                className="input max-h-40 min-h-24 w-full resize-y !rounded-xl !text-[13px] leading-relaxed" />
            )}
          <div className="flex items-center gap-2">
            <button type="button" onClick={copy} disabled={!content.trim()}
              className="btn btn-ghost !flex-1 !rounded-xl !py-1.5 !text-xs">
              {copied ? <Check size={13} className="text-[var(--color-online)]" /> : <Copy size={13} />}
              {copied ? "Copied" : "Copy"}
            </button>
            <button type="button" onClick={save}
              disabled={busy || !content.trim()}
              className="btn btn-primary !flex-1 !rounded-xl !py-1.5 !text-xs">
              {busy ? <Spinner size={12} /> : savedFlash ? <Check size={13} /> : <Save size={13} />}
              {savedFlash ? "Saved — syncs everywhere" : "Save to cloud"}
            </button>
          </div>
        </div>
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
