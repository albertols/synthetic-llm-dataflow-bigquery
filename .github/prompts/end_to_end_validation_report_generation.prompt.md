---
mode: agent
description: >
  Generate a Claude-Code-ready end-to-end integration validation report for a
  synthetic-dataflow-bigquery deployment in ANY GCP environment / table.
  Cross-validates the generation-engine output samples against the live source
  + landing BigQuery tables AND against the packages/ engine codebase,
  quantifies duplication / repetition / singularity / sparsity / memorization /
  schema defects, chains a free-text pattern crosscheck + source-vs-synthetic
  statistics diff, traces each finding to concrete engine code, and mines
  Dataflow job metrics + worker logs for execution milestones (startup,
  model / vLLM ignition, embedder load, generation stall, BigQuery load). ADC
  access to the target GCP project is a PREREQUISITE and is verified first.
  Inputs: engine CSVs (under runs/<job_id>/, auto-fetched from
  BigQuery via ADC when a file is missing), project, source/landing/quality
  FQNs, Dataflow job_ids, region, PK + identity columns. Output:
  output/end_to_end_validation_report_YYYY_MM_DD_HH_MM.md +
  the runs/<job_id>/{real,oss}/ bundle (real/ is the canonical,
  duplicate-free artifact set; the parent folder keeps only the sample CSVs).
  Optionally chains /llm_prompt_constraint_recommender at the end to turn the
  free-text evidence into per-column llm_prompt_constraint recommendations.
---

# /end_to_end_validation_report_generation — E2E Engine Validation Report

## Goal

Produce a **complete, concise, Claude-Code-ready**
`output/end_to_end_validation_report_YYYY_MM_DD_HH_MM.md` assessing the state of
the generation engines after a GCP Dataflow deployment. Integrate **three**
evidence sources:

1. **Generated data** — the engine CSV samples (offline, table-agnostic).
2. **Live GCP** — the source + landing BigQuery tables, the
   `synthetic_data_quality` tables, and Dataflow job metrics + worker logs.
3. **The engine codebase** — `packages/` — so every defect is traced to the
   exact file/symbol that causes it and comes with a concrete fix.

This is a **repeated action** run after every deployment. Be deterministic,
show real numbers, never hand-wave, and keep everything **generic**: no table
column names, dataset names, or project ids are hard-coded — they arrive as
inputs.

---

## Inputs (ask the user if not provided; nothing is hard-coded)

| Param | Example | Notes |
|---|---|---|
| `CSVS` | `b1_rag=runs/<JOB_ID>/b1_rag_sample.csv …` | `engine_label=path`, repeatable; sample CSVs live under `runs/<JOB_ID>/`; optional: when omitted (or a file is missing), Step 1.5 fetches the samples from `LANDING_FQN` via ADC |
| `PROJECT` | `my-project-id` | GCP project id |
| `SOURCE_FQN` | `<project>.<dataset>.<TABLE>` | live source table |
| `LANDING_FQN` | `<project>.synthetic_data.<TABLE>` | synthetic landing table |
| `QUALITY_DATASET` | `<project>.synthetic_data_quality` | validation_runs + dlq |
| `SCHEMA` | `config/bq_schema/<dataset>/<TABLE>.schema.json` | BQ schema JSON |
| `REGION` | `europe-west3` | Dataflow region |
| `JOB_IDS` | `2026-…-…` (one per engine run) | Dataflow job ids |
| `PK` | `<PK_COL[,PK_COL2]>` | primary-key column(s) |
| `IDENTITY_COLS` | `<UUID_COL[,…]>` | per-row-unique columns |
| `BATCH_SIZE` | `500` | Beam/RunInference batch size (enables the `equals_batch_size` run-length flag) |
| `RUN_IDS` | `<run_id>` (optional, one per engine run) | scopes `validation_runs`/`dlq` lookups |
| `ENGINE_LABEL=JOB_ID` | `b1_rag=<job_id>` (optional, repeatable) | stamps a readable engine name on the matching Dataflow result |
| `ENGINE_LABEL=RUN_ID` | `b1_rag=<run_id>` (optional, repeatable) | pairs an engine label with its `run_id` so Step 1.5 fetches only that engine's rows from `LANDING_FQN` |
| `RUN_ID_COL` | `run_id` | column in `LANDING_FQN` holding the salted run id; **required** by Step 1.5 whenever any `ENGINE_LABEL=RUN_ID` pair is given — without it the fetch is unfiltered and every engine's CSV would silently contain the same rows despite the per-engine labels |
| `RUN_EVALUATION` | `auto` \| `yes` \| `no` (default `auto`) | Step 3.6: `auto` reads an existing evaluation for `JOB_IDS` and runs one only if the user agrees; `yes` runs one when none exists; `no` skips Step 3.6 |
| `EVALUATION_ID` | `eval-20261005T101500Z-1a2b3c4d` (optional) | an evaluation already stored for the run (`sdfb-eval` prints it first); when given, Step 3.6 reads it instead of looking one up |
| `FREETEXT_COLS` | `COL_A,COL_B,COL_C` | comma-separated free-text/STRING columns for Step 3.5's crosscheck (optional — discovered from the free-text subset found in Steps 2–3 if omitted) |

If a param is unknown, discover it: `SCHEMA`/columns via the schema JSON or
`INFORMATION_SCHEMA`; `LANDING_FQN` via the `synthetic_data` dataset; `JOB_IDS`
from the user; `BATCH_SIZE` from the pipeline launch params (composer DAG /
`public_cloud/deploy/gcp/tiers.yaml`); `RUN_IDS` from `validation_runs` or the pipeline launch
logs; `RUN_ID_COL` from the landing table schema or the pipeline launch params
(the composer/DAG's `run_id` output column — usually named `run_id`);
`FREETEXT_COLS` from the free-text subset discovered in Steps 2–3. If
only one engine was deployed, run the single-engine subset.

**Per-deployment artifact folder**: every deployment's artifacts share one
folder named after the primary Dataflow job id (`<JOB_ID>` = first of
`JOB_IDS`), e.g. `runs/2026-07-09_11_32_56-17188177770294375504/`.
Steps 2–3.5 write their outputs there as **transient working files**; Step 6
folds every one of them into the `real/` + `oss/` bundles and prunes the
parent-level duplicates, so a **finished** deployment folder is exactly:

```
runs/<JOB_ID>/
  <engine>_sample.csv           # one per engine — the ONLY copy (never
                                # duplicated into real/ or oss/)
  real/                         # canonical, verbatim — internal use
    gcp_metrics.json            offline_metrics.json
    stats_diff_metrics.json     freetext_crosscheck_metrics.json
    stats_diff.md               freetext_crosscheck_report.md
    report.md                   mapping.json   # decode key, real/ only
    _full_report.md             # one-file recap: ToC + every .md + ```json annexes
  oss/                          # same artifacts, de-identified, shareable
    gcp_metrics.json            offline_metrics.json
    stats_diff_metrics.json     freetext_crosscheck_metrics.json
    stats_diff.md               freetext_crosscheck_report.md
    report.md                   _full_report.md
```

No metrics JSON or crosscheck/stats markdown may survive at the parent level
once Step 6 has run — `real/` is the single source of truth (the historic
parent-level `e2e_validation_metrics.json`, `e2e_gcp_metrics.json`,
`stats_diff.json` and `freetext_crosscheck_metrics.json` were always
byte-identical to their `real/` twins; that duplication is retired). Only the
report itself stays under `output/`. (Bundles land in the gitignored local
`runs/` dir; a release-cited bundle is promoted to
`docs/releases/<version>/evidence/<JOB_ID>/` — the layout is identical, and it
stays out of the public repo: `scripts/dsg/precheck.py` rejects `**/evidence/**`.)

### Local stack variant (no GCP: emulators and `scripts/local/loop.py`)

A launch on the Apple Silicon local stack
([`docs/LOCAL_STACK.md`](../../docs/LOCAL_STACK.md)) has no Dataflow job, no
region and no Cloud Logging. It has everything else this report reads: a
source and a landing table, `validation_runs`, the DLQ, and the launch's own
log with every `SDFB_MILESTONE` line. The scripts below build their clients
from ADC; `scripts/local/on_emulators.py <script> <its arguments>` runs each
one unchanged against the emulators. Verified on the emulators (2026-12-03):
`e2e_fetch_samples.py`, `e2e_gcp_probe.py`, `freetext_crosscheck.py` and
`source_synthetic_stats_diff.py` complete and read the tables they name.

Use `PROJECT=sdfb-local`, the emulator's datasets (`peek.py tables`), and for
`<JOB_ID>` the launch's run id (`peek.py runs`; a loop run prints it in
`scoreboard.json` → `run_id`): the bundle folder is then `runs/<RUN_ID>/`.

| Step | With GCP | On the local stack |
|---|---|---|
| 0 | ADC, mandatory | skip: `scripts/local/stack.sh status` must show both emulators up, nothing else |
| 1.5 | `e2e_fetch_samples.py` | `on_emulators.py scripts/e2e/e2e_fetch_samples.py --project sdfb-local --landing-fqn <LANDING_FQN> --job-id <RUN_ID> …` |
| 2 | offline, on the CSVs | unchanged. `SCHEMA`: the source table's schema (`peek.py schema <dataset>.<table>`); a public table has no `config/bq_schema/` file |
| 3, BigQuery part | `e2e_gcp_probe.py` | `on_emulators.py scripts/e2e/e2e_gcp_probe.py --project sdfb-local --source-fqn … --landing-fqn … --quality-dataset sdfb-local.synthetic_data_quality --pk <PK> --run-id <RUN_ID> --out …` with **no** `--job-id`: memorization, repetition, the PK analysis and the quality tables are computed; the `dataflow` section stays empty |
| 3, Dataflow part | job metrics, phase markers, worker logs | **not available, say so.** No wall-clock per stage, no vCPU or GPU seconds, no accelerator, no batch re-execution. What replaces the worker logs: the launch log (`runs/local_loop/<RUN>/launch.log`, or the terminal output of `run_local.py`), where the same milestones are printed. `grep -o 'SDFB_MILESTONE name=[a-z_0-9]*' launch.log \| sort \| uniq -c` is the milestone census, and the LLM-lifecycle forensics read `vllm_spawn`, `vllm_ready` or `vllm_reuse`, `freetext_llm_fallback … error=` from it. A local log is never truncated |
| 3.5 | crosscheck, stats diff | `on_emulators.py scripts/e2e/freetext_crosscheck.py …` and `on_emulators.py scripts/e2e/source_synthetic_stats_diff.py …`, same arguments |
| 3.6 | `sdfb-eval --job_id --region` | `uv run python scripts/local/loop.py eval --table <TABLE> --source_dataset <DATASET>` (or `run`, which launches first): the evaluator offline, with the scoreboard's rules and partitions beside it. Read the evaluation with the evaluation prompt's own local variant |
| 4, 5 | defects traced to code; the report | unchanged. Under *Execution* write what a local run cannot measure instead of leaving the section empty |
| 5.5 | relationship card from the launcher log | unchanged: the `relationship_model … sha=` milestone is in the launch log |
| 6 | `e2e_bundle_export.py` | unchanged, with `--job-id <RUN_ID>` |

None of these scripts takes a quantile from SQL, which matters because the
emulator returns `APPROX_QUANTILES` unsorted; they do use `APPROX_TOP_COUNT`,
which it answers. A script that fails there fails on SQL the emulator does not
speak: report the statement, do not work around it by hand. Keep the tables
small enough for the emulator (`docs/LOCAL_STACK.md` §10) and reset it between
long sessions.

---

## Step 0 — PREREQUISITE: verify GCP access (ADC), fail fast otherwise

ADC access to `PROJECT` is **mandatory** — the report is incomplete without the
live BQ + Dataflow sections. Verify first:

```bash
python - <<'PY'
import google.auth, google.auth.transport.requests as t
c,_=google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
c.refresh(t.Request()); print("ADC OK")
PY
```

If this fails, STOP and instruct the user to run (this is a hard requirement):

```bash
gcloud auth application-default login
gcloud auth application-default set-quota-project <PROJECT>
```

Note: the `bq`/`gcloud` CLIs may require interactive re-auth under org policy;
the Python clients use ADC directly, so `scripts/e2e/e2e_gcp_probe.py` drives all
live access (BigQuery client + Dataflow/Logging REST) and sends an
`x-goog-user-project` quota header. Prefer it over the CLIs.

---

## Step 1 — Read the codebase to know EXPECTED behaviour

Read these and summarise what each engine is *designed* to do (ground
"expected vs reality"; verify line refs are still current):

1. `packages/sdfb-beam/src/sdfb_beam/pipeline.py` — DAG wiring, `PipelineConfig`
   (`seed` default), batch specs, the validation-run gate.
2. `packages/sdfb-beam/src/sdfb_beam/dofns/generate.py` — per-batch `seed`
   threading (a hash of the seed, or of the run id, and the batch id),
   engine lifecycle, embedder warm-pull.
3. `packages/sdfb-core/src/sdfb_core/engines/b1_rag/engine.py` +
   `profile.py` — `_mix_seed` (None→fixed default), free-text pool bound,
   column-kind thresholds.
4. `packages/sdfb-core/src/sdfb_core/engines/b2_library/engine.py` +
   `backends.py` + `freetext.py` — empirical sampling, similarity→temperature,
   the `_blend_pools` reference-copy mass, and the LLM-failure fallback to
   observed exemplars (the memorization path).
5. `config/thresholds.yml` — BLOCKER/CRITICAL rules; whether a PK is registered.
6. `composer/synthetic_beam_bigquery.py` (+ `public_cloud/deploy/gcp/tiers.yaml` for personal-GCP runs)
   — the **actual default params** (`num_rows`, `batch_size`, `similarity`,
   `seed`, `client_type`, `gpu`) the runs used. Note the **`gpu` default**:
   a T4 cannot run Gemma 4, so an LLM run on T4 silently falls back to copying
   reference exemplars.
7. `packages/sdfb-core/src/sdfb_core/observability.py` — the `SDFB_MILESTONE
   name=<x> k=v` log-mining contract every worker milestone conforms to.
8. `docs/RUN_PLAYBOOK.md` — the operational run recipe (GPU verdict, run
   matrix, Dataflow options) this report cross-checks against.

Write a short "Expected behaviour" note per engine.

---

## Step 1.5 — Materialize missing sample CSVs from BigQuery (no manual export)

For every engine whose CSV under `runs/<JOB_ID>/` is missing:

```bash
python scripts/e2e/e2e_fetch_samples.py \
  --project <PROJECT> --landing-fqn <LANDING_FQN> --job-id <JOB_ID> \
  --run-id-col <RUN_ID_COL> \
  $(for e in <ENGINE_LABEL=RUN_ID>; do echo --engine-label $e; done) \
  --rows 10000
```

Deterministic (hash-ordered) — re-runs fetch the same rows. `--run-id-col` is
**mandatory** whenever any `--engine-label` pairs a label with a `run_id` —
omitting it means every engine's CSV would come back unfiltered (the same
rows for every engine label); the script now refuses to run in that
configuration rather than silently producing misleading per-engine samples.
Only stop if the fetch itself fails; never hand-copy CSVs again.

---

## Step 2 — Offline data analysis (table-agnostic)

```bash
python scripts/e2e/e2e_validation_analysis.py \
  $(for c in <CSVS>; do echo --csv $c; done) \
  --schema <SCHEMA> --pk <PK> --identity-cols <IDENTITY_COLS> \
  --batch-size <BATCH_SIZE> \
  --out runs/<JOB_ID>/e2e_validation_metrics.json
```

Per engine it computes: full-row duplicate ratio + distinct rows; **REPETITION**
(per-column top-value share + PK run-length histogram — runs equal to the batch
size ⇒ batch replay); **SINGULARITY** (constant / near-constant columns);
**SPARSITY** (null / zero / date-sentinel fractions); identity-column
uniqueness; integer type conformance; and cross-sample Jaccard overlap. Pull
the headline numbers from the JSON — never eyeball the CSV.

---

## Step 3 — Live GCP cross-validation + Dataflow observability

```bash
python scripts/e2e/e2e_gcp_probe.py \
  --project <PROJECT> \
  --source-fqn <SOURCE_FQN> --landing-fqn <LANDING_FQN> \
  --quality-dataset <QUALITY_DATASET> \
  --region <REGION> --pk <PK> \
  $(for j in <JOB_IDS>; do echo --job-id $j; done) \
  $(for r in <RUN_IDS>; do echo --run-id $r; done) \
  $(for e in <ENGINE_LABEL=JOB_ID>; do echo --engine-label $e; done) \
  --out runs/<JOB_ID>/e2e_gcp_metrics.json
```

`--run-id` (repeatable) scopes the `validation_runs`/`dlq` query to this
deployment's runs; `--engine-label label=job_id` (repeatable) stamps a
human-readable engine name onto the matching Dataflow result so Step 5's
scorecard doesn't have to cross-reference job ids by hand.

It uses ADC to compute, generically (schema introspected from
`INFORMATION_SCHEMA`, no column names hard-coded):

- **Memorization** — per column, `copy_ratio` = fraction of landing values that
  already exist in the source column (+ `novelty_ratio`, `source_distinct`).
  Flag `copy_ratio≈1.0` on identity / PK / free-text columns as a **privacy
  leak** (real values emitted).
- **Repetition / singularity / sparsity vs source** — `top_value_share`,
  `is_constant`, `null_fraction`, `zero_fraction`; PK distinct/dup/max-repeat.
- **Quality tables** — `validation_runs` (status, `observed_blocker_ratio`,
  `model_uri`) and `dlq` rule counts.
- **Dataflow per job** — wall-clock `execution_seconds`; accelerator (**check
  for T4 vs L4**); resource totals (`TotalVcpuTime`, `TotalGpuTime`,
  `TotalMemoryUsage`); custom counters (`generation.yielded`,
  `validation.pydantic_valid`); job-message **phase markers** (launcher →
  workers-ready → cleanup) + dominant fused stage; and **worker-log engine
  milestones**: setup packages, **embedder warm-pull + load time**, **model
  weights loading**, **vLLM ignition**, **b2 fit** (for every b2 table
  unless the configuration's `generation.b2_backend` is `empirical`:
  `b2_backend_fitted backend=… seconds=…` per table and process;
  `b2_backend_fallback reason=…` means the table was generated by the
  empirical draws, whatever was asked), FAISS load, and the
  **generation-stall max seconds** (read it as the longest
  `DoFn.setup()` / bundle-processor-creation stall, NOT a batch stall:
  the probe mines Beam's "Bundle processor … has been creating for at
  least N seconds" WARNING, whose traceback names the setup frame —
  on the 2026-08-29 R6 cold run it was `_fetch_identifier_domains`
  paging 944k source values, ADR 0034) — with chronological durations between them,
  plus the worker image package versions (vllm/torch/transformers/faiss/sdgx).
- **Batch ledger** — `engine_milestones.batch_ledger` per table: `batches`,
  `reexecuted_batches` (a `keys_digest` or `batch_id` seen under more than
  one `attempt=`), `unfinished_attempts` (a `batch_start` with no
  `batch_done` for its attempt), and `keys_once`/`rows_once` next to the raw
  sums. Dataflow re-executes a fused stage after a lease loss, so the raw
  sums can exceed the parent's key count while the landed counts stay
  exact; quote the `*_once` figures and report re-execution as an
  infrastructure finding, never as over-generation. `truncated: true` means
  the probe stopped paging and every ledger figure is partial.

### LLM-lifecycle forensics (mandatory)

For every run under test, extract and report:

1. **The `error=` field of every `freetext_llm_fallback` milestone** — the
   exception class name is logged (`error=RuntimeError`, `error=TimeoutError`,
   …). Never report a fallback without its error type; the 2026-07-10 cycle
   burned three runs because the truncated milestone hid
   `error=RuntimeError` (= client setup never ran).
2. **Presence/absence of the client lifecycle milestones**, in order:
   `model_client_setup_start` → `model_pull_start` → `model_pull_done` →
   `vllm_spawn` → `vllm_ready` → `model_client_setup_done`. Absence of
   `vllm_ready` means NO LLM inference happened — do not infer LLM activity
   from TotalGpuTime (GPU seconds accrue while allocated, even idle).
3. **B.1 phase timings** from `b1_embed_done` (with `rows=`),
   `b1_index_built`, `b1_pools_built` — attribute setup wall-time to the
   correct phase instead of "FAISS build".
4. **Effective launch parameters from the Dataflow job's `parameters` dict**
   (job describe), not from DAG defaults — include `reference_rows_limit`,
   `pk_cols`, `identity_cols`, `seed`, and the salted `run_id`.

Milestones from images built on the `SDFB_MILESTONE` contract
(`sdfb_core/observability.py`) arrive pre-parsed as `sdfb.<name>` keys (e.g.
`sdfb.batch_start`, `sdfb.freetext_llm_fallback`) — the legacy wording regexes
above only matter for jobs from a pre-contract image. Prefer the `sdfb.*` keys
when both are present.

Note which engine's data the landing table currently holds (match on
`IDENTITY_COLS` distinct count) and say so.

---

## Step 3.5 — Free-text crosscheck + source-vs-synthetic stats diff (mandatory)

Chain the free-text pattern crosscheck (its own prompt:
`freetext_crosscheck_report_generation.prompt.md`) and the stats diff — both
write into the per-deployment folder when run from E2E:

```bash
python scripts/e2e/freetext_crosscheck.py \
  --source-fqn <SOURCE_FQN> --synthetic-fqn <LANDING_FQN> \
  --columns "<FREETEXT_COLS>" \
  --out-json runs/<JOB_ID>/freetext_crosscheck_metrics.json \
  --out-md   runs/<JOB_ID>/freetext_crosscheck_report.md

python scripts/e2e/source_synthetic_stats_diff.py \
  --source-fqn <SOURCE_FQN> --synthetic-fqn <LANDING_FQN> --project <PROJECT> \
  --out-json runs/<JOB_ID>/stats_diff.json \
  --out-md   runs/<JOB_ID>/stats_diff.md
```

`FREETEXT_COLS` defaults to the free-text subset discovered in Steps 2–3.

These parent-level outputs (like the Step 2/3 metrics JSONs) are **working
files**: Step 6 folds them into `real/` + `oss/` and prunes them.

---

## Step 3.6 — Statistical evaluation (OPTIONAL)

Skip when `RUN_EVALUATION=no`. The standalone evaluator
([ADR 0041](../../docs/adr/0041-evaluation-standalone-package.md),
[`packages/sdfb-evaluation/README.md`](../../packages/sdfb-evaluation/README.md))
scores the landed tables against the full source, per column, pair, table and
edge. **It has not yet run on Google Cloud**: if a command below fails for a
reason that looks like the first real run (a permission, a scope that cannot
be placed, an unbuilt image), say so in the report instead of working around
it. Do not use it as a gate on this validation; it is an input to Steps 4-5.

1. **Look for an existing evaluation** of each job in `JOB_IDS` (read-only):

   ```sql
   SELECT evaluation_id, status, recorded_at
   FROM `<QUALITY_DATASET>.evaluation_latest_per_job`
   WHERE generation_job_id = '<JOB_ID>'
   ```

   (`QUALITY_DATASET` is `<project>.synthetic_data_quality`.) Use the
   `EVALUATION_ID` input instead when it was given.

2. **If absent and the user agrees** (with `RUN_EVALUATION=auto`, ask first; `yes` is the user's standing agreement and waives the question, `no` never reaches this point. It bills BigQuery bytes, and
   it must happen before the source's and landing table's time-travel window
   closes), run it, plan first:

   ```bash
   uv run --project packages/sdfb-evaluation sdfb-eval plan --dry_run \
     --project <PROJECT> --region <REGION> --job_id <JOB_ID>
   uv run --project packages/sdfb-evaluation sdfb-eval run --runner DirectRunner --mode sampled \
     --project <PROJECT> --region <REGION> --job_id <JOB_ID>
   ```

   `--runner DirectRunner` runs on this machine (Beam's in-process runner, not
   Prism). Exit codes: 0 finished, 1 the optional `--fail_on` gate (not used
   here), 2 a usage error with nothing started, 3 the evaluation failed. A
   failed evaluation does not change the generation run's verdict.

3. **Export the evaluation** next to the other working files:

   ```bash
   uv run --project packages/sdfb-evaluation sdfb-eval report --project <PROJECT> \
     --evaluation_id <EVALUATION_ID> --format json --out runs/<JOB_ID>/evaluation_metrics.json
   uv run --project packages/sdfb-evaluation sdfb-eval report --project <PROJECT> \
     --evaluation_id <EVALUATION_ID> --format md --out runs/<JOB_ID>/evaluation_report.md
   ```

   **Single-table bundles only.** The bundle exporter of Step 6 aliases one
   table; it refuses an evaluation export that names another (a relational
   launch) rather than write those names into `oss/`. For such an
   evaluation, and for an assessment across levels, tables or runs, use
   [`/end_to_end_evaluation_report_generation`](end_to_end_evaluation_report_generation.prompt.md):
   its digest is aliased for every table from the same registry, so the two
   `oss/` bundles line up by table, column and job id.

4. **How to read it** (per metric row, never as a verdict on the data):
   - The run `status` describes the evaluation (`SUCCEEDED`, `PARTIAL`, ...);
     a `PARTIAL` or `SKIPPED` run says which table or block was not evaluated:
     report that as a gap.
   - **Baseline.** Each fidelity row's `baseline_value` is what a perfect copy
     of the reference sample would score; judge `value` against it.
   - **Noise floor.** A row is `WARN`/`FAIL` only when its value crosses the
     threshold and exceeds its noise floor; no p-values.
   - **Lifts** (`row.memorization_lift`, `row.exposure_lift`, value lifts):
     matches to the reference sample over matches to the holdout, 1 is chance,
     and status reads the **CI lower bound**. DCR/NNDR and the holdout share
     are risk indicators, not guarantees.
   - Compare with Step 3.5's numbers where both exist; a disagreement is a
     finding to trace, not to average.

---

## Step 4 — Diagnose defects and trace each to code

For every anomaly: **evidence → root cause (file:symbol) → fix**. Check for:

- **Block-replay duplication**: seed replay is fixed by
  `derive_batch_seed(run_id, batch_id)` (`sdfb_core/seeding.py`) — if PK
  run-lengths still equal the batch size (`equals_batch_size` in the offline
  metrics), check the `sdfb.batch_start` seeds in the worker logs for repeats
  across batches rather than assuming a constant-seed regression.
- **Memorization / privacy leak**: `copy_ratio≈1.0` on non-numeric columns,
  especially identity/PK. Cross-check the **GPU** — a T4 run means Gemma 4 never
  loaded and free text is 100 % reference-copied via the exemplar fallback.
- **Silent LLM fallback**: check the `sdfb.freetext_llm_fallback` milestone
  count — any occurrence means the LLM contributed nothing for that column on
  that batch (copied an observed exemplar instead); a nonzero count on a run
  that claims LLM generation is itself a finding.
- **GPU/dtype guard regression**: a `vllm_error` / `ModelGpuIncompatibleError`
  worker-log line means the job **should have died** at vLLM init
  (bf16-vs-Turing mismatch). If the job instead shows `validation_runs.status
  = PASSED`, the guard in `sdfb_beam/handlers/vllm_client.py` regressed —
  treat this as a BLOCKER-severity finding, not a perf note.
- **Gate blind spots**: duplication / memorization not scored; PK not registered
  so `pk.duplicate` never fires; runs `PASSED` despite the above.
- **Perf**: unnecessary embedder warm-pull for the library engine; long
  generation stall; startup-bound wall time.
- **Wave-4 metric keys (ADR 0026/0027)** — read them before calling a
  shape defect: crosscheck `diff.shape_head_tv` (total variation over the
  NAMED head shapes, long tail grouped — THE mass metric;
  recall/precision are presence-only and score 1.0 on an inverted
  marginal, and the raw `shape_mass_tv` saturates at ~1.0 on
  near-unique-mask columns even for a perfect generator) and
  `missing_shapes_below_floor`; `freetext.copy_fraction` rows tagged
  `exempt: numeric_domain` PASS by design (numeric privacy is
  `memorization_flags`' job); the probe's `pool_ladder` maps
  `freetext_pool_*` milestones per column — attribute stalls to a column
  from it, never from first-occurrence timestamps. On near-unique-mask
  identifier columns (UUID-class), NOVEL masks are correct post-ADR-0026
  (tail bucket); judge them by `shape_head_tv`, alphabet, literal
  prefixes and novelty — never by exact-mask recall.
- **Build + propagation forensics (ADR 0027)** — BEFORE attributing any
  cross-run delta: compare the two runs' `build_info commit=` milestones
  (a behavior change between builds is deterministic, not
  "non-determinism" or "sampling variance" — the 2026-08-21 cycle
  mis-filed both). DDL is LIVE-FIRST and steering metadata is
  TARGET-ONLY (ADR 0027 D2): `ddl_live_extracted` +
  `target_metadata_overlaid constraint_columns=N` means the LANDING
  table's constraint/contract edits reached this launch;
  `target_metadata_unavailable` means the run generated with NO
  constraints (check the landing table exists and carries the
  descriptions — the source table's descriptions are stripped by design
  and are never the explanation for anything). An
  `ddl_live_extract_failed` → `ddl_loaded_from_uri fallback=True` launch
  ran OFFLINE on the (possibly stale) pin — zero
  `prompt_constraints_found` on such a run is the pin's staleness, not a
  code defect. `ddl_pin_drift` alone is housekeeping (the offline
  fallback is stale), not a defect in THIS run.
  `llm_route_unused` + `freetext_pool_skipped_expandable` on every
  column means vLLM was never needed — by design, with the GPU idle: a
  cost note (recommend a CPU-only rerun), never a lifecycle failure.
  `freetext_pool_binary_fallback` is the by-design COL_048-class route.

> **Pull fidelity/privacy from Step 3.6 when present.** This step
> hand-computes fidelity from the offline CSV (Step 2) and live BQ (Step 3).
> When Step 3.6 produced `runs/<JOB_ID>/evaluation_metrics.json`, take the
> fidelity, privacy, integrity and diversity numbers from it (with their
> baselines, noise floors and lifts) instead of recomputing them, and cite the
> metric id (for example `column.ks`) in the finding. When Step 3.6 was
> skipped or failed, keep the hand-computed numbers and say so.

---

## Step 5 — Write the report

Create `output/end_to_end_validation_report_YYYY_MM_DD_HH_MM.md`
(`date +%Y_%m_%d_%H_%M`). Sections, in order:

0. **Runs under test** — engine / CSV / rows / job_id / wall time / launch
   params + which engine the landing table holds + caller identity.
1. **Executive verdict** — side-by-side scorecard 🟢/🟡/🔴 + a 3-point bottom line.
2. **Per-engine findings** — evidence tables from Steps 2–3.
3. **Memorization** — the source-copy table (copy_ratio) + the GPU/LLM-fallback
   root cause + fixes.
3.5. **Source vs synthetic statistics** — stats-diff + crosscheck headline
   numbers, each finding traced to a generation code area, feeding the
   backlog.
3.6. **Statistical evaluation** — only when Step 3.6 ran: the evaluation
   id and its run status, the failing metrics (value, baseline, noise floor,
   lift lower bound) each traced to a generation code area, and any table or
   block the evaluation did not cover. Say plainly that the evaluator has not
   yet run on Google Cloud when this is its first real run.
4. **Schema, gates & quality tables** — conformance, gate blind spots, `validation_runs`/`dlq`.
5. **Dataflow execution insights** — per-job phase timings, engine milestones,
   resource/GPU seconds, and cost/value commentary.
6. **Reproduce** — the exact commands, in order (incl. the ADC login).
7. **Prioritized backlog** — severity-ranked, area-tagged, one-line fix + §ref.

Rules: relative links; every claim backed by a JSON number or a `file:symbol`
code ref; keep it tight; no dashboards / Vertex / external LLM suggestions
(out of scope per `CLAUDE.md`).

---

## Step 5.5 — FK-model diagram (recycled, never redrawn)

Every launcher/worker log carries the run's relationship model in ONE
`SDFB_MILESTONE name=relationship_model … sha=<sha>` entry (ADR 0032):
a glanceable card (model name, the `config/relationships/` FILE it
came from, tables with `pk(...)`/`identity(...)`, generation waves, and
every edge as `-->` enforced / `..>` documented / `[DISABLED — detached]`).
No log carries mermaid any more (2026-09-10): launcher and worker entries
are the pipe/arrow card only. The diagram source comes from
`scripts/relationships/card.py --table <T> --mermaid` (same registry, same
sha), never from a log. The worker adds one single-line
`relational_e2e` (landing table, PK, identity, edge + clause counts) and
one single-line `relational_fk_edge` per edge (parent-landing FQN,
`key_tuples=`, `active=`). The report MUST show the model visually, and
MUST NOT spend tokens re-deriving it:

1. Grep the launcher log (or `runs/fk_models/`) for `relationship_model`
   and note its `sha=<sha>`.
2. If `runs/fk_models/<sha>.mmd` exists → embed that file's
   content VERBATIM as a ```mermaid block in report.md §0 (run under
   test). Do not redraw, restyle, or re-label it.
3. If it does not exist → run `scripts/relationships/card.py --table <T>
   --mermaid` (with the launch's model files) and write its output into
   `runs/fk_models/<sha>.mmd` (create the dir if needed),
   then embed it. The next report with the same model reuses it for free.
4. Aliases: the diagram in `oss/` must use the registry aliases
   (`A_TABLE`…), never real table names — the rendered mermaid uses
   real FQNs, so run it through the same redaction as every other doc
   (the exporter does this for `--doc`-registered files automatically;
   an fk_model block inside report.md is redacted with the report).
5. `fk_generation_mode` states whether the run was `relational` or
   `isolated` — say which in §0, and if `isolated` with declared edges,
   flag referential integrity as UNVERIFIED (the 2026-08-21 lesson: "0
   orphans" from an inactive FK is not a pass).
6. **Enforcement is a CONFIG fact, never an inference** (ADR 0032).
   The `relationship_model` card carries `enforced=` / `documented=` /
   `enabled=` and the model FILE; `fk_key_pool_bound` (worker) carries
   the per-edge `key_tuples` + `weighting`. Report exactly what those
   say. Do NOT explain an unenforced edge as the engine "refusing" or
   "deciding" anything — `enforced: false` and `enabled: false` are
   written by whoever edited `config/relationships/<model>.yaml`, and
   composite `ref_cols` need NOT be the parent's full PK (the pool is
   `DISTINCT` over exactly those columns). The 2026-08-23 report got
   this backwards; the fix is a one-line edit in the model file, which
   the card names.
7. Referential integrity has a rule now: `fk.orphan` (BLOCKER,
   threshold 0) — rows that LANDED referencing a parent tuple that does
   not exist; the draw is joint by construction, so any non-zero count
   is a generator regression. Quote its `validation_runs.dlq_by_rule`
   count. A run with 0 enforced edges has NO orphan measurement — say
   "not verified", never "passed". A second rule sits next to it:
   `fk.unmatched` (ADR 0037 ruling B) — rows NEVER GENERATED because a
   driving key's shared value had no candidate in a `conditional`
   parent and that edge's remaining columns are not all NULLABLE, so
   the key was dropped before generation (weighted by its expected
   rows). Unlike `fk.orphan` it is an INPUT fact — expected exactly when
   the source genuinely lacks that branch — so report it with the
   `fanout / keys_unmatched` counter (keys, not rows) beside it, and
   never fold it into the orphan narrative.
8. **Driven fan-out (ADR 0036).** A table generated from its parent's
   landed keys (not a random FK-pool draw) reads through three
   milestones instead of `fk_key_pool_bound`: `fk_edge_role
   edge=(cols)->ref role=driving|implied|external` names which edge the
   child generates FROM (report the driving edge; an implied edge is
   satisfied by construction, not measured); `fk_fanout_measured edge=
   parents= children= mean= p50= p95= max= zero_share= source=` is the
   SOURCE ratio the child is expected to reproduce (`source=cache` means
   this launch reused a prior scan — say so, it is not a fresh
   measurement); `relational_single_job rows_detail=<name>:<rows>,…` is
   the derived row count per driven table — report it next to
   `--num_rows`, which only ever applies to roots. A driven table's
   PK-completing cells are drawn without replacement, so its PK is
   unique BY CONSTRUCTION: `pk.duplicate > 0` (or non-zero
   `validation_runs.dlq_by_rule`) on a driven child is a **generator
   regression**, never a tolerance — report it exactly the way `fk.orphan`
   (a landed row with no parent; never expected) is reported for a
   side-input edge, and keep both distinct from `fk.unmatched` (a row
   never generated because the conditional parent had no candidate;
   expected when the source lacks that branch) — not folded into ordinary
   `pk.duplicate` commentary about random draws. A driven child usually
   runs `--driven_uniqueness_mode=streaming`, which MEASURES both
   `row.duplicate` and `pk.duplicate` on digest branches without
   diverting anything to the DLQ — so on such a table the rule counts are
   measurements of what LANDED, and a byte-identical row is counted under
   both rules (an upper bound; never subtract one from the other). Always
   corroborate with the RUN_PLAYBOOK §9b independent PK query
   (`GROUP BY <pk cols> HAVING COUNT(*) > 1` on the landing table,
   expected 0): the two disagreeing is itself the finding — a 0 in
   `validation_runs` next to a non-zero query result is a measurement
   wiring defect, not a clean run. Also read `fanout / keys_dropped_null`
   (Beam counter): non-zero means parent key tuples were discarded for a
   NULL join-key column, so the child's landed row count is below the
   derived expectation by that many parents' worth of children.

## Step 6 — Export a shareable bundle (internal `real/` + de-identified `oss/`) and prune the duplicates

The report + metrics + sample CSVs contain the real project / dataset / table
/ column names and sampled data values. Fold **everything** (four metrics
JSONs, both crosscheck/stats markdown reports, the report, and the optional
evaluation pair of Step 3.6) into the two
sibling folders with `scripts/e2e/e2e_bundle_export.py` (generic — the
mapping is derived from the artifacts, so it works for any table /
environment):

```bash
python scripts/e2e/e2e_bundle_export.py \
  --metrics gcp=runs/<JOB_ID>/e2e_gcp_metrics.json \
  --metrics offline=runs/<JOB_ID>/e2e_validation_metrics.json \
  --metrics stats_diff=runs/<JOB_ID>/stats_diff.json \
  --metrics freetext_crosscheck=runs/<JOB_ID>/freetext_crosscheck_metrics.json \
  --doc stats_diff=runs/<JOB_ID>/stats_diff.md \
  --doc freetext_crosscheck_report=runs/<JOB_ID>/freetext_crosscheck_report.md \
  --metrics evaluation=runs/<JOB_ID>/evaluation_metrics.json \
  --doc evaluation_report=runs/<JOB_ID>/evaluation_report.md \
  $(for c in <CSVS>; do echo --csv $c; done) \
  --report output/end_to_end_validation_report_YYYY_MM_DD_HH_MM.md \
  --out-root runs \
  --history-mappings runs/history_mappings_replacement.json \
  --history-table-fqn <REAL_SOURCE_FQN> \
  --no-redact-values \
  --prune-inputs
  # writes runs/<JOB_ID>/{real,oss}/ and, after a CLEAN leak
  # scan, deletes the parent-level metrics/markdown duplicates it ingested
```

The `--metrics` labels name the `real/`+`oss/` files (`gcp=` →
`gcp_metrics.json`, `offline=` → `offline_metrics.json`, `stats_diff=` →
`stats_diff_metrics.json` …) — keep all four labels exactly as above (the `evaluation` label of Step 3.6 is a fifth, optional one) or the
release pipeline's artifact discovery will not find them. The two `evaluation` lines are optional: add them only when Step 3.6 produced both
files for a single-table evaluation (the exporter copies and redacts extra labels, and refuses an export that names a table it cannot alias). `--doc` moves the
markdown reports: verbatim into `real/<label>.md`, redacted into
`oss/<label>.md` (`stats_diff=` → `stats_diff.md`,
`freetext_crosscheck_report=` → `freetext_crosscheck_report.md`,
`evaluation_report=` → `evaluation_report.md`; `evaluation=` → `evaluation_metrics.json`).

`--csv` **registers** each sample CSV's header + values in the redaction
mapping (so the report/doc redaction stays complete) but the CSV is **not**
copied into `real/` or `oss/` — the parent-level CSV is the single copy, and
`--prune-inputs` never touches it (nor the report under `output/`).

The bundle folder name defaults to the first Dataflow job id in the gcp
metrics (`--job-id` overrides), so everything for one deployment sits under
`runs/<JOB_ID>/` next to the sample CSVs.

- `real/` — verbatim `*_metrics.json` + `stats_diff.md` +
  `freetext_crosscheck_report.md` + `report.md` for internal use. With
  `--history-mappings` (the default workflow, ADR 0029) NO per-job
  `mapping.json` is written: the persistent
  `runs/history_mappings_replacement.json` registry is the
  single decode key — a real table keeps its letter prefix (`A_TABLE`,
  `B_TABLE`, … `AA_TABLE` past Z, first-arrival order) and every column
  its `<PREFIX>_COL_NNN` alias (DDL order) across ALL runs. The registry
  is LOCAL-ONLY (never committed, never bundled), exactly like `real/`.
  Legacy bundles that predate the registry keep their `mapping.json`.
- `oss/` — the same artifacts with IDENTIFIERS (project/dataset/table/bucket/
  caller email/reference digests/file paths), COLUMN NAMES
  (registry aliases `<PREFIX>_COL_NNN` when `--history-mappings` is used —
  stable across runs; legacy `COL_NNN`/`PK_COL`/`ID_COL` otherwise), and
  DATA VALUES (`VAL_NNNN`)
  deterministically redacted. A generic email regex catches any caller PII even
  when the metrics captured it as `unknown`. **Dataflow job ids and job names
  are kept as-is** (never redacted) — they name the bundle folder and keep the
  oss/ artifacts correlatable with the job.

Metadata (project / dataset / table / column names + identifiers) is **always**
hidden. Data-value redaction is toggleable: pass `--no-redact-values` to keep
the real dev data-sample values in `oss/` (e.g. when the source is non-sensitive
dev data) — metadata stays hidden either way. Default is to redact values.

The tool runs a **leak scan** over `oss/` and exits non-zero if any real token
survived — the export is only shareable when it prints `leak scan: clean ✅`.
Hand the OSS team the `oss/` folder + the `scripts/e2e/` toolchain; keep
`real/` local.

Finally, recompile each bundle into its one-file recap (`_full_report.md`:
ToC at the top, every `.md` verbatim as a section, every metrics `.json`
embedded as a ```json annex — `mapping.json` excluded by design; the
individual files stay canonical):

```bash
python scripts/e2e/build_full_report.py \
  --dir runs/<JOB_ID>/real \
  --dir runs/<JOB_ID>/oss
```

When the recap must travel light (agent context, chat paste), regenerate
with `--annexes list` instead of hand-trimming: the ToC then names each
metrics file with its size and no anchors are promised that the file does
not carry (the 2026-08-11 R1 recaps were trimmed by hand and shipped a ToC
pointing at four missing annexes).

The recap is discovery-based (future `.md`/`.json` artifacts join
automatically) and idempotent — Step 8's recommender re-runs it after
landing its recommendations so they fold in.

---

## Step 7 — Verify

1. Report opens; relative links resolve.
2. Every headline number matches `real/offline_metrics.json` /
   `real/gcp_metrics.json` / `real/stats_diff_metrics.json` /
   `real/freetext_crosscheck_metrics.json`.
3. Each defect has a code-level root cause + fix.
4. The bundle export printed `leak scan: clean ✅` and `oss/` is free of the
   real project / dataset / table / column names (Dataflow job ids and job
   names are the deliberate exception — they stay verbatim).
5. `runs/<JOB_ID>/` matches the finished-folder tree exactly:
   the sample CSVs at the parent level, `real/` with the four metrics JSONs (plus `evaluation_metrics.json` and `evaluation_report.md` when Step 3.6 ran) +
   `stats_diff.md` + `freetext_crosscheck_report.md` + `report.md` +
   `mapping.json` + `_full_report.md`, and `oss/` with the same set minus
   `mapping.json`. Each `_full_report.md` opens with a ToC that lists every
   sibling `.md` and `.json` (and never `mapping.json`).
6. **No parent-level duplicates survive**: `e2e_validation_metrics.json`,
   `e2e_gcp_metrics.json`, `stats_diff.json`/`.md`,
   `freetext_crosscheck_metrics.json`/`_report.md` are gone from the parent
   (pruned by Step 6) and no `*_sample.csv` exists inside `real/` or `oss/`.
7. When Step 3.6 ran: `real/evaluation_metrics.json` and `real/evaluation_report.md` exist, `oss/` carries the redacted pair, the parent-level copies were pruned, and every evaluation number quoted in the report matches `real/evaluation_metrics.json`.
8. Print a one-line summary: report path + the single most important finding.

---

## Step 8 — OPTIONAL: chain the prompt-constraint recommender

When the free-text evidence shows steerable gaps — `shape_recall < 0.9`,
spurious shapes, prefix/affix loss, vocabulary or locale drift, or a column
stuck on the wrong route — offer the user to chain
`llm_prompt_constraint_recommender.prompt.md` (ask; it edits schema files):

```
/llm_prompt_constraint_recommender JOB_ID=<JOB_ID> \
  SCHEMA=<SCHEMA> SOURCE_FQN=<SOURCE_FQN>
```

It reads this deployment's `runs/<JOB_ID>/real/` evidence
(crosscheck, stats diff, offline + GCP metrics, reports) and writes
evidence-backed `{"llm_prompt_constraint": …}` objects into the schema
file's column descriptions (DDL_CONTRACT_GUIDE §4 / ADR 0024), so the next
run's pool prompts + guided decoding close the observed gaps. It lands
`real/prompt_constraint_recommendations.md` plus a de-identified
`oss/prompt_constraint_recommendations.md` twin (standard `mapping.json`
replacements via `scripts/e2e/redact_doc.py`, leak-scanned) — the twin is
the shareable, agnostic version of the recommendations — and then re-runs
`build_full_report.py` on both bundles so each `_full_report.md` recap folds
the recommendations in. Skip the step when Step 3.5 shows no free-text
finding worth steering.

---

## Consistency rules (always enforce)

- **ADC access is a prerequisite** (Step 0). If missing, stop with the exact
  `gcloud auth application-default …` commands — never fabricate live results.
- **Numbers come from the analyzer/probe JSON**, never from eyeballing a CSV.
- **Every defect traces to `packages/` code** (file + symbol).
- **Generic always**: table columns, datasets, project ids arrive as inputs;
  the scripts introspect the schema — nothing is hard-coded.
- **De-identify before sharing**: never hand the OSS team `output/` or `real/`;
  share only the `oss/` bundle after the leak scan passes (Step 6).
- **Expected-vs-reality** framing throughout.
- Report filename is always `end_to_end_validation_report_YYYY_MM_DD_HH_MM.md`
  under `output/`.
- **Per-deployment artifacts live under `runs/<JOB_ID>/`** — the
  sample CSVs at the parent level plus the `real/` + `oss/` bundles holding
  everything else (four metrics JSONs, crosscheck + stats-diff markdown,
  report, mapping). Parent-level metrics/markdown files are working copies
  that Step 6 prunes; **never leave a duplicate behind, never copy a CSV into
  a bundle**.
- **Dataflow job ids and job names are never redacted** — they stay verbatim
  in the `oss/` bundle.
