// 홈 화면 설치용 최소 서비스 워커 — 항상 서버의 최신 내용을 씀
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  e.respondWith(fetch(e.request).catch(() => new Response("오프라인입니다. 연결을 확인해 주세요.", { headers: { "Content-Type": "text/plain; charset=utf-8" } })));
});
