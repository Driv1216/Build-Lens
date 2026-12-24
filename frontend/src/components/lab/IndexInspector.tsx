import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getIndex, listIndexes, type IndexManifest } from '../../api/lab'
import { AsyncView, DataTable, Digest, Panel, SelectField, StatusWord } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { measured, when } from '../evidence/format'
import { useAddress } from '../evidence/useExhibit'
import { Boundaries } from './Boundaries'
import { labKey } from './labKeys'
import { CORPUS, VECTORS } from './labWords'
import { useLabLink } from './useLabLink'

const PLAIN: Record<string, string> = { FILTERED: 'Outside the filters of the experiment.', EMPTY: 'The file is empty.' }

export function IndexInspector() {
  const [params, change] = useAddress()
  const link = useLabLink()
  const id = params.get('index') ?? ''
  const file = params.get('file') ?? ''
  const list = useQuery({ queryKey: labKey('indexes'), queryFn: ({ signal }) => listIndexes(signal) })
  const manifest = useQuery({ queryKey: labKey('indexes', id), queryFn: ({ signal }) => getIndex(id, signal), enabled: Boolean(id) })
  return <>
    {id ? <Panel title="One index" className="lab-record-panel" actions={<Link to={link('indexes')}>All indexes</Link>}>
      <AsyncView query={manifest} loading="Loading the index…" errorTitle="The index could not be read.">{value => <>
        <Manifest value={value} />
        {value.gateway?.available_locators?.length ? <SelectField label="Compare how a file was cut" className="lab-picker" value={file} onChange={event => change({ file: event.target.value, evidence: null })}>
          <option value="">Choose a file</option>{value.gateway.available_locators.map(item => <option key={item} value={item}>{item}</option>)}</SelectField>
          : <p className="muted">This index holds the pieces BuildLens made, so there are no other cuts to compare.</p>}
        {file ? <Boundaries key={file} index={id} locator={file} /> : null}</>}</AsyncView></Panel> : null}
    <Panel title="Stored indexes"><AsyncView query={list} loading="Loading the indexes…" errorTitle="The indexes could not be read.">{({ indexes }) =>
      <DataTable caption="Indexes on this machine" tall empty="No index has been built yet." rows={indexes} rowKey={item => item.index_id} selectedKey={id || undefined} columns={[
        { id: 'name', header: 'Experiment', cell: item => <Link to={link('indexes', { index: item.index_id })}>{item.config?.name ?? item.index_id.slice(0, 12)}</Link>, sortValue: item => item.config?.name ?? null },
        { id: 'pipeline', header: 'Pipeline', cell: item => item.config ? <code>{item.config.pipeline}</code> : 'not recorded', sortValue: item => item.config?.pipeline ?? null },
        { id: 'nodes', header: 'Pieces', numeric: true, cell: item => measured(item.nodes), sortValue: item => item.nodes },
        { id: 'built', header: 'Built', cell: item => item.built_at ? when(item.built_at) : 'not recorded', sortValue: item => item.built_at },
      ]} />}</AsyncView></Panel>
  </>
}

function Manifest({ value }: { value: IndexManifest }) {
  const { embedding, reuse_verification: reuse, gateway } = value
  const skipped = Object.entries(gateway?.skipped ?? {})
  const vectors = !reuse?.applicable ? <StatusWord tone="none">No stored vectors were expected</StatusWord>
    : reuse.verified_genuine_reuse ? <StatusWord tone="ok">Every vector is the stored one</StatusWord>
      : <StatusWord tone="warn">{reuse.vectors_differing_from_stored ? `${reuse.vectors_differing_from_stored.toLocaleString()} vectors differ from the stored ones` : 'Not all vectors could be confirmed'}</StatusWord>
  return <><h3>{value.config?.name ?? value.pipeline}</h3>
    <dl className="record">
      <dt>Pipeline</dt><dd><code>{value.pipeline}</code></dd>
      <dt>Reads</dt><dd>{gateway?.mode ? CORPUS[gateway.mode] ?? gateway.mode : 'not recorded'}</dd>
      <dt>Files or pieces read</dt><dd>{measured(gateway?.documents)}</dd>
      <dt>Pieces stored</dt><dd>{measured(value.nodes)}</dd>
      <dt>Embeddings</dt><dd>{embedding?.source ? VECTORS[embedding.source] ?? embedding.source : 'not recorded'}. {measured(embedding?.reused)} reused, {measured(embedding?.computed_via_bridge)} computed.</dd>
      <dt>Reuse check</dt><dd>{vectors}</dd>
      <dt>Time to build</dt><dd>{measured(value.build_ms === undefined ? null : value.build_ms / 1000, 1, ' s')}</dd>
      <dt>Most memory used</dt><dd>{measured(value.worker_peak_rss ? value.worker_peak_rss / 2 ** 20 : null, 0, ' MiB')}</dd>
      {value.index_id ? <><dt>Index</dt><dd><Digest value={value.index_id} label="index ID" /></dd></> : null}
      {value.corpus_digest ? <><dt>Corpus</dt><dd><Digest value={value.corpus_digest} label="corpus digest" /></dd></> : null}
    </dl>
    {skipped.length ? <div className="gap-note"><p>{skipped.reduce((sum, [, count]) => sum + count, 0).toLocaleString()} sources were left out, so this index cannot find them.</p><CodeList codes={skipped.map(([code, count]) => PLAIN[code] ? `${PLAIN[code]} (${count})` : `${code}: ${count}`)} /></div> : null}
    {value.framework_versions ? <Disclosure label="Versions"><p className="code-names">{Object.entries(value.framework_versions).map(([name, version]) => <code key={name}>{name} {version}</code>)}</p></Disclosure> : null}</>
}
