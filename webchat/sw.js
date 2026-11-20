// Service worker: rende l'app installabile e la apre anche senza rete.
// Le chiamate /api/ non passano mai dalla cache: la conversazione è sempre quella del server.
// Percorsi relativi alla cartella del service worker: l'app può stare sotto un prefisso (es. /condominio/).
const CACHE = 'condominio-v6';
const BASE = new URL('./', self.location).pathname;
const SHELL = ['', 'app.js', 'style.css', 'manifest.webmanifest', 'icon.svg', 'icon-192.png', 'icon-512.png'].map((p) => BASE + p);

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

// Prima la rete (così un aggiornamento arriva subito), la cache solo se offline.
// Solo i file dell'app: il resto del sito passa direttamente al browser.
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== location.origin || !SHELL.includes(url.pathname)) return;
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((cache) => cache.put(event.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(event.request).then((hit) => hit || caches.match(BASE))),
  );
});
