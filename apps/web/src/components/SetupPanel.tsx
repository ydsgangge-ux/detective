import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api'
import type { CaseCard, ConfigResponse, Locale } from '../types'

interface Props {
  config: ConfigResponse | null
  cases: CaseCard[]
  selected: CaseCard | null
  onSelect: (id: string) => void
  onCreated: (item: CaseCard) => void
  onChanged: () => void
  onRunStarted: () => void
}

const TIMEZONE_OPTIONS = [
  { value: 'Asia/Shanghai', labelKey: 'timezone.shanghai' },
  { value: 'Asia/Hong_Kong', labelKey: 'timezone.hong_kong' },
  { value: 'Asia/Tokyo', labelKey: 'timezone.tokyo' },
  { value: 'UTC', labelKey: 'timezone.utc' },
  { value: 'America/New_York', labelKey: 'timezone.new_york' },
  { value: 'America/Los_Angeles', labelKey: 'timezone.los_angeles' },
]

export function SetupPanel({ config, cases, selected, onSelect, onCreated, onChanged, onRunStarted }: Props) {
  const { t } = useTranslation()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [mode, setMode] = useState<'auto' | 'collab'>('auto')
  const [caseForm, setCaseForm] = useState({
    title: '',
    question: '',
    jurisdiction: 'generic',
    analysis_lang: 'zh-CN' as Locale,
    perspective: 'investigation',
    confidentiality: 'internal',
    parties: '',
    incident_date: '2026-01-01',
    timezone: 'Asia/Shanghai',
  })
  const [sourceForm, setSourceForm] = useState({
    title: '',
    type: 'witness_statement',
    lang: 'zh-CN',
    reliability_grade: 'C',
    content: '',
  })
  const [file, setFile] = useState<File | null>(null)
  const [squadRoles, setSquadRoles] = useState<{ id: string; name: string; seat: string; recommended: boolean }[]>([])
  const [squadInfo, setSquadInfo] = useState<{
    profile: string
    lead_role_id: string
    reason: string
    web_research_available: boolean
  } | null>(null)
  const [chosen, setChosen] = useState<string[]>([])

  useEffect(() => {
    if (!selected) {
      setSquadRoles([])
      setChosen([])
      setSquadInfo(null)
      return
    }
    api.squad(selected.id)
      .then((response) => {
        setSquadRoles(response.roles)
        setChosen(response.recommended)
        setSquadInfo({
          profile: response.profile,
          lead_role_id: response.lead_role_id,
          reason: response.reason,
          web_research_available: response.web_research_available,
        })
      })
      .catch(() => {
        setSquadRoles([])
        setChosen([])
        setSquadInfo(null)
      })
  }, [selected?.id])

  const toggleRole = (roleId: string, checked: boolean) =>
    setChosen((state) => (checked ? [...state.filter((id) => id !== roleId), roleId] : state.filter((id) => id !== roleId)))

  const errorText = (exc: unknown) => {
    if (exc instanceof ApiError) {
      const key = `error.${exc.code}`
      const translated = t(key, { ...exc.params, defaultValue: '' })
      return translated || `${exc.code}: ${JSON.stringify(exc.params)}`
    }
    return String(exc)
  }

  const caseField = (key: keyof typeof caseForm, value: string) =>
    setCaseForm((state) => ({ ...state, [key]: value }))
  const sourceField = (key: keyof typeof sourceForm, value: string) =>
    setSourceForm((state) => ({ ...state, [key]: value }))

  const createCase = async () => {
    setError('')
    if (!caseForm.title.trim()) {
      setError(t('error.invalid_input', { field: t('field.title') }))
      return
    }
    setBusy(true)
    try {
      const created = await api.createCase({
        ...caseForm,
        parties: caseForm.parties.split(/[,，]/).map((value) => value.trim()).filter(Boolean),
        ui_locale: caseForm.analysis_lang,
        require_entity_confirmation: false,
      })
      onCreated(created)
      setCaseForm((state) => ({ ...state, title: '', question: '', parties: '' }))
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  const addSource = async () => {
    setError('')
    if (!selected) {
      setError(t('error.not_found', { resource: t('notice.selected_case') }))
      return
    }
    if (!sourceForm.content.trim()) {
      setError(t('error.invalid_input', { field: t('field.source_content') }))
      return
    }
    setBusy(true)
    try {
      await api.addSource(selected.id, { ...sourceForm, lang: sourceForm.lang || selected.analysis_lang })
      setSourceForm((state) => ({ ...state, title: '', content: '' }))
      onChanged()
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  const uploadFile = async () => {
    setError('')
    if (!selected) {
      setError(t('error.not_found', { resource: t('notice.selected_case') }))
      return
    }
    if (!file) {
      setError(t('error.invalid_input', { field: t('field.file') }))
      return
    }
    setBusy(true)
    try {
      const form = new FormData()
      form.append('file', file)
      form.append('title', sourceForm.title || file.name)
      form.append('type', sourceForm.type)
      form.append('lang', sourceForm.lang)
      form.append('reliability_grade', sourceForm.reliability_grade)
      await api.uploadSource(selected.id, form)
      setFile(null)
      onChanged()
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  const startRun = async () => {
    setError('')
    if (!selected) {
      setError(t('error.not_found', { resource: t('notice.selected_case') }))
      return
    }
    setBusy(true)
    try {
      await api.startRun(selected.id, mode, chosen)
      onRunStarted()
    } catch (exc) {
      setError(errorText(exc))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="setup-grid">
      <div className="card">
        <div className="card-head">
          <h2>{t('action.create_case')}</h2>
          <span className="badge">P0</span>
        </div>
        <div className="form-grid">
          <label className="span-2">
            <span>{t('field.title')}</span>
            <input value={caseForm.title} onChange={(e) => caseField('title', e.target.value)} />
          </label>
          <label className="span-2">
            <span>{t('field.question')}</span>
            <input value={caseForm.question} onChange={(e) => caseField('question', e.target.value)} />
          </label>
          <label>
            <span>{t('field.jurisdiction')}</span>
            <select value={caseForm.jurisdiction} onChange={(e) => caseField('jurisdiction', e.target.value)}>
              {(config?.supported_jurisdictions || ['generic']).map((item) => (
                <option key={item} value={item}>{t(`jurisdiction.${item}`, { defaultValue: item })}</option>
              ))}
            </select>
          </label>
          <label>
            <span>{t('field.analysis_lang')}</span>
            <select value={caseForm.analysis_lang} onChange={(e) => caseField('analysis_lang', e.target.value)}>
              {(config?.supported_locales || ['zh-CN', 'en']).map((item) => (
                <option key={item} value={item}>{t(`locale.${item}`, { defaultValue: item })}</option>
              ))}
            </select>
          </label>
          <label>
            <span>{t('field.perspective')}</span>
            <select value={caseForm.perspective} onChange={(e) => caseField('perspective', e.target.value)}>
              {['investigation', 'prosecution', 'defense'].map((item) => (
                <option key={item} value={item}>{t(`perspective.${item}`, { defaultValue: item })}</option>
              ))}
            </select>
          </label>
          <label>
            <span>{t('field.confidentiality')}</span>
            <select value={caseForm.confidentiality} onChange={(e) => caseField('confidentiality', e.target.value)}>
              {['internal', 'confidential', 'public'].map((item) => (
                <option key={item} value={item}>{t(`confidentiality.${item}`, { defaultValue: item })}</option>
              ))}
            </select>
          </label>
          <label className="span-2">
            <span>{t('field.parties')}</span>
            <input value={caseForm.parties} onChange={(e) => caseField('parties', e.target.value)} placeholder={t('field.parties_placeholder')} />
          </label>
          <label>
            <span>{t('field.incident_date')}</span>
            <input type="date" value={caseForm.incident_date} onChange={(e) => caseField('incident_date', e.target.value)} />
          </label>
          <label>
            <span>{t('field.timezone')}</span>
            <select value={caseForm.timezone} onChange={(e) => caseField('timezone', e.target.value)}>
              {TIMEZONE_OPTIONS.map((item) => (
                <option key={item.value} value={item.value}>{t(item.labelKey)}</option>
              ))}
            </select>
          </label>
        </div>
        <div className="actions">
          <button className="btn primary" disabled={busy} onClick={createCase}>{t('action.create_case')}</button>
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <h2>{t('board.case_list')}</h2>
          <span className="badge">{cases.length}</span>
        </div>
        <div className="case-list">
          {cases.map((item) => (
            <button
              key={item.id}
              className={`case-chip ${selected?.id === item.id ? 'active' : ''}`}
              onClick={() => onSelect(item.id)}
            >
              <strong>{item.title}</strong>
              <small>{item.id} · {t(`jurisdiction.${item.jurisdiction}`, { defaultValue: item.jurisdiction })}</small>
            </button>
          ))}
          {cases.length === 0 && <p className="empty">{t('board.no_cases')}</p>}
        </div>
      </div>

      {selected && (
        <div className="card span-2">
          <div className="card-head">
            <h2>{t('action.upload_source')}</h2>
            <span className="pill">{selected.id}</span>
          </div>
          <div className="form-grid">
            <label>
              <span>{t('field.source_title')}</span>
              <input value={sourceForm.title} onChange={(e) => sourceField('title', e.target.value)} />
            </label>
            <label>
              <span>{t('field.source_type')}</span>
              <select value={sourceForm.type} onChange={(e) => sourceField('type', e.target.value)}>
                {(config?.source_types || ['document']).map((type) => (
                  <option key={type} value={type}>{t(`source_type.${type}`, { defaultValue: type })}</option>
                ))}
              </select>
            </label>
            <label>
              <span>{t('field.source_lang')}</span>
              <select value={sourceForm.lang} onChange={(e) => sourceField('lang', e.target.value)}>
                {(config?.supported_locales || ['zh-CN', 'en']).map((lang) => (
                  <option key={lang} value={lang}>{t(`locale.${lang}`, { defaultValue: lang })}</option>
                ))}
              </select>
            </label>
            <label>
              <span>{t('col.grade')}</span>
              <select value={sourceForm.reliability_grade} onChange={(e) => sourceField('reliability_grade', e.target.value)}>
                {['A', 'B', 'C', 'D', 'E', 'F'].map((grade) => (
                  <option key={grade} value={grade}>{t(`grade.${grade}`, { defaultValue: grade })}</option>
                ))}
              </select>
            </label>
            <label className="span-2">
              <span>{t('field.source_content')}</span>
              <textarea rows={6} value={sourceForm.content} onChange={(e) => sourceField('content', e.target.value)} />
            </label>
            <button className="btn primary span-2" disabled={busy} onClick={addSource}>{t('action.upload_source')}</button>
            <label className="span-2">
              <span>{t('field.file')}</span>
              <input type="file" accept=".txt,.md,.pdf,.docx" onChange={(e) => setFile(e.target.files?.[0] || null)} />
            </label>
            <button className="btn secondary span-2" disabled={busy || !file} onClick={uploadFile}>{t('action.upload_file')}</button>
          </div>
          <div className="card span-2">
            <div className="card-head">
              <h2>{t('squad.title')}</h2>
              <span className="badge">{chosen.length}/{squadRoles.length}</span>
            </div>
            <small className="muted">{t('squad.hint')}</small>
            {squadInfo && (
              <div className="squad-summary">
                <div>
                  <strong>{t('squad.profile')}：{t(`squad.profile.${squadInfo.profile}`, { defaultValue: squadInfo.profile })}</strong>
                  <span> · {t('squad.lead')}：{squadRoles.find((role) => role.id === squadInfo.lead_role_id)?.name || squadInfo.lead_role_id}</span>
                </div>
                <small className="muted">{squadInfo.reason}</small>
                <small className="muted">
                  {squadInfo.web_research_available ? t('squad.web_ready') : t('squad.web_missing')}
                </small>
              </div>
            )}
            <div className="squad-grid">
              {squadRoles.map((role) => (
                <label key={role.id} className={`squad-item ${chosen.includes(role.id) ? 'active' : ''}`}>
                  <input
                    type="checkbox"
                    checked={chosen.includes(role.id)}
                    onChange={(e) => toggleRole(role.id, e.target.checked)}
                  />
                  <span>{role.name}</span>
                  <small className="muted">{t(`seat.${role.seat}`, { defaultValue: role.seat })}</small>
                </label>
              ))}
            </div>
            <button
              type="button"
              className="btn secondary"
              onClick={() => setChosen(squadRoles.filter((role) => role.recommended).map((role) => role.id))}
            >
              {t('squad.reset')}
            </button>
          </div>
          <div className="run-controls">
            <div className="segmented">
              {(['auto', 'collab'] as const).map((item) => (
                <button key={item} className={mode === item ? 'active' : ''} onClick={() => setMode(item)}>
                  {t(`mode.${item}`)}
                </button>
              ))}
            </div>
            <button className="btn accent" disabled={busy} onClick={startRun}>{t('action.start_run')}</button>
          </div>
        </div>
      )}

      {error && <p className="error span-2">{error}</p>}
    </section>
  )
}
