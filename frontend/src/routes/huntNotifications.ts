import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { notificationWorker } from '../pwa'

export type HuntAlerts = {
  enabled: boolean
  notify: (key: string, reported: number, title: string, options: NotificationOptions) => Promise<void>
}

type Kind = 'hunt' | 'fate'
type Claim = { type: 'hunt-claim'; key: string; killed: number } | { type: 'fate-claim'; key: string; alerted: number }

// Local-only browsers still share reservations between tabs. FATE keys are occurrence IDs,
// whereas different hunt sources may timestamp the same kill a few seconds apart.
const recent = new Map<string, number>()
function claim(kind: Kind, key: string, reported: number) {
  const storageKey = `${kind}-notified:${key}`
  let last = recent.get(storageKey) ?? 0
  try { last = Math.max(last, Number(localStorage.getItem(storageKey)) || 0) } catch { /* Tab only. */ }
  if (last && (kind === 'fate' || reported <= last + 60)) return false
  recent.set(storageKey, reported)
  try { localStorage.setItem(storageKey, String(reported)) } catch { /* Tab only. */ }
  return true
}

export function askWorker(worker: ServiceWorker, message: 'HUNT_PUSH_READY' | 'FATE_PUSH_READY' | Claim) {
  return new Promise<boolean | undefined>(resolve => {
    const { port1, port2 } = new MessageChannel()
    function finish(value?: boolean) {
      window.clearTimeout(timer)
      port1.close()
      resolve(value)
    }
    const timer = window.setTimeout(finish, 2000)
    port1.onmessage = event => finish(event.data)
    try { worker.postMessage(message, [port2]) } catch { finish() }
  })
}

type NotificationAccess = NotificationPermission | 'unsupported'

function permission(): NotificationAccess {
  return window.isSecureContext && 'Notification' in window ? Notification.permission : 'unsupported'
}

const permissionChange = 'otter-notification-permission'
function watchPermission(sync: () => void) {
  let closed = false
  let status: PermissionStatus | undefined
  window.addEventListener(permissionChange, sync)
  navigator.permissions?.query({ name: 'notifications' }).then(result => {
    if (closed) return
    status = result
    status.addEventListener('change', sync)
  }).catch(() => { /* Notification.permission remains available without Permissions API support. */ })
  return () => {
    closed = true
    window.removeEventListener(permissionChange, sync)
    status?.removeEventListener('change', sync)
  }
}

export function useNotifications(kind: Kind, selected: boolean, worker?: ServiceWorker) {
  const access = useSyncExternalStore(watchPermission, permission)
  const [message, setMessage] = useState('')
  const [asking, setAsking] = useState(false)
  const enabled = selected && access === 'granted'

  function checkPermission(manual = false) {
    window.dispatchEvent(new Event(permissionChange))
    setMessage(manual && permission() === 'denied' ? '已重新检查，通知权限仍未开启。' : '')
  }

  async function requestAccess() {
    // Old tabs used a permission grant as implicit hunt consent. A FATE opt-in or
    // an administrator test must not enable those tabs.
    try {
      if (localStorage.getItem('hunt-muted') === null) localStorage.setItem('hunt-muted', '1')
    } catch { /* Storage unavailable. */ }
    const current = permission()
    const next = current === 'default' ? await Notification.requestPermission() : current
    checkPermission()
    return next
  }

  const live = useRef(false)
  useEffect(() => {
    live.current = enabled
    return () => { live.current = false }
  }, [enabled])

  const allowed = () => live.current && permission() === 'granted'

  async function notify(key: string, reported: number, title: string, options: NotificationOptions) {
    if (!allowed()) return
    let claimed = worker && await askWorker(worker, kind === 'hunt'
      ? { type: 'hunt-claim', key, killed: reported } : { type: 'fate-claim', key, alerted: reported })
    if (!worker) {
      const reserve = () => allowed() && claim(kind, key, reported)
      try {
        claimed = navigator.locks ? await navigator.locks.request(`${kind}:${key}`, reserve) : reserve()
      } catch { claimed = reserve() }
    }
    if (claimed && allowed()) await show(title, options)
  }

  async function test() {
    setAsking(true)
    setMessage('')
    try {
      if (await requestAccess() !== 'granted') return setMessage('未获得系统通知权限，未发送测试通知。')
      await show('狩猎时钟 · 前台测试', { body: '这是一条前台测试通知。', tag: 'hunt:test' })
    } catch { setMessage('无法请求系统通知权限，请检查浏览器设置。') }
    finally { setAsking(false) }
  }

  async function show(title: string, options: NotificationOptions) {
    function failed() { setMessage('系统通知发送失败，请检查浏览器和系统设置。') }
    if (permission() !== 'granted') return checkPermission()
    const path = `/${kind}/`
    try {
      const notice = new Notification(title, { ...options, data: { kind } })
      notice.onclick = () => {
        notice.close()
        window.focus()
        if (location.pathname !== path) location.assign(path)
      }
      notice.onerror = failed
    } catch {
      // Mobile browsers may only allow persistent notifications from a service worker.
      try {
        const registration = await notificationWorker()
        if (kind === 'fate' && !worker) return failed()
        if (allowed() || options.tag === 'hunt:test') await registration.showNotification(title, { ...options, data: { kind } })
      } catch { failed() }
    }
  }
  return { access, requestAccess, supported: access !== 'unsupported', enabled, asking, message, notify, test,
    checkPermission, clearMessage: () => setMessage('') }
}
