import { useQuery } from '@tanstack/react-query'
import { getEmbeddings, getReranker, type ContextResponse, type EmbeddingStatus, type RankingPolicy, type RetrievalHit, type RetrievalMode, type SemanticSearchFilters } from '../../api/embeddings'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'

export const MODES: Record<RetrievalMode, { label: string; hint: string }> = {
  hybrid: { label: 'Words and meaning', hint: 'Joins both rankings.' },
  lexical: { label: 'Words', hint: 'Ranks parts that contain the words.' },
  semantic: { label: 'Meaning', hint: 'Ranks parts with similar meaning.' },
  exact: { label: 'Exact name', hint: 'Matches a declared name or a path.' },
}
export const needsEmbeddings = (mode: RetrievalMode) => mode === 'semantic' || mode === 'hybrid'

/** What can run now. Defaults follow from it, so a page never opens on a mode that cannot work. */
export function useRetrieval() {
  const { projectId, snapshotId } = useProject()
  const embeddings = useQuery({
    queryKey: keys.stage(projectId, snapshotId, 'embeddings'), refetchOnWindowFocus: true,
    queryFn: ({ signal }) => getEmbeddings(projectId, snapshotId, signal),
  })
  const reranker = useQuery({ queryKey: ['reranker'], queryFn: ({ signal }) => getReranker(signal) })
  const semantic = Boolean(embeddings.data?.search_available)
  return {
    embeddings, reranker, semantic,
    defaultMode: (semantic ? 'hybrid' : 'lexical') as RetrievalMode,
    defaultRanking: (reranker.data?.available ? 'local_cross_encoder' : 'retrieval_order') as RankingPolicy,
  }
}

/** Why meaning-based search cannot run, or null when it can. */
export function embeddingsMissing(status: EmbeddingStatus | undefined): string | null {
  if (!status || status.search_available) return null
  if (!status.model.available) return 'Searching by meaning needs the embedding model, which is not installed.'
  return status.active_run ? 'Embeddings were made from older content, so searching by meaning is off.' : 'Embeddings have not been prepared, so searching by meaning is off.'
}

export function filtersOf(values: { path?: string; language?: string; kind?: string }): SemanticSearchFilters {
  return {
    ...(values.path ? { locator_prefix: values.path } : {}),
    ...(values.language ? { language: values.language } : {}),
    ...(values.kind ? { kind: values.kind } : {}),
  }
}

export const RERANKER: Record<ContextResponse['reranker_state'], string> = {
  completed: 'The local ranking model ordered the evidence.',
  not_requested: 'The evidence is in retrieval order, as requested.',
  not_needed: 'There was too little evidence to need ranking.',
  skipped_query_limit: 'The question is longer than the local ranking model accepts, so the evidence stayed in retrieval order.',
}

/** How a hit was found, in words. Raw scores are not comparable between modes, so they stay in the detail. */
export function foundBy(hit: Pick<RetrievalHit, 'exact_matches' | 'lexical' | 'semantic'>): string[] {
  return [
    ...hit.exact_matches.map(match => match.field === 'locator' ? 'Path matches' : 'Name matches'),
    ...(hit.lexical ? [`Words, rank ${hit.lexical.rank}`] : []),
    ...(hit.semantic ? [`Meaning, rank ${hit.semantic.rank}`] : []),
  ]
}

const DECISIONS: Record<string, string> = {
  item_exceeds_budget: 'larger than the space for one part', remaining_budget: 'no space was left', outside_rerank_depth: 'ranked too low to be scored',
  outside_seed_count: 'below the parts that were chosen', filter: 'outside the filters', reranker_input_limit: 'too long for the ranking model',
}
export const decisionReason = (reason: string) => DECISIONS[reason] ?? reason.replaceAll('_', ' ')
