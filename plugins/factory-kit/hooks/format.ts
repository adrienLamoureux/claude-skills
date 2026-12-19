// Figures as short text. A figure that is not known reads `unknown`, never 0.
export const UNKNOWN = 'unknown'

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
