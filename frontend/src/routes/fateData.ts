import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react'
import { clockThrottle, deferClockQueries, watchClock, type StreamState, type Delta } from './clockStream'
import type { World } from './huntWorlds'

export type View = 'clock' | 'active' | 'history'
export type Entry = {
  fate_id: number; target_id: number; nickname: string; name: string; version: string
  final: boolean; zone: string; trigger: string; window_min: number | null; window_max: number | null
}
export type Row = Entry & {
  world_id: number; instance: number; id: string | null; first_seen: number | null; last_seen: number | null
  started_at: number | null; ends_at: number | null; ended_at: number | null; progress: number | null
  status: 'active' | 'completed' | 'failed' | 'unknown'; source: string; x: number | null; y: number | null
  last_completed: number | null; window_start: number | null; window_end: number | null
}
export type Snapshot = {
  now: number; worlds: World[]; world_ids: number[]; catalog: Entry[]; rows: Row[]; total: number
  next_expiry: number | null
}
export function expires(row: Row) {
  return row.ends_at ?? (row.last_seen == null ? null : row.last_seen + 900)
}

// A paged view may reuse a delta only if membership, ordering and expiry cannot change.
export function useFateStream(worlds: string, login: string | undefined, enabled: boolean,
  update: (delta?: Delta) => void, recheck: () => void) {
  const [state, setState] = useState<StreamState>('connecting')
  const reload = useEffectEvent(update)
  const check = useEffectEvent(recheck)
  useEffect(() => {
    if (!enabled || !login || !worlds) { setState('failed'); return }
    return watchClock(worlds, login, signal => {
      if (signal === 'unauthorized') { setState('failed'); check(); return }
      if (typeof signal === 'object') {
        setState('live')
        reload(signal.type === 'delta' ? signal : undefined)
      } else if (signal === 'reset' || signal === 'update') reload()
      else {
        setState(signal)
        if (signal !== 'live') return
        reload()
      }
    }, 'fate')
  }, [worlds, login, enabled])
  return { state }
}

export function useSnapshot(body: string, enabled: boolean, requireLogin: () => void, once = false) {
  const [snapshot, setSnapshot] = useState<{ body: string; data: Snapshot; offset: number }>()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const request = useRef<() => void>(null)
  const refresh = useCallback(() => request.current?.(), [])
  useEffect(() => {
    if (!enabled) return
    const throttle = clockThrottle()
    let stopped = false
    let pending = false
    let controller: AbortController | undefined
    let timer: number | undefined
    let retry: number
    let expiry: number
    setError('')
    setBusy(true)
    // Coalesce a burst without postponing indefinitely or losing an in-flight update.
    function schedule() {
      if (controller) pending = true
      else if (timer === undefined) timer = window.setTimeout(load, 120)
    }
    async function load() {
      const delay = throttle()
      if (delay) { timer = window.setTimeout(load, delay); return }
      timer = undefined
      window.clearTimeout(retry)
      setBusy(true)
      controller = new AbortController()
      const deadline = window.setTimeout(() => controller?.abort(), 12000)
      try {
        const response = await fetch('/api/fate', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body,
          cache: 'no-store', signal: controller.signal,
        })
        if (stopped) return
        if (response.status === 401) return requireLogin()
        if (response.status === 429) { deferClockQueries(response); pending = true; return }
        if (!response.ok) throw new Error()
        const data: Snapshot = await response.json()
        if (stopped) return
        const offset = data.now * 1000 - performance.now()
        setSnapshot({ body, data, offset })
        setError('')
        if (once) {
          window.removeEventListener('online', schedule)
          pending = false
        } else {
          window.clearTimeout(expiry)
          // A different page can expire first and shift the current slice.
          if (data.next_expiry != null) expiry = window.setTimeout(schedule, Math.max(1, data.next_expiry - data.now) * 1000)
        }
      } catch {
        if (stopped) return
        setError(controller.signal.aborted ? '读取特殊 FATE 超时。' : '无法读取特殊 FATE，请稍后重试。')
        retry = window.setTimeout(schedule, 30000)
      } finally {
        window.clearTimeout(deadline)
        controller = undefined
        if (!stopped) {
          setBusy(false)
          if (pending) schedule()
          pending = false
        }
      }
    }
    request.current = schedule
    timer = window.setTimeout(load, 0)
    window.addEventListener('online', schedule)
    return () => {
      stopped = true
      request.current = null
      window.removeEventListener('online', schedule)
      controller?.abort()
      window.clearTimeout(timer)
      window.clearTimeout(retry)
      window.clearTimeout(expiry)
    }
  }, [body, enabled, requireLogin, once])
  function update(delta?: Delta) {
    if (!enabled) return
    if (!delta || busy || snapshot?.body !== body || delta.remove.length) return refresh()
    const replacements = new Map<string, Row>()
    for (const target of delta.upsert) {
      const next = target as unknown as Row
      const old = snapshot.data.rows.find(row => row.id === target.id)
      if (!old || next.status !== old.status || next.instance !== old.instance || next.zone !== old.zone ||
          next.last_completed !== old.last_completed || next.ends_at !== old.ends_at ||
          next.fate_id !== old.fate_id || next.world_id !== old.world_id) return refresh()
      replacements.set(target.id, next)
    }
    if (!replacements.size) return
    // Multiple frames can arrive in a single read before React renders again.
    setSnapshot(current => {
      if (!current || current.body !== body) return current
      const rows = current.data.rows.map(row => (row.id && replacements.get(row.id)) || row)
      return { ...current, data: { ...current.data, rows } }
    })
  }
  return { snapshot: snapshot?.body === body ? snapshot : undefined, busy, error, refresh, update }
}
