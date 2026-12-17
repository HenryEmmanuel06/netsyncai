/* NetSync AI service worker — app-shell caching only.
   API calls and agent traffic always go to the network; only static
   assets (icons, fonts, built pages) are cached for fast loads. */

const CACHE = "netsync-v2";
const PRECACHE = ["/", "/icons/icon-192.png", "/icons/icon-512.png", "/icons/icon-512-maskable.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  // never touch API calls, websockets, or non-GETs — file data and
  // commands must always be fresh
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;
  e.respondWith(
    caches.match(e.request).then((hit) => {
      const fetchP = fetch(e.request)
        .then((res) => {
          if (res.ok && (url.pathname.startsWith("/_next/static/")
                         || url.pathname.startsWith("/icons/")
                         || url.pathname.startsWith("/fonts/"))) {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(e.request, copy));
          }
          return res;
        })
        .catch(() => hit);   // offline — serve whatever we cached
      return hit || fetchP;
    })
  );
});
