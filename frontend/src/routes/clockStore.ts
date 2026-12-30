import type { Delta, Ready } from './clockStream'
import type { PushFilters } from './huntPush'
import type { World } from './huntWorlds'

export type Source = 'bird' | 'sonar' | 'manual'
export type Report = { killed: number; base: number; spawn: number; pop: number }
export type Target = {
  id: string; world_id: number; name: string; zone: string; instance: number | null; version: string | null
  rank: string; info: string; reports: Partial<Record<Source, Report>>
}
export type Snapshot = {
  epoch?: string; revisions?: Record<string, number>
  now_ms: number; next_expiry: number | null; can_test_notifications: boolean
  world_ids: number[]; maintenance: number | null; targets: Target[]; worlds: World[]
}

// Existing bookmarks and the background notification worker use this wire key.
export function targetKey(target: Target) {
  return `${target.world_id}:${target.zone}:${target.name}:${target.instance}`
}

export function selection(filters: PushFilters) {
  const term = filters.query?.trim().toLowerCase()
  const favorites = filters.favorites && new Set(filters.favorites)
  const source = filters.source as Source | undefined
  return (target: Target) => {
    if (filters.version && filters.version !== target.version) return
    if (term && !`${target.name} ${target.zone}`.toLowerCase().includes(term)) return
    if (favorites && !favorites.has(targetKey(target))) return
    return source ? target.reports[source] : Object.values(target.reports).reduce<Report | undefined>(
      (best, report) => !best || report.killed > best.killed ? report : best, undefined)
  }
}

type Match = ReturnType<typeof selection>
type WorldState = {
  revision: number; targets: Map<string, Target>; expiry: number | null; maintenance: number | null; now: number
}
type Change = { target: Target; killed: number }

function compare(changes: Change[], old: WorldState, target: Target, match: Match, nowMs: number) {
  const report = match(target)
  if (!report || nowMs - report.killed * 1000 >= 60000) return
  const before = old.targets.get(target.id)
  const prior = before && match(before)
  if (prior ? report.killed <= prior.killed + 60 : report.killed < old.now) return
  changes.push({ target, killed: report.killed })
}

// Store the unfiltered baseline. Only changed reports are eligible, regardless of transport.
export class ClockStore {
  private worlds = new Map<number, WorldState>()
  private epoch?: string
  private clock = 0
  private received = 0
  catalog: World[] = []
  canTest = false

  retain(ids: number[]) {
    for (const id of this.worlds.keys()) if (!ids.includes(id)) this.worlds.delete(id)
  }

  hasWorlds(ids: number[]) {
    return ids.length > 0 && ids.every(id => this.worlds.has(id))
  }

  covers(ready: Ready, ids: number[]) {
    return this.epoch === ready.epoch && ids.every(id =>
      (this.worlds.get(id)?.revision ?? -1) >= ready.revisions[id])
  }

  private syncTime(ms: number) {
    const at = performance.now()
    this.clock = this.received ? Math.max(ms, this.clock + at - this.received) : ms
    this.received = at
  }

  snapshot(data: Snapshot, match: Match) {
    const changes: Change[] = []
    const groups = new Map<number, Map<string, Target>>()
    for (const id of data.world_ids) groups.set(id, new Map())
    for (const target of data.targets) {
      // A rolling deployment can still return v1 snapshots without target IDs.
      const item = target.id ? target : { ...target, id: targetKey(target) }
      groups.get(item.world_id)?.set(item.id, item)
    }
    this.syncTime(data.now_ms)
    for (const [id, targets] of groups) {
      const old = this.worlds.get(id)
      const revision = data.revisions?.[id] ?? 0
      if (old && data.epoch === this.epoch && revision < old.revision) continue
      if (old) for (const target of targets.values()) compare(changes, old, target, match, this.clock)
      this.worlds.set(id, { revision, targets, expiry: data.next_expiry, maintenance: data.maintenance,
        now: Math.floor(data.now_ms / 1000) })
    }
    this.epoch = data.epoch
    this.catalog = data.worlds
    this.canTest = data.can_test_notifications
    return changes
  }

  // null means a gap: never apply a partial update on top of an unknown baseline.
  delta(event: Delta, match: Match): Change[] | null {
    const world = this.worlds.get(event.world_id)
    if (!world || event.epoch !== this.epoch) return null
    if (event.revision <= world.revision) return []
    if (event.from_revision !== world.revision) return null
    const changes: Change[] = []
    this.syncTime(event.now_ms)
    for (const target of event.upsert) compare(changes, world, target, match, this.clock)
    for (const id of event.remove) world.targets.delete(id)
    for (const target of event.upsert) world.targets.set(target.id, target)
    world.revision = event.revision
    world.now = Math.floor(event.now_ms / 1000)
    world.expiry = event.next_expiry
    world.maintenance = event.maintenance
    return changes
  }

  view(ids: number[], match: Match) {
    if (!this.hasWorlds(ids)) return
    const offset = this.clock - this.received
    const now = Math.floor((performance.now() + offset) / 1000)
    const targets: Target[] = []
    const versions = new Set<string>()
    let total = 0, cooling = 0, next = Infinity, expiry = Infinity
    for (const id of ids) {
      const world = this.worlds.get(id)!
      total += world.targets.size
      if (world.expiry != null) expiry = Math.min(expiry, world.expiry)
      for (const target of world.targets.values()) {
        if (target.version) versions.add(target.version)
        const report = match(target)
        if (!report) continue
        targets.push(target)
        if (report.spawn > now) {
          cooling++
          next = Math.min(next, report.spawn)
        }
      }
    }
    return { targets, total, offset, now, next, expiry, versions, worlds: this.catalog, world_ids: ids,
      counts: [targets.length, targets.length - cooling, cooling],
      maintenance: ids.length === 1 ? this.worlds.get(ids[0])?.maintenance : null }
  }
}
