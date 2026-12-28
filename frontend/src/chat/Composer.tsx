import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getGeneration } from '../api/ask'
import type { Mode, Options } from '../api/chats'
import { keys } from '../api/keys'
import { listEntities } from '../api/semantic'
import { PROFILES } from '../components/investigate/words'
import { useLink } from '../components/evidence/useLink'
import { useProject } from '../project/context'
import { useDraft } from '../session/context'
import { Icon, type IconName } from '../shell/icons'
import { Menu, type Choice } from '../ui'
import type { Message } from './context'
import { ACTIONS, actionOf } from './route'

const DEPTHS: Choice[] = PROFILES.map(item => ({ id: item.id, label: item.label, hint: item.id === 'local' ? item.text : `${item.text} You approve each request.` }))
const LIMIT = 32_000

/** The message box. "/" offers actions and "@" offers files, both filtered while typing. */
export function Composer({ name, placeholder, side, start, focus, disabled, onSend, onStop }: {
  /** Keeps an unsent message while other pages are open. */
  name: string
  placeholder: string; side: 'above' | 'below'; focus?: boolean; disabled?: boolean
  /** Text and action to begin with. Change `key` with it. */
  start?: { text: string; mode: Mode }
  onSend: (message: Message) => void
  /** Given while something can be stopped. */
  onStop?: () => void
}) {
  const { projectId, snapshotId } = useProject()
  const link = useLink()
  const id = useId()
  const [text, setText] = useDraft(name, start?.text)
  const [mode, setMode] = useState<Mode>(start?.mode ?? 'auto')
  const [profile, setProfile] = useState<Options['profile']>('local')
  const [files, setFiles] = useState<string[]>([])
  const [at, setAt] = useState(0)
  const [shut, setShut] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const generation = useQuery({ queryKey: ['generation'], queryFn: ({ signal }) => getGeneration(signal) })
  useEffect(() => { if (focus) { box.current?.focus({ preventScroll: true }); box.current?.setSelectionRange(LIMIT, LIMIT) } }, [focus])
  useEffect(() => { const area = box.current; if (area) { area.style.height = 'auto'; area.style.height = `${Math.min(area.scrollHeight, 240)}px` } }, [text])

  const slash = /^\/(\w*)$/.exec(text)
  const mention = /(?:^|\s)@([\w./-]*)$/.exec(text)
  const q = mention?.[1] ?? ''
  const found = useQuery({
    queryKey: keys.entities(projectId, snapshotId, { q, kind: 'file' }), enabled: Boolean(mention && snapshotId), retry: false,
    queryFn: ({ signal }) => listEntities(projectId, snapshotId, { q: q || undefined, kind: 'file' }, 0, signal),
  })
  const offers: { id: string; label: string; hint: string; icon: IconName }[] = shut ? []
    : slash ? ACTIONS.filter(item => `${item.id} ${item.label}`.toLowerCase().includes(slash[1].toLowerCase()))
      : mention ? (found.data?.items ?? []).filter(item => !files.includes(item.locator)).slice(0, 7).map(item => ({ id: item.locator, label: item.locator.split('/').at(-1)!, hint: item.locator.split('/').slice(0, -1).join('/'), icon: 'file' }))
        : []
  const active = Math.min(at, offers.length - 1)
  const action = actionOf(mode)
  const ready = Boolean(text.trim()) && text.length <= LIMIT && !disabled

  function accept(choice: string) {
    if (slash) { setMode(choice as Mode); setText('') }
    else { setFiles(all => [...all, choice].slice(0, 16)); setText(text.replace(/@[\w./-]*$/, '')) }
    setAt(0)
    box.current?.focus()
  }
  function send() {
    if (!ready) return
    onSend({ text: text.trim(), mode, files, profile })
    setText('')
    setFiles([])
  }
  function onKeyDown(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing) return
    if (offers.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault()
      setAt((active + (event.key === 'ArrowDown' ? 1 : -1) + offers.length) % offers.length)
    } else if (offers.length && event.key === 'Escape') { event.stopPropagation(); setShut(true) }
    else if (offers.length && (event.key === 'Tab' || event.key === 'Enter') && !event.shiftKey) { event.preventDefault(); accept(offers[active].id) }
    else if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send() }
  }
  const model = generation.data ? (generation.data.configured ? generation.data.model_id : 'No model') : null
  return <form className="composer" onSubmit={event => { event.preventDefault(); send() }}>
    {offers.length ? <div className={`menu-list menu-${side} composer-offers`} role="listbox" id={`${id}-offers`} aria-label={slash ? 'Actions' : 'Files'}>
      {offers.map((item, index) => <div key={item.id} id={`${id}-${index}`} role="option" aria-selected={index === active} className="menu-item" onPointerMove={() => setAt(index)} onPointerDown={event => event.preventDefault()} onClick={() => accept(item.id)}>
        <Icon name={item.icon} /><span><span>{item.label}</span><small>{item.hint}</small></span></div>)}</div> : null}
    {files.length ? <ul className="composer-files" aria-label="Files in this message">{files.map(path => <li key={path}>
      <button type="button" aria-label={`Remove ${path}`} onClick={() => setFiles(files.filter(item => item !== path))}><Icon name="file" size={14} /><span>{path.split('/').at(-1)}</span><Icon name="close" size={12} /></button></li>)}</ul> : null}
    <textarea ref={box} rows={1} value={text} disabled={disabled} aria-label="Message" placeholder={placeholder} maxLength={LIMIT}
      aria-haspopup="listbox" aria-autocomplete="list" aria-controls={offers.length ? `${id}-offers` : undefined} aria-activedescendant={offers.length ? `${id}-${active}` : undefined}
      onChange={event => { setText(event.target.value); setAt(0); setShut(false) }} onKeyDown={onKeyDown} />
    <div className="composer-bar">
      <button type="button" className="icon-button" aria-label="Add a file" title="Add a file" disabled={disabled} onClick={() => { setText(`${text}${text && !/\s$/.test(text) ? ' ' : ''}@`); setShut(false); box.current?.focus() }}><Icon name="plus" /></button>
      <Menu label={`Action: ${action.label}`} side={side} choices={ACTIONS} value={mode} onChoose={value => setMode(value as Mode)}><Icon name={action.icon} size={15} />{action.label}<Icon name="down" size={12} /></Menu>
      {mode === 'investigate' || mode === 'auto' ? <Menu label={`Work for finding a cause: ${PROFILES.find(item => item.id === profile)!.label}`} side={side} className="btn-quiet composer-depth" choices={DEPTHS} value={profile} onChoose={value => setProfile(value as Options['profile'])}>
        {PROFILES.find(item => item.id === profile)!.label}<Icon name="down" size={12} /></Menu> : null}
      <span className="composer-space" />
      {model ? <Link className="composer-model" to={link('models')} title={generation.data?.configured ? `Answers come from ${generation.data.provider}` : generation.data?.guidance}><Icon name="chip" size={15} /><span>{model}</span></Link> : null}
      {onStop && !text.trim() ? <button type="button" className="composer-send" aria-label="Stop" title="Stop" onClick={onStop}><Icon name="stop" /></button>
        : <button type="submit" className="composer-send" aria-label="Send" title="Send" disabled={!ready}><Icon name="up" /></button>}
    </div>
  </form>
}
