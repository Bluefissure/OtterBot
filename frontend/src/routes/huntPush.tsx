import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { notificationWorker } from '../pwa'
import { askWorker, useHuntNotifications } from './huntNotifications'

export type PushFilters = {
  world_ids: number[]; version?: string; source?: string; query?: string; favorites?: string[]
}
type Session = { login: string; publicKey: string | null; id: string | null; filters: PushFilters | null }
type Device = Session & { manager?: PushManager; worker?: ServiceWorker; valid: boolean; issue?: string }
type Action = 'subscribe' | 'test-only' | 'local' | 'off' | 'unsubscribe' | 'sync' | 0 | 15 | 60
type PushControls = {
  device?: Device | null; filters: PushFilters; message: string; different: boolean
  open: boolean; enabled: boolean; denied: boolean; supported: boolean; live: boolean; ready: boolean; busy: boolean
  access: NotificationPermission | 'unsupported'; test: () => Promise<void>
  checkPermission: (manual?: boolean) => void
  retry: () => void; run: (action: Action, admin: boolean) => Promise<void>
}
const unsupported = '当前浏览器不支持后台通知。'
const changed = 'hunt-push-change'

function platform() {
  const { userAgent, maxTouchPoints } = navigator
  // iPadOS can request the desktop site with a Macintosh user agent.
  const appleMobile = /iPhone|iPad|iPod/i.test(userAgent) ||
    (/Macintosh/i.test(userAgent) && maxTouchPoints > 1)
  return appleMobile ? 'ios_and_ipados' : /Android/i.test(userAgent) ? 'android' : 'desktop'
}

function InstallationGuide() {
  return <a className="hunt-guide" href={`https://web.dev/learn/pwa/installation?hl=zh-cn#${platform()}_installation`}
    target="_blank" rel="noopener noreferrer">查看安装指南</a>
}

function recoveryGuide() {
  const os = platform()
  if (os === 'ios_and_ipados') {
    return '请前往「设置 → 通知 → OtterBot」，开启「允许通知」，再返回此页面。若安装时改过名，请查找主屏幕上的名称。'
  }
  if (os === 'android') {
    return '请在浏览器中点按地址栏旁的网站信息图标，选择「权限 → 通知 → 允许」，再返回此页面。'
  }
  const ua = navigator.userAgent
  if (/Macintosh/.test(ua) && /Safari/.test(ua) && !/Chrome|Chromium|Edg|OPR/.test(ua)) {
    return '请打开「Safari 浏览器 → 设置 → 网站 → 通知」，将本站设为「允许」，再返回此页面。'
  }
  if (/Firefox/.test(ua)) {
    return '请打开「设置 → 隐私与安全 → 权限 → 通知 → 设置」，将本站改为「允许」并保存更改，再返回此页面。'
  }
  return '请点击地址栏左侧的网站信息图标，在网站设置中将「通知」改为「允许」，再返回此页面。'
}

async function api(path: string, body?: object) {
  const response = await fetch(`/api/push/${path}`, {
    cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(12000),
    ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!response.ok) throw response
  return response
}

async function session(): Promise<Session> {
  return (await api('key')).json()
}

function valid(subscription: PushSubscription, publicKey: string) {
  if (subscription.expirationTime && subscription.expirationTime <= Date.now()) return false
  const key = subscription.options.applicationServerKey
  if (!key) return true
  const encoded = btoa(String.fromCharCode(...new Uint8Array(key))).replaceAll('+', '-').replaceAll('/', '_')
  return encoded.replace(/=+$/, '') === publicKey.replace(/=+$/, '')
}

async function inspect(): Promise<Device> {
  const state = await session()
  const unavailable = { ...state, valid: false, issue: unsupported }
  if (!('serviceWorker' in navigator) || !('Notification' in window)) return unavailable
  try {
    const registration = await notificationWorker()
    const manager = registration.pushManager
    if (!manager) return unavailable
    // A waiting update can leave the old test-only worker active for the entire visit.
    const worker = registration.active
    if (!worker || !await askWorker(worker, 'HUNT_PUSH_READY')) {
      return { ...unavailable, manager, issue: '请先点击“刷新更新”，或关闭本站所有页面后重新打开，再开启后台通知。' }
    }
    const current = await manager.getSubscription()
    return { ...state, manager, worker, valid: !!(state.publicKey && current && valid(current, state.publicKey)),
      issue: state.publicKey ? undefined : '后台通知尚未配置。' }
  } catch { return unavailable }
}

function signature(filters: PushFilters) {
  return JSON.stringify([[...filters.world_ids].sort((a, b) => a - b), filters.version, filters.source,
    filters.query, filters.favorites?.slice().sort()])
}

function announce(id: string | null) {
  try {
    // Keep older open tabs informed. Never persist a subscription endpoint, keys or search text.
    if (id) localStorage.setItem('hunt-push-id', id)
    else localStorage.removeItem('hunt-push-id')
    localStorage.setItem(changed, crypto.randomUUID())
  } catch { /* Recheck on focus when storage is unavailable. */ }
}

export function useHuntPush(filters: PushFilters, active: boolean, requireLogin: () => void, refresh: () => void) {
  const [device, setDevice] = useState<Device | null>()
  const [revision, recheck] = useState(0)
  const [action, setAction] = useState<Action | null>(null)
  const [message, setMessage] = useState('')
  const [pending, setPending] = useState<{ id: string; filters: PushFilters }>()
  const [open, setOpen] = useState(false)
  const subscribed = !!(device?.id && device.valid)
  const background = subscribed && !!device.filters
  const local = useHuntNotifications(device === undefined, background, device?.worker)
  const live = background && local.access === 'granted'
  const denied = local.access === 'denied'
  const busy = action !== null || local.asking
  const retry = () => recheck(n => n + 1)
  const refreshClock = useEffectEvent(refresh)
  const mounted = useRef(false)

  useEffect(() => {
    mounted.current = true
    function sync(event: StorageEvent) {
      if (event.key === 'otter-signed-in') refreshClock()
      else if (event.key !== changed && event.key !== 'hunt-push-id' && event.key !== null) return
      setMessage('')
      retry()
    }
    function resume() {
      if (document.hidden) return
      local.checkPermission()
      retry()
    }
    const stop = new AbortController()
    const options = { signal: stop.signal }
    window.addEventListener('storage', sync, options)
    window.addEventListener('online', resume, options)
    window.addEventListener('pageshow', resume, options)
    window.addEventListener('focus', resume, options)
    document.addEventListener('visibilitychange', resume, options)
    navigator.serviceWorker?.addEventListener('controllerchange', retry, options)
    return () => {
      mounted.current = false
      stop.abort()
    }
  }, [])

  useEffect(() => {
    if (action !== null) return
    let stopped = false
    inspect().then(next => {
      if (stopped) return
      setDevice(next)
      setPending(draft => next.filters && next.valid && draft?.id === next.id ? draft : undefined)
    }).catch(error => {
      if (stopped) return
      if (error instanceof Response && error.status === 401) return requireLogin()
      // An offline status check must not switch a working push subscription to local delivery.
      setDevice(previous => previous ?? null)
    })
    return () => { stopped = true }
  }, [active, local.access, revision, action, requireLogin])

  // Loading a tab, resolving the default world or receiving another tab's changes is not an edit.
  const previous = useRef(filters)
  const edit = useEffectEvent(() => {
    if (live && device?.id && previous.current.world_ids.length && filters.world_ids.length) {
      setPending({ id: device.id, filters })
    }
    previous.current = filters
  })
  useEffect(() => { edit() }, [filters])

  const sync = useEffectEvent(() => { void run('sync', false) })
  useEffect(() => {
    if (!pending || busy || !live || pending.id !== device?.id) return
    const timer = window.setTimeout(sync, 400)
    return () => window.clearTimeout(timer)
  }, [pending, busy, live, device?.id])

  async function run(next: Action, admin: boolean) {
    if (busy) return
    setMessage('')
    local.clearMessage()
    setAction(next)
    const id = device?.id
    const key = device?.publicKey
    const manager = device?.manager
    const enable = next === 'subscribe' || next === 'test-only'
    try {
      if (enable || next === 'local') {
        // Request permission directly in the click handler, before any network or lock wait.
        if (local.access !== 'granted') local.setLocal(false)
        const access = await local.requestAccess()
        if (access === 'denied') return
        if (access !== 'granted') return setMessage('尚未允许通知，请重新点击开启。')
      }
      if ((next === 'local' || next === 'off') && !device?.filters) {
        local.setLocal(next === 'local')
        return
      }
      async function write() {
        if (next === 'sync') {
          setPending(draft => draft?.filters === filters ? undefined : draft)
          if (!id || !device || !live || !filters.world_ids.length) return
          // An admin may have stopped real notifications but kept this ID for tests.
          const current = await session()
          if (!mounted.current || current.login !== device.login || current.id !== id || !current.filters) return setMessage('后台订阅已变更，未同步本页筛选。')
          await api('filters', { id, filters })
          setDevice({ ...device, filters })
          announce(id)
          return
        }
        if (typeof next === 'number') {
          const current = await manager?.getSubscription()
          if (!id || !key || Notification.permission !== 'granted' || !current || !valid(current, key)) {
            return setMessage('订阅已失效，请重新订阅。')
          }
          const result = await api('test', { id, delay: next })
          if (result.status !== 202) throw result
          return setMessage(next ? `已提交测试，将在 ${next} 秒后发送。` : '已提交即时测试，请查看系统通知。')
        }
        // Logout or a second tab can replace a subscription while a permission prompt is open.
        const current = await session()
        if (!mounted.current || current.login !== device?.login || current.id !== id || current.publicKey !== key) return setMessage('订阅已变更，请确认当前状态后重试。')
        if (enable) {
          if (!manager || !key || !device?.worker || (next === 'subscribe' && !filters.world_ids.length)) return
          const existing = await manager.getSubscription()
          if (existing && !valid(existing, key)) await existing.unsubscribe()
          const sub = await manager.subscribe({ userVisibleOnly: true, applicationServerKey: key })
          if (!mounted.current) return
          const { endpoint, keys } = sub.toJSON()
          const result = await api('subscribe', { login: current.login, endpoint, keys, filters: next === 'subscribe' ? filters : undefined })
          const registered = (await result.json()).id
          setDevice({ ...device, id: registered, valid: true, filters: next === 'subscribe' ? filters : current.filters })
          if (next === 'subscribe') {
            local.setLocal(false)
            if (previous.current !== filters) setPending({ id: registered, filters: previous.current })
          } else setMessage('已订阅此设备。延时测试时可切到后台或锁屏。')
          announce(registered)
          return
        }
        if (!id || !device) return
        setPending(undefined)
        if (admin && next !== 'unsubscribe') {
          await api('filters', { id, filters: null })
          setDevice({ ...device, filters: null })
          announce(id)
        } else {
          await api('unsubscribe', { id })
          setDevice({ ...device, id: null, filters: null, valid: false })
          announce(null)
        }
        if (next !== 'unsubscribe' || current.filters) local.setLocal(next === 'local')
        if (!admin || next === 'unsubscribe') {
          const sub = await manager?.getSubscription()
          if (sub) await sub.unsubscribe()
        }
        if (next === 'unsubscribe') setMessage('已撤销后台推送。')
      }
      if (navigator.locks) await navigator.locks.request('hunt-push', write)
      else await write()
    } catch (error) {
      const status = error instanceof Response ? error.status : 0
      if (status === 401) return requireLogin()
      if (status === 403) refresh()
      if (status === 404 || status === 410 || status === 409) setMessage('订阅已变更或失效，请重新确认。')
      else if (status === 429) setMessage('操作过于频繁，请稍后再试。')
      else if (next === 'sync') setMessage('筛选未能同步，请重试。')
      else if (next === 'off' || next === 'unsubscribe' || next === 'local') setMessage('无法更改通知方式，请检查系统权限后重试。')
      else if (typeof next === 'number') setMessage('后台测试发送失败，请稍后重试。')
      else setMessage('后台通知暂不可用，请稍后重试。')
    } finally { setAction(null) }
  }

  const different = useMemo(() => !!device?.filters && signature(device.filters) !== signature(filters),
    [device?.filters, filters])
  return { ...local, open, setOpen, device, live, denied, busy, retry, run, different,
    ready: subscribed && local.access === 'granted', filters,
    message: local.message || (action === 'sync' || pending ? '正在同步通知范围…' : busy ? '处理中…' : message) }
}

export function HuntPush({ push, admin, describe }: {
  push: PushControls; admin: boolean; describe: (filters: PushFilters) => string
}) {
  const { open, enabled, device, denied, live, ready, busy, message, different, filters } = push
  const permission = { granted: '已允许', denied: '已拒绝', default: '尚未授权', unsupported: '当前浏览器不支持' }[push.access]
  const canNotify = push.supported && !denied
  const issue = denied ? recoveryGuide()
    : device === undefined ? '正在检查后台通知…'
    : device === null ? '无法读取后台订阅，请重试。' : device.issue
  const canSubscribe = !issue && !!device?.worker
  const run = (action: Action) => void push.run(action, admin)
  const status = live && device?.filters ? `后台通知 · ${describe(device.filters)}`
    : enabled ? '仅前台通知' : device === undefined ? '检查中…'
    : device === null && canNotify ? '后台状态未知' : device?.filters ? '后台通知不可用' : '仅刷新列表，不发送通知'
  return <>
    <div className="hunt-push" id="hunt-notifications">
      {open && <div className="hunt-settings">
        <div role="status">
          <strong>系统通知权限：{permission}</strong>
          <p>当前方式：{status}{live && different && '（与本页筛选不同）'}</p>
          <p><strong>前台通知</strong>：仅在页面打开时接收。</p>
          <p><strong>后台通知</strong>：关闭页面后仍可接收。</p>
          <p>通知范围随当前筛选条件自动更新。</p>
          <p>两种通知均需系统授权。</p>
          {!!filters.world_ids.length && (!live || different) && <p>本页范围：{describe(filters)}</p>}
          {issue && <p>{issue}</p>}
          {device !== undefined && (!device?.worker || !device.publicKey) && <p>可尝试安装此网站，再从应用图标打开并开启后台通知。{' '}
            <InstallationGuide/>
          </p>}
          {message && <p>{message}</p>}
        </div>
        <fieldset disabled={busy} aria-label="狩猎通知">
          {canSubscribe && !live && <button disabled={!filters.world_ids.length} onClick={() => run('subscribe')}>开启后台通知</button>}
          {live && different && <button disabled={!filters.world_ids.length} onClick={() => run('sync')}>同步当前筛选</button>}
          {denied && <button onClick={() => push.checkPermission(true)}>重新检查权限</button>}
          {canNotify && !enabled && <button onClick={() => run('local')}>仅开启前台通知</button>}
          {issue && !denied && push.supported && device !== undefined && <button onClick={push.retry}>重试</button>}
          {(enabled || device?.filters) && <button className="hunt-revoke" onClick={() => run('off')}>关闭通知</button>}
        </fieldset>
      </div>}
    </div>
    {admin && <details className="hunt-push" onToggle={event => { if (event.currentTarget.open) push.retry() }}>
      <summary>通知测试</summary>
      <div className="hunt-test">
        <span role="status"><strong>前台通知</strong> · 系统通知权限：{permission}
          {denied && <p>{recoveryGuide()}</p>}
          {!push.supported && <p>无法发送系统通知。请尝试安装此网站，再从应用图标打开。 <InstallationGuide/></p>}
        </span>
        <fieldset disabled={busy} aria-label="前台通知测试">
          <button disabled={!canNotify} onClick={push.test}>立即测试</button>
          {denied && <button onClick={() => push.checkPermission(true)}>重新检查权限</button>}
        </fieldset>
      </div>
      <div className="hunt-test">
        <span role="status"><strong>后台通知</strong> · {denied ? '需要允许系统通知。' : issue || (ready
          ? live ? '撤销订阅也会关闭后台通知。' : '此设备仅订阅了测试通知。'
          : device?.id ? '订阅已失效，请重新订阅。' : '请先订阅测试通知。')}</span>
        <fieldset disabled={busy} aria-label="后台通知测试">
          {canSubscribe && (ready ? <>
            <button onClick={() => run(0)}>立即测试</button>
            <button onClick={() => run(15)}>15 秒后</button>
            <button onClick={() => run(60)}>60 秒后</button>
          </> : <button onClick={() => run('test-only')}>{device?.id ? '重新订阅' : '订阅后台推送'}</button>)}
          {issue && !denied && push.supported && <button onClick={push.retry}>重试</button>}
          {device?.id && <button className="hunt-revoke" onClick={() => run('unsubscribe')}>撤销订阅</button>}
        </fieldset>
      </div>
      {message && <p role="status">{message}</p>}
    </details>}
  </>
}
