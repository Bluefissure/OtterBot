import { useEffect, useRef, useState } from 'react'
import { notificationWorker } from '../pwa'

export type HuntAlerts = {
  enabled: boolean
  notify: (key: string, killed: number, title: string, options: NotificationOptions) => Promise<void>
}

// Different feeds can timestamp the same kill a few seconds apart.
const recent = new Map<string, number>()
function claim(key: string, killed: number) {
  const storageKey = `hunt-notified:${key}`
  let last = recent.get(key) ?? 0
  try { last = Math.max(last, Number(localStorage.getItem(storageKey)) || 0) } catch { /* Tab only. */ }
  if (last && killed <= last + 60) return false
  recent.set(key, killed)
  try { localStorage.setItem(storageKey, String(killed)) } catch { /* Tab only. */ }
  return true
}

// Both delivery paths reserve the same target in the active worker, including across restarts.
export function askWorker(worker: ServiceWorker, message: 'HUNT_PUSH_READY' | { type: 'hunt-claim'; key: string; killed: number }) {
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

export function useHuntNotifications(checking: boolean, background: boolean, worker?: ServiceWorker) {
  const [access, setAccess] = useState(permission)
  const [preference, setPreference] = useState(() => {
    try { return localStorage.getItem('hunt-muted') } catch { return null }
  })
  const [message, setMessage] = useState('')
  const [asking, setAsking] = useState(false)
  const enabled = access === 'granted' && !background &&
    (preference === '0' || (!checking && preference === null))

  function checkPermission(manual = false) {
    const current = permission()
    setAccess(current)
    setMessage(manual && current === 'denied' ? '已重新检查，通知权限仍未开启。' : '')
  }

  useEffect(() => {
    let closed = false
    let status: PermissionStatus | undefined
    function sync() { checkPermission() }
    function syncMute(event: StorageEvent) {
      if (event.key === 'hunt-muted' || event.key === null) setPreference(event.newValue)
    }
    window.addEventListener('storage', syncMute)
    navigator.permissions?.query({ name: 'notifications' }).then(result => {
      if (closed) return
      status = result
      status.addEventListener('change', sync)
    }).catch(() => { /* Notification.permission remains available without Permissions API support. */ })
    return () => {
      closed = true
      window.removeEventListener('storage', syncMute)
      status?.removeEventListener('change', sync)
    }
  }, [access])

  async function requestAccess() {
    const current = permission()
    const next = current === 'default' ? await Notification.requestPermission() : current
    setAccess(next)
    return next
  }

  function setLocal(value: boolean) {
    setPreference(value ? '0' : '1')
    try { localStorage.setItem('hunt-muted', value ? '0' : '1') } catch { /* Keep the tab setting. */ }
  }

  const live = useRef(false)
  useEffect(() => {
    live.current = enabled
    return () => { live.current = false }
  }, [enabled])

  const allowed = () => live.current && permission() === 'granted'

  async function notify(key: string, killed: number, title: string, options: NotificationOptions) {
    if (!allowed()) return
    let claimed = worker && await askWorker(worker, { type: 'hunt-claim', key, killed })
    if (claimed === undefined) {
      // No compatible worker: local-only browsers still share claims between tabs.
      const reserve = () => allowed() && claim(key, killed)
      try {
        claimed = navigator.locks ? await navigator.locks.request(`hunt:${key}`, reserve) : reserve()
      } catch { claimed = reserve() }
    }
    if (claimed && allowed()) await show(title, options)
  }

  async function test() {
    setAsking(true)
    setMessage('')
    try {
      // A one-off permission grant must not opt this device into ongoing alerts.
      if (access === 'default' && preference === null) setLocal(false)
      if (await requestAccess() !== 'granted') return setMessage('未获得系统通知权限，未发送测试通知。')
      await show('狩猎时钟 · 前台测试', { body: '这是一条前台测试通知。', tag: 'hunt:test' })
    } catch { setMessage('无法请求系统通知权限，请检查浏览器设置。') }
    finally { setAsking(false) }
  }

  async function show(title: string, options: NotificationOptions) {
    function failed() { setMessage('系统通知发送失败，请检查浏览器和系统设置。') }
    if (permission() !== 'granted') return checkPermission()
    try {
      const notice = new Notification(title, options)
      notice.onclick = () => { window.focus(); notice.close() }
      notice.onerror = failed
    } catch {
      // Mobile browsers may only allow persistent notifications from a service worker.
      try {
        const registration = await notificationWorker()
        if (allowed() || options.tag === 'hunt:test') await registration.showNotification(title, options)
      } catch { failed() }
    }
  }
  return { access, requestAccess, supported: access !== 'unsupported', enabled, asking, message, setLocal, notify, test,
    checkPermission, clearMessage: () => setMessage('') }
}
