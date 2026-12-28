import type { IconName } from './shell/icons'

/** Every address in the app. Build links with `pageHref`: it encodes all values. */
export type PageId =
  | 'home' | 'chat' | 'setup' | 'snapshot' | 'ask' | 'search' | 'explore' | 'architecture' | 'flows' | 'explain'
  | 'investigate' | 'impact' | 'plan' | 'build' | 'failures' | 'reviews' | 'claims'
  | 'models' | 'memory' | 'artifacts' | 'visual' | 'runs' | 'evaluations' | 'integrations' | 'skills' | 'lab'

export type Page = {
  id: PageId
  /** The heading, the document title and the search entry. */
  label: string
  /** The page reads one snapshot. The shell resolves it, or offers to take one. */
  snapshot: boolean
}
/** One entry of the Tools menu. A tool with several pages shows them as tabs. */
export type Tool = { label: string; hint: string; icon: IconName; pages: Page[] }
export type ToolGroup = { label: string; tools: Tool[] }

const page = (id: PageId, label: string, snapshot = false): Page => ({ id, label, snapshot })
const tool = (label: string, icon: IconName, hint: string, ...pages: Page[]): Tool => ({ label, icon, hint, pages })

export const TOOLS: ToolGroup[] = [
  { label: 'Code', tools: [
    tool('Browse code', 'code', 'Files, functions, endpoints and tables', page('explore', 'Browse code', true), page('search', 'Search text', true)),
    tool('Code map', 'map', 'What depends on what', page('architecture', 'Code map', true)),
    tool('Flows', 'route', 'What happens, step by step', page('flows', 'Flows', true))] },
  { label: 'Checks', tools: [
    tool('Claims', 'seal', 'Test a statement against the code', page('claims', 'Claims')),
    tool('Screens', 'screen', 'Compare pictures of a screen', page('visual', 'Screens')),
    tool('Evaluations', 'chart', 'Measure how well answers do', page('evaluations', 'Evaluations'), page('lab', 'Retrieval lab')),
    tool('Activity', 'clock', 'What BuildLens did, and what failed', page('runs', 'Activity'), page('failures', 'Debug'))] },
  { label: 'Knowledge', tools: [
    tool('Memory', 'memory', 'Facts kept about this project', page('memory', 'Memory')),
    tool('Skills', 'book', 'Instructions for repeated work', page('skills', 'Skills')),
    tool('Documents', 'file', 'Images and documents you added', page('artifacts', 'Documents'))] },
  { label: 'Project', tools: [
    tool('Setup', 'list', 'What is ready, and what comes next', page('setup', 'Setup')),
    tool('Snapshots', 'layers', 'Recorded states of the code', page('snapshot', 'Snapshots', true)),
    tool('Models', 'chip', 'Which model does which work', page('models', 'Models')),
    tool('Connections', 'plug', 'GitHub and other services', page('integrations', 'Connections'))] },
]
/** What a message can start. Each has a page with every option and the earlier runs. */
export const WORK: Page[] = [
  page('ask', 'Ask', true), page('explain', 'Explain'), page('investigate', 'Find the cause', true),
  page('impact', 'Check impact', true), page('plan', 'Plan', true), page('build', 'Build'), page('reviews', 'Review'),
]
export const PAGES: Page[] = [page('home', 'New task'), page('chat', 'Task'), ...WORK, ...TOOLS.flatMap(group => group.tools.flatMap(item => item.pages))]
const BY_ID = new Map(PAGES.map(item => [item.id, item]))
export const pageInfo = (id: PageId): Page => BY_ID.get(id)!
export const toolOf = (id: PageId | null): Tool | null =>
  TOOLS.flatMap(group => group.tools).find(item => item.pages.some(entry => entry.id === id)) ?? null

export type LinkQuery = Record<string, string | number | null | undefined>

export function pageHref(project: string, id: PageId | `lab/${string}` | `chat/${string}`, query: LinkQuery = {}): string {
  const path = `/p/${encodeURIComponent(project)}${id === 'home' ? '' : `/${id}`}`
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== '') params.set(key, String(value))
  }
  const search = params.toString()
  return search ? `${path}?${search}` : path
}

/** The page of a project address, or null outside a project or on an unknown page. */
export function pageOf(pathname: string): PageId | null {
  const match = /^\/p\/[^/]+(?:\/([^/]+))?/.exec(pathname)
  if (!match) return null
  const id = (match[1] ?? 'home') as PageId
  return BY_ID.has(id) ? id : null
}

/** Paths used before addresses carried the project: `/flows?project=…&entry=…`. */
export const LEGACY_PATHS: string[] = PAGES.map(item => item.id).filter(id => !['home', 'chat', 'setup', 'snapshot', 'ask', 'search'].includes(id))

/** The new address of an old URL, or null when no project is known. */
export function legacyTarget(pathname: string, search: string, lastProject: string | null): string | null {
  const params = new URLSearchParams(search)
  const project = params.get('project') || lastProject
  if (!project) return null
  params.delete('project')
  const rest = params.toString()
  return `/p/${encodeURIComponent(project)}${pathname.replace(/\/+$/, '')}${rest ? `?${rest}` : ''}`
}
