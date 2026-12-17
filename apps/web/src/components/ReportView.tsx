import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api'
import type { CaseCard } from '../types'

interface Props {
  caseId: string
  version: number
  versions?: number[]
  runId?: string
  reportCase: CaseCard
  onRefresh?: () => Promise<void>
}

export function ReportView({ caseId, version, versions = [], runId, reportCase, onRefresh }: Props) {
  const { t } = useTranslation()
  const [markdown, setMarkdown] = useState('')
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [selected, setSelected] = useState(version)
  const [regenerating, setRegenerating] = useState(false)

  useEffect(() => {
    setSelected(version)
    setConfirmed(false)
  }, [version])

  useEffect(() => {
    if (!selected) {
      setMarkdown('')
      return
    }
    fetch(api.reportUrl(caseId, 'md', selected))
      .then((response) => response.text())
      .then(setMarkdown)
      .catch((exc) => setError(String(exc)))
  }, [caseId, selected])

  const confirm = async (checked: boolean) => {
    if (!checked || !selected) {
      setConfirmed(false)
      return
    }
    setConfirming(true)
    setError('')
    try {
      await api.confirmReport(caseId, selected)
      setConfirmed(true)
    } catch (exc) {
      setError(exc instanceof ApiError ? exc.code : String(exc))
    } finally {
      setConfirming(false)
    }
  }

  const regenerate = async () => {
    setRegenerating(true)
    setError('')
    const startVersion = version
    try {
      await api.regenerateReport(caseId, runId)
      for (let i = 0; i < 75; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 2000))
        const latest = await api.board(caseId)
        if (latest.report_version > startVersion) {
          await onRefresh?.()
          setSelected(latest.report_version)
          setConfirmed(false)
          return
        }
      }
      setError(t('report.regenerate_timeout'))
    } catch (exc) {
      setError(exc instanceof ApiError ? exc.code : String(exc))
    } finally {
      setRegenerating(false)
    }
  }

  const availableVersions = Array.from(new Set([version, ...versions].filter(Boolean))).sort((a, b) => b - a)

  return (
    <div className="report-view">
      <div className="report-actions">
        <span className="muted">{reportCase.title} · v{selected}</span>
        {availableVersions.length > 1 && (
          <label className="version-picker">
            {t('report.version')}
            <select
              value={selected}
              disabled={regenerating}
              onChange={(event) => {
                setSelected(Number(event.target.value))
                setConfirmed(false)
              }}
            >
              {availableVersions.map((item) => (
                <option key={item} value={item}>
                  v{item}{item === version ? t('report.latest_suffix') : ''}
                </option>
              ))}
            </select>
          </label>
        )}
        <button className="btn secondary" onClick={regenerate} disabled={regenerating || !runId}>
          {regenerating ? t('report.regenerating') : t('report.regenerate')}
        </button>
        {(['md', 'pdf', 'docx'] as const).map((format) => (
          <a
            key={format}
            className={`btn secondary ${!confirmed && format !== 'md' ? 'disabled-link' : ''}`}
            href={confirmed || format === 'md' ? api.reportUrl(caseId, format, selected, confirmed) : undefined}
            download
            aria-disabled={!confirmed && format !== 'md'}
          >
            {t('report.download')} {format.toUpperCase()}
          </a>
        ))}
      </div>
      {availableVersions.length > 1 && (
        <p className="hint">{t('report.version_hint')}</p>
      )}
      <label className="confirm-row">
        <input type="checkbox" checked={confirmed} disabled={confirming || !selected} onChange={(e) => confirm(e.target.checked)} />
        <span>{t('report.confirm_review')}</span>
      </label>
      {!confirmed && <p className="hint">{t('report.confirm_required')}</p>}
      {error && <p className="error">{error}</p>}
      {selected ? <pre className="report-markdown">{markdown}</pre> : <p className="empty">{t('notice.no_run')}</p>}
    </div>
  )
}
