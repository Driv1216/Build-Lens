import { lazy, useEffect, useState, type ComponentType, type ReactNode } from 'react'
import { QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useParams } from 'react-router'
import { keys } from './api/keys'
import { createQueryClient } from './api/query'
import { ChatProvider } from './chat/ChatProvider'
import { ProjectProvider } from './project/ProjectProvider'
import { SnapshotRequired } from './project/SnapshotRequired'
import { LEGACY_PATHS, legacyTarget, pageInfo, type PageId } from './routes'
import { SessionProvider } from './session/SessionProvider'
import { Mark } from './shell/icons'
import { Page } from './shell/Page'
import { Frame, Shell } from './shell/Shell'
import { lastProject } from './shell/storage'
import { EmptyState } from './ui'

const named = <T extends Record<string, unknown>, K extends keyof T>(load: () => Promise<T>, name: K) =>
  lazy(async () => ({ default: (await load())[name] as ComponentType }))

const ProjectList = lazy(() => import('./project/ProjectList'))
const NewTask = lazy(() => import('./chat/NewTask'))
const ChatPage = lazy(() => import('./chat/ChatPage'))
const ProjectHome = lazy(() => import('./project/ProjectHome'))
const SnapshotRecord = lazy(() => import('./project/SnapshotRecord'))
const AskPage = lazy(() => import('./components/AskPage'))
const SearchPage = lazy(() => import('./components/SearchPage'))
const ExplorePage = named(() => import('./components/explore/ExplorePage'), 'ExplorePage')
const ArchitecturePage = named(() => import('./components/architecture/ArchitecturePage'), 'ArchitecturePage')
const FlowsPage = named(() => import('./components/flows/FlowsPage'), 'FlowsPage')
const ImpactPage = named(() => import('./components/impact/ImpactPage'), 'ImpactPage')
const InvestigatePage = named(() => import('./components/investigate/InvestigatePage'), 'InvestigatePage')
const PlanPage = named(() => import('./components/plan/PlanPage'), 'PlanPage')
const BuildPage = named(() => import('./components/build/BuildPage'), 'BuildPage')
const ModelsPage = lazy(() => import('./components/models/ModelsPage'))
const KnowledgePage = lazy(() => import('./components/knowledge/KnowledgePage'))
const MediaWorkspace = lazy(() => import('./components/MediaWorkspace'))
const Observatory = lazy(() => import('./components/Observatory'))
const IntegrationsPage = lazy(() => import('./components/integrations/IntegrationsPage'))
const SkillsPage = lazy(() => import('./components/skills/SkillsPage'))
const ReviewsPage = lazy(() => import('./components/reviews/ReviewsPage'))
const LabLayout = named(() => import('./components/lab/LabLayout'), 'LabLayout')
const LabOverview = named(() => import('./components/lab/LabOverview'), 'LabOverview')
const ExperimentBuilder = named(() => import('./components/lab/ExperimentBuilder'), 'ExperimentBuilder')
const ProbeWorkbench = named(() => import('./components/lab/ProbeWorkbench'), 'ProbeWorkbench')
const IndexInspector = named(() => import('./components/lab/IndexInspector'), 'IndexInspector')
const RunsBrowser = named(() => import('./components/lab/RunsBrowser'), 'RunsBrowser')
const LoaderLab = named(() => import('./components/lab/LoaderLab'), 'LoaderLab')

/** One entry per page. `routes.ts` decides which of them need a snapshot. */
const ELEMENTS: Record<Exclude<PageId, 'home' | 'chat' | 'lab'>, ReactNode> = {
  setup: <ProjectHome />,
  snapshot: <SnapshotRecord />,
  ask: <AskPage />,
  search: <SearchPage />,
  explore: <ExplorePage />,
  architecture: <ArchitecturePage />,
  flows: <FlowsPage />,
  explain: <KnowledgePage page="explain" />,
  investigate: <InvestigatePage />,
  impact: <ImpactPage />,
  plan: <PlanPage />,
  build: <BuildPage />,
  failures: <Observatory page="failures" />,
  reviews: <ReviewsPage />,
  claims: <KnowledgePage page="claims" />,
  models: <ModelsPage />,
  memory: <KnowledgePage page="memory" />,
  artifacts: <MediaWorkspace visual={false} />,
  visual: <MediaWorkspace visual />,
  runs: <Observatory page="runs" />,
  evaluations: <Observatory page="evaluations" />,
  integrations: <IntegrationsPage />,
  skills: <SkillsPage />,
}

/** Everything under /p/:project shares one resolved scope, one session and one shell. */
function ProjectArea() {
  const { project = '' } = useParams()
  const client = useQueryClient()
  useEffect(() => () => {
    void client.cancelQueries({ queryKey: keys.allPaired })
    client.removeQueries({ queryKey: keys.allPaired })
  }, [client, project])
  return <SessionProvider project={project}>
    <ProjectProvider key={project} projectId={project}>
      <ChatProvider><Shell>
        <Routes>
          <Route index element={<NewTask />} />
          <Route path="chat/:chat" element={<ChatPage />} />
          {Object.entries(ELEMENTS).map(([id, element]) => <Route key={id} path={id}
            element={pageInfo(id as PageId).snapshot ? <SnapshotRequired key={id} page={id as PageId}>{element}</SnapshotRequired> : <div key={id}>{element}</div>} />)}
          <Route path="lab" element={<LabLayout />}>
            <Route index element={<LabOverview />} />
            <Route path="experiments" element={<ExperimentBuilder />} />
            <Route path="probe" element={<ProbeWorkbench />} />
            <Route path="indexes" element={<IndexInspector />} />
            <Route path="runs" element={<RunsBrowser />} />
            <Route path="loaders" element={<LoaderLab />} />
          </Route>
          <Route path="*" element={<NotFound />} />
        </Routes>
      </Shell></ChatProvider>
    </ProjectProvider>
  </SessionProvider>
}

function NotFound() {
  const { pathname } = useLocation()
  return <Page title="Page not found"><EmptyState title="There is no page at this address." action={<Link to="/">See all projects</Link>}>
    <p><code>{pathname}</code></p></EmptyState></Page>
}

const brand = <Link to="/" className="brand"><Mark />BuildLens</Link>

function LegacyRedirect() {
  const { pathname, search } = useLocation()
  return <Navigate replace to={legacyTarget(pathname, search, lastProject()) ?? '/'} />
}

export function AppRoutes() {
  return <Routes>
    <Route path="/" element={<SessionProvider><Frame start={brand}><ProjectList /></Frame></SessionProvider>} />
    <Route path="/p/:project/*" element={<ProjectArea />} />
    {LEGACY_PATHS.map(id => <Route key={id} path={`/${id}/*`} element={<LegacyRedirect />} />)}
    <Route path="*" element={<Frame start={brand}><NotFound /></Frame>} />
  </Routes>
}

export default function App() {
  const [client] = useState(createQueryClient)
  return <QueryClientProvider client={client}><BrowserRouter><AppRoutes /></BrowserRouter></QueryClientProvider>
}
