# Synthetic Platform: data contracts

**Claim: the Python side is the only source of truth. The GUI generates its types from it, and CI fails when they differ** ([ADR 0042](../../docs/adr/0042-self-hosted-platform-gui.md) D5).

![Schemas and Python exporters feed gen.mjs, which writes the contracts package; the browser app, the backend and the mock data take their types from it](../../docs/assets/diagrams/gui-types-flow.svg)

_`generated/` is in `gui/packages/contracts/`. Never edit it by hand._

## What generates what

| Python-side source                                                                                                                                           | Written by                  | Generated file                                              |
| :----------------------------------------------------------------------------------------------------------------------------------------------------------- | :-------------------------- | :---------------------------------------------------------- |
| the four `evaluation_*` table schemas and `views.sql` (`packages/sdfb-evaluation/…/schemas/`)                                                                | `gen.mjs`                   | `schemas.ts`                                                |
| `dlq`, `fk_fanout_stats`, `validation_runs`, `adapter_fits`, `serving_telemetry`, `freetext_pools`, `rag_chunks`, `source_table_stats` (`config/bq_schema/`) | `gen.mjs`                   | `schemas.ts`                                                |
| column descriptions that start with a vocabulary (`a \| b \| c — …`)                                                                                         | `gen.mjs`                   | `vocabularies` in `schemas.ts`                              |
| the metric catalogue, `metrics.yaml`                                                                                                                         | `gen.mjs`                   | `catalogue.ts`, with one concept per metric                 |
| the setting catalogue, the flags and their defaults, `config/thresholds.yml`, the DAG and Flex Template parameters                                           | `export_knobs.py`           | `knobs.json`, `knob_guides.json`, and a `.ts` file for each |
| the committed sample models in `config/relationships/`                                                                                                       | `export_knobs.py`           | `relationships.json`, `relationships.ts`                    |
| the compatibility registry (ADR 0055), `config/models.yml`, `scripts/weights/nemo_bases.py`                                                                  | `export_knobs.py`           | `models.json`, `models.ts`                                  |
| the DLQ records of `sdfb_beam/dofns`                                                                                                                         | `export_knobs.py`           | `dlq_rules.json`, `dlqRules.ts`                             |
| the embedder, the serializer, the retrieval, the scorer, `sdfb-eval compare`, the seed sweeps                                                                | `export_golden_fixtures.py` | `golden/*.json`                                             |
| each input above                                                                                                                                             | `gen.mjs`                   | `manifest.json`, with the SHA-256 of each input             |

The exporters are in `scripts/gui/`.

**Some contracts are written by hand on top of the generated rows:** the API (`src/api.ts`), the profile payloads (`src/payloads.ts`), the sums of the fine-tuning rows (`src/finetuning.ts`, ADR 0056), and the relationship and source statistics helpers. Most reuse the row schemas. `trendPointSchema` and `tableModelAdjustmentSchema` repeat columns, so follow a type change there by hand.

### How drift is caught

| Change on the Python side                                                    | Caught by                                                       |
| :--------------------------------------------------------------------------- | :-------------------------------------------------------------- |
| a column, type, mode or vocabulary of a schema; `metrics.yaml`               | `npm run contracts:check`                                       |
| a vocabulary description that no longer parses                               | `contracts:sync` fails and names the field                      |
| the default, constant or source path of a knob; a sample model; a DLQ record | `export_knobs.py --check`                                       |
| a "Docs differ" note whose code moved or is gone                             | `export_knobs.py` fails                                         |
| the embedder, serializer, retrieval, scorer, compare rule or sweeps          | `export_golden_fixtures.py --check`, then the TypeScript tests  |
| an exported file edited by hand                                              | `contracts:check`, by the SHA-256 in `manifest.json`            |
| a line that moved                                                            | nothing, on purpose; `--check-strict` compares line numbers too |
| a live value that the vocabulary does not know                               | it passes as text, with an `x-contract-warnings` header         |
| a live row of another shape                                                  | the BFF answers 502 and names the fields                        |

The exporter checks run in the `exports` job of `gui.yml`, not in the Python tests. After a change on the Python side, run these from the repository root and commit the result:

```bash
uv run python scripts/gui/export_knobs.py
uv run python scripts/gui/export_golden_fixtures.py
cd gui && npm run contracts:sync
```

## knobs.json

Each knob has its value, unit, channel, label, help text, choices, related ADRs and `source` (`path:line`). Nothing in it is typed twice: the generator's knobs come from the setting catalogue ([ADR 0043](../../docs/adr/0043-generator-config.md)).

- **Channels:** `io`, `launch`, `sampling`, `generation`, `free_text`, `rag`, `nemo`, `guardrails`, `relational`, `serving`, `evaluation`.
- **`settable_via`** says where you can set a knob: `cli`, `config`, `composer` or `flex`. `constant` and `derived` knobs cannot be set.
- **`annotations`** list each place where the docs and the code disagree, with the code lines. Each export checks them again.
- **`measured`** holds the constants of the throughput figure scripts, with their source.
- **The EVALUATION channel** has the flags of `sdfb-eval plan` and `run`, read from the source text. A listed flag that the CLI no longer has fails the export.

`knob_guides.json` has the text behind each generator knob: its purpose, what a higher or lower value does, a tip, a formula and sources.

Each exported file has `exported_from: { commit, dirty }`. Link to the code at that commit, not at `master`.

## relationships.json

It holds the committed sample models only. A real model is not in git and is never exported. `sdfb_core` reads each model, and the file has its `sha12`, its generation order, and its tables with keys, `enabled`, `source_table` and `num_rows`.

Each foreign key has its columns, `enforced`, `drives`, `external`, `drawn_cols` and a `role`. The role is `driving`, `implied`, `conditional`, `independent` or `external`. It is `documented` when `enforced: false`, and `disabled` on a disabled table. `src/relational.ts` reads and writes the edge labels.

## dlq_rules.json

It has each `rule_id` with what the code writes for it, its severity in `config/thresholds.yml`, and whether the blocker gate counts it. These rules reach the DLQ today:

| `rule_id`                                          | `error_type`            | `pipeline_step`            | Severity     | In the gate |
| :------------------------------------------------- | :---------------------- | :------------------------- | :----------- | :---------- |
| `schema.types`                                     | `pydantic`              | `ValidateRecordDoFn`       | BLOCKER      | yes         |
| `schema.landing_type`                              | `load_safety`           | `ValidateRecordDoFn`       | BLOCKER      | yes         |
| `schema.non_finite`                                | `load_safety`           | none                       | not declared | no          |
| `schema.batch` (one row)                           | `pandera`               | `PanderaValidateBatchDoFn` | CRITICAL     | no          |
| `schema.column` (a whole micro-batch)              | `pandera`               | `PanderaValidateBatchDoFn` | BLOCKER      | yes         |
| `row.duplicate`, `pk.duplicate`, `identity.unique` | `uniqueness`            | `EnforceUniqueness`        | BLOCKER      | yes         |
| `fk.orphan`                                        | `referential_integrity` | `EnforceFkIntegrityDoFn`   | BLOCKER      | **no**      |
| `fk.unmatched`                                     | `referential_integrity` | `GenerateRecordsDoFn`      | not declared | no          |
| `engine_failure`                                   | `engine`                | `GenerateRecordsDoFn`      | BLOCKER      | yes         |

`null.required` is declared BLOCKER and is in the gate, but no step writes it. The `stage` is `pre_write`, except for `fk.unmatched`, which is `pre_generate`.

## Golden fixtures

A golden file holds inputs and the output of the Python code. A TypeScript test must give the same output.

| File                    | Python original                                 | TypeScript port                                 | Must agree                                                                                                        |
| :---------------------- | :---------------------------------------------- | :---------------------------------------------- | :---------------------------------------------------------------------------------------------------------------- |
| `hashing_embedder.json` | `HashingEmbedder`                               | `hashingEmbed`                                  | buckets and signs exactly, values to 1e-6                                                                         |
| `great_serialize.json`  | `serialize_row`                                 | `serializeGreat`                                | the text, exactly                                                                                                 |
| `retrieval.json`        | `retrieve_centroid_top_k`, `retrieve_kcenter_k` | `centroidTopK`, `kcenter`, `kcenterRotate`      | the picks, exactly                                                                                                |
| `scoring.json`          | `sdfb_evaluation.scoring`                       | `scoreRow`, `aggregateScores`, `headlineCounts` | status and notes exactly, scores to 1e-12, relative ([parity](ARCHITECTURE.md#scoring-parity-python--typescript)) |
| `compare.json`          | `sdfb_evaluation.report.render.compare`         | `diffMetric`, `noiseOf`                         | the verdict of each pair ([parity](ARCHITECTURE.md#compare-parity-python--typescript))                            |
| `sweeps.json`           | `scripts/local/sweeps.py`                       | `compareSweeps`, `tCritical`                    | verdicts exactly, means to 1e-12, margins to 1e-9                                                                 |

A golden file is the same on every machine. Its `python` stamp is the minor version (`3.14`), because the patch version differs between machines.

## The `metrics_info` identity

**Claim: the five status counts of a registry row add up to its total.**

`metrics_pass + metrics_warn + metrics_fail + metrics_info + metrics_not_evaluated = metrics_total`

- **`info` has its own column** because it is measured but not judged, such as the orphan rate of a documented edge.
- **Roll-ups are not counted:** `table.*_score` and `model.*` stay out of the six numbers.
- **The evaluator counts** in `headline_counts`, and `headlineCounts` in `packages/stats` must agree. Tests on both sides, in the mock and in the BFF hold the identity.
- **A row from before the column** has `metrics_info = NULL`. The list then shows the rest as "info or other". Counts that do not add up show as inconsistent data.

## Model adjustments (ADR 0038)

**Claim: the generator's verdict on a declared key is joined to an evaluation by the strongest key the row has, and never across launches.** [UX](UX.md#adjusted-keys-adr-0038) shows how it reads on screen.

`GET /api/evaluations/:id/adjustments` gives one entry per generated table: the two repeat shares, their difference, the excluded rules, `verdict` and `joined_by`. The type is `evaluationAdjustmentsSchema` in `src/api.ts`.

| Step | Join key                                                                                        | `joined_by`   |
| :--- | :---------------------------------------------------------------------------------------------- | :------------ |
| 1    | the run id of the table                                                                         | `run_id`      |
| 2    | the base run id with the table's suffix, `<base>-NN-<table>`                                    | `base_run_id` |
| 3    | the landing table, with `created_at` from the start of the generation to one hour after its end | `window`      |
| 4    | none: the verdict is `unknown`                                                                  | `null`        |

- **A key is never replaced by a weaker one.** A table with a run id joins that run or nothing.
- **Two launches in one window are ambiguous,** so step 3 gives `unknown`, not the newer row.
- **The verdict is the generator's.** `faithful` is the stored `repeat_share_within_tolerance = true`. `under` and `over` are the sign of the difference when it is false. `unmeasured` means that the launch stored no source share. The GUI does not judge again with its own tolerance.
- **Two columns need care.** `excluded_blocker_rules` is text with commas, and `dlq_by_rule` is a JSON string.
- **A wrong job is reported.** `generation_job_evaluation_id` names the evaluation that ran as the "generation" job. `isEvaluatorJobName` also knows the prefixes `sdfb-evaluation-` and `sdfb-eval-`. They are kept by hand, so CI does not catch a renamed evaluator job.

**This is a route of its own, not a field of the evaluation,** because it reads a second table. If that read fails, the evaluation still shows, with a note. The run view waits for both before it paints, so a FAIL never changes on screen.

`runs.forEvaluation` reads all of `validation_runs`, which has one row per table and launch.

## The generation record (ADR 0044)

`GET /api/evaluations/:id/record` gives what the launch recorded about itself: its `validation_runs` rows, the configuration snapshot, the launcher and worker versions, and the digests. The code is `buildGenerationRecord` in `src/record.ts`.

- **The snapshot is read with tolerance.** Each block is optional and unknown keys pass. Without a valid snapshot the answer is 200 with `snapshot: null`. Only an unknown evaluation gives 404.
- **Only this launch's rows count.** Once a row names a job of the evaluation, a row with another job is left out. That covers a reused run id and a batch job that failed after it wrote rows. A row without a job id stays.
- **A whole-model launch writes one snapshot per batch job** ([ADR 0045](../../docs/adr/0045-whole-model-launches.md)). The record joins them in `declared_tables`, `batches` and `generation_plan`.
- **A batch job that wrote no row is not in `batches`.** Its `count` still says how many jobs the launch planned, so the page can say "11 recorded".
- **The region of a job link** is the registry's, else `beam.region` of the snapshot. An evaluation by `--run_id` has no region in the registry. Without a region the page shows the job id as text, not a link.

## The engine's route (ADR 0051)

A launch records how the engine produced each column, in `derived.generation_plan` of the snapshot. `src/routes.ts` reads it and names two disagreements with the evaluator that change the scores:

| Name                      | Meaning                                                                |
| :------------------------ | :--------------------------------------------------------------------- |
| `pool_scored_categorical` | a model wrote the column, but the evaluator scored it as a closed list |
| `text_not_from_pool`      | the evaluator scored it as free text, but no model wrote it            |

A launch without a plan shows only the evaluator's kind. A column with the route `freetext_llm_pool` links to its pool. The key is the reference digest, the pool store key (`derived.cache_keys.freetext_pools`, else the model URI) and the column.

## Seed sweeps

`GET /api/sweeps` groups the runs that differ only in their seed. Runs belong together when the engine, the generator version, the table names, the rows requested and the parameters without the seed are equal.

- A sweep has two seeds or more, and one run per seed: the newest evaluation of it.
- A run with a `derived` seed, or without parameters, is never in a sweep.
- `generator_config_digest` includes the seed, so each run has its own.
- Two sweeps compare with `compareSweeps`, the rule of the local loop (`scripts/local/sweeps.py`).

## Rules within a row (ADR 0051 D3)

| Metric                     | Value                                                                                 |
| :------------------------- | :------------------------------------------------------------------------------------ |
| `pair.rule_violation_rate` | one row per rule that the source sample obeys: the share of landed rows that break it |
| `table.rule_violation_max` | the worst rule of the table                                                           |

Two rules can share their first two columns, so the key of a row includes `detail.rule_id`. Both `sdfb-eval compare` and the compare route use it. A table whose source obeys no rule has neither metric. A failed sample gives only the second one, not evaluated, with its reason.

## Key checks with nothing to check

`src/applicability.ts` holds two reasons of the evaluator word for word: no primary key declared, and no identity columns declared. A check with exactly one of them reads ["Not applicable"](UX.md#isolated-tables-whole-model-launches). `applicability.test.ts` reads the Python file and fails when the text changes.

## How to add a metric

1. Add the metric to `metrics.yaml`, with its code in the evaluator. For a new scoring rule, add cases to `scripts/gui/export_scoring_golden.py` and run `export_golden_fixtures.py`.
2. Run `npm run contracts:sync` and commit the generated files. The metric gets its type and its (i) text.
3. Add it to `packages/mock/src/evaluate.ts`, with a function of `packages/stats`. A new profile kind also needs a parser in `packages/contracts/src/payloads.ts`. No test fails when a metric is missing from the mock, so check the run view.
4. Check the views. Lists by level and family show a new metric without code. The pairs, privacy and detection panels and the column drawer name their metrics, so add a line there.
5. Run `npm run check`, then both exporters with `--check` from the repository root.

## The concept contract

A concept is the text behind one (i). The type is `Concept` in [`src/concept.ts`](../packages/contracts/src/concept.ts), and the texts are in `src/concepts/`, one file per tab. `apps/web/src/lib/concepts.test.ts` checks these rules:

- An id is unique and starts with a namespace of its file: `core:`, `intro:`, `eval:` (`evaluation.ts`), `rag:`, or `knob:`, `config:` and `stats:` (`config.ts`). `metric:` is for the generated ones.
- `purpose` has two sentences at most.
- Each link is `https`, each formula renders in KaTeX, and each `diagram` exists.

A `diagram` id starts with the folder name, not with the namespace: `evaluation:metric-bar`, `config:dkw-band`.

## Data sources

| Mode             | Set by                                | Reads                                                                                                                                   | Credentials               |
| :--------------- | :------------------------------------ | :-------------------------------------------------------------------------------------------------------------------------------------- | :------------------------ |
| `mock` (default) | `DATA_SOURCE=mock`                    | seeded data from `packages/mock`                                                                                                        | none                      |
| `bigquery`       | `DATA_SOURCE=bigquery`, `GCP_PROJECT` | `synthetic_data_quality.*` and `synthetic_rag.*`, through [named queries](ARCHITECTURE.md#named-queries-appsserversrcqueriesregistryts) | your own, held by the BFF |

## Mock data rules

- The mock is built in memory at startup. Nothing is written to disk.
- Names are invented or from the public thelook data. E-mails end in `example.com`, and no number has 15 or 16 digits.
- `packages/stats` computes each metric from the mock's distributions. Two launches also type a few counts, once: `LAUNCH` in `adjusted.ts` and `duplicateRows` in `forest.ts`.

### The mock world (`packages/mock`)

The mock has 60 evaluations. Use this table to find one that shows a case.

| Evaluations           | Launch                                                                        | What it shows                                                                                         |
| :-------------------- | :---------------------------------------------------------------------------- | :---------------------------------------------------------------------------------------------------- |
| `eval-0001` to `0040` | the storyline, 2026-08-03 to 2026-09-27 (`storyline.ts`)                      | weeks 1–4: a pool of 512 values collapses on `users.city`, and e-mails leak. Weeks 5–8: both are gone |
| `eval-0041`, `0042`   | one launch with seven tables, of which six have adjusted keys (`adjusted.ts`) | each verdict; `0042` points at the wrong job                                                          |
| `eval-0043`           | 112 unrelated tables in 12 batch jobs (`forest.ts`)                           | the tile grid, keys that are not applicable, two real key failures                                    |
| `eval-0044` to `0060` | single tables with 1,000,000 rows (`sweeps.ts`)                               | seed sweeps, four engines, a wrong column kind (`0059`), rules within a row (`0060`)                  |

Cases in the storyline:

| Evaluation             | Case                                                                |
| :--------------------- | :------------------------------------------------------------------ |
| `0003`                 | sampled, on the DirectRunner                                        |
| `0007`, `0030`         | scope notes: `expired`, `contaminated`                              |
| `0014`, `0017`, `0024` | FAILED; PARTIAL (count mismatch); SKIPPED (empty scope)             |
| `0027`                 | PARTIAL: the reference is not verified, so privacy is not evaluated |
| `0028`                 | `freetext_expansion: all`                                           |
| `0032`                 | a table with 200 columns and no relationship model                  |
| `0040`                 | RUNNING, shown as [Stale](UX.md#status-levels-data-source)          |

- **Two versions change,** so runs on each side do not compare: the catalogue at `eval-0011` (0.9.0 to 1.1.0) and the evaluator at `eval-0021` (0.1.0 to 0.2.0).
- **Three invented models** are served only in mock mode: `thelook_demo` (`users`, `orders`, `order_items`, with a documented edge), `adjusted_keys_demo` and `isolated_forest_demo`. They are not in `relationships.json`.
- **Run ids look like the pipeline's:** `<base>-00-users`, and `<base>-bNN-MM-<table>` in a whole-model launch.
- **`eval-0043` was evaluated by `--run_id`,** so its registry row has no job name, region or time window. The mock's job names leave out the suffix that Composer adds.
- **`eval-0039` is the latest finished one** by date, on purpose: the later launches have earlier dates.
