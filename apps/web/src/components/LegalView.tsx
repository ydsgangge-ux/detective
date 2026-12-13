import { useTranslation } from 'react-i18next'
import type { Issue } from '../types'

interface Props {
  issues: Issue[]
  factOnly?: boolean
}

export function LegalView({ issues, factOnly }: Props) {
  const { t } = useTranslation()
  if (factOnly) {
    return <div className="panel"><p className="empty">{t('legal.fact_only')}</p></div>
  }
  return (
    <div className="legal-grid">
      {issues.map((issue) => (
        <article className="panel legal-card" key={issue.id}>
          <div className="card-head">
            <div>
              <span className="tag">{t(`issue.type.${issue.type}`)}</span>
              <h3>{issue.question}</h3>
            </div>
            <span className={`pill risk-${issue.risk_level}`}>{t(`risk.${issue.risk_level}`)}</span>
          </div>
          <div className="legal-meta">
            <span className="muted">{t('legal.rule_refs')}</span>
            <div className="tag-row">
              {issue.rule_refs.map((rule) => <code key={rule}>{rule}</code>)}
              {issue.needs_human_verification && <span className="tag high">{t('legal.rule_missing')}</span>}
            </div>
          </div>
          <div className="legal-args">
            <div>
              <span className="muted">{t('legal.pro')}</span>
              {issue.pro_arguments.map((arg, index) => <p key={index}>{arg}</p>)}
            </div>
            <div>
              <span className="muted">{t('legal.con')}</span>
              {issue.con_arguments.map((arg, index) => <p key={index}>{arg}</p>)}
            </div>
          </div>
          <div className="tag-row">
            {issue.related_evidence.map((id) => <code key={id}>{id}</code>)}
          </div>
        </article>
      ))}
      {!issues.length && <div className="panel"><p className="empty">{t('legal.no_issues')}</p></div>}
    </div>
  )
}
