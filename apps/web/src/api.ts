import type {
  BoardResponse, CaseCard, ConfigResponse, ProviderModelsResult, ProvidersResponse, RoleDetail, RoleSummary, Run,
  SeatConfig, SeatsResponse, SeatTestResult, Source, StreamEvent,
} from './types'

const BASE = import.meta.env.VITE_API_BASE || ''
const API_KEY = import.meta.env.VITE_API_KEY || ''

export class ApiError extends Error {
  code: string
  params: Record<string, unknown>

  constructor(code: string, params: Record<string, unknown>) {
    super(`${code}: ${JSON.stringify(params)}`)
    this.code = code
    this.params = params
  }
}

function headers(extra: Record<string, string> = {}): Record<string, string> {
  return {
    ...(API_KEY ? { 'X-API-Key': API_KEY } : {}),
    ...extra,
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    cache: 'no-store',
    ...options,
    headers: headers({
      'Content-Type': 'application/json',
      ...(options?.headers as Record<string, string> || {}),
    }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(body?.error?.code || `http_${response.status}`, body?.error?.params || {})
  }
  return response.json() as Promise<T>
}

export const api = {
  config: () => request<ConfigResponse>('/api/config'),
  roles: (locale: string) => request<{ items: RoleSummary[] }>(`/api/roles?locale=${encodeURIComponent(locale)}`),
  /** 语音流：直接返回 Response，由播放器按块读取 PCM。 */
  ttsStream: (text: string, voice?: string) =>
    fetch(`${BASE}/api/tts/stream`, {
      method: 'POST',
      cache: 'no-store',
      headers: headers({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ text, voice }),
    }),
  role: (roleId: string, locale: string) =>
    request<RoleDetail>(`/api/roles/${roleId}?locale=${encodeURIComponent(locale)}`),
  overrideRole: (roleId: string, patch: Record<string, unknown>) =>
    request<{ id: string; override: Record<string, unknown> }>(`/api/roles/${roleId}/override`, {
      method: 'PUT', body: JSON.stringify({ patch }),
    }),
  resetRole: (roleId: string) =>
    request<{ id: string }>(`/api/roles/${roleId}/override`, { method: 'DELETE' }),
  seats: () => request<SeatsResponse>('/api/seats'),
  updateSeat: (seatId: string, payload: Record<string, unknown>) =>
    request<SeatConfig>(`/api/seats/${seatId}`, {
      method: 'PUT', body: JSON.stringify(payload),
    }),
  resetSeat: (seatId: string) =>
    request<{ seat: string; reset: boolean; exists: boolean }>(`/api/seats/${seatId}`, { method: 'DELETE' }),
  testSeat: (seatId: string) =>
    request<SeatTestResult>(`/api/seats/${seatId}/test`, { method: 'POST' }),
  providers: () => request<ProvidersResponse>('/api/providers'),
  providerModels: (payload: { base_url: string; api_key: string }) =>
    request<ProviderModelsResult>('/api/providers/models', {
      method: 'POST', body: JSON.stringify(payload),
    }),
  cases: () => request<{ items: CaseCard[] }>('/api/cases'),
  createCase: (payload: Partial<CaseCard>) => request<CaseCard>('/api/cases', {
    method: 'POST', body: JSON.stringify(payload),
  }),
  sources: (caseId: string) => request<{ items: Source[] }>(`/api/cases/${caseId}/sources`),
  addSource: (caseId: string, payload: Record<string, unknown>) => request<Source>(`/api/cases/${caseId}/sources`, {
    method: 'POST', body: JSON.stringify(payload),
  }),
  uploadSource: async (caseId: string, form: FormData) => {
    const response = await fetch(`${BASE}/api/cases/${caseId}/sources/upload`, {
      method: 'POST', body: form, headers: headers(),
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new ApiError(body?.error?.code || `http_${response.status}`, body?.error?.params || {})
    }
    return response.json() as Promise<Source>
  },
  board: (caseId: string) => request<BoardResponse>(`/api/cases/${caseId}/board`),
  latestRun: (caseId: string) => request<Run | null>(`/api/cases/${caseId}/runs/latest`),
  startRun: (caseId: string, mode: 'auto' | 'collab', roleIds?: string[]) => request<Run>(`/api/cases/${caseId}/runs`, {
    method: 'POST', body: JSON.stringify({ mode, role_ids: roleIds }),
  }),
  squad: (caseId: string) => request<{
    recommended: string[]
    reason: string
    profile: string
    lead_role_id: string
    reasons: Record<string, string>
    web_research_available: boolean
    roles: { id: string; name: string; seat: string; recommended: boolean }[]
  }>(`/api/cases/${caseId}/squad`),
  pause: (caseId: string, runId: string) => request<Run>(`/api/cases/${caseId}/runs/${runId}/pause`, { method: 'POST' }),
  resume: (caseId: string, runId: string) => request<Run>(`/api/cases/${caseId}/runs/${runId}/resume`, { method: 'POST' }),
  userInput: (caseId: string, runId: string, payload: Record<string, unknown>) =>
    request<{ routed_to: string[]; effects: string[] }>(`/api/cases/${caseId}/runs/${runId}/input`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
  translate: (caseId: string, payload: Record<string, unknown>) =>
    request<{ record: Record<string, unknown>; translation: Record<string, unknown> }>(`/api/cases/${caseId}/translate`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
  confirmReport: (caseId: string, version: number) =>
    request<{ version: number }>(`/api/cases/${caseId}/report/confirm?version=${version}`, { method: 'POST' }),
  regenerateReport: (caseId: string, runId?: string) =>
    request<{ run_id: string; previous_version: number; status: string }>(`/api/cases/${caseId}/report/regenerate`, {
      method: 'POST', body: JSON.stringify({ run_id: runId }),
    }),
  reportUrl: (caseId: string, format: 'md' | 'pdf' | 'docx', version?: number, confirmed = false) =>
    `${BASE}/api/cases/${caseId}/report?format=${format}${version ? `&version=${version}` : ''}${confirmed ? '&confirm=true' : ''}${API_KEY ? `&api_key=${encodeURIComponent(API_KEY)}` : ''}`,
  streamUrl: (caseId: string, runId: string, after = 0) =>
    `${BASE}/api/cases/${caseId}/runs/${runId}/events?after=${after}${API_KEY ? `&api_key=${encodeURIComponent(API_KEY)}` : ''}`,
  events: (caseId: string, runId: string, after = 0) =>
    request<{ items: StreamEvent[] }>(`/api/cases/${caseId}/runs/${runId}/events/snapshot?after=${after}`),
}

export function subscribe(
  url: string,
  onEvent: (event: StreamEvent) => void,
  onError?: (error: Event) => void,
): () => void {
  const source = new EventSource(url)
  source.onmessage = (message) => {
    try {
      onEvent(JSON.parse(message.data) as StreamEvent)
    } catch {
      // Ignore malformed display-only events.
    }
  }
  source.onerror = (error) => onError?.(error)
  return () => source.close()
}
