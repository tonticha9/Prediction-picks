// Mikeka Tips - service worker (Dec 2026): kurasa zinafunguka papo hapo kutoka kwenye simu,
// kisha data mpya inaletwa nyuma ya pazia.
const PAGE_CACHE = "pages-v1";
const ASSET_CACHE = "assets-v1";
const FAST_PATHS = ["/", "/upcoming", "/value-bets", "/history"];
const MAX_AGE = 6 * 3600 * 1000;      // nakala ya zamani kuliko saa 6 haitumiki
const PREFETCH_AGE = 5 * 60 * 1000;   // usipakie mapema upya ndani ya dakika 5
const updated = new Set();
let generation = 0;                   // inaongezeka cache ikifutwa (login/logout/POST)

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

const eatDay = (ms) => new Date(ms + 3 * 3600 * 1000).toISOString().slice(0, 10);

function usable(res) {
  const t = Number(res.headers.get("x-saved-at") || 0);
  return Date.now() - t < MAX_AGE && eatDay(t) === eatDay(Date.now());
}

function clearPages() {
  generation++;
  updated.clear();
  return caches.delete(PAGE_CACHE);
}

async function tell(msg) {
  const list = await self.clients.matchAll({ type: "window" });
  list.forEach((c) => c.postMessage(msg));
}

// Leta ukurasa kutoka mtandaoni, uhifadhi, na useme kama umebadilika
async function refresh(url) {
  const gen = generation;
  const res = await fetch(url, { credentials: "same-origin", cache: "no-store" });
  const cache = await caches.open(PAGE_CACHE);
  if (gen !== generation) return;
  if (!res.ok || res.redirected) {      // umetoka kwenye akaunti, au ukurasa umezimwa
    if (res.status < 500) await cache.delete(url);
    return;
  }
  const body = await res.text();
  const old = await cache.match(url);
  const oldBody = old ? await old.text() : null;
  if (gen !== generation) return;
  await cache.put(url, new Response(body, {
    headers: { "Content-Type": "text/html; charset=utf-8", "x-saved-at": String(Date.now()) },
  }));
  if (oldBody !== null && oldBody !== body) {
    updated.add(url);
    await tell({ type: "fresh", url });
  }
}

async function page(event) {
  const url = event.request.url;
  const cache = await caches.open(PAGE_CACHE);
  const hit = await cache.match(url);
  if (hit && usable(hit) && event.request.cache !== "reload" && event.request.cache !== "no-cache") {
    updated.delete(url);
    event.waitUntil(refresh(url).catch(() => {}));
    return hit;
  }
  const res = await fetch(event.request);
  if (res.ok && !res.redirected && res.type === "basic") {
    const gen = generation;
    const body = await res.clone().text();
    if (gen === generation) {
      await cache.put(url, new Response(body, {
        headers: { "Content-Type": "text/html; charset=utf-8", "x-saved-at": String(Date.now()) },
      }));
    }
  }
  return res;
}

async function asset(event) {
  const cache = await caches.open(ASSET_CACHE);
  const hit = await cache.match(event.request);
  const net = fetch(event.request).then(async (res) => {
    if (res.ok || res.type === "opaque") await cache.put(event.request, res.clone());
    return res;
  });
  if (hit) {
    event.waitUntil(net.catch(() => {}));
    return hit;
  }
  return net;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  const same = url.origin === self.location.origin;

  if (same && (req.method !== "GET" || url.pathname === "/logout" || url.pathname === "/login")) {
    event.respondWith(clearPages().then(() => fetch(req)));
    return;
  }
  if (req.method !== "GET") return;
  if (same && req.mode === "navigate" && FAST_PATHS.includes(url.pathname)) {
    event.respondWith(page(event));
    return;
  }
  if ((same && (url.pathname.startsWith("/static/") || url.pathname.startsWith("/hero-img/")))
      || url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com") {
    event.respondWith(asset(event));
  }
});

self.addEventListener("message", (event) => {
  const msg = event.data || {};
  if (msg.type === "check" && updated.has(msg.url)) {
    event.source.postMessage({ type: "fresh", url: msg.url });
  }
  if (msg.type === "prefetch") {
    event.waitUntil((async () => {
      const cache = await caches.open(PAGE_CACHE);
      for (const path of msg.paths || []) {
        const url = new URL(path, self.location.origin);
        if (!FAST_PATHS.includes(url.pathname)) continue;
        const hit = await cache.match(url.href);
        if (hit && usable(hit) && Date.now() - Number(hit.headers.get("x-saved-at")) < PREFETCH_AGE) continue;
        await refresh(url.href).catch(() => {});
      }
    })());
  }
});
