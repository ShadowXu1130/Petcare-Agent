self.addEventListener("push", (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch {
    payload = { title: "宠物提醒", body: event.data?.text() || "有一条待处理提醒。" };
  }
  event.waitUntil(
    self.registration.showNotification(payload.title || "宠物提醒", {
      body: payload.body || "有一条待处理提醒。",
      tag: payload.tag || payload.id || "pet-care-reminder",
      data: { url: payload.url || "/app/" },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data?.url || "/app/", self.location.origin).href;
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of clients) {
      if (new URL(client.url).origin === self.location.origin) {
        await client.focus();
        client.postMessage({ type: "open-reminders" });
        return;
      }
    }
    await self.clients.openWindow(target);
  })());
});
