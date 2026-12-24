// Homebase service worker: shows push notifications (reminders, check-ins) and opens the app on tap.
// No offline caching — the app talks to your own computer, so there's nothing useful to show offline.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || "Homebase", {
    body: d.body || "",
    tag: d.tag || undefined,
    renotify: !!(d.tag && d.tag.startsWith("call-")),     // an incoming call buzzes on every notification
    vibrate: d.tag && d.tag.startsWith("call-") ? [400, 200, 400] : undefined,
    icon: "/static/icon-192.png",
    badge: "/static/icon-192.png",
    data: { url: d.url || "/" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/";
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const w of wins) { if ("focus" in w) { w.postMessage({ type: "refresh" }); return w.focus(); } }
    return self.clients.openWindow(url);
  })());
});
