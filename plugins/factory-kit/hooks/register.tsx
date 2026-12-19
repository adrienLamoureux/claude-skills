// The factory run panel: a pane that opens when a tracker sub-session runs `track.py wait`, refreshes
// from `track.py report --json`, and sends the pause and resume commands. Everything is best effort:
// a failure here must never touch the tool call that triggered it.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, Timer } from 'claude-code'

import type { FactoryPanel, FactoryReport } from '../types'
import { waitTarget, words } from './command'
import { drawPanel } from './view'

type Engine = EngineInterface

const PANE = 'factory-run'
const TITLE = 'Factory run'
const REFRESH_MS = 5000
const OPEN_DELAY_MS = 1
const RESUME_TIMEOUT_MS = 60000
const DEFAULT_REPO = '.'

// The reference is spelled in literals so the engine can list what the module reads. Change the shape tag
// when FactoryPanel changes: a stored value outlives a reload.
const panel = atom({ plugin: 'factory-kit', key: 'panel' } as const, null as FactoryPanel | null, { shape: 'panel-1' })

// Not drawn from, so not state: a reload forgets them, which only costs one more open.
let timer: Timer | null = null
let hasOpened = false
let inFlight = false
let running: FactoryPanel['busy'] = ''

const scripts = ($: Engine) => `${$.plugin.root}/skills/dispatch/scripts`

function lastLine(text: string): string {
  const lines = text.split('\n').map(line => line.trim()).filter(line => line !== '')
  return lines[lines.length - 1] ?? ''
}

function describe(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

function quote(arg: string): string {
  return /^[\w@%+=:,./-]+$/.test(arg) ? arg : `'${arg.replace(/'/g, "'\\''")}'`
}

// The report, or null when what came is not one. A panel built on a half report would throw while drawing.
function parseReport(text: string): FactoryReport | null {
  try {
    const got: unknown = JSON.parse(text)
    if (typeof got !== 'object' || got === null) return null
    const one = got as Partial<FactoryReport>
    const isReport = typeof one.repo === 'string' && typeof one.slug === 'string' && typeof one.status === 'string' &&
      typeof one.pause === 'object' && one.pause !== null
    return isReport ? (got as FactoryReport) : null
  } catch {
    return null
  }
}

// Runs `track.py report` and stores what came. True when a report loaded. A failed report for another repo
// replaces what the pane shows only when `isAsked`; `busy` follows the action running in this module, so a
// reload that lost the action also clears the stored busy.
async function refresh($: Engine, repo: string, isAsked: boolean): Promise<boolean> {
  inFlight = true
  try {
    let report: FactoryReport | null = null
    let error = ''
    try {
      const ran = await $.process.run(['python3', '-I', `${scripts($)}/track.py`, 'report', repo, '--json'])
      if (ran.exitCode !== 0) error = lastLine(ran.stderr) || `track.py report exited ${ran.exitCode}`
      else {
        report = parseReport(ran.stdout)
        if (report === null) error = 'track.py report printed no valid report'
      }
    } catch (err) {
      error = describe(err)
    }
    await update($, panel, prev => {
      if (report === null && !isAsked && prev !== null && prev.repo !== repo) return prev
      const keep = prev !== null && prev.repo === repo ? prev : null
      return {
        repo,
        report: report ?? (keep === null ? null : keep.report),
        error,
        notice: keep === null ? '' : keep.notice,
        busy: keep === null ? '' : running,
      }
    })
    return report !== null
  } finally {
    inFlight = false
  }
}

function stopTimer() {
  if (timer !== null) timer.cancel()
  timer = null
}

async function tick($: Engine) {
  try {
    const pane = (await $.ui.panes()).find(one => one.id === PANE)
    if (pane === undefined) return stopTimer()
    if (!pane.isPlaced || inFlight) return
    const current = await read($, panel)
    if (current !== null) await refresh($, current.repo, true)
  } catch {
    // The next tick tries again.
  }
}

function startTimer($: Engine) {
  if (timer === null) timer = $.clock.every(REFRESH_MS, () => void tick($))
}

type Opened = { is: 'opened' } | { is: 'waiting'; reason: string } | { is: 'error'; error: string } | { is: 'closed' }

// Refresh first, then open. Unasked (from the hook) it opens only when a report loaded, and never
// again once the person has closed the pane by hand; asked (the slash command) it opens whenever a report loads.
async function openPane($: Engine, repo: string, isAsked: boolean): Promise<Opened> {
  if (!(await refresh($, repo, isAsked))) {
    const current = await read($, panel)
    return { is: 'error', error: current === null ? '' : current.error }
  }
  if (!isAsked && hasOpened && !(await $.ui.panes()).some(one => one.id === PANE)) return { is: 'closed' }
  startTimer($)
  const placed = await $.ui.open({ id: PANE, title: TITLE })
  hasOpened = true
  return placed.isPlaced ? { is: 'opened' } : { is: 'waiting', reason: placed.reason }
}

// A button press: run the command, show its last line, refresh.
async function act($: Engine, which: 'pause' | 'resume') {
  const current = await read($, panel)
  const report = current === null ? null : current.report
  if (current === null || report === null || current.busy !== '' || running !== '') return
  const R = scripts($)
  running = which
  try {
    await update($, panel, prev => (prev === null ? prev : { ...prev, busy: which, notice: '' }))
  } catch (err) {
    running = ''
    throw err
  }
  let notice = ''
  try {
    const ran = which === 'pause'
      ? await $.process.run(['python3', '-I', `${R}/dispatcher.py`, 'pause', report.repo])
      : await $.process.run(['python3', '-I', `${R}/launchd.py`, 'resume', report.repo, '--slug', report.slug], { timeoutMs: RESUME_TIMEOUT_MS })
    notice = lastLine(ran.exitCode === 0 ? ran.stdout : ran.stderr) || (ran.exitCode === 0 ? '' : `${which} failed: exit ${ran.exitCode}`)
  } catch (err) {
    notice = describe(err)
  }
  running = ''
  try {
    await update($, panel, prev => (prev === null ? prev : { ...prev, busy: '' as const, notice }))
    await refresh($, current.repo, true)
  } catch {
    // The next tick tries again.
  }
}

export const register: Register = on => {
  // A `track.py wait` in a Bash call opens the panel, after the call has gone on its way.
  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const repo = waitTarget(e.command)
    if (repo !== null) $.clock.after(OPEN_DELAY_MS, () => void openPane($, repo, false).catch(() => undefined))
    return next(e)
  }).catch(($, e, next) => next(e))

  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'factory-panel',
      description: 'Open the factory run panel: usage, progress and a pause button',
      argumentHint: '[repo]',
    })
    return next(e)
  })

  on('command.run', { command: 'factory-panel' }, async ($, e) => {
    const arg = e.args.trim()
    const named = /['"\\]/.test(arg) ? (words(arg)[0] ?? '') : arg
    const last = await read($, panel)
    const repo = named !== '' ? named : last !== null && last.repo !== '' ? last.repo : DEFAULT_REPO
    try {
      const opened = await openPane($, repo, true)
      if (opened.is === 'opened') return { text: `Factory run panel opened for ${repo}.` }
      if (opened.is === 'waiting') {
        const command = `python3 -I ${quote(`${scripts($)}/track.py`)} report ${quote(repo)}`
        return { text: `Factory run panel is open but not shown yet (${opened.reason}). The same figures in text: ${command}` }
      }
      return { text: `Factory run panel: ${opened.is === 'error' ? opened.error : 'not opened'}` }
    } catch (err) {
      return { text: `Factory run panel: ${describe(err)}` }
    }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const ui = $.ui.resolve(e)
    const state = await read($, panel)
    return drawPanel(ui, state, e.props.bodyColumns, { pause: () => act($, 'pause'), resume: () => act($, 'resume') })
  })
}
