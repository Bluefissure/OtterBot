import { useEffect, useState } from 'react'
import { notificationWorker } from '../pwa'
import type { NotificationAccess } from './huntNotifications'
type Action = 'load' | 'subscribe' | 'unsubscribe' | 0 | 15 | 60
type Props = {
  access: NotificationAccess; requestAccess: () => Promise<NotificationAccess>
  requireLogin: () => void; refresh: () => void
}
const storageKey = 'hunt-push-id'
const unsupported = '当前环境不支持后台推送。iPhone 或 iPad 请从主屏幕打开本站。'

function readId() {
  try { return localStorage.getItem(storageKey) } catch { return null }
}

async function api(path: string, body?: object) {
  const response = await fetch(`/api/push/${path}`, {
    cache: 'no-store', credentials: 'same-origin', redirect: 'error',
    ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!response.ok) throw response
  return response
}

function valid(subscription: PushSubscription, publicKey: string) {
  if (subscription.expirationTime && subscription.expirationTime <= Date.now()) return false
  const key = subscription.options.applicationServerKey
  if (!key) return true
  const encoded = btoa(String.fromCharCode(...new Uint8Array(key))).replaceAll('+', '-').replaceAll('/', '_')
  return encoded.replace(/=+$/, '') === publicKey.replace(/=+$/, '')
}

export function HuntPush({ access, requestAccess, requireLogin, refresh }: Props) {
  const [manager, setManager] = useState<PushManager>()
  const [key, setKey] = useState<string | null>()
  const [id, setId] = useState(readId)
  const [subscribed, setSubscribed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  useEffect(() => {
    if (access === 'denied') setMessage('')
  }, [access])

  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key !== storageKey) return
      setId(event.newValue)
      setSubscribed(false)
      setKey(undefined)
      setMessage('其他页面已更改订阅，请重新展开面板。')
    }
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])

  // The endpoint and encryption keys stay in PushManager. An ID alone is not a live subscription.
  function remember(value: string | null) {
    setId(value)
    try {
      if (value) localStorage.setItem(storageKey, value)
      else localStorage.removeItem(storageKey)
    } catch { /* Keep the ID in this view only. */ }
  }

  async function revoke() {
    if (id) {
      try { await api('unsubscribe', { id }) } catch (error) {
        if (!(error instanceof Response && [404, 410].includes(error.status))) throw error
      }
      remember(null)
    }
    const current = await manager?.getSubscription()
    if (current) await current.unsubscribe()
    setSubscribed(false)
  }

  async function run(action: Action) {
    if (busy) return
    setBusy(true)
    setMessage('')
    try {
      if (action === 'load') {
        setKey(undefined)
        if (access === 'unsupported' || !('serviceWorker' in navigator)) return setMessage(unsupported)
        const registration = await notificationWorker()
        const push = registration.pushManager
        if (!push) return setMessage(unsupported)
        setManager(push)
        const { publicKey } = await (await api('key')).json()
        const current = await push.getSubscription()
        setSubscribed(!!current && (!publicKey || valid(current, publicKey)))
        setKey(publicKey)
        return
      }
      if (action === 'unsubscribe') {
        await revoke()
        return setMessage('已撤销后台推送。')
      }
      if (!manager || !key) return
      if (action === 'subscribe') {
        if (await requestAccess() !== 'granted') return setMessage('未允许通知。请检查网站设置，或继续查看页面实时更新。')
        const existing = await manager.getSubscription()
        if (existing && !valid(existing, key)) await existing.unsubscribe()
        const current = await manager.subscribe({ userVisibleOnly: true, applicationServerKey: key })
        if (!id) setSubscribed(true)
        const { endpoint, keys } = current.toJSON()
        const result = await api('subscribe', { endpoint, keys })
        remember((await result.json()).id)
        setSubscribed(true)
        return setMessage('已订阅此设备。延时测试时可切到后台或锁屏。')
      }
      const current = await manager.getSubscription()
      if (Notification.permission !== 'granted' || !current || !valid(current, key)) {
        setSubscribed(false)
        return setMessage('订阅已失效，请重新订阅。')
      }
      try {
        const result = await api('test', { id, delay: action })
        if (result.status !== 202) throw result
      } catch (error) {
        if (!(error instanceof Response && [404, 410].includes(error.status))) throw error
        // A missing ID may mean the push service retired this endpoint.
        remember(null)
        setSubscribed(false)
        await current.unsubscribe()
        return setMessage('订阅已失效，请重新订阅。')
      }
      setMessage(action ? `已提交测试，将在 ${action} 秒后发送。` : '已提交即时测试，请查看系统通知。')
    } catch (error) {
      const status = error instanceof Response ? error.status : 0
      if (status === 401) return requireLogin()
      if (status === 403) {
        refresh()
        setMessage('无后台推送权限，请使用本地通知。')
      } else if (status === 429) setMessage('操作过于频繁，请稍后再试。')
      else if (action === 'unsubscribe') setMessage('未能确认撤销结果，请重试。')
      else setMessage('后台推送暂不可用，请稍后重试或使用本地通知。')
    } finally { setBusy(false) }
  }

  const ready = id && subscribed && access === 'granted'
  const denied = access === 'denied'
  const status = busy ? '处理中…' : message || (
    denied ? '请在浏览器的网站设置中允许通知。页面仍会实时更新。'
    : key === null ? '后台推送尚未配置，可使用本地通知。'
    : ready ? '此设备已订阅。仅发送测试通知，不推送狩猎报告。'
    : id ? '订阅已失效，请重新订阅。' : '仅发送测试通知，不推送狩猎报告。')
  return <details className="hunt-push" onToggle={event => { if (event.currentTarget.open) void run('load') }}>
    <summary>后台推送测试</summary>
    <div>
      <span role="status">{status}</span>
      <fieldset disabled={busy} aria-label="后台推送测试">
        {key && !denied && (ready ? <>
          <button onClick={() => run(0)}>立即测试</button>
          <button onClick={() => run(15)}>15 秒后</button>
          <button onClick={() => run(60)}>60 秒后</button>
        </> : <button onClick={() => run('subscribe')}>{id || subscribed ? '重新订阅' : '订阅后台推送'}</button>)}
        {!key && !busy && access !== 'unsupported' && <button onClick={() => run('load')}>重试</button>}
        {(id || subscribed) && <button className="hunt-revoke" onClick={() => run('unsubscribe')}>撤销订阅</button>}
      </fieldset>
    </div>
  </details>
}
