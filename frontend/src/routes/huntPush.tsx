import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { Bell, BellRing, RefreshCw } from 'lucide-react'
import { Button } from '../components/ui/button'
import { notificationWorker } from '../pwa'
import { askWorker, useNotifications } from './huntNotifications'

export type PushFilters = {
  world_ids: number[]; version?: string; source?: string; query?: string; favorites?: string[]; target_ids?: number[]
}
type Scope = 'filters' | 'fate_filters'
type Session = Record<Scope, PushFilters | null> & { publicKey: string | null; id: string | null; login: string; now: number }
type Range = { filters: PushFilters; since: number }
type Local = Partial<Record<Scope, Range>>
type Device = Session & { checked: number; manager?: PushManager; worker?: ServiceWorker; fateWorker?: boolean; valid: boolean; issue?: string }
type Action = 'subscribe' | 'test-only' | 'local' | 'off' | 'unsubscribe' | 'sync' | 0 | 15 | 60
type PushControls = {
  device?: Device | null; filters: PushFilters; saved?: PushFilters | null; scope: Scope
  message: string; different: boolean; selected: boolean; shared: boolean; background: boolean
  open: boolean; enabled: boolean; denied: boolean; supported: boolean; live: boolean; ready: boolean; busy: boolean
  access: NotificationPermission | 'unsupported'; test: () => Promise<void>
  checkPermission: (manual?: boolean) => void
  retry: () => void; run: (action: Action) => Promise<void>
}
const unsupported = '当前浏览器不支持后台通知。'
const changed = 'hunt-push-change'
let memory: { login: string; local: Local } | undefined

function preferences(login?: string): Local {
  if (login) {
    try {
      const value = JSON.parse(localStorage.getItem('otter-push-local') ?? 'null')
      if (value?.login === login) {
        const ranges: Local = {}
        for (const scope of ['filters', 'fate_filters'] as const) {
          const range = value[scope]
          if (Array.isArray(range?.filters?.world_ids) && range.filters.world_ids.length &&
              Number.isSafeInteger(range.since)) ranges[scope] = range
        }
        return ranges
      }
    } catch { if (memory?.login === login) return memory.local }
  }
  return {}
}

function saveLocal(login: string, local: Local) {
  memory = { login, local }
  try { localStorage.setItem('otter-push-local', JSON.stringify({ login, ...local })) } catch { /* Tab only. */ }
}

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
  const state = { ...await session(), checked: performance.now() }
  const unavailable = { ...state, valid: false, issue: unsupported }
  if (!('serviceWorker' in navigator) || !('Notification' in window)) return unavailable
  try {
    const registration = await notificationWorker()
    const manager = registration.pushManager
    if (!manager) return unavailable
    // Do not opt into FATE while a hunt-only worker is still active.
    const worker = registration.active
    const fateWorker = !!worker && !!await askWorker(worker, 'FATE_PUSH_READY')
    if (!worker || (!fateWorker && !await askWorker(worker, 'HUNT_PUSH_READY'))) {
      return { ...unavailable, manager, issue: '请先点击“刷新更新”，或关闭本站所有页面后重新打开，再开启后台通知。' }
    }
    const current = await manager.getSubscription()
    return { ...state, manager, worker, fateWorker, valid: !!(state.publicKey && current && valid(current, state.publicKey)),
      issue: state.publicKey ? undefined : '后台通知尚未配置。' }
  } catch { return unavailable }
}

function serverNow(device: Device) {
  return device.now + Math.floor((performance.now() - device.checked) / 1000)
}

function signature(filters: PushFilters) {
  return JSON.stringify([[...filters.world_ids].sort((a, b) => a - b), filters.version, filters.source,
    filters.query || undefined, filters.favorites?.slice().sort(), filters.target_ids?.slice().sort((a, b) => a - b)])
}

let checking: Promise<Device> | undefined

function announce(id: string | null) {
  checking = undefined
  window.dispatchEvent(new Event(changed))
  try {
    // Older tabs only consume the subscription id, never the endpoint or keys.
    if (id) localStorage.setItem('hunt-push-id', id)
    else localStorage.removeItem('hunt-push-id')
    localStorage.setItem(changed, crypto.randomUUID())
  } catch { /* Recheck on focus when storage is unavailable. */ }
}

export function usePush(scope: Scope, filters: PushFilters, active: boolean, requireLogin: () => void, refresh?: () => void) {
  const other = scope === 'filters' ? 'fate_filters' : 'filters'
  const [device, setDevice] = useState<Device | null>()
  const [revision, recheck] = useState(0)
  const [action, setAction] = useState<Action | null>(null)
  const [message, setMessage] = useState('')
  const [pending, setPending] = useState<{ id?: string; filters: PushFilters }>()
  const latest = useRef(filters)
  const [open, setOpen] = useState(false)
  const subscribed = !!(device?.id && device.valid)
  const background = !!(device?.filters || device?.fate_filters)
  const localScopes = useMemo(() => preferences(device?.login), [device?.login, revision])
  const localRange = !background ? localScopes[scope] : undefined
  const selected = background ? !!device?.[scope] : !!localRange
  const shared = background ? !!device?.[other] : !!localScopes[other]
  const fate = scope === 'fate_filters'
  const capable = !fate || !!device?.fateWorker
  const worker = capable ? device?.worker : undefined
  const local = useNotifications(fate ? 'fate' : 'hunt', !!localRange &&
    (capable || (!device?.worker && platform() === 'desktop')), worker)
  const live = subscribed && capable && !!device[scope] && local.access === 'granted'
  const denied = local.access === 'denied'
  const busy = action !== null || local.asking
  const retry = () => recheck(n => n + 1)
  const refreshClock = useEffectEvent(() => refresh?.())
  const mounted = useRef(false)

  useEffect(() => {
    mounted.current = true
    function sync(event: StorageEvent) {
      if (event.key === 'otter-signed-in' || event.key === 'otter-session-change') {
        setDevice(undefined)
        setPending(undefined)
        refreshClock()
      } else if (event.key !== changed && event.key !== 'hunt-push-id' && event.key !== null) return
      checking = undefined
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
    window.addEventListener(changed, retry, options)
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
    const request = checking ??= inspect()
    request.then(next => {
      if (stopped) return
      setDevice(next)
      setPending(draft => {
        if (!draft || (draft.id && draft.id !== next.id)) return undefined
        if (next[scope] && next.id) return { ...draft, id: next.id }
        return !draft.id && preferences(next.login)[scope] ? draft : undefined
      })
    }).catch(error => {
      if (stopped) return
      if (error instanceof Response && error.status === 401) return requireLogin()
      setDevice(previous => previous ?? null)
    }).finally(() => { if (checking === request) checking = undefined })
    return () => { stopped = true }
  }, [active, local.access, revision, action, requireLogin, scope])

  // Neither resolving default worlds nor navigating between clocks is a filter edit.
  const key = useMemo(() => signature(filters), [filters])
  const previous = useRef({ key, ready: !!filters.world_ids.length })
  useEffect(() => {
    latest.current = filters
    const edited = previous.current.key !== key && previous.current.ready && filters.world_ids.length
    previous.current = { key, ready: !!filters.world_ids.length }
    if (active && edited) setPending({ id: device?.[scope] ? device.id ?? undefined : undefined, filters })
  }, [scope, key, filters, device, active])

  useEffect(() => {
    if (!pending || pending.id || !device || busy) return
    setPending(undefined)
    if (localRange) {
      const prefs = preferences(device.login)
      if (prefs[scope]) {
        saveLocal(device.login, { ...prefs, [scope]: { filters: pending.filters, since: serverNow(device) } })
        announce(device.id)
      }
    }
  }, [pending, device, busy, localRange, scope])

  const sync = useEffectEvent(() => { void run('sync', pending?.filters) })
  useEffect(() => {
    if (!pending || busy || !live || pending.id !== device?.id) return
    const timer = window.setTimeout(sync, 400)
    return () => window.clearTimeout(timer)
  }, [pending, busy, live, device?.id])

  async function run(next: Action, range = filters) {
    if (busy || !device) return
    setMessage('')
    local.clearMessage()
    setAction(next)
    const { id, login, manager, publicKey, worker } = device
    const enable = next === 'subscribe' || next === 'test-only'
    try {
      if (enable || next === 'local') {
        const access = await local.requestAccess()
        if (access === 'denied') return
        if (access !== 'granted') return setMessage('尚未允许通知，请重新点击开启。')
      }
      async function write() {
        if (next === 'sync') setPending(undefined)
        const current = await session()
        if (!mounted.current || current.id !== id || current.login !== login || current.publicKey !== publicKey) {
          return setMessage('登录或订阅已变更，请确认当前状态后重试。')
        }
        if (next === 'sync') {
          if (!id || !live || !current[scope] || !range.world_ids.length) return
          await api('filters', { id, [scope]: range, if_active: true })
          announce(id)
          return
        }
        if (typeof next === 'number') {
          const sub = await manager?.getSubscription()
          if (!id || !publicKey || Notification.permission !== 'granted' || !sub || !valid(sub, publicKey)) {
            return setMessage('订阅已失效，请重新订阅。')
          }
          const result = await api('test', { id, delay: next })
          if (result.status !== 202) throw result
          return setMessage(next ? `已提交测试，将在 ${next} 秒后发送。` : '已提交即时测试，请查看系统通知。')
        }
        const prefs = preferences(login)
        const bg = !!(current.filters || current.fate_filters)
        if (bg !== background || !!current[scope] !== !!device?.[scope] || !!current[other] !== !!device?.[other] ||
            (!bg && (!!prefs[scope] !== selected || !!prefs[other] !== shared))) {
          return setMessage('通知方式已变更，请重新确认。')
        }
        if (enable) {
          if (!manager || !publicKey || !worker || (next === 'subscribe' && !filters.world_ids.length)) return
          const scopes: Partial<Record<Scope, PushFilters>> = {}
          if (next === 'subscribe') {
            scopes[scope] = filters
            if (!bg && shared) {
              const range = prefs[other]?.filters
              if (!selected || !range?.world_ids.length || !device?.fateWorker) return setMessage('另一页的通知范围尚未就绪，请稍后重试。')
              scopes[other] = range
            }
          }
          const existing = await manager.getSubscription()
          if (existing && !valid(existing, publicKey)) await existing.unsubscribe()
          const sub = await manager.subscribe({ userVisibleOnly: true, applicationServerKey: publicKey })
          if (!mounted.current) return
          const { endpoint, keys } = sub.toJSON()
          const result = await api('subscribe', { login, endpoint, keys, ...scopes })
          const registered = (await result.json()).id
          if (next === 'subscribe') {
            saveLocal(login, {})
            if (signature(latest.current) !== key) setPending({ id: registered, filters: latest.current })
          } else setMessage('已订阅此设备。延时测试时可切到后台或锁屏。')
          announce(registered)
          return
        }
        setPending(undefined)
        if (next === 'unsubscribe') {
          if (!id || bg) return
          await api('unsubscribe', { id })
          setMessage('已撤销测试订阅。')
        } else if (!bg) {
          saveLocal(login, { ...prefs, [scope]: next === 'local' ? { filters: latest.current, since: current.now } : undefined })
          announce(id)
          return
        } else {
          if (!id || !current[scope]) return
          // A mode switch affects both opted-in scopes in one transaction; disabling affects only this one.
          const both = next === 'local' && shared
          await api('filters', { id, [scope]: null, ...(both && { [other]: null }), remove_if_idle: true, if_active: true })
          if (next === 'local') {
            const ranges: Local = { [scope]: { filters: latest.current, since: current.now } }
            if (both && current[other]) ranges[other] = { filters: current[other], since: current.now }
            saveLocal(login, ranges)
          }
        }
        const after = await session()
        announce(after.id)
        if (!after.id && after.login === login) {
          const sub = await manager?.getSubscription()
          if (sub) await sub.unsubscribe()
        }
      }
      if (navigator.locks) await navigator.locks.request('hunt-push', write)
      else await write()
    } catch (error) {
      const status = error instanceof Response ? error.status : 0
      if (status === 401) return requireLogin()
      if (status === 403) refresh?.()
      if (status === 404 || status === 410 || status === 409) setMessage('订阅已变更或失效，请重新确认。')
      else if (status === 429) setMessage('操作过于频繁，请稍后再试。')
      else if (next === 'sync') setMessage('筛选未能同步，请重试。')
      else if (next === 'off' || next === 'unsubscribe' || next === 'local') setMessage('无法更改通知方式，请检查系统权限后重试。')
      else if (typeof next === 'number') setMessage('后台测试发送失败，请稍后重试。')
      else setMessage('后台通知暂不可用，请稍后重试。')
    } finally { setAction(null) }
  }

  const saved = device?.[scope] ?? localRange?.filters
  const different = useMemo(() => !!saved && signature(saved) !== key, [saved, key])
  return { ...local, localRange, open, setOpen, device, live, denied, busy, retry, run, different, selected, shared, background,
    ready: subscribed && local.access === 'granted', filters, saved, scope,
    message: local.message || (action === 'sync' || (pending && live) ? '正在同步通知范围…' : busy ? '处理中…' : message) }
}

export function ClockActions({ push, busy, refresh, children }: {
  push: ReturnType<typeof usePush>; busy: boolean; refresh: () => void; children: React.ReactNode
}) {
  const fate = push.scope === 'fate_filters'
  const on = push.enabled || push.live
  return <div className="hunt-sync">
    {children}
    <Button variant="ghost" className="hunt-alerts" aria-pressed={on} aria-expanded={push.open}
      aria-controls={fate ? 'fate-notifications' : 'hunt-notifications'} onClick={() => push.setOpen(!push.open)}
      title={`设置前台或后台${fate ? '特殊 FATE' : '狩猎'}通知`}>
      {on ? <BellRing size={16}/> : <Bell size={16}/>}通知
    </Button>
    <Button variant="ghost" disabled={busy} aria-busy={busy} onClick={refresh} title="立即刷新" aria-label="立即刷新">
      <RefreshCw size={15}/>{busy ? '刷新中…' : '立即刷新'}
    </Button>
  </div>
}

export function PushPanel({ push, admin = false, describe }: {
  push: PushControls; admin?: boolean; describe: (filters: PushFilters) => string
}) {
  const { open, enabled, device, denied, live, ready, busy, message, different, filters, saved, scope,
    selected, shared, background } = push
  const fate = scope === 'fate_filters'
  const label = fate ? '特殊 FATE ' : '狩猎'
  const other = fate ? '狩猎' : '特殊 FATE '
  const permission = { granted: '已允许', denied: '已拒绝', default: '尚未授权', unsupported: '当前浏览器不支持' }[push.access]
  const canNotify = push.supported && !denied && (!fate || device?.fateWorker ||
    (!device?.worker && platform() === 'desktop'))
  const issue = device === undefined ? '正在检查后台通知…'
    : device === null ? '无法读取后台订阅，请重试。'
    : denied ? recoveryGuide()
    : fate && device.worker && !device.fateWorker ? '请刷新更新后开启特殊 FATE 通知。' : device.issue
  const canSubscribe = !issue && !!device?.worker
  const run = (action: Action) => void push.run(action)
  const receiving = live || enabled
  const status = live ? '后台通知' : enabled ? '前台通知' : device === undefined ? '检查中…'
    : device === null ? '后台状态未知' : selected ? '通知不可用' : '仅刷新列表，不发送通知'
  const switchLabel = shared && selected ? '两类一起改为' : selected ? '改为' : '开启'
  return <>
    <div className="hunt-push" id={fate ? 'fate-notifications' : 'hunt-notifications'}>
      {open && <div className="hunt-settings">
        <div className="hunt-push-info">
          <div role="status">
            <div className="hunt-push-state">
              <strong>当前方式：{status}</strong>
              <span>系统通知权限：{permission}</span>
            </div>
            {receiving && saved && <p>通知范围：{describe(saved)}
              {different && <span className="hunt-push-warning">（与本页实时筛选不同）</span>}
            </p>}
            {!!filters.world_ids.length && (!receiving || different) && <p>实时筛选：{describe(filters)}</p>}
            {shared && <p>{other}已开启{background ? '后台' : '前台'}通知。两类共用通知方式，可单独关闭。</p>}
            {issue && <p className="hunt-push-warning">{issue}</p>}
          </div>
          {device !== undefined && (!device?.worker || !device.publicKey) && <p>可尝试安装此网站，再从应用图标打开并开启后台通知。{' '}
            <InstallationGuide/>
          </p>}
          <p className="hunt-push-help">前台通知仅在页面打开时接收，后台通知在关闭页面后仍可接收。通知范围随本页实时筛选更新。</p>
          {message && <p role="status">{message}</p>}
        </div>
        <fieldset disabled={busy} aria-busy={busy} aria-label={`${label}通知`}>
          {receiving && different && <Button variant="primary" disabled={!filters.world_ids.length}
            onClick={() => run(live ? 'sync' : 'local')}>同步当前筛选</Button>}
          {canSubscribe && !live && (selected || !shared || background) &&
            <Button disabled={!filters.world_ids.length} onClick={() => run('subscribe')}>{saved && !enabled ? '重新开启' : switchLabel}后台通知</Button>}
          {denied && <Button onClick={() => push.checkPermission(true)}>重新检查权限</Button>}
          {device && canNotify && !enabled && (selected || !shared || !background) &&
            <Button disabled={!filters.world_ids.length} onClick={() => run('local')}>{switchLabel}前台通知</Button>}
          {issue && !denied && push.supported && device !== undefined && <Button onClick={push.retry}>重试</Button>}
          {selected && <Button variant="destructive" onClick={() => run('off')}>关闭{label}通知</Button>}
        </fieldset>
      </div>}
    </div>
    {admin && <details className="hunt-push" onToggle={event => { if (event.currentTarget.open) push.retry() }}>
      <summary>通知测试</summary>
      <div className="hunt-test">
        <div className="hunt-push-info" role="status"><strong>前台通知</strong> · 系统通知权限：{permission}
          {denied && <p className="hunt-push-warning">{recoveryGuide()}</p>}
          {!push.supported && <p>无法发送系统通知。请尝试安装此网站，再从应用图标打开。 <InstallationGuide/></p>}
        </div>
        <fieldset disabled={busy} aria-busy={busy} aria-label="前台通知测试">
          <Button disabled={!canNotify} onClick={push.test}>立即测试</Button>
          {denied && <Button onClick={() => push.checkPermission(true)}>重新检查权限</Button>}
        </fieldset>
      </div>
      <div className="hunt-test">
        <div className="hunt-push-info" role="status"><strong>后台通知</strong> · {denied ? '需要允许系统通知。' : issue || (ready
          ? background ? '测试与后台通知共用设备。关闭两类后台通知后可撤销测试订阅。' : '此设备仅订阅了测试通知。'
          : device?.id ? '订阅已失效，请重新订阅。' : '请先订阅测试通知。')}</div>
        <fieldset disabled={busy} aria-busy={busy} aria-label="后台通知测试">
          {canSubscribe && (ready ? <>
            <Button onClick={() => run(0)}>立即测试</Button>
            <Button onClick={() => run(15)}>15 秒后</Button>
            <Button onClick={() => run(60)}>60 秒后</Button>
          </> : !background && <Button onClick={() => run('test-only')}>{device?.id ? '重新订阅' : '订阅后台推送'}</Button>)}
          {issue && !denied && push.supported && <Button onClick={push.retry}>重试</Button>}
          {device?.id && !background && <Button variant="destructive" onClick={() => run('unsubscribe')}>撤销测试订阅</Button>}
        </fieldset>
      </div>
      {message && <p role="status">{message}</p>}
    </details>}
  </>
}
