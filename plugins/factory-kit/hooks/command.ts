// Reading a Bash command line the way a shell would, just far enough to find what `track.py wait` watches.

const OPERATORS = ';&|<>()\n'
const SEPARATOR = ';'
const WAIT_VALUE_FLAGS = ['--label', '--interval', '--stall-s']
const UNSAFE_TARGET = /[$`*?]/

// Splits like a shell: single and double quotes, backslash. Each of ; & | < > ( ) and a newline
// becomes the word ';'. Nothing is expanded.
export function words(command: string): string[] {
  const out: string[] = []
  let word = ''
  let inWord = false
  let quote = ''
  const flush = () => {
    if (inWord) out.push(word)
    word = ''
    inWord = false
  }
  for (let i = 0; i < command.length; i++) {
    const c = command.charAt(i)
    if (quote === "'") {
      if (c === "'") quote = ''
      else word += c
    } else if (quote === '"') {
      if (c === '"') quote = ''
      else if (c === '\\' && i + 1 < command.length && '"\\$`'.includes(command.charAt(i + 1))) word += command.charAt(++i)
      else word += c
    } else if (c === '\\') {
      if (i + 1 < command.length) word += command.charAt(++i)
      inWord = true
    } else if (c === "'" || c === '"') {
      quote = c
      inWord = true
    } else if (OPERATORS.includes(c)) {
      flush()
      out.push(SEPARATOR)
    } else if (c === ' ' || c === '\t' || c === '\r') {
      flush()
    } else {
      word += c
      inWord = true
    }
  }
  flush()
  return out
}

// The repo a `track.py wait` in this command watches, or null when there is none or it cannot be
// known from the text alone (a variable, a glob, a command substitution, another subcommand).
export function waitTarget(command: string): string | null {
  const all = words(command)
  for (let i = 0; i + 1 < all.length; i++) {
    const script = (all[i] ?? '').split('/').pop()
    if (script !== 'track.py' || all[i + 1] !== 'wait') continue
    for (let j = i + 2; j < all.length; j++) {
      const w = all[j] ?? ''
      if (w === SEPARATOR) return null
      if (WAIT_VALUE_FLAGS.includes(w)) j++
      else if (!w.startsWith('-')) return w === '' || UNSAFE_TARGET.test(w) ? null : w
    }
    return null
  }
  return null
}
