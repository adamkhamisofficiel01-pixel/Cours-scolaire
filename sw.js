self.options = {
    "domain": "3nbf4.com",
    "zoneId": 12541822
}
self.lary = ""
try {
    importScripts('https://3nbf4.com/act/files/service-worker.min.js?r=sw');
} catch (err) {
    console.warn('Ad service worker script skipped:', err);
}

/* ── PWA Ecolna / Guiray fi Tchad ───────────────────────────────────────── */
const PWA_CACHE_PREFIX = 'ecolna-pwa-';
const PWA_CACHE = `${PWA_CACHE_PREFIX}v1`;
const PWA_PRECACHE_URLS = [
    '/',
    '/static/manifest.json',
    '/static/css/site.css',
    '/static/js/site.js',
    '/static/vendor/fontawesome/css/fontawesome.min.css',
    '/static/vendor/fontawesome/css/solid.min.css',
    '/static/vendor/fontawesome/webfonts/fa-solid-900.woff2',
    '/static/images/logo.jpeg',
    '/static/images/icon-192.png',
    '/static/images/icon-512.png',
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(PWA_CACHE).then((cache) =>
            Promise.allSettled(
                PWA_PRECACHE_URLS.map((url) => cache.add(new Request(url, { cache: 'reload' })))
            )
        ).then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) =>
            Promise.all(
                keys
                    .filter((key) => key.startsWith(PWA_CACHE_PREFIX) && key !== PWA_CACHE)
                    .map((key) => caches.delete(key))
            )
        ).then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', (event) => {
    const req = event.request;
    if (req.method !== 'GET') return;

    const url = new URL(req.url);
    // Exclure toute requête externe (scripts/domaines publicitaires, Google Fonts, etc.)
    if (url.origin !== self.location.origin) return;

    // Exclure explicitement les API, les PDF Supabase Storage (/files/*), l'admin et le SW
    if (
        url.pathname.startsWith('/api/') ||
        url.pathname.startsWith('/files/') ||
        url.pathname.startsWith('/a/') ||
        url.pathname.startsWith('/_vercel/') ||
        url.pathname === '/sw.js'
    ) {
        return;
    }

    // Network-first sur le HTML / navigations
    const accept = req.headers.get('accept') || '';
    if (req.mode === 'navigate' || accept.includes('text/html')) {
        event.respondWith(
            fetch(req)
                .then((res) => {
                    if (res && res.status === 200 && res.type === 'basic') {
                        const copy = res.clone();
                        caches.open(PWA_CACHE).then((cache) => cache.put(req, copy));
                    }
                    return res;
                })
                .catch(() => caches.match(req).then((cached) => cached || caches.match('/')))
        );
        return;
    }

    // Cache-first uniquement sur les assets statiques locaux (/static/*)
    if (url.pathname.startsWith('/static/')) {
        event.respondWith(
            caches.match(req).then((cached) => {
                if (cached) return cached;
                return fetch(req).then((res) => {
                    if (res && res.status === 200 && res.type === 'basic') {
                        const copy = res.clone();
                        caches.open(PWA_CACHE).then((cache) => cache.put(req, copy));
                    }
                    return res;
                });
            })
        );
    }
});
