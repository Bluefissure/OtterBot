import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'

const id = 'cffef5d8-2010-4a21-ac8d-87965c88c454'
const now = 1800000000
const hunt = { type: 'hunt', key: '1044:区域:名称:1', killed: now, title: '狩猎', body: '区域', expiresAt: (now + 60) * 1000 }
const fate = { type: 'fate', subscription: 'current', key: id, alerted: now, title: '甲 · 2.0 贝希摩斯', body: '受伤的魔兽——贝希摩斯', expiresAt: hunt.expiresAt }

function worker() {
  const listeners = new Map(), notices = [], opened = [], tabs = []
  const fetch = async () => ({ ok: true, json: async () => ({ id: 'current', fate_filters: {} }) })
  const context = vm.createContext({ URL, fetch, AbortSignal, Date: { now: () => now * 1000 }, importScripts: run, self: {
    addEventListener(type, handler) { listeners.set(type, handler) },
    registration: { showNotification(title, options) { notices.push({ title, ...options }) } },
    clients: { matchAll: async () => tabs, openWindow: path => opened.push(path) },
  } })
  function run(file) {
    vm.runInContext(readFileSync(new URL(`../frontend/public${file}`, import.meta.url), 'utf8'), context)
  }
  run('/sw.js')
  async function emit(type, event) {
    const promises = []
    listeners.get(type)({ ...event, waitUntil: promise => promises.push(promise) })
    await Promise.all(promises)
  }
  return { notices, opened, tabs, emit,
    push: payload => emit('push', { data: { json: () => payload } }),
    async message(data) {
      let result
      await emit('message', { data, ports: [{ postMessage: value => { result = value } }] })
      return result
    },
  }
}

test('legacy hunt, FATE and local claims share reservations only within each kind', async () => {
  const { message, push, notices } = worker()
  assert.equal(await message('HUNT_PUSH_READY'), true)
  assert.equal(await message('FATE_PUSH_READY'), true)
  await Promise.all([push(hunt), push(fate), push(fate)])
  assert.deepEqual(notices.map(n => n.tag).sort(), [`fate:${id}`, `hunt:${hunt.key}`])
  assert.equal(await message({ ...fate, type: 'fate-claim', alerted: now + 61 }), false)
  assert.equal(await message({ ...hunt, type: 'hunt-claim', killed: now + 60 }), false)
  assert.equal(await message({ ...hunt, type: 'hunt-claim', killed: now + 61 }), true)
  const next = { ...fate, key: '2' + id.slice(1) }
  assert.equal(await message({ ...next, type: 'fate-claim' }), true)
  await push(next)
  assert.equal(notices.length, 2)
})

test('stale, malformed and foreign payloads cannot claim an occurrence', async () => {
  const { push, notices } = worker()
  for (const edit of [{ expiresAt: now * 1000 }, { expiresAt: fate.expiresAt + 1 }, { title: '' }, { body: null },
    { type: 'other' }, { subscription: 'old-session' }, { subscription: null }, { key: 'bad' }, { alerted: null }]) await push({ ...fate, ...edit })
  await push(fate)
  assert.deepEqual(notices.map(n => n.title), [fate.title])
})

test('clicks focus only the matching page; legacy tests and untrusted data never open arbitrary URLs', async () => {
  const { push, notices, tabs, opened, emit } = worker()
  await push(fate)
  await push(hunt)
  await push({ type: 'hunt-test', expiresAt: fate.expiresAt })
  let focused = 0, closed = 0
  tabs.push({ url: 'https://example.invalid/hunt/', focus: () => focused++ })
  for (const notice of [...notices, { data: { kind: 'https://wrong.invalid/' } }]) {
    await emit('notificationclick', { notification: { ...notice, close: () => closed++ } })
  }
  assert.deepEqual(opened, ['/fate/'])
  assert.equal(focused, 3)
  assert.equal(closed, 4)
})
