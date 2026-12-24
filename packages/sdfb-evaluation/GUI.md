# The Synthetic Platform GUI

[README](README.md) · [CLI](docs/CLI.md) · [Dataflow](docs/DATAFLOW.md) ·
[Composer](docs/COMPOSER.md) · [Results](docs/RESULTS.md) · **GUI**

**The Synthetic Platform is a self-hosted web app that reads the evaluation tables and writes nothing.** It lives in the source repository's `gui/` folder ([on GitHub](https://github.com/albertols/synthetic-llm-dataflow-bigquery/tree/master/gui); in a checkout, [`gui/README.md`](../../gui/README.md)). [ADR 0042](../../docs/adr/0042-self-hosted-platform-gui.md) allows it and keeps managed dashboard services out.

It is TypeScript and the pipeline does not depend on it, so it is not part of the Dataflow Solution Guides copy.

![The browser sends the name of a query to a local backend, which reads BigQuery or a seeded mock](../../docs/assets/diagrams/gui-read-path.svg)

- **Local-first.** The backend binds `127.0.0.1` by default. It refuses requests addressed to another host or sent from another site.
- **Read-only.** The browser names a query and passes parameters. The backend runs only registered queries, and refuses a statement that is not one `SELECT` or `WITH`.
- **Bytes-capped.** The backend dry-runs each query and refuses it above `MAX_BYTES_BILLED` (10 GiB by default). The UI shows each estimate.
- **No GCP needed to try it.** `DATA_SOURCE=mock`, the default, serves invented evaluations of a thelook-shaped model.

## What it shows for evaluations

The **EVALUATION** tab (`/evaluation`) has three views:

| View | Shows |
| :-- | :-- |
| the list | each evaluation, from the view `evaluation_latest` |
| one run | scorecards per family, and drill-downs for columns, pairs, privacy, detection and relations |
| compare | two runs. It names runs with another catalogue, evaluator or encoding plan instead of judging them |

- An evaluation whose last event is `RUNNING` and more than 24 hours old reads **Stale**.
- When a launch adjusted a primary key ([ADR 0038](../../docs/adr/0038-measured-conflicts-adjust-the-model.md)), the GUI shows the generator's own verdict next to the evaluator's status.

The other tabs explain the pipeline (INTRO), the embedding space and free-text pools (RAG) and the generation knobs (CONFIG). A screenshot of the run view in mock mode: [`evaluation-run-1440.png`](../../gui/docs/assets/evaluation-run-1440.png).

## Run it

You need Node 22.12 or later and npm 10 or later. In mock mode, with no GCP account:

```bash
cd gui
npm ci
npm run build   # the web app → apps/web/dist
npm start       # the backend: mock data, serves the web app
```

Open <http://127.0.0.1:8787>. Against BigQuery, the backend uses your Application Default Credentials:

```bash
gcloud auth application-default login
cd gui
npm ci && npm run build
DATA_SOURCE=bigquery GCP_PROJECT=<PROJECT> npm start
```

The datasets default to `synthetic_data_quality` and `synthetic_rag` (`QUALITY_DATASET`, `RAG_DATASET`), and the location to `europe-west3` (`BQ_LOCATION`). [`gui/README.md`](../../gui/README.md) has the other variables, and [`docs/DESIGN.md` §12](../../docs/DESIGN.md#12-platform-gui) the architecture.
