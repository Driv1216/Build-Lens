import { NavLink, Outlet } from 'react-router'
import { Page } from '../../shell/Page'
import '../evidence/evidence.css'
import './lab.css'
import { useLabLink } from './useLabLink'

const SECTIONS = [
  ['', 'What can run'], ['experiments', 'Experiments'], ['probe', 'Compare a question'],
  ['indexes', 'Indexes'], ['runs', 'Benchmark runs'], ['loaders', 'Loader safety'],
] as const

/** Records are readable without a snapshot. Each section says so when it needs one. */
export function LabLayout() {
  const link = useLabLink()
  return <Page className="case" title="Retrieval lab" description="Compare how BuildLens, LangChain and LlamaIndex find evidence in the same code. Nothing here changes how questions are answered.">
    <nav className="tablist" aria-label="Parts of the retrieval lab">{SECTIONS.map(([id, label]) => <NavLink key={id} end={!id} to={link(id)}>{label}</NavLink>)}</nav>
    <Outlet />
  </Page>
}
