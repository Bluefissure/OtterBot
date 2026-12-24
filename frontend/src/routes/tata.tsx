import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router'
import {
  ArrowUpRight, BadgeCheck, BookOpen, Check, ChevronRight, Copy, LifeBuoy, MessageCircle, Users,
} from 'lucide-react'
import './tata.css'

const feedback = 'https://qm.qq.com/q/aHiuHAboeQ'
// The two public invitation routes from ffxivbot/views/redirect.py refer to one bot.
const officialQQ = '2854203480'
const inviteGroup = `https://qun.qq.com/qunpro/robot/qunshare?robot_uin=${officialQQ}`
const inviteGuild = 'https://qun.qq.com/qunpro/robot/share?robot_appid=102006036'
const sections = [['', '獭獭列表'], ['use', '使用指南']] as const

function CopyButton({ value }: { value: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'manual'>('idle')
  useEffect(() => {
    if (state === 'idle') return
    const timer = window.setTimeout(() => setState('idle'), 3000)
    return () => window.clearTimeout(timer)
  }, [state])
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setState('copied')
    } catch {
      setState('manual')
    }
  }
  return <button className="tata-copy" onClick={copy} aria-live="polite" aria-label={state === 'idle' ? `复制 ${value}` : undefined}>
    {state === 'copied' ? <Check /> : <Copy />}
    {state === 'copied' ? '已复制' : state === 'manual' ? '请手动复制' : '复制'}
  </button>
}

function Invitations() {
  return <div className="tata-actions">
    <a className="tata-primary" href={inviteGroup} target="_blank" rel="noopener noreferrer"><Users />邀请到 QQ 群</a>
    <a className="tata-secondary" href={inviteGuild} target="_blank" rel="noopener noreferrer"><MessageCircle />邀请到 QQ 频道</a>
  </div>
}

function Official({ showGuide }: { showGuide: () => void }) {
  return <article className="tata-official">
      <div className="tata-profile">
        <img src="/tata.webp" alt="" />
        <div>
          <h2>獭獭小助手 <span className="tata-badge"><BadgeCheck />官方</span></h2>
          <p>查物品、看行情、找任务。邀请进群后，@獭獭小助手 发送指令。</p>
        </div>
      </div>
      <div className="tata-row">
        <Invitations />
        <button className="tata-text" onClick={showGuide}>查看指令<ChevronRight /></button>
      </div>
    </article>
}

function Guide() {
  return <div className="tata-guide">
    <div>
      <h2>邀请官方獭獭</h2>
      <p>选择群聊或频道，在 QQ 中确认邀请。如果没有权限，请联系群主或管理员。</p>
      <Invitations />
      <div className="tata-actions">
        <a className="tata-text" href="https://bluefissure.github.io/OtterBot/use/" target="_blank" rel="noopener noreferrer"><BookOpen />使用文档<ArrowUpRight /></a>
        <a className="tata-text" href={feedback} target="_blank" rel="noopener noreferrer"><LifeBuoy />交流与反馈<ArrowUpRight /></a>
      </div>
    </div>
    <div>
      <h2>试试群聊指令</h2>
      <p>先在群内选择 @獭獭小助手，再粘贴指令发送。</p>
      {[[ '检查响应', '/ping' ], [ '查询物品', '/search 风之水晶' ], [ '今日运势', '/luck' ]].map(([title, value]) =>
        <div className="tata-command" key={value}><span>{title}</span><code>{value}</code><CopyButton value={value} /></div>)}
    </div>
  </div>
}

export default function Tata() {
  const [params, setParams] = useSearchParams()
  const view = params.get('view') === 'use' ? 'use' : ''
  return <section className="wrap panel tata" aria-label="獭獭目录">
    <div className="tools">
      <div className="filters">{sections.map(([id, title]) =>
        <button key={id} aria-pressed={view === id} onClick={() => setParams(id ? { view: id } : {})}>{title}</button>)}</div>
    </div>
    <div className="tata-content">
      {view ? <Guide /> : <Official showGuide={() => setParams({ view: 'use' })} />}
    </div>
  </section>
}
