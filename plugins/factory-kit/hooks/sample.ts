// A report as `track.py report --json` prints it (the whole key set of C4), and one variant for each row
// of the panel's button table. The tests draw from these; track.py's own test asserts the same keys.
import type { FactoryReport } from '../types'

export const sample: FactoryReport = {
  version: 1,
  repo: '/w/demo run',
  slug: 'demo',
  generated_at: 1797673900.0,
  status: 'running',
  message: 'b:build:1 on claude (attempt 1)',
  beat_age_s: 4.0,
  step: { key: 'b:build:1', kind: 'build', ticket: 'b', role: 'builder', model: 'haiku', effort: 'medium', attempt: 1, age_s: 240.0 },
  pause: { supported: true, requested: false, pending: false },
  tickets: { total: 3, done: 1, dropped: 0, needs_user: 0, open: 2 },
  milestones: [{ id: 'm1', state: 'build', tickets_done: 1, tickets_total: 3 }],
  totals: {
    name: 'total',
    sessions: 3,
    unknown_tokens: 1,
    unknown_cost: 1,
    cost_usd: 0.43,
    tokens: { input: 1200, cache_write: 8000, cache_read: 90000, output: 2100 },
  },
  by_role: [
    {
      name: 'builder',
      sessions: 3,
      unknown_tokens: 1,
      unknown_cost: 1,
      cost_usd: 0.43,
      tokens: { input: 1200, cache_write: 8000, cache_read: 90000, output: 2100 },
    },
  ],
  by_model: [{ name: 'haiku', sessions: 3, unknown_tokens: 3, unknown_cost: 3, cost_usd: null, tokens: null }],
  by_worker: [
    {
      name: 'claude',
      sessions: 3,
      unknown_tokens: 1,
      unknown_cost: 1,
      cost_usd: 0.43,
      tokens: { input: 1200, cache_write: 8000, cache_read: 90000, output: 2100 },
    },
    { name: 'vibe', sessions: 1, unknown_tokens: 1, unknown_cost: 1, cost_usd: null, tokens: null },
  ],
  staffing: {
    who: 'claude',
    reason: 'Claude Code has 38% of its week left and neither limit is under its reserve.',
    until_in_s: null,
    contractor: { on: true, ready: false, kind: 'rate', reason: 'Vibe is rate limited.', until_in_s: 900.0 },
  },
  windows: [
    { backend: 'claude', name: 'five_hour', utilization: 0.62, limit: 0.85, limit_source: 'run', resets_in_s: 4800.0, seen_age_s: 12.0 },
  ],
  operations: [
    {
      kind: 'session',
      key: 'a:build:1',
      ticket: 'a',
      role: 'builder',
      model: 'haiku',
      effort: 'medium',
      t: 1797673650.0,
      at: '12-19 12:04',
      duration_s: 61.0,
      cost_usd: 0.04,
      tokens: { input: 1200, cache_write: 8000, cache_read: 90000, output: 2100 },
      outcome: 'progressed',
      detail: '',
    },
    {
      kind: 'gate',
      key: 'a:gate:1',
      ticket: 'a',
      role: null,
      model: null,
      effort: null,
      t: 1797673660.0,
      at: '12-19 12:04',
      duration_s: null,
      cost_usd: null,
      tokens: null,
      outcome: 'pass',
      detail: '',
    },
    {
      kind: 'suite',
      key: 'suite:3f9a1c2',
      ticket: 'a',
      role: null,
      model: null,
      effort: null,
      t: 1797673670.0,
      at: '12-19 12:04',
      duration_s: null,
      cost_usd: null,
      tokens: null,
      outcome: 'fail',
      detail: '2 red, 1 new, 0 told',
    },
  ],
}

type Pause = FactoryReport['pause']

// `sample` with the given fields replaced; `pause` is merged into the sample's own.
export function variant(patch: Partial<Omit<FactoryReport, 'pause'>> & { pause?: Partial<Pause> } = {}): FactoryReport {
  return { ...sample, ...patch, pause: { ...sample.pause, ...patch.pause } }
}

// One report per row of the panel's table (first match wins). The `line` and `button` are what that row shows.
export const rows: { name: string; report: FactoryReport; busy?: 'pause' | 'resume'; line: string; button: string }[] = [
  { name: 'busy', report: variant(), busy: 'pause', line: 'asking the factory...', button: '' },
  {
    name: 'pending with a step',
    report: variant({ pause: { requested: true, pending: true } }),
    line: 'pausing: finishes b:build:1 first',
    button: 'cancel',
  },
  {
    name: 'pending, sleeping',
    report: variant({ status: 'sleeping', step: null, pause: { requested: true, pending: true } }),
    line: 'pausing: stops within seconds',
    button: 'cancel',
  },
  {
    name: 'pending, no step',
    report: variant({ step: null, pause: { requested: true, pending: true } }),
    line: 'pausing: stops before the next step',
    button: 'cancel',
  },
  { name: 'running, supported', report: variant(), line: '', button: 'pause' },
  { name: 'sleeping, supported', report: variant({ status: 'sleeping', step: null }), line: '', button: 'pause' },
  {
    name: 'running, not supported',
    report: variant({ pause: { supported: false } }),
    line: 'this run cannot pause: its dispatcher is older than 0.5.0',
    button: '',
  },
  { name: 'paused', report: variant({ status: 'paused', step: null }), line: 'paused', button: 'resume' },
  {
    name: 'still asked',
    report: variant({ status: 'stopped', step: null, pause: { requested: true } }),
    line: 'a pause is still asked',
    button: 'resume',
  },
  { name: 'done', report: variant({ status: 'done', step: null }), line: '', button: '' },
]
