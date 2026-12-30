import { Link, NavLink } from 'react-router'
import './navigation-tabs.css'

type NavigationTabsProps = {
  label: string
  items: readonly { to: string; label: string }[]
  /** For links that differ by query rather than pathname. */
  current?: string
}

export function NavigationTabs({ label, items, current }: NavigationTabsProps) {
  return <nav className="ui-navigation-tabs" aria-label={label}>
    {items.map(({ to, label }) => current === undefined
      ? <NavLink key={to} to={to} end>{label}</NavLink>
      : <Link key={to} to={to} aria-current={to === current ? 'page' : undefined}>{label}</Link>)}
  </nav>
}
