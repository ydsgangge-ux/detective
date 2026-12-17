import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, subscribe } from './api'
import type { BoardResponse, CaseCard, ConfigResponse, Evidence, Locale, Run, StreamEvent } from './types'
import { SetupPanel } from './components/SetupPanel'
import { BoardView, type BoardTab } from './components/BoardView'
import { RoundtableView } from './components/RoundtableView'
import { ReportView } from './components/ReportView'
import { QuoteModal } from './components/QuoteModal'
import { ChatRoom } from './components/ChatRoom'
import { TableRoom } from './components/TableRoom'
import { SettingsView } from './components/SettingsView'

type ChatKind = 'question' | 'assertion' | 'hypothesis' | 'material'
type View = 'chat' | 'board' | 'table' | 'settings'

const TABLE_HASH = '#/table'
const SETTINGS_HASH = '#/settings'
const hashOf = (view: View) => (view === 'table' ? TABLE_HASH : view === 'settings' ? SETTINGS_HASH : '')
const viewFromHash = (): View => {
  if (window.location.hash === TABLE_HASH) return 'table'
  if (window.location.hash === SETTINGS_HASH) return 'settings'
  return 'chat'
}

export default function App() {
  const { t, i18n } = useTranslation()
  const [config, setConfig] = useState<ConfigResponse | null>(null)
  const [cases, setCases] = useState<CaseCard[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [board, setBoard] = useState<BoardResponse | null>(null)
  const [run, setRun] = useState<Run | null>(null)
  const [events, setEvents] = useState<StreamEvent[]>([])
  const [roles, setRoles] = useState<{ id: string; name: string }[]>([])
  const [view, setView] = useState<View>(viewFromHash)
  const [tab, setTab] = useState<BoardTab>('overview')
  const [setupOpen, setSetupOpen] = useState(false)
  const [quote, setQuote] = useState<Evidence | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [streamNonce, setStreamNonce] = useState(0)
  const [replyWatch, setReplyWatch] = useState<{ caseId: string; runId: string; markerSeq: number; expected: number } | null>(null)
  const lastSeq = useRef(0)

  const errorText = (exc: unknown) => {
    if (exc instanceof ApiError) {
      const translated = t(`error.${exc.code}`, { ...exc.params, defaultValue: '' })
      return translated || `${exc.code}: ${JSON.stringify(exc.params)}`
    }
    return String(exc)
  }

  const loadCases = useCallback(async () => {
    const response = await api.cases()
    setCases(response.items)
    setSelectedId((current) => current || response.items[0]?.id || '')
  }, [])

  const loadBoard = useCallback(async (caseId: string) => {
    if (!caseId) return
    const [data, latest] = await Promise.all([api.board(caseId), api.latestRun(caseId)])
    setBoard(data)
    // 轮询每次都拿到新对象；没有实质变化就沿用旧的，避免视频座位与计时器被反复重建
    setRun((prev) => (
      prev && latest
      && prev.id === latest.id && prev.status === latest.status
      && prev.phase === latest.phase && prev.cursor === latest.cursor
        ? prev
        : latest
    ))
  }, [])

  useEffect(() => {
    Promise.all([api.config(), loadCases()])
      .then(([cfg]) => setConfig(cfg))
      .catch((exc) => setError(errorText(exc)))
  }, [loadCases])

  useEffect(() => {
    const onHash = () => setView(viewFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    api.roles(i18n.language)
      .then((response) => setRoles(response.items))
      .catch(() => setRoles([]))
  }, [i18n.language])

  useEffect(() => {
    if (!selectedId) return
    lastSeq.current = 0
    setEvents([])
    loadBoard(selectedId).catch((exc) => setError(errorText(exc)))
  }, [selectedId, loadBoard])

  const active = run && ['running', 'waiting', 'paused'].includes(run.status)

  useEffect(() => {
    if (!active || !selectedId) return
    const timer = window.setInterval(() => {
      loadBoard(selectedId).catch(() => undefined)
    }, 900)
    return () => window.clearInterval(timer)
  }, [active, selectedId, loadBoard])

  const lastRunId = useRef('')
  useEffect(() => {
    if (lastRunId.current === (run?.id || '')) return
    lastRunId.current = run?.id || ''
    lastSeq.current = 0
    setEvents([])
  }, [run?.id])

  useEffect(() => {
    if (!selectedId || !run?.id) return
    api.events(selectedId, run.id)
      .then((snapshot) => setEvents(snapshot.items))
      .catch(() => undefined)
  }, [selectedId, run?.id])

  useEffect(() => {
    // 跑完的 run 不再订阅：后端发完 stream_end 会断开，EventSource 会无限重连并重放全部历史
    if (!active || !run?.id || !selectedId) return
    let stop: (() => void) | null = null
    let closed = false
    const finish = () => {
      if (closed) return
      closed = true
      stop?.()
    }
    stop = subscribe(api.streamUrl(selectedId, run.id, lastSeq.current), (event) => {
      if (typeof event.seq === 'number') lastSeq.current = Math.max(lastSeq.current, event.seq)
      setEvents((current) => {
        const index = current.findIndex((item) => item.seq === event.seq)
        if (index >= 0) {
          const next = [...current]
          next[index] = event
          return next
        }
        return [...current.slice(-400), event]
      })
      if (event.type === 'stream_end' || event.type === 'run_done' || event.type === 'run_failed') {
        finish()
        loadBoard(selectedId).catch(() => undefined)
      }
    })
    return finish
  }, [active, run?.id, selectedId, loadBoard, streamNonce])

  const selectedCase = cases.find((item) => item.id === selectedId) || board?.case || null

  const changeLanguage = (locale: Locale) => {
    i18n.changeLanguage(locale)
    document.documentElement.lang = locale
  }

  const start = async (mode: 'auto' | 'collab') => {
    if (!selectedId) return
    setBusy(true)
    setError('')
    try {
      await api.startRun(selectedId, mode)
      await loadBoard(selectedId)
      if (view !== 'table') goView('chat')
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  const send = async (kind: ChatKind, text: string, meta?: { targetRole?: string; quote?: string }) => {
    if (!run) return
    setBusy(true)
    setError('')
    try {
      const result = await api.userInput(selectedId, run.id, {
        kind, text, lang: selectedCase?.analysis_lang || 'zh-CN',
        target_role: meta?.targetRole, reply_to: meta?.quote,
      })
      if (run.status === 'waiting') await api.resume(selectedId, run.id)
      const snapshot = await api.events(selectedId, run.id)
      setEvents(snapshot.items)
      setStreamNonce((value) => value + 1)
      await loadBoard(selectedId)
      // 跑完的 run 不再连 SSE，后台专家回答要轮询事件流才能显示出来
      if (run.status === 'done') {
        const markerSeq = snapshot.items.reduce((max, item) => Math.max(max, Number(item.seq) || 0), 0)
        const expected = Math.max(1, result?.routed_to?.length || 1)
        setReplyWatch({ caseId: selectedId, runId: run.id, markerSeq, expected })
      }
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    if (!replyWatch) return
    let cancelled = false
    let timer = 0
    const startedAt = Date.now()
    const tick = async () => {
      if (cancelled) return
      try {
        const snapshot = await api.events(replyWatch.caseId, replyWatch.runId)
        if (cancelled) return
        setEvents(snapshot.items)
        const replies = snapshot.items.filter(
          (item) => (Number(item.seq) || 0) > replyWatch.markerSeq && item.type === 'utterance_end',
        ).length
        if (replies >= replyWatch.expected) {
          await loadBoard(replyWatch.caseId).catch(() => undefined)
          setReplyWatch(null)
          return
        }
      } catch {
        // 轮询失败不阻塞输入，下一轮继续
      }
      if (Date.now() - startedAt > 120000) {
        setReplyWatch(null)
        return
      }
      timer = window.setTimeout(tick, 1500)
    }
    timer = window.setTimeout(tick, 1200)
    return () => {
      cancelled = true
      if (timer) window.clearTimeout(timer)
    }
  }, [replyWatch, loadBoard])

  const pause = async () => {
    if (!run) return
    try {
      await api.pause(selectedId, run.id)
      setStreamNonce((value) => value + 1)
      await loadBoard(selectedId)
    } catch (exc) {
      setError(errorText(exc))
    }
  }

  const resume = async () => {
    if (!run) return
    try {
      await api.resume(selectedId, run.id)
      setStreamNonce((value) => value + 1)
      await loadBoard(selectedId)
    } catch (exc) {
      setError(errorText(exc))
    }
  }

  const goView = (next: View) => {
    setView(next)
    const hash = hashOf(next)
    if (window.location.hash !== hash) window.location.hash = hash
  }

  const openBoard = (nextTab: BoardTab = 'overview') => {
    setTab(nextTab)
    goView('board')
  }

  return (
    <div className="app-shell chat-app">
      <header className="app-topbar">
        <div className="topbar-brand">
          <span className="brand-mark">侦</span>
          <strong>{t('app.title')}</strong>
        </div>
        <div className="topbar-actions">
          <label className="language-switch">
            <span>{t('field.ui_locale')}</span>
            <select value={i18n.language} onChange={(e) => changeLanguage(e.target.value as Locale)}>
              {(['zh-CN', 'en'] as Locale[]).map((locale) => <option key={locale} value={locale}>{locale}</option>)}
            </select>
          </label>
          <div className="segmented view-switch">
            <button className={view === 'chat' ? 'active' : ''} onClick={() => goView('chat')}>{t('chat.roundtable')}</button>
            <button className={view === 'table' ? 'active' : ''} onClick={() => goView('table')}>{t('table.view')}</button>
            <button className={view === 'board' ? 'active' : ''} onClick={() => openBoard(tab)}>{t('chat.board')}</button>
            <button className={view === 'settings' ? 'active' : ''} onClick={() => goView('settings')}>{t('settings.title')}</button>
          </div>
          {active && (
            <div className="segmented">
              <button onClick={pause}>{t('action.pause')}</button>
              <button onClick={resume}>{t('action.resume')}</button>
            </div>
          )}
        </div>
      </header>

      {error && <div className="banner error">{error}</div>}

      {view !== 'settings' && !selectedCase && (
        <div className="empty-state">
          <p>{t('board.no_cases')}</p>
          <button className="btn primary" onClick={() => setSetupOpen(true)}>{t('chat.new_case')}</button>
        </div>
      )}

      {view === 'settings' && (
        <SettingsView locale={i18n.language} onBack={() => goView('chat')} />
      )}

      {selectedCase && board && view === 'chat' && (
        <ChatRoom
          cases={cases}
          caseData={selectedCase}
          board={board}
          run={run}
          events={events}
          roles={roles}
          busy={busy}
          onSelectCase={setSelectedId}
          onOpenSetup={() => setSetupOpen(true)}
          onOpenBoard={openBoard}
          onStart={start}
          onResume={resume}
          onSend={send}
          onQuote={setQuote}
        />
      )}

      {selectedCase && board && view === 'table' && (
        <TableRoom
          caseData={selectedCase}
          board={board}
          run={run}
          events={events}
          roles={roles}
          busy={busy}
          onStart={start}
          onResume={resume}
          onSend={send}
          onQuote={setQuote}
          onOpenBoard={() => openBoard('overview')}
        />
      )}

      {selectedCase && board && view === 'board' && (
        <main className="board-page">
          <BoardView
            data={board}
            run={run}
            events={events}
            tab={tab}
            onTabChange={setTab}
            onQuote={setQuote}
          />
          {tab === 'roundtable' && (
            <RoundtableView caseId={selectedId} run={run} events={events} onRunChanged={() => loadBoard(selectedId)} />
          )}
          {tab === 'report' && (
            <ReportView
              caseId={selectedId}
              version={board.report_version}
              versions={board.report_versions || (board.report_version ? [board.report_version] : [])}
              runId={run?.id}
              reportCase={selectedCase}
              onRefresh={() => loadBoard(selectedId)}
            />
          )}
          <footer className="disclaimer">{t('disclaimer.analysis')}</footer>
        </main>
      )}

      {setupOpen && (
        <div className="drawer-backdrop" onClick={() => setSetupOpen(false)}>
          <aside className="setup-drawer" onClick={(event) => event.stopPropagation()}>
            <div className="drawer-head">
              <h2>{t('chat.materials')}</h2>
              <button className="icon-btn" onClick={() => setSetupOpen(false)}>×</button>
            </div>
            <SetupPanel
              config={config}
              cases={cases}
              selected={selectedCase}
              onSelect={(id) => { setSelectedId(id); setSetupOpen(false) }}
              onCreated={async (created) => {
                await loadCases()
                setSelectedId(created.id)
                setSetupOpen(false)
              }}
              onChanged={() => loadBoard(selectedId)}
              onRunStarted={() => { loadBoard(selectedId); setSetupOpen(false) }}
            />
          </aside>
        </div>
      )}

      <QuoteModal
        caseId={selectedId}
        evidence={quote}
        source={board?.sources.find((item) => item.id === quote?.source_id)}
        onClose={() => setQuote(null)}
      />
    </div>
  )
}
