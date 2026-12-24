// What the pane draws: the status, the step, the pause line and button, then the figures, one Text per
// line and cut to the pane's width. Text from tickets and logs goes in as a string child only.
import type { Elements } from 'claude-code'

import type { FactoryGroup, FactoryPanel, FactoryReport } from '../types'
import { age, contractor, count, name, percent, UNKNOWN, usd } from './format'

export type PanelActions = { pause: () => Promise<void>; resume: () => Promise<void> }

type Control = { line: string; button: { key: 'pause' | 'cancel' | 'resume'; label: string; isPrimary: boolean } | null }

// The first row that fits wins.
function control(report: FactoryReport, busy: FactoryPanel['busy']): Control {
  const { status, pause, step } = report
  if (busy !== '') return { line: 'asking the factory...', button: null }
  const cancel = { key: 'cancel', label: 'Cancel pause', isPrimary: false } as const
  if (pause.pending) {
    if (step !== null) return { line: `pausing: finishes ${step.key} first`, button: cancel }
    if (status === 'sleeping') return { line: 'pausing: stops within seconds', button: cancel }
    return { line: 'pausing: stops before the next step', button: cancel }
  }
  if (status === 'running' || status === 'sleeping') {
    if (pause.supported) return { line: '', button: { key: 'pause', label: 'Pause after this step', isPrimary: true } }
    return { line: 'this run cannot pause: its dispatcher is older than 0.5.0', button: null }
  }
  const resume = { key: 'resume', label: 'Resume', isPrimary: true } as const
  if (status === 'paused') return { line: 'paused', button: resume }
  if (pause.requested && status !== 'done') return { line: 'a pause is still asked', button: resume }
  return { line: '', button: null }
}

function fit(text: string, columns: number): string {
  return text.length > columns ? text.slice(0, Math.max(1, columns)) : text
}

// Text over several lines of at most `columns`: at spaces where it can, inside a word where it must.
function wrap(text: string, columns: number): string[] {
  const width = Math.max(1, columns)
  const lines: string[] = []
  let line = ''
  for (const word of text.split(' ')) {
    let rest = word
    while (rest.length > width) {
      if (line !== '') lines.push(line)
      lines.push(rest.slice(0, width))
      rest = rest.slice(width)
      line = ''
    }
    if (line === '') line = rest
    else if (line.length + 1 + rest.length <= width) line += ` ${rest}`
    else {
      lines.push(line)
      line = rest
    }
  }
  if (line !== '') lines.push(line)
  return lines
}

function group(g: FactoryGroup): string {
  const t = g.tokens
  const tokens = t === null ? UNKNOWN : count(t.input + t.cache_write + t.cache_read + t.output)
  const gap = g.unknown_tokens > 0 || g.unknown_cost > 0 ? ` (${Math.max(g.unknown_tokens, g.unknown_cost)} unknown)` : ''
  return `${g.name}: ${g.sessions} sessions, ${usd(g.cost_usd)}, ${tokens} tokens${gap}`
}

// Why who works, and whether the contractor can be asked. Nothing for a report made before 1.1.0.
function staffing(r: FactoryReport): string[] {
  const st = r.staffing
  if (!st) return []
  const out = [`Who works: ${st.reason}`]
  if (st.contractor !== null) out.push(`Contractor: ${contractor(st.contractor)}`)
  return out
}

// The lines under the pause control: [text, isHeading].
function figures(r: FactoryReport): [string, boolean][] {
  const out: [string, boolean][] = []
  const tk = r.tickets
  out.push(['Progress', true], [`tickets ${tk.done}/${tk.total} done, ${tk.open} open, ${tk.dropped} dropped, ${tk.needs_user} need you`, false])
  for (const m of r.milestones) out.push([`${m.id} ${m.state} ${m.tickets_done}/${m.tickets_total}`, false])
  if (r.windows.length > 0) out.push(['Plan windows', true])
  for (const w of r.windows) {
    const limit = w.limit === null ? 'no limit' : `limit ${percent(w.limit)}`
    const resets = w.resets_in_s !== null && w.resets_in_s < 0 ? 'reset since the last reading' : `resets in ${age(w.resets_in_s)}`
    out.push([`${name(w.backend)} ${w.name} ${percent(w.utilization)}, ${limit}, ${resets}`, false])
  }
  out.push(['Totals', true], [group(r.totals), false])
  const workers = r.by_worker ?? []
  if (workers.length > 0) out.push(['By worker', true])
  for (const g of workers) out.push([group({ ...g, name: name(g.name) }), false])
  if (r.by_role.length > 0) out.push(['By role', true])
  for (const g of r.by_role) out.push([group(g), false])
  if (r.by_model.length > 0) out.push(['By model', true])
  for (const g of r.by_model) out.push([group(g), false])
  if (r.operations.length > 0) out.push(['Last operations', true])
  for (const o of r.operations) {
    const who = o.model === null ? '' : ` ${o.model}`
    const detail = o.detail === '' ? '' : ` ${o.detail}`
    out.push([`${o.at} ${o.key}${who} ${o.outcome} ${age(o.duration_s)} ${usd(o.cost_usd)}${detail}`, false])
  }
  return out
}

export function drawPanel(
  ui: Pick<Elements['terminal'], 'Box' | 'Text' | 'Button'>,
  panel: FactoryPanel | null,
  columns: number,
  act: PanelActions,
) {
  const { Box, Text, Button } = ui
  const report = panel === null ? null : panel.report
  if (panel === null || report === null) {
    return (
      <Box flexDirection="column">
        <Text dimColor>{fit(panel !== null && panel.error !== '' ? panel.error : 'No run yet.', columns)}</Text>
      </Box>
    )
  }
  const { line, button } = control(report, panel.busy)
  const s = report.step
  const step = s === null ? '' : `${s.role ?? s.kind} ${s.model ?? ''} ${s.effort ?? ''} ${age(s.age_s)}`.replace(/ +/g, ' ')
  return (
    <Box flexDirection="column">
      <Text bold>{fit(`${report.slug}: ${report.status}`, columns)}</Text>
      {report.message !== '' && <Text>{fit(report.message, columns)}</Text>}
      {step !== '' && <Text>{fit(step, columns)}</Text>}
      {wrap(line, columns).map((part, i) => (
        <Text key={`line${i}`}>{part}</Text>
      ))}
      {button !== null && (
        <Button key={button.key} variant={button.isPrimary ? 'primary' : 'secondary'} onPress={button.key === 'pause' ? act.pause : act.resume}>
          {button.label}
        </Button>
      )}
      {[...wrap(panel.notice, columns), ...wrap(panel.error, columns)].map((part, i) => (
        <Text key={`note${i}`} dimColor>
          {part}
        </Text>
      ))}
      {staffing(report)
        .flatMap(text => wrap(text, columns))
        .map((part, i) => (
          <Text key={`staff${i}`}>{part}</Text>
        ))}
      {figures(report).map(([text, isHeading], i) => (
        <Text key={String(i)} bold={isHeading}>
          {fit(text, columns)}
        </Text>
      ))}
    </Box>
  )
}
