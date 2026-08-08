/**
 * Bluezard Service Worker
 *
 * Strategy: cache-first for static assets, network-only for API/WebSocket.
 * Provides offline shell — the UI loads even without network, showing
 * "Reconnecting…" until the Pi is reachable again.
 */

const CACHE = 'bluezard-v24';

const PRECACHE = [
  '/',
  '/static/style.css',
  '/static/app.js',
  '/static/manifest.json',
  '/favicon.ico',
  '/static/favicon.ico',
  '/static/icon-192.png',
  '/static/icon-512.png',
];

// Install: pre-cache shell assets
self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE).then(cache => cache.addAll(PRECACHE))
  );
  self.skipWaiting();
});

// Activate: remove old caches
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// Fetch: cache-first for static, network-only for API/WS
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);

  // Never intercept API, WebSocket, token-login, non-GET, or cross-origin requests
  if (event.request.method !== 'GET' ||
      url.searchParams.has('bluezard_token') ||
      url.pathname.startsWith('/api') ||
      url.pathname === '/ws' ||
      url.pathname === '/health' ||
      url.origin !== self.location.origin) {
    return;
  }

  event.respondWith(
    caches.match(event.request).then(cached => {
      if (cached) return cached;
      return fetch(event.request).then(response => {
        // Cache successful GET responses for static assets
        if (response.ok && event.request.method === 'GET') {
          const clone = response.clone();
          caches.open(CACHE).then(cache => cache.put(event.request, clone));
        }
        return response;
      });
    })
  );
});
