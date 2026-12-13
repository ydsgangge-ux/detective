import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { BoardResponse, CaseCard, Evidence, Run, StreamEvent } from '../types'
import { createTableScene, type Anchor, type SeatSpec, type TableScene } from './tableScene'
import MentionTextarea from './MentionTextarea'
import { setVoiceEnabled, speak, stopVoice, voiceEnabled } from '../audio/voice'

type ChatKind = 'question' | 'assertion' | 'hypothesis' | 'material'

interface Props {
  caseData: CaseCard
  board: BoardResponse
  run: Run | null
  events: StreamEvent[]
  roles: { id: string; name: string }[]
  busy: boolean
  onStart: (mode: 'auto' | 'collab') => void
  onResume: () => void
  onSend: (kind: ChatKind, text: string) => Promise<void>
  onQuote: (evidence: Evidence) => void
  onOpenBoard: () => void
}

interface SeatDef extends SeatSpec {
  roleId?: string
  label: string
}

const CHARACTER_MODELS = [
  'animatedmen__Male_Suit.glb',
  'animatedmen__Male_LongSleeve.glb',
  'animatedwomen__Female_Casual.glb',
  'animatedmen__Male_Casual.glb',
  'animatedwomen__Female_Alternative.glb',
  'animatedwomen__Female_Dress.glb',
  'animatedmen__Male_Shirt.glb',
]
/** 无运行时先摆出的圆桌阵容，避免空桌只有一把椅子。 */
const DEFAULT_ROSTER = [
  'lead_investigator', 'evidence_analyst', 'interview_analyst', 'logic_auditor',
  'witness_assessor', 'red_team', 'prosecutor_view',
]
const INNER_RADIUS = 1.3
const OUTER_RADIUS = 2.72
/** 后侧中间那只桶的位置，第二圈统一安排到它旁边。 */
const OUTER_CENTER = Math.atan2(0.8, -3.6)

/**
 * 一人一座：第一圈最多 7 人；超出的角色移到第二圈，集中在后侧木桶旁的弧线上，
 * 避免挡在第一圈人物正后方。
 */
export function buildSeats(roleIds: string[], labelOf: (roleId: string) => string): SeatDef[] {
  const ids = roleIds.filter((id, index) => roleIds.indexOf(id) === index)
  const inner = Math.min(ids.length, 7)
  const innerStep = (Math.PI * 2) / (inner + 1)
  const outer = ids.length - inner
  const seats: SeatDef[] = []
  ids.forEach((roleId, index) => {
    const base = {
      id: `role:${roleId}`, roleId, label: labelOf(roleId),
      model: CHARACTER_MODELS[index % CHARACTER_MODELS.length],
    }
    if (index < inner) {
      seats.push({ ...base, angle: innerStep * (index + 1), radius: INNER_RADIUS })
    } else {
      const rank = index - inner
      const step = Math.min(0.52, 2.4 / Math.max(outer, 1))
      seats.push({ ...base, angle: OUTER_CENTER + (rank - (outer - 1) / 2) * step, radius: OUTER_RADIUS })
    }
  })
  seats.push({ id: 'player', label: '', model: null, angle: 0, radius: INNER_RADIUS })
  return seats
}

const KINDS: ChatKind[] = ['question', 'assertion', 'hypothesis', 'material']
/** Minimum time a turn stays on screen before the next one takes the floor. */
const SPEECH_DWELL_MS = 2400

interface Speech {
  seatId: string
  roleId: string
  text: string
  note: string
  refs: string[]
  /** True when the role only emitted agent_turn and the wording comes from the board. */
  paraphrased: boolean
  order: number
}

export function TableRoom({
  caseData, board, run, events, roles, busy, onStart, onResume, onSend, onQuote, onOpenBoard,
}: Props) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<'auto' | 'collab'>('collab')
  const [kind, setKind] = useState<ChatKind>('question')
  const [text, setText] = useState('')
  const [logOpen, setLogOpen] = useState(false)
  const [voiceOn, setVoiceOn] = useState(() => voiceEnabled())
  const [sceneError, setSceneError] = useState(false)
  const [loading, setLoading] = useState(true)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const sceneRef = useRef<TableScene | null>(null)
  const anchorRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const bubbleRef = useRef<HTMLDivElement | null>(null)
  const activeSeatRef = useRef('')

  const roleNames = useMemo(() => Object.fromEntries(roles.map((role) => [role.id, role.name])), [roles])
  const roleName = (id: string) => roleNames[id] || id
  // 轮询会不断返回新的 run 对象，用字符串作为依赖，避免每次重建整个 3D 场景导致人物重新坐下
  const rosterKey = (run?.role_ids?.length ? run.role_ids : DEFAULT_ROSTER).join(',')
  const seats = useMemo(() => {
    const known = new Set(roles.map((role) => role.id))
    return buildSeats(rosterKey.split(',').filter((id) => known.has(id)), roleName)
    // roleName 由 roles 决定，随 roles 一起更新
  }, [rosterKey, roles])
  const seatOf = (roleId: string) => seats.find((seat) => seat.roleId === roleId)?.id || ''
  const evidenceById = useMemo(
    () => Object.fromEntries((board.board.evidence || []).map((item) => [item.id, item])),
    [board.board.evidence],
  )

  const { entries, typingSeatId } = useMemo(() => {
    // Event seq restarts per run and the stream carries no run id, so keep only
    // the events of the current run and restore their order.
    const since = run?.created_at || ''
    const scoped = since ? events.filter((event) => String(event.ts || '') >= since) : events
    const ordered = [...scoped].sort((a, b) => Number(a.seq) - Number(b.seq))
    const utterances = new Map<string, { role: string; text: string; refs: string[]; order: number }>()
    const list: Speech[] = []
    let order = 0
    let typingRole = ''
    for (const event of ordered) {
      if (event.type === 'utterance_delta') {
        const id = String(event.utt_id || '')
        const existing = utterances.get(id)
        if (existing) existing.text += String(event.text || '')
        else utterances.set(id, { role: String(event.role || ''), text: String(event.text || ''), refs: [], order: order++ })
      } else if (event.type === 'utterance_end') {
        const item = utterances.get(String(event.utt_id || ''))
        if (item) item.refs = Array.isArray(event.refs) ? event.refs.map(String) : []
      } else if (event.type === 'agent_turn') {
        const roleId = String(event.role || '')
        const seatId = seatOf(roleId)
        if (seatId) list.push({ seatId, roleId, text: '', note: '', refs: [], paraphrased: true, order: order++ })
      } else if (event.type === 'user_input') {
        list.push({
          seatId: 'player', roleId: '', text: String(event.text || ''), note: '', refs: [], paraphrased: false, order: order++,
        })
      } else if (event.type === 'floor_open') {
        typingRole = String(event.speaker || '')
      } else if (event.type === 'floor_closed') {
        typingRole = ''
      }
    }
    for (const item of utterances.values()) {
      const seatId = seatOf(item.role)
      if (seatId) {
        list.push({
          seatId, roleId: item.role, text: item.text, note: '', refs: item.refs, paraphrased: false, order: item.order,
        })
      }
    }
    const opinions = (board.board.opinion || []) as Record<string, unknown>[]
    for (const entry of list) {
      if (!entry.paraphrased) continue
      const opinion = opinions.find((item) => String(item.role) === entry.roleId)
      if (!opinion) continue
      entry.text = String(opinion.summary || '')
      entry.note = String(opinion.cannot_conclude || '')
      entry.refs = Array.isArray(opinion.citations) ? opinion.citations.map(String) : []
    }
    list.sort((a, b) => a.order - b.order)
    return { entries: list, typingSeatId: typingRole ? seatOf(typingRole) : '' }
  }, [events, run?.created_at, board.board.opinion])

  // Turns arrive in bursts, so show them one at a time with a minimum dwell.
  const [cursor, setCursor] = useState(() => Math.max(entries.length - 1, 0))
  const shownAt = useRef(0)
  const runIdRef = useRef(run?.id || '')

  useEffect(() => {
    if (runIdRef.current === (run?.id || '')) return
    runIdRef.current = run?.id || ''
    shownAt.current = performance.now()
    setCursor(Math.max(entries.length - 1, 0))
  }, [run?.id, entries.length])

  useEffect(() => {
    if (cursor >= entries.length - 1) return
    const wait = Math.max(0, SPEECH_DWELL_MS - (performance.now() - shownAt.current))
    const timer = window.setTimeout(() => {
      shownAt.current = performance.now()
      setCursor((value) => Math.min(value + 1, entries.length - 1))
    }, wait)
    return () => window.clearTimeout(timer)
  }, [cursor, entries.length])

  const speech = entries[cursor] || null
  const activeSeatId = speech?.seatId || typingSeatId

  // 圆桌是逐条轮播，每条只念一次；切换 run 时清掉待播队列
  const spokenRef = useRef('')
  useEffect(() => {
    if (!speech?.text.trim()) return
    const key = `${run?.id || ''}:${speech.order}`
    if (spokenRef.current === key) return
    spokenRef.current = key
    if (voiceOn) speak(speech.text, speech.roleId)
  }, [speech, voiceOn, run?.id])

  useEffect(() => {
    if (!voiceOn) stopVoice()
  }, [voiceOn])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    let scene: TableScene | null = null
    try {
      scene = createTableScene(
        canvas,
        seats,
        (anchors: Record<string, Anchor>) => {
          for (const seat of seats) {
            const element = anchorRefs.current[seat.id]
            const anchor = anchors[seat.id]
            if (!element || !anchor) continue
            element.style.transform = anchor.visible
              ? `translate(${anchor.x.toFixed(1)}px, ${anchor.y.toFixed(1)}px)`
              : 'translate(-9999px, -9999px)'
          }
          const bubble = bubbleRef.current
          if (!bubble) return
          const anchor = activeSeatRef.current ? anchors[activeSeatRef.current] : undefined
          if (!anchor || !anchor.visible) {
            bubble.style.transform = 'translate(-9999px, -9999px)'
            return
          }
          const limit = Math.max(canvas.clientWidth - 180, 180)
          bubble.style.transform = `translate(${Math.min(Math.max(anchor.x, 180), limit).toFixed(1)}px, ${anchor.y.toFixed(1)}px)`
        },
        () => setLoading(false),
      )
      sceneRef.current = scene
    } catch {
      setSceneError(true)
      setLoading(false)
    }
    return () => {
      scene?.dispose()
      sceneRef.current = null
    }
  }, [seats])

  useEffect(() => {
    activeSeatRef.current = activeSeatId
    sceneRef.current?.setActive(activeSeatId || null)
  }, [activeSeatId])

  const active = run && ['running', 'waiting', 'paused'].includes(run.status)
  const canSend = Boolean(run && run.status !== 'done' && run.status !== 'failed' && text.trim())

  const send = async () => {
    if (!canSend) return
    const value = text.trim()
    setText('')
    await onSend(kind, value)
  }

  return (
    <div className="table-page">
      <header className="table-head">
        <div className="table-head-copy">
          <h2>{caseData.title}</h2>
          <p>{caseData.question || t('chat.empty')}</p>
        </div>
        <span className={`pill ${run?.status || 'draft'}`}>{t(`status.${run?.status || 'draft'}`)}</span>
        {!events.length && (
          <div className="table-start">
            <div className="segmented">
              {(['auto', 'collab'] as const).map((item) => (
                <button key={item} className={mode === item ? 'active' : ''} onClick={() => setMode(item)}>
                  {t(`mode.${item}`)}
                </button>
              ))}
            </div>
            <button className="btn primary" disabled={busy} onClick={() => onStart(mode)}>{t('chat.start')}</button>
          </div>
        )}
        <button className="btn secondary" onClick={() => setLogOpen((open) => !open)}>{t('table.show_log')}</button>
        <button
          className={`btn ${voiceOn ? 'primary' : 'secondary'}`}
          onClick={() => {
            const next = !voiceOn
            setVoiceEnabled(next)
            if (!next) stopVoice()
            setVoiceOn(next)
          }}
        >
          {t('chat.voice', { defaultValue: '语音' })} {voiceOn ? t('chat.voice_on', { defaultValue: '开' }) : t('chat.voice_off', { defaultValue: '关' })}
        </button>
        <button className="btn secondary" onClick={onOpenBoard}>{t('chat.board')}</button>
      </header>

      <div className="table-stage">
        <canvas ref={canvasRef} className="table-canvas" />
        <div className="table-overlay">
          {seats.map((seat) => (
            <div
              key={seat.id}
              className={`table-anchor ${activeSeatId === seat.id ? 'active' : ''}`}
              ref={(element) => { anchorRefs.current[seat.id] = element }}
            >
              <span className="table-plate">
                {seat.id === 'player' ? t('chat.you') : seat.label}
                {typingSeatId === seat.id && <i className="table-typing" aria-hidden="true">…</i>}
              </span>
            </div>
          ))}
          {speech && (
            <div className="table-bubble-anchor" ref={bubbleRef}>
              <div className="table-bubble">
                <div className="table-bubble-head">
                  <strong>{speech.roleId ? roleName(speech.roleId) : t('chat.you')}</strong>
                  {speech.paraphrased && <span className="badge">{t('table.paraphrased')}</span>}
                </div>
                {speech.text && <p>{speech.text}</p>}
                {speech.note && <p className="table-bubble-note">{speech.note}</p>}
                {!!speech.refs.length && (
                  <div className="chat-refs">
                    {speech.refs.map((ref) => {
                      const evidence = evidenceById[ref] as unknown as Evidence | undefined
                      return evidence
                        ? (
                          <button key={ref} className="table-ref" onClick={() => onQuote(evidence)}>
                            <code>{ref}</code>
                          </button>
                        )
                        : <code key={ref}>{ref}</code>
                    })}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
        {loading && !sceneError && <div className="table-status">{t('table.loading')}</div>}
        {sceneError && <div className="table-status error">{t('table.webgl_unavailable')}</div>}
        <aside className={`table-log-panel ${logOpen ? 'open' : ''}`} aria-live="polite">
          <div className="table-log-panel-head">
            <span>{t('table.log_title')}</span>
            <button className="text-btn" onClick={() => setLogOpen(false)}>{t('table.hide_log')}</button>
          </div>
          <div className="table-log">
            {entries.map((entry) => (
              <div key={entry.order} className={`table-log-row ${entry.seatId === 'player' ? 'player' : ''}`}>
                <strong>{entry.roleId ? roleName(entry.roleId) : t('chat.you')}</strong>
                <span>{entry.text || entry.note || '…'}</span>
              </div>
            ))}
            {entries.length === 0 && <div className="table-log-empty">{t('table.no_log')}</div>}
          </div>
        </aside>
      </div>

      <footer className="chat-composer">
        {run?.status === 'done' && (
          <div className="composer-notice">
            {t('chat.disabled_done')}
            <button className="text-btn" onClick={() => onStart(mode)}>{t('chat.reopen')}</button>
          </div>
        )}
        {run?.status === 'waiting' && <div className="composer-notice pending">{t('chat.pending')}</div>}
        {!run && <div className="composer-notice">{t('chat.no_run')}</div>}
        <div className="composer-row">
          <select value={kind} onChange={(event) => setKind(event.target.value as ChatKind)} aria-label={t('chat.kind')}>
            {KINDS.map((item) => <option key={item} value={item}>{t(`roundtable.kind.${item}`)}</option>)}
          </select>
          <MentionTextarea
            rows={1}
            value={text}
            onChange={setText}
            onEnter={send}
            roles={roles}
            placeholder={t('chat.placeholder')}
          />
          <button className="btn primary send-btn" disabled={!canSend} onClick={send}>{t('chat.send')}</button>
        </div>
        <div className="composer-meta">
          <span>{active ? `${t('chat.mode')}: ${t(`mode.${run?.mode || mode}`)}` : t('table.hint')}</span>
          {run?.status === 'paused' && <button className="text-btn" onClick={onResume}>{t('action.resume')}</button>}
        </div>
        <div className="table-disclaimer">{t('disclaimer.analysis')}</div>
      </footer>
    </div>
  )
}
