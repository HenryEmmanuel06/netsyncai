/* NetSync AI service worker — app-shell caching only.
   API calls and agent traffic always go to the network; only static
   assets (icons, fonts, built pages) are cached for fast loads. */

const CACHE = "netsync-v3";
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
  // Android share sheet target — the OS POSTs the shared file(s) here;
  // stash them in a temp cache and land on Transfers, which reads them
  // back and opens the send dialog prefilled
  if (e.request.method === "POST" && url.pathname === "/share-target") {
    e.respondWith((async () => {
      try {
        const form = await e.request.formData();
        const files = form.getAll("files").filter((f) => f && f.size !== undefined);
        const cache = await caches.open("netsync-share");
        for (let i = 0; i < files.length; i++) {
          await cache.put(
            `/share-stash/${Date.now()}-${i}`,
            new Response(files[i], {
              headers: {
                "x-name": files[i].name || "shared-file",
                "Content-Type": files[i].type || "application/octet-stream",
              },
            }));
        }
      } catch (err) { /* malformed share — land anyway */ }
      return Response.redirect("/transfers?shared=1", 303);
    })());
    return;
  }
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
