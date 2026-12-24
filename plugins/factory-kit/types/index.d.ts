// The factory-kit run panel: what `track.py report --json` prints (version 1) and what the pane keeps.

export type FactoryTokens = { input: number; cache_write: number; cache_read: number; output: number }

// One row of totals, by role or by model. Sums cover known figures only: null when none is known.
export type FactoryGroup = {
  name: string
  sessions: number
  unknown_tokens: number
  unknown_cost: number
  cost_usd: number | null
  tokens: FactoryTokens | null
}

// The step in flight: from state.step, else from the gate, verify or suite in flight (effort "", attempt 0).
export type FactoryStep = {
  key: string
  kind: string
  ticket: string | null
  role: string | null
  model: string | null
  effort: string
  attempt: number
  age_s: number | null
}

export type FactoryWindow = {
  backend: string
  name: string
  utilization: number | null
  limit: number | null
  limit_source: 'run' | 'config' | null
  resets_in_s: number | null
  seen_age_s: number | null
}

export type FactoryOperation = {
  kind: 'session' | 'gate' | 'verify' | 'suite'
  key: string
  ticket: string | null
  role: string | null
  model: string | null
  effort: string | null
  t: number
  at: string
  duration_s: number | null
  cost_usd: number | null
  tokens: FactoryTokens | null
  outcome: string
  detail: string
}

export type FactoryReport = {
  version: number
  repo: string
  slug: string
  generated_at: number
  status: 'running' | 'sleeping' | 'paused' | 'needs-user' | 'done' | 'stopped' | 'absent'
  message: string
  beat_age_s: number | null
  step: FactoryStep | null
  pause: { supported: boolean; requested: boolean; pending: boolean }
  tickets: { total: number; done: number; dropped: number; needs_user: number; open: number }
  milestones: { id: string; state: string; tickets_done: number; tickets_total: number }[]
  totals: FactoryGroup
  by_role: FactoryGroup[]
  by_model: FactoryGroup[]
  // Both are missing from a report made before 1.1.0.
  by_worker?: FactoryGroup[]
  staffing?: FactoryStaffing | null
  windows: FactoryWindow[]
  operations: FactoryOperation[]
}

export type FactoryContractor = {
  on: boolean
  ready: boolean
  kind: string
  reason: string
  until_in_s: number | null
}

// The last decision on who works. `until_in_s` is set for a hold with a known end.
export type FactoryStaffing = {
  who: string
  reason: string
  until_in_s: number | null
  contractor: FactoryContractor | null
}

// What the pane draws from. `report` is the last one that loaded; `error` is the last failure
// ('' when the latest refresh worked); `notice` is the answer to the last button; `busy` while one runs.
export type FactoryPanel = {
  repo: string
  report: FactoryReport | null
  error: string
  notice: string
  busy: '' | 'pause' | 'resume'
}

declare module 'claude-code' {
  interface PluginState {
    'factory-kit': { panel: Shaped<FactoryPanel | null> }
  }
}
