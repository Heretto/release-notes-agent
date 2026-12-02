# release-notes-agent — agent notes

Built on [hop-core](https://github.com/Heretto/hop-core), pinned at **v0.1.20**.

Automated DITA release-notes generation from Jira tickets: FastAPI backend, Angular 22
frontend, Celery workers, Postgres, Redis.

**Node ^22.22.3 || ^24.15.0 || >=26 is required** — Angular 22's engine constraint. A plain
major-version check is not enough: Node 22.22.1 satisfies "Node 22" and still fails the build.

## Before changing anything

Run `hop-doctor` (installed with hop-core, via `backend/venv/bin/hop-doctor`). It audits this
project's hop-core integration and exits non-zero on real problems.

## hop-core references — a different repository, not loaded here

- Integration rules, failure modes, upgrade steps: hop-core [`AGENTS.md`](https://github.com/Heretto/hop-core/blob/main/AGENTS.md)
- Design system, components, tokens, app skeleton: hop-core [`DESIGN-SYSTEM.md`](https://github.com/Heretto/hop-core/blob/main/DESIGN-SYSTEM.md)

Read those instead of inferring from this project's code. Do not copy them here.

## What is specific to this project

**The job is a collaborative release, not a one-shot file.** A run snapshots the Jira issues,
evaluates them, consolidates and organizes release note items, writes one DITA fragment per
item, and assembles topics; a person then finishes the notes in the workspace
(`/jobs/:id/workspace`) with the writer agent in chat. `docs/COLLABORATIVE_WORKFLOW.md` is the
map: pipeline stages, rerun semantics (unchanged issues keep their notes; changes go to each
note's history), the fragment shape (a note stores **content**, and assembly wraps it), and the chat tools. Backend entry points: `app/services/release_notes_pipeline.py`
(stages), `workspace_service.py` (assembly, history, publishing, response shapes),
`workspace_chat.py` (agent tools), `topic_assembler.py` (fragment validation and chunking).
`tests/integration/test_pipeline_with_fakes.py` runs the whole pipeline against the local
Postgres with fake Jira and fake agents; keep it green when touching the stages.
`tests/unit/services/test_reference_output.py` holds assembly to a real house style's
published topics (`tests/fixtures/output_guidance_ex1`); its opt-in partner
`tests/integration/test_reference_output_live.py` (`RUN_LIVE_EVAL=1`, `ANTHROPIC_API_KEY`)
runs the whole pipeline on a real model with that style's Output guidance and checks the
rules the guidance states. Run it after changing a prompt.

**One output guidance, read by every stage that shapes the output; tone is the agent's.**
`instruction_sets.layout.guidance` (the "Output guidance" box in the editor's Output section)
describes grouping, group headings, order and note format. Organize
reads it for group names and order (with each note's `fix_versions`, so a heading can carry
a version); the writer and the workspace chat read it through
`pipeline_prompts.house_style()`; the template agent turns it into the topic structure. Each is told which part is its job. It replaced two fields that reached
different agents — `organization_guidance` (organize and the writer) and
`layout.agent.guidance` (the template agent only) — so a whole description written in
either was mostly ignored; migration `move_org_guidance_to_layout` folded them together.
**Tone and voice are not in it**: they belong to the writer agent's own configuration
(description, context files, feedback memory), which hop-core puts in its system prompt —
so two products with different voices need two writer agents. The writer's block scopes
itself on the way in: it is told to follow every rule about **this note** and to
ignore rules about the topic around it. That is not politeness — a writer told to emit
`<title>`, `<shortdesc>` or `<ul>` wrappers returns a fragment that fails DTD validation and
the note silently falls back to its plain summary. Topic-level structure is `topic_assembler.build_topic_xml`. A note stores
**content**; the topic around it comes from a template the **template agent** writes from
the output guidance ("Describe it"). **That is the only layout mode.** "Choose a pattern"
(`layout.structured`: a `<section>` or bold paragraph per group, notes loose or in a
`<ul>`/`<ol>`) and "Write a DITA template" (`layout.template.dita`) were removed from the
editor as too rigid. Their stored settings still round-trip — the schema accepts them, the
editor sends back whatever it loaded — so reverting that change loses nothing, but
`schemas.TopicLayout` always reports `mode = "agent"` and `Layout.of` ignores them, so a
set saved in a removed mode cannot keep a shape nobody can see or change. The template
engine the agent writes for is unchanged: `outputclass="rn-group"` marks what repeats per
group and `rn-notes` where notes go; the notes host's tag decides whether a note is an
`<li>` or a `<div>`, and both markers are stripped from the output; an element inside the
group block with `rn-for-group="…"` is kept only for groups whose name *contains* that
text — containment, because organize puts the version in the name — which is how one
product gets an introduction the others do not; and `rn-unwrap` in an element's
outputclass emits its children in its place, so the `rn-group` element can exist only in
the template and each group's heading and list sit directly in `<body>`. The template is
settled **once per run** — `_settle_topic_structure` writes it to `jobs.topic_template` and
every later assembly of that release reuses it. That is deliberate: assembly also runs
inside request handlers (a topic-split change, a note edit), and nothing there may call a
model. A release assembled before its first run, with empty output guidance, or whose agent
failed, falls back to `Layout`'s default shape (a titled `<section>` per group) rather than
producing no topic. The Output guidance box is a code box (monospace, no wrapping, Tab
indents) and the editor trims only blank lines around it, so a pasted DITA example keeps its
indentation all the way to the prompts.
**A whole note can be conditional, and the condition lives in its content.** The writer
never sees the `<li>` around a note, so it marks an internal-only note by wrapping all of
it in one `<div>` that carries only DITA conditional attributes (`audience`, `platform`,
`product`, `props`, `otherprops`, `deliveryTarget`). `normalize_fragment` keeps that one
wrapper — every other wrapping `<div>` is still dropped — and `note_element` moves its
attributes onto the note's own element, so filtering removes the whole `<li>`. It is stored
in `dita_content` rather than a column so every editor (workspace, chat, regeneration)
round-trips it without knowing about it.
**A release with nothing to report gets an entry only while that is true.** After organize,
`_report_quiet_releases` finds fix versions whose in-query issues were all judged not
relevant and, if the output guidance asks for it, creates a `kind = 'nothing_to_report'`
item for each (`fix_version` says which), which the writer then writes from the guidance.
It has no issues of its own — linking the irrelevant ones would stop a changed issue from
being re-evaluated. A rerun that finds a note for that version deletes the entry if nobody
touched it and flags it otherwise.
What a note *is* follows from what collects it and is not a free choice: a `<ul>`/`<ol>`
may only contain `<li>`, and an `<li>` may only live in a list. The template's notes host
decides it, and `note_element_for()` derives the
element at assembly time rather than trusting the stored one — so a hand-edited row cannot
put a `<div>` inside a `<ul>` and fail every topic's DTD check. Whatever that element is, assembly
stamps it with the note's `fragment_id` and `outputclass="release-note"` — the workspace
preview maps rendered DITA back to a note through exactly that pair, so every layout
must keep doing it.

**A person can overrule the analysis agent, in either direction, and it sticks.**
`job_jira_issues.relevance_decision` (`include`/`exclude`, with `decided_by_id`/`decided_at`;
migration `add_issue_relevance_decision`) records it, and `app/services/issue_decisions.py`
is the one implementation — the workspace buttons (`POST /jobs/{id}/issues/include`,
`POST /jobs/{id}/issues/{issue_id}/exclude`) and the chat tools (`include_issues`,
`exclude_issue`) all call it, so asking the agent is the same decision as pressing the
button. It is stored rather than applied once because a change to the issue in Jira sends it
back through evaluation, and the agent would only decide the same way again. **Include**
(the "Not in the release notes" list under the notes) needs a model to write the note, so it
resets the issue to `pending` and a run is queued — by the route, or, for chat, by the chat
route after the reply (`ChatSendResponse.run_started`). `_evaluate` tells the agent
(`"included_by_person": true`) and enforces it anyway, drafting a candidate from the issue
(`_note_from_issue`) if the agent writes none. **Exclude** (the Details pane's Jira tab)
needs no model and happens at once: the issue is unlinked, a note left with no issue is
**rejected, not deleted** (recoverable by changing its status), a note with other issues is
flagged, and topics are reassembled. A run never shows an excluded issue to the agent.

**Chat feedback can become the writer agent's standing memory.** The workspace chat has a
`remember` tool that appends to `agents.feedback_memory` — hop-core's own field, written in
the same `### heading` shape its `POST /agents/{id}/memory` route uses — and hop-core feeds
that field into the agent's system prompt on every run ("Feedback you have received"), so a
rule recorded in chat reaches the next release with nothing else wired up. It is the
**agent's** memory, so it also applies to every other instruction set using that writer.
The judgement is prompt-side (`workspace_chat`, "Feedback and memory") and deliberately
biased against recording: explicit standing language ("always", "never", "from now on") is
recorded and reported in one sentence; a preference whose reach is unclear is acted on and
then *asked* about once; a one-off correction is acted on with memory never mentioned. The
asymmetry is the reason — a rule taken from a passing remark is wrong on every later release
and nobody watches it happen, while a missed rule costs one sentence next time.

**Instruction sets name agents by role** (`writer_agent_id`, `analysis_agent_id`), not an
ordered chain; the `instruction_set_agents` table is gone (migration
`add_collaborative_workflow` moved the first chain agent into the writer slot).

**The instruction-set editor is a page, not a dialog** (`/instructions/new`,
`/instructions/:id`). It outgrew a modal once it carried the query and its variables, the
agents, two kinds of guidance and the topic layout. The page owns persistence — the list
used to save after the dialog closed, which cannot work for a route someone may open
directly — and a duplicate travels in navigation state rather than by id, because a copy
does not have one yet. The form is built empty and rebuilt when the set arrives, so any
rule that keeps controls in step belongs in `wireFormRules()`: a subscription made in
`ngOnInit` would attach to the form the load then replaces.

**A job is a "Release" in the UI, a `job` in the API.** The nav item, headings and copy all
say Releases, and the routes are `/releases`, `/releases/:id`, `/releases/:id/workspace` (the
old `/jobs/...` paths redirect). The REST API, the `Job` model and the service/table names are
deliberately unchanged — renaming them would be a breaking API change for no user-visible gain.

**A note's `notes` field is free text, and is never published.** It holds a person's own
context, open questions and links; URLs in it are linked on render. It replaced a structured
`release_note_item_references` table (migration `add_item_notes_drop_references` folded each
item's links into its notes, one per line, then dropped the table). Editing it records a
`notes_edited` history entry but deliberately does **not** reassemble topics — notes never
reach the assembled DITA.

**Migrations run themselves, from a one-shot `migrate` service.** `docker compose up` starts
`backend` (and in dev `celery-worker`) only after `migrate` exits 0, so a deploy never needs a
manual `alembic upgrade head` and never serves traffic against a schema the code does not
match. The work is in `backend/scripts/startup_migrate.py` rather than an entrypoint because
those services share one image, and two containers running DDL at once half-applies a
migration. It handles three cases, mirroring `install.sh`: an empty database gets
`create_all()` + `stamp head` (this project's baseline schema is **not** built by Alembic —
the migrations are incremental patches on top, so replaying them over current-shape tables
fails); a stamped database gets `upgrade head`; a database with tables but no
`alembic_version` is **refused**, because neither stamping nor upgrading is safe to guess;
and an `alembic_version` holding several revisions when the graph has one head is
**refused** too — that table is corrupted, and Alembic's own message for it ("requested
revision X overlaps with other requested revisions Y") names neither the stale row nor the
fix. `dev.sh` runs the same script before starting uvicorn, so a host run migrates itself
as well. Running Alembic by hand (`backend/venv/bin/alembic upgrade head`) still works and
is the right tool for a repair, but is no longer a step anyone has to remember.

**`create_all()` runs on every backend start**, not just the first one — it is in hop-core's
`create_hop_app` lifespan. It creates a missing *table* and never alters an existing one, so
it silently re-creates a table a migration dropped while the model still exists, and it does
nothing at all for a column a migration adds. That is why a migration that creates a new ORM
table needs an "already there?" guard (`add_item_review`, `add_instruction_set_agents`) and
why the backend must not start before the migration has run.

**Three environment files, not interchangeable.** `backend/.env` for host runs (uvicorn,
celery, alembic — it carries localhost `DATABASE_URL`/`REDIS_URL`); the repository-root
`.env` for `docker compose` variable substitution; `.env.production` for production compose.
Each has a committed `.example` alongside it. `ENCRYPTION_KEY` derives the Fernet cipher for
stored credentials and **cannot be rotated** — changing it orphans every encrypted row.

**Start the stack.** `./install.sh` for first-time setup, `./dev.sh` afterwards (starts
Postgres/Redis/Mailpit in Docker and runs both servers with live reload). `./reset.sh` wipes
local state.

**Credentials are entirely hop-core's.** `register_builtin_types("jira", "heretto",
"anthropic", "openai", "gemini")` in `app/models/database.py` is the whole registration: it
brings the field specs the generic UI renders forms from, the connection testers behind the
Test button, and the `AiProviderRegistry` generators `AgentRunner` needs. The API is
hop-core's generic `/credentials` router (`include_credentials_router` left at its default)
and the page is `HopCredentialsComponent`. Do not add a per-type route or dialog back: this
app used to carry ~3,400 lines of both, and the duplication is what let the AI dialog offer a
`custom` provider the backend's regex rejected. `core/services/credentials.service.ts` is a
thin adapter over `HopCredentialService` for the one picker that lives outside that page (an
instruction set's Jira connection); it holds no CRUD. Payload keys match hop-core's specs
(`api_key`/`model`, `server_url`/`email`/`api_token`, `server_url`/`username`/`token`), so
credentials stored by the old routes keep working.

### Worked out the hard way — do not "fix" these back

- **Health lives outside `api_prefix`**, at `/health` and `/health/db`, mounted directly on
  the app rather than through `create_hop_app(extra_routers=...)`. Everything under the
  prefix expects authentication, and a probe has no credentials to offer.
- **`backend/Dockerfile` installs `git`.** The hop-core pin is a `git+https://` URL, so pip
  shells out to git at image build time. `python:3.11-slim` does not ship it.
- **One Celery worker.** No distributed lock; a second replica would double-run jobs.
- **A Jira webhook is addressed to one configuration and signed with that configuration's
  own secret** (`POST /webhooks/jira/{config_id}`). `webhook_configs.secret_token` had been
  generated and returned since the feature shipped but never actually verified: the old
  shared `/webhooks/jira` checked one deployment-wide secret and then fanned the event out
  to **every** organization's active configurations, so one secret could start runs — and
  spend credentials — in an organization its holder had no account in. That endpoint still
  exists for single-organization deployments mid-migration and **refuses outright once a
  second organization has an active configuration**. The issue key in a webhook body is
  checked against Jira's key shape and injected as a quoted literal, like every other
  untrusted value that reaches JQL; it used to be interpolated raw.
- **An instruction set has two sources, and only one of its query fields is required.**
  `source_mode = 'jql'` means `jql_query` is the template; `source_mode = 'releases'` means
  the query is built per Jira fix version from `jira_project` and `extra_jql` and
  `jql_query` is unused (stored as `''`). The requirement moves with the mode — enforced by
  a model validator in `InstructionSetBase` and by swapping the Angular validators in
  `instruction-dialog.component.ts` — so do not put `min_length=1` back on `jql_query`.
  Release lists are read live from Jira (`GET /instructions/{id}/releases`), never stored:
  a cached list would offer a version that no longer exists. That endpoint is paginated
  (`start_at`/`max_results`, five then ten at a time) and goes to Jira's **`/project/{key}/version`**
  — singular, paginated. Its unpaginated `/versions` sibling accepts `expand=issuesstatus`
  but does not reliably return the counts, which is why every release once read "0 issues";
  `_fill_issue_counts` falls back to `/version/{id}/relatedIssueCounts` per version, which
  is only affordable because the list is a page.
- **Review is a separate axis from `status`, not a stage of it.** `status` (draft → review →
  approved) is where a note sits in the writer's flow; `reviewer_id`/`reviewed` are one
  person's answer to "have you read this?". A note can be approved with nobody having
  reviewed it, or reviewed while still a draft — do not collapse the two. Review access is
  "signed in and in this organization", enforced by the API on every call; `/releases/:id/review`
  is a plain route with no token, so the Share-for-review link is just that URL.
  `PATCH /jobs/{id}/items/{item}` skips the idle check when the only fields sent are
  `reviewer_id`/`reviewed`, and commenting and resolving a comment skip it too: none of
  them touch anything a run writes, and refusing them would break the review page every
  time the writer reruns. **Approving is not in that set** — it is a status change, and the
  pipeline writes `status` too, so it still needs an idle job.
  `approved_by_id`/`approved_at` travel with the status: set on the way into `approved`,
  cleared on the way out, since "approved by X" about a note that is now a draft is a lie.
  Notes approved before those columns existed show a plain "Approved" with no name.
  **Resolving is not deleting** —
  the comment stays readable, so what was asked for survives next to the change that
  answered it. "Ask the agent" in the Details pane hands a comment to the writer agent by
  sending it into the workspace chat (`chatPending` → the chat's `pendingMessage`), rather
  than calling the agent behind the scenes, so what was asked and what the agent did sit in
  one transcript the person can read and undo.
- **A rerun re-reads the instruction set, including its query.** Everything the pipeline
  needs — agents, guidance, the Jira credential, publish settings — it already loads live
  from `job.instruction_set`, so an edit to the set reaches the next run on its own. The
  one exception was `jobs.jql_query`, resolved once when the release was started;
  `_queue_run` now rebuilds it through `jql_variables.query_for_job`. That deliberately
  leaves the stored query alone in three cases: `uses_instruction_query` is false (the
  caller supplied its own query — the column exists exactly to protect it, and the
  migration backfilled it by comparing each job's query with its set's template rather
  than guessing a default), the set is gone, or the template now needs a variable the
  release has no value for. The last is where **Edit release** comes in — it is the only
  place a started release's variables, release choice, filename, topic split, cap and
  publish settings can be changed, and it is refused while a run is in progress.
- **JQL variables resolve on the server, never in the browser.** An instruction set's
  `jql_query` is a template whose `{name}` tokens a release fills in. The browser splits the
  template only to *display* it (`frontend/src/app/core/jql-variables.ts`); the query that
  runs is built by `backend/app/services/jql_variables.py`, which injects every value as one
  quoted JQL literal. That is what stops a value like `1.0" OR project = "SECRET` from
  rewriting the query and reading another project's issues — a plain string replace, which is
  what the design prototype does, does not. The start dialog and the test dialog both send
  values and let the server substitute; neither sends a built query.
- **Do not pass `temperature` to agents.** Several Anthropic models reject it with HTTP 400
  ("temperature is deprecated for this model"); the pipeline and the workspace chat leave it
  unset and take the provider default. `tests/unit/services/test_anthropic_temperature.py`
  covers the older adapter's fallback for the same reason.
- **The Heretto folder is chosen with hop-core's browser** (`openHerettoFolderBrowser`,
  v0.1.17). v0.1.16 could only pick a file, so this app carried its own folder picker for
  one release; it is gone. The browser returns a `HerettoFolder` but an instruction set
  stores only `heretto_folder_id`, and the folder's name is **looked up, never stored** — a
  path kept in our database is wrong the moment someone moves or renames the folder in
  Heretto, and wrong silently. Opening an instruction set resolves the id through
  `HopHerettoService.openFolder` — one request, because
  `instruction_sets.heretto_credential_id` records **which Heretto the folder is in**. A
  folder id is meaningless without it: an organization can have several connections, and the
  same id in another one is missing or a different folder. Publishing uses that connection
  too; it used to take "the organization's first Heretto credential that decrypts", which
  beyond one connection is a guess that can aim a folder id at the wrong system. Sets saved
  before the column existed have no connection and fall back to trying each in turn (display)
  and to the old guess (publishing) — re-picking the folder records it. The publish override
  carries its connection the same way. A folder Heretto no longer recognises shows its id and
  says so, rather than a name that is no longer true. Needs `include_heretto_router` (on by
  default).
  A folder chosen when publishing from the workspace applies to **that publish only** and is
  never stored: a one-off destination that quietly became the default is how notes end up
  somewhere nobody expects on the next run. The publish dialog **does the publishing itself**
  and shows the result in place, ending with a link to the folder everything landed in:
  `{server_url}/#map-editor;folder={folder_id}`, built by `HerettoService.folder_url` from
  the credential's own `server_url` — the same base the upload goes to, so no second setting
  is involved. The dialog also names the files: a
  filename **is** kept (unlike the folder) because it is what the topic is called, not a
  property of one publish, and the next run would write the old name back. Renaming clears
  `heretto_doc_id`, since the old document is no longer this topic's. **Publishing adopts a
  file of the same name rather than creating a second one** — `HerettoService.find_document`
  looks in the folder first, because Heretto will happily hold two files with one name and
  only one of them maintained. The overwrite warning in the dialog is advisory (it needs a
  connection id to browse with, which older instruction sets lack); the adoption is what
  actually protects the folder.
  Do not reach for `HerettoUploadResult.url`: that is the REST endpoint the
  upload used and answers a browser with API output or a 401. A per-document link was tried
  first (`/#/editor/{id}`, copied from hop-core's `editor_url`) and does not resolve in
  Heretto — hop-core's own file links are likely wrong for the same reason.
- **The DTD-set detail page needs a route of our own.** hop-ui's list navigates to
  `/admin/dtd-sets/:dtdSetId`; apps using `HOP_ROUTES` get it for free and this app does not,
  so without the entry beside `admin` in `app.routes.ts` clicking a set falls through to the
  `**` wildcard and lands on the dashboard — no error, just the wrong page. hop-core's
  AGENTS.md calls this out under "Route the detail page". Uploads also need the proxy's
  `client_max_body_size` at or above `DTD_UPLOAD_MAX_MB` (50 by default) or nginx answers 413
  before the app sees the request; both of this repo's nginx configs allow 100M.
- **An organization can bring its own DITA grammar, and this app validates against it.**
  `create_hop_app(include_dtd_sets_router=True)` mounts `/dtd-sets`; hop-ui's admin page
  already contains the DTD sets section and **probes that endpoint to decide whether to show
  itself**, so leaving the router off (its default) silently hides the feature rather than
  erroring. Uploads live in the database, so there is nothing to configure. Validation then
  has to *use* the set: every validator comes from `hop_core.dtd_sets.validator_for(db,
  organization_id, agent_id)`, which resolves the agent's choice, then the organization
  default, then the bundled OASIS grammar — a bare `DitaValidator()` ignores an uploaded set
  and silently validates against the wrong grammar. Request handlers resolve it per request
  (`jobs._validator_for`), because an admin can change the set between two saves.
- **DITA validates against the full technicalContent shells as of hop-core v0.1.16** —
  `hop_core/dita/grammar.py` maps `topic` to `dtd/technicalContent/dtd/topic.dtd` and gives
  xmllint a catalog and an entity-amplification profile. Until v0.1.14 a `<topic>` was
  validated against the *base* DTD, which declares none of the technical-content domains, so
  `<codeph>`, `<codeblock>`, `<uicontrol>` and `<filepath>` were rejected as invalid and
  `pipeline_prompts.FRAGMENT_FORMAT` told the writer to avoid them. They validate now.
  A fragment that still fails the DTD is retried once with the errors and then falls back to
  the plain summary, flagged for attention.
- **Jobs run in the API process via `BackgroundTasks` with their own session** (`JobOrchestrator()`
  without a `db`): a request-scoped session is closed before a background task runs on this
  FastAPI version's successor, so never hand one in from a route.
- **The alembic filter deliberately deviates from hop-core AGENTS.md §6.** The published
  recipe unions in bare `Table` objects found in the models namespace; here that would pull
  in hop-core's `user_organizations` association table (imported into
  `app/models/database.py`) and let autogenerate write migrations against a hop-core table.
  `backend/alembic/env.py` derives `OUR_TABLES` from mappers only. The reasoning is in a
  comment there — read it before changing the filter.
- **The `initial` bundle budget is deliberately 2 MB, not Angular's default 1 MB.** The real
  bundle is ~1.55 MB on v0.1.20 (~1.50 MB on v0.1.17, ~1.36 MB on v0.1.8 / Angular 22, ~1.14 MB on v0.1.4 / Angular 19),
  and nothing in this repo can shrink it: an eager `hopAuthInterceptor` import pins the whole
  flat `@heretto/hop-ui` bundle and its Angular Material tree into the initial chunk, and
  hop-ui has no secondary entry points to split it. At the default budget `ng build` — and so
  `docker compose build frontend`, since `ng build` defaults to the production configuration —
  failed outright, which blocked server deploys. The budget was raised rather than removed, so
  a genuine regression still trips it. Root cause is open upstream; drop the budget back when
  hop-ui ships entry points.
- **`frontend/Dockerfile` must stay on a Node that satisfies Angular 22** (`^22.22.3 ||
  ^24.15.0 || >=26`). It sat on `node:18-alpine` after the Angular 22 upgrade and every image
  build died with "The Angular CLI requires a minimum Node.js version of v22.22.3...". The
  `install.sh` check and `package.json` engines field do **not** cover the image build.
- **`npm audit` reports ~11 high findings in the frontend. Do NOT run `npm audit fix
  --force`** — it "fixes" them by installing `karma@4.0.0`, a two-major downgrade that breaks
  the test setup and resolves nothing real. Every package in the report is a
  `devDependency` (`karma*`, `jasmine*`, `@angular-devkit/build-angular`), so none of it
  reaches the shipped bundle. Both branches have one root, and it is tooling Angular 22 has
  already deprecated: `braces` → `chokidar` → **karma**, and `micromatch` →
  `http-proxy-middleware` → `webpack-dev-server` → **`@angular-devkit/build-angular`**. The
  real fix is the two optional Angular 22 migrations, deliberately deferred so the v0.1.8
  upgrade stayed reviewable — they delete the vulnerable subtrees rather than patching them:
  `ng update @angular/cli --name use-application-builder` (also clears the
  `@angular-devkit/build-angular:dev-server is deprecated` warning on every `dev.sh` run) and
  `ng update @angular/cli --name migrate-karma-to-vitest`.

## Upgrading hop-core

Pinned at **v0.1.20**. v0.1.16 removed `DitaValidator._XMLLINT_DTD_FILES` (the grammar moved
to `hop_core/dita/grammar.py`), so anything that subclassed it to redirect a DTD breaks at
import — check for that before upgrading again.

Resolve the current release (hop-core `AGENTS.md`, Step 0 — do not copy a version out of any
document, including this one), bump the Python requirement in `backend/requirements.txt` and
`backend/requirements-dev.txt` and the `@heretto/hop-ui` asset URL in `frontend/package.json`
**together**, regenerate the npm lock, **recreate `backend/venv`** (pip will not swap a git
URL in place on an existing install), rebuild, then re-run `hop-doctor`.
