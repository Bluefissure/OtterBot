import { NavigationTabs } from '../components/ui/navigation-tabs'

const clocks = [
  { to: '/hunt/', label: '狩猎' },
  { to: '/fate/', label: '特殊 FATE' },
]

export function ClockSwitch() {
  return <NavigationTabs label="切换时钟" items={clocks}/>
}
