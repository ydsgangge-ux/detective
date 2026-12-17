export type Locale = 'zh-CN' | 'en'

export interface CaseCard {
  id: string
  title: string
  question: string
  jurisdiction: string
  analysis_lang: Locale
  ui_locale: Locale
  perspective: string
  confidentiality: string
  parties: string[]
  incident_date: string
  timezone: string
  require_entity_confirmation?: boolean
  fact_only?: boolean
  jurisdiction_supported?: boolean
  source_langs?: string[]
  report_langs?: string[]
  created_at: string
  updated_at: string
}

export interface Source {
  id: string
  title: string
  type: string
  lang: string
  content: string
  reliability_grade: string
  origin: string
  integrity: { hash: string; chain_of_custody_complete?: string }
}

export interface Run {
  id: string
  case_id: string
  status: 'draft' | 'running' | 'waiting' | 'paused' | 'done' | 'failed'
  phase: string
  mode: 'auto' | 'collab'
  role_ids?: string[]
  phase_index: number
  cursor?: number
  error?: { code: string; params: Record<string, unknown> }
  created_at: string
}

export interface Evidence {
  id: string
  source_id: string
  quote: string
  quote_lang: string
  locator: { page?: number; para?: number; char_start: number; char_end: number }
  credibility: number
  tags: string[]
  verified: boolean
  kind?: string
}

export interface Gap {
  id: string
  question: string
  helps_discriminate: string[]
  suggested_sources: string[]
  priority: 'high' | 'medium' | 'low'
  legal_note_code?: string
}

export interface Claim {
  id: string
  kind: 'fact' | 'inference' | 'speculation'
  statement: string
  supports: string[]
  derived_from: string[]
  lang: string
}

export interface Hypothesis {
  id: string
  title: string
  statement: string
  status: string
  untested_predictions: string[]
  supporting: string[]
  lang?: string
}

export interface MatrixCell {
  id: string
  evidence_id: string
  hypothesis_id: string
  rating: 'CC' | 'C' | 'N' | 'I' | 'II'
  diagnosticity: 'high' | 'medium' | 'low'
  disagreement: boolean
  rationale: string
}

export interface Issue {
  id: string
  type: 'admissibility' | 'element_of_offense' | 'procedure' | 'sentencing' | 'civil_liability'
  question: string
  rule_refs: string[]
  rule_validation?: { valid: boolean; found: string[]; missing: string[] }
  related_evidence: string[]
  pro_arguments: string[]
  con_arguments: string[]
  risk_level: 'high' | 'medium' | 'low'
  status: string
  needs_human_verification?: boolean
  translations?: Record<string, unknown>
}

export interface BoardRecord {
  id: string
  [key: string]: unknown
}

export interface BudgetStatus {
  used: number
  max: number
  pct: number
  warn_at_pct: number
  exceeded: boolean
}

export interface BoardResponse {
  case: CaseCard
  sources: Source[]
  runs: Run[]
  board: Record<string, BoardRecord[]>
  report_version: number
  report_versions?: number[]
  budget?: BudgetStatus
}

export interface StreamEvent {
  seq: number
  type: string
  ts: string
  [key: string]: unknown
}

export interface ConfigResponse {
  supported_locales: string[]
  supported_jurisdictions: string[]
  source_types: string[]
  model_mode: string
  disclaimers: string[]
}

export interface SeatConfig {
  seat: string
  provider: string
  model: string
  base_url: string
  api_key_masked: string
  has_api_key: boolean
  credential_source: 'runtime' | 'env' | 'none'
  source: 'runtime' | 'file'
  temperature: number
  max_tokens: number
  configured: boolean
  roles: string[]
  warnings?: string[]
}

export interface SeatsResponse {
  items: SeatConfig[]
  providers: string[]
  env_provider: string
}

export interface ProviderPreset {
  id: string
  name: { zh: string; en: string }
  api_style: 'openai' | 'anthropic'
  base_url: string
  console_url?: string
  key_hint?: string
  requires_key?: boolean
  models: string[]
}

export interface ProvidersResponse {
  items: ProviderPreset[]
}

export interface ProviderModelsResult {
  ok: boolean
  models: string[]
  error?: string
}

export interface SeatTestResult {
  seat: string
  provider: string
  model: string
  ok: boolean
  latency_ms: number
  note?: string | null
  error?: string | null
}

export interface RoleSummary {
  id: string
  name: string
  seat?: string
  temperature?: number
}

/** 设置页编辑角色时用的完整定义（含方法门禁与原始 yaml 结构）。 */
export interface RoleDetail extends RoleSummary {
  mission: string
  style: string
  method_steps: string[]
  checklist: string[]
  raw: Record<string, any>
}
