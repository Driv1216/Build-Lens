import { useState, type ReactNode } from 'react'
import type { OperatorSession } from '../../api/build'
import { keys } from '../../api/keys'
import type { Page as EventPage } from '../../api/operator'
import { useProject } from '../../project/context'
import { SessionGate } from '../../session/SessionGate'
import { Page } from '../../shell/Page'
import { Button, Panel, StatusWord } from '../../ui'
import { useCursorList, when } from './paired'
import { AuditTable } from './parts'
import './operator.css'

export { WriteError as OperatorError } from './parts'

export function OperatorWorkspace({ title, intro, children }: {
  title: string; intro: ReactNode; children: (session: OperatorSession) => ReactNode
}) {
  return <Page title={title} description={intro} className="g-shell">
    <SessionGate>{children}</SessionGate>
  </Page>
}

export function Badge({ tone, children }: { tone: 'ok' | 'warn' | 'danger' | 'muted'; children: ReactNode }) {
  return <StatusWord tone={tone === 'danger' ? 'fail' : tone === 'muted' ? 'none' : tone}>{children}</StatusWord>
}

type Event = { id: string; at: string; actor: string; auth_channel: string; action: string; subject_kind: string; decision: string; code: string }

export function AuditLog({ area, load }: {
  area: string; load: (cursor: string | null, signal: AbortSignal) => Promise<EventPage<Event>>
}) {
  const { projectId } = useProject()
  const [open, setOpen] = useState(false)
  const audit = useCursorList(keys.paired(projectId, area, 'audit'), load, open)
  return <Panel title="Audit log" actions={<Button busy={audit.isFetching} onClick={() => open ? void audit.refetch() : setOpen(true)}>{open ? 'Refresh audit log' : 'Load audit log'}</Button>}>
    {open ? <AuditTable query={audit} time={when} /> : null}
  </Panel>
}
