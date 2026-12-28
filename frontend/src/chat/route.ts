import type { Kind, Mode } from '../api/chats'
import type { IconName } from '../shell/icons'

export type Action = { id: Mode; label: string; hint: string; icon: IconName; kind: Kind }

/** What a person can ask for by name. "Auto" reads the message and picks one of the others. */
export const ACTIONS: Action[] = [
  { id: 'auto', label: 'Auto', hint: 'Picks what fits your message', icon: 'spark', kind: 'ask' },
  { id: 'ask', label: 'Ask', hint: 'An answer that cites the code', icon: 'question', kind: 'ask' },
  { id: 'investigate', label: 'Find the cause', hint: 'A bug, an error message or something slow', icon: 'bug', kind: 'investigation' },
  { id: 'impact', label: 'Check impact', hint: 'What a change could break', icon: 'impact', kind: 'impact' },
  { id: 'plan', label: 'Plan', hint: 'How to make a change, with its evidence', icon: 'list', kind: 'plan' },
  { id: 'build', label: 'Build', hint: 'A plan first, then the change in a private copy', icon: 'hammer', kind: 'plan' },
  { id: 'review', label: 'Review', hint: 'Check a change against your rules', icon: 'eye', kind: 'review' },
]
export const actionOf = (mode: Mode): Action => ACTIONS.find(item => item.id === mode) ?? ACTIONS[0]
const BY_KIND: Record<Kind, Mode> = { ask: 'ask', investigation: 'investigate', impact: 'impact', plan: 'plan', build: 'build', review: 'review' }
export const actionForKind = (kind: Kind): Action => actionOf(BY_KIND[kind])

const DIFF = /^diff --git |^--- \S.*\r?\n\+\+\+ \S/m
const TRACE = /^Traceback \(most recent call last\)|^\s*File "[^"\n]+", line \d+|^\s+at .+:\d+:\d+\)?\s*$|^\s*(?:[\w.]+\.)?\w+(?:Error|Exception)\b\s*:/m
const REVIEW = /^review\b/
const IMPACT = /\b(?:impact|blast radius|depends? on|affect(?:s|ed)?|breaks?(?: if)?|safe to (?:change|remove|rename|delete|drop))\b/
const CAUSE = /^why\b|\bcaus(?:e|es|ing)\b|\broot cause\b|\bdebug\b|\bstopped working\b/
const SYMPTOM = /\b(?:crash(?:es|ed|ing)?|fail(?:s|ed|ing|ure)?|broken|bug|slow|hangs?|stuck|errors?|exception|wrong|incorrect|timeouts?|times out|not working|(?:does|is|did)(?:n[’']?t| not) work(?:ing)?)\b/
const QUESTION = /^(?:how|where|what|which|who|when|is|are|does|do|explain|show|list|describe|tell)\b/
const CHANGE = /^(?:add|build|change|convert|create|delete|drop|extract|fix|handle|implement|improve|introduce|make|migrate|move|optimi[sz]e|refactor|remove|rename|replace|rewrite|simplify|split|support|update|upgrade|use|write)\b/
const POLITE = /^(?:(?:please|can you|could you|would you|i want to|i'd like to|i need to|we need to|we should|let[’']?s|help me)\s+)+/

export const isPatch = (message: string) => DIFF.test(message)
/** The patch without the words around its start. */
export const patchOf = (message: string) => message.slice(message.search(/^(?:diff --git |--- )/m))

/**
 * What "Auto" does with a message: fixed rules on its words, never a model, so the same message
 * always leads to the same action. `why` finishes the sentence "This was chosen because …".
 */
export function choose(message: string, canAsk: boolean): { mode: Mode; why: string } {
  const text = message.trim().toLowerCase().replace(POLITE, '')
  if (isPatch(message)) return { mode: 'impact', why: 'the message holds a patch' }
  if (TRACE.test(message)) return { mode: 'investigate', why: 'the message holds an error message' }
  if (REVIEW.test(text)) return { mode: 'review', why: 'the message asks for a review' }
  const symptom = SYMPTOM.test(text)
  if (CHANGE.test(text) && !(/^fix\b/.test(text) && symptom)) return { mode: 'plan', why: 'the message asks for a change' }
  if (CAUSE.test(text)) return { mode: 'investigate', why: 'the message asks for a cause' }
  if (IMPACT.test(text)) return { mode: 'impact', why: 'the message asks what a change affects' }
  if (symptom && !QUESTION.test(text)) return { mode: 'investigate', why: 'the message describes a problem' }
  return canAsk ? { mode: 'ask', why: 'the message is a question' }
    : { mode: 'investigate', why: 'answering a question needs a model, and none is set up. This reads the code without one' }
}

const FILE = /(?:^|[\s"'`(])((?:[\w@.[\]-]+\/)*[\w@[\]-][\w@.[\]-]*\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs|css|html|sql|json|ya?ml|toml|md|cfg|ini|sh|go|rs|java|rb))\b/g
const NAMED = /`([A-Za-z_][\w.]*)`|\b([A-Za-z_][\w.]*)\(\)|", line \d+, in ([A-Za-z_]\w*)|\b([a-z0-9]+(?:_[a-z0-9]+)+)\b|\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b/g

/** Files and names written in the message. `root` turns the full paths of an error message into project paths. */
export function mentioned(message: string, root = ''): { locators: string[]; names: string[] } {
  const folder = root.replace(/\/+$/, '')
  const text = folder ? message.replaceAll(`${folder}/`, '') : message
  const locators = [...text.matchAll(FILE)].map(match => match[1])
  const names = [...text.replace(FILE, ' ').matchAll(NAMED)].map(match => match.slice(1).find(Boolean)!.split('.').at(-1)!)
  return { locators: [...new Set(locators)].slice(0, 16), names: [...new Set(names)].filter(name => name.length > 1).slice(0, 12) }
}
