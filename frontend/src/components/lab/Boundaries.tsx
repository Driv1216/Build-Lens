import { useQuery } from '@tanstack/react-query'
import { getBoundaries } from '../../api/lab'
import { AsyncView, DataTable } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { Exhibit } from '../evidence/Exhibit'
import { measured, plural, sentence } from '../evidence/format'
import { useExhibit } from '../evidence/useExhibit'
import { labKey } from './labKeys'

type Piece = { id: string; by: 'BuildLens' | 'Framework'; start: number; end: number; method: string }

export function Boundaries({ index, locator }: { index: string; locator: string }) {
  const { open, show, close } = useExhibit()
  const query = useQuery({ queryKey: labKey('indexes', index, 'cuts', locator), queryFn: ({ signal }) => getBoundaries(index, locator, signal) })
  return <AsyncView query={query} loading="Reading where the file was cut…" errorTitle="The cuts could not be read.">{value => {
    // Offsets count characters, which JavaScript strings do not.
    const characters = value.text === null ? null : Array.from(value.text)
    const placed: Piece[] = [
      ...value.native_spans.map(([start, end, method], number) => ({ id: `native-${number}`, by: 'BuildLens' as const, start, end, method })),
      ...value.framework_spans.flatMap(([start, end, method], number) => start === null || end === null ? [] : [{ id: `framework-${number}`, by: 'Framework' as const, start, end, method }]),
    ]
    const framework = placed.filter(piece => piece.by === 'Framework')
    const lost = value.framework_spans.length - framework.length
    const length = Math.max(characters?.length ?? 0, ...placed.map(piece => piece.end))
    const sizes = framework.map(piece => piece.end - piece.start).sort((a, b) => a - b)
    const lines = ({ start, end }: Piece) => {
      if (!characters || end > characters.length) return null
      const first = characters.slice(0, start).filter(item => item === '\n').length + 1
      return { first, last: first + characters.slice(start, end).join('').replace(/\n$/, '').split('\n').length - 1 }
    }
    const picked = placed.find(piece => piece.id === open)
    const at = picked ? lines(picked) : null
    const text = picked && at ? characters!.slice(picked.start, picked.end).join('') : null
    return <section className="stack-tight"><h3>How the file was cut</h3>
      <p>{plural(value.native_spans.length, 'piece')} by BuildLens, {value.framework_spans.length} by the framework. The middle framework piece has {measured(sizes.length ? sizes[Math.floor(sizes.length / 2)] : null)} characters.</p>
      {lost ? <p className="gap-note">{plural(lost, 'framework piece')} could not be placed in the file, so {lost === 1 ? 'it is' : 'they are'} not drawn.</p> : null}
      {length ? <div className="lab-lanes" aria-hidden="true">{(['BuildLens', 'Framework'] as const).map(by => <div key={by}><span>{by}</span><div className="lab-lane">{placed.filter(piece => piece.by === by).map(piece =>
        <i key={piece.id} className={piece.id === open ? 'lab-open' : undefined} style={{ left: `${piece.start / length * 100}%`, width: `${(piece.end - piece.start) / length * 100}%` }} />)}</div></div>)}</div> : null}
      <Disclosure label="Every piece" open><DataTable caption="Pieces of the file, in order" tall empty="No piece is recorded for this file." rows={placed} rowKey={piece => piece.id} selectedKey={open ?? undefined} columns={[
        { id: 'piece', header: 'Characters', cell: piece => <button type="button" className="text-button" aria-pressed={piece.id === open} onClick={() => show(piece.id)}>{piece.start.toLocaleString()}–{piece.end.toLocaleString()}</button>, sortValue: piece => piece.start },
        { id: 'by', header: 'Cut by', cell: piece => piece.by, sortValue: piece => piece.by },
        { id: 'size', header: 'Size', numeric: true, cell: piece => (piece.end - piece.start).toLocaleString(), sortValue: piece => piece.end - piece.start },
      ]} /></Disclosure>
      {picked ? <Exhibit id={picked.id} title={`Piece by ${picked.by === 'BuildLens' ? 'BuildLens' : 'the framework'}`} onClose={close} tier="derived"
        basis={picked.by === 'BuildLens' ? 'Cut by the rules of BuildLens.' : `Cut by the framework, and placed by: ${sentence(picked.method).toLowerCase()}.`} freshness="As stored when the index was built" gaps={[]}
        source={{ locator, start: at?.first, end: at?.last, text, missing: characters ? 'The piece ends after the part of the file that the server returns.' : 'The text of the file is not stored with this index.' }}
      /> : null}</section>
  }}</AsyncView>
}
