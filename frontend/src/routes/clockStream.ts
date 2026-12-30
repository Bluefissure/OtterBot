export type StreamState = 'connecting' | 'live' | 'retrying' | 'failed'
type Signal = StreamState | 'update' | 'unauthorized'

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

// EventSource hides HTTP status and Retry-After. Read the server's named SSE frames
// directly; data lines, comments (15s heartbeats) and partial frames are never relayed.
async function readStream(worlds: string, login: string | null, request: AbortController,
  emit: (signal: Signal) => void) {
  const headers = new Headers({ Accept: 'text/event-stream' })
  if (login) headers.set('X-Otter-Login', login)
  const response = await fetch(`/api/hunt/events?world_id=${worlds}`, {
    headers, cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: request.signal,
  })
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
        if (event === 'ready') emit('live')
        if (event === 'update') emit('update')
      }
      if (buffer.length > 4096) return
    }
  } finally {
    window.clearTimeout(timeout)
  }
}

export function watchClock(ids: string, login: string | null, receive: (signal: Signal) => void) {
  if (!window.ReadableStream) {
    receive('failed')
    return
  }
  login = login?.trim() || null
  const worlds = ids.split(',').sort().join(',')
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
    let state: StreamState = 'connecting'
    function apply(value: Signal) {
      if (signal.aborted || state === value) return
      if (value !== 'update' && value !== 'unauthorized') state = value
      receive(value)
      if (value === 'unauthorized') close()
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
        await readStream(worlds, login, attempt, value => {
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
      if (state === 'live' && Date.now() - started >= 30000) failures = 0
      const backoff = Math.min(60000, 2000 * 2 ** Math.min(failures++, 5))
      retry = Math.max(limitedUntil, Date.now() + backoff * (0.75 + Math.random() * 0.25))
      publish(failures >= 3 ? 'failed' : 'retrying')
      timer = window.setTimeout(connect, Math.min(retry - Date.now(), 2 ** 31 - 1))
    }
    function lead() {
      if (signal.aborted) return
      leader = true
      publish('connecting')
      void connect()
      if (channel) return new Promise<void>(resolve => signal.addEventListener('abort', () => resolve(), { once: true }))
    }
    async function join() {
      if (login) {
        try {
          if (!navigator.locks || !window.BroadcastChannel || !crypto.subtle) return void lead()
          const bytes = new TextEncoder().encode(`hunt:${worlds}:${login}`)
          const digest = await crypto.subtle.digest('SHA-256', bytes)
          if (signal.aborted) return
          const key = `clock:${btoa(String.fromCharCode(...new Uint8Array(digest)))}`
          channel = new BroadcastChannel(key)
          channel.onmessage = ({ data }) => {
            if (leader) {
              if (data === 'hello') channel?.postMessage({ value: state, retry })
            } else if (['live', 'connecting', 'retrying', 'failed', 'update', 'unauthorized'].includes(data?.value)) {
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
    receive('connecting')
    void join()
  }
  function suspend() { stop?.() }
  function close() {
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
  start()
  return close
}
