import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { locks } from 'node:worker_threads'
import { clockThrottle, deferClockQueries, watchClock } from '../frontend/src/routes/clockStream.ts'

test('a new filter can refresh immediately but cannot bypass a 429', t => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.UTC(2026, 11, 29) })
  const current = clockThrottle()
  assert.equal(current(), 0)
  t.mock.timers.tick(200)
  assert.equal(current(), 300)
  const next = clockThrottle()
  assert.equal(next(), 0)
  deferClockQueries(new Response(null, { status: 429, headers: { 'Retry-After': '12' } }))
  t.mock.timers.tick(3000)
  assert.equal(clockThrottle()(), 9000)
  const date = new Date(Date.now() + 20000).toUTCString()
  deferClockQueries(new Response(null, { status: 429, headers: { 'Retry-After': date } }))
  assert.equal(current(), 19800)
  t.mock.timers.tick(19800)
  assert.equal(current(), 0)
  assert.equal(current(), 3500)
})

async function fixture(t) {
  const server = createServer()
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const origin = `http://127.0.0.1:${server.address().port}`
  const request = globalThis.fetch
  t.mock.method(globalThis, 'fetch', (path, init) => request(new URL(path, origin), init))
  globalThis.window = Object.assign(new EventTarget(), { setTimeout, clearTimeout, ReadableStream, BroadcastChannel })
  globalThis.document = new EventTarget()
  const stops = []
  t.after(async () => {
    for (const stop of stops) stop()
    const closed = once(server, 'close')
    server.close()
    server.closeAllConnections()
    await closed
    delete globalThis.window
    delete globalThis.document
  })
  function watch(login, receive, worlds = '4,1') {
    const stop = watchClock(worlds, login, receive)
    stops.push(stop)
    return stop
  }
  return { server, watch }
}

test('one connection per login and world set, update fanout and automatic owner handoff', { timeout: 3000 }, async t => {
  const { server, watch } = await fixture(t)
  Object.defineProperty(navigator, 'locks', { value: locks, configurable: true })
  t.after(() => { delete navigator.locks })
  const connections = []
  server.on('request', (req, res) => {
    connections.push({ login: req.headers['x-otter-login'], res })
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    res.write('event: ready\ndata: 1\n\n')
  })
  const owner = Promise.withResolvers()
  const stop = watch('first', event => { if (event === 'live') owner.resolve() })
  await owner.promise
  const joined = Promise.withResolvers()
  const notified = Promise.withResolvers()
  const transferred = Promise.withResolvers()
  let ready = 0
  const tab = await import('../frontend/src/routes/clockStream.ts?legacy-tab')
  const leave = tab.watchClock('1,4', 'first', event => {
    if (event === 'live') (++ready === 1 ? joined : transferred).resolve()
    if (event === 'update') notified.resolve()
  })
  t.after(leave)
  await joined.promise
  const other = Promise.withResolvers()
  const otherEvents = []
  watch('second', event => {
    otherEvents.push(event)
    if (event === 'live') other.resolve()
  })
  await other.promise
  assert.deepEqual(connections.map(c => c.login), ['first', 'second'])
  connections[0].res.write('event: update\ndata: 1\n\n')
  await notified.promise
  stop()
  await transferred.promise
  leave()
  assert.deepEqual(connections.map(c => c.login), ['first', 'second', 'first'])
  assert.deepEqual(otherEvents, ['connecting', 'live'])
})

test('reads split SSE frames, ignores comments and ends a stale session without reconnecting', { timeout: 3000 }, async t => {
  const { server, watch } = await fixture(t)
  const closed = Promise.withResolvers()
  const signals = []
  server.on('request', (req, res) => {
    assert.equal(req.url, '/api/hunt/events?world_id=1,4')
    assert.equal(req.headers['x-otter-login'], undefined)
    res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' })
    res.write('event: ready\r\ndata: 1\r\n\r\n: keep-alive\n\nevent: up')
    setImmediate(() => res.write('date\ndata: 1\n\nevent: unauthorized\ndata: 1\n\nevent: update\ndata: 1\n\n'))
    res.once('close', closed.resolve)
  })
  watch(null, value => signals.push(value))
  await closed.promise
  assert.deepEqual(signals, ['connecting', 'live', 'update', 'unauthorized'])
})

test('without channel support, authenticated tabs still open their own streams and stop on HTTP 401', { timeout: 3000 }, async t => {
  const { server, watch } = await fixture(t)
  window.BroadcastChannel = undefined
  const logins = []
  server.on('request', (req, res) => {
    logins.push(req.headers['x-otter-login'])
    res.writeHead(401).end()
  })
  const tab = await import('../frontend/src/routes/clockStream.ts?fallback-tab')
  await Promise.all([watch, (login, receive) => tab.watchClock('4,1', login, receive)].map(subscribe => {
    const denied = Promise.withResolvers()
    subscribe('generation', value => { if (value === 'unauthorized') denied.resolve() })
    return denied.promise
  }))
  assert.deepEqual(logins, ['generation', 'generation'])
})

const ready = { protocol: 2, epoch: 'a', revisions: { 1: 2, 4: 3 } }
const delta = {
  epoch: 'a', world_id: 4, from_revision: 3, revision: 5, now_ms: 123,
  upsert: [], remove: ['9:1'], next_expiry: null, maintenance: null, versions: ['7'],
}
function frame(name, data) {
  return `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`
}

test('shared page and late tab receive current revisions and queued deltas', { timeout: 3000 }, async t => {
  const { server, watch } = await fixture(t)
  Object.defineProperty(navigator, 'locks', { value: locks, configurable: true })
  t.after(() => { delete navigator.locks })
  const connections = []
  server.on('request', (req, res) => {
    assert.equal(req.headers['x-otter-stream'], '2')
    connections.push(res)
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    res.write(frame('ready', ready) + frame('delta', delta))
  })
  const first = Promise.withResolvers()
  const events = []
  const stop = watch('one', value => {
    events.push(value)
    if (value.type === 'delta') first.resolve()
  })
  await first.promise
  assert.deepEqual(events, ['connecting', { type: 'ready', ...ready }, { type: 'delta', ...delta }])
  const local = []
  const leave = watch('one', value => local.push(value), '1,4')
  stop()
  const latest = { ...ready, type: 'ready', revisions: { 1: 2, 4: 5 } }
  assert.deepEqual(local, [latest])
  const tab = await import('../frontend/src/routes/clockStream.ts?v2-tab')
  const joined = Promise.withResolvers()
  const received = Promise.withResolvers()
  const remote = []
  const end = tab.watchClock('1,4', 'one', value => {
    remote.push(value)
    if (value.type === 'ready') joined.resolve()
    if (value === 'reset') received.resolve()
  })
  t.after(end)
  await joined.promise
  const next = { ...delta, from_revision: 5, revision: 6, versions: ['长'.repeat(5000)] }
  const payload = frame('delta', next)
  connections[0].write(payload.slice(0, 4500))
  setImmediate(() => connections[0].write(payload.slice(4500) + frame('delta', { ...delta, from_revision: 7, revision: 8 })))
  await received.promise
  assert.deepEqual(local, [latest, { type: 'delta', ...next }, 'reset'])
  assert.deepEqual(remote, ['connecting', ...local])
  assert.equal(connections.length, 1)
  end()
  leave()
})

test('corrupt delta resets, retries with backoff and stops on account switch', { timeout: 5000 }, async t => {
  const { server, watch } = await fixture(t)
  const retried = Promise.withResolvers()
  const switched = Promise.withResolvers()
  const closed = Promise.withResolvers()
  const events = []
  let count = 0
  const started = Date.now()
  server.on('request', (req, res) => {
    if (req.headers['x-otter-login'] === 'new') return res.writeHead(401).end()
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    if (++count === 1) return res.write(frame('ready', ready) + 'event: delta\ndata: {\n\n')
    res.once('close', closed.resolve)
    res.write('event: ready\ndata: 1\n\n')
  })
  const stop = watch('old', value => {
    events.push(value)
    if (value === 'live') retried.resolve()
  })
  await retried.promise
  assert.ok(Date.now() - started >= 1490)
  stop()
  watch('new', value => { if (value === 'unauthorized') switched.resolve() })
  await Promise.all([closed.promise, switched.promise])
  assert.deepEqual(events, ['connecting', { type: 'ready', ...ready }, 'reset', 'retrying', 'live'])
})
