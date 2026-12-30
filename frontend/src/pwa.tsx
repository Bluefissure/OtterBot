import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { RefreshCw } from 'lucide-react'
import { Button } from './components/ui/button'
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

const supported = import.meta.env.PROD && 'serviceWorker' in navigator
let registration: Promise<ServiceWorkerRegistration | null> | undefined

function register() {
  if (!supported) return null
  // Separate the worker from older CDN entries, even before their cache policy expires.
  return registration ??= navigator.serviceWorker.register(`/sw.js?entry=${new URL(import.meta.url).pathname}`, {
    scope: '/', updateViaCache: 'none',
  }).catch(() => {
    registration = undefined
    return null
  })
}

export async function notificationWorker() {
  const current = await register()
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

const Updates = createContext<{
  check: () => Promise<string>
  update: ServiceWorker | null
  dismiss: () => void
} | null>(null)

export function UpdateButton() {
  const { check, update } = useContext(Updates)!
  const [status, setStatus] = useState<string | null>('')
  const checking = status === null
  useEffect(() => {
    if (!status) return
    const timer = window.setTimeout(() => setStatus(''), 6000)
    return () => window.clearTimeout(timer)
  }, [status])
  async function manual() {
    setStatus(null)
    setStatus(await check())
  }
  return <div className="acct-update">
    <Button variant="ghost" disabled={checking} onClick={manual}><RefreshCw size={15} aria-hidden="true"/>检查更新</Button>
    <span role="status">{checking ? '正在检查…' : update ? '' : status}</span>
  </div>
}

export function UpdateProvider({ children }: { children: ReactNode }) {
  const [update, setUpdate] = useState<ServiceWorker | null>(null)
  const [stop] = useState(() => new AbortController())
  const lastCheck = useRef(0)
  const pending = useRef<Promise<string> | null>(null)
  const observed = useRef<ServiceWorkerRegistration | null>(null)
  const timer = useRef<number | undefined>(undefined)

  function schedule() {
    window.clearTimeout(timer.current)
    if (!document.hidden && navigator.onLine && !stop.signal.aborted) {
      timer.current = window.setTimeout(check, 30 * 60_000)
    }
  }

  async function inspect() {
    const reg = await register()
    if (!reg || stop.signal.aborted) return '检查失败，请稍后重试。'
    if (reg !== observed.current) {
      observed.current = reg
      const options = { signal: stop.signal }
      function watch() {
        const worker = reg?.installing
        if (!worker) return
        worker.addEventListener('statechange', () => {
          if (reg?.active && reg.waiting) setUpdate(reg.waiting)
        }, options)
      }
      watch()
      reg.addEventListener('updatefound', watch, options)
    }
    if (!reg.waiting && !reg.installing && reg.active && !document.hidden && navigator.onLine) await reg.update()
    if (reg.active && reg.waiting) {
      setUpdate(reg.waiting)
      return ''
    }
    return reg.installing && reg.active ? '正在下载新版本。' : '已是最新版本。'
  }

  function check() {
    if (!supported) return Promise.resolve('当前浏览器不支持检查更新。')
    if (!navigator.onLine) return Promise.resolve('当前离线，请联网后重试。')
    if (document.hidden) return Promise.resolve('请返回页面后重试。')
    if (!pending.current) {
      lastCheck.current = Date.now()
      pending.current = inspect().catch(() => '检查失败，请稍后重试。').finally(() => {
        pending.current = null
        schedule()
      })
    }
    return pending.current
  }

  useEffect(() => {
    if (!supported) return
    const options = { signal: stop.signal }
    function resume() {
      window.clearTimeout(timer.current)
      if (document.hidden) return
      if (!lastCheck.current || Date.now() - lastCheck.current >= 5 * 60_000) void check()
      else schedule()
    }
    function offline() {
      lastCheck.current = 0
      window.clearTimeout(timer.current)
    }
    document.addEventListener('visibilitychange', resume, options)
    window.addEventListener('pageshow', resume, options)
    window.addEventListener('online', () => {
      if (document.hidden) lastCheck.current = 0
      else void check()
    }, options)
    window.addEventListener('offline', offline, options)
    navigator.serviceWorker.addEventListener('controllerchange', () => setUpdate(null), options)
    void check()
    return () => {
      stop.abort()
      window.clearTimeout(timer.current)
    }
  }, [stop])

  return <Updates.Provider value={{ check, update, dismiss: () => setUpdate(null) }}>
    {children}
  </Updates.Provider>
}

export function AppStatus({ routes }: { routes: readonly string[] }) {
  const { pathname } = useLocation()
  const [network, setNetwork] = useState(navigator.onLine ? '' : '当前离线，数据可能不是最新的')
  const { update, dismiss } = useContext(Updates)!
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

  function upgrade() {
    if (!update) return
    navigator.serviceWorker.addEventListener('controllerchange', () => location.reload(), { once: true })
    update.postMessage('SKIP_WAITING')
  }

  return <div className="app-status" role="status">
    {network ? <span>{network}</span> : update && <><span>有新版本</span><Button variant="ghost" onClick={upgrade}>刷新更新</Button>
      <Button variant="ghost" onClick={dismiss}>稍后</Button></>}
  </div>
}
