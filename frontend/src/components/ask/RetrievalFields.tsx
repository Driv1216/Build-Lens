import { Link } from 'react-router'
import type { RetrievalMode } from '../../api/embeddings'
import { useProject } from '../../project/context'
import { SelectField, TextField } from '../../ui'
import { useLink } from '../evidence/useLink'
import { MODES, embeddingsMissing, needsEmbeddings, type useRetrieval } from './retrieval'

export function ModeField({ value, retrieval, onChange }: { value: RetrievalMode; retrieval: ReturnType<typeof useRetrieval>; onChange: (value: RetrievalMode) => void }) {
  return <SelectField label="Search by" hint={MODES[value].hint} value={value} onChange={event => onChange(event.target.value as RetrievalMode)}>
    {Object.entries(MODES).map(([mode, item]) => <option key={mode} value={mode} disabled={!retrieval.semantic && needsEmbeddings(mode as RetrievalMode)}>
      {item.label}{!retrieval.semantic && needsEmbeddings(mode as RetrievalMode) ? ' (needs embeddings)' : ''}</option>)}
  </SelectField>
}

export type Narrowing = { path: string; language: string; kind: string }

export function NarrowFields({ value, onChange }: { value: Narrowing; onChange: (value: Narrowing) => void }) {
  const { snapshot } = useProject()
  const languages = [...new Set([...Object.keys(snapshot?.summary.language_counts ?? {}).sort(), ...(value.language ? [value.language] : [])])]
  return <>
    <TextField label="Path starts with" evidence value={value.path} maxLength={2048} placeholder="app/orders/" onChange={event => onChange({ ...value, path: event.target.value })} />
    <SelectField label="Language" value={value.language} onChange={event => onChange({ ...value, language: event.target.value })}>
      <option value="">Every language</option>{languages.map(name => <option key={name} value={name}>{name}</option>)}
    </SelectField>
    <TextField label="Kind of part" value={value.kind} maxLength={32} onChange={event => onChange({ ...value, kind: event.target.value })} />
  </>
}

export function MissingEmbeddings({ retrieval }: { retrieval: ReturnType<typeof useRetrieval> }) {
  const link = useLink()
  const reason = embeddingsMissing(retrieval.embeddings.data)
  if (!reason) return null
  return <p className="muted">{reason} Exact and word search work without it. <Link to={link('home')}>Open Readiness</Link></p>
}
