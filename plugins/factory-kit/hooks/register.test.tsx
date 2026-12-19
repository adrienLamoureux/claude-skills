import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import type { FactoryReport } from '../types'
import { waitTarget, words } from './command'
import { rows, sample, variant } from './sample'

const PANE = {
  plugin: 'factory-kit',
  component: 'Pane',
  requestId: 'factory-run',
  props: { title: 'Factory run', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 20 }, view: {} },
} as const
const SURFACES = ['terminal', 'desktop', 'vscode', 'mobile'] as const

// `/factory-panel <args>`, as a person types it.
const typed = (args: string) =>
  ({ command: 'factory-panel', args, origin: { kind: 'composer' }, presentation: { isFullscreen: false, columns: 80 } }) as const
const SPACED = '/w/demo run'
const WAIT = `python3 -I /k/track.py wait "${SPACED}" --label t`

// The engine beneath the plugin: what `track.py report` prints, which panes are up, what `ui.open` says.
function world(on: On) {
  const w = {
    ran: [] as { argv: readonly string[]; init: unknown }[],
    opened: 0,
    body: JSON.stringify(sample),
    exitCode: 0,
    stderr: '',
    fails: false,
    say: 'asked\nthe last line\n',
    hold: null as Promise<void> | null,
    panes: [{ id: 'factory-run', title: 'Factory run', isShown: true, isFocused: false, isPlaced: true }],
    placed: true,
    reason: '',
    reports: () => w.ran.filter(one => one.argv[3] === 'report').length,
  }
  on('tool.call', () => ({ result: {} }))
  on('ui.panes', () => ({ value: w.panes }))
  on('ui.open', () => {
    w.opened += 1
    return { value: w.placed ? { isPlaced: true as const } : { isPlaced: false as const, reason: w.reason } }
  })
  on('process.run', async (_, e) => {
    w.ran.push({ argv: e.argv, init: e.init })
    const isReport = e.argv[3] === 'report'
    if (isReport && w.fails) return { deny: 'boom' }
    if (!isReport && w.hold !== null) await w.hold
    const out = isReport
      ? { exitCode: w.exitCode, stdout: w.exitCode === 0 ? w.body : '', stderr: w.stderr }
      : { exitCode: 0, stdout: w.say, stderr: '' }
    return { value: { ...out, isStdoutTruncated: false, isStderrTruncated: false } }
  })
  return w
}

// A wait the plugin sees, then the clock past the hook's one millisecond.
async function wait($: { tool: { call: (input: { tool: 'Bash'; command: string }) => Promise<unknown> } }, clock: { advance: (ms: number) => Promise<void> }) {
  await $.tool.call({ tool: 'Bash', command: WAIT })
  await clock.advance(1)
}

test('words splits like a shell', async () => {
  expect(words(`a 'b c' "d \\"e\\"" f\\ g`)).toEqual(['a', 'b c', 'd "e"', 'f g'])
  expect(words('a;b && c')).toEqual(['a', ';', 'b', ';', ';', 'c'])
  expect(words(`a 'x;y' "p|q"`)).toEqual(['a', 'x;y', 'p|q'])
  expect(words('a\nb')).toEqual(['a', ';', 'b'])
  expect(words(`x '' y`)).toEqual(['x', '', 'y'])
})

test('waitTarget names the repo of a track.py wait, or nothing', async () => {
  const t = '/k/track.py'
  expect(waitTarget(`python3 -I ${t} wait /r/demo`)).toBe('/r/demo')
  expect(waitTarget(`python3 ${t} wait "${SPACED}"`)).toBe(SPACED)
  expect(waitTarget(`python3 ${t} wait '${SPACED}' --label x`)).toBe(SPACED)
  expect(waitTarget(`python3 ${t} wait /w/demo\\ run`)).toBe(SPACED)
  expect(waitTarget(`python3 ${t} wait --label tracker --interval 10 --stall-s 600 /r`)).toBe('/r')
  expect(waitTarget(`python3 ${t} wait --interval=10 /r`)).toBe('/r')
  expect(waitTarget(`cd x && python3 -I ${t} wait /r > out.log 2>&1 &`)).toBe('/r')
  expect(waitTarget(`python3 ${t} wait $REPO`)).toBeNull()
  expect(waitTarget(`python3 ${t} wait "$REPO/x"`)).toBeNull()
  expect(waitTarget(`python3 ${t} wait \`pwd\``)).toBeNull()
  expect(waitTarget(`python3 ${t} wait /r/*`)).toBeNull()
  expect(waitTarget(`python3 ${t} summary /r`)).toBeNull()
  expect(waitTarget(`python3 ${t} report /r`)).toBeNull()
  expect(waitTarget(`python3 ${t} wait; echo /r`)).toBeNull()
  expect(waitTarget(`python3 ${t} wait --label`)).toBeNull()
  expect(waitTarget('ls -la')).toBeNull()
})

test('the Bash call goes on before the panel runs anything', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  expect(await $.tool.call({ tool: 'Bash', command: WAIT })).toEqual({ result: {} })
  expect(w.ran).toHaveLength(0)
  await clock.advance(1)
  const track = w.ran[0]?.argv[2] ?? ''
  expect(track).toMatch(/\/skills\/dispatch\/scripts\/track\.py$/)
  expect(w.ran[0]?.argv).toEqual(['python3', '-I', track, 'report', SPACED, '--json'])
  expect(w.opened).toBe(1)
})

test('a Bash call that is no wait runs nothing', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'ls' })
  await clock.advance(10000)
  expect(w.ran).toHaveLength(0)
})

test('a clock that throws leaves the call undenied', async ($, on) => {
  on('clock.after', () => {
    throw new Error('no timers today')
  })
  world(on)
  expect(await $.tool.call({ tool: 'Bash', command: WAIT })).toEqual({ result: {} })
})

test('an error while opening is no error of the call', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  w.fails = true
  expect(await $.tool.call({ tool: 'Bash', command: WAIT })).toEqual({ result: {} })
  await clock.advance(1)
  expect(w.opened).toBe(0)
})

test('the timer refreshes after 5 s and stops once the pane is gone', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await wait($, clock)
  expect(w.reports()).toBe(1)
  await clock.advance(5000)
  expect(w.reports()).toBe(2)
  w.panes[0]!.isPlaced = false
  await clock.advance(5000)
  expect(w.reports()).toBe(2)
  w.panes[0]!.isPlaced = true
  await clock.advance(5000)
  expect(w.reports()).toBe(3)
  w.panes.length = 0
  await clock.advance(30000)
  expect(w.reports()).toBe(3)
})

test('a pane closed by hand is not reopened by the next wait, but by the command', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  on('command.register', () => ({ value: { command: 'factory-panel' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await wait($, clock)
  expect(w.opened).toBe(1)
  w.panes.length = 0
  await wait($, clock)
  expect(w.opened).toBe(1)
  const ran = await $.command.run(typed(`"${SPACED}"`))
  expect(w.opened).toBe(2)
  expect(ran.text).toContain('opened')
  expect(w.ran[w.ran.length - 1]?.argv[4]).toBe(SPACED)
})

test('the command answers when the pane is not placed, and when the report fails', async ($, on) => {
  const w = world(on)
  on('command.register', () => ({ value: { command: 'factory-panel' } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  w.placed = false
  w.reason = 'the terminal is 100 columns wide'
  const waiting = await $.command.run(typed('/r'))
  expect(waiting.text).toContain('the terminal is 100 columns wide')
  expect(waiting.text).toContain('track.py report /r')
  w.exitCode = 2
  w.stderr = 'track: no .factory in /nowhere\n'
  const failed = await $.command.run(typed('/nowhere'))
  expect(failed.text).toContain('track: no .factory in /nowhere')
  const last = await $.command.run(typed(''))
  expect(last.text).toContain('no .factory')
  expect(w.ran[w.ran.length - 1]?.argv[4]).toBe('/nowhere')
})

test('each button sends exactly its command, on every surface', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await wait($, clock)
  const R = (w.ran[0]?.argv[2] ?? '').replace(/\/track\.py$/, '')
  const cases: { report: FactoryReport; key: string; argv: string[]; init: unknown }[] = [
    { report: sample, key: 'pause', argv: ['python3', '-I', `${R}/dispatcher.py`, 'pause', SPACED], init: undefined },
    {
      report: variant({ pause: { requested: true, pending: true } }),
      key: 'cancel',
      argv: ['python3', '-I', `${R}/launchd.py`, 'resume', SPACED, '--slug', 'demo'],
      init: { timeoutMs: 60000 },
    },
    {
      report: variant({ status: 'paused', step: null }),
      key: 'resume',
      argv: ['python3', '-I', `${R}/launchd.py`, 'resume', SPACED, '--slug', 'demo'],
      init: { timeoutMs: 60000 },
    },
  ]
  for (const one of cases) {
    w.body = JSON.stringify(one.report)
    await wait($, clock)
    for (const surface of SURFACES) {
      const ui = await $.ui.mount({ ...PANE, surface })
      const before = w.ran.length
      await ui.press({ key: one.key })
      const sent = w.ran.slice(before).filter(run => run.argv[3] !== 'report')
      expect(sent).toHaveLength(1)
      expect(sent[0]?.argv).toEqual(one.argv)
      expect(sent[0]?.init).toEqual(one.init)
      expect((await ui.find({ type: 'Text', text: /the last line/ }))?.text).toBe('the last line')
      await ui.unmount()
    }
  }
})

test('the pane shows the line of each row of the table and only its button', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  for (const row of rows.filter(one => one.busy === undefined)) {
    w.body = JSON.stringify(row.report)
    await wait($, clock)
    const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
    if (row.line !== '') expect((await ui.findAll({ type: 'Text' })).map(one => one.text)).toContain(row.line)
    const keys = (await ui.findAll({ type: 'Button' })).map(one => one.key)
    expect(keys).toEqual(row.button === '' ? [] : [row.button])
    await ui.unmount()
  }
})

test('an exit 2, bad JSON and a rejected run show an error', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await wait($, clock)
  const failures: { say: string; set: () => void }[] = [
    { say: 'track: no .factory in /w/demo run', set: () => { w.exitCode = 2; w.stderr = 'noise\ntrack: no .factory in /w/demo run\n' } },
    { say: 'track.py report printed no valid report', set: () => { w.exitCode = 0; w.body = '{not json' } },
    { say: 'factory-kit: $.process.run: boom', set: () => { w.fails = true } },
  ]
  for (const one of failures) {
    one.set()
    await clock.advance(5000)
    const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
    expect((await ui.find({ type: 'Text', text: one.say }))?.text).toBe(one.say)
    await ui.unmount()
    w.exitCode = 0
    w.body = JSON.stringify(sample)
    w.fails = false
  }
})

test('while a button command runs the pane says so and shows no button, then goes back', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await wait($, clock)
  let release = () => {}
  w.hold = new Promise<void>(done => { release = done })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const pressed = Promise.all([ui.press({ key: 'pause' }), ui.press({ key: 'pause' })])
  expect((await ui.find({ type: 'Text', text: 'asking the factory...' }))?.text).toBe('asking the factory...')
  expect(w.ran.filter(one => one.argv.includes('pause'))).toHaveLength(1)
  expect(await ui.findAll({ type: 'Button' })).toHaveLength(0)
  await clock.advance(5000)
  expect((await ui.find({ type: 'Text', text: 'asking the factory...' }))?.text).toBe('asking the factory...')
  release()
  await pressed
  expect((await ui.findAll({ type: 'Text' })).map(one => one.text)).not.toContain('asking the factory...')
  expect((await ui.findAll({ type: 'Button' })).map(one => one.key)).toEqual(['pause'])
  await ui.unmount()
})

test('a wait on a path with no report leaves the pane on its run, and the timer on its repo', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  await wait($, clock)
  w.exitCode = 2
  w.stderr = 'track: no .factory in relative/path\n'
  await $.tool.call({ tool: 'Bash', command: 'python3 -I /k/track.py wait relative/path' })
  await clock.advance(1)
  expect(w.ran[w.ran.length - 1]?.argv[4]).toBe('relative/path')
  w.exitCode = 0
  await clock.advance(5000)
  expect(w.ran[w.ran.length - 1]?.argv[4]).toBe(SPACED)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  const found = (await ui.findAll({ type: 'Text' })).map(one => one.text)
  expect(found).toContain('demo: running')
  expect(found.some(t => t.includes('no .factory'))).toBe(false)
  await ui.unmount()
})

test('a notice, an error and the cannot-pause line wrap over lines of 40 columns, losing nothing', async ($, on) => {
  const clock = mock.clock(on)
  const w = world(on)
  const notice = 'resume failed: start the run again the way you started it, see /r/.factory/dispatcher.log'
  w.say = `${notice}\n`
  w.body = JSON.stringify(variant({ pause: { supported: false } }))
  await wait($, clock)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal', props: { ...PANE.props, bodyColumns: 40 } })
  const cannot = 'this run cannot pause: its dispatcher is older than 0.5.0'
  expect((await ui.findAll({ type: 'Text' })).map(one => one.text).join(' ')).toContain(cannot)
  w.body = JSON.stringify(variant({ status: 'paused', step: null }))
  await clock.advance(5000)
  await ui.press({ key: 'resume' })
  w.exitCode = 2
  w.stderr = 'track: no .factory in /w/demo run, so the figures are those of the last reading\n'
  await clock.advance(5000)
  const found = (await ui.findAll({ type: 'Text' })).map(one => one.text)
  expect(found.filter(t => t.length > 40)).toEqual([])
  expect(found.join(' ')).toContain(notice)
  expect(found.join(' ')).toContain('track: no .factory in /w/demo run, so the figures are those of the last reading')
  await ui.unmount()
})
