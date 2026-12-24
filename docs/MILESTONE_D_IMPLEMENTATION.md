# Milestone D — Trust, Project Memory & Learning Intelligence

**Status · COMPLETE by owner direction.** Work stopped at the delivered scope. The owner
requested closure with the remaining items recorded below. This status carries no claim of
full verification or independent sign-off.

## Delivered

- **Stage 26 — Claim & Evidence Engine.** Structured propositions, scoped native evidence,
  support and contradiction assessments, and named strategy reviews. New plan revisions
  bind Build authorization to the selected strategy and approval generation. Material
  exceptions record the operator’s reason. Legacy approvals retain their original scope.
- **Stage 27 — Project & Decision Memory.** Evidence-linked revisions, provisional lessons,
  owner review, conflict and supersession records, and bounded advisory context in eligible
  requests. Memory-aware Ask is available through the claim workspace. A request carries at most
  six entries: owner-accepted memory first, then operator notes, then lessons BuildLens recorded
  by itself. Lessons that at least two recorded runs left behind are listed as linked groups by
  `buildlens knowledge recurrences` (`GET …/knowledge/memory/recurrences`). A group is computed on
  read, stays provisional and never changes an entry's status: repetition is not evidence of a
  shared cause. Grouping needs identical wording and anchor.
- **Stage 28 — Explain My AI.** Retained-run reconstruction, recorded rationale, checkpoint
  comparisons, verification qualifications, study prompts and approved model follow-ups.

The workspaces are `/claims`, `/memory` and `/explain`. Migrations 0029–0032 were exercised
on a disposable database. The configured project database was left unchanged.

## Checks completed during implementation

Python 3.14 passed 85 focused unit tests and 23 integration tests. The Python 3.11 run
passed 86 focused checks. The frontend suite passed 72 tests. A Chromium smoke test covered
operator pairing, declaration lookup, assessment, memory admission, reopening and disconnect.
Frontend lint, production build, focused UI tests and backend static checks also passed.
The runs covered different revisions during development. Provider tests used scripted responses.

## Remaining work

1. Extend automatic claim extraction and inline assessments across existing workflows.
   The approval gate covers encoded dependencies. Unstated premises in prose can escape it.
2. Group lessons that say the same thing in different words. Evaluate retrieval quality,
   cross-snapshot invalidation, privacy and latency on representative project histories.
3. Deepen algorithm and architecture walkthroughs, long-run navigation and repository-grounded
   follow-ups. Current line-based study prompts are educational suggestions. Retained history
   can lack rationale, source bytes or trusted receipt keys.
4. Finish integration hardening and targeted regression checks for the last changes, especially
   recorded exceptions, memory refresh and retained claim browsing. Verify the target
   PostgreSQL 16 setup. Local integration used PostgreSQL 17 with pgvector.
5. Complete the detailed operator and architecture documentation, including the transition
   from revision-wide approval to named strategies. Live-provider quality evaluation remains
   deferred pending separate authorization.

Earlier milestone qualifications remain tracked in [CURRENT_STATE.md](../CURRENT_STATE.md).
