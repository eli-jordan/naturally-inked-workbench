// The app's service worker: it shows pushes (technical design, *Service worker*; ADR-0072) and
// opens the app from the copy this device keeps (ADR-0081).
//
// Pushes arrive as Declarative Web Push: {web_push: 8030, notification: {title, body, navigate,
// app_badge, tag}, extras: {icon}}. Safari shows them itself and never reads extras: the
// order's picture is for the browsers this worker shows them in.
// Served from /sw.js with Cache-Control: no-cache, so a new one reaches the phone.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

const DECLARATIVE = 8030;

function readPush(event) {
  try {
    return event.data ? event.data.json() : {};
  } catch {
    return { title: "Workbench", body: event.data ? event.data.text() : "" };
  }
}

/** A path on this app's origin, or "/" for anything else. */
function appPath(url) {
  const target = new URL(url || "/", self.location.origin);
  if (target.origin !== self.location.origin) return "/";
  return target.pathname + target.search + target.hash;
}

self.addEventListener("push", (event) => {
  const data = readPush(event);
  const note = data.web_push === DECLARATIVE ? data.notification || {} : data;
  const extras = data.extras || {};
  // Safari shows a declarative push and applies its app_badge itself (iOS 18.4+). Showing one
  // here would replace Safari's, and its badge with it, so WebKit is left alone. Browsers
  // without declarative push still need it shown here.
  const webkit = !/Chrome|Chromium|Android|Firefox/.test(self.navigator.userAgent);
  if (webkit && data.web_push === DECLARATIVE) return;
  const work = [
    self.registration.showNotification(note.title || "Workbench", {
      body: note.body || "",
      icon: extras.icon || "/icon-192.png",
      badge: "/icon-192.png",
      // A newer push about the same order replaces the one showing, and still alerts.
      tag: note.tag || undefined,
      renotify: Boolean(note.tag),
      timestamp: Date.now(),
      data: { path: appPath(note.navigate) },
    }),
  ];
  const badge = Number(note.app_badge);
  if (Number.isFinite(badge) && self.navigator.setAppBadge) {
    work.push(badge > 0 ? self.navigator.setAppBadge(badge) : self.navigator.clearAppBadge());
  }
  event.waitUntil(Promise.all(work));
});

// A tap focuses the open app and tells it where to go, or opens the app there; the app's shell
// listens for {open} and navigates.
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const path = appPath(
    (event.notification.data && event.notification.data.path) || event.notification.navigate,
  );
  event.waitUntil(
    (async () => {
      const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const client of open) {
        client.postMessage({ open: path });
        if ("focus" in client) return client.focus();
      }
      return self.clients.openWindow(path);
    })(),
  );
});

// The app's own files. Each version has a cache of its own, and its page is stored last, so a
// cache with the page in it is whole.
const VERSION = "app-";
const LIST = "/app-files.json";
const PAGE = "/index.html";
const AT_ONCE = 4;
/** Once the page has asked for what it shows, so a new version doesn't slow it down. */
const AFTER_OPENING_MS = 3000;
// The PC the app runs on reads the files from its own disk, and a new build shows at once.
const KEEPS = !["localhost", "127.0.0.1"].includes(self.location.hostname);

/** The versions with something in them, newest first: caches are listed in the order made. */
async function versions() {
  const names = await caches.keys();
  return names.filter((name) => name.startsWith(VERSION)).reverse();
}

async function newestWhole() {
  for (const name of await versions()) {
    const page = await (await caches.open(name)).match(PAGE);
    if (page) return { name, page };
  }
  return null;
}

const keptFile = (path) => caches.match(path, { ignoreVary: true });

async function download(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response;
}

async function addTo(cache, path, options) {
  if (await cache.match(path, { ignoreVary: true })) return;
  await cache.put(path, (await keptFile(path)) || (await download(path, options)));
}

/** Downloads what the server's version has and this device lacks. One that stops part-way is
 * never opened, and the next goes on from it. */
async function update(options) {
  const list = await fetch(LIST, { cache: "no-store" });
  if (list.status === 404) return; // the simulator's
  const { version, files } = await list.json();
  const name = VERSION + version;
  const before = await newestWhole();
  if (before && before.name === name) return;
  const cache = await caches.open(name);
  for (let from = 0; from < files.length; from += AT_ONCE) {
    await Promise.all(files.slice(from, from + AT_ONCE).map((path) => addTo(cache, path, options)));
  }
  await cache.put(PAGE, await download(PAGE, { cache: "no-store" }));
  // Pages may still be open on the version before.
  const keep = [name, before && before.name];
  const old = (await versions()).filter((each) => !keep.includes(each));
  await Promise.all(old.map((each) => caches.delete(each)));
}

/** One at a time: a second would download the same files beside the first. */
let last = Promise.resolve();
function next(work) {
  const done = last.then(work);
  last = done.catch(() => undefined);
  return done;
}

async function downloadAgain() {
  if (!KEEPS) return;
  for (const name of await versions()) await caches.delete(name);
  await update({ cache: "reload" });
}

async function openApp(request) {
  const kept = await newestWhole();
  return kept ? kept.page : fetch(request);
}

/** An address the app draws. The rest are the server's, and files with a name of their own. */
const isPage = (path) => !path.startsWith("/api/") && !/\.\w+$/.test(path);

function answer(event) {
  const { request } = event;
  const { origin, pathname } = new URL(request.url);
  if (request.method !== "GET" || origin !== self.location.origin) return;
  if (request.mode === "navigate" && isPage(pathname)) {
    event.respondWith(openApp(request));
    const settled = new Promise((resolve) => setTimeout(resolve, AFTER_OPENING_MS));
    // Offline, or a server without a list: the version kept goes on opening.
    event.waitUntil(settled.then(() => next(update)).catch(() => undefined));
  } else if (pathname.startsWith("/assets/")) {
    event.respondWith(keptFile(pathname).then((kept) => kept || fetch(request)));
  }
}

// Where nothing is kept, not even a listener: every request of a page would pass by it.
if (KEEPS) self.addEventListener("fetch", answer);

// Admin, App files. The page waits for the answer on the port it sends.
self.addEventListener("message", (event) => {
  if (!event.data || event.data.type !== "download-again") return;
  const [port] = event.ports;
  event.waitUntil(
    next(downloadAgain).then(
      () => port.postMessage({ ok: true }),
      () => port.postMessage({ ok: false }),
    ),
  );
});
