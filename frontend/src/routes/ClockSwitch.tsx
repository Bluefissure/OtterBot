import { NavLink } from 'react-router'

export function ClockSwitch() {
  return <nav className="clock-switch" aria-label="切换时钟">
    <NavLink to="/hunt/">狩猎</NavLink>
    <NavLink to="/fate/">特殊 FATE</NavLink>
  </nav>
}
