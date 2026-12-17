import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import MentionTextarea from './MentionTextarea'
import { setVoiceEnabled, speak, stopVoice, voiceEnabled } from '../audio/voice'
import { useTranslation } from 'react-i18next'
import type { BoardResponse, CaseCard, Evidence, Run, StreamEvent } from '../types'

type ChatKind = 'question' | 'assertion' | 'hypothesis' | 'material'
type ChatItem = {
  key: string
  kind: 'system' | 'role' | 'user' | 'evidence' | 'error'
  role?: string
  text: string
  refs?: string[]
  evidence?: Evidence
  action?: 'board' | 'report'
}

interface Props {
  cases: CaseCard[]
  caseData: CaseCard
  board: BoardResponse
  run: Run | null
  events: StreamEvent[]
  roles: { id: string; name: string }[]
  busy: boolean
  onSelectCase: (id: string) => void
  onOpenSetup: () => void
  onOpenBoard: (tab?: 'overview' | 'report' | 'legal') => void
  onStart: (mode: 'auto' | 'collab') => void
  onResume: () => void
  onSend: (kind: ChatKind, text: string, meta?: { targetRole?: string; quote?: string }) => Promise<void>
  onQuote: (evidence: Evidence) => void
}

const KINDS: ChatKind[] = ['question', 'assertion', 'hypothesis', 'material']

/** 极简 Markdown：只处理标题、列表、引用和 **加粗**，避免引入额外依赖。 */
function inlineNodes(text: string, key: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).filter(Boolean).map((piece, index) => (
    piece.startsWith('**') && piece.endsWith('**')
      ? <strong key={`${key}-${index}`}>{piece.slice(2, -2)}</strong>
      : <span key={`${key}-${index}`}>{piece}</span>
  ))
}

function renderMarkdown(text: string): ReactNode[] {
  const blocks: ReactNode[] = []
  text.split(/\n+/).forEach((line, index) => {
    const item = line.trim()
    if (!item) return
    const key = `l${index}`
    if (item.startsWith('#')) {
      blocks.push(<p className="md-head" key={key}>{inlineNodes(item.replace(/^#+\s*/, ''), key)}</p>)
    } else if (/^[-•·]\s+/.test(item)) {
      blocks.push(<p className="md-item" key={key}>{inlineNodes(item.replace(/^[-•·]\s+/, ''), key)}</p>)
    } else if (/^\d+[.、)]\s*/.test(item)) {
      blocks.push(<p className="md-item" key={key}>{inlineNodes(item, key)}</p>)
    } else if (item.startsWith('>')) {
      blocks.push(<p className="md-quote" key={key}>{inlineNodes(item.replace(/^>\s*/, ''), key)}</p>)
    } else {
      blocks.push(<p key={key}>{inlineNodes(item, key)}</p>)
    }
  })
  return blocks
}

/** 长发言默认折叠，避免一屏只放得下一条消息。 */
function RichText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false)
  const collapsible = text.length > 240
  return (
    <div className="md-body">
      <div className={collapsible && !expanded ? 'md-fold' : ''}>{renderMarkdown(text)}</div>
      {collapsible && (
        <button className="md-toggle" onClick={() => setExpanded((value) => !value)}>
          {expanded ? '收起' : `展开全文（${text.length} 字）`}
        </button>
      )}
    </div>
  )
}

function roleColor(role: string): string {
  const palette = ['#07c160', '#3b82f6', '#8b5cf6', '#f59e0b', '#ef4444', '#14b8a6', '#ec4899']
  let hash = 0
  for (let i = 0; i < role.length; i += 1) hash = (hash * 31 + role.charCodeAt(i)) % 997
  return palette[hash % palette.length]
}

export function ChatRoom({
  cases, caseData, board, run, events, roles, busy,
  onSelectCase, onOpenSetup, onOpenBoard, onStart, onResume, onSend, onQuote,
}: Props) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<'auto' | 'collab'>('collab')
  const [kind, setKind] = useState<ChatKind>('question')
  const [text, setText] = useState('')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [voiceOn, setVoiceOn] = useState(() => voiceEnabled())
  const [replyTo, setReplyTo] = useState<{ role: string; text: string } | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)
  const streamRef = useRef<HTMLDivElement>(null)
  // 用户往上翻时就停止自动跟随，否则轮询到新发言会把人拽回底部
  const stickToBottom = useRef(true)
  const [atBottom, setAtBottom] = useState(true)

  // 聊天里只能 @ 当前这场分析实际在场的角色
  const activeRoles = useMemo(() => {
    const ids = run?.role_ids?.length ? run.role_ids : roles.map((role) => role.id)
    return ids.map((id) => roles.find((role) => role.id === id) || { id, name: id })
  }, [run?.role_ids, roles])
  const roleNames = useMemo(() => Object.fromEntries(activeRoles.map((role) => [role.id, role.name])), [activeRoles])
  const roleName = (id: string) => roleNames[id] || id
  const evidenceById = useMemo(
    () => Object.fromEntries((board.board.evidence || []).map((item) => [item.id, item])),
    [board.board.evidence],
  )
  const opinionsByRole = useMemo(
    () => Object.fromEntries((board.board.opinion || []).map((item) => [String(item.role), item])),
    [board.board.opinion],
  )

  const items = useMemo<ChatItem[]>(() => {
    const result: ChatItem[] = []
    const utteranceIndex = new Map<string, number>()
    const seenPhases = new Set<string>()
    for (const event of events) {
      const id = String(event.utt_id || '')
      if (event.type === 'utterance_delta') {
        if (utteranceIndex.has(id)) {
          const index = utteranceIndex.get(id)!
          result[index] = { ...result[index], text: result[index].text + String(event.text || '') }
        } else {
          utteranceIndex.set(id, result.length)
          result.push({ key: id, kind: 'role', role: String(event.role || ''), text: String(event.text || '') })
        }
        continue
      }
      if (event.type === 'utterance_end') {
        if (utteranceIndex.has(id)) {
          const index = utteranceIndex.get(id)!
          result[index] = { ...result[index], refs: (event.refs as string[]) || [] }
        }
        continue
      }
      if (event.type === 'phase_start') {
        const phase = String(event.phase)
        if (['P2', 'P5', 'P8', 'P10'].includes(phase) && !seenPhases.has(phase)) {
          seenPhases.add(phase)
          result.push({
            key: `s-${event.seq}`, kind: 'system',
            text: t('chat.phase', { phase: t(`phase.${phase}`, { defaultValue: phase }) }),
          })
        }
      } else if (event.type === 'gate') {
        if (!event.passed) {
          result.push({
            key: `g-${event.seq}`, kind: 'system',
            text: t('chat.gate_failed', {
              phase: t(`phase.${event.phase}`, { defaultValue: String(event.phase) }),
              code: t(`gate.${event.code}`, { defaultValue: String(event.code) }),
            }),
          })
        }
      } else if (event.type === 'proposal' && event.kind === 'evidence') {
        const evidence = evidenceById[String(event.id)] as unknown as Evidence | undefined
        result.push({
          key: `e-${event.seq}`, kind: 'evidence',
          text: t('chat.evidence_verified', { id: event.id }),
          evidence,
        })
      } else if (event.type === 'agent_turn') {
        // 专家正文存在 board.opinion 里，事件只带角色；这里补出正文，聊天页才能看到每个人说了什么
        const roleId = String(event.role || '')
        const opinion = opinionsByRole[roleId] as Record<string, unknown> | undefined
        const summary = String(opinion?.summary || '').trim()
        if (summary) {
          result.push({
            key: `a-${event.seq}`, kind: 'role', role: roleId, text: summary,
            refs: Array.isArray(opinion?.citations) ? (opinion?.citations as string[]) : [],
          })
        }
      } else if (event.type === 'contradiction_found') {
        result.push({ key: `c-${event.seq}`, kind: 'system', text: t('chat.contradiction', { id: event.id }) })
      } else if (event.type === 'gap_added') {
        result.push({ key: `gap-${event.seq}`, kind: 'system', text: t('chat.gap_added', { id: event.id }) })
      } else if (event.type === 'issue_added') {
        result.push({ key: `issue-${event.seq}`, kind: 'system', text: t('chat.issue_added', { id: event.id }) })
      } else if (event.type === 'report_ready') {
        result.push({ key: `r-${event.seq}`, kind: 'system', text: t('chat.report_ready', { version: event.version }), action: 'report' })
      } else if (event.type === 'run_done') {
        result.push({ key: `d-${event.seq}`, kind: 'system', text: t('chat.run_done'), action: 'report' })
      } else if (event.type === 'run_failed') {
        result.push({ key: `f-${event.seq}`, kind: 'error', text: t('chat.run_failed', { code: event.code }) })
      } else if (event.type === 'budget_warning') {
        result.push({ key: `b-${event.seq}`, kind: 'system', text: t('chat.budget_warning', { pct: event.used_pct }) })
      } else if (event.type === 'user_input') {
        result.push({ key: `u-${event.seq}`, kind: 'user', text: String(event.text || '') })
      } else if (event.type === 'paused') {
        result.push({ key: `p-${event.seq}`, kind: 'system', text: t('status.paused') })
      }
    }
    return result
  }, [events, evidenceById, opinionsByRole, t, roleNames])

  const typingRole = useMemo(() => {
    const last = events[events.length - 1]
    return last?.type === 'floor_open' ? String(last.speaker || '') : ''
  }, [events])

  // 新发言到达才朗读；切换案件/轮次时先记下位置，避免把历史发言全部念一遍
  const spokenRef = useRef<{ run: string; key: string }>({ run: '', key: '' })
  useEffect(() => {
    const said = items.filter((item) => item.kind === 'role' && item.text.trim())
    const latest = said[said.length - 1]
    if (!latest) return
    const runKey = run?.id || ''
    if (spokenRef.current.run !== runKey) {
      spokenRef.current = { run: runKey, key: latest.key }
      return
    }
    if (spokenRef.current.key === latest.key) return
    spokenRef.current = { run: runKey, key: latest.key }
    if (voiceOn) speak(latest.text, latest.role || '')
  }, [items, run?.id, voiceOn])

  const toggleVoice = () => {
    const next = !voiceOn
    setVoiceEnabled(next)
    if (!next) stopVoice()
    setVoiceOn(next)
  }

  const active = run && ['running', 'waiting', 'paused'].includes(run.status)
  // 分析完成后仍允许 @ 专家追问，只有失败状态禁止输入
  const canSend = Boolean(run && run.status !== 'failed' && text.trim())

  useEffect(() => {
    if (!stickToBottom.current) return
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [items.length, typingRole])

  const handleStreamScroll = () => {
    const element = streamRef.current
    if (!element) return
    const gap = element.scrollHeight - element.scrollTop - element.clientHeight
    const nearBottom = gap < 80
    stickToBottom.current = nearBottom
    setAtBottom(nearBottom)
  }

  const jumpToBottom = () => {
    stickToBottom.current = true
    setAtBottom(true)
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }

  const send = async () => {
    if (!canSend) return
    const value = text.trim()
    // @某人 只让该角色回答；@all 全场依次回答；没 @ 时由后端交给最后一位发言者
    const mention = value.match(/@([^\s@]+)/)?.[1]
    const targetRole = !mention
      ? undefined
      : /^(all|全体|所有人|大家)$/i.test(mention)
        ? '*'
        : activeRoles.find((role) => role.name === mention || role.id === mention)?.id
    const quote = replyTo?.text
    setText('')
    setReplyTo(null)
    await onSend(kind, value, { targetRole, quote })
  }

  return (
    <div className="chat-layout">
      <aside className={`chat-sidebar ${sidebarOpen ? 'open' : ''}`}>
        <div className="chat-brand">
          <span className="brand-mark">侦</span>
          <div>
            <strong>{t('app.title')}</strong>
            <small>{t('app.subtitle')}</small>
          </div>
        </div>
        <button className="btn primary new-case-btn" onClick={onOpenSetup}>＋ {t('chat.new_case')}</button>
        <div className="chat-list-label">{t('board.case_list')}</div>
        <div className="chat-case-list">
          {cases.map((item) => (
            <button
              key={item.id}
              className={`chat-case ${item.id === caseData.id ? 'active' : ''}`}
              onClick={() => { onSelectCase(item.id); setSidebarOpen(false) }}
            >
              <span className="case-avatar">{item.title.slice(0, 1)}</span>
              <span className="case-copy">
                <strong>{item.title}</strong>
                <small>{item.fact_only ? t('board.fact_only') : item.jurisdiction}</small>
              </span>
            </button>
          ))}
          {!cases.length && <p className="empty">{t('board.no_cases')}</p>}
        </div>
        <div className="chat-sidebar-foot">
          <button className="text-btn" onClick={onOpenSetup}>{t('chat.materials')}</button>
          <button className="text-btn" onClick={() => onOpenBoard('overview')}>{t('chat.board')}</button>
        </div>
      </aside>

      <section className="chat-main">
        <header className="chat-head">
          <button className="icon-btn mobile-only" onClick={() => setSidebarOpen((value) => !value)}>☰</button>
          <div className="chat-head-copy">
            <h2>{caseData.title}</h2>
            <p>{caseData.question || t('chat.empty')}</p>
          </div>
          <div className="chat-head-actions">
            <button className={`btn ${voiceOn ? 'primary' : 'secondary'}`} onClick={toggleVoice}>
              {t('chat.voice', { defaultValue: '语音' })} {voiceOn ? t('chat.voice_on', { defaultValue: '开' }) : t('chat.voice_off', { defaultValue: '关' })}
            </button>
            <span className="member-count">{t('chat.members', { n: activeRoles.length })}</span>
            <span className={`pill ${run?.status || 'draft'}`}>{t(`status.${run?.status || 'draft'}`)}</span>
            <button className="btn secondary" onClick={() => onOpenBoard('overview')}>{t('chat.board')}</button>
          </div>
        </header>

        <div className="chat-stream" ref={streamRef} onScroll={handleStreamScroll}>
          {items.length === 0 && (
            <div className="chat-welcome">
              <div className="welcome-avatar">圆</div>
              <h3>{caseData.title}</h3>
              <p>{caseData.question || t('chat.start_hint')}</p>
              <div className="segmented">
                {(['auto', 'collab'] as const).map((item) => (
                  <button key={item} className={mode === item ? 'active' : ''} onClick={() => setMode(item)}>
                    {t(`mode.${item}`)}
                  </button>
                ))}
              </div>
              <button className="btn primary" disabled={busy} onClick={() => onStart(mode)}>{t('chat.start')}</button>
              <small>{t('chat.start_hint')}</small>
            </div>
          )}

          {items.map((item) => {
            if (item.kind === 'system') {
              return (
                <div className="chat-system" key={item.key}>
                  <span>{item.text}</span>
                  {item.action === 'report' && (
                    <button className="text-btn" onClick={() => onOpenBoard('report')}>{t('chat.open_board')}</button>
                  )}
                </div>
              )
            }
            if (item.kind === 'error') {
              return <div className="chat-system error" key={item.key}><span>{item.text}</span></div>
            }
            if (item.kind === 'evidence') {
              return (
                <div className="chat-evidence" key={item.key}>
                  <span className="chat-system-label">{item.text}</span>
                  {item.evidence && (
                    <>
                      <p>{item.evidence.quote}</p>
                      <button className="text-btn" onClick={() => onQuote(item.evidence!)}>{t('chat.quote')}</button>
                    </>
                  )}
                </div>
              )
            }
            const isUser = item.kind === 'user'
            const name = isUser ? t('chat.you') : roleName(item.role || '')
            const avatar = isUser ? t('chat.you').slice(0, 1) : name.slice(0, 1)
            return (
              <div className={`chat-message ${isUser ? 'from-user' : 'from-role'}`} key={item.key}>
                <span className="chat-avatar" style={{ background: isUser ? '#07c160' : roleColor(item.role || '') }}>{avatar}</span>
                <div className="chat-message-body">
                  <span className="chat-sender">{name}</span>
                  <div className="chat-bubble">{isUser ? item.text : <RichText text={item.text} />}</div>
                  {!isUser && item.text.length > 0 && (
                    <button className="msg-reply" onClick={() => setReplyTo({ role: item.role || '', text: item.text })}>
                      {t('chat.reply', { defaultValue: '回复' })}
                    </button>
                  )}
                  {!!item.refs?.length && (
                    <div className="chat-refs">
                      {item.refs.map((ref) => <code key={ref}>{ref}</code>)}
                    </div>
                  )}
                </div>
              </div>
            )
          })}
          {typingRole && <div className="chat-typing">{t('chat.typing', { role: roleName(typingRole) })}</div>}
          <div ref={bottomRef} />
        </div>

        {!atBottom && (
          <button className="chat-jump" onClick={jumpToBottom}>
            ↓ {t('chat.jump_bottom', { defaultValue: '有新消息，回到最新' })}
          </button>
        )}

        <footer className="chat-composer">
          {replyTo && (
            <div className="composer-quote">
              <span>
                {t('chat.reply', { defaultValue: '回复' })} {roleName(replyTo.role)}：{replyTo.text.slice(0, 60)}
                {replyTo.text.length > 60 ? '…' : ''}
              </span>
              <button className="text-btn" onClick={() => setReplyTo(null)}>{t('action.cancel', { defaultValue: '取消' })}</button>
            </div>
          )}
          {run?.status === 'done' && (
            <div className="composer-notice">
              {t('chat.disabled_done')}
              <button className="text-btn" onClick={() => onStart(mode)}>{t('chat.reopen')}</button>
            </div>
          )}
          {run?.status === 'waiting' && <div className="composer-notice pending">{t('chat.pending')}</div>}
          {!run && <div className="composer-notice">{t('chat.no_run')}</div>}
          <div className="composer-row">
            <select value={kind} onChange={(e) => setKind(e.target.value as ChatKind)} aria-label={t('chat.kind')}>
              {KINDS.map((item) => <option key={item} value={item}>{t(`roundtable.kind.${item}`)}</option>)}
            </select>
            <MentionTextarea
              rows={1}
              value={text}
              onChange={setText}
              onEnter={send}
              roles={activeRoles}
              placeholder={t('chat.placeholder')}
            />
            <button className="btn primary send-btn" disabled={!canSend} onClick={send}>{t('chat.send')}</button>
          </div>
          {active && (
            <div className="composer-meta">
              <span>{t('chat.mode')}: {t(`mode.${run?.mode || mode}`)}</span>
              {run?.status === 'paused' && <button className="text-btn" onClick={onResume}>{t('action.resume')}</button>}
            </div>
          )}
        </footer>
      </section>
    </div>
  )
}
