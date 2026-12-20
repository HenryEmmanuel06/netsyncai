"use client";

import { apiFetch, API_URL } from "@/lib/api";

export interface WebSend {
  id: string;
  from_user: string;
  to_user: string;
  to_device_id: string | null;
  name: string;
  size: number;
  status: "waiting" | "delivered" | "expired";
  created_at: string;
  delivered_at: string | null;
  from_email: string | null;
  to_email: string | null;
}

export interface WebContact {
  user_id: string;
  email: string | null;
  devices: { id: string; name: string; platform: string }[];
}

const DEVICE_ID_KEY = "netsync:webdevice:id";

/** One device per FORM FACTOR, not per browser — every desktop browser
 *  on a user's machines shares "web:desktop", every phone "web:mobile",
 *  every tablet "web:tablet". A send to "their iPhone" reaches any of
 *  their phones; we don't mint a device row per tab/browser they open. */
export function webFormFactor(): "mobile" | "tablet" | "desktop" {
  const ua = navigator.userAgent;
  // iPadOS masquerades as Macintosh but advertises multi-touch
  if (/iPad/i.test(ua)
      || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1)
      || (/Android/i.test(ua) && !/Mobile/i.test(ua))) return "tablet";
  if (/iPhone|Android|Mobile/i.test(ua)) return "mobile";
  return "desktop";
}

export function webClientId(): string {
  return `web:${webFormFactor()}`;
}

export function webDeviceName(): string {
  const ua = navigator.userAgent;
  const ff = webFormFactor();
  if (ff === "tablet") return /iPad|Macintosh/i.test(ua) ? "iPad · Browser" : "Android · Tablet";
  if (ff === "mobile") return /iPhone/i.test(ua) ? "iPhone · Browser" : "Android · Phone";
  const os = /Windows/i.test(ua) ? "Windows" : /Mac/i.test(ua) ? "Mac" : "Linux";
  return `${os} · Browser`;
}

/** The server-assigned device id for THIS browser class — set after
 *  registration, used to filter device-scoped sends. */
export function webDeviceId(): string | null {
  return localStorage.getItem(DEVICE_ID_KEY);
}

/** Announce this browser as a platform='web' device — a named target
 *  for staged sends. Returns the device row; silent failure = null. */
export async function registerWebDevice(token: string) {
  try {
    const r = await apiFetch<{ device: { id: string; name: string } }>(
      "/api/v1/devices/web", token, {
        method: "POST",
        body: JSON.stringify({
          client_id: webClientId(),
          name: webDeviceName(),
          platform: "web",
        }),
      });
    localStorage.setItem(DEVICE_ID_KEY, r.device.id);
    return r.device;
  } catch {
    return null;
  }
}

/** Upload a browser-selected file and stage it for a recipient. */
export async function webShareSend(
  token: string, file: File,
  target: { to_device_id?: string; to_user_id?: string },
): Promise<{ send: WebSend }> {
  const fd = new FormData();
  fd.append("file", file);
  const q = new URLSearchParams();
  if (target.to_device_id) q.set("to_device_id", target.to_device_id);
  if (target.to_user_id) q.set("to_user_id", target.to_user_id);
  const res = await fetch(`${API_URL}/api/v1/webshare?${q}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: fd,
  });
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    throw new Error(d?.error?.message || `send failed (${res.status})`);
  }
  return res.json();
}

/** Pull a file off a device through the relay → staged send. */
export async function webSharePull(
  token: string, fromDeviceId: string, path: string,
  target: { to_device_id?: string; to_user_id?: string },
): Promise<{ send: WebSend }> {
  return apiFetch("/api/v1/webshare/pull", token, {
    method: "POST",
    body: JSON.stringify({
      from_device_id: fromDeviceId, path, ...target,
    }),
  });
}

/** Download a staged send (recipient or sender). */
export async function webShareDownload(
  token: string, send: WebSend,
): Promise<Blob> {
  const dev = webDeviceId();
  const q = dev ? `?device_id=${dev}` : "";
  const res = await fetch(`${API_URL}/api/v1/webshare/${send.id}/download${q}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    throw new Error(d?.error?.message || `download failed (${res.status})`);
  }
  return res.blob();
}
