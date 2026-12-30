importScripts('/hunt-notify.js')

// The unbuilt development worker has no static allowlist.
const build = /*__OTTER_BUILD__*/ null
const cacheName = build && `otterbot-static-${build.version}`
const appRoute = /^\/(?:index\.html|(?:tata|quest|hunt|fate|image|links|developer|admin|account(?:\/groups)?)\/?)?$/

// Keep the fallback inside the worker: the SPA HTML is no-store, and Cache Storage can be evicted.
function offlinePage() {
  return new Response(`<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>离线 · OtterBot</title>
  <style>
    body { margin: 0; display: grid; min-height: 100vh; min-height: 100dvh; place-items: center;
      font: 1rem/1.6 system-ui, sans-serif; color: #203f4e; background: #f1f7f9; }
    main { padding: 1.5rem; text-align: center; }
    h1 { margin: 0; font-size: clamp(1.5rem, 5vw, 2rem); }
    p { margin: .5rem 0 1.5rem; }
    button { font: inherit; font-weight: 600; padding: .65rem 2rem; border: 0; border-radius: 2rem;
      color: white; background: #087e7d; cursor: pointer; }
    button:focus-visible { outline: 3px solid #087e7d; outline-offset: 4px; }
    @media (prefers-color-scheme: dark) {
      body { background: #112731; color: #e1ecef; }
      button:focus-visible { outline-color: #72d9cf; }
    }
  </style>
</head>
<body>
  <main>
    <h1>当前处于离线状态</h1>
    <p>请检查网络连接，然后重试。</p>
    <button type="button" onclick="location.reload()">重试</button>
  </main>
</body>
</html>`, { headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } })
}

async function precache(cache, path, integrity) {
  // Never write a response from a client's request. Only fetch anonymous, byte-pinned build files.
  const request = new Request(new URL(path, self.location.origin), {
    mode: 'same-origin', credentials: 'omit', redirect: 'error', cache: 'no-store',
    referrerPolicy: 'no-referrer', integrity,
  })
  const response = await fetch(request)
  const headers = response.headers
  const mime = headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()
  if (response.status !== 200 || response.type !== 'basic' || response.redirected || response.url !== request.url) return
  if (path.endsWith('.css') ? mime !== 'text/css' : mime !== 'text/javascript' && mime !== 'application/javascript') return
  if (/\b(private|no-store|no-cache)\b/i.test(headers.get('Cache-Control')) || headers.has('Set-Cookie')) return
  if (headers.has('Vary') && !/^accept-encoding$/i.test(headers.get('Vary'))) return
  await cache.put(request, response)
}

self.addEventListener('install', event => {
  if (!build) return
  // Static files are optional; a missing chunk or storage quota must not disable offline navigation.
  event.waitUntil(caches.open(cacheName).then(cache =>
    Promise.allSettled(Object.entries(build.assets).map(([path, integrity]) => precache(cache, path, integrity)))
  ).catch(error => console.warn('OtterBot static cache unavailable', error)))
})

// A worker can be stopped between two reports of the same kill. The read/write transaction
// serializes reservations across workers and tabs; keep a memory fallback for restricted storage.
const recent = new Map()
function claim(payload) {
  const fate = payload.type === 'fate' || payload.type === 'fate-claim'
  const key = fate ? `fate:${payload.key}` : payload.key
  const reported = fate ? payload.alerted : payload.killed
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('otterbot-hunt', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('recent')
    request.onerror = reject
    request.onsuccess = () => {
      const db = request.result
      const tx = db.transaction('recent', 'readwrite')
      const records = tx.objectStore('recent')
      const last = records.get(key)
      let reserved = false
      last.onsuccess = () => {
        reserved = !last.result || (!fate && reported > last.result + 60)
        if (reserved) records.put(reported, key)
      }
      tx.oncomplete = () => resolve(reserved)
      tx.onabort = reject
      db.close()
    }
  }).catch(() => {
    if (recent.has(key) && (fate || reported <= recent.get(key) + 60)) return false
    recent.set(key, reported)
    return true
  })
}

function validReport(payload) {
  if (typeof payload.key !== 'string' || !payload.key) return false
  if (payload.type === 'fate' || payload.type === 'fate-claim') {
    return /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(payload.key) &&
      Number.isSafeInteger(payload.alerted) && payload.alerted > 0
  }
  return !payload.key.startsWith('fate:') && Number.isSafeInteger(payload.killed) && payload.killed > 0
}

self.addEventListener('message', event => {
  if (event.data === 'SKIP_WAITING') event.waitUntil(self.skipWaiting())
  const reply = event.ports?.[0]
  if (!reply) return
  if (event.data === 'HUNT_PUSH_READY' || event.data === 'FATE_PUSH_READY') reply.postMessage(true)
  if ((event.data?.type === 'hunt-claim' || event.data?.type === 'fate-claim') && validReport(event.data)) {
    event.waitUntil((async () => reply.postMessage(await claim(event.data)))())
  }
})

self.addEventListener('push', event => {
  let payload
  try { payload = event.data?.json() } catch { return }
  if (!Number.isSafeInteger(payload?.expiresAt) || payload.expiresAt <= Date.now()) return
  if (payload.type === 'hunt-test') {
    event.waitUntil(self.registration.showNotification('狩猎时钟 · 后台推送测试', {
      body: '这是一条后台测试通知。',
      icon: '/icon-192.png',
    }))
    return
  }
  if ((payload.type !== 'hunt' && payload.type !== 'fate') || !validReport(payload) || typeof payload.title !== 'string' ||
      !payload.title.trim() || typeof payload.body !== 'string' || !payload.body.trim()) return
  event.waitUntil((async () => {
    if (payload.type === 'fate') {
      if (!payload.subscription || payload.expiresAt > (payload.alerted + 60) * 1000) return
      // An old encrypted message may arrive after logout, account switch or revocation.
      try {
        const response = await fetch('/api/push/key', {
          cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(5000),
        })
        if (!response.ok) return
        const current = await response.json()
        if (!current.fate_filters || current.id !== payload.subscription) return
      } catch { return }
    }
    if (!await claim(payload) || payload.expiresAt <= Date.now()) return
    await self.registration.showNotification(payload.title, {
      body: payload.body, tag: `${payload.type}:${payload.key}`, data: { kind: payload.type }, icon: '/icon-192.png',
    })
  })())
})

self.addEventListener('activate', event => {
  event.waitUntil(self.clients.claim())
  if (!build) return
  event.waitUntil(caches.keys().then(names => Promise.all(names
    .filter(name => /^otterbot-static-[a-f0-9]{16}$/.test(name) && name !== cacheName)
    .map(name => caches.delete(name)))))
})

self.addEventListener('fetch', event => {
  const request = event.request
  if (request.method !== 'GET' || request.headers.has('Authorization') || request.headers.has('Range')) return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return

  // Navigations, including search links, never enter Cache Storage. Preserve online HTTP errors.
  if (request.mode === 'navigate') {
    if (appRoute.test(url.pathname)) event.respondWith(fetch(request).catch(offlinePage))
    return
  }
  if (!build || !Object.hasOwn(build.assets, url.pathname) || url.href !== url.origin + url.pathname) return
  if (request.destination !== 'script' && request.destination !== 'style') return
  if (request.cache === 'no-store' || request.cache === 'reload' || request.cache === 'no-cache') return
  event.respondWith(caches.match(request, { cacheName }).catch(() => undefined).then(hit => hit || fetch(request)))
})
