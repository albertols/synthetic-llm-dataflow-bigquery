# ADR 0042 — A self-hosted platform GUI may read this project's BigQuery tables; managed dashboard services stay out

**Status:** ACCEPTED (2026-09-27). **Amends:** [ADR 0001](0001-no-managed-gcp-services.md), which forbade any dashboard.
**Extended by:** [ADR 0047](0047-local-macos-inference-and-emulators.md) D13 (reads a local emulator).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0042-self-hosted-platform-gui.md). **Design:** [`DESIGN.md` section 12](../DESIGN.md#12-platform-gui)

## Context

ADR 0001 keeps managed services out because many teams cannot provision them. Pictures of the data were never the problem. The evaluation, validation, statistics and RAG tables are hard to read as rows. The project owner asked for a GUI.

## Decision

| Allowed | Still forbidden |
| :-- | :-- |
| A self-hosted app in `gui/`, on a laptop or on Cloud Run behind IAP | Looker, Looker Studio (now Data Studio), any managed dashboard |
| Named, read-only `SELECT` queries with a bytes cap | SQL from the browser, any write from the GUI |
| The project's `synthetic_data_quality.*` and `synthetic_rag.*` tables | Dataplex scans |
| A mock mode with invented or public names | Fetched rows on disk or in git |

![How the GUI reads BigQuery](../assets/diagrams/gui-read-path.svg)

**D1 — A self-hosted GUI may read the project's tables.** It is a browser app and a small server, the backend for frontend (BFF). The BFF listens on `127.0.0.1` by default and uses the developer's [Application Default Credentials](https://docs.cloud.google.com/docs/authentication/application-default-credentials). Cloud Run is optional, and the pipeline never needs the GUI.

**D2 — Read-only named queries with a cap.**

- The browser sends a query name and typed parameters. The BFF refuses an unknown name.
- The BFF does a dry run, then runs the query with a maximum of bytes billed (10 GiB by default).
- On Cloud Run the service account has only [Data Viewer and Job User](https://docs.cloud.google.com/bigquery/docs/access-control). On a laptop the developer's account may hold more, so read-only depends on the named queries.
- Credentials stay in the BFF ([RFC 10017, section 6.1](https://www.rfc-editor.org/rfc/rfc10017#section-6.1)). Rows stay in memory only.

**D3 — Managed dashboards stay out.** Results still land only in BigQuery and GCS. The GUI calls no LLM.

**D4 — The GUI is not donated.** The manifest of [ADR 0040](0040-dsg-donation-golden-source-sync.md) must match nothing under `gui/` or `scripts/gui/`.

**D5 — Python is the source of truth.** The GUI's types come from the BigQuery schemas, the metric catalogue and the exported settings. CI fails when they differ. When documents and code disagree, the GUI shows what the code does.

## Consequences

- Runs can be compared side by side without a new managed service.
- We maintain a second toolchain (Node 22) and its CI workflow.
- Queries cost money, up to the cap for each one.
- Trademarks need care. The Apache Beam name is never part of the product name. Google Cloud icons are credited in `gui/ATTRIBUTION.md`.

## Alternatives

- **A static site:** cannot read a run or compare two.
- **Notebooks:** they [store fetched rows in the file](https://nbformat.readthedocs.io/en/latest/format_description.html), run any SQL and are hard to review.
- **Looker Studio:** the managed service that ADR 0001 keeps out. Its reports also live outside this repository.
