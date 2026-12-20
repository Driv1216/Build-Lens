import { Suspense, lazy, useEffect, useState, type FormEvent } from 'react'
import { BrowserRouter, Link, Route, Routes } from 'react-router'
import { createProject, listProjects, type Project } from './api/projects'
import { ProjectSnapshotPanel } from './components/ProjectSnapshotPanel'
import { ArchitecturePage } from './components/architecture/ArchitecturePage'
import { ExplorePage } from './components/explore/ExplorePage'
import { FlowsPage } from './components/flows/FlowsPage'
import { ImpactPage } from './components/impact/ImpactPage'
import { ExperimentBuilder } from './components/lab/ExperimentBuilder'
import { IndexInspector } from './components/lab/IndexInspector'
import { LabLayout } from './components/lab/LabLayout'
import { LabOverview } from './components/lab/LabOverview'
import { LoaderLab } from './components/lab/LoaderLab'
import { ProbeWorkbench } from './components/lab/ProbeWorkbench'

// Charting/table libraries are only needed on the runs page: keep them out of the main bundle.
const InvestigatePage = lazy(() => import('./components/investigate/InvestigatePage').then(module => ({ default: module.InvestigatePage })))
const PlanPage = lazy(() => import('./components/plan/PlanPage').then((module) => ({ default: module.PlanPage })))
const BuildPage = lazy(() => import('./components/build/BuildPage').then(module => ({ default: module.BuildPage })))
const MediaWorkspace = lazy(() => import('./components/MediaWorkspace'))
const Observatory = lazy(() => import('./components/Observatory'))
const KnowledgePage = lazy(() => import('./components/knowledge/KnowledgePage'))
const RunsBrowser = lazy(() => import('./components/lab/RunsBrowser').then((m) => ({ default: m.RunsBrowser })))
// Milestone G workspaces (Stages 35-37): loaded only when opened.
const IntegrationsPage = lazy(() => import('./components/integrations/IntegrationsPage'))
const SkillsPage = lazy(() => import('./components/skills/SkillsPage'))
const ReviewsPage = lazy(() => import('./components/reviews/ReviewsPage'))

function Dashboard() {
  const [projects, setProjects] = useState<Project[]>([])
  const [name, setName] = useState('')
  const [rootPath, setRootPath] = useState('')
  const [loading, setLoading] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    void listProjects()
      .then((items) => active && setProjects(items))
      .catch((reason: unknown) => active && setError(messageFrom(reason)))
      .finally(() => active && setLoading(false))
    return () => {
      active = false
    }
  }, [])

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      const project = await createProject({ name, root_path: rootPath })
      setProjects((current) => [project, ...current])
      setName('')
      setRootPath('')
    } catch (reason: unknown) {
      setError(messageFrom(reason))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="shell">
      <header>
        <p className="eyebrow">Phase 2 · Stage 12 · Evidence, retrieval and framework laboratory</p>
        <h1>BuildLens</h1>
        <p className="subtitle">Register local projects, capture snapshots, prepare local embeddings, and search exact source evidence.</p>
        <nav className="app-nav"><Link to="/explore">Explore the semantic catalog →</Link> <Link to="/architecture">Architecture →</Link> <Link to="/flows">Flow traces →</Link> <Link to="/impact">Engineering impact →</Link> <Link to="/plan">Engineering plans →</Link> <Link to="/investigate">Investigate →</Link> <Link to="/build">Build →</Link> <Link to="/claims">Claim evidence →</Link> <Link to="/memory">Project memory →</Link> <Link to="/explain">Explain My AI →</Link> <Link to="/artifacts">Artifacts →</Link> <Link to="/visual">Visual engineering →</Link> <Link to="/runs">Execution traces →</Link> <Link to="/evaluations">Evaluations →</Link> <Link to="/failures">Failure investigations →</Link> <Link to="/integrations">Integrations →</Link> <Link to="/skills">Skills →</Link> <Link to="/reviews">Reviews →</Link> <Link to="/lab">Open the LangChain / LlamaIndex laboratory →</Link></nav>
      </header>

      <section className="card" aria-labelledby="new-project-heading">
        <h2 id="new-project-heading">Add a project</h2>
        <form onSubmit={onSubmit}>
          <label>
            Project name
            <input value={name} onChange={(event) => setName(event.target.value)} required maxLength={200} />
          </label>
          <label>
            Root path
            <input value={rootPath} onChange={(event) => setRootPath(event.target.value)} required />
          </label>
          <button type="submit" disabled={submitting}>
            {submitting ? 'Adding…' : 'Add project'}
          </button>
        </form>
      </section>

      <section className="card" aria-labelledby="projects-heading">
        <div className="section-heading">
          <h2 id="projects-heading">Projects</h2>
          <span>{projects.length}</span>
        </div>
        {loading && <p role="status">Loading projects…</p>}
        {!loading && error && <p className="error" role="alert">{error}</p>}
        {!loading && !error && projects.length === 0 && <p>No projects registered yet.</p>}
        {!loading && !error && projects.length > 0 && (
          <ul className="project-list">
            {projects.map((project) => (
              <li key={project.id}>
                <strong>{project.name}</strong>
                <code>{project.root_path}</code>
                <ProjectSnapshotPanel project={project} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  )
}

function messageFrom(reason: unknown): string {
  return reason instanceof Error ? reason.message : 'Unable to reach the BuildLens API.'
}

function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/explore" element={<ExplorePage />} />
        <Route path="/architecture" element={<ArchitecturePage />} />
        <Route path="/flows" element={<FlowsPage />} />
        <Route path="/impact" element={<ImpactPage />} />
        <Route path="/investigate" element={<Suspense fallback={<p role="status">Loading Investigator…</p>}><InvestigatePage /></Suspense>} />
        <Route path="/plan" element={<Suspense fallback={<p role="status">Loading plans…</p>}><PlanPage /></Suspense>} />
        <Route path="/build" element={<Suspense fallback={<p role="status">Loading Build…</p>}><BuildPage /></Suspense>} />
        {['claims','memory','explain'].map(page => <Route key={page} path={'/' + page} element={<Suspense fallback={<p role="status">Loading knowledge…</p>}><KnowledgePage key={page} page={page} /></Suspense>} />)}
        {['artifacts', 'visual'].map(page => <Route key={page} path={'/' + page} element={<Suspense fallback={<p role="status">Opening private evidence…</p>}><MediaWorkspace key={page} visual={page === 'visual'} /></Suspense>} />)}
        {['runs', 'evaluations', 'failures'].map(page => <Route key={page} path={'/' + page} element={<Suspense fallback={<p role="status">Loading evidence…</p>}><Observatory key={page} page={page} /></Suspense>} />)}
        <Route path="/integrations" element={<Suspense fallback={<p role="status">Loading integrations…</p>}><IntegrationsPage /></Suspense>} />
        <Route path="/skills" element={<Suspense fallback={<p role="status">Loading skills…</p>}><SkillsPage /></Suspense>} />
        <Route path="/reviews" element={<Suspense fallback={<p role="status">Loading reviews…</p>}><ReviewsPage /></Suspense>} />
        <Route path="/lab"  element={<LabLayout />}>
          <Route index element={<LabOverview />} />
          <Route path="experiments" element={<ExperimentBuilder />} />
          <Route path="probe" element={<ProbeWorkbench />} />
          <Route path="indexes" element={<IndexInspector />} />
          <Route path="runs" element={<Suspense fallback={<p className="note">Loading runs…</p>}><RunsBrowser /></Suspense>} />
          <Route path="loaders" element={<LoaderLab />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

export default App
