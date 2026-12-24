# Security model

BuildLens is a single-user tool that listens on loopback. This page states what it protects, from
whom, with which control, and what is left over. A control is listed only when code enforces it.

## Assets

| Asset | Where it lives |
| --- | --- |
| Project source, including anything private in it | The registered directory; screened copies in PostgreSQL |
| Provider and integration credentials | Process settings; macOS Keychain for Stage 35 connections |
| The developer's machine and account | Everything the user running BuildLens can do |
| Evidence integrity: snapshots, analyses, receipts | PostgreSQL |

## Who is trusted

- **The person at the terminal** is trusted and is treated as the owner of every project.
- **Repository content is not trusted.** Files, file names, Git configuration, attributes, comments and
  documentation are data. So is everything a model or a remote server returns.
- **Web pages are not trusted.** A page in the user's browser must not reach the API.
- **Other processes of the same user are trusted by default.** See "Local processes" below.

## Boundaries and controls

### Repository to BuildLens

Registering or scanning a repository does not run anything the repository names.

- Git reads its settings from a private metadata directory, not from the repository. BuildLens writes
  that configuration from a fixed list of settings with checked literal values, and copies HEAD, the
  index and the branch reference beside it. Filters, fsmonitor, hooks, textconv, external diff,
  credential helpers, includes and worktree configuration never reach Git, whatever their names
  contain (`infrastructure/discovery/git.py`). A configuration Git cannot parse makes Git state
  `unavailable`, and the scan then includes no files.
- Source is read through descriptors that do not follow symbolic links and do not cross mounts.
- `.env` files, key files and similar names are excluded by name before they are opened.
- Parsers run in supervised worker processes with time, memory and size limits. They parse; they do not
  import or execute project code.

Left over: Git still parses hostile object and index bytes, so a memory-safety defect in Git itself is
in reach. Project code runs only in the Build guest, which has its own documentation.

### Source to storage and to other services

`domain/secret_scan.py` (`secret-screen.v3`) recognises about 40 provider credential formats, private
keys, JSON Web Tokens, connection-string passwords, and a random-looking value assigned to a name that
says it is a secret. A file with a match is not stored as evidence. Error codes name the kind of match
and never contain it.

The current detector runs again immediately before content leaves:

| Path | Where |
| --- | --- |
| Ask, including token counting | `application/ask.py` |
| Semantic, flow, investigation, plan, Build, knowledge and image requests | `OutboundGate.redeem` |
| GitHub and other governed integration requests | `external_disclosure.py`, and again before the send permit |
| LangSmith export | At preview, and again on each request |
| Skill packages | At import |

A refused request is recorded as not sent. Changing the screening version makes earlier structure and
processing runs incompatible. Their content is withheld until both are run again; nothing is deleted.

Measured on 2026-12-24 with `backend/tests/unit/test_secret_scan.py` and synthetic values:

- All 38 credential forms in the test are recognised, plain and inside once- or twice-encoded JSON.
- A random value assigned to `API_KEY` is recognised in 95.6% of cases at 20 letters and digits,
  97.3% at 24, 99.3% at 32 and 99.8% at 40.
- Of 921 text files in this repository, lockfiles included, four are flagged. Three tests contain a
  synthetic GitHub token and one guest source file contains a throwaway password.
- Of 6,063 installed Python package files, two are flagged. Of 13,339 npm package files, one is.

Left over: short or word-like passwords, UUID-shaped keys and encoded or split secrets are not
recognised. Screening lowers the chance of a leak; it does not prove absence. Source you choose to send
to a provider is still sent.

### Browser to API

`api/http_policy.py` applies these rules to every route:

- mutations must be JSON, which forces a cross-origin preflight;
- a mutation from an origin other than the local interface is refused;
- requests a browser marks as cross-site are refused, except the single-use OAuth callback;
- unknown Host values are refused, which stops DNS rebinding;
- responses are `no-store`.

### Local processes

**By default the API has no login.** Any process that runs as you, or as another user of the same
machine, can call `127.0.0.1:8000`. It can register a directory, read files under it that the name and
secret rules allow, and use enabled features, including paid providers. Build, integration, skill and
review operations check the operator credential or a paired session in every mode.

Processes running as you can already read your files directly, so for a single-user machine the default
gives them little they lack. It matters on a shared machine, or when a sandboxed application has
network access but no file access.

Strict mode closes this:

```sh
BUILDLENS_API_PAIRING_REQUIRED=true
BUILDLENS_BUILD_OPERATOR_TOKEN=<at least 32 random characters>
```

Every request then needs the operator bearer credential or a paired browser session. The exceptions are
health, issuing a pairing code (which checks the bearer itself), activating one, and the OAuth callback.
Unknown paths and the OpenAPI document are refused too. The process does not start when the token is
missing or short. Pair a browser from a terminal with
`buildlens build pair <project-id>`.

A session lasts one hour, ends when the server restarts, must send its CSRF token with each mutation, and
reaches only the routes of the project it was paired for. Limits of strict mode:

- Routes without a project in their path accept any session. A session can list projects, use the
  framework laboratory and register another project, but cannot read that project without pairing it.
- The first project must be created from a terminal, because pairing needs a project.
- A process that can read your settings, your browser profile or the server's memory can still get in.
- Traffic on loopback is not encrypted.

### Models and remote servers

Repository text is labelled as untrusted data in every prompt, and no model output runs by itself. Tool
calls go through an allowlist with typed arguments; effects need their own authority. Integration
requests use single-use permits, pinned public addresses and credentials the caller never sees. Remote
tool descriptions are quarantined until reviewed in a terminal.

Left over: labelling does not prevent prompt injection. A hostile repository can make an answer or a plan
wrong or misleading. Citations and human confirmation are what limit the effect.

### Database

PostgreSQL holds screened source and all evidence without encryption by BuildLens. Whoever can read the
database can read the source; whoever can write it can alter evidence. Metered limits and session
timeouts are sent as bound parameters.

## Reporting a weakness

Include the smallest repository or request that shows it. Do not include a real credential.
