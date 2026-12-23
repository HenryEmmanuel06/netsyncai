"use client";

import { useEffect, useRef, useState } from "react";
import { Camera, ChevronDown, ChevronUp, Keyboard, MonitorOff, MonitorPlay, MousePointer2, Move, Pause, PictureInPicture2, Play, Square, X } from "lucide-react";
import { apiFetch, apiResponse } from "@/lib/api";
import { ConfirmDialog, Dropdown, Modal, Spinner } from "@/components/ui";
import type { Device } from "@/types";

interface MonitorInfo { index: number; primary: boolean; width: number; height: number }
interface Frame {
  jpeg?: string; hash?: string; unchanged?: boolean;
  width?: number; height?: number; size?: number;
  monitor?: number; monitors?: MonitorInfo[];
  /** remote PC has a blinking text caret → a field is focused → the
   *  phone keyboard is actually needed */
  caret?: boolean;
}

const SPEED_OPTS = [
  { value: "1", label: "1 fps" },
  { value: "2", label: "2 fps" },
  { value: "4", label: "4 fps" },
  { value: "6", label: "6 fps" },
  { value: "8", label: "8 fps" },
];
const QUALITY_OPTS = [
  { value: "35", label: "Light (~35)" },
  { value: "50", label: "Standard (~50)" },
  { value: "70", label: "Sharp (~70)" },
];
const RES_OPTS = [
  { value: "1280", label: "1280p" },
  { value: "1600", label: "1600p" },
  { value: "1920", label: "1920p" },
];
/** a normal arrow, tinted NetSync-purple, while controlling — so the
 *  pointer reads "NetSync is driving", not a foreign crosshair */
const CTRL_CURSOR = `url("data:image/svg+xml;utf8,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="26" viewBox="0 0 16 24"><path d="M0 0 L0 18 L4.5 14 L7.5 20 L9.7 18.8 L7.4 13 L13 13 Z" fill="#8b5cf6" stroke="#fff" stroke-width="1"/></svg>'
)}") 0 0, auto`;

/** the overlay stays full-screen, but the frame itself is sized by the
 *  viewer — 'fill' is what shipped before and felt too big */
const SIZE_OPTS: Record<string, { label: string; maxW: string; maxH: string }> = {
  comfortable: { label: "Comfortable", maxW: "66rem", maxH: "70vh" },
  large: { label: "Large", maxW: "92rem", maxH: "84vh" },
  fill: { label: "Fill", maxW: "100%", maxH: "100%" },
};

/** Live screen view — polls one JPEG frame per tick. Each request carries
 * the previous frame's hash so an idle desktop returns ~200 bytes instead
 * of a whole image.
 *
 * Closing the overlay only stops watching — the consent session stays
 * alive until it expires (60min), the owner revokes, or you press
 * "End session", so re-opening never re-asks for consent.
 */
export function ScreenViewer({ device, token, onClose, sessionId }: {
  device: Device; token: string; onClose: () => void;
  /** colleague consent session — attached to every frame request */
  sessionId?: string;
}) {
  const [frame, setFrame] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  /** the other side ended/revoked — terminal, show the farewell card */
  const [ended, setEnded] = useState(false);
  const [paused, setPaused] = useState(false);
  const [fps, setFps] = useState("4");
  const [quality, setQuality] = useState("50");
  const [resolution, setResolution] = useState("1600");
  const [size, setSize] = useState("large");
  /** extended displays — "all" stitches them; a number grabs just one */
  const [monitor, setMonitor] = useState("all");
  const [monitors, setMonitors] = useState<MonitorInfo[]>([]);
  const [confirmEnd, setConfirmEnd] = useState(false);
  /** remote control — 'none' never asked; own devices (no session) jump
   *  straight to granted */
  const [control, setControl] = useState<"none" | "pending" | "granted" | "denied">("none");
  const [controlling, setControlling] = useState(false);
  const [ctrlMsg, setCtrlMsg] = useState<string | null>(null);
  /** control pill self-minimizes after a few seconds — covering the
   *  remote taskbar made bottom-of-screen things unclickable */
  const [pillMin, setPillMin] = useState(false);
  useEffect(() => {
    if (!controlling) { setPillMin(false); return; }
    setPillMin(false);
    const t = setTimeout(() => setPillMin(true), 4000);
    return () => clearTimeout(t);
  }, [controlling]);
  /** last frame's pixel size — pointer coords map through it */
  const frameWH = useRef<{ w: number; h: number }>({ w: 0, h: 0 });
  /** visible viewport — shrinks when the phone keyboard opens so the
   *  overlay can squash above it instead of sliding underneath */
  const [vvp, setVvp] = useState<{ h: number; t: number } | null>(null);
  /** header collapse — on a phone the toolbar wraps to 3 rows and eats
   *  half the remote screen */
  const [hdrCollapsed, setHdrCollapsed] = useState(false);
  /** queued input events, flushed ~10x/s as one request */
  const evQueue = useRef<Record<string, unknown>[]>([]);
  /** live touch pointers — drives tap/drag/long-press/two-finger-scroll */
  const touchState = useRef<{
    down: Record<number, { x: number; y: number; t: number;
                           img: { x: number; y: number }; snap?: boolean;
                           moved?: boolean }>;
    longPress?: ReturnType<typeof setTimeout>;
    scrolling: boolean;
    lastMid?: { x: number; y: number };
    /** last clean tap's image coords + time — double-tap snapping */
    lastTap?: { img: { x: number; y: number }; t: number };
    prevVal: string;
  }>({ down: {}, scrolling: false, prevVal: "" });
  const kbRef = useRef<HTMLInputElement | null>(null);
  const frameElRef = useRef<HTMLImageElement | null>(null);
  /** manual keyboard override — normally the REMOTE caret flag decides
   *  whether taps summon the phone keyboard; this forces it on for
   *  fields the agent can't detect */
  const [kbOpen, setKbOpen] = useState(false);
  const kbOpenRef = useRef(false);
  kbOpenRef.current = kbOpen;
  /** last frame's remote-caret flag — auto keyboard driver */
  const caretRef = useRef(false);
  /** pan & zoom mode — finger gestures move the VIEW instead of the
   *  remote cursor, so you can zoom into a button and hit it reliably */
  const [navMode, setNavMode] = useState(false);
  const navModeRef = useRef(false);
  navModeRef.current = navMode;
  const [view, setView] = useState({ s: 1, x: 0, y: 0 });
  const viewRef = useRef(view);
  const navPts = useRef<Map<number, { x: number; y: number }>>(new Map());
  const pinchRef = useRef<{ d0: number; mx: number; my: number;
    s: number; x: number; y: number } | null>(null);
  const navTap = useRef<{ x: number; y: number; t: number;
    moved: boolean } | null>(null);
  /** nav mode: hold timer → remote right-click */
  const navHold = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** nav mode: last two-finger midpoint → remote scroll delta */
  const navMid = useRef<{ x: number; y: number } | null>(null);
  /** nav mode: latched two-finger intent — decided once clear, not by
   *  jitter. >8% distance change = pinch zoom; >14px midpoint drift
   *  with stable distance = remote scroll. */
  const navGesture = useRef<"pinch" | "scroll" | null>(null);
  /** docked mini-window (Chrome's document Picture-in-Picture) — keeps the
   *  screen visible while the viewer browses other tabs */
  const [docked, setDocked] = useState(false);
  /** client-side recording — the frames arriving anyway get drawn to a
   *  canvas; captureStream + MediaRecorder turns it into a .webm, so a
   *  recording costs literally zero extra bandwidth */
  const [recording, setRecording] = useState(false);
  const [recSec, setRecSec] = useState(0);
  const hashRef = useRef("");
  /** current frame's blob: URL — revoked when replaced or on unmount */
  const urlRef = useRef<string | null>(null);
  useEffect(() => () => {
    if (urlRef.current) URL.revokeObjectURL(urlRef.current);
  }, []);
  const recRef = useRef<{
    ctx: CanvasRenderingContext2D;
    canvas: HTMLCanvasElement;
    recorder: MediaRecorder;
    chunks: Blob[];
    tick?: ReturnType<typeof setInterval>;
  } | null>(null);
  const pipWinRef = useRef<Window | null>(null);
  const pipImgRef = useRef<HTMLImageElement | null>(null);
  const pipSupported = typeof window !== "undefined"
    && !!(window as { documentPictureInPicture?: unknown }).documentPictureInPicture;

  // Pipelined poll: each frame is a full browser → cloud → agent round
  // trip (often 300-700ms), so waiting for one before asking for the next
  // caps the rate at ~1-2 fps no matter the setting. Instead a ticker
  // fires every 1/fps and keeps up to MAX_INFLIGHT requests overlapping;
  // a sequence number drops any response that arrives after a newer one.
  useEffect(() => {
    if (paused || ended) return;
    let dead = false;
    let inflight = 0;
    let seq = 0;
    let shown = 0;
    const MAX_INFLIGHT = Number(fps) >= 2 ? 3 : 1;

    const fetchOne = async () => {
      const my = ++seq;
      inflight++;
      try {
        // format=bin: raw JPEG body + metadata header — ~25% fewer bytes
        // than base64-in-JSON and no decode work on the main thread
        const res = await apiResponse(
          `/api/v1/devices/${device.id}/screenshot`
          + `?format=bin&max_width=${resolution}&quality=${quality}`
          + (sessionId ? `&session_id=${sessionId}` : "")
          + (monitor !== "all" ? `&monitor=${monitor}` : "")
          + (hashRef.current ? `&prev_hash=${hashRef.current}` : ""),
          token);
        let r: Frame;
        let blob: Blob | null = null;
        const meta = res.headers.get("X-Frame-Meta");
        if (meta) {
          r = JSON.parse(meta);
          if (res.status !== 204) blob = await res.blob();
        } else {
          r = await res.json();      // backend not redeployed yet — JSON frame
        }
        if (dead || my < shown) return;   // stale — a newer frame already landed
        shown = my;
        if (r.hash) hashRef.current = r.hash;
        if (r.monitors) setMonitors(r.monitors);
        if (r.width && r.height) frameWH.current = { w: r.width, h: r.height };
        if (r.caret !== undefined && r.caret !== caretRef.current) {
          const was = caretRef.current;
          caretRef.current = r.caret;
          if (r.caret && !was) {
            // remote just focused a text field — summon the phone
            // keyboard. Android accepts this; iOS needs one more tap,
            // which tap-focus below covers naturally
            if (!navModeRef.current) kbRef.current?.focus();
          } else if (!r.caret && was && !kbOpenRef.current) {
            // remote left the field → drop the keyboard automatically
            kbRef.current?.blur();
          }
        }
        const src = blob ? URL.createObjectURL(blob)
          : !r.unchanged && r.jpeg ? `data:image/jpeg;base64,${r.jpeg}` : null;
        if (src) {
          // free the previous frame's blob once the new one has painted
          const prev = urlRef.current;
          urlRef.current = src.startsWith("blob:") ? src : null;
          if (prev) setTimeout(() => URL.revokeObjectURL(prev), 2000);
          setFrame(src);
          if (pipImgRef.current) pipImgRef.current.src = src;
          drawFrame(src);            // recording canvas follows the stream
        }
        setErr(null);
      } catch (e) {
        if (dead) return;
        const msg = e instanceof Error ? e.message : "stream failed";
        // a "not found"/no-session answer is terminal — the share is gone
        // (ended, revoked, expired or the device was removed), not a blip
        if (msg.includes("screen-share session") || msg.includes("not found"))
          setEnded(true);
        else
          setErr(msg);
      } finally {
        inflight--;
      }
    };

    void fetchOne();
    const tick = setInterval(() => {
      if (!dead && inflight < MAX_INFLIGHT) void fetchOne();
    }, Math.max(100, 1000 / Number(fps)));
    return () => { dead = true; clearInterval(tick); };
  }, [device.id, token, fps, quality, resolution, monitor,
      paused, sessionId, ended]);

  // switching displays → drop the hash so the first frame always comes
  // through even if the new monitor is momentarily identical
  useEffect(() => { hashRef.current = ""; setFrame(null); }, [monitor]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  /* ── local capture: snapshot + record (frames we already have) ─────── */

  function snap() {
    if (!frame) return;
    const a = document.createElement("a");
    a.href = frame;
    a.download = `${device.name}-screen-${new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19)}.jpg`;
    a.click();
  }

  function drawFrame(src: string) {
    const r = recRef.current;
    if (!r) return;
    const img = new Image();
    img.onload = () => r.ctx.drawImage(img, 0, 0);
    img.src = src;
  }

  function startRec() {
    if (!frame) return;
    const probe = new Image();
    probe.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = probe.naturalWidth;
      canvas.height = probe.naturalHeight;
      const ctx = canvas.getContext("2d")!;
      ctx.drawImage(probe, 0, 0);
      const stream = canvas.captureStream(15);
      const recorder = new MediaRecorder(stream, {
        mimeType: "video/webm;codecs=vp9",
        videoBitsPerSecond: 2_500_000,
      });
      const chunks: Blob[] = [];
      recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
      recorder.onstop = () => {
        const blob = new Blob(chunks, { type: "video/webm" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${device.name}-screen-${new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19)}.webm`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
      };
      recorder.start(400);
      recRef.current = { ctx, canvas, recorder, chunks };
      setRecording(true);
      setRecSec(0);
      recRef.current.tick = setInterval(() => setRecSec((s) => s + 1), 1000);
    };
    probe.src = frame;
  }

  function stopRec() {
    const r = recRef.current;
    recRef.current = null;
    setRecording(false);
    if (!r) return;
    if (r.tick) clearInterval(r.tick);
    if (r.recorder.state !== "inactive") r.recorder.stop();
    r.canvas.captureStream(0);   // drop the stream reference
  }

  /* ─────────────────────────────────────────────────────────────────── */

  /** just leave — the session keeps living; only "End session" kills it */
  function close() {
    stopRec();
    pipWinRef.current?.close();
    pipWinRef.current = null;
    pipImgRef.current = null;
    onClose();
  }

  async function dock() {
    const api = (window as {
      documentPictureInPicture?: { requestWindow(o?: object): Promise<Window> };
    }).documentPictureInPicture;
    if (!api) return;
    try {
      const w = await api.requestWindow({ width: 480, height: 310 });
      w.document.title = `${device.name} — NetSync live`;
      w.document.body.style.cssText =
        "margin:0;background:#000;height:100vh;display:flex;flex-direction:column";
      const label = w.document.createElement("div");
      label.style.cssText =
        "flex:0 0 auto;padding:4px 10px;font:11px system-ui;color:#9ca3af;" +
        "background:#111;border-bottom:1px solid #222;white-space:nowrap;" +
        "overflow:hidden;text-overflow:ellipsis";
      label.textContent = `${device.name} — live screen`;
      const img = w.document.createElement("img");
      img.style.cssText = "flex:1;min-height:0;width:100%;object-fit:contain";
      img.src = frame ?? "";
      w.document.body.appendChild(label);
      w.document.body.appendChild(img);
      pipWinRef.current = w;
      pipImgRef.current = img;
      setDocked(true);
      w.addEventListener("pagehide", () => {
        pipWinRef.current = null;
        pipImgRef.current = null;
        setDocked(false);
      });
    } catch { /* user cancelled or window exists */ }
  }

  /* ── remote control ─────────────────────────────────────────────────── */

  async function askControl() {
    if (!sessionId) {           // my own computer — no consent needed
      setControl("granted");
      setControlling(true);
      return;
    }
    try {
      const r = await apiFetch<{ session: { control: string } }>(
        `/api/v1/screen-sessions/${sessionId}/control-request`, token,
        { method: "POST" });
      const c = r.session.control as typeof control;
      setControl(c);
      setCtrlMsg(c === "granted" ? null
               : "Waiting — they can allow or decline on their dashboard…");
      if (c === "granted") setControlling(true);
    } catch (e) {
      setCtrlMsg(e instanceof Error ? e.message : "request failed");
    }
  }

  // owner answered? poll the session while the ask is pending — the SSE
  // event refresh is instant but this covers a missed event
  useEffect(() => {
    if (control !== "pending" || !sessionId) return;
    const t = setInterval(async () => {
      try {
        const r = await apiFetch<{ session: { control: string } }>(
          `/api/v1/screen-sessions/${sessionId}`, token);
        if (r.session.control === "granted") {
          setControl("granted");
          setControlling(true);
          setCtrlMsg(null);
        } else if (r.session.control === "denied") {
          setControl("denied");
          setCtrlMsg("They declined remote control — viewing only.");
        }
      } catch { /* transient — next tick retries */ }
    }, 3000);
    return () => clearInterval(t);
  }, [control, sessionId, token]);

  /** pointer position → capture-image pixels */
  function rel(e: React.PointerEvent | React.MouseEvent, el: HTMLElement) {
    const b = el.getBoundingClientRect();
    return {
      x: Math.min(Math.max((e.clientX - b.left) * frameWH.current.w / b.width, 0), frameWH.current.w),
      y: Math.min(Math.max((e.clientY - b.top) * frameWH.current.h / b.height, 0), frameWH.current.h),
    };
  }

  function pushEvent(ev: Record<string, unknown>) {
    // keep one pending move — a stale move is never worth sending
    if (ev.t === "move")
      evQueue.current = evQueue.current.filter((q) => q.t !== "move");
    evQueue.current.push(ev);
  }

  /** modifier flags on pointer/scroll events — Ctrl+wheel zoom,
   *  Shift+click select, Alt+drag, etc. */
  function mods(e: React.PointerEvent | React.MouseEvent | React.WheelEvent | KeyboardEvent) {
    const m: Record<string, boolean> = {};
    if (e.ctrlKey) m.ctrl = true;
    if (e.altKey) m.alt = true;
    if (e.shiftKey) m.shift = true;
    if (e.metaKey) m.meta = true;
    return m;
  }

  /* ── pan & zoom (nav mode) ─────────────────────────────────────────
   * 1 finger drag = pan view · 2 finger pinch = zoom · tap = remote click.
   * rel() maps through the transformed rect, so clicks stay accurate at
   * any zoom level. */
  function setV(s: number, x: number, y: number) {
    const v = { s: Math.min(4, Math.max(1, s)),
                x: s <= 1 ? 0 : Math.min(1200, Math.max(-1200, x)),
                y: s <= 1 ? 0 : Math.min(900, Math.max(-900, y)) };
    viewRef.current = v;
    setView(v);
  }

  /* Nav-mode gestures: one finger = pan · pinch = zoom · two fingers
   * moving TOGETHER = remote scroll · hold = remote right-click ·
   * tap = remote click. Pinch vs scroll disambiguates itself: a pinch
   * changes the finger distance, a scroll keeps it constant while the
   * midpoint drifts — so both fall out of the same math naturally. */
  function onNavDown(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    navPts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (navPts.current.size === 2) {
      const [a, b] = [...navPts.current.values()];
      pinchRef.current = {
        d0: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
        mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2,
        s: viewRef.current.s, x: viewRef.current.x, y: viewRef.current.y,
      };
      navTap.current = null;
      navMid.current = null;
      navGesture.current = null;
      if (navHold.current) { clearTimeout(navHold.current); navHold.current = null; }
    } else if (navPts.current.size === 1) {
      navTap.current = { x: e.clientX, y: e.clientY, t: Date.now(), moved: false };
      const img = relFn();
      navHold.current = setTimeout(() => {
        navHold.current = null;
        // hold still the whole 500ms → remote right-click here
        if (navPts.current.size === 1 && navTap.current && !navTap.current.moved) {
          pushEvent({ t: "click", button: "right", ...img });
          navTap.current = null;   // gesture consumed — no tap click after
          try { navigator.vibrate?.(12); } catch { /* no vibrate API */ }
        }
      }, 500);
    }
  }

  function onNavMove(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    const rec = navPts.current.get(e.pointerId);
    if (!rec) return;
    const dx = e.clientX - rec.x, dy = e.clientY - rec.y;
    rec.x = e.clientX; rec.y = e.clientY;

    if (pinchRef.current && navPts.current.size >= 2) {
      const p = pinchRef.current;
      const [a, b] = [...navPts.current.values()];
      const d = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      const mid = { x: mx, y: my };

      if (!navGesture.current) {
        // undecided — wait for unambiguous intent. Finger spacing
        // wobbles ±5% during any two-finger drag, so a tiny ratio
        // threshold would falsely latch "pinch" and pan the view.
        const zoomDelta = Math.abs(d / p.d0 - 1);
        const midMove = Math.hypot(mx - p.mx, my - p.my);
        if (zoomDelta > 0.08) navGesture.current = "pinch";
        else if (midMove > 14) navGesture.current = "scroll";
        else return;   // dead zone — nothing committed yet
        navMid.current = mid;
      }

      if (navGesture.current === "pinch") {
        setV(p.s * (d / p.d0),
             p.x + (mx - p.mx), p.y + (my - p.my));
      } else {
        // remote scroll — the view does NOT move
        if (navMid.current) {
          const sdy = (mid.y - navMid.current.y) * 2.5;
          const sdx = (mid.x - navMid.current.x) * 2.5;
          if (Math.abs(sdy) > 2 || Math.abs(sdx) > 2)
            pushEvent({ t: "scroll", dx: -sdx, dy: -sdy, ...relFn() });
        }
        navMid.current = mid;
      }
      return;
    }
    if (navPts.current.size === 1) {
      // single-finger pan
      const v = viewRef.current;
      setV(v.s, v.x + dx, v.y + dy);
      if (navTap.current &&
          Math.hypot(e.clientX - navTap.current.x, e.clientY - navTap.current.y) > 10)
        navTap.current.moved = true;
      // a deliberate move cancels the right-click hold
      if (navHold.current && navTap.current?.moved) {
        clearTimeout(navHold.current);
        navHold.current = null;
      }
    }
  }

  function onNavUp(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    navPts.current.delete(e.pointerId);
    if (navPts.current.size < 2) {
      pinchRef.current = null;
      navMid.current = null;
      navGesture.current = null;
    }
    const tap = navTap.current;
    if (tap && navPts.current.size === 0) navTap.current = null;
    if (navPts.current.size === 0 && navHold.current) {
      clearTimeout(navHold.current);
      navHold.current = null;
    }
    // a clean tap in nav mode = click the remote at that spot — that's
    // the whole point: zoom in, then hit the tiny button reliably
    if (tap && !tap.moved && Date.now() - tap.t < 500) {
      pushEvent({ t: "down", button: "left", ...relFn() });
      pushEvent({ t: "up", button: "left", ...relFn() });
    }
  }

  /* iOS Safari hijacks touch holds before pointer events win — its
   * default "lift the image" highlight + callout sheet fire ~500ms in,
   * obscuring the remote context menu and stealing the gesture.
   * preventDefault on a NON-PASSIVE touchstart is the only reliable
   * kill (React's synthetic listener is passive — silently ignored). */
  useEffect(() => {
    const el = frameElRef.current;
    if (!el || !controlling) return;
    const stop = (e: Event) => { e.preventDefault(); };
    el.addEventListener("touchstart", stop, { passive: false });
    el.addEventListener("contextmenu", stop);
    return () => {
      el.removeEventListener("touchstart", stop);
      el.removeEventListener("contextmenu", stop);
    };
  }, [controlling, !!frame]);

  /* touch gesture handling — tap=click, drag=drag, hold=right-click,
   * two-finger swipe=scroll */
  function onPointerDownTouch(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    const st = touchState.current;
    const rec: { x: number; y: number; t: number;
                 img: { x: number; y: number }; snap?: boolean;
                 moved?: boolean } =
      { x: e.clientX, y: e.clientY, t: Date.now(), img: relFn() };
    // double-tap → snap to the first tap's exact image coords. Windows
    // only treats two clicks as a double-click when they land within
    // ~4px — after frame scaling, finger drift always exceeds that,
    // so without snapping it registers as two separate clicks and
    // double-tap word-select never fires
    if (st.lastTap && Date.now() - st.lastTap.t < 450) {
      rec.img = st.lastTap.img;
      rec.snap = true;
      st.lastTap = undefined;
    }
    st.down[e.pointerId] = rec;
    const ids = Object.keys(st.down).map(Number);
    if (ids.length === 1) {
      // potential long-press → right click; tap → down/up pair below
      pushEvent({ t: "down", button: "left", ...rec.img });
      st.longPress = setTimeout(() => {
        if (!st.scrolling && st.down[e.pointerId] && !rec.moved) {
          // left held the whole hold → release it, then the right click
          pushEvent({ t: "up", button: "left", ...rec.img });
          pushEvent({ t: "click", button: "right", ...rec.img });
          delete st.down[e.pointerId];
          // tactile "it worked" — otherwise the hold feels dead
          try { navigator.vibrate?.(12); } catch { /* no vibrate API */ }
        }
      }, 500);
    } else if (ids.length >= 2) {
      // second finger → cancel the left-drag, switch to scroll
      if (st.longPress) clearTimeout(st.longPress);
      if (!st.scrolling) {
        pushEvent({ t: "up", button: "left", ...rec.img });
        st.scrolling = true;
      }
      st.lastMid = undefined;
    }
  }

  function onPointerMoveTouch(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    const st = touchState.current;
    const rec = st.down[e.pointerId];
    if (!rec) return;
    const moved = Math.hypot(e.clientX - rec.x, e.clientY - rec.y);
    // tremor tolerance for the hold — a thumb resting on glass jitters
    // ±10px easily; only a deliberate move kills the right-click timer
    if (moved > 16 && st.longPress) {
      clearTimeout(st.longPress);
      st.longPress = undefined;
    }
    if (st.scrolling) {
      const pts = Object.values(st.down);
      const mid = { x: (pts[0].x + (pts[1]?.x ?? pts[0].x)) / 2,
                    y: (pts[0].y + (pts[1]?.y ?? pts[0].y)) / 2 };
      rec.x = e.clientX; rec.y = e.clientY;
      if (st.lastMid) {
        const dy = (mid.y - st.lastMid.y) * 2.5;   // screen px → wheel detents
        const dx = (mid.x - st.lastMid.x) * 2.5;
        if (Math.abs(dy) > 2 || Math.abs(dx) > 2)
          pushEvent({ t: "scroll", dx: -dx, dy: -dy, ...relFn() });
      }
      st.lastMid = mid;
      return;
    }
    rec.x = e.clientX; rec.y = e.clientY;
    if (moved > 2) { rec.moved = true; pushEvent({ t: "move", ...relFn() }); }
  }

  function onPointerUpTouch(e: React.PointerEvent, relFn: () => { x: number; y: number }) {
    const st = touchState.current;
    const rec = st.down[e.pointerId];
    delete st.down[e.pointerId];
    if (st.longPress) { clearTimeout(st.longPress); st.longPress = undefined; }
    if (st.scrolling) {
      if (!Object.keys(st.down).length) { st.scrolling = false; st.lastMid = undefined; }
      return;
    }
    if (!rec) return;
    // a snapped double-tap releases at the snapped spot too — same pixel
    // or the remote OS won't pair the clicks
    pushEvent({ t: "up", button: "left",
                ...(rec.snap ? rec.img : relFn()) });
    // remember clean taps — a second tap nearby in ~450ms is a double-tap
    if (!rec.moved && Date.now() - rec.t < 400)
      st.lastTap = { img: rec.img, t: Date.now() };
    // re-assert focus — taps inside a caret-active field keep the phone
    // keyboard alive; when the remote blurs, the caret flag flip blurs
    // this input instead and the keyboard hides itself
    if (e.pointerType === "touch" && (kbOpenRef.current || caretRef.current))
      kbRef.current?.focus();
  }

  /* hidden-input keyboard for phones: the field captures IME chars and
   * Backspace, we forward each as a remote key event */
  function onKbInput(e: React.ChangeEvent<HTMLInputElement>) {
    const st = touchState.current;
    const v = e.target.value;
    const tap = (key: string) => {
      pushEvent({ t: "keydown", key });
      pushEvent({ t: "keyup", key });
    };
    if (v.length > st.prevVal.length) {
      for (const ch of v.slice(st.prevVal.length)) tap(ch);
    } else {
      const n = st.prevVal.length - v.length;
      for (let i = 0; i < n; i++) tap("Backspace");
    }
    st.prevVal = v;
  }

  // a plain function, NOT a ref — a ref would freeze the first-render
  // monitor/session values and send input to the wrong display
  async function flush() {
    if (!evQueue.current.length) return;
    const events = evQueue.current.splice(0);
    try {
      await apiFetch(`/api/v1/devices/${device.id}/screen-input`, token, {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId, events,
          monitor: monitor === "all" ? null : Number(monitor),
          frame_width: frameWH.current.w,
          frame_height: frameWH.current.h,
        }),
      });
      setCtrlMsg(null);
    } catch (e) {
      const msg = e instanceof Error ? e.message : "input failed";
      if (msg.includes("screen-control session") || msg.includes("not found")) {
        setControlling(false);
        setControl("denied");
        setCtrlMsg("Remote control is no longer allowed — viewing only.");
      } else {
        // surface real errors (offline, unknown op on an old agent, 5xx)
        // instead of clicks vanishing into silence
        setCtrlMsg(msg.includes("unknown tool")
          ? "The other computer needs a newer NetSync agent for remote control"
          : msg);
      }
    }
  }

  const wasControlling = useRef(false);

  // track the visible viewport — the phone keyboard shrinks it, and the
  // overlay follows so the remote screen stays fully visible
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const upd = () => setVvp({ h: vv.height, t: vv.offsetTop });
    upd();
    vv.addEventListener("resize", upd);
    vv.addEventListener("scroll", upd);
    return () => {
      vv.removeEventListener("resize", upd);
      vv.removeEventListener("scroll", upd);
    };
  }, []);

  useEffect(() => {
    if (!controlling) {
      // anything held on the remote side must come back up — a stuck
      // Shift/Ctrl/Alt would break the next session (and the owner's PC)
      if (wasControlling.current) {
        wasControlling.current = false;
        evQueue.current.push({ t: "release_all" });
        void flush();
      }
      return;
    }
    wasControlling.current = true;
    const t = setInterval(() => void flush(), 90);
    // real keydown/keyup so held keys (Shift-drag, Ctrl held while you
    // click several files) behave like a physical keyboard — the agent
    // keeps them down until the matching keyup
    const heldKeys = new Set<string>();
    const onDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") return;       // Esc still leaves the viewer
      e.preventDefault();
      e.stopPropagation();
      if (e.repeat && heldKeys.has(e.key)) return;   // OS auto-repeat — don't re-send
      heldKeys.add(e.key);
      pushEvent({ t: "keydown", key: e.key, ...mods(e) });
    };
    const onUp = (e: KeyboardEvent) => {
      if (e.key === "Escape") return;
      e.preventDefault();
      heldKeys.delete(e.key);
      pushEvent({ t: "keyup", key: e.key });
    };
    // beforeunload: a stray Ctrl+W would close the tab mid-control —
    // leave keys physically held on the remote PC
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = true;
    };
    window.addEventListener("keydown", onDown, true);
    window.addEventListener("keyup", onUp, true);
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      clearInterval(t);
      window.removeEventListener("keydown", onDown, true);
      window.removeEventListener("keyup", onUp, true);
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlling, device.id, token, monitor, sessionId]);

  /* ─────────────────────────────────────────────────────────────────── */

  async function endSession() {
    setConfirmEnd(false);
    if (!sessionId) return close();
    try {
      await apiFetch(`/api/v1/screen-sessions/${sessionId}`, token, {
        method: "DELETE" });
    } catch { /* already finished */ }
    close();
  }

  // full-viewport overlay — a remote desktop deserves the whole screen;
  // when the phone keyboard is up the viewport shrinks and we squash
  // with it so the frame stays visible above the keys
  return (
    <div className="fixed inset-x-0 top-0 z-50 flex flex-col bg-black"
      style={vvp ? { height: vvp.h, transform: `translateY(${vvp.t}px)` } : undefined}>
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 sm:px-4">
        <MonitorPlay size={16} className="shrink-0 text-[var(--color-accent)]" />
        <span className="min-w-0 flex-1 truncate text-sm font-semibold">
          {device.name}
          <span className="ml-1.5 font-normal text-[var(--color-text-faint)]">live screen</span>
        </span>
        {hdrCollapsed && (
          <>
            <span className={`h-2 w-2 shrink-0 rounded-full ${
              ended ? "bg-[var(--color-text-faint)]"
              : paused ? "bg-[var(--color-warn)]"
              : err ? "bg-[var(--color-danger)]"
              : "bg-[var(--color-online)]"}`} />
            <button className="icon-btn" title="Leave view" onClick={close}>
              <X size={16} />
            </button>
          </>
        )}
        <button className="icon-btn shrink-0"
          title={hdrCollapsed ? "Show controls" : "Hide controls — more screen"}
          onClick={() => {
            setHdrCollapsed((c) => !c);
            // refocus synchronously — inside the gesture, so iOS accepts
            // it; a setTimeout here loses the gesture context and the
            // keyboard stays dead (that's what broke before)
            if (kbOpenRef.current) kbRef.current?.focus();
          }}>
          {hdrCollapsed ? <ChevronDown size={15} /> : <ChevronUp size={15} />}
        </button>
        {!hdrCollapsed && (
        <div className="ml-auto flex w-full flex-wrap items-center justify-end gap-1.5 pt-1 sm:w-auto sm:flex-nowrap sm:gap-2 sm:pt-0">
          <span className={`h-2 w-2 shrink-0 rounded-full ${
            ended ? "bg-[var(--color-text-faint)]"
            : paused ? "bg-[var(--color-warn)]"
            : err ? "bg-[var(--color-danger)]"
            : "bg-[var(--color-online)]"}`} />
          {!ended && (
            <>
              <Dropdown className="w-24 sm:w-28" value={fps} onChange={setFps}
                options={SPEED_OPTS} />
              <Dropdown className="w-28 sm:w-36" value={quality} onChange={setQuality}
                options={QUALITY_OPTS} />
              <Dropdown className="w-24 sm:w-28" value={resolution}
                onChange={setResolution} options={RES_OPTS} />
              <Dropdown className="w-28 sm:w-36" value={size}
                onChange={setSize}
                options={Object.entries(SIZE_OPTS).map(([v, o]) =>
                  ({ value: v, label: o.label }))} />
              {monitors.length > 1 && (
                <Dropdown className="w-28 sm:w-32" value={monitor}
                  onChange={setMonitor}
                  options={[
                    { value: "all", label: "All displays" },
                    ...monitors.map((m) => ({
                      value: String(m.index),
                      label: `Display ${m.index + 1}${m.primary ? " ★" : ""}`,
                    })),
                  ]} />
              )}
              {control === "granted" ? (
                <button
                  className={`icon-btn ${controlling ? "!border-[rgba(139,92,246,0.6)] !bg-[rgba(139,92,246,0.18)] text-[var(--color-accent)]" : ""}`}
                  title={controlling ? "Stop controlling — keys & clicks go to your PC again"
                        : "Control this computer"}
                  onClick={() => setControlling((c) => !c)}>
                  <MousePointer2 size={15} />
                </button>
              ) : (
                <button className="icon-btn"
                  disabled={control === "pending"}
                  title={control === "pending" ? "Waiting for their answer…"
                        : control === "denied" ? "Ask for control again"
                        : sessionId ? "Ask for remote control — they approve it"
                        : "Control this computer"}
                  onClick={askControl}>
                  <MousePointer2 size={15}
                    className={control === "pending" ? "animate-pulse opacity-60" : ""} />
                </button>
              )}
              <button className="icon-btn"
                title={navMode ? "Back to remote input"
                      : "Pan & zoom — pinch to zoom, drag to pan, tap still clicks"}
                onClick={() => setNavMode((n) => !n)}>
                <Move size={15}
                  className={navMode ? "text-[var(--color-accent)]" : ""} />
              </button>
              {view.s > 1 && (
                <button className="rounded-lg px-2 py-1 text-[11px] font-medium text-[var(--color-accent)] hover:bg-[var(--color-surface-2)]"
                  title="Reset zoom" onClick={() => setV(1, 0, 0)}>
                  {Math.round(view.s * 100)}%
                </button>
              )}
              {controlling && (
                <button className="icon-btn"
                  title={kbOpen ? "Keyboard on — taps always type"
                        : "Keyboard auto — appears when a text field is focused remotely"}
                  onClick={() => {
                    if (kbOpen) { kbRef.current?.blur(); setKbOpen(false); }
                    else { kbRef.current?.focus(); setKbOpen(true); }
                  }}>
                  <Keyboard size={15}
                    className={kbOpen ? "text-[var(--color-accent)]" : ""} />
                </button>
              )}
              <button className="icon-btn" title={paused ? "Resume" : "Pause"}
                onClick={() => setPaused((p) => !p)}>
                {paused ? <Play size={15} /> : <Pause size={15} />}
              </button>
              {pipSupported && (
                <button className="icon-btn"
                  title={docked ? "Docked — stays on top of other tabs"
                        : "Dock — pop the screen into a floating window"}
                  onClick={dock}>
                  <PictureInPicture2 size={15}
                    className={docked ? "text-[var(--color-accent)]" : ""} />
                </button>
              )}
              <button className="icon-btn" disabled={!frame}
                title="Save a screenshot of this frame"
                onClick={snap}>
                <Camera size={15} />
              </button>
              <button
                className={`icon-btn ${recording ? "!border-[rgba(248,113,113,0.6)] !bg-[rgba(248,113,113,0.15)]" : ""}`}
                disabled={!frame}
                title={recording ? "Stop recording — saves a .webm"
                        : "Record this screen to a .webm (local — no extra bandwidth)"}
                onClick={() => (recording ? stopRec() : startRec())}>
                {recording ? (
                  <span className="flex items-center gap-1.5">
                    <Square size={11} className="fill-[var(--color-danger)] text-[var(--color-danger)]" />
                    <span className="text-[11px] tabular-nums text-[var(--color-danger)]">
                      {Math.floor(recSec / 60)}:{String(recSec % 60).padStart(2, "0")}
                    </span>
                  </span>
                ) : (
                  <span className="h-2.5 w-2.5 rounded-full bg-[var(--color-danger)]" />
                )}
              </button>
            </>
          )}
          {sessionId && !ended && (
            <button
              className="icon-btn !text-[var(--color-danger)]"
              title="End session — stops the share for both of you"
              onClick={() => setConfirmEnd(true)}>
              <MonitorOff size={15} />
            </button>
          )}
          <button className="icon-btn" title="Leave view (Esc)" onClick={close}>
            <X size={16} />
          </button>
        </div>
        )}
      </div>

      <div className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-black">
        {ended ? (
          <div className="fade-up flex max-w-sm flex-col items-center gap-4 px-6 text-center">
            <MonitorOff size={34} className="text-[var(--color-text-dim)]" />
            <div>
              <p className="text-sm font-medium text-[var(--color-text)]">
                The session ended
              </p>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--color-text-dim)]">
                {device.name} stopped sharing (or the consent window expired).
                Ask again whenever you need another look.
              </p>
            </div>
            <button className="btn btn-primary" onClick={close}>Close</button>
          </div>
        ) : frame ? (
          <div className="flex h-full w-full items-center justify-center">
            <div
              className="flex items-center justify-center"
              style={{
                maxWidth: SIZE_OPTS[size].maxW,
                maxHeight: SIZE_OPTS[size].maxH,
                width: "100%", height: "100%",
              }}>
              <img src={frame} alt={`${device.name} screen`}
                ref={frameElRef}
                style={{
                  cursor: controlling ? CTRL_CURSOR : undefined,
                  transform: `scale(${view.s}) translate(${view.x}px, ${view.y}px)`,
                  transformOrigin: "center",
                  // iOS Safari pops its own callout sheet on hold — it
                  // cancels our pointer and steals the right-click
                  WebkitTouchCallout: "none",
                  WebkitUserSelect: "none",
                  WebkitTapHighlightColor: "transparent",
                } as React.CSSProperties}
                className="max-h-full max-w-full touch-none select-none object-contain"
                draggable={false}
                onContextMenu={(e) => e.preventDefault()}
                onPointerMove={(e) => {
                  if (!controlling && !navMode) return;
                  if (navModeRef.current) {
                    onNavMove(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  if (!controlling) return;
                  if (e.pointerType === "touch") {
                    onPointerMoveTouch(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  pushEvent({ t: "move", ...mods(e), ...rel(e, e.currentTarget) });
                }}
                onPointerDown={(e) => {
                  if (!controlling && !navMode) return;
                  e.currentTarget.setPointerCapture(e.pointerId);
                  if (navModeRef.current) {
                    e.preventDefault();
                    onNavDown(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  if (!controlling) return;
                  if (e.pointerType === "touch") {
                    // preventDefault keeps the browser from moving focus
                    // to the img — that's what collapsed the keyboard —
                    // and focus() must run *inside* the gesture (iOS)
                    e.preventDefault();
                    // focus inside the gesture — summon the keyboard
                    // when the remote has a caret in a field already,
                    // or the user forced keyboard mode on
                    if (kbOpenRef.current || caretRef.current)
                      kbRef.current?.focus();
                    onPointerDownTouch(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  pushEvent({
                    t: "down",
                    button: e.button === 2 ? "right" : e.button === 1 ? "middle" : "left",
                    ...mods(e), ...rel(e, e.currentTarget),
                  });
                }}
                onPointerUp={(e) => {
                  if (!controlling && !navMode) return;
                  if (navModeRef.current) {
                    onNavUp(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  if (!controlling) return;
                  if (e.pointerType === "touch") {
                    onPointerUpTouch(e, () => rel(e, e.currentTarget));
                    return;
                  }
                  // real up, not a synthetic click — the remote app sees
                  // the same press duration the user performed, so
                  // click-and-hold / marquee-select works
                  pushEvent({ t: "up",
                              button: e.button === 2 ? "right" : e.button === 1 ? "middle" : "left",
                              ...mods(e), ...rel(e, e.currentTarget) });
                }}
                /* no onDoubleClick needed — the down/up pairs above let
                 * the remote OS detect the double-click itself */
                onPointerCancel={(e) => {
                  // the browser stole the gesture (scroll, callout,
                  // system sheet) — release whatever was remotely held
                  // or the remote mouse stays pinned down forever
                  const st = touchState.current;
                  if (st.longPress) { clearTimeout(st.longPress); st.longPress = undefined; }
                  if (st.down[e.pointerId] && !st.scrolling)
                    pushEvent({ t: "up", button: "left",
                                ...st.down[e.pointerId].img });
                  delete st.down[e.pointerId];
                  if (!Object.keys(st.down).length) {
                    st.scrolling = false;
                    st.lastMid = undefined;
                  }
                }}
                onWheel={(e) => {
                  if (!controlling) return;
                  pushEvent({ t: "scroll", dx: e.deltaX, dy: e.deltaY,
                              ...mods(e), ...rel(e, e.currentTarget) });
                }} />
            </div>
            {/* floating keyboard toggle — stays reachable while the
             *  header is collapsed so you never re-open it to type */}
            {controlling && hdrCollapsed && (
              <button
                className="absolute right-3 top-3 z-10 flex h-10 w-10 items-center justify-center rounded-full border border-[var(--color-border)] bg-[rgba(20,14,40,0.85)] text-[var(--color-text)] shadow-lg backdrop-blur"
                title={kbOpen ? "Keyboard on — taps always type"
                      : "Keyboard auto — appears on text fields"}
                onClick={() => {
                  if (kbOpen) { kbRef.current?.blur(); setKbOpen(false); }
                  else { kbRef.current?.focus(); setKbOpen(true); }
                }}>
                <Keyboard size={16}
                  className={kbOpen ? "text-[var(--color-accent)]" : ""} />
              </button>
            )}
            {/* control pill — shows for a few seconds, then shrinks to a
             *  thin edge strip so it never covers the remote taskbar;
             *  tapping the strip brings the label back */}
            {controlling && (
              <button
                className={`absolute bottom-0 left-1/2 -translate-x-1/2 transition-all duration-500 ${
                  pillMin
                    ? "h-1.5 w-24 rounded-t-full bg-[rgba(139,92,246,0.7)]"
                    : "mb-3 rounded-full border border-[rgba(139,92,246,0.5)] bg-[rgba(20,14,40,0.85)] px-3.5 py-1.5 text-[11px] text-[var(--color-accent)] shadow-lg backdrop-blur"
                }`}
                title={pillMin ? "Controlling — tap to show" : undefined}
                onClick={() => setPillMin(false)}>
                {!pillMin && (
                  <span className="flex items-center gap-1.5">
                    <Keyboard size={11} /> You are controlling {device.name}
                    — Esc to stop
                  </span>
                )}
              </button>
            )}
            {controlling && (
              /* invisible — its only job is to hold focus so the phone's
               * soft keyboard has somewhere to type; desktop typing is
               * captured by the window keydown handler */
              <input
                ref={kbRef}
                defaultValue=""
                onChange={onKbInput}
                /* the OS can drop focus anytime — the phone's own back
                 * button, tapping the taskbar, a keyboard gesture. When
                 * it does, the keyboard is down regardless of our flag,
                 * so the toggle must read off or the UI lies */
                onBlur={() => { if (kbOpen) setKbOpen(false); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    pushEvent({ t: "keydown", key: "Enter" });
                    pushEvent({ t: "keyup", key: "Enter" });
                    e.preventDefault();
                  }
                }}
                autoComplete="off" autoCorrect="off" autoCapitalize="off"
                spellCheck={false}
                aria-label="remote keyboard"
                /* fixed to the VIEWPORT, not the frame — a moving input
                 * (header collapse, keyboard squash) makes the OS drop
                 * it and the keyboard dies */
                className="fixed bottom-0 left-1/2 h-px w-px -translate-x-1/2 border-0 bg-transparent text-transparent opacity-[0.02] outline-none caret-transparent" />
            )}
            {ctrlMsg && (
              <div className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 rounded-full bg-[rgba(17,17,19,0.9)] px-3.5 py-1.5 text-[11px] text-[var(--color-text-dim)] shadow-lg backdrop-blur">
                {ctrlMsg}
              </div>
            )}
          </div>
        ) : (
          <div className="flex flex-col items-center gap-3 px-6 text-[var(--color-text-dim)]">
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
        {frame && err && !ended && (
          <div className="absolute inset-x-0 bottom-0 bg-[rgba(0,0,0,0.65)] px-3 py-1.5 text-center text-[11px] text-[var(--color-warn)] backdrop-blur">
            {err} — showing the last frame
          </div>
        )}
      </div>

      <div className="border-t border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 sm:px-4">
        <p className="truncate text-[11px] text-[var(--color-text-faint)]">
          {controlling
            ? "tap = click · hold = right-click · two fingers = scroll"
            : "view only · nothing is controlled"}
          {!controlling && (
            <span className="hidden sm:inline">
              {" "}· idle frames are skipped so a still screen costs almost nothing
              {" "}· closing just leaves; End session stops the share
            </span>
          )}
        </p>
      </div>

      {confirmEnd && (
        <ConfirmDialog
          title={`End screen share with ${device.name}?`}
          body="Both sides stop seeing this session — a new look needs their consent again."
          confirmLabel="End session" danger
          onConfirm={endSession}
          onCancel={() => setConfirmEnd(false)} />
      )}
    </div>
  );
}


/** "waiting for consent" dialog — polls the session until the other side
 * answers, then hands control back to the caller. Shared by the Files
 * page (Ask for screen) and the Devices page (ask by email). */
export function WatchWaiter({ req, token, onActive, onDone }: {
  req: { sessionId: string; deviceId: string; name: string;
         status: string; error?: string };
  token: string;
  onActive: (req: { sessionId: string; deviceId: string; name: string }) => void;
  onDone: () => void;
}) {
  const [status, setStatus] = useState(req.status);

  useEffect(() => {
    if (req.status !== "pending" || !req.sessionId) return;
    let dead = false;
    const poll = async () => {
      try {
        const r = await apiFetch<{ session: { status: string } }>(
          `/api/v1/screen-sessions/${req.sessionId}`, token);
        if (dead) return;
        if (r.session.status === "active") {
          onActive(req);
        } else if (r.session.status !== "pending") {
          setStatus(r.session.status);
        }
      } catch { /* keep polling */ }
    };
    const t = setInterval(poll, 2500);
    poll();
    return () => { dead = true; clearInterval(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [req.sessionId, req.status, token]);

  const show = status === "pending" ? "waiting"
    : status === "denied" ? "denied" : status === "expired" ? "expired"
    : "error";

  // closing the wait cancels the pending request — otherwise the other
  // side could still allow it and the clicker has no way back in
  function dismiss() {
    if (status === "pending" && req.sessionId) {
      apiFetch(`/api/v1/screen-sessions/${req.sessionId}`, token,
               { method: "DELETE" }).catch(() => {});
    }
    onDone();
  }

  return (
    <Modal title="Ask for screen" onClose={dismiss}>
      <div className="py-5 text-center">
        {show === "waiting" && (
          <>
            <Spinner />
            <p className="mt-4 text-sm">Request sent to {req.name}</p>
            <p className="mt-1.5 text-xs leading-relaxed text-[var(--color-text-dim)]">
              They can allow or deny from their dashboard or system tray.
              This expires in 5 minutes.
            </p>
          </>
        )}
        {show === "denied" && (
          <>
            <X size={26} className="mx-auto text-[var(--color-danger)]" />
            <p className="mt-3 text-sm font-medium">{req.name} declined</p>
            <p className="mt-1.5 text-xs text-[var(--color-text-dim)]">
              Ask them in person, or try again later.
            </p>
            <button className="btn btn-primary mt-4" onClick={dismiss}>OK</button>
          </>
        )}
        {(show === "expired" || show === "error") && (
          <>
            <MonitorPlay size={26} className="mx-auto text-[var(--color-text-dim)]" />
            <p className="mt-3 text-sm font-medium">
              {req.error || "The request expired — try asking again"}
            </p>
            <button className="btn btn-primary mt-4" onClick={dismiss}>OK</button>
          </>
        )}
      </div>
    </Modal>
  );
}
