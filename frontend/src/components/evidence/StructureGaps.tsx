import { hasStructureGaps, type StructureCoverage } from './coverage'
import { plural } from './format'

const languages = (counts: Record<string, number> | null | undefined) =>
  Object.entries(counts ?? {}).sort((a, b) => b[1] - a[1]).map(([name, count]) => `${name} ${count.toLocaleString()}`).join(', ') || 'languages not recorded'

/** What the structure run did not read. An empty result next to this is not evidence of absence. */
export function StructureGaps({ value, effect }: { value: StructureCoverage | null; effect: string }) {
  if (!value || !hasStructureGaps(value)) return null
  return <aside className="gap-note" aria-label="Coverage gaps">
    <p><strong>Not everything was read.</strong>{value.recorded === false ? ' This run was stored before coverage was recorded, so it cannot say which files it did not analyse.' : null}
      {value.syntax_only_artifacts ? ` ${plural(value.syntax_only_artifacts, 'file lists', 'files list')} declarations only, without imports or references: ${languages(value.syntax_only_by_language)}.` : null}
      {value.unsupported_source_artifacts ? ` ${plural(value.unsupported_source_artifacts, 'file was', 'files were')} not analysed, because the language is not supported: ${languages(value.unsupported_by_language)}.` : null}{' '}
      <span className="muted">{effect}</span></p>
  </aside>
}
