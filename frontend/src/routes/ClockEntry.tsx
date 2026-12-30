import { useEffect, useState } from 'react'
import { Link, useMatch } from 'react-router'

const key = 'otter-clock-last-view'

function lastClock() {
  try {
    return localStorage.getItem(key) === 'fate' ? 'fate' : 'hunt'
  } catch {
    return 'hunt'
  }
}

export function ClockEntry({ title }: { title: string }) {
  const hunt = useMatch('/hunt/')
  const fate = useMatch('/fate/')
  const current = hunt ? 'hunt' : fate ? 'fate' : null
  const [destination, setDestination] = useState(lastClock)

  useEffect(() => {
    if (current) {
      setDestination(current)
      try { localStorage.setItem(key, current) } catch { /* Keep this window's choice. */ }
    }
  }, [current])

  useEffect(() => {
    // Only change the next entry point. Never navigate a listening window.
    function sync(event: StorageEvent) {
      if (event.key === key || event.key === null) setDestination(lastClock())
    }
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])

  return <Link to={`/${destination}/`} className={current ? 'active' : undefined}
    aria-current={current ? 'location' : undefined}>{title}</Link>
}
