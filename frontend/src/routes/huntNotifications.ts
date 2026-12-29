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

export type NotificationAccess = NotificationPermission | 'unsupported'

function permission(): NotificationAccess {
  return window.isSecureContext && 'Notification' in window ? Notification.permission : 'unsupported'
}

export function useHuntNotifications() {
  const [access, setAccess] = useState(permission)
  const [muted, setMuted] = useState(() => {
    try { return localStorage.getItem('hunt-muted') === '1' } catch { return false }
  })
  const [message, setMessage] = useState('')
  const [asking, setAsking] = useState(false)
  const enabled = access === 'granted' && !muted

  useEffect(() => {
    if (access === 'unsupported') return
    let closed = false
    let status: PermissionStatus | undefined
    function sync() { setAccess(permission()); setMessage('') }
    function syncMute(event: StorageEvent) {
      if (event.key === 'hunt-muted') setMuted(event.newValue === '1')
    }
    window.addEventListener('focus', sync)
    window.addEventListener('storage', syncMute)
    navigator.permissions?.query({ name: 'notifications' }).then(result => {
      if (closed) return
      status = result
      status.addEventListener('change', sync)
    }).catch(() => { /* Notification.permission remains available without Permissions API support. */ })
    return () => {
      closed = true
      window.removeEventListener('focus', sync)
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

  async function toggle() {
    setMessage('')
    setAsking(true)
    try {
      const next = await requestAccess()
      if (next !== 'granted') {
        setMessage(next === 'denied' ? '请在浏览器的网站设置中允许通知。' : '尚未允许通知。')
        return
      }
      setMuted(enabled)
      try { localStorage.setItem('hunt-muted', enabled ? '1' : '0') } catch { /* Keep the tab setting. */ }
    } catch {
      setMessage('当前浏览器无法开启通知。')
    } finally { setAsking(false) }
  }

  const live = useRef(false)
  useEffect(() => {
    live.current = enabled
    return () => { live.current = false }
  }, [enabled])

  const allowed = () => live.current && permission() === 'granted'

  async function notify(key: string, killed: number, title: string, options: NotificationOptions) {
    const reserve = () => allowed() && claim(key, killed)
    let claimed: boolean
    try {
      claimed = navigator.locks ? await navigator.locks.request(`hunt:${key}`, reserve) : reserve()
    } catch { claimed = reserve() }
    if (claimed && allowed()) await show(title, options)
  }

  async function test() {
    if (!allowed()) {
      setMessage(permission() === 'denied' ? '请在浏览器的网站设置中允许通知。' : '请先开启狩猎通知。')
      return
    }
    setAsking(true)
    setMessage('')
    try {
      await show('狩猎时钟 · 测试通知', { body: '这是一条测试通知，不是狩猎报告。', tag: 'hunt:test' })
    } finally { setAsking(false) }
  }

  async function show(title: string, options: NotificationOptions) {
    function failed() { setMessage('系统通知发送失败，请检查浏览器和系统设置。') }
    try {
      const notice = new Notification(title, options)
      notice.onclick = () => { window.focus(); notice.close() }
      notice.onerror = failed
    } catch {
      // Mobile browsers may only allow persistent notifications from a service worker.
      try {
        const registration = await notificationWorker()
        if (allowed()) await registration.showNotification(title, options)
      } catch { failed() }
    }
  }
  return { access, requestAccess, supported: access !== 'unsupported', enabled, asking, message, toggle, notify, test }
}
