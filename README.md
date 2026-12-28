# BuildLens

BuildLens helps you understand a codebase and change it safely. You describe a problem, a question or a change in
plain words. BuildLens reads your repository, does the matching work and shows the code behind every result.

It runs on your own computer, for one person. Your code stays there unless you turn on a cloud model or connect an
outside service.

![The New task page, with a message box and suggestions taken from the project](docs/images/new-task.png)

## What you can do

Type a message and press Enter. In **Auto**, BuildLens picks one of these actions from your words, says why, and
lets you switch to another.

| Action | Example | What you get |
|---|---|---|
| **Ask** | "How are sessions stored?" | An answer that cites the code it used. Needs a model |
| **Find the cause** | "Why does checkout time out?" | Possible explanations, with the evidence for and against each |
| **Check impact** | "What could break if I change `create_order`?" | The code connected to that change, and how it is connected |
| **Plan** | "Add rate limiting to the API" | Evidence for the change, then a plan to review and approve. A model drafts it, or you do |
| **Build** | "Implement this plan" | The change made in a private copy and checked there. You decide whether to apply it. Needs [extra setup](#building-changes) |
| **Review** | "Review this change" | Problems found by fixed rules, such as a function that was removed but is still used. Off until you turn it on |

Type `/` to choose an action yourself, or `@` to add a file. Conversations are saved, so you can come back to them.

![An impact check in a conversation, listing connected code with its evidence](docs/images/check-impact.png)

The **Tools** menu opens the rest:

- **Code:** browse files and declarations, see a map of modules, APIs and database tables, and follow a request
  through the code.
- **Checks:** test a claim against the evidence, compare screenshots of an interface, run evaluations, and see what
  BuildLens itself did.
- **Knowledge:** project memory, reusable skills, and documents you add.
- **Project:** setup, snapshots, models, and connections to GitHub, Jira, Confluence, Grafana Cloud and Google Cloud.

Some of these are off at first. [Reviews, memory and other extras](#reviews-memory-and-other-extras) shows how to
turn them on.

## Why you can check its work

- **Every result points to its source.** You can open the file and lines behind it.
- **It says what it does not know.** Files it could not read and links it could not follow are listed, not hidden.
- **Results belong to a snapshot.** A snapshot records your code at one moment, so you always know which version a
  result describes.
- **Nothing in your project changes without your approval.** Reading a repository never runs its code.

## Get started

You need Python 3.11 or 3.14, [uv](https://docs.astral.sh/uv/) 0.12.3, Node.js 22.18 or later, and Docker.

**1. Create your settings file**

```sh
cp .env.example .env
```

Open `.env`. Choose a value for `POSTGRES_PASSWORD`, then put the same password in `BUILDLENS_DATABASE_URL`.

**2. Start the database and the server**

```sh
docker compose up -d db
cd backend
uv sync --frozen --extra dev --no-editable
uv run --no-sync alembic upgrade head
PYTHONPATH=src uv run --no-sync uvicorn buildlens.api.main:app --host 127.0.0.1 --port 8000
```

**3. Start the interface, in a second terminal**

```sh
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

**4. Add your project**

Open `http://127.0.0.1:5173` and add a repository folder. Then open **Tools**, **Setup** and follow the next step it
shows until everything is ready. Now start a **New task**.

To do all the setup from a terminal instead, run this from `backend`. It shows the plan and asks before it starts:

```sh
uv run --no-sync buildlens onboard /path/to/repository
```

## Optional features

Find the cause, Check impact, search and the code pages work without a model. Turn on the rest when you want it. All
settings go in `.env`, and the server reads them when it starts.

`uv sync` installs exactly the extras you name, so list every one you use in a single command.

### Answers from a model

```sh
uv sync --frozen --extra dev --extra generation --no-editable
```

```ini
BUILDLENS_ASK_ENABLED=true
BUILDLENS_GEMINI_API_KEY=your-key
```

Each question is sent to Google with the pieces of code found for it, and Google may charge you. To use OpenAI, set
`BUILDLENS_GENERATION_PROVIDER=openai` and `BUILDLENS_OPENAI_API_KEY`. Find the cause, Plan and Build have their own
switches for using a model.

### Search by meaning

Search finds exact text and words from the start. To find code by what it means, install a model that runs on your
computer:

```sh
uv sync --frozen --extra dev --extra embeddings --no-editable
uv run --no-sync buildlens embeddings download-model
```

Then prepare embeddings in **Setup**.

### Reviews, memory and other extras

Add an operator token of at least 32 random characters, and the switch for each part you want:

```ini
BUILDLENS_BUILD_OPERATOR_TOKEN=your-long-random-token

# Review
BUILDLENS_REVIEWS_ENABLED=true
# Claims, memory, documents and screens
BUILDLENS_KNOWLEDGE_ENABLED=true
# Activity and evaluations
BUILDLENS_OBSERVABILITY_ENABLED=true
# Skills
BUILDLENS_SKILLS_ENABLED=true
# GitHub and other services
BUILDLENS_EXTERNAL_CONNECTIONS_ENABLED=true
```

These pages work only in a browser you have paired with the project. Restart the server, then choose **Not paired** at
the top of the page. It shows a command to run and a box for the code that command prints.

### Building changes

Build runs in an isolated virtual machine and needs a Mac with Apple Silicon, a model and a paired browser. See the
[Build setup guide](docs/MILESTONE_B_IMPLEMENTATION.md).

Every setting is listed in [Configuration](docs/CONFIGURATION.md).

## Languages

Python, TypeScript and JavaScript are analysed in depth. For C, C++, C#, Go, Java, PHP, Ruby, Rust, SQL and Shell,
BuildLens reads the declarations but does not follow calls or imports between files.

## Current limits

- BuildLens is for one person on one computer. It has no accounts, teams or hosted version.
- The quality of model answers has not been measured yet. Check the cited code before you rely on one.
- Impact and flow results come from reading the code, not from running it.

## Updating

Stop the server and run these from `backend`. The upgrade backs up your database first, which needs the PostgreSQL
command-line tools (`pg_dump`):

```sh
uv sync --frozen --extra dev --no-editable
uv run --no-sync buildlens db upgrade
```

Run `npm ci` in `frontend` too. [Upgrading](docs/UPGRADING.md) covers older installations.

## Learn more

- [The interface](docs/INTERFACE.md): how a message is handled and what is saved
- [Security](docs/SECURITY_MODEL.md): what is protected, and what is not
- [Architecture](docs/ARCHITECTURE.md): how the parts fit together
- [HTTP API](docs/API.md): use BuildLens from your own scripts
- [Development](docs/DEVELOPMENT.md): how to run the checks
- [Current state](CURRENT_STATE.md): what is finished, and what is still open
