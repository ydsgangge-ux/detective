import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import type { BoardResponse, Claim, Evidence, Gap, Hypothesis, Issue, MatrixCell, Run, StreamEvent } from '../types'
import { LegalView } from './LegalView'

export type BoardTab = 'overview' | 'evidence' | 'timeline' | 'graph' | 'matrix' | 'legal' | 'contradictions' | 'gaps' | 'roundtable' | 'report'

interface Props {
  data: BoardResponse
  run: Run | null
  events: StreamEvent[]
  tab: BoardTab
  onTabChange: (tab: BoardTab) => void
  onQuote: (evidence: Evidence) => void
}

const TABS: BoardTab[] = ['overview', 'evidence', 'timeline', 'graph', 'matrix', 'legal', 'contradictions', 'gaps', 'roundtable', 'report']

export function BoardView({ data, run, events, tab, onTabChange, onQuote }: Props) {
  const { t } = useTranslation()

  const evidence = (data.board.evidence || []) as unknown as Evidence[]
  const claims = (data.board.claim || []) as unknown as Claim[]
  const hypotheses = (data.board.hypothesis || []) as unknown as Hypothesis[]
  const cells = (data.board.matrix_cell || []) as unknown as MatrixCell[]
  const gaps = (data.board.gap || []) as unknown as Gap[]
  const entities = data.board.entity || []
  const relations = data.board.relation || []
  const boardEvents = data.board.event || []
  const contradictions = data.board.contradiction || []
  const opinions = data.board.opinion || []
  const issues = (data.board.issue || []) as unknown as Issue[]
  const achStat = (data.board.ach_stat || [])[0] as Record<string, any> | undefined
  const leadingId = achStat?.leading_hypothesis_id as string | undefined
  const leading = hypotheses.find((item) => item.id === leadingId)

  const sourceById = useMemo(
    () => Object.fromEntries(data.sources.map((source) => [source.id, source])),
    [data.sources],
  )

  const cellMap = useMemo(() => {
    const map = new Map<string, MatrixCell>()
    cells.forEach((cell) => map.set(`${cell.evidence_id}:${cell.hypothesis_id}`, cell))
    return map
  }, [cells])

  return (
    <div className="board">
      <div className="tabs" role="tablist">
        {TABS.map((item) => (
          <button key={item} role="tab" aria-selected={tab === item}
                  className={tab === item ? 'active' : ''} onClick={() => onTabChange(item)}>
            {t(`tab.${item}`)}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        <div className="overview-grid">
          <article className="stat-card">
            <span className="stat-label">{t('board.phase')}</span>
            <strong>{run?.phase || '—'}</strong>
            <span className="stat-note">{t(`status.${run?.status || 'draft'}`)}</span>
          </article>
          <article className="stat-card">
            <span className="stat-label">{t('tab.evidence')}</span>
            <strong>{evidence.length}</strong>
            <span className="stat-note">{claims.filter((c) => c.kind === 'fact').length} {t('kind.fact')}</span>
          </article>
          <article className="stat-card">
            <span className="stat-label">{t('tab.matrix')}</span>
            <strong>{hypotheses.length}</strong>
            <span className="stat-note">{cells.length} {t('col.rating')}</span>
          </article>
          <article className="stat-card wide">
            <span className="stat-label">{t('board.leading')}</span>
            <strong>{leading?.title || t('board.no_hypotheses')}</strong>
            <span className="stat-note">
              {t('board.refutation')}: {leadingId ? achStat?.hypotheses?.[leadingId]?.refutation_score ?? '—' : '—'}
            </span>
          </article>
          <article className="panel wide">
            <h3>{t('board.gate')}</h3>
            <div className="gate-list">
              {(events || []).filter((event) => event.type === 'gate').map((event) => (
                <div className={`gate ${event.passed ? 'ok' : 'bad'}`} key={event.seq}>
                  <span>{String(event.phase)}</span>
                  <code>{String(event.code)}</code>
                </div>
              ))}
              {!(events || []).some((event) => event.type === 'gate') && <p className="empty">{t('notice.no_run')}</p>}
            </div>
          </article>
          <article className="panel wide">
            <h3>{t('tab.roundtable')}</h3>
            <div className="opinion-list">
              {opinions.map((opinion) => (
                <div className="opinion" key={String(opinion.id)}>
                  <span className="role-chip">{String(opinion.role)}</span>
                  <p>{String(opinion.summary || '')}</p>
                </div>
              ))}
              {!opinions.length && <p className="empty">{t('board.no_evidence')}</p>}
            </div>
          </article>
        </div>
      )}

      {tab === 'evidence' && (
        <div className="panel">
          <table className="data-table">
            <thead>
              <tr>
                <th>ID</th><th>{t('col.quote')}</th><th>{t('col.source')}</th>
                <th>{t('col.grade')}</th><th>{t('col.credibility')}</th><th>{t('board.status')}</th>
              </tr>
            </thead>
            <tbody>
              {evidence.map((item) => (
                <tr key={item.id}>
                  <td><code>{item.id}</code></td>
                  <td><button className="quote-link" onClick={() => onQuote(item)}>{item.quote}</button></td>
                  <td>{sourceById[item.source_id]?.title || item.source_id}</td>
                  <td>{sourceById[item.source_id]?.reliability_grade || '—'}</td>
                  <td>{item.credibility}</td>
                  <td><span className={`pill ${item.verified ? 'ok' : 'bad'}`}>{t(item.verified ? 'status.verified' : 'status.unverified')}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
          {!evidence.length && <p className="empty">{t('board.no_evidence')}</p>}
        </div>
      )}

      {tab === 'timeline' && (
        <div className="panel">
          <div className="timeline">
            {boardEvents.map((event: any) => (
              <div className="timeline-row" key={String(event.id)}>
                <div className="timeline-time">{event.time?.start?.slice(11, 16)} → {event.time?.end?.slice(11, 16)}</div>
                <div className="timeline-track">
                  <div className="timeline-dot" />
                  <div className="timeline-body">
                    <strong>{String(event.what || '')}</strong>
                    <span className="muted">{(event.actors || []).join(', ')} · {event.location_text || '—'}</span>
                  </div>
                </div>
                <span className="tag">{t(`timeline.status.${event.status}`, { defaultValue: String(event.status || '') })}</span>
              </div>
            ))}
            {!boardEvents.length && <p className="empty">{t('board.no_evidence')}</p>}
          </div>
        </div>
      )}

      {tab === 'graph' && (
        <div className="panel graph-panel">
          <svg viewBox="0 0 720 380" className="graph" role="img" aria-label={t('tab.graph')}>
            {relations.map((relation: any, index: number) => {
              const a = entities.findIndex((e) => e.id === relation.source)
              const b = entities.findIndex((e) => e.id === relation.target)
              if (a < 0 || b < 0) return null
              const ax = 120 + (a % 5) * 120
              const ay = 90 + Math.floor(a / 5) * 110
              const bx = 120 + (b % 5) * 120
              const by = 90 + Math.floor(b / 5) * 110
              return <line key={index} x1={ax} y1={ay} x2={bx} y2={by} className="graph-edge" />
            })}
            {entities.map((entity: any, index: number) => {
              const x = 120 + (index % 5) * 120
              const y = 90 + Math.floor(index / 5) * 110
              return (
                <g key={String(entity.id)}>
                  <circle cx={x} cy={y} r={26} className={`graph-node ${entity.type}`} />
                  <text x={x} y={y + 4} textAnchor="middle" className="graph-label">
                    {String(entity.names?.[0]?.value || '').slice(0, 6)}
                  </text>
                </g>
              )
            })}
          </svg>
        </div>
      )}

      {tab === 'matrix' && (
        <div className="panel">
          <div className="matrix-scroll">
            <table className="data-table matrix">
              <thead>
                <tr>
                  <th>{t('col.evidence')}</th>
                  {hypotheses.map((hypothesis) => <th key={hypothesis.id}>{hypothesis.id}</th>)}
                  <th>{t('col.diagnosticity')}</th>
                </tr>
              </thead>
              <tbody>
                {evidence.map((item) => (
                  <tr key={item.id}>
                    <td><button className="quote-link" onClick={() => onQuote(item)}>{item.id}</button></td>
                    {hypotheses.map((hypothesis) => {
                      const cell = cellMap.get(`${item.id}:${hypothesis.id}`)
                      return (
                        <td key={hypothesis.id} className={cell?.disagreement ? 'cell-disagreement' : ''}>
                          <span className={`rating rating-${cell?.rating || 'none'}`}>
                            {cell ? t(`rating.${cell.rating}`) : '—'}
                          </span>
                        </td>
                      )
                    })}
                    <td>
                      <span className={`tag ${cells.find((c) => c.evidence_id === item.id)?.diagnosticity || ''}`}>
                        {t(`diagnostic.${cells.find((c) => c.evidence_id === item.id)?.diagnosticity || 'low'}`)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'legal' && <LegalView issues={issues} factOnly={Boolean(data.case.fact_only)} />}

      {tab === 'contradictions' && (
        <div className="panel">
          {contradictions.map((item: any) => (
            <div className="list-item" key={String(item.id)}>
              <strong>{t(`contradiction.${item.type}`, { defaultValue: String(item.type) })}</strong>
              <span className="muted">{(item.between || []).join(' ↔ ')}</span>
            </div>
          ))}
          {!contradictions.length && <p className="empty">{t('board.no_contradictions')}</p>}
        </div>
      )}

      {tab === 'gaps' && (
        <div className="panel">
          <table className="data-table">
            <thead><tr><th>{t('col.priority')}</th><th>{t('col.question')}</th><th>{t('col.hypothesis')}</th><th>{t('col.suggestions')}</th></tr></thead>
            <tbody>
              {gaps.map((gap) => (
                <tr key={gap.id}>
                  <td><span className={`tag ${gap.priority}`}>{t(`priority.${gap.priority}`, { defaultValue: gap.priority })}</span></td>
                  <td>{gap.question}</td>
                  <td>{(gap.helps_discriminate || []).join(', ')}</td>
                  <td>{(gap.suggested_sources || []).join(' · ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!gaps.length && <p className="empty">{t('board.no_gaps')}</p>}
        </div>
      )}

      {tab === 'roundtable' && null}
      {tab === 'report' && null}
    </div>
  )
}
