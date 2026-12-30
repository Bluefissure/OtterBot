import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ClockStore, selection, targetKey } from '../frontend/src/routes/clockStore.ts'

const now = 1800000000
const report = killed => ({ killed, base: killed, spawn: killed + 300, pop: killed + 600 })
const target = (world_id, killed) => ({ world_id, id: `${world_id}:34:1`, name: '布隆特斯', zone: '中萨纳兰',
  instance: 1, rank: 'S', version: '2.0', info: '', reports: { bird: report(killed) } })
const old = target(21, now - 2000), fresh = target(21, now)
const match = selection({ world_ids: [21] })
const full = (revision, targets, epoch = 'a') => ({ epoch, revisions: { 21: revision, 22: revision },
  now_ms: now * 1000, world_ids: [21, 22], worlds: [], targets, maintenance: null, next_expiry: null })
const update = (revision, upsert = [fresh]) => ({ epoch: 'a', from_revision: revision - 1, revision,
  world_id: 21, upsert, remove: [], next_expiry: null, now_ms: now * 1000, maintenance: null })

for (const first of ['snapshot', 'delta']) test(`${first} wins in-flight race: one alert, no stale rollback`, () => {
  const store = new ClockStore()
  assert.deepEqual(store.snapshot(full(1, [old]), match), [])
  const snapshot = () => store.snapshot(full(2, [fresh]), match)
  const delta = () => store.delta(update(2), match)
  const [a, b] = first === 'delta' ? [delta, snapshot] : [snapshot, delta]
  assert.deepEqual(a(), [{ target: fresh, killed: now }])
  assert.deepEqual(b(), [])
  assert.deepEqual(store.snapshot(full(1, [old, target(22, now - 3000)]), match), [])
  assert.deepEqual(store.view([21], match).counts, [1, 0, 1])
  assert.equal(store.view([22], match).total, 0)
  assert.deepEqual(store.delta(update(3, [{ ...fresh, reports: { ...fresh.reports, sonar: report(now + 1) } }]), match), [])
  assert.equal(store.view([21], selection({ source: 'sonar' })).targets.length, 1)
})

test('gaps, restart, and adding a world preserve only the continuing baseline', () => {
  const store = new ClockStore()
  store.snapshot({ ...full(10, [old]), world_ids: [21] }, match)
  assert.equal(store.delta(update(12), match), null)
  assert.equal(store.delta({ ...update(11), epoch: 'new' }, match), null)
  assert.deepEqual(store.view([21], match).counts, [1, 1, 0])
  assert.deepEqual(store.snapshot(full(1, [fresh, target(22, now)], 'new'), match), [{ target: fresh, killed: now }])
  assert.equal(store.covers({ epoch: 'new', revisions: { 21: 2 } }, [21]), false)
  assert.equal(store.covers({ epoch: 'new', revisions: { 21: 1 } }, [21]), true)
  store.retain([22]); assert.equal(store.view([21], match), undefined)
})

test('removals, old reports, filter edits and maintenance corrections do not alert', () => {
  const store = new ClockStore()
  store.snapshot(full(1, [old]), match)
  assert.deepEqual(store.delta(update(2, [target(21, now - 60)]), match), [])
  assert.deepEqual(store.delta(update(3), selection({ version: '7.0' })), [])
  assert.deepEqual(store.view([21], selection({ query: '萨纳兰', favorites: [targetKey(fresh)] })).targets, [fresh])
  assert.equal(store.view([21], selection({ favorites: [] })).targets.length, 0)
  assert.deepEqual(store.delta(update(4, [{ ...fresh, reports: { bird: { ...report(now), spawn: now + 50 } } }]), match), [])
  assert.deepEqual(store.delta({ ...update(5, []), remove: [fresh.id] }, match), [])
  assert.equal(store.view([21], match).total, 0)
})
