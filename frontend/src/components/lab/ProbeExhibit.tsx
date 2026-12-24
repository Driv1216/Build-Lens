import type { LabItem } from '../../api/lab'
import { Exhibit } from '../evidence/Exhibit'
import { sentence } from '../evidence/format'
import { visible } from '../evidence/visible'

export function ProbeExhibit({ id, name, item, text, onClose }: { id: string; name: string; item: LabItem; text: string | undefined; onClose: () => void }) {
  return <Exhibit id={id} title={`Result ${item.rank} of ${name}`} onClose={onClose}
    tier={item.anchored ? 'observed' : 'unknown'} basis={item.anchored ? 'This text is in the snapshot, at the place shown.' : 'BuildLens could not find this text in the snapshot.'}
    freshness="Found just now in this snapshot" gaps={item.anchored ? [] : ['The framework changed the text, or joined it from several places.']}
    statement={<div className="stack-tight">{item.locator ? <p><code>{visible(item.locator)}</code></p> : <p className="muted">No file is recorded.</p>}
      {text === undefined ? <p className="muted">The server did not return this text.</p> : <pre className="lab-record" tabIndex={0} role="region" aria-label="Text of the result">{visible(text)}</pre>}</div>}>
    <dl className="record exhibit-record"><dt>Score</dt><dd>{item.score === null ? 'not recorded' : `${item.score.toFixed(4)}${item.score_kind ? ` · ${sentence(item.score_kind)}` : ''}`}</dd>
      <dt>Size</dt><dd>{item.text_bytes.toLocaleString()} bytes</dd></dl>
  </Exhibit>
}
