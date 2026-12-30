import { useEffect, useEffectEvent, useRef } from 'react'
import type { FateFilters } from './fate'
import type { Row } from './fateData'
import { useFateStream } from './fateData'
import { clockThrottle, deferClockQueries } from './clockStream'
import { PushPanel, type usePush } from './huntPush'

type Props = {
  push: ReturnType<typeof usePush>; active: boolean
  worlds: { id: number; name: string }[]; catalog: { target_id: number; nickname: string }[]
}
type Alert = Row & { id: string; alerted_at: number; first_seen: number }

export function FateNotifications({ push, active, worlds, catalog }: Props) {
  const filters = push.localRange?.filters
  const baseline = push.localRange?.since
  const login = push.device?.login
  const { state } = useFateStream(filters?.world_ids.join(',') ?? '', login, push.enabled,
    () => request.current?.(), push.retry)
  const connected = state === 'live'
  const recheck = useEffectEvent(push.retry)
  const request = useRef<() => void>(null)
  const notify = useEffectEvent((row: Alert) => {
    const world = worlds.find(w => w.id === row.world_id)?.name ?? row.world_id
    const title = `${world} · ${row.version} ${row.nickname}`
    const line = row.instance ? `${row.instance} 线` : '分线未知'
    const point = row.x !== null && row.y !== null ? ` · X:${row.x.toFixed(1)} Y:${row.y.toFixed(1)}` : ''
    void push.notify(row.id, row.alerted_at, title, { tag: `fate:${row.id}`, body: `${row.name} · ${row.zone} · ${line}${point}` })
  })

  useEffect(() => {
    if (!push.enabled || !filters?.world_ids.length || !baseline || !login) return
    const since = baseline
    const throttle = clockThrottle()
    const headers = { 'Content-Type': 'application/json', 'X-Otter-Login': login }
    let pending = false
    let stopped = false
    let timer: number | undefined
    let controller: AbortController | undefined
    function schedule() {
      if (controller) pending = true
      else if (timer === undefined) timer = window.setTimeout(load, 80)
    }
    async function load() {
      const delay = throttle()
      if (delay) { timer = window.setTimeout(load, delay); return }
      timer = undefined
      controller = new AbortController()
      const deadline = window.setTimeout(() => controller?.abort(), 12000)
      try {
        const response = await fetch('/api/fate/alerts', {
          method: 'POST', headers, body: JSON.stringify({ ...filters, since }),
          cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: controller.signal,
        })
        if (stopped) return
        if (response.status === 401 || response.status === 403) return recheck()
        if (response.status === 429) { deferClockQueries(response); pending = true; return }
        if (!response.ok) throw response
        const data: { now: number; login: string; rows: Alert[] } = await response.json()
        if (stopped || login !== data.login) return
        // Repeat the full fresh window: a commit can arrive out of timestamp order.
        for (const row of data.rows) {
          if (!row.final || row.status !== 'active' || row.ended_at !== null || (row.progress ?? 0) >= 100 ||
              (row.ends_at !== null && row.ends_at <= data.now) || row.alerted_at <= since ||
              row.first_seen <= since || (row.started_at ?? row.first_seen) <= since ||
              row.alerted_at <= data.now - 60) continue
          notify(row)
        }
      } catch {
        if (!stopped) timer = window.setTimeout(load, 5000)
      } finally {
        window.clearTimeout(deadline)
        controller = undefined
        if (pending && !stopped) schedule()
        pending = false
      }
    }
    request.current = schedule
    schedule()
    window.addEventListener('online', schedule)
    return () => {
      stopped = true
      request.current = null
      controller?.abort()
      window.clearTimeout(timer)
      window.removeEventListener('online', schedule)
    }
  }, [filters, push.enabled, login, baseline])
  useEffect(() => {
    if (!push.enabled || connected) return
    const timer = window.setInterval(() => request.current?.(), 15000)
    return () => window.clearInterval(timer)
  }, [push.enabled, connected])

  function describe(scope: FateFilters) {
    const ids = scope.world_ids
    const first = worlds.find(w => w.id === ids[0])?.name ?? ids[0]
    const servers = ids.length === 1 ? first : `${first} 等 ${ids.length} 服`
    const targets = scope.target_ids?.map(id => catalog.find(entry => entry.target_id === id)?.nickname ?? id)
    return [servers, scope.version, targets ? targets.join('、') || '未选目标' : '全部目标',
      scope.query && `“${scope.query}”`].filter(Boolean).join(' · ')
  }

  if (!active) return null
  return <PushPanel push={push} describe={describe}/>
}
