/** The addresses the smoke suite opens in a browser. `smoke.test.tsx` opens them in jsdom. */
import { CHAT, ENTITY, ENTRY, PLAN, PROJECT, REVISION, RUN, earlier, interpretation, investigation, readyLedger, session } from './data'
import { paired, type StubRoutes } from './server'

const root = `/p/${PROJECT}`
export type Check = {
  name: string; path: string; routes?: StubRoutes
  /** The page's h1, and text that only appears once its data has arrived. */
  heading: string; shows: string
}
export const CHECKS: Check[] = [
  { name: 'home', path: root, heading: 'New task', shows: 'What could break if I change create_order?' },
  { name: 'conversation', path: `${root}/chat/${CHAT}`, heading: 'Why is the same order stored twice?', shows: 'Open as a page' },
  { name: 'setup', path: `${root}/setup`, heading: 'Setup', shows: 'Next: build the catalog.' },
  { name: 'old deep link', path: `/flows?project=${PROJECT}&snapshot=${earlier.id}`, heading: 'Flows', shows: 'POST /api/orders' },
  { name: 'explore', path: `${root}/explore?entity=${encodeURIComponent(ENTITY)}`, heading: 'Browse code', shows: 'method OrderService.create_order at app/orders/service.py lines 41–44' },
  { name: 'explore exhibit', path: `${root}/explore?entity=${encodeURIComponent(ENTITY)}&tab=interpretation&evidence=claim%3A1%3AF1`, routes: { 'GET /projects/:project/snapshots/:snapshot/semantic/entities/:entity/interpretation': interpretation }, heading: 'Browse code', shows: 'Exhibit 2' },
  { name: 'ask', path: `${root}/ask`, heading: 'Ask', shows: 'Sends the question and the evidence found to gemini (stub-model).' },
  { name: 'search', path: `${root}/search?q=create+order&mode=lexical&evidence=hit%3Achunk-1`, heading: 'Search text', shows: 'Exhibit 1' },
  { name: 'flows', path: `${root}/flows?entry=${encodeURIComponent(ENTRY)}`, routes: { 'GET /projects/:project/pipeline': readyLedger }, heading: 'Flows', shows: 'OrderService.create_order' },
  { name: 'flows exhibit', path: `${root}/flows?entry=${encodeURIComponent(ENTRY)}&evidence=S2`, heading: 'Flows', shows: 'Exhibit 3' },
  { name: 'flows lanes', path: `${root}/flows?entry=${encodeURIComponent(ENTRY)}&view=lanes`, heading: 'Flows', shows: 'Order against the other lanes is not known.' },
  { name: 'flows responses', path: `${root}/flows?entry=${encodeURIComponent(ENTRY)}&view=responses`, heading: 'Flows', shows: 'The client may see success before the commit' },
  { name: 'architecture', path: `${root}/architecture`, heading: 'Code map', shows: 'Why imports are unresolved' },
  { name: 'architecture modules', path: `${root}/architecture?view=modules`, heading: 'Code map', shows: '⇄ marks 1 pair that use each other.' },
  { name: 'architecture api', path: `${root}/architecture?view=api`, heading: 'Code map', shows: 'Fits one endpoint' },
  { name: 'architecture packages', path: `${root}/architecture?view=integrations`, heading: 'Code map', shows: 'fastapi' },
  { name: 'architecture database', path: `${root}/architecture?view=database`, heading: 'Code map', shows: 'A missing table is not proof of absence.' },
  { name: 'architecture groups', path: `${root}/architecture?view=subsystems`, heading: 'Code map', shows: 'Order between folders' },
  { name: 'architecture rules', path: `${root}/architecture?view=rules`, heading: 'Code map', shows: 'Cannot be determined' },
  { name: 'architecture cycles', path: `${root}/architecture?view=cycles`, heading: 'Code map', shows: '2 files depend on each other' },
  { name: 'architecture node', path: `${root}/architecture?node=module%3Aapp%2Forders%2Fservice.py&evidence=${encodeURIComponent('edge:imports|app/orders/service.py|unresolved')}`, heading: 'Code map', shows: 'Exhibit 2' },
  { name: 'architecture map', path: `${root}/architecture?node=module%3Aapp%2Forders%2Fservice.py&tab=map`, heading: 'Code map', shows: 'imported by it' },
  { name: 'architecture reach', path: `${root}/architecture?node=module%3Aapp%2Forders%2Fservice.py&tab=reach`, heading: 'Code map', shows: 'There may be more.' },
  { name: 'impact', path: `${root}/impact?entity=${encodeURIComponent(ENTITY)}`, heading: 'Check impact', shows: 'Some evidence is missing' },
  { name: 'impact report', path: `${root}/impact?report=${'7'.repeat(64)}&from=change&evidence=F2`, heading: 'Check impact', shows: 'Exhibit 2' },
  { name: 'impact snapshots', path: `${root}/impact?from=snapshots`, heading: 'Check impact', shows: 'Only these files' },
  { name: 'investigate', path: `${root}/investigate`, heading: 'Find the cause', shows: 'Investigations, newest first' },
  { name: 'investigate run', path: `${root}/investigate?run=${investigation.id}&evidence=found-1`, heading: 'Find the cause', shows: 'Unchanged since it was written' },
  { name: 'lab', path: `${root}/lab`, heading: 'Retrieval lab', shows: '2 of 3 pipelines can run here' },
  { name: 'lab experiments', path: `${root}/lab/experiments?experiment=lc-vector`, heading: 'Retrieval lab', shows: 'Change lc-vector' },
  { name: 'lab probe', path: `${root}/lab/probe`, heading: 'Retrieval lab', shows: 'lc-vector' },
  { name: 'lab index', path: `${root}/lab/indexes?index=${'c'.repeat(64)}&file=app%2Forders%2Fservice.py&evidence=framework-1`, heading: 'Retrieval lab', shows: 'Piece by the framework' },
  { name: 'lab run', path: `${root}/lab/runs?run=bench-1&case=identifier-01.native`, heading: 'Retrieval lab', shows: 'Delivered as context' },
  { name: 'lab loaders', path: `${root}/lab/runs?run=ld1`, heading: 'Retrieval lab', shows: 'Read from outside the folder' },
  { name: 'plan', path: `${root}/plan?plan=${PLAN}`, heading: 'Plan', shows: 'Working draft' },
  { name: 'plan list', path: `${root}/plan`, heading: 'Plan', shows: 'Plans, newest first' },
  { name: 'plan revision', path: `${root}/plan?plan=${PLAN}&revision=${REVISION}&evidence=ev-1`, heading: 'Plan', shows: 'Published with open points' },
  { name: 'plan tasks', path: `${root}/plan?plan=${PLAN}&revision=${REVISION}&part=tasks`, heading: 'Plan', shows: 'Add a unique column' },
  { name: 'plan checks', path: `${root}/plan?plan=${PLAN}&revision=${REVISION}&part=checks`, heading: 'Plan', shows: 'These are tests to make later. None of them was run.' },
  { name: 'plan findings', path: `${root}/plan?plan=${PLAN}&revision=${REVISION}&part=findings`, heading: 'Plan', shows: 'Claims of the draft' },
  { name: 'models', path: `${root}/models`, heading: 'Models', shows: 'Routing is off.', routes: {
    'GET /models/catalog': { routing_enabled: false, revision: 0, models: [], routed_tasks: [], ask: null },
    'GET /projects/:project/routing/policy': { active: null, shadow: null, note: 'No model is qualified.' },
    'GET /projects/:project/routing/decisions': { items: [], limit: 20 },
  } },
  { name: 'build', path: `${root}/build?run=${RUN}`, routes: paired, heading: 'Build', shows: 'Review the grant' },
  { name: 'expired session', path: `${root}/build?run=${RUN}`, routes: { 'GET /build-sessions/current': { ...session, expires_in_seconds: 0 } }, heading: 'Build', shows: 'The pairing ended, so its data was removed from this page. Unsent text is kept until you pair again.' },
  { name: 'unknown page', path: `${root}/no-such-page`, heading: 'Page not found', shows: 'There is no page at this address.' },
]
