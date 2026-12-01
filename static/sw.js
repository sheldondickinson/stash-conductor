// Only public, versioned shell resources. Never cache private pages, API, photos or auth.
const CACHE = "stash-shell-v8";
const FILES = [
  "/static/app.css",
  "/static/moving.css",
  "/static/moving.js?v=0.4.4",
  "/static/box-batches.js?v=0.4.4",
  "/static/vendor/313-command/tokens.css",
  "/static/vendor/313-command/components.css",
  "/static/app.js?v=0.4.4",
  "/static/household.js?v=0.4.4",
  "/static/vendor/jsQR.js",
  "/static/brand/icon-192.png",
  "/static/offline.html",
];
const localAssets = new Map(FILES.map((url) => [url.split("?")[0], url]));
self.addEventListener("install", (e) =>
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILES))),
);
self.addEventListener("activate", (e) =>
  e.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)),
        ),
      )
      .then(() => self.clients.claim()),
  ),
);
self.addEventListener("fetch", (e) => {
  const u = new URL(e.request.url);
  if (u.origin !== self.location.origin) return;
  const asset = localAssets.get(u.pathname);
  if (asset) {
    e.respondWith(fetch(e.request).catch(async () => (await caches.open(CACHE)).match(asset)));
    return;
  }
  if (e.request.mode === "navigate" && !u.pathname.startsWith("/auth/"))
    e.respondWith(
      fetch(e.request).catch(() => caches.match("/static/offline.html")),
    );
});
