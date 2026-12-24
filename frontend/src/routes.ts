/** Every address in the app. Build links with `pageHref`: it encodes all values. */
export type PageId =
  | 'home' | 'snapshot' | 'ask' | 'search' | 'explore' | 'architecture' | 'flows' | 'explain'
  | 'investigate' | 'impact' | 'plan' | 'build' | 'failures' | 'reviews' | 'claims'
  | 'models' | 'memory' | 'artifacts' | 'visual' | 'runs' | 'evaluations' | 'integrations' | 'skills' | 'lab'

export type Page = {
  id: PageId
  /** Navigation and palette label. The document title uses it too. */
  label: string
  /** The page reads one snapshot. The shell resolves it, or offers to take one. */
  snapshot: boolean
}
export type PageGroup = { label: string; pages: Page[] }

const page = (id: PageId, label: string, snapshot = false): Page => ({ id, label, snapshot })

export const GROUPS: PageGroup[] = [
  { label: 'Overview', pages: [page('home', 'Readiness'), page('snapshot', 'Snapshot record', true)] },
  { label: 'Ask', pages: [page('ask', 'Ask', true), page('search', 'Search', true)] },
  { label: 'Understand', pages: [
    page('explore', 'Entities', true), page('architecture', 'Architecture', true),
    page('flows', 'Flows', true), page('explain', 'Explain')] },
  { label: 'Change', pages: [
    page('investigate', 'Investigate', true), page('impact', 'Impact', true), page('plan', 'Plan', true),
    page('build', 'Build'), page('failures', 'Debug')] },
  { label: 'Assure', pages: [page('reviews', 'Reviews'), page('claims', 'Claims')] },
  { label: 'Records', pages: [
    page('memory', 'Memory'), page('models', 'Models'), page('artifacts', 'Artifacts'), page('visual', 'Visual'),
    page('runs', 'Traces'), page('evaluations', 'Evaluations')] },
  { label: 'Setup', pages: [page('integrations', 'Integrations'), page('skills', 'Skills'), page('lab', 'Retrieval lab')] },
]
export const PAGES: Page[] = GROUPS.flatMap(group => group.pages)
const BY_ID = new Map(PAGES.map(item => [item.id, item]))
export const pageInfo = (id: PageId): Page => BY_ID.get(id)!

export type LinkQuery = Record<string, string | number | null | undefined>

export function pageHref(project: string, id: PageId | `lab/${string}`, query: LinkQuery = {}): string {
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
export const LEGACY_PATHS: string[] = PAGES.map(item => item.id).filter(id => !['home', 'snapshot', 'ask', 'search'].includes(id))

/** The new address of an old URL, or null when no project is known. */
export function legacyTarget(pathname: string, search: string, lastProject: string | null): string | null {
  const params = new URLSearchParams(search)
  const project = params.get('project') || lastProject
  if (!project) return null
  params.delete('project')
  const rest = params.toString()
  return `/p/${encodeURIComponent(project)}${pathname.replace(/\/+$/, '')}${rest ? `?${rest}` : ''}`
}
