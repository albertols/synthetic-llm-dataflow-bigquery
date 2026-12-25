# Synthetic Platform: architecture

**Claim: one npm workspace holds a React app and a small Fastify backend. Their types come from the Python side, and the browser never holds SQL or credentials.** The rule is [ADR 0042](../../docs/adr/0042-self-hosted-platform-gui.md), and the summary is [DESIGN §12](../../docs/DESIGN.md#12-platform-gui). BFF means backend for frontend.

![Schemas and Python exporters feed gen.mjs, which writes the contracts package; the browser app, the backend and the mock data take their types from it](../../docs/assets/diagrams/gui-types-flow.svg)

_`npm run contracts:check` generates the files again and fails CI on a difference. [Data contracts](DATA_CONTRACTS.md) has the details._

## Workspace

| Path                 | What it holds                                                           |
| :------------------- | :---------------------------------------------------------------------- |
| `apps/web`           | the React 19 app: strict TypeScript, Vite 8                             |
| `apps/server`        | the Fastify BFF: named BigQuery queries or mock data, and the built app |
| `packages/contracts` | generated types, the API contract and the concept texts                 |
| `packages/stats`     | the maths that the app and the mock share                               |
| `packages/mock`      | seeded mock data                                                        |
| `scripts/`           | the ownership check and the figure copy                                 |
| `../scripts/gui/`    | the Python exporters: knobs, relationships, DLQ rules, golden files     |

No package imports an app, and `apps/web` never imports `apps/server`.

## The web app

`main.tsx` starts the router and the app shell: the top bar, the skip link and the announcements. Each other part loads when a page needs it.

### Routes (code-based; `src/router.tsx`)

| Path                                        | Module in `features/`                      | Search parameters                                                   |
| :------------------------------------------ | :----------------------------------------- | :------------------------------------------------------------------ |
| `/`                                         | `intro/route.tsx`                          | `q`, `ns` (glossary)                                                |
| `/evaluation`                               | `evaluation/route.tsx`, `listComponent`    | `listSearchSchema`: the filters, `sort`, `page`, `pick`             |
| `/evaluation/$evaluationId`                 | the same, `runComponent`                   | `runSearchSchema`: `tab`, `table`, `column` and the table filters   |
| `/evaluation/compare`                       | the same, `compareComponent`               | `compareSearchSchema`: `ids` (12 at most), `sweeps` and the filters |
| `/rag`                                      | `rag/route.tsx`                            | `table`, `digest`, `embedder`, `space`, `strategy` and more         |
| `/fine-tuning`                              | `finetuning/route.tsx`, `enginesComponent` | none; it opens the engine when there is only one                    |
| `/fine-tuning/$engine`                      | the same, `adaptersComponent`              | `adaptersSearchSchema`: the filters, `view`, `pick`                 |
| `/fine-tuning/$engine/adapters/$adapterKey` | the same, `adapterComponent`               | none                                                                |
| `/fine-tuning/$engine/compare`              | the same, `compareComponent`               | `compareSearchSchema`: `keys`                                       |
| `/fine-tuning/jobs/$jobId`                  | the same, `jobComponent`                   | `jobSearchSchema`: `latency`                                        |
| `/config`                                   | `config/route.tsx`                         | `section`, `channel`, `knob`, `scenario` and more                   |
| `/kit`                                      | `app/kit/KitPage.tsx`                      | none                                                                |

Rules for a `route.tsx`:

- It exports its search validators and its lazy components, and nothing heavy. The router imports it, so its code is in the app shell.
- Build validators with `@/lib/search`, not with zod. zod/mini alone cost the shell about 13 kB gzip.
- A malformed parameter becomes undefined or its default. It never gives an error page.
- A page reads its parameters with `getRouteApi("/rag").useSearch()`.
- Each route sets `staticData.title`, for the document title and the navigation announcement.

`<main>` carries `data-route-id` and `data-route-search`. The end-to-end tests read the state of a link there.

### Shared components (foundation; tabs consume, never edit)

The props are the TypeScript types in each file. This table has what the types do not say.

| Import                                         | Use it for                                                     | What to know                                                                                             |
| :--------------------------------------------- | :------------------------------------------------------------- | :------------------------------------------------------------------------------------------------------- |
| `@/components/InfoHint`                        | the (i) next to a term                                         | An unknown concept id gives a neutral icon and a console error in development                            |
| `@/components/Formula`                         | KaTeX                                                          | Lazy. It shows the TeX source until KaTeX loads                                                          |
| `@/components/MiniDiagram`                     | small React diagrams                                           | `features/<tab>/diagrams/<name>.tsx` has the id `<tab>:<name>`; `components/diagrams/` has `core:<name>` |
| `@/components/ChartFrame`                      | ECharts                                                        | Memoise `option`, `data` and `onEvents`: a new `option` draws the chart again from zero                  |
| `@/components/DeckFrame`                       | deck.gl                                                        | One canvas. Without WebGL2 it calls `onWebglUnavailable` once and shows `fallback`                       |
| `@/components/DataTableFallback`               | the table behind "View data"                                   | Each visual has one                                                                                      |
| `@/components/StatusPill`                      | a metric, run or scope status                                  | An unknown status shows as neutral text                                                                  |
| `@/components/RunStatusPill`                   | the status of an evaluation                                    | Use it, not `StatusPill`: it knows [stale runs](UX.md#status-levels-data-source)                         |
| `@/components/AdjustmentPill`                  | the verdict on an [adjusted key](UX.md#adjusted-keys-adr-0038) | Used by EVALUATION and CONFIG                                                                            |
| `@/components/LevelChip`                       | FIELD to MODEL                                                 | Icon and label                                                                                           |
| `@/components/EmptyState`, `Callout`, `Banner` | empty states and notes                                         | The tone `docs-differ` marks where the docs and the code disagree                                        |
| `@/components/StatTile`                        | one number                                                     | A change has a colour only when `goodWhen` is set                                                        |
| `@/components/PageHeader`                      | the one `h1` of a page                                         |                                                                                                          |
| `@/components/SourceLink`                      | a GitHub link to `path:line`                                   |                                                                                                          |
| `@/components/ui/*`                            | buttons, dialogs, tables and more                              | Radix primitives with our tokens                                                                         |
| `@/lib/concepts`                               | the concept texts                                              | `core.ts` loads at once, the rest when the browser is idle                                               |
| `@/lib/format`                                 | numbers, bytes, dates                                          | Never prints `NaN`                                                                                       |
| `@/lib/theme`, `@/lib/color`                   | tokens for canvas code                                         | Read a token again when the theme changes                                                                |
| `@/lib/motion`                                 | `useReducedMotion()`                                           |                                                                                                          |
| `@/lib/useInViewOnce`                          | heavy pieces far down a page                                   | True from 600 px before the element is visible                                                           |
| `@/lib/conceptExtras`                          | what a page adds to an (i)                                     | EVALUATION adds links to knobs                                                                           |
| `@/lib/runState`                               | `isStale(row, now?)`                                           | The only place with the 24 hours                                                                         |
| `@/lib/dataSource`                             | mock, BigQuery, connecting or offline                          | Reads `/api/health`                                                                                      |
| `@/lib/api`                                    | fetchers and `use*` hooks                                      | See [Data layer](#data-layer)                                                                            |

`VirtualList`, in the EVALUATION tab, renders only the visible rows of a list with more than 12.

**ECharts modules** are registered one by one in `EChartCanvas.tsx`. Pie charts are left out on purpose. Do not import the full `echarts` bundle.

**Links between tabs** are typed router links. `src/test/cross-links.test.ts` checks that each route, parameter and knob exists. The maps are `target` in `features/intro/content/stages.ts`, `features/evaluation/lib/relatedKnobs.ts` and `features/rag/pools/PoolsPanel.tsx`.

**Import `@contracts/generated/*`** for the generated files. That alias comes before `@contracts/*`, so the more specific one wins. [The concept contract](DATA_CONTRACTS.md#the-concept-contract) has the rules for concept files.

## Size budgets (`.size-limit.mjs`, gzip)

**A first visit downloads only the app shell.** A tab arrives with its route, and a heavy library arrives with the first view that needs it.

A budget covers a chunk, its CSS and each chunk it imports statically, from Vite's manifest. The sizes below come from `npm run build && npm run size` on 2026-12-18, on the commit after `8d6a0d6`. **This table is the only place that types them.**

| Budget                             |  Limit |  Measured |
| :--------------------------------- | -----: | --------: |
| App shell: what `index.html` loads | 200 kB | 192.61 kB |
| Tab INTRO, beyond the shell        | 350 kB | 123.55 kB |
| Tab EVALUATION, beyond the shell   | 350 kB | 191.04 kB |
| Tab RAG, beyond the shell          | 350 kB |  87.78 kB |
| Tab CONFIG, beyond the shell       | 350 kB | 126.06 kB |
| Tab FINE-TUNING, beyond the shell  | 350 kB |  53.76 kB |
| Lazy ECharts, beyond the shell     | 300 kB |    270 kB |
| Lazy KaTeX (JS and CSS)            |  90 kB |  80.13 kB |
| Lazy deck.gl React binding         |  80 kB |  44.19 kB |
| Lazy deck.gl core and layers       | 200 kB | 168.84 kB |

- **The shell is the fullest budget.** A new import in `main.tsx`, `router.tsx`, a route module or a shared component goes there.
- **The same file is a gate.** It fails when the shell holds KaTeX, ECharts, deck.gl or umap-js. umap-js has no budget of its own.
- **Fonts are files, never `data:` URIs.** The browser then loads only the character ranges on the page.

## Dependencies (pinned exactly; `.npmrc` `save-exact=true`)

The versions are in the `package.json` files. This table has the role of each one, and the pins that need care.

| Package                                                                         | Role                                                                                                 |
| :------------------------------------------------------------------------------ | :--------------------------------------------------------------------------------------------------- |
| `react`, `@tanstack/react-router`, `@tanstack/react-query`                      | the app, its routes, its server state                                                                |
| `zod`, `yaml`                                                                   | contracts and the metric catalogue                                                                   |
| `tailwindcss`, `radix-ui`, `class-variance-authority`, `clsx`, `tailwind-merge` | styles and accessible primitives                                                                     |
| `lucide-react`                                                                  | icons, without brand marks                                                                           |
| `katex`, `motion`                                                               | formulas, animation                                                                                  |
| `echarts`, `@deck.gl/*`, `umap-js`                                              | charts, point clouds, the UMAP projection. `@deck.gl/widgets` is a required peer of `@deck.gl/react` |
| `@fontsource-variable/*`                                                        | the two fonts, from our own server                                                                   |
| `fastify`, `@fastify/static`, `lru-cache`                                       | the BFF, the built app, the cache in memory                                                          |
| `@google-cloud/bigquery`, `google-auth-library`                                 | named queries; the client without credentials for an emulator                                        |
| `vite`, `vitest`, `@testing-library/*`, `jsdom`                                 | build and unit tests                                                                                 |
| `@playwright/test`, `@axe-core/playwright`                                      | end-to-end and WCAG tests                                                                            |
| `typescript`                                                                    | pinned below 7: `typescript-eslint` 8.70 supports `<6.1`                                             |
| `eslint` and its plugins, `prettier`                                            | pinned below 10: `eslint-plugin-jsx-a11y` 6.10.2 supports `<=9`                                      |
| `size-limit`, `tsx`, `concurrently`                                             | budgets, TypeScript at run time, `npm run dev`                                                       |

## Ownership map

`scripts/check-owned-paths.mjs` reads the JSON below and fails a branch `feat/gui-<tab>` that edits a path of another owner. CI runs it in the `gui` job; it does nothing on other branches. A tab that needs a foundation change writes `NEEDS_FOUNDATION: …` in its report.

A tab owns its folder in `features/`, its concept file, its `e2e` spec and its `<tab>.extra.ts` route. Everything else under `gui/` is foundation.

<!-- owned-paths:start -->

```json
{
  "foundation": [
    "gui/package.json",
    "gui/package-lock.json",
    "gui/.npmrc",
    "gui/tsconfig*.json",
    "gui/eslint.config.js",
    "gui/.prettierrc.json",
    "gui/.prettierignore",
    "gui/playwright.config.ts",
    "gui/vitest.config.ts",
    "gui/.size-limit.mjs",
    "gui/Dockerfile",
    "gui/apps/web/{index.html,vite.config.ts,package.json,tsconfig.json}",
    "gui/apps/web/vite-plugins/**",
    "gui/apps/web/src/{main.tsx,router.tsx}",
    "gui/apps/web/src/{app,assets,brands,components,lib,styles,test}/**",
    "gui/apps/web/public/**",
    "gui/apps/server/**",
    "gui/packages/**",
    "gui/scripts/**",
    "gui/e2e/smoke.spec.ts",
    "gui/e2e/brand.spec.ts",
    "gui/*.md",
    "gui/docs/**",
    "scripts/gui/**",
    ".github/workflows/gui.yml"
  ],
  "tabs": {
    "intro": [
      "gui/apps/web/src/features/intro/**",
      "gui/packages/contracts/src/concepts/intro.ts",
      "gui/e2e/intro.spec.ts"
    ],
    "evaluation": [
      "gui/apps/web/src/features/evaluation/**",
      "gui/packages/contracts/src/concepts/evaluation.ts",
      "gui/e2e/evaluation.spec.ts",
      "gui/apps/server/src/routes/evaluation.extra.ts"
    ],
    "rag": [
      "gui/apps/web/src/features/rag/**",
      "gui/packages/contracts/src/concepts/rag.ts",
      "gui/e2e/rag.spec.ts",
      "gui/apps/server/src/routes/rag.extra.ts"
    ],
    "config": [
      "gui/apps/web/src/features/config/**",
      "gui/packages/contracts/src/concepts/config.ts",
      "gui/e2e/config.spec.ts",
      "gui/apps/server/src/routes/config.extra.ts"
    ],
    "finetuning": [
      "gui/apps/web/src/features/finetuning/**",
      "gui/packages/contracts/src/concepts/finetuning.ts",
      "gui/e2e/finetuning.spec.ts",
      "gui/apps/server/src/routes/finetuning.extra.ts"
    ]
  }
}
```

<!-- owned-paths:end -->

## Environment variables

[`apps/server/src/config.ts`](../apps/server/src/config.ts) checks these at startup. A wrong value stops the server, with one line per variable.

| Variable            | Default                        | What it does                                                                 |
| :------------------ | :----------------------------- | :--------------------------------------------------------------------------- |
| `DATA_SOURCE`       | `mock`                         | `mock` or `bigquery`                                                         |
| `GCP_PROJECT`       | none                           | the project the queries run in; required with `bigquery`                     |
| `BQ_LOCATION`       | `europe-west3`                 | the location of the datasets                                                 |
| `BQ_EMULATOR_HOST`  | none                           | a BigQuery emulator, loopback `http://host:port` only; needs `bigquery`      |
| `QUALITY_DATASET`   | `synthetic_data_quality`       | the evaluation and validation tables                                         |
| `RAG_DATASET`       | `synthetic_rag`                | the RAG, pool and source statistics tables                                   |
| `MAX_BYTES_BILLED`  | `10737418240` (10 GiB)         | the cap of each query                                                        |
| `HOST`              | `127.0.0.1`                    | the interface the BFF listens on                                             |
| `PORT`              | `GUI_SERVER_PORT`, then `8787` | the port of the BFF                                                          |
| `ALLOWED_HOSTS`     | empty                          | more `host:port` names that the Host guard accepts, with commas between them |
| `STATIC_DIR`        | `apps/web/dist`                | the built app                                                                |
| `CACHE_MAX_ENTRIES` | `500`                          | results in the query cache                                                   |
| `CACHE_TTL_SECONDS` | `300`                          | how long a result stays there                                                |
| `LOG_LEVEL`         | `info`                         | `fatal`, `error`, `warn`, `info`, `debug`, `trace` or `silent`               |

The tools read these:

| Variable             | What it does                                                                                               |
| :------------------- | :--------------------------------------------------------------------------------------------------------- |
| `VITE_DEFAULT_BRAND` | the default brand of the build; an unknown id fails it ([Branding](../BRANDING.md#the-default-brand))      |
| `GUI_E2E_SKIP_BUILD` | `1` tests the existing build, `0` always builds; unset, Playwright builds only when a source file is newer |
| `GUI_SHOTS_DIR`      | the folder for the `screenshots of …` tests, which skip without it                                         |
| `GUI_SHOTS_SUFFIX`   | added to the file names of the smoke and CONFIG screenshots                                                |
| `GUI_BASE_REF`       | the base of the ownership check without `--base` (default `feat/gui-synthetic-platform`)                   |
| `CI`                 | Playwright uses its Chromium, one retry and two workers                                                    |

## Ports — each worktree sets its own

Playwright never reuses a running server, so that one worktree never tests the build of another. Set three ports in the shell of each worktree, for example one higher per worktree.

| Variable          | Used by                                            | Default |
| :---------------- | :------------------------------------------------- | ------: |
| `GUI_E2E_PORT`    | the BFF that Playwright starts, and `vite preview` |    4173 |
| `GUI_WEB_PORT`    | the Vite dev server; the Host guard accepts it too |    5173 |
| `GUI_SERVER_PORT` | the BFF, and the dev proxy that calls it           |    8787 |

```bash
export GUI_E2E_PORT=4174 GUI_WEB_PORT=5174 GUI_SERVER_PORT=8788
npm run e2e
```

## Commands

| Command                                     | What it does                                                     |
| :------------------------------------------ | :--------------------------------------------------------------- |
| `npm run dev`                               | the BFF and Vite, with reload; Vite passes `/api` to the BFF     |
| `npm start`                                 | the BFF alone, with the built app                                |
| `npm run check`                             | types, lint, unit tests, build, budgets, `contracts:check`       |
| `npm run e2e`                               | Playwright and axe on the real BFF with mock data                |
| `npm run contracts:sync`, `contracts:check` | write or check `packages/contracts/generated/`                   |
| `npm run assets:sync`, `assets:check`       | copy or check the repository figures in `apps/web/public/assets` |
| `npm run owned-paths -- feat/gui-rag`       | the ownership check of one branch                                |

CI ([`gui.yml`](../../.github/workflows/gui.yml)) has two jobs. `exports` compares the exported files with the Python code. `gui` runs the commands above. Each job runs only when its own paths change.

## Data layer

`MockProvider` and `BigQueryProvider` implement one interface, `DataProvider` in `apps/server/src/providers/types.ts`. So each route gives the same shapes in both modes.

### Routes (all GET; types in `packages/contracts/src/api.ts`; hooks in `@/lib/api`)

| Route                                | Answer                                                                                                | Hook                       |
| :----------------------------------- | :---------------------------------------------------------------------------------------------------- | :------------------------- |
| `/api/health`                        | mode, project, datasets, bytes cap, catalogue version, contracts digest                               | `useHealth`                |
| `/api/facets`                        | the options of each filter, the counts, the latest evaluation                                         | `useFacets`                |
| `/api/evaluations`                   | one page of evaluations, filtered and sorted                                                          | `useEvaluations`           |
| `/api/evaluations/:id`               | the registry events, metrics and flags; profiles only with `?profiles=all`                            | `useEvaluation`            |
| `/api/evaluations/:id/profiles`      | profiles by table, column, kind and side                                                              | `useProfiles`              |
| `/api/evaluations/:id/adjustments`   | the generator's [verdict per key](DATA_CONTRACTS.md#model-adjustments-adr-0038)                       | `useEvaluationAdjustments` |
| `/api/evaluations/:id/record`        | the [generation record](DATA_CONTRACTS.md#the-generation-record-adr-0044)                             | `useEvaluationRecord`      |
| `/api/sweeps`                        | runs that differ only in their seed                                                                   | `useSweeps`                |
| `/api/compare?ids=a,b`               | the metrics side by side, the parameter differences, what is not comparable                           | `useCompare`               |
| `/api/trend`                         | the newest points of one metric (500 by default), oldest first                                        | `useTrend`                 |
| `/api/runs`                          | `validation_runs` rows; `base_run_id` finds each table of a launch                                    | `useRuns`                  |
| `/api/dlq?run_ids=`                  | rejections by rule, with one example                                                                  | `useDlq`                   |
| `/api/source-stats`                  | the profile snapshots of one table                                                                    | `useSourceStats`           |
| `/api/rag/chunks`                    | text and Float32 vectors in one binary answer                                                         | `useRagChunks`             |
| `/api/rag/pools`                     | the value pools                                                                                       | `usePools`                 |
| `/api/relationships`                 | the sample models; in mock mode also the three mock models                                            | `useRelationships`         |
| `/api/fine-tuning/engines`           | each engine in `adapter_fits`, with its adapters and outcomes                                         | `useFineTuningEngines`     |
| `/api/fine-tuning/fits`              | `adapter_fits` rows, newest first, without their curves                                               | `useAdapterFits`           |
| `/api/fine-tuning/adapters?keys=a,b` | 1 to 12 adapters in full: each row, the curves, what each wrote per run                               | `useAdapters`              |
| `/api/fine-tuning/jobs/:id`          | one job, by its Dataflow id or its launch: its fits, and its serving rows added up; 404 without a row | `useFineTuningJob`         |
| `/api/knobs`, `/api/catalogue`       | the generated contracts                                                                               | `useKnobs`, `useCatalogue` |

- **Parameters.** Lists use commas. `from` and `to` are dates, or ISO timestamps with an offset.
- **Answers.** A hook gives `{ data, bytesEstimate, dataSource, warnings }`. `bytesEstimate` is null in mock mode. Show it next to the data it cost.
- **Errors.** `ApiError` has `status`, `message` and `details`. The status is 400 (parameters), 403 (guard), 404 (unknown id), 422 (bytes cap) or 502 (contract).

### Named queries (`apps/server/src/queries/registry.ts`)

The registry holds the only SQL that the GUI runs. Each entry names its parameters and their types.

| Queries                                                                                           | What they read                                                                | Routes                              |
| :------------------------------------------------------------------------------------------------ | :---------------------------------------------------------------------------- | :---------------------------------- |
| `evaluations.list`, `.count`                                                                      | `evaluation_latest`: one page, and its total                                  | `/api/evaluations`                  |
| `evaluations.events`, `metrics.byEvaluation`, `flags.byEvaluation`, `profiles.byEvaluation`       | one evaluation                                                                | `/api/evaluations/:id`, `/profiles` |
| `runs.forEvaluation`, `evaluations.byJobId`                                                       | the `validation_runs` rows of one evaluation; an evaluation with the same job | `/adjustments`, `/record`           |
| `evaluations.sweepCandidates`                                                                     | rows with a seed of their own                                                 | `/api/sweeps`                       |
| `evaluations.latestByIds`, `metrics.byEvaluations`                                                | several evaluations                                                           | `/api/compare`                      |
| `trend`                                                                                           | one metric over evaluations                                                   | `/api/trend`                        |
| `runs.list`, `dlq.summary`                                                                        | `validation_runs`, `dlq`                                                      | `/api/runs`, `/api/dlq`             |
| `sourceStats.tables`, `.byTable`                                                                  | `source_table_stats`                                                          | `/api/source-stats`                 |
| `rag.chunks`, `rag.pools`                                                                         | `rag_chunks`, `freetext_pools`                                                | `/api/rag/*`                        |
| `fits.engines`, `fits.list`                                                                       | `adapter_fits`: per engine, and rows without their curves                     | `/api/fine-tuning/engines`, `/fits` |
| `fits.forKeys`, `serving.forAdapters`                                                             | each row of some adapters, and their `serving_telemetry` rows                 | `/api/fine-tuning/adapters`         |
| `fits.forJob`, `serving.forJob`                                                                   | the rows of one job in both tables                                            | `/api/fine-tuning/jobs/:id`         |
| `evaluations.slim`, `metrics.ids`, `runs.count`, `rag.sets`, `rag.poolSets`, `sourceStats.tables` | the filter options                                                            | `/api/facets`                       |

An unknown name does not compile. `bigquery.contract.test.ts` checks that each entry is one read-only statement whose parameters match its declared types. The other routes run no query.

**`adapter_fits` and `serving_telemetry` are optional** (ADR 0056). A query of a missing one answers as an empty table, and `x-contract-warnings` names it (`BigQueryProvider.runOptional`). The FINE-TUNING pages show that as a note. Any other failure is an error.

### Reading the rows

- **Timestamps are strings** with six decimals, in UTC. A JavaScript `Date` keeps three, so compare the strings and send them back unchanged.
- **INT64 is a number,** JSON is a parsed value, and a NULLABLE field is always present, as `null`.
- **A status can be newer than the contract.** It arrives as text with a warning, so give each `switch` a default branch.
- **Profiles:** read `payload` with `parseProfile(kind, payload)`. It gives `null` for a shape it does not know.
- **Maths:** use `@synthetic-platform/stats`. Never write a formula again in a tab.
- **Relationship models:** a real model is not in the repository, so `/api/relationships` does not have it. Build the graph from the `edge` labels with `parseEdge`. An edge with `enforced: false` has the role `documented`, and its orphan rate is `info`.
- **Source statistics:** a snapshot has the key (digest, tier, profiler version, run). A NULL `stats_tier` means the sample tier.
- **RAG chunks:** an answer has at most 3,000 vectors, which are 4.6 MB at 384 dimensions. The BFF never selects `source_pk`, the key of a source row.

### Extra routes for a tab

A tab that needs a derived result adds `apps/server/src/routes/<tab>.extra.ts` (`evaluation`, `rag` or `config`), with a Fastify plugin as its default export. The plugin gets the provider, the configuration and a cache. It never runs SQL. Its prefix is `/api/x/<tab>`.

RAG has the only one. `POST /api/x/rag/projection` stores a finished 3-D layout of at most 3,000 points in memory, and `GET` returns it, or `{ hit: false }`. It is the only request with a body.

### BFF safety

![Both modes pass the same request guards; only bigquery mode reads BigQuery, after a cache lookup and a dry run that refuses a query above the bytes cap](../../docs/assets/diagrams/gui-request-path.svg)

| Order | Guard                                                                                                                                                                    | Refusal         |
| ----: | :----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :-------------- |
|     1 | **Host.** The name must be loopback on `PORT` or `GUI_WEB_PORT`, a specific `HOST`, or in `ALLOWED_HOSTS`. This stops DNS rebinding                                      | 403             |
|     2 | **Site and origin,** on `/api/*`. `Sec-Fetch-Site` must be `same-origin` or `none`, and `Origin` an allowed `http://` host. Another port of the same host is refused too | 403             |
|     3 | **Body** of 64 KiB at most                                                                                                                                               | 413             |
|     4 | **Parameters,** checked by zod                                                                                                                                           | 400             |
|     5 | **Read-only SQL.** `assertReadOnly` accepts one `SELECT` or `WITH`                                                                                                       | the query fails |
|     6 | **Bytes cap,** after a dry run                                                                                                                                           | 422             |
|     7 | **Contract check** of each row, from the cache too                                                                                                                       | 502             |

Rows 5 to 7 apply in bigquery mode only.

- **Cost on record.** `x-bq-bytes-estimate` is the sum of the dry runs of a request; a cached result adds nothing. The job carries `maximumBytesBilled` ([BigQuery: restrict the bytes billed](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)), a timeout of 60 seconds, and the labels `app=synthetic-platform` and `query=<name>`.
- **Newer values pass.** A status that the contract does not know passes as text, and `x-contract-warnings` lists it.
- **Two caches, both in memory.** One holds query results. The other holds derived results: 64 entries for 15 minutes.
- **Credentials stay in the BFF.** No answer carries them. Each answer sets `nosniff`, `no-referrer` and `x-frame-options: DENY`. `/api/*` adds `no-store` and `x-data-source`.
- **HTTPS is not supported yet.** The guards know only `host:port` names and `http://` origins ([Cloud Run](../README.md#future-cloud-run-deployment)).

### Scoring parity (Python → TypeScript)

**Claim: the GUI never invents a status. `packages/stats/src/scoring.ts` must give the same result as the evaluator's Python scorer, case for case.**

1. `scripts/gui/export_scoring_golden.py` lists metric readings that hit each scoring rule on both sides.
2. `export_golden_fixtures.py` runs them through `sdfb_evaluation.scoring` and writes `golden/scoring.json`.
3. `scoring.golden.test.ts` repeats each case in TypeScript. Scores must agree to 1e-12, relative. `reading.golden.test.ts` checks that the explanation on the page agrees with the status.

The mock scores its rows with the same function. A change in the Python scorer fails the CI job `exports`, and then the TypeScript tests, until `scoring.ts` follows.

### Compare parity (Python → TypeScript)

**Claim: two runs never read "≈" in the compare view and "worse" in `sdfb-eval compare`.** `golden/compare.json` holds pairs of rows with the verdict of the Python command, and `compare.golden.test.ts` checks `lib/compare.ts` against them.

| Step | The two rows have                        | Verdict                                            |
| :--- | :--------------------------------------- | :------------------------------------------------- |
| 1    | not two finite values                    | nothing to judge                                   |
| 2    | equal values                             | same                                               |
| 3a   | a finite noise floor each                | "≈" if `\|Δ\| ≤ √(floor_A² + floor_B²)`            |
| 3b   | else four finite interval bounds         | "≈" if the intervals overlap or touch              |
| 3c   | neither                                  | never "≈"; the table says "no noise floor"         |
| 4    | a difference that noise does not explain | better or worse, by the direction in the catalogue |

One floor alone is no floor, and a NULL bound is no bound. The view adds two rules. A `not_evaluated` row has no verdict. Across different catalogue, evaluator or encoding-plan versions, the view does not say better or worse.

### Content-Security-Policy (notes; the BFF does not send one yet)

A policy would need these values, from what the build does today. Start with `Content-Security-Policy-Report-Only`.

| Directive                                              | Value                    | Why                                                            |
| :----------------------------------------------------- | :----------------------- | :------------------------------------------------------------- |
| `default-src`, `connect-src`, `worker-src`, `font-src` | `'self'`                 | the BFF serves everything; there is no CDN                     |
| `script-src`                                           | `'self'`                 | `theme-init.js` is a file, and `#brand-packs` is data          |
| `style-src`                                            | `'self' 'unsafe-inline'` | KaTeX writes inline styles; a brand pack adds one `<style>`    |
| `img-src`                                              | `'self' data:`           | the logos of a brand pack and exported charts are `data:` URIs |
| `frame-ancestors`                                      | `'none'`                 | the same as `x-frame-options: DENY`                            |

KaTeX (`trust: false`) does not need `'unsafe-eval'`. To remove `'unsafe-inline'`, it would need nonces in its HTML.
