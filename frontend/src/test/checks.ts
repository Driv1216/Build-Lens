/** The eight addresses the smoke suite opens in a browser. `smoke.test.tsx` opens them in jsdom. */
import { ENTITY, ENTRY, PLAN, PROJECT, RUN, earlier, readyLedger, session } from './data'
import { paired, type StubRoutes } from './server'

const root = `/p/${PROJECT}`
export type Check = {
  name: string; path: string; routes?: StubRoutes
  /** The page's h1, and text that only appears once its data has arrived. */
  heading: string; shows: string
}
export const CHECKS: Check[] = [
  { name: 'home', path: root, heading: 'Orders service', shows: 'Next: build the catalog.' },
  { name: 'old deep link', path: `/flows?project=${PROJECT}&snapshot=${earlier.id}`, heading: 'Flows', shows: 'POST /api/orders' },
  { name: 'explore', path: `${root}/explore?entity=${encodeURIComponent(ENTITY)}`, heading: 'Entities', shows: 'method OrderService.create_order at app/orders/service.py lines 41–44' },
  { name: 'flows', path: `${root}/flows?entry=${encodeURIComponent(ENTRY)}`, routes: { 'GET /projects/:project/pipeline': readyLedger }, heading: 'Flows', shows: 'OrderService.create_order' },
  { name: 'plan', path: `${root}/plan?plan=${PLAN}`, heading: 'Plan', shows: 'draft' },
  { name: 'build', path: `${root}/build?run=${RUN}`, routes: paired, heading: 'Build', shows: 'Approve displayed write grant' },
  { name: 'expired session', path: `${root}/build?run=${RUN}`, routes: { 'GET /build-sessions/current': { ...session, expires_in_seconds: 0 } }, heading: 'Build', shows: 'The pairing ended, so its data was removed from this page. Unsent text is kept until you pair again.' },
  { name: 'unknown page', path: `${root}/no-such-page`, heading: 'Page not found', shows: 'There is no page at this address.' },
]
