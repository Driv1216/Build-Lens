import { useQuery } from '@tanstack/react-query'
import { getLabStatus, type PipelineCatalogEntry } from '../../api/lab'
import { AsyncView, DataTable, Panel, StatusWord, type Column } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { labKey } from './labKeys'
import { CORPUS, FAMILY } from './labWords'

const COLUMNS: Column<PipelineCatalogEntry>[] = [
  { id: 'pipeline', header: 'Pipeline', cell: item => <>{item.label}<br /><code className="muted">{item.id}</code></>, sortValue: item => item.label },
  { id: 'family', header: 'Built with', cell: item => FAMILY[item.family] ?? item.family, sortValue: item => item.family },
  { id: 'corpus', header: 'Can read', cell: item => item.corpus_modes.map(mode => CORPUS[mode] ?? mode).join(', ') },
  { id: 'available', header: 'On this machine', sortValue: item => item.available ? 0 : 1,
    cell: item => item.available ? <StatusWord tone="ok">Can run</StatusWord> : <><StatusWord tone="warn">Cannot run</StatusWord><ul className="lab-plain">{item.reasons.map(reason => <li key={reason}>{reason}</li>)}</ul></> },
]

export function LabOverview() {
  const status = useQuery({ queryKey: labKey('status'), queryFn: ({ signal }) => getLabStatus(signal) })
  return <AsyncView query={status} loading="Checking what can run…" errorTitle="The state of the lab could not be read.">{value => <>
    <Panel title={`${value.pipelines.filter(item => item.available).length} of ${value.pipelines.length} pipelines can run here`}>
      <DataTable caption="Retrieval pipelines" columns={COLUMNS} rows={value.pipelines} rowKey={item => item.id} empty="The server offers no pipeline." /></Panel>
    <Panel title="What they use">
      <dl className="record">
        <dt>Written answers</dt><dd>{value.generation.enabled ? value.generation.state : 'No model writes them. Pipelines that need an answer copy text from the evidence, to test the mechanics.'}</dd>
        <dt>Lab database</dt><dd>{value.lab_database_configured ? 'Configured. It is separate from the project database.' : 'Not configured. Pipelines that store vectors in Postgres need it.'}</dd>
        {(['embedding', 'reranker'] as const).map(name => { const model = value.models[name]; return [<dt key={`${name}-t`}>{name === 'embedding' ? 'Embedding model' : 'Reranking model'}</dt>,
          <dd key={name}>{!model ? 'Not set up.' : model.available ? <>Ready{model.contract ? <> · <code>{model.contract}</code></> : null}</> : 'Not downloaded, or not usable.'}</dd>] })}
        <dt>Python</dt><dd>{value.python}</dd>
      </dl>
      <Disclosure label="Installed packages"><DataTable caption="Packages the lab uses" empty="No packages are listed."
        rows={Object.entries(value.extras).flatMap(([extra, packages]) => Object.entries(packages).map(([name, version]) => ({ extra, name, version })))} rowKey={item => `${item.extra}/${item.name}`} columns={[
          { id: 'name', header: 'Package', cell: item => <code>{item.name}</code>, sortValue: item => item.name },
          { id: 'version', header: 'Version', cell: item => item.version ?? 'not installed', sortValue: item => item.version },
          { id: 'extra', header: 'Part of', cell: item => <code>{item.extra}</code>, sortValue: item => item.extra },
        ]} /></Disclosure></Panel>
  </>}</AsyncView>
}
