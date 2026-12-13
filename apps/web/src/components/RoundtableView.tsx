import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'
import type { Run, StreamEvent } from '../types'

interface Props {
  caseId: string
  run: Run | null
  events: StreamEvent[]
  onRunChanged: () => void
}

const KINDS = ['material', 'assertion', 'hypothesis', 'question', 'directive', 'veto'] as const

export function RoundtableView({ caseId, run, events, onRunChanged }: Props) {
  const { t } = useTranslation()
  const [kind, setKind] = useState<(typeof KINDS)[number]>('question')
  const [text, setText] = useState('')
  const [targetId, setTargetId] = useState('')
  const [error, setError] = useState('')

  const utterances = useMemo(() => {
    const map = new Map<string, { id: string; role: string; text: string; refs: string[]; order: number }>()
    let order = 0
    events.forEach((event) => {
      const id = String(event.utt_id || '')
      if (!id) return
      if (event.type === 'utterance_delta') {
        const existing = map.get(id)
        if (existing) existing.text += String(event.text || '')
        else map.set(id, { id, role: String(event.role || ''), text: String(event.text || ''), refs: [], order: order++ })
      } else if (event.type === 'utterance_end' && map.has(id)) {
        map.get(id)!.refs = Array.isArray(event.refs) ? event.refs.map(String) : []
      }
    })
    return Array.from(map.values()).sort((a, b) => a.order - b.order)
  }, [events])

  const pending = events.length > 0 && events[events.length - 1]?.type === 'floor_closed'
    && events[events.length - 1]?.pending_user_input === true && run?.status === 'waiting'

  const submit = async (resume: boolean) => {
    setError('')
    if (!run) return
    try {
      await api.userInput(caseId, run.id, { kind, text, target_id: targetId || undefined, lang: 'zh-CN' })
      setText('')
      if (resume) await api.resume(caseId, run.id)
      onRunChanged()
    } catch (exc) {
      setError(String(exc))
    }
  }

  return (
    <div className="roundtable-layout">
      <section className="panel transcript">
        <div className="panel-head">
          <h3>{t('roundtable.title')}</h3>
          <span className="badge">{run?.mode || '—'}</span>
        </div>
        <div className="utterances">
          {utterances.map((item) => (
            <article className="utterance" key={item.id}>
              <div className="utterance-head">
                <span className="role-chip">{item.role}</span>
                <span className="muted">{item.refs.join(' · ')}</span>
              </div>
              <p>{item.text}</p>
            </article>
          ))}
          {!utterances.length && <p className="empty">{t('notice.no_run')}</p>}
        </div>
      </section>

      <aside className="panel input-panel">
        <h3>{t('roundtable.input_hint')}</h3>
        <label className="stacked">
          <span>{t('field.mode')}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value as (typeof KINDS)[number])}>
            {KINDS.map((item) => <option key={item} value={item}>{t(`roundtable.kind.${item}`)}</option>)}
          </select>
        </label>
        {kind === 'veto' && (
          <label className="stacked">
            <span>ID</span>
            <input value={targetId} onChange={(e) => setTargetId(e.target.value)} />
          </label>
        )}
        <label className="stacked">
          <span>{t('action.ask')}</span>
          <textarea rows={5} value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        <div className="actions">
          <button className="btn secondary" disabled={!run || !text.trim()} onClick={() => submit(false)}>
            {t('action.submit')}
          </button>
          <button className="btn primary" disabled={!pending || !text.trim()} onClick={() => submit(true)}>
            {t('action.resume')}
          </button>
        </div>
        {!pending && <p className="hint">{t('notice.input_at_boundary')}</p>}
        {error && <p className="error">{error}</p>}
      </aside>
    </div>
  )
}
