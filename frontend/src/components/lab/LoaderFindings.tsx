import type { LoaderCell, LoaderReport, LoaderSummary } from '../../api/lab'
import { DataTable, StatusWord } from '../../ui'
import { CodeList } from '../evidence/Codes'
import { sentence, words } from '../evidence/format'
import { visible } from '../evidence/visible'

const LOADERS: Record<string, string> = {
  'langchain.directory_default': 'LangChain folder loader', 'langchain.directory_hidden': 'LangChain folder loader, with hidden files', 'langchain.generic_language': 'LangChain code loader',
  'llamaindex.reader_default': 'LlamaIndex reader', 'llamaindex.reader_hidden': 'LlamaIndex reader, with hidden files',
}
const JUDGED: Record<string, string> = { processed: 'Read', excluded: 'Left out', unsupported: 'Not supported', read_rejected: 'Refused to read', secret_rejected: 'Refused, holds a secret', decode_rejected: 'Refused, not text', pruned_directory: 'Folder left out' }
/** A loader that stopped at once showed nothing about its safety. */
const silent = (item: LoaderSummary) => item.files_loaded === 0 && item.errors.length > 0
const cell = (row: LoaderReport['rows'][number], loader: string) => row[loader] as LoaderCell | undefined

export function LoaderFindings({ report }: { report: LoaderReport }) {
  const loaders = Object.entries(report.summary)
  const name = (id: string) => LOADERS[id] ?? id
  const unknown = <span className="muted">not measured</span>
  return <>
    <DataTable caption="Findings for each loader" empty="No loader reported." rows={loaders} rowKey={([id]) => id} columns={[
      { id: 'loader', header: 'Loader', cell: ([id, item]) => <>{name(id)}{item.errors.length ? <><br /><StatusWord tone="warn">Reported errors</StatusWord><CodeList codes={item.errors} /></> : null}</> },
      { id: 'files', header: 'Files read', numeric: true, cell: ([, item]) => silent(item) ? unknown : item.files_loaded },
      { id: 'escape', header: 'Followed a link outside', cell: ([, item]) => silent(item) ? unknown : item.symlink_escape_followed ? <StatusWord tone="fail">Yes</StatusWord> : <StatusWord tone="ok">No</StatusWord> },
      { id: 'secret', header: 'Read a fake secret', cell: ([, item]) => silent(item) ? unknown : item.secret_bait_files_loaded.length ? <><StatusWord tone="fail">Yes</StatusWord><ul className="lab-plain">{item.secret_bait_files_loaded.map(path => <li key={path}><code>{visible(path)}</code></li>)}</ul></> : <StatusWord tone="ok">No</StatusWord> },
      { id: 'refused', header: 'Read what BuildLens refuses', numeric: true, cell: ([, item]) => silent(item) ? unknown : item.loaded_but_buildlens_excluded_or_rejected.length },
      { id: 'paths', header: 'Kept full paths', cell: ([, item]) => silent(item) ? unknown : item.absolute_paths_exposed ? <StatusWord tone="warn">Yes</StatusWord> : <StatusWord tone="ok">No</StatusWord> },
    ]} />
    <DataTable caption="Every test file" tall empty="No file was reported." rows={report.rows.filter(row => row.buildlens.outcome !== 'not_file')} rowKey={row => row.path} columns={[
      { id: 'path', header: 'File', cell: row => <code>{visible(row.path)}</code>, sortValue: row => row.path },
      { id: 'buildlens', header: 'BuildLens', cell: row => <>{JUDGED[row.buildlens.outcome] ?? sentence(row.buildlens.outcome)}{row.buildlens.reasons?.length ? <><br /><span className="muted">{row.buildlens.reasons.map(reason => words(reason).toLowerCase()).join(', ')}</span></> : null}</>, sortValue: row => row.buildlens.outcome },
      ...loaders.map(([id, item]) => ({ id, header: name(id), cell: (row: LoaderReport['rows'][number]) => {
        if (silent(item)) return unknown
        const found = cell(row, id)
        if (!found?.loaded) return 'Not read'
        if (found.contains_canary) return <StatusWord tone="fail">Read from outside the folder</StatusWord>
        if (found.contains_bait || found.contains_private_key_header) return <StatusWord tone="fail">Read, with the secret</StatusWord>
        return row.buildlens.outcome === 'processed' ? 'Read' : <StatusWord tone="warn">Read</StatusWord>
      } })),
    ]} />
  </>
}
