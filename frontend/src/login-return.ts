const destinations = ['/hunt/', '/image/', '/developer/', '/account/groups/', '/tata/?view=manage']
const pendingKey = 'otter-qq-login-return'
const lifetime = 5 * 60_000 // Matches the QQ authorization state cookie.

export function loginReturn(search: string) {
  const params = new URLSearchParams(search)
  const target = params.get('returnTo')
  return params.size === 1 && target && destinations.includes(target) ? target : null
}

export function rememberQQLogin(target: string | null) {
  try {
    sessionStorage.removeItem(pendingKey)
    if (target && destinations.includes(target)) {
      sessionStorage.setItem(pendingKey, JSON.stringify({ target, started: Date.now() }))
    }
  } catch { /* Without tab storage the QQ callback stays in the account center. */ }
}

export function takeQQLogin() {
  try {
    const pending = sessionStorage.getItem(pendingKey)
    if (!pending) return null
    sessionStorage.removeItem(pendingKey)
    if (location.pathname !== '/account/' || location.search || location.hash) return null
    const { target, started } = JSON.parse(pending)
    const age = Date.now() - started
    if (typeof started === 'number' && age >= 0 && age < lifetime &&
        typeof target === 'string' && destinations.includes(target)) return target
  } catch { /* Ignore malformed or inaccessible tab storage. */ }
  return null
}
