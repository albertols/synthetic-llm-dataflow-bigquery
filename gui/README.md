# Synthetic Platform

A local-first web app that reads and explains this project's data: evaluations,
validation runs, source statistics, the RAG embedding space and the generation
knobs. A React single-page app talks to a small Fastify backend-for-frontend (the
BFF) on `127.0.0.1`. The BFF answers from a seeded mock (the default; no GCP
needed) or from the project's BigQuery tables through named, read-only,
bytes-capped queries. The pipeline never depends on it, and it is not part of the
Dataflow Solution Guides copy. The rule that allows it is
[ADR 0042](../docs/adr/0042-self-hosted-platform-gui.md); the system view is
[`docs/DESIGN.md` §12](../docs/DESIGN.md#12-platform-gui).

![The EVALUATION run view of eval-0039 in mock mode: the tables in scope, the headline numbers, the model summary card and the family scorecards](docs/assets/evaluation-run-1440.png)

_One evaluation at a glance: which tables were in scope, what failed, and which
family each failure belongs to. Mock mode, 1440 px; every screenshot's
provenance is in [`docs/assets/README.md`](docs/assets/README.md)._

- [Architecture](#architecture)
- [Quickstart: mock mode](#quickstart-mock-mode)
- [Quickstart: live mode (BigQuery)](#quickstart-live-mode-bigquery)
- [Environment variables](#environment-variables)
- [The five tabs](#the-five-tabs)
- [Brand packs](#brand-packs)
- [Developer loop](#developer-loop)
- [Future Cloud Run deployment](#future-cloud-run-deployment)
- [Documentation](#documentation)

## Architecture

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph py["🐍 Python side: the source of truth"]
    SCH[("📄 BigQuery schemas<br/>metric catalogue")]:::store
    EXP["⚙️ scripts/gui exporters<br/>knobs · goldens"]:::cpu
  end
  CON[("📄 packages/contracts<br/>generated zod + JSON")]:::store
  WEB["⚙️ browser<br/>React SPA · 5 tabs"]:::cpu
  BFF["🛡️ BFF on 127.0.0.1<br/>named queries only"]:::cpu
  MOCK["⚪ seeded mock<br/>in memory"]:::data
  BQ[("🗄️ synthetic_data_quality.*<br/>synthetic_rag.*")]:::store

  SCH -->|"contracts:sync"| CON
  EXP -->|"knobs.json<br/>golden/*.json"| CON
  CON -.->|"types"| WEB
  CON -.->|"types + zod"| BFF
  WEB <-->|"/api/* + parameters"| BFF
  BFF <-->|"DATA_SOURCE=mock"| MOCK
  BFF <-->|"DATA_SOURCE=bigquery<br/>dry run · bytes cap"| BQ
```

_Types flow one way, from Python to TypeScript, and CI fails when they drift.
The browser holds no SQL and no credentials: it names a route and passes
parameters. Both data sources answer the same routes with the same shapes._

Details: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (routes, budgets, BFF
guards, scoring parity) and [`docs/DATA_CONTRACTS.md`](docs/DATA_CONTRACTS.md)
(what generates which type, drift checks).

## Quickstart: mock mode

Requires Node ≥ 22.12 and npm ≥ 10 (`engines` in `package.json`). No GCP
account, no credentials.

```bash
cd gui
npm ci
npm run build   # the SPA → apps/web/dist
npm start       # the BFF: mock data, serves the SPA
```

Open <http://127.0.0.1:8787>. The server logs
`Synthetic Platform BFF on http://127.0.0.1:8787 — data source mock`, then
`data provider ready in … ms` once the mock dataset is built (pages load as soon
as the socket is open). Ctrl-C stops it. Without `npm run build`, the API still
answers but every page returns 503 "The web app is not built".

The mock is 40 invented evaluations of a thelook-shaped model
(`users ──< orders ──< order_items >── products`), computed by the same maths
the views use, plus two evaluations of one launch whose declared keys the
source disproved (ADR 0038, aliased table names), one whole-model launch of 120
tables (ADR 0045), and seventeen launches of single tables: seed sweeps,
engines side by side, an evaluator that scored model-written columns as
categorical, and the rules within a row (ADR 0051);
[`docs/DATA_CONTRACTS.md`](docs/DATA_CONTRACTS.md#the-mock-world-packagesmock)
describes its storyline and edge cases.

## Quickstart: live mode (BigQuery)

```bash
gcloud auth application-default login   # Application Default Credentials, used by the BFF only
cd gui
npm ci && npm run build
DATA_SOURCE=bigquery GCP_PROJECT=my-project npm start
```

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph mock["DATA_SOURCE=mock · the default"]
    R1["⚙️ /api route<br/>params checked by zod"]:::cpu --> M1["⚪ seeded dataset<br/>built at startup"]:::data
  end
  subgraph live["DATA_SOURCE=bigquery"]
    R2["⚙️ /api route<br/>params checked by zod"]:::cpu --> L2["⚪ LRU cache<br/>memory only"]:::data
    L2 -->|"miss"| D2["🛡️ dry run<br/>refuse above the cap"]:::cpu
    D2 --> J2[("🗄️ named SELECT<br/>maximumBytesBilled set")]:::store
    J2 -->|"rows"| L2
    L2 --> Z2["🛡️ rows checked by zod<br/>502 on mismatch"]:::cpu
  end
```

_One panel per `DATA_SOURCE` value. Mock mode needs no credentials and bills
nothing; live mode prices every query before it runs and refuses it above the
cap._

What live mode guarantees:

- **A bytes cap on every query.** The BFF dry-runs each query first, adds its
  estimate to the `x-bq-bytes-estimate` response header (the UI shows it next to
  the data it cost), and refuses the query with HTTP 422 when the estimate is
  above `MAX_BYTES_BILLED`. The job itself also runs with `maximumBytesBilled`
  set, so BigQuery enforces the cap too
  ([restrict the bytes billed per query](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)).
  The default is 10 GiB (`10 * 1024 ** 3` bytes in `apps/server/src/config.ts`);
  change it per run, e.g. 1 GiB:
  `MAX_BYTES_BILLED=1073741824 DATA_SOURCE=bigquery GCP_PROJECT=my-project npm start`.
  `/api/health` reports the active cap as `max_bytes_billed`.
- **Read-only named queries only.** The browser never sends SQL. The BFF runs
  only the queries registered in
  [`apps/server/src/queries/registry.ts`](apps/server/src/queries/registry.ts),
  binds client values as
  [query parameters](https://docs.cloud.google.com/bigquery/docs/parameterized-queries),
  and `assertReadOnly` rejects any statement that is not a single `SELECT` or
  `WITH`. The GUI writes nothing to BigQuery or GCS. Your ADC may hold more than
  BigQuery Data Viewer and Job User; read-only then rests on these named
  `SELECT`s (ADR 0042 D2).
- **Binds `127.0.0.1`.** `HOST` defaults to loopback, and a Host / Origin guard
  refuses requests addressed to any other name (a DNS-rebinding page) or sent
  from another site. A non-loopback `HOST` in live mode prints a warning banner
  at startup.
- **Never persists fetched rows.** Results live in an in-memory LRU
  (`CACHE_MAX_ENTRIES`, `CACHE_TTL_SECONDS`) and are gone when the process
  exits. The credentials never leave the BFF process.
- **Rows must match the contract.** Live rows are validated against the zod
  types generated from the Python schemas. A mismatch is a 502 naming the
  failing paths, never a silent pass; a vocabulary value newer than the
  contract passes as text with an `x-contract-warnings` header.

Without `GCP_PROJECT`, startup stops with
`GCP_PROJECT: GCP_PROJECT is required when DATA_SOURCE=bigquery`.

## Quickstart: the local run history (a BigQuery emulator)

On a Mac with the local stack
([`docs/LOCAL_STACK.md`](../docs/LOCAL_STACK.md) §8), every run of the inner
loop is kept with the generation it scored, in a BigQuery emulator that is
never reset. The GUI reads it like a project:

```bash
scripts/local/stack.sh up     # from the repository root: the emulators, the run history
scripts/local/stack.sh gui    # npm ci if needed, builds the SPA, starts the BFF on :8787
scripts/local/stack.sh gui --dev   # the same with hot reload, on :5173
```

which is `DATA_SOURCE=bigquery GCP_PROJECT=sdfb-local
BQ_EMULATOR_HOST=http://127.0.0.1:9051 npm start`.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  L["⚙️ loop.py run<br/>sweep"]:::cpu --> G[("📄 ledger<br/>runs/local_history")]:::store
  G -- "publish" --> H[("🗄️ run history<br/>127.0.0.1:9051")]:::store
  H -- "named queries" --> B["⚙️ BFF<br/>BQ_EMULATOR_HOST"]:::cpu
  B --> S["⚙️ SPA<br/>list, run, compare"]:::cpu
```

What is the same as live mode: the named queries, the read-only assertion,
the dry run before each query, the contract validation of every answer. What
differs, and only when `BQ_EMULATOR_HOST` is set:

- **No credentials.** The client is built with a pass-through auth client and
  the emulator's endpoint. The address must be loopback `http://host:port`, or
  startup stops: an endpoint that is sent no credentials must never be one a
  real project's data could be behind.
- **Parameters are written into the SQL as typed literals.** This emulator
  does not implement typed query parameters (a NULL loses its type, an array
  is always of strings). Each value is rendered from its declared type
  (`CAST(NULL AS STRING)`, `ARRAY<INT64>[1, 2]`, a JSON-escaped string) by
  `inlineParams` in
  [`apps/server/src/providers/bigquery.ts`](apps/server/src/providers/bigquery.ts).
  Against BigQuery the query and its parameters are sent as before.

The evaluations listed are the loop's runs: filter by generator version (it
names the branch and commit), by configuration digest or by engine; open one
for its generation record; compare 2 to 12 for the configuration keys that
differ. A run view's "Params from `validation_runs`" and a verified reference
panel say the evaluation is tied to the launch that made the rows.

## Environment variables

Read and validated at startup by
[`apps/server/src/config.ts`](apps/server/src/config.ts); an invalid value stops
the server with one line per variable.

| Variable            | Default                        | What it does                                                                                                           |
| :------------------ | :----------------------------- | :--------------------------------------------------------------------------------------------------------------------- |
| `DATA_SOURCE`       | `mock`                         | `mock` or `bigquery`                                                                                                   |
| `GCP_PROJECT`       | —                              | required when `DATA_SOURCE=bigquery`: the project the queries run in (a GCP project id)                                |
| `BQ_LOCATION`       | `europe-west3`                 | the BigQuery location of the datasets                                                                                  |
| `BQ_EMULATOR_HOST`  | —                              | a BigQuery emulator on this machine instead of BigQuery (loopback `http://host:port` only; `DATA_SOURCE=bigquery`)     |
| `QUALITY_DATASET`   | `synthetic_data_quality`       | the evaluation and validation dataset                                                                                  |
| `RAG_DATASET`       | `synthetic_rag`                | the RAG, free-text pool and source-stats dataset                                                                       |
| `MAX_BYTES_BILLED`  | `10737418240` (10 GiB)         | the per-query cap: the dry-run check and the job's `maximumBytesBilled`                                                |
| `HOST`              | `127.0.0.1`                    | the interface the BFF binds                                                                                            |
| `PORT`              | `GUI_SERVER_PORT`, then `8787` | the port the BFF listens on                                                                                            |
| `GUI_SERVER_PORT`   | `8787`                         | the BFF port when `PORT` is unset; the Vite dev proxy targets it                                                       |
| `GUI_WEB_PORT`      | `5173`                         | the Vite dev server; the Host guard also accepts it, because the dev proxy forwards the browser's `Host`               |
| `ALLOWED_HOSTS`     | empty                          | extra `host:port` values the Host / Origin guard accepts, comma-separated (e.g. a container published on another port) |
| `STATIC_DIR`        | `apps/web/dist`                | the built SPA the BFF serves                                                                                           |
| `CACHE_MAX_ENTRIES` | `500`                          | entries in the query-result LRU (bigquery mode)                                                                        |
| `CACHE_TTL_SECONDS` | `300`                          | how long a cached result lives                                                                                         |
| `LOG_LEVEL`         | `info`                         | `fatal`, `error`, `warn`, `info`, `debug`, `trace` or `silent`                                                         |

Read by the tooling, not the server:

| Variable                             | Read by                              | What it does                                                                                                 |
| :----------------------------------- | :----------------------------------- | :----------------------------------------------------------------------------------------------------------- |
| `VITE_DEFAULT_BRAND`                 | the web build (`brandPacksPlugin`)   | the id of the default brand pack; wins over a pack's `"default": true`; an unknown id fails the build        |
| `GUI_E2E_PORT`                       | `playwright.config.ts`, Vite preview | the port of the BFF Playwright starts (default `4173`)                                                       |
| `GUI_E2E_SKIP_BUILD`                 | `playwright.config.ts`               | `1` serves the existing `apps/web/dist`; `0` always rebuilds; unset rebuilds only a stale build              |
| `GUI_SHOTS_DIR` / `GUI_SHOTS_SUFFIX` | the `screenshots of …` e2e tests     | set the directory to capture screenshots into; the suffix is appended by the smoke and CONFIG tests          |
| `GUI_BASE_REF`                       | `scripts/check-owned-paths.mjs`      | the base the ownership gate diffs against when `--base` is not given (default `feat/gui-synthetic-platform`) |
| `CI`                                 | `playwright.config.ts`               | bundled Chromium instead of the installed Chrome, one retry, two workers                                     |

When several worktrees share one machine, give each its own `GUI_E2E_PORT`,
`GUI_WEB_PORT` and `GUI_SERVER_PORT`
([table](docs/ARCHITECTURE.md#ports--each-worktree-sets-its-own)).

## The five tabs

**INTRO** (`/`) — the pipeline as a nine-step tour, "how it works" cards, the
package map, the relationship shapes and a glossary, each step linking to the
tab that explores it.

![INTRO: the hero and the nine-step pipeline tour, from source table to registry](docs/assets/intro-1440.png)

**EVALUATION** (`/evaluation`) — the list of evaluations, one run's scorecards
and drill-downs (columns, pairs, privacy, detection, relational), and a compare
view that flags runs measured with a different catalogue, evaluator or encoding
plan instead of judging them. Runs that differ only in their seed are one sweep:
one row of the list with each score's mean and seed-to-seed spread, and two
sweeps compare reading by reading against that spread (the local loop's rule,
golden-pinned). Compare also lays the latest evaluation (or sweep) of each
engine side by side per family. A column shows the evaluator's kind and, when
the launch recorded it, how the engine produced it, with a flag where the two
disagree and the model's pool for a column a model wrote (ADR 0051); the Pairs
tab lists the rules the source obeys within a row. An evaluation whose last registry event is
`RUNNING` and more than 24 hours old reads **Stale**, not Running: the launch
or the job most likely ended without recording a result, and the row stays
`RUNNING` in the registry until it is closed
([the rule](docs/UX.md#status-levels-data-source);
[closing it](../docs/RUN_PLAYBOOK.md#a-running-row-that-never-closes)). A PK
duplicate rate on a key the launch adjusted
([ADR 0038](../docs/adr/0038-measured-conflicts-adjust-the-model.md)) is shown
with the generator's verdict (faithful, under- or over-reproduced) next to the
evaluator's status, never as a bare FAIL
([how it reads](docs/UX.md#adjusted-keys-adr-0038)). A whole-model launch of
100+ unrelated tables reads as a bounded grid of tiles, with a model summary
card, per-table search and filters, and its key checks with no key declared
shown as Not applicable
([how it reads](docs/UX.md#isolated-tables-whole-model-launches)).

![EVALUATION compare: three runs side by side, with the notice that they are not directly comparable and why](docs/assets/evaluation-compare-1440.png)

**RAG** (`/rag`) — the 384-d embedding space in 3-D (2-D fallback), the
row-to-sentence and embedder lab, the exact FAISS index, the seed strategies
and the free-text pools, computed in the browser by exact ports of the
pipeline's code.

![RAG: the vector space coloured by cluster, a query embedded in the browser and its eight nearest rows](docs/assets/rag-explorer-1440.png)

**FINE-TUNING** (`/fine-tuning`) — what a job of an engine that fine-tunes
recorded ([ADR 0056](../docs/adr/0056-model-side-telemetry.md)), with one
sub-section per engine (`b5_nemo_safe_synthesizer` today). An engine's
inventory lists every adapter it trained or found in its store and the jobs
that used them, with filters by table, base model, generator version, outcome
and what ended the fit. An adapter's page reads its fit top-down: what ended
it, its loss curve (the steps a time cap left unrun are shaded), its shape,
the base model it sits on (from the compatibility registry, with the link to
the checkpoint's own card), and its lineage, every job that trained or served
it. Compare lays 2 to 12 adapters side by side, with the settings that differ
between the launches that trained them. A job's page shows what its model
server did: each table's requests, tokens and refused records, and the
server's own latency quantiles (time to first token, time between tokens,
queue), KV cache and GPU over time. Every number has an (i) that says how it
is computed and where it misleads. Both tables are optional in a deployment:
a project without one sees an empty section that says which table is missing.

![FINE-TUNING: one adapter whose fit the time cap ended, with the notice, the loss curve and the steps not run, the fit's facts, the adapter's shape and the base model's card](docs/assets/finetuning-adapter-1440.png)

**CONFIG** (`/config`) — the Pipeline amp (every knob with its value from the
code and a link to the line), the scenario calculator, the source-stats
explorer and the guardrails.

![CONFIG: the Pipeline amp, a console of text-labelled knobs grouped by channel, with the meter bridge on top](docs/assets/config-amp-1440.png)

![CONFIG scenario: 90M rows from a 1M-row source and a 10k sample, the numbers it implies and the fidelity maths behind them](docs/assets/config-scenario-1440.png)

Every view also works at 390 px, where tables scroll inside their own frame:

<img src="docs/assets/evaluation-run-390.png" alt="The EVALUATION run view at 390 px: the same header, tables, headline numbers and model summary card stacked for a phone" width="320">

`/kit` shows the design system (tokens, components, chart and 3-D frames) live,
in both themes.

## Brand packs

Brand and mode are two choices in the top bar's palette menu: the committed
**Beam · Dataflow** brand (the palette in [`BRANDING.md`](BRANDING.md)) or a
deployment's own, each in dark, light or the system's mode. The Apache Beam
logo and the Dataflow name sit in the top bar in every brand, as links to
their projects.

A deployment adds its brand as a pack: a folder
`apps/web/src/brands/local/<id>/` (git-ignored) holding `brand.json` (name,
logos, browser colour and token overrides per mode) and its logo files. The
build picks it up; `"default": true` in the pack, or
`VITE_DEFAULT_BRAND=<id> npm run build`, makes it the default, and a reader's
own choice still wins. `npm test` checks every pack on the machine against
WCAG 2.2 AA, so a local pack needs no table in this public repository. The
format, the default rules and the checks:
[`BRANDING.md` § Brands and modes](BRANDING.md#brands-and-modes).

## Developer loop

```bash
npm run dev     # BFF (tsx watch) + Vite on http://127.0.0.1:5173, /api proxied to the BFF
npm run check   # typecheck → lint (ESLint + Prettier) → unit tests → build → size budgets → contracts:check
npm run e2e     # Playwright + axe over the built app, desktop 1440 px and mobile 390 px, BFF in mock mode
```

`npm run e2e` locally drives the installed Google Chrome; CI uses Playwright's
bundled Chromium. It rebuilds the SPA only when the build is stale.

**Contracts.** `npm run contracts:sync` regenerates
`packages/contracts/generated/**` from the Python side;
`npm run contracts:check` regenerates into a temporary directory and fails on
any difference (CI runs it inside `npm run check`). Never edit `generated/**`
by hand.

**Exporters** (`scripts/gui/*`, Python). `export_knobs.py` writes
`knobs.json`, `relationships.json` and `dlq_rules.json`;
`export_golden_fixtures.py` writes `golden/*.json` (the scoring cases come from
`export_scoring_golden.py`, the compare pairs from `export_compare_golden.py`).
They run from the repository root in the root uv
workspace env, the one `uv sync --group dev` makes, which is what CI's
`exports` job uses. A worktree that must not share `.venv` points uv at its own
env, as this branch did:

```bash
UV_PROJECT_ENVIRONMENT=$PWD/.venv-gui uv run python scripts/gui/export_knobs.py            # --check in CI
UV_PROJECT_ENVIRONMENT=$PWD/.venv-gui uv run python scripts/gui/export_golden_fixtures.py  # --check in CI
cd gui && npm run contracts:sync
```

The evaluator (`packages/sdfb-evaluation`) is a separate uv project that the
root env does not install; `export_scoring_golden.py` and
`export_compare_golden.py` import its scoring and report modules from source
and need only numpy and PyYAML.

**Screenshots.** `GUI_SHOTS_DIR=/path/to/dir npx playwright test -g screenshots`
runs the screenshot tests in every spec, at both widths
([provenance](docs/assets/README.md)).

**Repository figures.** `npm run assets:sync` copies the repo figures the tabs
show into `apps/web/public/assets` (with `provenance.json`); `assets:check`
verifies them in CI.

**Ownership for parallel work.** Foundation code (shell, components, BFF,
packages, scripts, docs) and each tab's folder have one owner;
`npm run owned-paths -- feat/gui-<tab>` fails a tab branch that edits a path it
does not own. The map and its JSON block are in
[`docs/ARCHITECTURE.md` § Ownership map](docs/ARCHITECTURE.md#ownership-map).

## Future Cloud Run deployment

Not deployed. [`Dockerfile`](Dockerfile) builds a private image of the BFF and
the built SPA (multi-stage, `node:22-slim`, runs as `node`):

```bash
docker build -f gui/Dockerfile -t synthetic-platform gui
docker run --rm -p 127.0.0.1:8787:8787 synthetic-platform   # mock data; publish on loopback only
```

Inside the container the BFF binds `0.0.0.0` so the port can be published, so
publish it on `127.0.0.1` only. If it ever runs on Cloud Run:

- **Identity-Aware Proxy in front is required**
  ([IAP for Cloud Run](https://docs.cloud.google.com/iap/docs/enabling-cloud-run)).
  Never public: no `allUsers` invoker, no unauthenticated access.
- The service account holds only BigQuery Data Viewer and Job User, so IAM
  enforces read-only as well as the named queries.
- **The Host / Origin guard must learn HTTPS first.** It accepts only
  `host:port` names and `http://` origins. Cloud Run is reached as
  `https://<service>.run.app`, whose `Host` header carries no port, so today
  every request would get a 403. `ALLOWED_HOSTS` cannot express that host
  (its entries need a port).

The deployment modes are drawn in
[`docs/DESIGN.md` §12](../docs/DESIGN.md#12-platform-gui).

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — workspace, routes, shared
  components and their APIs, size budgets with measured sizes, the BFF guards,
  scoring parity, CSP notes, dependencies, the ownership map.
- [`docs/DATA_CONTRACTS.md`](docs/DATA_CONTRACTS.md) — which Python files
  generate which types, drift checks, the `metrics_info` identity, how to add a
  metric, the mock world.
- [`docs/UX.md`](docs/UX.md) — layout, InfoHint, chart, 3-D, motion and
  accessibility rules.
- [`BRANDING.md`](BRANDING.md) — name, mark, brands and modes, brand packs,
  palette with measured contrast.
- [`ATTRIBUTION.md`](ATTRIBUTION.md) — third-party marks, figures and fonts.
- [`docs/assets/README.md`](docs/assets/README.md) — how each screenshot was
  made.
