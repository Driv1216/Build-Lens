import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router'
import { deleteChat, renameChat, type Chat } from '../api/chats'
import { ApiError } from '../api/http'
import { keys } from '../api/keys'
import { visible } from '../components/evidence/visible'
import { ExhibitScope } from '../components/evidence/useExhibit'
import { useLink } from '../components/evidence/useLink'
import '../components/evidence/evidence.css'
import { useProject } from '../project/context'
import { Page, PageTitle } from '../shell/Page'
import { Icon } from '../shell/icons'
import { AsyncView, Button, Dialog, EmptyState, ErrorNotice, Menu, TextField } from '../ui'
import { readChat } from './work'
import { Composer } from './Composer'
import { ThreadContext, useChatActions } from './context'
import { TurnView } from './TurnView'
import './chat.css'

export default function ChatPage() {
  const { chat = '' } = useParams()
  const { projectId } = useProject()
  const client = useQueryClient()
  const link = useLink()
  const navigate = useNavigate()
  const query = useQuery({ queryKey: keys.chat(projectId, chat), queryFn: ({ signal }) => readChat(client, projectId, chat, signal), staleTime: Infinity })
  if (query.error instanceof ApiError && query.error.kind === 'not_found' && !query.data) {
    return <Page title="Task not found"><EmptyState title="This task does not exist." action={<Button onClick={() => void navigate(link('home'))}>Start a new task</Button>}><p>It may have been deleted, or it belongs to another project.</p></EmptyState></Page>
  }
  return query.data ? <Thread key={chat} chat={query.data} /> : <Page title="Task"><AsyncView query={query} loading="Opening the task…" errorTitle="The task could not be opened.">{() => null}</AsyncView></Page>
}

function Thread({ chat }: { chat: Chat }) {
  const { projectId, snapshotId } = useProject()
  const { work, unsaved, send, stop, save } = useChatActions()
  const count = useRef(chat.turns.length)
  const thread = useMemo(() => ({ chat: chat.id, turns: chat.turns }), [chat.id, chat.turns])
  const last = chat.turns.at(-1)
  useEffect(() => {
    if (chat.turns.length > count.current && last) document.getElementById(`turn-${last.id}`)?.scrollIntoView?.({ block: 'start' })
    count.current = chat.turns.length
  }, [chat.turns.length, last])
  const working = [...chat.turns].reverse().find(turn => work.get(turn.id)?.state === 'working')
  return <ThreadContext value={thread}>
    <PageTitle title={visible(chat.title)}><ChatMenu chat={chat} /></PageTitle>
    <div className="thread">
      {unsaved.has(chat.id) ? <ErrorNotice title="This conversation is only in this tab." error={unsaved.get(chat.id)} action={<Button onClick={() => save(chat.id)}>Save it again</Button>} /> : null}
      {chat.turns.map(turn => <ExhibitScope key={turn.id} value={turn.id}><TurnView chat={chat.id} turn={turn} /></ExhibitScope>)}
    </div>
    <div className="thread-composer"><Composer name={`chat/${projectId}/${chat.id}`} side="above" disabled={!snapshotId} placeholder="Ask a follow-up, or describe the next step"
      onSend={message => send(chat.id, message)} onStop={working ? () => stop(working.id) : undefined} /></div>
  </ThreadContext>
}

function ChatMenu({ chat }: { chat: Chat }) {
  const { projectId } = useProject()
  const client = useQueryClient()
  const navigate = useNavigate()
  const link = useLink()
  const [open, setOpen] = useState<'rename' | 'delete' | null>(null)
  const [title, setTitle] = useState(chat.title)
  const close = () => { setOpen(null); rename.reset(); remove.reset() }
  const rename = useMutation({
    mutationFn: () => renameChat(projectId, chat.id, title.trim()),
    onSuccess: () => {
      client.setQueryData<Chat>(keys.chat(projectId, chat.id), value => value && { ...value, title: title.trim() })
      void client.invalidateQueries({ queryKey: keys.chats(projectId), exact: true })
      close()
    },
  })
  const remove = useMutation({
    mutationFn: () => deleteChat(projectId, chat.id),
    onSuccess: () => {
      void navigate(link('home'))
      client.removeQueries({ queryKey: keys.chat(projectId, chat.id) })
      void client.invalidateQueries({ queryKey: keys.chats(projectId), exact: true })
    },
  })
  return <>
    <Menu label="Task options" className="icon-button" choices={[{ id: 'rename', label: 'Rename', icon: 'pen' }, { id: 'delete', label: 'Delete', icon: 'trash' }]}
      onChoose={id => { setTitle(chat.title); setOpen(id as 'rename' | 'delete') }}><Icon name="dots" /></Menu>
    <Dialog open={open === 'rename'} title="Rename this task" onClose={close}>
      <form className="stack" onSubmit={(event: FormEvent) => { event.preventDefault(); rename.mutate() }}>
        <TextField label="Name" value={title} required maxLength={200} autoFocus onChange={event => setTitle(event.target.value)} />
        {rename.error ? <ErrorNotice error={rename.error} title="The name was not changed." /> : null}
        <div className="row"><Button type="submit" variant="primary" busy={rename.isPending} disabled={!title.trim()}>Rename</Button><Button variant="quiet" onClick={close}>Cancel</Button></div></form>
    </Dialog>
    <Dialog open={open === 'delete'} title="Delete this task?" onClose={close}>
      <p>The conversation and its answers are removed for good. Investigations, plans, reports and Builds it started are kept on their own pages.</p>
      {remove.error ? <ErrorNotice error={remove.error} title="The task was not deleted." /> : null}
      <div className="row"><Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete the task</Button><Button variant="quiet" onClick={close}>Keep it</Button></div>
    </Dialog>
  </>
}
