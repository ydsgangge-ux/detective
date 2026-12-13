import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api'
import type { Evidence, Source } from '../types'

interface Props {
  caseId: string
  evidence: Evidence | null
  source?: Source
  onClose: () => void
}

export function QuoteModal({ caseId, evidence, source, onClose }: Props) {
  const { t, i18n } = useTranslation()
  const [translated, setTranslated] = useState('')
  const [translationNote, setTranslationNote] = useState('')
  if (!evidence) return null
  const content = source?.content || ''
  const start = Math.max(0, evidence.locator.char_start ?? 0)
  const end = Math.min(content.length, evidence.locator.char_end ?? start + evidence.quote.length)
  const before = content.slice(0, start)
  const marked = content.slice(start, end) || evidence.quote
  const after = content.slice(end)

  const translate = async () => {
    setTranslationNote('')
    try {
      const result = await api.translate(caseId, {
        kind: 'evidence', record_id: evidence.id, field: 'quote', to_lang: i18n.language,
      })
      const text = String(result.translation.text || '')
      setTranslated(text)
      const notes = (result.translation.notes as string[] | undefined) || []
      if (notes.includes('provider_not_allowlisted')) setTranslationNote(t('notice.translation_blocked'))
      else if (notes.includes('translation_unavailable')) setTranslationNote(t('notice.show_original'))
      else setTranslationNote(t('notice.machine_translation'))
    } catch (exc) {
      setTranslationNote(exc instanceof ApiError ? exc.code : String(exc))
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(event) => event.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>{evidence.id}</h3>
            <p className="muted">{source?.title || evidence.source_id} · {t('status.verified')}</p>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="close">×</button>
        </div>
        <blockquote>{before}<mark>{marked}</mark>{after}</blockquote>
        {translated && <p className="translation">{translated}</p>}
        {translationNote && <p className="hint">{translationNote}</p>}
        <div className="modal-foot">
          <span className="tag">{evidence.quote_lang}</span>
          {evidence.tags.map((tag) => <span className="tag subtle" key={tag}>{tag}</span>)}
          <button className="btn secondary" onClick={translate}>{t('action.translate')}</button>
        </div>
      </div>
    </div>
  )
}
