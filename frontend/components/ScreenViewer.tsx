"use client";

import { useEffect, useRef, useState } from "react";
import { MonitorPlay, Pause, Play } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { Dropdown, Modal, Spinner } from "@/components/ui";
import { formatBytes } from "@/lib/format";
import type { Device } from "@/types";

interface Frame {
  jpeg?: string; hash?: string; unchanged?: boolean;
  width?: number; height?: number; size?: number;
}

const SPEED_OPTS = [
  { value: "0.5", label: "0.5 fps" },
  { value: "1", label: "1 fps" },
  { value: "2", label: "2 fps" },
  { value: "4", label: "4 fps" },
];
const QUALITY_OPTS = [
  { value: "35", label: "Light (~35)" },
  { value: "50", label: "Standard (~50)" },
  { value: "70", label: "Sharp (~70)" },
];

/** Live screen view — polls one JPEG frame per tick. Each request carries
 * the previous frame's hash so an idle desktop returns ~200 bytes instead
 * of a whole image; the counter shows the real bandwidth cost as it runs. */
export function ScreenViewer({ device, token, onClose, sessionId, onSessionEnd }: {
  device: Device; token: string; onClose: () => void;
  /** colleague consent session — attached to every frame request */
  sessionId?: string;
  /** viewer closed while a consent session was active → end it server-side */
  onSessionEnd?: (sessionId: string) => void;
}) {
  const [frame, setFrame] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [fps, setFps] = useState("1");
  const [quality, setQuality] = useState("50");
  const [downloaded, setDownloaded] = useState(0);
  const hashRef = useRef("");
  const bytesRef = useRef(0);

  useEffect(() => {
    let dead = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const loop = async () => {
      const t0 = Date.now();
      try {
        const r = await apiFetch<Frame>(
          `/api/v1/devices/${device.id}/screenshot`
          + `?max_width=1280&quality=${quality}`
          + (sessionId ? `&session_id=${sessionId}` : "")
          + (hashRef.current ? `&prev_hash=${hashRef.current}` : ""),
          token);
        if (dead) return;
        if (r.hash) hashRef.current = r.hash;
        if (!r.unchanged && r.jpeg) {
          setFrame(`data:image/jpeg;base64,${r.jpeg}`);
          bytesRef.current += r.size ?? r.jpeg.length;
          setDownloaded(bytesRef.current);
        }
        setErr(null);
      } catch (e) {
        if (!dead)
          setErr(e instanceof Error ? e.message : "stream failed");
      }
      if (!dead)
        timer = setTimeout(
          loop,
          Math.max(200, 1000 / Number(fps) - (Date.now() - t0)));
    };
    if (!paused) void loop();
    return () => { dead = true; if (timer) clearTimeout(timer); };
  }, [device.id, token, fps, quality, paused, sessionId]);

  function close() {
    if (sessionId) onSessionEnd?.(sessionId);
    onClose();
  }

  return (
    <Modal title={`${device.name} — live screen`} onClose={close} wide>
      <div className="mb-3 flex items-center gap-2.5">
        <span className={`h-2 w-2 shrink-0 rounded-full ${
          paused ? "bg-[var(--color-warn)]"
          : err ? "bg-[var(--color-danger)]"
          : "bg-[var(--color-online)]"}`} />
        <span className="min-w-0 truncate text-xs text-[var(--color-text-dim)]">
          {paused ? "paused"
            : err ? "connection trouble — retrying"
            : `live · ${formatBytes(downloaded)} used`}
        </span>
        <div className="ml-auto flex shrink-0 items-center gap-2">
          <Dropdown className="w-28" value={fps} onChange={setFps}
            options={SPEED_OPTS} />
          <Dropdown className="w-36" value={quality} onChange={setQuality}
            options={QUALITY_OPTS} />
          <button
            className="btn btn-ghost !p-2"
            title={paused ? "Resume" : "Pause"}
            onClick={() => setPaused((p) => !p)}>
            {paused ? <Play size={14} /> : <Pause size={14} />}
          </button>
        </div>
      </div>
      <div className="relative flex min-h-[240px] items-center justify-center overflow-hidden rounded-xl border border-[var(--color-border)] bg-black">
        {frame ? (
          <img src={frame} alt={`${device.name} screen`}
            className="max-h-[70vh] w-full object-contain" />
        ) : (
          <div className="flex flex-col items-center gap-3 py-14 text-[var(--color-text-dim)]">
            {err ? (
              <>
                <MonitorPlay size={26} />
                <p className="max-w-xs text-center text-xs">{err}</p>
                <p className="text-[11px] text-[var(--color-text-faint)]">
                  agent v0.4.26+ is needed for screen viewing — still retrying
                </p>
              </>
            ) : (
              <><Spinner /><p className="text-xs">connecting to {device.name}…</p></>
            )}
          </div>
        )}
        {frame && err && (
          <div className="absolute inset-x-0 bottom-0 bg-[rgba(0,0,0,0.65)] px-3 py-1.5 text-[11px] text-[var(--color-warn)] backdrop-blur">
            {err} — showing the last frame
          </div>
        )}
      </div>
      <p className="mt-2.5 text-[11px] leading-relaxed text-[var(--color-text-faint)]">
        Viewing only — the other computer isn't controlled. Frames stop
        flowing when the screen doesn't change, so an idle desktop costs
        almost nothing. Close this window to end the stream.
        <span className="mt-1 block">
          Watching this very computer? The infinite mirror is normal — the
          capture includes this viewer itself. Minimize the tab to peek cleanly.
        </span>
      </p>
    </Modal>
  );
}
