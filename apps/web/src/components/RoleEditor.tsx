import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'
import type { RoleDetail, RoleSummary } from '../types'

interface Props {
  role: RoleSummary
  locale: string
  onClose: () => void
  onSaved: () => void
  onError: (message: string) => void
}

const splitList = (value: string) =>
  value.split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean)

const joinLines = (value: string) =>
  value.split('\n').map((item) => item.trim()).filter(Boolean)

/**
 * 角色设定编辑器：改名字、使命、风格、方法步骤与方法门禁。
 * 文案改动写进 override 的 texts，结构改动写进 method_spec / scope。
 */
export default function RoleEditor({ role, locale, onClose, onSaved, onError }: Props) {
  const { t } = useTranslation()
  const [detail, setDetail] = useState<RoleDetail | null>(null)
  const [name, setName] = useState('')
  const [mission, setMission] = useState('')
  const [style, setStyle] = useState('')
  const [steps, setSteps] = useState('')
  const [checklist, setChecklist] = useState('')
  const [scale, setScale] = useState('')
  const [ceiling, setCeiling] = useState('low')
  const [forbidden, setForbidden] = useState('')
  const [required, setRequired] = useState('')
  const [accepts, setAccepts] = useState('')
  const [saving, setSaving] = useState(false)
  const errorRef = useRef(onError)

  useEffect(() => { errorRef.current = onError }, [onError])

  useEffect(() => {
    let live = true
    api.role(role.id, locale)
      .then((data) => {
        if (!live) return
        setDetail(data)
        setName(data.name || '')
        setMission(data.mission || '')
        setStyle(data.style || '')
        setSteps((data.method_steps || []).join('\n'))
        setChecklist((data.checklist || []).join('\n'))
        const spec = (data.raw?.method_spec || {}) as Record<string, any>
        setScale((spec.conclusion_scale || []).join(', '))
        setCeiling(spec.confidence_ceiling || 'low')
        setForbidden((spec.forbidden_inferences || []).join(', '))
        setRequired((spec.required_fields || []).join(', '))
        setAccepts(((data.raw?.scope?.accepts_sources) || []).join(', '))
      })
      .catch((exc) => errorRef.current(String(exc?.message || exc)))
    return () => { live = false }
  }, [role.id, locale])

  const save = async () => {
    if (!detail) return
    const raw = detail.raw || {}
    const nameKey = raw.display?.name_key
    const missionKey = raw.mission_key
    const styleKey = raw.identity?.style_key
    const stepKeys: string[] = raw.method_spec?.steps || []
    const checklistKeys: string[] = raw.checklist || []
    const stepLines = joinLines(steps)
    const checklistLines = joinLines(checklist)

    const texts: Record<string, string> = {}
    if (nameKey && name.trim()) texts[nameKey] = name.trim()
    if (missionKey && mission.trim()) texts[missionKey] = mission.trim()
    if (styleKey && style.trim()) texts[styleKey] = style.trim()
    // 步骤与清单的文案是绑在固定 key 上的，行数不一致会错位，这里截断到 key 数
    stepKeys.forEach((key, index) => {
      if (stepLines[index]) texts[key] = stepLines[index]
    })
    checklistKeys.forEach((key, index) => {
      if (checklistLines[index]) texts[key] = checklistLines[index]
    })

    if (stepLines.length > stepKeys.length) {
      onError(t('settings.role_steps_overflow', { max: stepKeys.length, defaultValue: `方法步骤最多 ${stepKeys.length} 条` }))
      return
    }

    setSaving(true)
    try {
      await api.overrideRole(role.id, {
        texts: { [locale]: texts },
        method_spec: {
          ...(raw.method_spec || {}),
          conclusion_scale: splitList(scale),
          confidence_ceiling: ceiling,
          forbidden_inferences: splitList(forbidden),
          required_fields: splitList(required),
        },
        scope: { ...(raw.scope || {}), accepts_sources: splitList(accepts) },
      })
      onSaved()
      onClose()
    } catch (exc) {
      onError(`${t('settings.role_save_failed', { defaultValue: '保存失败' })}: ${String((exc as Error)?.message || exc)}`)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="role-editor-mask" onClick={onClose}>
      <div className="role-editor" onClick={(event) => event.stopPropagation()}>
        <header className="role-editor-head">
          <div>
            <strong>{role.name}</strong>
            <small className="muted">{role.id}</small>
          </div>
          <button className="text-btn" onClick={onClose}>{t('action.close', { defaultValue: '关闭' })}</button>
        </header>

        {!detail ? (
          <p className="muted">{t('settings.loading', { defaultValue: '加载中…' })}</p>
        ) : (
          <div className="role-editor-body">
            <label className="role-field">
              <span>{t('settings.role_name', { defaultValue: '显示名' })}</span>
              <input value={name} onChange={(event) => setName(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_mission', { defaultValue: '使命' })}</span>
              <textarea rows={3} value={mission} onChange={(event) => setMission(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_style', { defaultValue: '表达风格' })}</span>
              <textarea rows={2} value={style} onChange={(event) => setStyle(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_steps', { defaultValue: '方法步骤（每行一步，顺序即执行顺序）' })}</span>
              <textarea rows={8} value={steps} onChange={(event) => setSteps(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_checklist', { defaultValue: '检查清单（每行一条）' })}</span>
              <textarea rows={4} value={checklist} onChange={(event) => setChecklist(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_scale', { defaultValue: '结论等级（逗号分隔，从弱到强）' })}</span>
              <input value={scale} onChange={(event) => setScale(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_ceiling', { defaultValue: '置信上限' })}</span>
              <select value={ceiling} onChange={(event) => setCeiling(event.target.value)}>
                {['high', 'medium', 'low', 'insufficient'].map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </label>
            <label className="role-field">
              <span>{t('settings.role_forbidden', { defaultValue: '禁止推断（逗号分隔）' })}</span>
              <input value={forbidden} onChange={(event) => setForbidden(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_required', { defaultValue: '必填字段（逗号分隔）' })}</span>
              <input value={required} onChange={(event) => setRequired(event.target.value)} />
            </label>
            <label className="role-field">
              <span>{t('settings.role_accepts', { defaultValue: '接受的材料类型（逗号分隔）' })}</span>
              <input value={accepts} onChange={(event) => setAccepts(event.target.value)} />
            </label>
          </div>
        )}

        <footer className="role-editor-foot">
          <button className="btn secondary" onClick={onClose}>{t('action.cancel', { defaultValue: '取消' })}</button>
          <button className="btn primary" disabled={!detail || saving} onClick={save}>
            {saving ? t('settings.saving', { defaultValue: '保存中…' }) : t('settings.role_save', { defaultValue: '保存' })}
          </button>
        </footer>
      </div>
    </div>
  )
}
