import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api'
import type { CaseCard } from '../types'

interface Props {
  caseId: string
  version: number
  reportCase: CaseCard
}

export function ReportView({ caseId, version, reportCase }: Props) {
  const { t } = useTranslation()
  const [markdown, setMarkdown] = useState('')
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [confirming, setConfirming] = useState(false)

  useEffect(() => {
    if (!version) {
      setMarkdown('')
      return
    }
    fetch(api.reportUrl(caseId, 'md', version))
      .then((response) => response.text())
      .then(setMarkdown)
      .catch((exc) => setError(String(exc)))
  }, [caseId, version])

  const confirm = async (checked: boolean) => {
    if (!checked || !version) {
      setConfirmed(false)
      return
    }
    setConfirming(true)
    setError('')
    try {
      await api.confirmReport(caseId, version)
      setConfirmed(true)
    } catch (exc) {
      setError(exc instanceof ApiError ? exc.code : String(exc))
    } finally {
      setConfirming(false)
    }
  }

  return (
    <div className="report-view">
      <div className="report-actions">
        <span className="muted">{reportCase.title} · v{version}</span>
        {(['md', 'pdf', 'docx'] as const).map((format) => (
          <a
            key={format}
            className={`btn secondary ${!confirmed && format !== 'md' ? 'disabled-link' : ''}`}
            href={confirmed || format === 'md' ? api.reportUrl(caseId, format, version, confirmed) : undefined}
            download
            aria-disabled={!confirmed && format !== 'md'}
          >
            {t('report.download')} {format.toUpperCase()}
          </a>
        ))}
      </div>
      <label className="confirm-row">
        <input type="checkbox" checked={confirmed} disabled={confirming || !version} onChange={(e) => confirm(e.target.checked)} />
        <span>{t('report.confirm_review')}</span>
      </label>
      {!confirmed && <p className="hint">{t('report.confirm_required')}</p>}
      {error && <p className="error">{error}</p>}
      {version ? <pre className="report-markdown">{markdown}</pre> : <p className="empty">{t('notice.no_run')}</p>}
    </div>
  )
}
