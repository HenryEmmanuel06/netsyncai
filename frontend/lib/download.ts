"use client";

import { useEffect, useState } from "react";

/** Pick the right agent installer for the visitor's OS.
 *
 * The env URL always points at the Windows exe (GitHub "latest" link); the
 * macOS binary ships alongside it in the same release. Overridable with
 * NEXT_PUBLIC_AGENT_DOWNLOAD_URL_MAC if the asset name ever changes.
 */
const WIN_URL = process.env.NEXT_PUBLIC_AGENT_DOWNLOAD_URL ?? "";
const MAC_URL =
  process.env.NEXT_PUBLIC_AGENT_DOWNLOAD_URL_MAC ??
  WIN_URL.replace(/netsync-agent\.exe$/, "netsync-agent-macos");

const WIN_ASSET = "netsync-agent.exe";
// prefer the DMG — a disk image mounts a real filesystem, so the
// launcher keeps its exec bit even after messaging-app transport; the
// zip is the fallback for direct browser downloads
const MAC_ASSET_DMG = "NetSyncAI-macos.dmg";
const MAC_ASSET = "netsync-agent-macos";

export function isMac(): boolean {
  if (typeof navigator === "undefined") return false;
  // iPads masquerade as Macs; both get the macOS build either way
  const s = `${navigator.platform} ${navigator.userAgent}`;
  return /Mac|iPhone|iPad|iPod/i.test(s);
}

export function agentDownload(): { url: string; label: string } {
  if (isMac()) return { url: MAC_URL, label: "Download for macOS" };
  return { url: WIN_URL, label: "Download for Windows" };
}

function repoFrom(url: string): string | null {
  const m = url.match(/github\.com\/([^/]+\/[^/]+)\/releases\//);
  return m ? m[1] : null;
}

/** Resolved download URL for this visitor's OS.
 *
 * Probes the latest release's asset list first. If the OS binary isn't on
 * the release yet (e.g. a not-yet-built macOS asset), the button downloads
 * the source bundle of that release instead of landing on a 404 or a bare
 * release page — `python3 main.py` runs it, no build step needed.
 */
export function useAgentDownload(): { url: string; label: string; note?: string } {
  const fallback = agentDownload();
  const [resolved, setResolved] = useState<{ url: string; note?: string }>({
    url: fallback.url,
  });
  useEffect(() => {
    const repo = repoFrom(WIN_URL);
    if (!repo) return;
    const want = isMac() ? MAC_ASSET : WIN_ASSET;
    let alive = true;
    fetch(`https://api.github.com/repos/${repo}/releases/latest`)
      .then((r) => (r.ok ? r.json() : null))
      .then((rel) => {
        if (!alive || !rel) return;
        const assets: { name?: string; browser_download_url?: string }[] =
          rel.assets ?? [];
        const hit = isMac()
          ? assets.find((a) => a.name === MAC_ASSET_DMG)
            ?? assets.find((a) => a.name?.startsWith(MAC_ASSET))
          : assets.find((a) => a.name === want);
        if (hit?.browser_download_url) {
          const dmg = isMac() && hit.name === MAC_ASSET_DMG;
          setResolved({
            url: hit.browser_download_url,
            note: isMac()
              ? (dmg
                ? "Works on Intel and Apple Silicon Macs. Open the .dmg, drag " +
                  "NetSyncAI to your Desktop, then right-click → Open “NetSync " +
                  "Agent.command” (Gatekeeper asks once — the app isn't signed " +
                  "yet). First run unpacks its bundled Python and installs " +
                  "components — needs internet once."
                : "Works on Intel and Apple Silicon Macs. Unzip the download, then " +
                  "right-click → Open “NetSync Agent.command” (Gatekeeper asks " +
                  "once — the app isn't signed yet). If the launcher says " +
                  "'access privileges', the file lost its exec bit in transit — " +
                  "grab the .dmg instead or see README FIRST.txt.")
              : undefined,
          });
        } else if (isMac() && rel.tag_name) {
          setResolved({
            url: `https://github.com/${repo}/archive/refs/tags/${rel.tag_name}.zip`,
            note: "No packaged macOS app yet — this downloads the source. " +
                  "Unzip it, open Terminal inside the folder, then run:\n" +
                  "cd desktop_agent && pip install -r requirements.txt\n" +
                  "python3 main.py pair <your-code>   then   python3 main.py run",
          });
        } else {
          setResolved({ url: rel.html_url ?? fallback.url });
        }
      })
      .catch(() => {});
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return { url: resolved.url, label: fallback.label, note: resolved.note };
}

/** Latest GitHub release for the agent — { tag: "v0.4.36" } once probed,
 *  null while fetching or on failure. */
export function useLatestRelease(): { tag: string | null; url: string | null } {
  const [rel, setRel] = useState<{ tag: string | null; url: string | null }>({
    tag: null, url: null,
  });
  useEffect(() => {
    const repo = repoFrom(WIN_URL);
    if (!repo) return;
    let alive = true;
    fetch(`https://api.github.com/repos/${repo}/releases/latest`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (alive && d?.tag_name)
          setRel({ tag: d.tag_name, url: d.html_url ?? null });
      })
      .catch(() => {});
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return rel;
}

/** true when `current` (e.g. "0.4.32") sorts before `latest` — semver
 *  compare on dotted numerics, lenient about a leading "v". */
export function isVersionOutdated(
  current: string | null | undefined, latest: string | null | undefined,
): boolean {
  if (!current || !latest) return false;
  const parse = (v: string) =>
    v.replace(/^v/i, "").split(".").map((n) => parseInt(n, 10) || 0);
  const a = parse(current), b = parse(latest);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i] ?? 0, y = b[i] ?? 0;
    if (x !== y) return x < y;
  }
  return false;
}
