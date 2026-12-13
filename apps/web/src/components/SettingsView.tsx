import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api'
import type { ProviderPreset, RoleSummary, SeatConfig } from '../types'
import RoleEditor from './RoleEditor'

interface Props {
  locale: string
  onBack: () => void
}

interface SeatDraft {
  provider: string
  model: string
  base_url: string
  api_key: string
  temperature: string
  max_tokens: string
}

const draftOf = (seat: SeatConfig): SeatDraft => ({
  provider: seat.provider,
  model: seat.model,
  base_url: seat.base_url,
  api_key: '',
  temperature: String(seat.temperature),
  max_tokens: String(seat.max_tokens),
})

const presetLabel = (preset: ProviderPreset, locale: string) =>
  locale === 'en' ? preset.name.en : preset.name.zh

const providerOfPreset = (preset: ProviderPreset) =>
  preset.api_style === 'anthropic' ? 'anthropic' : 'openai_compatible'

function useErrorText() {
  const { t } = useTranslation()
  return useCallback((exc: unknown) => {
    if (exc instanceof ApiError) {
      const translated = t(`error.${exc.code}`, { ...exc.params, defaultValue: '' })
      return translated || `${exc.code}: ${JSON.stringify(exc.params)}`
    }
    return String(exc)
  }, [t])
}

function SeatCard({
  seat,
  providers,
  presets,
  locale,
  onRefresh,
  onError,
}: {
  seat: SeatConfig
  providers: string[]
  presets: ProviderPreset[]
  locale: string
  onRefresh: () => Promise<void>
  onError: (message: string) => void
}) {
  const { t } = useTranslation()
  const describeError = useErrorText()
  const [draft, setDraft] = useState<SeatDraft>(() => draftOf(seat))
  const [keyTouched, setKeyTouched] = useState(false)
  const [busy, setBusy] = useState<'save' | 'test' | 'reset' | 'clear' | 'pull' | ''>('')
  const [status, setStatus] = useState('')
  const [presetId, setPresetId] = useState('')
  const [modelOptions, setModelOptions] = useState<string[]>([])

  const activePreset = presets.find((preset) => preset.id === presetId)
  const requiresKey = activePreset ? activePreset.requires_key !== false : true
  const modelListId = `seat-models-${seat.seat}`

  const persisted = [
    seat.source, seat.provider, seat.model, seat.base_url,
    seat.has_api_key, seat.temperature, seat.max_tokens,
  ].join('|')
  const persistedRef = useRef(persisted)
  useEffect(() => {
    if (persistedRef.current === persisted) return
    persistedRef.current = persisted
    setDraft(draftOf(seat))
    setKeyTouched(false)
  }, [persisted, seat])

  const field = (key: keyof SeatDraft) => (value: string) =>
    setDraft((state) => ({ ...state, [key]: value }))

  const applyPreset = (nextId: string) => {
    setPresetId(nextId)
    setStatus('')
    const preset = presets.find((item) => item.id === nextId)
    if (!preset) {
      setModelOptions([])
      return
    }
    setDraft((state) => ({
      ...state,
      provider: providerOfPreset(preset),
      base_url: preset.base_url || state.base_url,
      model: preset.models[0] ?? state.model,
    }))
    setModelOptions(preset.models)
  }

  const pullModels = async () => {
    setBusy('pull')
    setStatus('')
    try {
      const result = await api.providerModels({
        base_url: draft.base_url.trim(),
        api_key: draft.api_key.trim(),
      })
      if (result.ok) {
        setModelOptions(result.models)
        setStatus(t('settings.pull_models_ok', { count: result.models.length }))
      } else {
        setStatus(t('settings.pull_models_failed', { reason: result.error || 'error' }))
      }
    } catch (exc) {
      onError(describeError(exc))
    } finally {
      setBusy('')
    }
  }

  const payloadOf = () => ({
    provider: draft.provider,
    model: draft.model.trim(),
    base_url: draft.base_url.trim(),
    temperature: draft.temperature === '' ? 0 : Number(draft.temperature),
    max_tokens: draft.max_tokens === '' ? 2000 : Number(draft.max_tokens),
  })

  const save = async () => {
    setBusy('save')
    setStatus('')
    try {
      const body: Record<string, unknown> = payloadOf()
      if (keyTouched && requiresKey) body.api_key = draft.api_key.trim()
      const updated = await api.updateSeat(seat.seat, body)
      const warnings = (updated.warnings || []).map((code) => t(`settings.warning.${code}`))
      setStatus(warnings.length ? warnings.join('，') : t('settings.saved'))
      await onRefresh()
    } catch (exc) {
      onError(describeError(exc))
    } finally {
      setBusy('')
    }
  }

  const test = async () => {
    setBusy('test')
    setStatus('')
    try {
      const result = await api.testSeat(seat.seat)
      if (result.note === 'local_heuristic') {
        setStatus(t('settings.test_local'))
      } else if (result.ok) {
        setStatus(t('settings.test_ok', { ms: result.latency_ms }))
      } else {
        setStatus(t('settings.test_fail', { reason: result.error || result.note || 'error' }))
      }
    } catch (exc) {
      onError(describeError(exc))
    } finally {
      setBusy('')
    }
  }

  const clearKey = async () => {
    setBusy('clear')
    setStatus('')
    try {
      await api.updateSeat(seat.seat, { api_key: '' })
      setStatus(t('settings.saved'))
      await onRefresh()
    } catch (exc) {
      onError(describeError(exc))
    } finally {
      setBusy('')
    }
  }

  const reset = async () => {
    setBusy('reset')
    setStatus('')
    try {
      await api.resetSeat(seat.seat)
      await onRefresh()
    } catch (exc) {
      onError(describeError(exc))
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="card seat-card">
      <div className="card-head">
        <div className="seat-title">
          <h3>{t(`seat.${seat.seat}`, { defaultValue: seat.seat })}</h3>
          <small className="muted">
            {seat.seat} · {seat.source === 'runtime' ? t('settings.source_runtime') : t('settings.source_file')}
          </small>
        </div>
        <span className={`pill ${seat.configured ? 'ok' : ''}`}>
          {seat.configured ? t('settings.status_llm') : t('settings.status_local')}
        </span>
      </div>

      <div className="form-grid">
        <label>
          <span>{t('settings.preset')}</span>
          <select value={presetId} onChange={(e) => applyPreset(e.target.value)}>
            <option value="">{t('settings.preset_custom')}</option>
            {presets.map((preset) => (
              <option key={preset.id} value={preset.id}>
                {presetLabel(preset, locale)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>{t('settings.provider')}</span>
          <select value={draft.provider} onChange={(e) => field('provider')(e.target.value)}>
            {providers.map((provider) => (
              <option key={provider} value={provider}>
                {t(`provider.${provider}`, { defaultValue: provider })}
              </option>
            ))}
          </select>
        </label>
        <label className="span-2">
          <span>{t('settings.model')}</span>
          <div className="model-row">
            {modelOptions.length > 0 && (
              <select
                value={modelOptions.includes(draft.model) ? draft.model : ''}
                onChange={(e) => e.target.value && field('model')(e.target.value)}
                aria-label={t('settings.model_pick')}
              >
                <option value="">{t('settings.model_pick', { count: modelOptions.length })}</option>
                {modelOptions.map((model) => <option key={model} value={model}>{model}</option>)}
              </select>
            )}
            <input
              value={draft.model}
              list={modelListId}
              onChange={(e) => field('model')(e.target.value)}
              placeholder="gpt-4o-mini"
            />
            <button type="button" className="btn secondary" disabled={!!busy} onClick={pullModels}>
              {busy === 'pull' ? t('settings.loading') : t('settings.pull_models')}
            </button>
          </div>
          <datalist id={modelListId}>
            {modelOptions.map((model) => <option key={model} value={model} />)}
          </datalist>
          <small className="muted">{t('settings.model_hint')}</small>
        </label>
        <label className="span-2">
          <span>{t('settings.base_url')}</span>
          <input
            value={draft.base_url}
            onChange={(e) => field('base_url')(e.target.value)}
            placeholder="https://api.example.com/v1"
          />
        </label>
        <label className="span-2">
          <span>{t('settings.api_key')}</span>
          <input
            type="password"
            value={draft.api_key}
            disabled={!requiresKey}
            onChange={(e) => { setKeyTouched(true); field('api_key')(e.target.value) }}
            placeholder={!requiresKey
              ? t('settings.no_key_needed')
              : seat.has_api_key
                ? t('settings.key_saved', { mask: seat.api_key_masked })
                : t('settings.key_empty')}
          />
          {!requiresKey && <small className="muted">{t('settings.no_key_needed')}</small>}
        </label>
        <label>
          <span>{t('settings.temperature')}</span>
          <input
            type="number" step="0.1" min="0" max="2"
            value={draft.temperature}
            onChange={(e) => field('temperature')(e.target.value)}
          />
        </label>
        <label>
          <span>{t('settings.max_tokens')}</span>
          <input
            type="number" step="1" min="16" max="32768"
            value={draft.max_tokens}
            onChange={(e) => field('max_tokens')(e.target.value)}
          />
        </label>
      </div>

      <p className="muted seat-roles">
        {seat.roles.length
          ? t('settings.roles_using', { roles: seat.roles.join('、') })
          : t('settings.roles_none')}
        {seat.credential_source === 'env' ? ` · ${t('settings.credential_env')}` : ''}
      </p>

      <div className="actions">
        <button className="btn primary" disabled={!!busy} onClick={save}>
          {busy === 'save' ? t('settings.saving') : t('settings.save')}
        </button>
        <button className="btn" disabled={!!busy} onClick={test}>
          {busy === 'test' ? t('settings.testing') : t('settings.test')}
        </button>
        {seat.has_api_key && (
          <button className="btn secondary" disabled={!!busy} onClick={clearKey}>
            {t('settings.clear_key')}
          </button>
        )}
        {seat.source === 'runtime' && (
          <button className="btn secondary" disabled={!!busy} onClick={reset}>
            {t('settings.reset')}
          </button>
        )}
      </div>
      {status && <p className="seat-status">{status}</p>}
    </div>
  )
}

export function SettingsView({ locale, onBack }: Props) {
  const { t } = useTranslation()
  const describeError = useErrorText()
  const [seats, setSeats] = useState<SeatConfig[]>([])
  const [providers, setProviders] = useState<string[]>(['heuristic', 'openai_compatible'])
  const [presets, setPresets] = useState<ProviderPreset[]>([])
  const [envProvider, setEnvProvider] = useState('')
  const [roles, setRoles] = useState<RoleSummary[]>([])
  const [roleDraft, setRoleDraft] = useState<Record<string, string>>({})
  const [editingRole, setEditingRole] = useState<RoleSummary | null>(null)
  const [newSeat, setNewSeat] = useState({
    seat: '', provider: 'openai_compatible', model: '', base_url: '', api_key: '',
  })
  const [newPresetId, setNewPresetId] = useState('')
  const [newModelOptions, setNewModelOptions] = useState<string[]>([])
  const [newStatus, setNewStatus] = useState('')
  const [pulling, setPulling] = useState(false)
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    const [seatResponse, roleResponse] = await Promise.all([api.seats(), api.roles(locale)])
    setSeats(seatResponse.items)
    setProviders(seatResponse.providers.length ? seatResponse.providers : ['heuristic', 'openai_compatible'])
    setEnvProvider(seatResponse.env_provider)
    setRoles(roleResponse.items)
  }, [locale])

  useEffect(() => {
    api.providers()
      .then((response) => setPresets(response.items))
      .catch(() => setPresets([]))
  }, [])

  const newPreset = presets.find((preset) => preset.id === newPresetId)
  const newRequiresKey = newPreset ? newPreset.requires_key !== false : true

  const applyNewPreset = (nextId: string) => {
    setNewPresetId(nextId)
    setNewStatus('')
    const preset = presets.find((item) => item.id === nextId)
    if (!preset) {
      setNewModelOptions([])
      return
    }
    setNewSeat((state) => ({
      ...state,
      provider: providerOfPreset(preset),
      base_url: preset.base_url || state.base_url,
      model: preset.models[0] ?? state.model,
      api_key: preset.requires_key === false ? '' : state.api_key,
    }))
    setNewModelOptions(preset.models)
  }

  const pullNewModels = async () => {
    setPulling(true)
    setNewStatus('')
    try {
      const result = await api.providerModels({
        base_url: newSeat.base_url.trim(),
        api_key: newSeat.api_key.trim(),
      })
      if (result.ok) {
        setNewModelOptions(result.models)
        setNewStatus(t('settings.pull_models_ok', { count: result.models.length }))
      } else {
        setNewStatus(t('settings.pull_models_failed', { reason: result.error || 'error' }))
      }
    } catch (exc) {
      setError(describeError(exc))
    } finally {
      setPulling(false)
    }
  }

  useEffect(() => {
    setLoading(true)
    setError('')
    load()
      .catch((exc) => setError(describeError(exc)))
      .finally(() => setLoading(false))
  }, [load, describeError])

  const seatIds = seats.map((seat) => seat.seat)

  const applyRole = async (role: RoleSummary) => {
    const target = roleDraft[role.id] ?? role.seat ?? seatIds[0]
    if (!target) return
    setError('')
    try {
      await api.overrideRole(role.id, { model: { seat: target } })
      setRoleDraft((state) => {
        const next = { ...state }
        delete next[role.id]
        return next
      })
      await load()
    } catch (exc) {
      setError(describeError(exc))
    }
  }

  const resetRole = async (role: RoleSummary) => {
    setError('')
    try {
      await api.resetRole(role.id)
      setRoleDraft((state) => {
        const next = { ...state }
        delete next[role.id]
        return next
      })
      await load()
    } catch (exc) {
      setError(describeError(exc))
    }
  }

  const createSeat = async () => {
    const seatId = newSeat.seat.trim().toLowerCase()
    if (!/^[a-z][a-z0-9_]{1,39}$/.test(seatId)) {
      setError(t('error.invalid_input', { field: t('settings.seat_id') }))
      return
    }
    setCreating(true)
    setError('')
    try {
      const body: Record<string, unknown> = {
        provider: newSeat.provider,
        model: newSeat.model.trim(),
        base_url: newSeat.base_url.trim(),
      }
      if (newSeat.api_key.trim()) body.api_key = newSeat.api_key.trim()
      await api.updateSeat(seatId, body)
      setNewSeat({ seat: '', provider: 'openai_compatible', model: '', base_url: '', api_key: '' })
      setNewPresetId('')
      setNewModelOptions([])
      setNewStatus('')
      await load()
    } catch (exc) {
      setError(describeError(exc))
    } finally {
      setCreating(false)
    }
  }

  return (
    <main className="board-page settings-page">
      <div className="settings-head">
        <div>
          <h1>{t('settings.title')}</h1>
          <p className="muted">{t('settings.subtitle')}</p>
        </div>
        <button className="btn secondary" onClick={onBack}>{t('settings.back')}</button>
      </div>

      {error && <div className="banner error">{error}</div>}
      {envProvider && (
        <div className="banner warn">{t('settings.env_provider', { provider: envProvider })}</div>
      )}
      {loading && <p className="muted">{t('settings.loading')}</p>}

      <section className="settings-section">
        <h2>{t('settings.seats')}</h2>
        <p className="muted hint">{t('settings.seat_hint')}</p>
        <div className="seat-grid">
          {seats.map((seat) => (
            <SeatCard
              key={seat.seat}
              seat={seat}
              providers={providers}
              presets={presets}
              locale={locale}
              onRefresh={load}
              onError={setError}
            />
          ))}
        </div>
      </section>

      <section className="settings-section">
        <h2>{t('settings.new_seat')}</h2>
        <div className="card new-seat-card">
          <div className="form-grid">
            <label>
              <span>{t('settings.seat_id')}</span>
              <input
                value={newSeat.seat}
                onChange={(e) => setNewSeat((state) => ({ ...state, seat: e.target.value }))}
                placeholder="seat_local_qwen"
              />
            </label>
            <label>
              <span>{t('settings.preset')}</span>
              <select value={newPresetId} onChange={(e) => applyNewPreset(e.target.value)}>
                <option value="">{t('settings.preset_custom')}</option>
                {presets.map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {presetLabel(preset, locale)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>{t('settings.provider')}</span>
              <select
                value={newSeat.provider}
                onChange={(e) => setNewSeat((state) => ({ ...state, provider: e.target.value }))}
              >
                {providers.map((provider) => (
                  <option key={provider} value={provider}>
                    {t(`provider.${provider}`, { defaultValue: provider })}
                  </option>
                ))}
              </select>
            </label>
            <label className="span-2">
              <span>{t('settings.model')}</span>
              <div className="model-row">
                {newModelOptions.length > 0 && (
                  <select
                    value={newModelOptions.includes(newSeat.model) ? newSeat.model : ''}
                    onChange={(e) => e.target.value && setNewSeat((state) => ({ ...state, model: e.target.value }))}
                    aria-label={t('settings.model_pick')}
                  >
                    <option value="">{t('settings.model_pick', { count: newModelOptions.length })}</option>
                    {newModelOptions.map((model) => <option key={model} value={model}>{model}</option>)}
                  </select>
                )}
                <input
                  value={newSeat.model}
                  list="new-seat-models"
                  onChange={(e) => setNewSeat((state) => ({ ...state, model: e.target.value }))}
                  placeholder="qwen-plus"
                />
                <button type="button" className="btn secondary" disabled={pulling} onClick={pullNewModels}>
                  {pulling ? t('settings.loading') : t('settings.pull_models')}
                </button>
              </div>
              <datalist id="new-seat-models">
                {newModelOptions.map((model) => <option key={model} value={model} />)}
              </datalist>
              <small className="muted">{t('settings.model_hint')}</small>
            </label>
            <label>
              <span>{t('settings.base_url')}</span>
              <input
                value={newSeat.base_url}
                onChange={(e) => setNewSeat((state) => ({ ...state, base_url: e.target.value }))}
                placeholder="https://api.example.com/v1"
              />
            </label>
            <label>
              <span>{t('settings.api_key')}</span>
              <input
                type="password"
                value={newSeat.api_key}
                disabled={!newRequiresKey}
                placeholder={newRequiresKey ? '' : t('settings.no_key_needed')}
                onChange={(e) => setNewSeat((state) => ({ ...state, api_key: e.target.value }))}
              />
              {!newRequiresKey && <small className="muted">{t('settings.no_key_needed')}</small>}
            </label>
          </div>
          <p className="muted hint">{t('settings.add_existing_hint')}</p>
          {newStatus && <p className="seat-status">{newStatus}</p>}
          <div className="actions">
            <button className="btn primary" disabled={creating} onClick={createSeat}>
              {t('settings.create')}
            </button>
          </div>
        </div>
      </section>

      <section className="settings-section">
        <h2>{t('settings.roles')}</h2>
        <p className="muted hint">{t('settings.roles_hint')}</p>
        <div className="card">
          <div className="role-list">
            {roles.map((role) => {
              const current = roleDraft[role.id] ?? role.seat ?? ''
              const value = seatIds.includes(current) ? current : (seatIds[0] || '')
              return (
                <div className="role-row" key={role.id}>
                  <div className="role-name">
                    <strong>{role.name}</strong>
                    <small className="muted">{role.id}</small>
                  </div>
                  <select
                    value={value}
                    onChange={(e) => setRoleDraft((state) => ({ ...state, [role.id]: e.target.value }))}
                  >
                    {seatIds.map((seatId) => (
                      <option key={seatId} value={seatId}>
                        {t(`seat.${seatId}`, { defaultValue: seatId })}
                      </option>
                    ))}
                  </select>
                  <button className="btn primary" onClick={() => applyRole(role)}>{t('settings.role_save')}</button>
                  <button className="btn secondary" onClick={() => setEditingRole(role)}>
                    {t('settings.role_edit', { defaultValue: '编辑设定' })}
                  </button>
                  <button className="btn secondary" onClick={() => resetRole(role)}>{t('settings.role_reset')}</button>
                </div>
              )
            })}
          </div>
        </div>
      </section>

      <footer className="disclaimer">{t('settings.footer')}</footer>

      {editingRole && (
        <RoleEditor
          role={editingRole}
          locale={locale}
          onClose={() => setEditingRole(null)}
          onSaved={() => { void load() }}
          onError={(message) => setError(message)}
        />
      )}
    </main>
  )
}
