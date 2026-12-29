import { useEffect, useState } from 'react'
import { useLocation } from 'react-router'
import './pwa.css'

const standalone = window.matchMedia('(display-mode: standalone)').matches ||
  (navigator as Navigator & { standalone?: boolean }).standalone === true
const lastPage = 'otter-last-page'

// Only restore a fresh launch, never an explicit link, callback or navbar click.
export function restorePage(routes: readonly string[]) {
  if (!standalone || location.pathname !== '/' || location.search || location.hash) return
  try {
    const path = localStorage.getItem(lastPage)
    if (path && routes.includes(path)) history.replaceState(history.state, '', path)
  } catch { /* Storage may be disabled. */ }
}

const registration = import.meta.env.PROD && 'serviceWorker' in navigator
  // Separate the worker from older CDN entries, even before their cache policy expires.
  ? navigator.serviceWorker.register(`/sw.js?entry=${new URL(import.meta.url).pathname}`, {
      scope: '/', updateViaCache: 'none',
    }).catch(() => null)
  : null

export async function notificationWorker() {
  const current = await registration
  if (!current) throw new Error('Service worker unavailable')
  if (current.active) return current
  const worker = current.installing ?? current.waiting
  if (!worker) throw new Error('Service worker not installed')
  await new Promise<void>((resolve, reject) => {
    const changed = () => {
      if (worker.state === 'activated') resolve()
      else if (worker.state === 'redundant') reject()
      else return
      worker.removeEventListener('statechange', changed)
    }
    worker.addEventListener('statechange', changed)
    changed()
  })
  return current
}

export function AppStatus({ routes }: { routes: readonly string[] }) {
  const { pathname } = useLocation()
  const [network, setNetwork] = useState(navigator.onLine ? '' : '当前离线，数据可能不是最新的')
  const [update, setUpdate] = useState<ServiceWorker | null>(null)
  useEffect(() => {
    // Background SSE and notification delivery are not user activity.
    // The account page checks and refreshes its own session through /me.
    let next = /^\/account\/?$/.test(location.pathname) ? Date.now() + 3_600_000 : 0
    function renew() {
      if (document.hidden || !navigator.onLine || Date.now() < next) return
      next = Date.now() + 3_600_000
      fetch('/api/account/renew', { method: 'POST', cache: 'no-store' })
        .then(response => { if (response.status >= 500) next = Date.now() + 60_000 })
        .catch(() => { next = Date.now() + 60_000 })
    }
    const stop = new AbortController()
    for (const event of ['visibilitychange', 'pointerdown', 'keydown']) {
      document.addEventListener(event, renew, { signal: stop.signal })
    }
    window.addEventListener('online', renew, { signal: stop.signal })
    window.addEventListener('pageshow', renew, { signal: stop.signal })
    renew()
    return () => stop.abort()
  }, [])

  useEffect(() => {
    const path = pathname.endsWith('/') ? pathname : `${pathname}/`
    if (standalone && routes.includes(path)) {
      try { localStorage.setItem(lastPage, path) } catch { /* Optional preference. */ }
    }
  }, [pathname, routes])

  useEffect(() => {
    let timer: number | undefined
    function offline() {
      window.clearTimeout(timer)
      setNetwork('当前离线，数据可能不是最新的')
    }
    function online() {
      window.clearTimeout(timer)
      setNetwork('网络已恢复')
      timer = window.setTimeout(() => setNetwork(''), 3000)
    }
    window.addEventListener('offline', offline)
    window.addEventListener('online', online)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener('offline', offline)
      window.removeEventListener('online', online)
    }
  }, [])

  useEffect(() => {
    if (!registration) return
    const stop = new AbortController()
    const { signal } = stop
    registration.then(reg => {
      if (!reg || signal.aborted) return
      function check() {
        if (reg?.active && reg.waiting) setUpdate(reg.waiting)
      }
      function watch() {
        reg?.installing?.addEventListener('statechange', check, { signal })
        check()
      }
      watch()
      reg.addEventListener('updatefound', watch, { signal })
      navigator.serviceWorker.addEventListener('controllerchange', () => setUpdate(null), { signal })
      let checked = Date.now()
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden && Date.now() - checked >= 3600000) {
          checked = Date.now()
          reg.update().catch(() => { /* Retry on a later visit. */ })
        }
      }, { signal })
    })
    return () => stop.abort()
  }, [])

  function upgrade() {
    if (!update) return
    navigator.serviceWorker.addEventListener('controllerchange', () => location.reload(), { once: true })
    update.postMessage('SKIP_WAITING')
  }

  return <div className="app-status" role="status">
    {network ? <span>{network}</span> : update && <><span>有新版本</span><button onClick={upgrade}>刷新更新</button>
      <button onClick={() => setUpdate(null)}>稍后</button></>}
  </div>
}
