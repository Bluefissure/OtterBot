import type { Target } from './clockStore'

export type StreamState = 'connecting' | 'live' | 'retrying' | 'failed'
export type Ready = { type: 'ready'; protocol: 2; epoch: string; revisions: Record<string, number> }
export type Delta = {
  type: 'delta'; epoch: string; world_id: number; from_revision: number; revision: number
  now_ms: number; upsert: Target[]; remove: string[]; next_expiry: number | null
  maintenance: number | null; versions: string[]
}
export type Signal = StreamState | 'update' | 'unauthorized' | 'reset' | Ready | Delta
type State = StreamState | Ready
type Listener = (signal: Signal) => void

function revision(value: unknown) {
  return Number.isSafeInteger(value) && Number(value) >= 0
}

function parse(event: string, frame: string, worlds: string): Ready | Delta | 'live' | 'reset' {
  const data = /^data: *(.*)$/m.exec(frame)?.[1]?.trim()
  if (event === 'ready' && (!data || data === '1')) return 'live'
  if (!data) return 'reset'
  let value
  try { value = JSON.parse(data) } catch { return 'reset' }
  if (event === 'ready' && (value?.protocol === 1 || data === '{}')) return 'live'
  if (typeof value?.epoch !== 'string' || !value.epoch) return 'reset'
  if (event === 'ready') {
    const revisions = value.revisions
    if (value.protocol !== 2 || !revisions || Array.isArray(revisions) ||
      !worlds.split(',').every(id => revision(revisions[id]))) return 'reset'
  } else {
    if (!Number.isSafeInteger(value.world_id) || !revision(value.from_revision) ||
      !revision(value.revision) || value.revision <= value.from_revision || !Number.isFinite(value.now_ms) ||
      !Array.isArray(value.upsert) || !value.upsert.every((target: Target) =>
        typeof target?.id === 'string' && target.id && target.world_id === value.world_id) ||
      !Array.isArray(value.remove) || !value.remove.every((id: unknown) => typeof id === 'string') ||
      !Array.isArray(value.versions) || !value.versions.every((v: unknown) => typeof v === 'string') ||
      !(value.next_expiry === null || Number.isFinite(value.next_expiry)) ||
      !(value.maintenance === null || Number.isFinite(value.maintenance))) return 'reset'
  }
  value.type = event
  return value
}

function retryAt(response: Response) {
  const value = response.headers.get('Retry-After')?.trim() ?? ''
  const now = Date.now()
  const deadline = /^\d+$/.test(value) ? now + Number(value) * 1000 : Date.parse(value)
  return Math.max(now + 1000, Number.isFinite(deadline) ? deadline : now + 30000)
}

// A 429 survives pending invalidations, filter edits and route changes within the tab.
let queriesAfter = 0
export function deferClockQueries(response: Response) {
  queriesAfter = Math.max(queriesAfter, retryAt(response))
}

export function clockThrottle() {
  let next = 0
  return () => {
    const now = Date.now()
    const delay = Math.max(queriesAfter, next) - now
    if (delay > 0) return Math.min(delay, 2 ** 31 - 1)
    // Allow one prompt ready catch-up. Three sustained loaders stay below 60/min.
    next = now + (next ? 3500 : 500)
    return 0
  }
}

let limitedUntil = 0

// EventSource hides HTTP status and Retry-After and cannot set the login header.
type Clock = 'hunt' | 'fate'
async function readStream(clock: Clock, worlds: string, login: string | null, request: AbortController,
  emit: (signal: Signal) => void) {
  const headers = new Headers({ Accept: 'text/event-stream', 'X-Otter-Stream': '2' })
  if (login) headers.set('X-Otter-Login', login)
  const response = await fetch(`/api/${clock}/events?world_id=${worlds}`, {
    headers, cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: request.signal,
  })
  if (request.signal.aborted) return
  if (response.status === 401) return emit('unauthorized')
  if (response.status === 429) limitedUntil = retryAt(response)
  if (!response.ok || !response.body || !/^text\/event-stream(?:;|$)/i.test(response.headers.get('Content-Type') ?? '')) return
  const decoder = new TextDecoder()
  const reader = response.body.getReader()
  let buffer = ''
  let timeout: number | undefined
  try {
    while (!request.signal.aborted) {
      timeout = window.setTimeout(() => request.abort(), 45000)
      const { value, done } = await reader.read()
      window.clearTimeout(timeout)
      if (done || request.signal.aborted) return
      buffer += decoder.decode(value, { stream: true })
      let end: RegExpExecArray | null
      while ((end = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, end.index)
        buffer = buffer.slice(end.index + end[0].length)
        const event = /^event: *(\w+)\r?$/m.exec(frame)?.[1]
        if (event === 'unauthorized') return emit(event)
        if (event === 'ready' || event === 'delta') {
          const value = parse(event, frame, worlds)
          emit(value)
          if (value === 'reset') return
        } else if (event === 'update' || event === 'reset') emit(event)
        if (request.signal.aborted) return
      }
      if (buffer.length > 8 * 1024 * 1024) return emit('reset')
    }
  } finally {
    window.clearTimeout(timeout)
  }
}

const streams = new Map<string, (listener: Listener) => () => void>()

export function watchClock(ids: string, login: string | null, receive: Listener, clock: Clock = 'hunt') {
  if (!window.ReadableStream) {
    receive('failed')
    return () => {}
  }
  login = login?.trim() || null
  const worlds = [...new Set(ids.split(','))].sort().join(',')
  const key = JSON.stringify([clock, login, worlds])
  const subscribe = streams.get(key) ?? createStream(clock, key, worlds, login)
  return subscribe(receive)
}

function createStream(clock: Clock, key: string, worlds: string, login: string | null) {
  const listeners = new Set<Listener>()
  let state: State = 'connecting'
  function subscribe(receive: Listener) {
    const listener: Listener = value => receive(value)
    listeners.add(listener)
    receive(state)
    return () => {
      if (listeners.delete(listener) && !listeners.size) close()
    }
  }
  let stop: (() => void) | undefined
  let retry = 0
  let failures = 0
  function start() {
    if (stop) return
    const lifetime = new AbortController()
    const { signal } = lifetime
    let channel: BroadcastChannel | undefined
    let request: AbortController | undefined
    let timer: number | undefined
    let leader = false
    function apply(value: Signal) {
      if (signal.aborted || state === value) return
      if (typeof value === 'object' && value.type === 'delta') {
        const id = value.world_id
        if (typeof state !== 'object' || state.epoch !== value.epoch || !Object.hasOwn(state.revisions, id)) {
          value = 'reset'
        } else {
          const previous = state.revisions[id]
          state = { ...state, revisions: { ...state.revisions, [id]: value.revision } }
          if (previous !== value.from_revision) value = 'reset'
        }
      } else if (value !== 'update' && value !== 'reset' && value !== 'unauthorized') state = value
      if (value === 'unauthorized') close()
      for (const listener of listeners) listener(value)
    }
    function publish(value: Signal) {
      if (signal.aborted) return
      channel?.postMessage({ value, retry })
      apply(value)
    }
    async function connect() {
      const delay = Math.max(retry, limitedUntil) - Date.now()
      if (delay > 0) {
        timer = window.setTimeout(connect, Math.min(delay, 2 ** 31 - 1))
        return
      }
      const started = Date.now()
      const attempt = request = new AbortController()
      const deadline = window.setTimeout(() => attempt.abort(), 15000)
      try {
        await readStream(clock, worlds, login, attempt, value => {
          window.clearTimeout(deadline)
          publish(value)
        })
      } catch { /* Network failures and heartbeat timeouts use the same bounded retry. */ }
      finally {
        window.clearTimeout(deadline)
        attempt.abort()
      }
      if (signal.aborted) return
      // A proxy that repeatedly drops just after ready must not reset the backoff.
      if ((state === 'live' || typeof state === 'object') && Date.now() - started >= 30000) failures = 0
      const backoff = Math.min(60000, 2000 * 2 ** Math.min(failures++, 5))
      retry = Math.max(limitedUntil, Date.now() + backoff * (0.75 + Math.random() * 0.25))
      publish(failures >= 3 ? 'failed' : 'retrying')
      if (!signal.aborted) timer = window.setTimeout(connect, Math.min(retry - Date.now(), 2 ** 31 - 1))
    }
    function lead() {
      if (signal.aborted) return
      leader = true
      publish('connecting')
      if (signal.aborted) return
      void connect()
      if (channel) return new Promise<void>(resolve => signal.addEventListener('abort', () => resolve(), { once: true }))
    }
    async function join() {
      if (login) {
        try {
          if (!navigator.locks || !window.BroadcastChannel || !crypto.subtle) return void lead()
          // A v1 follower cannot understand deltas and would silently stop refreshing.
          const bytes = new TextEncoder().encode(`${clock}:v2:${worlds}:${login}`)
          const digest = await crypto.subtle.digest('SHA-256', bytes)
          if (signal.aborted) return
          const key = `clock:${btoa(String.fromCharCode(...new Uint8Array(digest)))}`
          channel = new BroadcastChannel(key)
          channel.onmessage = ({ data }) => {
            if (signal.aborted) return
            if (leader) {
              if (data === 'hello') channel?.postMessage({ value: state, retry, greeting: true })
            } else if ((!data?.greeting || state === 'connecting') &&
              (['live', 'connecting', 'retrying', 'failed', 'update', 'reset', 'unauthorized'].includes(data?.value) ||
                data?.value?.type === 'ready' || data?.value?.type === 'delta')) {
              if (Number.isFinite(data.retry)) retry = data.retry
              apply(data.value)
            }
          }
          channel.postMessage('hello')
          // Queue rather than poll. Closing/crashing the owner grants the next visible or background listener the lock.
          await navigator.locks.request(key, { signal }, lead)
          return
        } catch {
          if (signal.aborted) return
          channel?.close()
          channel = undefined
        }
      }
      void lead()
    }
    stop = () => {
      request?.abort()
      window.clearTimeout(timer)
      channel?.close()
      lifetime.abort()
      stop = undefined
    }
    apply('connecting')
    if (!signal.aborted) void join()
  }
  function suspend() { stop?.() }
  function close() {
    if (streams.get(key) !== subscribe) return
    streams.delete(key)
    suspend()
    window.removeEventListener('pagehide', suspend)
    window.removeEventListener('pageshow', start)
    document.removeEventListener('freeze', suspend)
    document.removeEventListener('resume', start)
  }
  window.addEventListener('pagehide', suspend)
  window.addEventListener('pageshow', start)
  document.addEventListener('freeze', suspend)
  document.addEventListener('resume', start)
  streams.set(key, subscribe)
  start()
  return subscribe
}
