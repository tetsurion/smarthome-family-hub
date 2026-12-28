// Файлы приложения и фото рецептов доступны без связи. Данные хранит само приложение.
const SHELL = "family-hub-shell-v1";
const PHOTOS = "family-hub-photos-v1";
const MAX_PHOTOS = 80;
const FILES = ["/family/", "/family/app.js", "/family/api.js", "/family/ui.js", "/family/style.css", "/family/manifest.webmanifest", "/family/icon.svg", "/family/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL)
      .then((cache) => cache.addAll(FILES.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith("family-hub-") && name !== SHELL && name !== PHOTOS) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

async function shell(request) {
  const url = new URL(request.url);
  const key = request.mode === "navigate" ? "/family/" : url.pathname;
  const cache = await caches.open(SHELL);
  const saved = await cache.match(key);
  const fresh = fetch(request).then((response) => {
    if (response.ok && !response.redirected) cache.put(key, response.clone());
    return response;
  });
  if (!saved) return fresh;
  // Новая версия важнее, но при плохой связи не заставляем ждать
  const slow = new Promise((resolve) => setTimeout(resolve, 3000));
  try {
    const response = await Promise.race([fresh, slow]);
    if (response && response.status < 500) return response;
  } catch { /* нет связи */ }
  fresh.catch(() => {});
  return saved;
}

async function photo(request) {
  const key = new URL(request.url).pathname;
  const cache = await caches.open(PHOTOS);
  const saved = await cache.match(key);
  if (saved) return saved;
  const response = await fetch(request);
  if (response.status === 200) {
    await cache.put(key, response.clone());
    const keys = await cache.keys();
    for (const old of keys.slice(0, Math.max(0, keys.length - MAX_PHOTOS))) await cache.delete(old);
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/family/")) event.respondWith(shell(request));
  else if (url.pathname.startsWith("/api/family_hub/media/") && request.destination === "image") event.respondWith(photo(request));
});
