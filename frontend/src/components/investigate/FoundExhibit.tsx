import { useMutation } from '@tanstack/react-query'
import { Link } from 'react-router'
import type { Tier } from '../../api/architecture'
import { replayInvestigationEvidence, type Evidence } from '../../api/investigations'
import { useProject } from '../../project/context'
import { Button, ErrorNotice, StatusWord } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { sentence } from '../evidence/format'
import { Exhibit, type ExhibitSource } from '../evidence/Exhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { TOOLS } from './words'

const TIERS: readonly string[] = ['observed', 'derived', 'inferred', 'unknown']
const SOURCE: readonly string[] = ['read_file', 'search_text', 'list_files']

export function FoundExhibit({ run, evidence, number, snapshot, onClose }: { run: string; evidence: Evidence; number: number; snapshot: string; onClose: () => void }) {
  const { projectId, snapshotId } = useProject()
  const link = useLink()
  const { handle, captured, tool } = evidence
  const replay = useMutation({ mutationFn: () => replayInvestigationEvidence(projectId, run, evidence.id) })
  const recorded = tool === 'runtime_episode'
  const tier: Tier = captured?.tier && TIERS.includes(captured.tier) ? captured.tier : SOURCE.includes(tool) || recorded ? 'observed' : 'derived'
  const text = typeof captured?.text === 'string' ? captured.text : null
  const source: ExhibitSource | null = handle.locator ? {
    locator: handle.locator, start: text !== null ? captured?.start_line ?? handle.line : handle.line, end: text !== null ? captured?.end_line : undefined, text,
    cited: new Set(handle.line ? [handle.line] : []), missing: 'The text was not kept with this result.',
  } : null
  const gaps = [...evidence.limits, ...[captured?.capture_limit, captured?.limit].filter(item => typeof item === 'string')]
  const place = evidence.snapshot === snapshotId ? null : evidence.snapshot === snapshot ? 'Belongs to the snapshot that was investigated' : 'Belongs to the snapshot it is compared with'
  const checked = replay.data?.evidence_verification === 'verified'
  return <Exhibit id={evidence.id} title={`Exhibit ${number}`} tier={tier} gaps={gaps} source={source} onClose={onClose}
    basis={recorded ? 'Recorded during a run that you approved.' : tier === 'observed' ? 'Written in the source.' : `Worked out by a tool of BuildLens (${(TOOLS[tool] ?? sentence(tool)).toLowerCase()}).`}
    statement={handle.observation ? <p>{visible(handle.observation)}</p> : null}
    freshness={<>{place ? <p>{place}</p> : null}{replay.data ? <StatusWord tone={checked ? 'ok' : 'warn'}>{checked ? 'Checked just now' : 'Could not be confirmed'}</StatusWord> : <StatusWord tone="none">Not checked since it was found</StatusWord>}</>}>
    <div className="stack-tight"><div className="row"><Button busy={replay.isPending} onClick={() => replay.mutate()}>Check it again</Button>
      {typeof captured?.report_digest === 'string' ? <Link to={link('impact', { report: captured.report_digest })}>Open the impact report</Link> : null}</div>
      {replay.data ? <p role="status">{codeSentence(replay.data.reason)}</p> : null}
      {replay.error ? <ErrorNotice error={replay.error} title="The check could not run." /> : null}</div>
    <Disclosure label="Recorded evidence"><pre className="investigate-record" tabIndex={0} role="region" aria-label={`Recorded evidence of exhibit ${number}`}>{visible(JSON.stringify({ tool, handle, captured }, null, 2))}</pre></Disclosure>
  </Exhibit>
}
