# BuildLens frontend

React 19, React Router 7, TanStack Query 5, Vite. Needs Node 22.18 or later.

```sh
npm ci
npm run dev         # http://127.0.0.1:5173, forwards /api to http://127.0.0.1:8000
npm run typecheck && npm run lint && npm test
npm run build
npm run smoke       # builds, then opens eight pages in Chromium with a stubbed API
```

The first smoke run needs `npx playwright install chromium`. `npm run preview` serves the build on
the same port as `npm run dev`, because the API accepts browser writes only from that origin.

## Where things are

| Path | Holds |
| --- | --- |
| `src/routes.ts` | Every page, its navigation group, `pageHref`, and redirects from old addresses |
| `src/App.tsx` | Page elements, all loaded lazily |
| `src/api/` | `http.ts` (the only `fetch`), `keys.ts` (every query key), one module per router |
| `src/ui/` | Tokens and primitives. Import from `'../ui'`, never from a file inside it |
| `src/shell/` | Frame, navigation, `Page`, `EvidenceRail`, palette |
| `src/session/` | Browser pairing: `SessionGate`, `useSession`, `useDraft` |
| `src/project/` | Project and snapshot scope, readiness, snapshot record |
| `src/jobs/` | Background jobs tray and the pipeline dialog |
| `src/components/` | Pages. Most still use `src/legacy/` styles |
| `src/legacy/` | Old styles, one file per page area. Delete a file when its pages stop using it |

## Building a page

```tsx
export default function ReviewsPage() {
  return <Page title="Reviews" description="What this page shows, in one sentence.">
    <SessionGate>{session => <Reviews project={session.project} />}</SessionGate>
  </Page>
}

function Reviews({ project }: { project: string }) {
  const reviews = useQuery({
    queryKey: keys.paired(project, 'reviews'),
    queryFn: ({ signal }) => http.get<Review[]>(`/projects/${segment(project)}/reviews`, { signal }),
  })
  return <AsyncView query={reviews} loading="Loading reviews…"
    empty={{ when: items => !items.length, view: <EmptyState title="No reviews yet." /> }}>
    {items => <DataTable caption="Reviews" /* … */ />}
  </AsyncView>
}
```

**Frame.** `Page` renders the only `h1`, sets the document title, and takes focus after navigation.
Put sections in `Panel`. Use `EvidenceRail` for the one exhibit that is open.

**Scope.** `useProject()` gives the project and the snapshot on screen. Do not ask for either again
and never fetch "latest" yourself. A page marked `snapshot: true` in `routes.ts` mounts only when a
snapshot exists. Other page state goes in the address with `useSearchParams()`. `usePageParams()`
exists only for pages that still read `?project=`.

**Links.** Use `pageHref(project, 'flows', { entry })`. It encodes every value; scope keys contain
`#`. Pass `snapshot` only when `useProject().pinned` is true.

**Reads.** `useQuery` with a key from `keys.ts`. Pass `signal`. Add `...pinned` when the address
contains a run ID or a digest. Reads retry only when the API did not respond.

**Writes.** `useMutation` with `http.post`. Writes never retry and are not cancelled by leaving the
page. Invalidate the keys the write changed. When a write carries a request ID, reuse that ID if the
answer is lost.

**Errors.** Every failure is an `ApiError`. Switch on `kind` (`offline`, `unpaired`, `disabled`,
`not_found`, `conflict`, `prerequisite`, `invalid`, `refused`, `server`), not on the status. Show it
with `ErrorNotice`, which keeps the server's message and offers pairing when that is what is missing.

## Pairing

Wrap anything that needs an operator session in `SessionGate`. It handles checking, unpaired,
expired, disabled, failed and wrong-project states, and removes its children when the session ends.
Put everything read under a session below `keys.paired(project, …)`: those queries are deleted with
the session. `http.post` adds the CSRF token. Text a person typed belongs in `useDraft(name)`, which
survives an expiry. Pass `recheck` to code that sees a refused session outside `http`.

## Look

One white sheet on a grey desk, separated by hairlines. No cards, pills, gradients or icons as
decoration.

- Colours come only from `src/ui/tokens.css`. A test fails on a colour written anywhere else, on a
  pair below 4.5:1 (3:1 for borders, focus and chart marks), and on text below 12 px.
- Colour means a verdict (`ok`, `warn`, `fail`) or something you can press (`accent`). It always
  repeats a word: use `StatusWord` or `Verdict`.
- Shape means provenance: `TierMark` for Observed, Derived, Inferred and Unknown. Never colour it.
- Cite sources with `ExhibitRef`, numbered in order on the page. Show hashes with `Digest`.
- One primary button per page. Approvals use `ApprovalSheet` and list what is not proven.
- Spacing uses `--s1` to `--s7`, type uses `--type-*`, prose stops at `--prose`.
- Page styles go in `@layer page`. Layers decide which rule wins, not load order.
- Check 320 px and both themes. Wide tables scroll inside `DataTable`; the page never does.

Write for the person using it. Say what happened and what to do next, without internal codes.

## Migrating an old page

1. Replace its loading effects with `useQuery` and its classes with primitives.
2. Remove its files from the `set-state-in-effect` list in `eslint.config.js`.
3. Delete its file in `src/legacy/`. `shared.css` and `understand.css` go last.

## Tests

`renderApp(path, routes)` in `src/test/render.tsx` opens the real application at an address against
`StubServer`. Add routes as `'GET /projects/:project/reviews': [...]`; use `refuse(409, 'CODE')` for
failures. `server.called('POST', /…/)` returns what was sent. Add shared data to `src/test/data.ts`.

The smoke suite uses the same stub and the list in `src/test/checks.ts`. It fails on a request no
stub describes, a page error, an axe violation, or a page wider than the window.
