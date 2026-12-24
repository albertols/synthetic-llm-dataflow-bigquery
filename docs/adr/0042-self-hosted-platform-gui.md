# ADR 0042 — A self-hosted platform GUI may read this project's BigQuery tables; managed dashboard services stay out

**Status:** ACCEPTED (2026-09-27). **Amends:** [ADR 0001](0001-no-managed-gcp-services.md), which forbade any dashboard.
**Extended by:** [ADR 0047](0047-local-macos-inference-and-emulators.md) D13 (reads a local emulator).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0042-self-hosted-platform-gui.md). **Design:** [`DESIGN.md` section 12](../DESIGN.md#12-platform-gui)

## Context

Three places said no to anything visual: ADR 0001, constraint 3 of `CLAUDE.md`, and the non-goals of the roadmap. ADR 0001 keeps managed services out because many teams cannot provision them, by policy or by cost. A dashboard product is one more service to approve, license and give data access to. Pictures of the data were never the problem.

Meanwhile the project collected data that is hard to read as rows or as static images:

- the evaluation tables and views ([ADR 0041](0041-evaluation-standalone-package.md));
- the validation of each run, the dead-letter queue, the fan-out statistics and the source statistics;
- the RAG embedding space and the generation settings, which only committed figures and the code explained.

The project owner asked for a GUI that reads and explains this data. ADR 0001 asked that a later ADR replace its rule explicitly. The owner chose a narrower rule over an exception to the old one.

## Decision

| Allowed | Still forbidden |
| :-- | :-- |
| A self-hosted app in `gui/`, on a laptop or on Cloud Run behind IAP | Looker, Looker Studio (now Data Studio), any managed dashboard |
| Named, read-only `SELECT` queries with a bytes cap | SQL from the browser, any write from the GUI |
| The project's `synthetic_data_quality.*` and `synthetic_rag.*` tables | Dataplex scans |
| A mock mode with invented or public names | Fetched rows on disk or in git |

![How the GUI reads BigQuery](../assets/diagrams/gui-read-path.svg)

**D1 — A self-hosted GUI may read the project's tables.** It is a browser app and a small server, the backend for frontend (BFF). The BFF listens on `127.0.0.1` by default and uses the developer's [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/application-default-credentials). The same container can run on Cloud Run behind [Identity-Aware Proxy](https://docs.cloud.google.com/iap/docs/enabling-cloud-run). Cloud Run is optional, and the pipeline never needs the GUI.

**D2 — Read-only named queries with a cap.**

- The browser sends a query name and typed [parameters](https://docs.cloud.google.com/bigquery/docs/parameterized-queries). The BFF refuses an unknown name.
- The BFF does a dry run, then runs the query with a [maximum of bytes billed](https://docs.cloud.google.com/bigquery/docs/best-practices-costs) (10 GiB by default). The UI shows the estimate.
- On Cloud Run the service account has only [Data Viewer and Job User](https://docs.cloud.google.com/bigquery/docs/access-control), so IAM enforces read-only as well. On a laptop the developer's account may hold more, so read-only depends on the named queries.
- Credentials stay in the BFF ([RFC 10017, section 6.1](https://www.rfc-editor.org/rfc/rfc10017#section-6.1)). The browser holds no token.
- Rows stay in memory only, in a bounded LRU cache.

**D3 — Managed dashboards stay out.** The reason is still that of ADR 0001. Results still land only in BigQuery and GCS. The GUI reads them and is not a new place where results land. The GUI calls no LLM, so the rule against external LLM APIs holds.

**D4 — The GUI is not donated.** The manifest of [ADR 0040](0040-dsg-donation-golden-source-sync.md) must match nothing under `gui/` or `scripts/gui/`. If a later pattern would match, the path goes under `exclude`. `DESIGN.md` does ship, so its section 12 says that the GUI stays in this repository.

**D5 — Python is the source of truth.** The GUI's types come from the BigQuery schemas, the metric catalogue and the exported settings. CI fails when they differ. When documents and code disagree, the GUI shows what the code does. The mock mode serves seeded rows with invented or public names, so the GUI runs on a laptop without Google Cloud. The sensitive-content check covers `gui/` like any other path.

## Consequences

- Runs can be compared side by side without a new managed service.
- We maintain a second toolchain (Node 22, npm workspaces) with its CI workflow, its dependency updates and a size budget for the bundle.
- Queries cost money, up to the cap for each one.
- Trademarks need care. The Apache Beam name is never part of the product name. Google Cloud icons are credited in `gui/ATTRIBUTION.md`.
- Neither the pipeline nor the DSG copy may depend on `gui/`.
- **With a local emulator (2026-12-03),** the queries, the dry run and the read-only check stay the same. Only the parameters differ: the BFF writes them into the SQL as typed literals, because that emulator does not support typed parameters.

## Alternatives

- **A static site,** such as [mdBook](https://rust-lang.github.io/mdBook/): it renders the committed pages and figures. It cannot read a run, compare two, or show what a setting does to live numbers. It could still publish `docs/`.
- **Notebooks:** quick to start, but they break D2.
  - They [store fetched rows in the file](https://nbformat.readthedocs.io/en/latest/format_description.html), and the sensitive-content check exists to stop committed data.
  - Each viewer can run any SQL, without a named query or a cap.
  - Their diffs are hard to review.
- **Looker Studio:** it [connects to BigQuery directly](https://docs.cloud.google.com/data-studio/connect-to-google-bigquery), but it is the managed service that ADR 0001 keeps out.
  - A team that cannot provision it would lose the view.
  - By default a report uses its owner's credentials. A viewer then sees data for which they hold no BigQuery role.
  - Its reports live outside this repository, without versions and without review.

## Acceptance

1. The DSG sync stages no path under `gui/` or `scripts/gui/` (`test_dsg_overlay.py`).
2. The BFF refuses an unknown query name. Each registered query is one read-only `SELECT` with a maximum of bytes billed (`bigquery.contract.test.ts`, with a fake client).
3. In mock mode the GUI starts, and each tab renders without Google Cloud credentials (`gui/e2e/`).
4. The BFF listens on `127.0.0.1` unless it is configured otherwise. No response carries a credential.
