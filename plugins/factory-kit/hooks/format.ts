import type { FactoryContractor } from '../types'

// Figures as short text. A figure that is not known reads `unknown`, never 0.
export const UNKNOWN = 'unknown'

// Ids as a person reads them. An id this list does not know is shown as it is.
const NAMES: Record<string, string> = {
  claude: 'Claude Code',
  agy: 'AGY Gemini',
  'agy-claude': 'AGY Claude',
  vibe: 'Vibe',
  'claude-backup': 'Claude Code (backup)',
}

export function name(id: string): string {
  return Object.hasOwn(NAMES, id) ? (NAMES[id] ?? id) : id
}

export function contractor(c: FactoryContractor): string {
  if (!c.on) return 'off'
  if (c.ready) return 'ready'
  // Nothing is wrong with Vibe here, and no order of this round will ask it.
  if (c.kind === 'batches') return 'not offered: no batch of work orders is left in this round, offered again in the next round or milestone'
  const s = c.until_in_s
  const again = s === null ? 'not asked again until you run capacity.py vibe-clear'
    : s <= 0 ? 'asked again at the next order' : `asked again in ${age(s)}`
  return `not available: ${c.reason.replace(/\.$/, '')}, ${again}`
}

export function count(n: number | null): string {
  if (n === null) return UNKNOWN
  if (n >= 1e6) return `${Math.round(n / 1e5) / 10}M`
  if (n >= 1e3) return `${Math.round(n / 1e3)}k`
  return String(Math.round(n))
}

export function usd(n: number | null): string {
  return n === null ? UNKNOWN : `$${n.toFixed(2)}`
}

export function age(s: number | null): string {
  if (s === null) return UNKNOWN
  const seconds = Math.abs(Math.round(s))
  if (seconds < 60) return `${seconds} s`
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes} min`
  const rest = minutes % 60
  return rest === 0 ? `${Math.floor(minutes / 60)} h` : `${Math.floor(minutes / 60)} h ${rest} min`
}

export function percent(x: number | null): string {
  return x === null ? UNKNOWN : `${Math.round(x * 100)}%`
}
