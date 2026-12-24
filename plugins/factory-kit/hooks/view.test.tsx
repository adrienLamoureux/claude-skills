import { expect, mock, test } from 'claude-code/testing'
import type { TestBody } from 'claude-code/testing'
import type { On } from 'claude-code'

import { age, contractor, count, name, percent, usd } from './format'
import { sample, variant } from './sample'

const WAIT = 'python3 -I /k/track.py wait /r'
const SURFACES = ['terminal', 'desktop', 'vscode', 'mobile'] as const
const NASTY = '[x](http://e) <b>'

type Tester = Parameters<TestBody>[0]

function pane(surface: (typeof SURFACES)[number], bodyColumns: number) {
  return {
    plugin: 'factory-kit',
    component: 'Pane',
    requestId: 'factory-run',
    surface,
    props: { title: 'Factory run', isFocused: false, bodyColumns, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
  } as const
}

// Handlers go on once; `now.body` is what the next `report` prints.
function world(on: On) {
  const now = { body: '', clock: mock.clock(on) }
  on('tool.call', () => ({ result: {} }))
  on('ui.panes', () => ({ value: [{ id: 'factory-run', title: 'Factory run', isShown: true, isFocused: false, isPlaced: true }] }))
  on('ui.open', () => ({ value: { isPlaced: true as const } }))
  on('process.run', () => ({ value: { exitCode: 0, stdout: now.body, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }))
  return now
}

async function texts($: Tester, body: object, surface: (typeof SURFACES)[number], columns: number, now: { body: string; clock: { advance: (ms: number) => Promise<void> } }) {
  now.body = JSON.stringify(body)
  await $.tool.call({ tool: 'Bash', command: WAIT })
  await now.clock.advance(1)
  const ui = await $.ui.mount(pane(surface, columns))
  const found = (await ui.findAll({ type: 'Text' })).map(one => one.text)
  await ui.unmount()
  return found
}

test('format reads unknown for null and short for the rest', async () => {
  expect([count(null), usd(null), age(null), percent(null)]).toEqual(['unknown', 'unknown', 'unknown', 'unknown'])
  expect([count(950), count(340000), count(1200000), count(0)]).toEqual(['950', '340k', '1.2M', '0'])
  expect([usd(0.43), percent(0.62), age(4), age(240), age(4800), age(3600)]).toEqual(['$0.43', '62%', '4 s', '4 min', '1 h 20 min', '1 h'])
})

test('the pane draws the figures and reads unknown where there are none', async ($, on) => {
  const now = world(on)
  for (const surface of SURFACES) {
    const found = await texts($, sample, surface, 80, now)
    expect(found).toContain('demo: running')
    expect(found).toContain('builder haiku medium 4 min')
    expect(found).toContain('tickets 1/3 done, 2 open, 0 dropped, 0 need you')
    expect(found).toContain('Claude Code five_hour 62%, limit 85%, resets in 1 h 20 min')
    expect(found).toContain('haiku: 3 sessions, unknown, unknown tokens (3 unknown)')
    expect(found.some(t => t.includes('a:gate:1') && t.includes('unknown'))).toBe(true)
    expect(found.join('\n')).not.toMatch(/\$0\.00| 0 tokens/)
  }
})

test('ticket text shows literally and no line passes 40 columns', async ($, on) => {
  const now = world(on)
  const report = variant({
    operations: [{ ...sample.operations[0]!, key: `${NASTY}:build:1`, detail: 'x'.repeat(100) }],
    step: { ...sample.step!, key: NASTY },
  })
  for (const surface of SURFACES) {
    const found = await texts($, report, surface, 40, now)
    expect(found.some(t => t.includes(NASTY))).toBe(true)
    expect(found.filter(t => t.length > 40)).toEqual([])
  }
})

test('the pane says why, whether the contractor can be asked, and who did what', async ($, on) => {
  const now = world(on)
  const found = await texts($, sample, 'terminal', 120, now)
  expect(found).toContain('Who works: Claude Code has 38% of its week left and neither limit is under its reserve.')
  expect(found).toContain('Contractor: not available: Vibe is rate limited, asked again in 15 min')
  expect(found).toContain('By worker')
  expect(found.some(t => t.startsWith('Vibe: 1 sessions'))).toBe(true)
  const narrow = await texts($, sample, 'terminal', 30, now)
  expect(narrow.filter(t => t.length > 30)).toEqual([])
  const one = sample.staffing!.contractor!
  expect([contractor({ ...one, on: false }), contractor({ ...one, ready: true })]).toEqual(['off', 'ready'])
  expect(contractor({ ...one, until_in_s: null })).toContain('until you run capacity.py vibe-clear')
  expect(contractor({ ...one, kind: 'batches', until_in_s: 0 })).toBe('not offered: no batch of work orders is left in this round, offered again in the next round or milestone')
  expect([name('agy'), name('agy-claude'), name('claude-backup'), name('constructor')]).toEqual(['AGY Gemini', 'AGY Claude', 'Claude Code (backup)', 'constructor'])
})

test('a report made before 1.1.0 still draws', async ($, on) => {
  const now = world(on)
  const { by_worker: _workers, staffing: _staffing, ...old } = sample
  const found = await texts($, old, 'terminal', 80, now)
  expect(found).toContain('demo: running')
  expect(found).toContain('By role')
  expect(found).not.toContain('By worker')
  expect(found.some(t => t.startsWith('Who works'))).toBe(false)
})

test('with no report the pane says so, or shows the error', async ($, on) => {
  const clock = mock.clock(on)
  on('tool.call', () => ({ result: {} }))
  on('ui.panes', () => ({ value: [{ id: 'factory-run', title: 'Factory run', isShown: true, isFocused: false, isPlaced: true }] }))
  on('ui.open', () => ({ value: { isPlaced: true as const } }))
  on('process.run', () => ({ value: { exitCode: 2, stdout: '', stderr: 'track: no .factory in /r\n', isStdoutTruncated: false, isStderrTruncated: false } }))
  await $.tool.call({ tool: 'Bash', command: WAIT })
  await clock.advance(1)
  const ui = await $.ui.mount(pane('terminal', 60))
  expect((await ui.find({ type: 'Text', text: 'track: no .factory in /r' }))?.text).toBe('track: no .factory in /r')
  await ui.unmount()
})

test('a plan window that has reset says so, and one still to reset says when', async ($, on) => {
  const now = world(on)
  const window = sample.windows[0]!
  const found = await texts($, variant({ windows: [{ ...window, resets_in_s: -7200 }] }), 'terminal', 80, now)
  expect(found).toContain('Claude Code five_hour 62%, limit 85%, reset since the last reading')
  expect(found.join('\n')).not.toMatch(/resets in/)
  const later = await texts($, variant({ windows: [{ ...window, resets_in_s: null }] }), 'terminal', 80, now)
  expect(later).toContain('Claude Code five_hour 62%, limit 85%, resets in unknown')
})

test('a suite operation is drawn with its counts', async ($, on) => {
  const now = world(on)
  const found = await texts($, sample, 'terminal', 80, now)
  expect(found.some(t => t.includes('suite:3f9a1c2') && t.includes('fail') && t.includes('2 red, 1 new, 0 told'))).toBe(true)
})
