function requestDirectory() {
  const controller = new AbortController()
  const deadline = window.setTimeout(() => controller.abort(), 8000)
  const result = fetch('/api/tata', { signal: controller.signal, cache: 'no-store' })
    .then(response => response.ok ? response.json() : null)
    .catch(() => null)
    .finally(() => window.clearTimeout(deadline))
  return { controller, result }
}

// Only the public landing page can consume the initial request, once.
let initial: { controller: AbortController; result: Promise<unknown> } | undefined
if (location.pathname === '/' || (/^\/tata\/?$/i.test(location.pathname) && new URLSearchParams(location.search).get('view') !== 'use')) {
  initial = requestDirectory()
  window.setTimeout(() => { initial = undefined }, 8000)
}

export function loadDirectory() {
  const request = initial ?? requestDirectory()
  initial = undefined
  return request
}
