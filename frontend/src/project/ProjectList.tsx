import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router'
import { keys } from '../api/keys'
import { createProject, listProjects, type Project } from '../api/projects'
import { pageHref } from '../routes'
import { Page } from '../shell/Page'
import { ThemeMenu } from '../shell/ThemeMenu'
import { AsyncView, Button, EmptyState, ErrorNotice, Panel, TextField } from '../ui'
import './project.css'

const day = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })

/** Registered projects. The list and the form fail separately. */
export default function ProjectList() {
  const client = useQueryClient()
  const navigate = useNavigate()
  const projects = useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => listProjects(signal) })
  const [name, setName] = useState('')
  const [root, setRoot] = useState('')
  const create = useMutation({
    mutationFn: createProject,
    onSuccess: project => {
      client.setQueryData<Project[]>(keys.projects, current => [project, ...(current ?? [])])
      void navigate(pageHref(project.id, 'home'))
    },
  })
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!create.isPending) create.mutate({ name: name.trim(), root_path: root.trim() })
  }
  return <Page title="Projects" description="Each project is one local repository. BuildLens reads it and keeps its own record. It does not change the files.">
    <AsyncView query={projects} loading="Loading projects…" errorTitle="The projects could not be loaded."
      empty={{ when: items => items.length === 0, view: <EmptyState title="No projects yet."><p>Add the first one below.</p></EmptyState> }}>
      {items => <ul className="project-list">{items.map(project => <li key={project.id}><Link to={pageHref(project.id, 'home')}>
        <strong>{project.name}</strong><code>{project.root_path}</code><span className="muted">Added {day.format(new Date(project.created_at))}</span></Link></li>)}</ul>}
    </AsyncView>
    <Panel title="Add a project">
      <form className="stack" onSubmit={submit}>
        <div className="project-form">
          <TextField label="Name" required maxLength={200} value={name} onChange={event => setName(event.target.value)} />
          <TextField label="Repository folder" required evidence spellCheck={false} autoCapitalize="off" placeholder="/Users/you/work/repository" value={root} onChange={event => setRoot(event.target.value)} />
          <Button type="submit" variant="primary" busy={create.isPending}>Add project</Button>
        </div>
        {create.error ? <ErrorNotice error={create.error} title="The project was not added." /> : null}
      </form>
    </Panel>
    <div style={{ maxWidth: '12rem' }}><ThemeMenu /></div>
  </Page>
}
