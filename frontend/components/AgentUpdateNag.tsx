"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { Download, X } from "lucide-react";
import { Modal } from "@/components/ui";
import { isVersionOutdated, useAgentDownload, useLatestRelease } from "@/lib/download";
import type { Device } from "@/types";

/** Annoying-on-purpose update reminder.
 *
 * Pops a modal naming every device running an outdated agent — on the
 * first load AND on every page navigation — until all of them are on
 * the latest release. Dismissing only lasts for the current page; the
 * next navigation brings it back. That's the point: an old agent means
 * broken remote control, slow frames and missing features for BOTH
 * people in a session, so a soft once-ever banner gets ignored.
 */
export function AgentUpdateNag({ devices }: { devices: Device[] }) {
  const pathname = usePathname();
  const latest = useLatestRelease();
  const dl = useAgentDownload();
  const [dismissedPage, setDismissedPage] = useState<string | null>(null);

  // web devices have no agent — "web" semver-parses as ancient and would
  // falsely nag a phone to download a desktop installer
  const outdated = devices.filter(
    (d) => d.platform !== "web" && d.agent_version
        && isVersionOutdated(d.agent_version, latest.tag));

  // dismiss resets per-page — next navigation re-opens it
  useEffect(() => setDismissedPage(null), [pathname]);
  if (!latest.tag || !outdated.length || dismissedPage === pathname) return null;

  return (
    <Modal title="NetSync agent update available"
      onClose={() => setDismissedPage(pathname)}>
      <div className="flex items-start gap-3">
        <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[rgba(139,92,246,0.15)] text-[var(--color-accent)]">
          <Download size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm">
            <span className="font-medium">{latest.tag}</span> is out — older
            agents lose remote control, typing, and frame fixes.
          </p>
          <ul className="mt-2.5 space-y-1">
            {outdated.map((d) => (
              <li key={d.id}
                className="flex items-center justify-between rounded-lg bg-[var(--color-surface-2)] px-3 py-1.5 text-xs">
                <span className="truncate font-medium">{d.name}</span>
                <span className="ml-2 shrink-0 text-[var(--color-text-faint)]">
                  v{d.agent_version}
                </span>
              </li>
            ))}
          </ul>
          {dl.note && (
            <p className="mt-2 whitespace-pre-line text-[11px] leading-relaxed text-[var(--color-text-dim)]">
              {dl.note}
            </p>
          )}
        </div>
      </div>
      <div className="mt-4 flex gap-2">
        <button className="btn btn-ghost flex-1"
          onClick={() => setDismissedPage(pathname)}>
          <X size={13} /> Later
        </button>
        <a className="btn btn-primary flex-1" href={dl.url}>
          <Download size={14} /> {dl.label}
        </a>
      </div>
    </Modal>
  );
}
