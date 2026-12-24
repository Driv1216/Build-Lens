import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { impactCoverage, prepareImpact, type Coverage, type ImpactSelection, type Preparation } from '../../api/impact'
import { useProject } from '../../project/context'
import { Button, ErrorNotice, StatusWord, TextField } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { visible } from '../evidence/visible'

/** The files a comparison could not look into, with one step that prepares them and runs it again. */
export function PrepareOffer({ sides, locators, onReady }: { sides: ImpactSelection[]; locators: string[]; onReady: () => void }) {
  const { projectId } = useProject()
  const files = locators.slice(0, 64)
  const prepare = useMutation({
    mutationFn: async () => {
      const done: Preparation[] = []
      for (const side of sides) done.push(await prepareImpact(projectId, side, files, false))
      return done
    },
    onSuccess: done => { if (done.some(item => item.completed.length)) onReady() },
  })
  const gaps = prepare.data?.flatMap(item => item.gaps) ?? []
  return <div className="notice notice-warn">
    <p className="notice-title">{files.length === 1 ? <><code>{visible(files[0])}</code> has to be prepared first.</> : `${plural(files.length, 'file')} can be prepared for a closer look.`}</p>
    <p>Preparing reads the file from the repository and stores facts such as parameters and fields. It does not change your code or ask a model.</p>
    <div className="row"><Button busy={prepare.isPending} onClick={() => prepare.mutate()}>Prepare and analyse again</Button></div>
    {prepare.error ? <ErrorNotice error={prepare.error} title="The files could not be prepared." /> : null}
    <Refused gaps={gaps} />
  </div>
}

function Refused({ gaps }: { gaps: Preparation['gaps'] }) {
  if (!gaps.length) return null
  return <ul role="status">{gaps.map((item, index) => <li key={`${item.locator}:${index}`}><code>{visible(item.locator)}</code>: {codeSentence(item.reason)}</li>)}</ul>
}

/** What impact analysis can see in one file, and a way to add to it. */
export function EvidenceTools({ before }: { before: ImpactSelection }) {
  const { projectId, snapshotId } = useProject()
  const [file, setFile] = useState('')
  const [seal, setSeal] = useState(false)
  const locator = file.trim()
  const coverage = useMutation({ mutationFn: () => impactCoverage(projectId, before, locator || undefined, '') })
  const prepare = useMutation({ mutationFn: () => prepareImpact(projectId, before, locator ? [locator] : [], seal) })
  return <Disclosure label="What can be analysed in a file">
    <div className="stack" key={snapshotId}>
      <TextField label="File to look into" evidence className="impact-other" value={file} placeholder="app/orders/service.py" onChange={event => { setFile(event.target.value); coverage.reset(); prepare.reset() }} />
      <label className="check-line"><input type="checkbox" checked={seal} onChange={event => setSeal(event.target.checked)} /> Also seal the flow evidence, so that kept reports can be checked against it later</label>
      <div className="row"><Button busy={coverage.isPending} onClick={() => coverage.mutate()}>Check</Button>
        <Button busy={prepare.isPending} disabled={!locator && !seal} onClick={() => prepare.mutate()}>Prepare</Button></div>
      {coverage.error ? <ErrorNotice error={coverage.error} title="The file could not be checked." /> : null}
      {coverage.data ? <CoverageView value={coverage.data} /> : null}
      {prepare.error ? <ErrorNotice error={prepare.error} title="The evidence could not be prepared." /> : null}
      {prepare.data ? <div role="status" className="stack-tight"><p><StatusWord tone={prepare.data.status === 'complete' ? 'ok' : 'warn'}>{prepare.data.status === 'complete' ? 'Prepared' : 'Partly prepared'}</StatusWord> {plural(prepare.data.completed.length, 'file')}{prepare.data.seal ? ', and the flow evidence is sealed' : ''}.</p><Refused gaps={prepare.data.gaps} /></div> : null}
    </div>
  </Disclosure>
}

const STATES: Record<string, string> = {
  available_for_supported_shapes: 'read, where the code has a supported form', partial: 'partly read', no_supported_facts: 'none found in a supported form',
  not_prepared: 'not prepared', prepared: 'prepared', available: 'read', unavailable: 'not available', flow: 'from the flow model', catalog: 'from the catalog only',
}
const state = (value: string) => STATES[value] ?? value.replaceAll('_', ' ')

function CoverageView({ value }: { value: Coverage }) {
  return <div role="status" className="stack-tight">{Object.entries(value.sides).map(([side, item]) => <dl key={side} className="record">
    <dt>Declarations</dt><dd>{state(item.declarations)}</dd>
    <dt>Connections</dt><dd>{state(item.relationship_exposure)}</dd>
    <dt>Details</dt><dd>{state(item.supplemental_properties)}</dd>
    {Object.entries(item.properties).flatMap(([property, found]) => [<dt key={`${property}-t`}>{sentence(property)}</dt>, <dd key={property}>{state(found)}</dd>])}
  </dl>)}{value.supplemental_comparison ? <CodeList codes={[value.supplemental_comparison]} /> : null}</div>
}
