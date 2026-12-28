import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { askBuildLens, getGeneration, type AskResponse } from '../api/ask'
import type { RankingPolicy, RetrievalMode } from '../api/embeddings'
import { ApiError } from '../api/http'
import { keys } from '../api/keys'
import { useProject } from '../project/context'
import { useDraft } from '../session/context'
import { Page } from '../shell/Page'
import { AsyncView, Button, ErrorNotice, Loading, SelectField, TextArea } from '../ui'
import { Answer } from './ask/Answer'
import { filtersOf, needsEmbeddings, useRetrieval } from './ask/retrieval'
import { MissingEmbeddings, ModeField, NarrowFields, type Narrowing } from './ask/RetrievalFields'
import { Disclosure } from './evidence/Codes'
import { useAddress } from './evidence/useExhibit'
import './evidence/evidence.css'
import './ask/ask.css'

type Question = { text: string; mode: RetrievalMode; ranking: RankingPolicy; narrow: Narrowing }

export default function AskPage() {
  const { projectId, snapshotId } = useProject()
  return <Page className="case" title="Ask" description="Ask about this snapshot. Every statement cites the source the model was given.">
    <Ask key={`${projectId}/${snapshotId}`} />
  </Page>
}

function Ask() {
  const { projectId, snapshotId } = useProject()
  const client = useQueryClient()
  const [, change] = useAddress()
  const retrieval = useRetrieval()
  const generation = useQuery({ queryKey: ['generation'], refetchOnWindowFocus: true, queryFn: ({ signal }) => getGeneration(signal) })
  const [text, setText] = useDraft('ask-question')
  const [mode, setMode] = useState<RetrievalMode | null>(null)
  const [ranking, setRanking] = useState<RankingPolicy | null>(null)
  const [narrow, setNarrow] = useState<Narrowing>({ path: '', language: '', kind: '' })
  const ask = useMutation({
    mutationFn: (question: Question) => askBuildLens(projectId, snapshotId, question.text, question.mode, question.ranking, filtersOf(question.narrow)),
    onMutate: () => change({ evidence: null }, { replace: true }),
    onSettled: () => client.invalidateQueries({ queryKey: keys.stage(projectId, snapshotId, 'embeddings') }),
  })
  const chosenMode = mode ?? retrieval.defaultMode
  const chosenRanking = ranking ?? retrieval.defaultRanking
  const known = retrieval.embeddings.data !== undefined && retrieval.reranker.data !== undefined
  const ready = generation.data?.configured && known && (!needsEmbeddings(chosenMode) || retrieval.semantic)
    && (chosenRanking === 'retrieval_order' || retrieval.reranker.data?.available)
  function submit(event: FormEvent) {
    event.preventDefault()
    if (ready && text.trim() && !ask.isPending) ask.mutate({ text: text.trim(), mode: chosenMode, ranking: chosenRanking, narrow })
  }
  return <>
    <form className="ask-form" onSubmit={submit}>
      <TextArea label="Question" value={text} rows={3} maxLength={4096} onChange={event => setText(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) event.currentTarget.form?.requestSubmit() }} />
      <div className="row">
        <Button type="submit" variant="primary" busy={ask.isPending} disabled={!ready || !text.trim()}>Ask</Button>
        {generation.data?.configured ? <span className="muted">Sends the question and the evidence found to {generation.data.provider} ({generation.data.model_id}).</span> : null}
      </div>
      <Disclosure label="How evidence is found">
        <div className="controls">
          <ModeField value={chosenMode} retrieval={retrieval} onChange={setMode} />
          <SelectField label="Order by" value={chosenRanking} onChange={event => setRanking(event.target.value as RankingPolicy)}>
            <option value="local_cross_encoder" disabled={!retrieval.reranker.data?.available}>Local ranking model{retrieval.reranker.data?.available ? '' : ' (not installed)'}</option>
            <option value="retrieval_order">Search order</option>
          </SelectField>
          <NarrowFields value={narrow} onChange={setNarrow} />
        </div>
        {retrieval.reranker.data && !retrieval.reranker.data.available ? <p className="muted">To install the ranking model, run <code>{retrieval.reranker.data.acquisition_command}</code> in a terminal.</p> : null}
      </Disclosure>
    </form>
    <AsyncView query={generation} loading="Checking whether Ask is set up…" errorTitle="The setup of Ask could not be read.">
      {value => value.configured ? null : <div className="notice notice-warn"><p className="notice-title">Ask is not set up.</p><p>{value.guidance}</p><p>Search works without a model.</p></div>}
    </AsyncView>
    {retrieval.embeddings.error ? <ErrorNotice error={retrieval.embeddings.error} title="The state of the search index could not be read." onRetry={() => void retrieval.embeddings.refetch()} /> : <MissingEmbeddings retrieval={retrieval} />}
    {retrieval.reranker.error ? <ErrorNotice error={retrieval.reranker.error} title="The state of the ranking model could not be read." onRetry={() => void retrieval.reranker.refetch()} /> : null}
    {ask.isPending ? <Loading>Finding evidence and writing an answer…</Loading> : null}
    {ask.error ? <AskError error={ask.error} /> : null}
    {ask.data ? <Replaceable key={ask.data.request_id} result={ask.data} question={ask.variables.text} /> : null}
  </>
}

/** The answer stays readable, but it must not look current once its evidence was rebuilt. */
export function Replaceable({ result, question }: { result: AskResponse; question?: string }) {
  const status = useRetrieval().embeddings.data
  const { context } = result
  const replaced = Boolean(status && (status.active_processing_run_id !== context.processing_run_id
    || (context.embedding_run_id && status.active_run?.run_id !== context.embedding_run_id)))
  return <Answer result={result} question={question} replaced={replaced} />
}

export function AskError({ error }: { error: unknown }) {
  if (error instanceof ApiError && error.code === 'ASK_SENSITIVE_CONTENT') {
    return <div className="notice notice-warn" role="alert"><p className="notice-title">Nothing was sent.</p>
      <p>The question or the evidence found for it contains text that looks like a credential. Reword the question, or narrow the path so that file is not included.</p>
      <Disclosure label="Recorded code"><code>{error.code}</code></Disclosure></div>
  }
  return <ErrorNotice error={error} title="The question was not answered." />
}
