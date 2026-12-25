# Synthetic Platform

A web app that runs on your machine and explains this project's data. It shows evaluations, validation runs, source statistics, the RAG embedding space, fine-tuned adapters and the generation knobs.

![The browser sends a query name to a local backend, which reads BigQuery or serves mock data; the Dataflow job only loads the tables](../docs/assets/diagrams/gui-read-path.svg)

- **It only reads.** The browser names a query. A small Fastify server, the backend for frontend (BFF), runs it and writes nothing.
- **It needs no Google Cloud by default.** The mock data has the same types as the BigQuery tables.
- **The pipeline does not depend on it.** It does not ship to the Dataflow Solution Guides.

[ADR 0042](../docs/adr/0042-self-hosted-platform-gui.md) is the rule that allows it, and [DESIGN §12](../docs/DESIGN.md#12-platform-gui) is the summary.

![The EVALUATION run view of eval-0039 in mock mode: the tables in scope, the headline numbers, the model summary card and the family scorecards](docs/assets/evaluation-run-1440.png)

_One evaluation: its tables, what failed, and the family of each failure. Mock mode, 1440 px. [How the screenshots were made](docs/assets/README.md)._

## Quickstart: mock mode

You need Node 22.12 or later and npm 10 or later. You need no Google Cloud account.

```bash
cd gui
npm ci
npm run build   # the web app, into apps/web/dist
npm start       # the BFF: mock data, and the web app
```

Open <http://127.0.0.1:8787>. Ctrl-C stops the server. Without the build, the API answers and each page returns 503.

The mock holds 60 invented evaluations. [Data contracts](docs/DATA_CONTRACTS.md#the-mock-world-packagesmock) describes them.

## Quickstart: live mode (BigQuery)

```bash
gcloud auth application-default login   # credentials that only the BFF uses
cd gui
npm ci && npm run build
DATA_SOURCE=bigquery GCP_PROJECT=my-project npm start
```

![Both modes pass the same request guards; only bigquery mode reads BigQuery, after a cache lookup and a dry run that refuses a query above the bytes cap](../docs/assets/diagrams/gui-request-path.svg)

- **Each query has a bytes cap,** 10 GiB by default. The BFF refuses a query above it with HTTP 422, and BigQuery enforces the same cap. Set `MAX_BYTES_BILLED=1073741824` for 1 GiB.
- **The page shows the price.** The estimate of the dry run is next to the data it cost.
- **Only named `SELECT`s run.** They are in [`registry.ts`](apps/server/src/queries/registry.ts), and client values are query parameters.
- **Your credentials may allow more than reading.** Read-only then rests on those named queries ([ADR 0042](../docs/adr/0042-self-hosted-platform-gui.md) D2).
- **The server listens on `127.0.0.1`.** It refuses requests from other sites. With another `HOST` in live mode, it logs a warning at startup.
- **Rows stay in memory** and are gone when the process ends.

[BFF safety](docs/ARCHITECTURE.md#bff-safety) has each guard and its limits.

## Quickstart: the local run history (a BigQuery emulator)

On a Mac with the [local stack](../docs/LOCAL_STACK.md), an emulator keeps the runs of the local loop. The GUI reads it like a project. From the repository root:

```bash
scripts/local/stack.sh up          # the emulators and the run history
scripts/local/stack.sh gui         # builds the web app, starts the BFF on :8787
scripts/local/stack.sh gui --dev   # the same with hot reload, on :5173
```

The script sets `DATA_SOURCE=bigquery`, `GCP_PROJECT=sdfb-local` and `BQ_EMULATOR_HOST=http://127.0.0.1:9051`. The queries, the dry run and the row checks are those of live mode. Two things differ:

- **It sends no credentials.** So the address must be loopback `http://host:port`, or startup stops.
- **Parameters go into the SQL as typed literals,** because this emulator does not support typed query parameters. The code is `inlineParams` in [`bigquery.ts`](apps/server/src/providers/bigquery.ts).

To compare your runs, filter the list by generator version, configuration digest or engine. Then select 2 to 12 of them.

## The five tabs

**INTRO** (`/`) is a tour of the pipeline in nine steps, with the package map, the relationship shapes and a glossary.

![INTRO: the hero and the nine-step pipeline tour, from source table to registry](docs/assets/intro-1440.png)

**EVALUATION** (`/evaluation`) has three views:

- The list. Runs that differ only in their seed are one sweep, shown as a mean and a spread.
- One run: scorecards, columns, pairs, privacy, detection, relations and parameters.
- A comparison. It does not judge runs that used another catalogue, evaluator or encoding plan.

Three readings need an explanation: a [stale run](docs/UX.md#status-levels-data-source) ([how to close it](../docs/RUN_PLAYBOOK.md#a-running-row-that-never-closes)), a [key that the launch adjusted](docs/UX.md#adjusted-keys-adr-0038) and a [launch of 100+ unrelated tables](docs/UX.md#isolated-tables-whole-model-launches).

![EVALUATION compare: three runs side by side, with the notice that they are not directly comparable and why](docs/assets/evaluation-compare-1440.png)

**RAG** (`/rag`) shows the embedding space of 384 dimensions in 3-D or 2-D, the row-to-sentence step, the index, the seed strategies and the value pools. The browser computes them with exact ports of the pipeline's code.

![RAG: the vector space coloured by cluster, a query embedded in the browser and its eight nearest rows](docs/assets/rag-explorer-1440.png)

**FINE-TUNING** (`/fine-tuning`) shows what a job of an engine that fine-tunes recorded ([ADR 0056](../docs/adr/0056-model-side-telemetry.md)). Each engine has a sub-section:

- The adapters. Each one that the engine trained or reused, with what ended its fit.
- One adapter: its loss curve with the steps not run, its shape, its base model, and each job that trained or served it.
- A comparison of 2 to 12 adapters, with the settings that differ between their launches.
- One job: requests, tokens and refused records per table, then the server's latency, KV cache and GPU per worker.

Both tables are optional. When one is missing, the section is empty and names it.

![FINE-TUNING: one adapter whose fit the time cap ended, with the notice, the loss curve and the steps not run, the fit's facts, the adapter's shape and the base model's card](docs/assets/finetuning-adapter-1440.png)

**CONFIG** (`/config`) shows each knob with its value from the code, a scenario calculator, the source statistics and the guardrails.

![CONFIG: the Pipeline amp, a console of text-labelled knobs grouped by channel, with the meter bridge on top](docs/assets/config-amp-1440.png)

![CONFIG scenario: 90M rows from a 1M-row source and a 10k sample, the numbers it implies and the fidelity maths behind them](docs/assets/config-scenario-1440.png)

Each view also works at 390 px. `/kit` shows the design system in both themes.

<img src="docs/assets/evaluation-run-390.png" alt="The EVALUATION run view at 390 px: the same header, tables, headline numbers and model summary card stacked for a phone" width="320">

## Developer loop

```bash
npm run dev     # BFF and Vite on http://127.0.0.1:5173, with reload
npm run check   # types, lint, unit tests, build, size budgets, contracts
npm run e2e     # Playwright and axe on the built app, 1440 px and 390 px
```

After a change to the Python side, [regenerate the types](docs/DATA_CONTRACTS.md#how-drift-is-caught). `npm run e2e` drives your installed Google Chrome; CI uses Chromium.

## Future Cloud Run deployment

This project does not deploy the GUI. [`Dockerfile`](Dockerfile) builds a private image of the BFF and the web app. From the repository root:

```bash
docker build -f gui/Dockerfile -t synthetic-platform gui
docker run --rm -p 127.0.0.1:8787:8787 synthetic-platform   # mock data
```

In the container the BFF listens on `0.0.0.0`, so publish the port on `127.0.0.1` only. Cloud Run needs three things first:

- **Identity-Aware Proxy in front** ([IAP for Cloud Run](https://docs.cloud.google.com/iap/docs/enabling-cloud-run)). Never allow unauthenticated access.
- **A service account with only BigQuery Data Viewer and Job User,** so that IAM also enforces read-only.
- **A change to the Host guard.** It accepts only `host:port` names and `http://` origins. A Cloud Run `Host` header has no port, so today each request gets a 403. `ALLOWED_HOSTS` cannot fix that.

## Where to go next

| Page                                     | What it holds                                                                        |
| :--------------------------------------- | :----------------------------------------------------------------------------------- |
| [Architecture](docs/ARCHITECTURE.md)     | environment variables, commands, routes, shared components, size budgets, BFF guards |
| [Data contracts](docs/DATA_CONTRACTS.md) | what generates each type, how to add a metric, the mock data                         |
| [UX rules](docs/UX.md)                   | layout, charts, status words, accessibility                                          |
| [Branding](BRANDING.md)                  | name, palette with measured contrast, how to add your own brand                      |
| [Attribution](ATTRIBUTION.md)            | third-party marks, figures and fonts                                                 |
