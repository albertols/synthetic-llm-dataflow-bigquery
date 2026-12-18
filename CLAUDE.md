# synthetic-dataflow-bigquery — Claude Code project context

> **Always-loaded.** Keep tight. Detailed recipes live in `.claude/skills/`; specialized work belongs to sub-agents in `.claude/agents/`. Locked decisions live in [`docs/adr/`](docs/adr/README.md).

## Mission

Generate fictitious-but-realistic synthetic rows for a target BigQuery table, driven by its DDL plus a live reference sample. Pipeline runs on Apache Beam (Python SDK) on Google Cloud Dataflow with L4 GPU workers; LLM inference happens **inside** the DAG: the generation `DoFn`'s engine calls a `ModelClient` that owns a vLLM server on the worker — O(1) calls per run, so this is deliberately **not** `RunInference` with a `ModelHandler` (ADR 0014). Two engines coexist behind one interface: B.1 (RAG) and B.2 (library-wrapper). A third is opt-in: `b5_nemo_safe_synthesizer` (ADR 0054), where NVIDIA NeMo Safe Synthesizer fine-tunes the launch's base model once per table in a fit stage of the DAG and the same vLLM server writes the rows through that adapter.

## Hard constraints — do not violate without explicit user confirmation

1. **No Vertex AI in the serving path.** Everything LLM happens inside Beam DoFns. If a design step is reaching for Vertex, stop and propose a self-hosted alternative on L4 workers.
2. **No HuggingFace Hub at runtime.** Weights live in `gs://{bucket}/synthetic/models/{family}/{model}/{version}/`, pulled once on the M4. The `transformers` / `safetensors` libraries are fine as file-format readers — never call `from_pretrained("org/repo")` against the Hub. `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` are set in the GPU container.
3. **No Dataplex, no Looker/Looker Studio, no managed dashboard services.** A self-hosted GUI (`gui/`, ADR 0042) may read the project's BigQuery tables read-only. Validation results land in BigQuery `synthetic_data_quality.*` tables and GCS HTML/JSON artifacts only. Do not propose managed dashboards or DQ scans.
4. **No external LLM APIs.** GPT / Claude / Grok / Deepseek API calls violate the self-hosting contract. Off-pipeline benchmarking scripts are M2+ and out of M1 scope.
5. **Relational generation is SHIPPED — this constraint is retired (v0.3.0).** A launch generates a whole connected component of `config/relationships/*.yaml` in ONE job: children are generated from their parent's landed keys, so ratio, PK uniqueness and referential integrity hold by construction (ADR 0036). A child may have several parents — star, diamond, tree, forest, 1:1 chain, arbitrary FK graph (ADR 0037). When measuring the source proves the declared model wrong, the launch adjusts the model, says so, and carries on (ADR 0038). The relationship model is the ONLY source of relational structure; table descriptions are never read for it.

Locked rationale: [ADR 0001](docs/adr/0001-no-managed-gcp-services.md) (no managed GCP services), [ADR 0011](docs/adr/0011-adopt-beam-vllm-model-handler.md) / [ADR 0014](docs/adr/0014-vllm-model-client-owns-server.md) (self-hosted vLLM inside the DAG) and [ADR 0042](docs/adr/0042-self-hosted-platform-gui.md) (a self-hosted GUI; managed dashboards stay out). The local stack ([ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md)) keeps all four: its server is local and offline, its weights are a one-off setup download, and its emulators are development tools, not services.

## Hardware split

- **Any laptop** (no GPU, no GCP access): pure-Python work — `sdfb-core`, fake handlers, fixtures, unit tests, DirectRunner with mocked inference. Anything that imports `apache_beam[gcp]`, `vllm`, `torch`, `google.cloud.*` runs here **only with mocks**.
- **Apple Silicon Mac, local stack** (ADR 0047; no GCP access needed): the pipeline end to end with a **real LLM** and **BigQuery/GCS emulators**. `client_type=vllm_local` is the production `VLLMModelClient` over a local vllm-metal server (installed outside the project's Python); `scripts/local/run_local.py` runs the unchanged launcher on `FnApiRunner`, single-table or relational (`--relationships`) on the public `thelook_ecommerce` tables, which are downloaded once into `data/` and never committed. Development only: it measures correctness, never L4/T4 throughput, and nothing in `packages/` may import `scripts/local/`. Setup: [`MAC_SETUP_FROM_SCRATCH.md`](MAC_SETUP_FROM_SCRATCH.md) §11; daily commands: [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md).
- **M4 Pro 24GB** (clones the repo, has GCP creds, runs Dataflow): GPU container builds, vLLM benchmarks, real Dataflow submissions, BigQuery reads, model fit timing for B.2.

Mark M4-only tests with `@pytest.mark.gpu` or `@pytest.mark.gcp`. The default `pytest` run excludes them. Local-stack tests carry `@pytest.mark.local_llm` and/or `@pytest.mark.emulator`: they are **opt-in**, skipped unless `-m` names the marker, so the default command needs no change.

## Verify workspace health

One command runs every gate of `.github/workflows/ci.yml`, each with its own exit status, and ends in one verdict. **Use it before saying the gates pass or pushing**, and report its last line as it is: `ALL N GATES PASSED`, `FAILED: …` or `INCOMPLETE: …` (a gate could not run here, or only a subset ran). Never judge a gate through a pipe (`… | tail`): the status read is the pager's.

```bash
uv run python scripts/ci/run_gates.py                 # exit 0 only when every gate passed
uv run python scripts/ci/run_gates.py --only pylint   # one gate while fixing it; the verdict says "subset"
```

The gates one by one:

```bash
uv sync --group dev
uv run pytest -m "not gpu and not gcp" -q   # expect all green
uv run ruff check .
uv run mypy packages/sdfb-core/src          # hard CI gate — expect 0 errors
uv run yapf --diff -r --style yapf packages scripts composer public_cloud dsg docker   # expect no output
uv run pylint --rcfile dsg/pylintrc packages scripts composer public_cloud dsg docker  # expect 10.00/10
uv run python scripts/dsg/precheck.py       # sensitive-content gate — expect 0 findings
uv run python scripts/dsg/headers.py        # licence headers — expect no output (`--fix` inserts)
uv run python scripts/doc/sync_design_refs.py   # `Design:` docstring lines vs docs/DESIGN.md — expect no output (`--fix` rewrites)
```

Local stack (Apple Silicon, after `scripts/local/bootstrap_macos.sh --weights --data`; all commands in [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md)):

```bash
scripts/local/stack.sh up                                    # emulators + seed (reset: a clean slate in seconds)
uv run pytest -m "local_llm or emulator" -q                  # real server, emulators, single-table and relational launches
uv run python scripts/local/run_local.py --table customers   # the pipeline, end to end
uv run python scripts/local/peek.py runs                     # what landed: tables, rows, runs, keys (fk), objects
scripts/local/stack.sh seed --scenario trips                 # a skewed, partitioned source table (public NYC taxi trips)
scripts/local/stack.sh seed --text catalog                   # a table whose text the model writes (constraints on the landing table)
scripts/local/stack.sh seed --open housing_es                # an open dataset beside its described landing dataset (payments, claims, mortgages, housing_es, accidents_es)
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --fresh   # launch, evaluate offline, one scoreboard
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --seeds 5 --fresh   # one run per seed: a mean and a spread per reading
uv run python scripts/local/loop.py compare <A> <B>          # two runs or sweeps; `moved` only beyond the seed-to-seed spread
uv run python scripts/local/loop.py history                  # every run kept: code, configuration, score, cost
scripts/local/stack.sh gui                                   # the GUI on that history, http://127.0.0.1:8787
```

Evaluator (standalone, not a workspace member — ADR 0041; always give the explicit test path, a bare `pytest` picks up the root config):

```bash
uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"
uv run --project packages/sdfb-evaluation mypy packages/sdfb-evaluation/src   # hard CI gate — expect 0 errors
```

NeMo runtime (standalone, not a workspace member — ADR 0054; **not in `run_gates.py`**, it has its own path-filtered workflow `nemo.yml`):

```bash
uv sync --project packages/sdfb-nemo          # once: its own torch, about 1.2 GB on a Mac
uv run --project packages/sdfb-nemo --frozen pytest packages/sdfb-nemo/tests -q   # a real CPU fit of a random two-layer model
uvx uv@0.11.15 lock --project packages/sdfb-nemo   # after a change to its pyproject
```

Python is **Google style, 2-space indent** (yapf `--style yapf`, pylint with
`dsg/pylintrc`, the Dataflow Solution Guides' config). Format with
`uv run yapf -i -r --style yapf <paths>`; add a pylint pragma only for an
intentional pattern, on the reported line, with a reason.

Full machine setup: [`docs/M4_SETUP.md`](docs/M4_SETUP.md).

## Package map

```
packages/sdfb-core/    no Beam, no GCP, no torch. Pydantic, codegen, ABC, prompt templates.
packages/sdfb-beam/    imports sdfb-core; adds apache-beam[gcp], pandera, pandas.
                       Optional extras: [gpu] (vllm+torch), [embedding] (faiss+transformers),
                                        [library] (sdgx — B.2 candidate),
                                        [local] (openai on darwin — the local stack, ADR 0047).
packages/sdfb-tests/   imports both; pytest + hypothesis + DirectRunner fixtures.
packages/sdfb-evaluation/  STANDALONE (own lock, same Python 3.14 and Beam pin as the workspace, excluded from it, ADR 0041):
                       imports none of the three above. A separate CPU job that scores landed
                       tables against the source -> `synthetic_data_quality.evaluation_*`.
```

`packages/sdfb-nemo/` is a second standalone project (own lock, Python 3.14, excluded from the workspace, ADR 0054): NVIDIA NeMo Safe Synthesizer's fine-tuning for `b5_nemo_safe_synthesizer`, run as a process by the fit stage (`python -m sdfb_nemo.train --job job.json`). It imports none of the others and none of them imports it; the engine itself is pure Python in `sdfb-core`.

Import direction is **strict**: `sdfb-beam` depends on `sdfb-core`, never the other way. Engines live in `sdfb-core` (pure-Python); only the DoFn wrappers and the `ModelClient` implementations live in `sdfb-beam`.

## Entry points

- `packages/sdfb-core/src/sdfb_core/engines/base.py` — `GenerationEngine` ABC + `ModelClient` Protocol (the seam).
- `packages/sdfb-core/src/sdfb_core/config/` — GeneratorConfig (types) + catalogue (prose); `generator.yaml` there holds every default value (`config/generator.yaml` links to it; its comments are rendered from the catalogue, ADR 0043).
- `packages/sdfb-core/src/sdfb_core/record.py` — the generation record (the `validation_runs` record columns and the config snapshot, ADR 0044); `sdfb_core/version.py` — `generator_version`.
- `packages/sdfb-beam/src/sdfb_beam/pipeline.py` — `build_pipeline()` composer.
- `packages/sdfb-beam/src/sdfb_beam/ddl/cli.py` — DDL extractor CLI.
- `packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/` — the b5 engine (plan the fit, replay its manifest, parse, refuse); `packages/sdfb-beam/src/sdfb_beam/dofns/adapters.py` — its fit stage; `packages/sdfb-beam/src/sdfb_beam/nemo/` — the adapter store, the subprocess trainer and the launch side; `packages/sdfb-nemo/` — the NeMo environment; `docker/nemo/Dockerfile` — the b5 worker image (ADR 0054).
- `packages/sdfb-core/src/sdfb_core/telemetry.py` — the two optional telemetry tables beside `validation_runs` (`adapter_fits`, `serving_telemetry`; ADR 0056): their columns and what a launcher checks; `sdfb_beam/dofns/telemetry.py` — the row and best-effort load stages; `sdfb_beam/handlers/serving_meter.py` — the request counts and the model server's sampler; `gui/apps/web/src/features/finetuning/` — the GUI section that reads them.
- `packages/sdfb-core/src/sdfb_core/compatibility/` — the serving compatibility registry (`registry.yaml`: GPU profiles, model families, staged checkpoints) and the resolver of what a launch serves with (ADR 0055); `sdfb_beam/cli/compatibility.py` — the launcher's side; `scripts/composer/sync_compatibility.py --fix` — rewrites the DAG's generated mirror in `composer/sdfb_batches.py` after a registry edit.
- `composer/synthetic_beam_bigquery.py` — the one generation DAG (`tables=explicit` keeps master's chain, `tables=all` runs batch jobs; ADR 0045 D6), with `composer/sdfb_batches.py` (its launch helpers and planner mirror) and `composer/sdfb_env.yaml` (the env overlay workflow 3's `sed` fills; the DAG itself has no marker).
- `packages/sdfb-core/src/sdfb_core/launch/` — whole-model launches (selection, per-table source and rows, the batch planner, ADR 0045); `scripts/launch/run_model.py` — the CLI runner.
- `scripts/local/run_local.py` — the same launcher on the Apple Silicon local stack (emulator shims, `FnApiRunner`, `client_type=vllm_local`; ADR 0047); `packages/sdfb-beam/src/sdfb_beam/handlers/vllm_local_client.py` — its model client; `scripts/local/peek.py` — read-only look at the emulators; `scripts/local/public_data.py` — the public tables.
- `scripts/local/open_data.py` — five more open datasets for the loop (card payments, insurance claims, mortgage applications, Catalonia energy certificates, Madrid traffic accidents), downloaded once into `data/open/` with their terms on record and seeded with `seed_emulators.py --open` (ADR 0047 D17); real rows of `housing_es` and `mortgages` never leave `data/`.
- `scripts/local/loop.py` — the local inner loop (launch → export → `sdfb-eval` offline → digest → scoreboard, `runs/local_loop/<RUN>/`; ADR 0047 D12); `scripts/local/row_checks.py` — its partition spread (the within-row rules are evaluator metrics since ADR 0051 D3: `sdfb_evaluation/stats/rules.py`); `scripts/local/skew_scenarios.py` — skewed, partitioned public sources; `scripts/local/on_emulators.py` — runs a `scripts/e2e/` script against the emulators.
- `scripts/local/text_scenarios.py` — two public scenarios whose text the model writes, described on their landing tables, where a launch reads its `llm_prompt_constraint`s; `scripts/local/pool_ladder.py` — one cold pool build per request size, with the model server's own metrics (ADR 0050).
- `scripts/local/history.py` — the loop's run history (ADR 0047 D13): the ledger `runs/local_history/<RUN>/` is the record, a second emulator serves it, and an evaluation is published only with the generation it scored; `scripts/local/sweeps.py` — seed sweeps, baselines and the noise-aware comparison; `scripts/local/stack.sh gui` — the GUI reading that history (`BQ_EMULATOR_HOST`).
- `scripts/extract_ddl.py` — runnable entry shim (image build/push live in CI, see [ADR 0008](docs/adr/0008-ci-driven-builds.md)).
- `packages/sdfb-evaluation/src/sdfb_evaluation/cli/main.py` — `sdfb-eval` (`plan`, `run`, `report`, `compare`, `catalogue`, `schemas`); the metric catalogue is `catalogue/metrics.yaml`.
- `docker/flex_entry.py` — the flex template's entry: dispatches on `--sdfb_job` to generation or evaluation.
- Scripts follow a `scripts/<scope>/` layout (`doc/`, `e2e/`, `release/`) — convention in [`scripts/README.md`](scripts/README.md); new scripts never land at the root.

## What lives where in `.claude/`

`.claude/skills/` — recipe cards for recurring tasks. Load on demand.
- `engine-contract.md` — implementing the `GenerationEngine` ABC
- `beam-dofn.md` — writing/testing Beam DoFns (lifecycle, tagged outputs, side inputs, metrics)
- `model-handler.md` — the `ModelClient` Protocol + the engine-owned vLLM server (why not `RunInference`)
- `ddl-codegen.md` — Pydantic ↔ Pandera ↔ BQ DDL derivation
- `validation-mode-a.md` — three lines of defense, DLQ
- `reference-data.md` — live BQ SELECT + canonical provenance digest
- `gpu-dockerfile.md` — L4 + vLLM custom-container recipe
- `evaluation-framework/SKILL.md` — running and reading `sdfb-eval`, extending the metric catalogue
- `nemo-engine.md` — `b5_nemo_safe_synthesizer`: where each part lives, what the generator and `packages/sdfb-nemo` must agree on, bumping NeMo, reading a failed launch
- `gcp-project-ops.md` / `gcp-e2e-run.md` / `gcp-cost-audit.md` — personal-GCP E2E layer (bootstrap/run/cost; see `public_cloud/deploy/gcp/`)

`.claude/agents/` — bounded sub-agent definitions (use the `Agent` tool with `subagent_type` matching the file's `name:`). Each agent owns one concern; do not let them sprawl.
- `ddl-codegen-agent` — schema → contracts, pure laptop work
- `beam-pipeline-author` — DAG composition (does not write DoFns from scratch)
- `b1-rag-engineer` — owns `worktrees/b1-rag`
- `b2-library-engineer` — owns `worktrees/b2-library`
- `gpu-image-builder` — owns `docker/Dockerfile` + the vLLM handler (build itself happens in CI, see ADR 0008)
- `gcp-deploy-runner` / `e2e-interpreter` / `gcp-po-auditor` — personal-GCP E2E campaign (deploy → interpret → audit)
- `evaluation-interpreter` — reads a de-identified evaluation hand-off (`runs/evaluation_reports/<id>/oss/`) and checks its hypotheses and levers against the code; no cloud, no data

## Critical path

Full milestone table: [`docs/ROADMAP.md`](docs/ROADMAP.md). Snapshot of M1:

- ✅ §1 Bootstrap · ✅ §2 Contracts · ✅ §3 DDL extractor · ✅ §4 Fake client · ✅ §5 Engine ABC · ✅ §6 B.2 engine · ✅ §7 B.1 engine · ✅ §8 Beam DAG · ✅ §9 vLLM `ModelClient` (mock-tested) · ✅ §10 `docker/Dockerfile` + CI workflows · ✅ §12 thresholds gate + `validation_runs` writer
- ✅ §11 E2E Dataflow run — done, including a five-table relational launch where every table succeeded (2026-09-13), which is the acceptance ADRs 0036–0038 were waiting on

M1 is complete end to end, laptop and Dataflow. The work since has been relational: ADRs 0035-0038 and the five-table launch that proved them. See [`docs/M4_SETUP.md`](docs/M4_SETUP.md) for onboarding.

## Anti-patterns — do not do these

- Do not import `apache_beam` inside `sdfb-core`. Engines must be testable without Beam.
- Do not write a DoFn that constructs the engine inside `process()`. Engines are heavy; build them in `setup()`.
- Do not call `WriteToBigQuery` with `STREAMING_INSERTS` for batch synthetic. Use `FILE_LOADS` (cheaper, batch-shaped).
- Do not catch `ValidationError` and silently drop. Always route to a tagged DLQ output with full error context.
- Do not import `nemo_safe_synthesizer`, or anything of `packages/sdfb-nemo`, into `sdfb-core` or `sdfb-beam`: it pins another pandas, torch and transformers and replaces the root logger's handlers. The fit is a process; the two sides meet in a job file and a manifest (ADR 0054).
- Do not fit a model in an engine's `setup()`: an engine is built once per SDK process. A fit is a stage of the DAG (`FitAdapterDoFn`), gated ahead of generation.
- Do not write a model's context, a GPU's machine type or a "this model needs that GPU" rule anywhere but the compatibility registry, and do not hand-edit its mirror in `composer/sdfb_batches.py` (ADR 0055).
- Do not add feature flags or abstractions for hypothetical future cases. Three similar lines beat a premature abstraction.
- Do not propose Vertex AI, Dataplex, Looker/Looker Studio or any other managed dashboard service, OpenLineage, Marquez, Dagster, or external LLM APIs. Out of scope. Visualizing the project's BigQuery tables belongs in the self-hosted GUI (`gui/`, ADR 0042), read-only.

## When in doubt

- **What infra to provision before a run** (GCS buckets, BQ datasets/tables, IAM) → [`docs/DEPLOYMENT_PREREQUISITES.md`](docs/DEPLOYMENT_PREREQUISITES.md).
- **How to declare PK/FK/identity** (versioned YAML models, the `enabled`/`enforced` flags, the three launch scenarios) → [`config/relationships/README.md`](config/relationships/README.md) + [ADR 0032](docs/adr/0032-relationships-as-config.md). Table descriptions are NEVER read for relational structure.
- **How to declare per-column prompt constraints** (Terraform ⇄ `_ddl.json` worked examples) → [`docs/DDL_CONTRACT_GUIDE.md`](docs/DDL_CONTRACT_GUIDE.md).
- **How to actually run a deployment** (GPU verdict, run matrix, Dataflow options, L4 capacity strategy, report recipe) → [`docs/RUN_PLAYBOOK.md`](docs/RUN_PLAYBOOK.md).
- **How to validate a run after it lands** (duplication/memorization/schema defects traced to code + Dataflow observability) → [`.github/prompts/end_to_end_validation_report_generation.prompt.md`](.github/prompts/end_to_end_validation_report_generation.prompt.md).
- **How good is what landed, for one evaluation or a fleet of them** (engine status per level and family on a fixed rubric, configuration quick wins, code-level candidates; a judge over the deterministic digest of `scripts/e2e/evaluation_digest.py`, `oss/` aliased for every table) → [`.github/prompts/end_to_end_evaluation_report_generation.prompt.md`](.github/prompts/end_to_end_evaluation_report_generation.prompt.md); on the code side, the `evaluation-interpreter` agent.
- **Did PK/FK enforcement actually happen on a relational job** (registry-derived contract, launch milestones, read-only `bq` PK-duplicate / orphan / fan-out queries cross-checked against `validation_runs`) → [`.github/prompts/e2e_fk_pk_validator.prompt.md`](.github/prompts/e2e_fk_pk_validator.prompt.md).
- **What was decided and why** → [`docs/adr/`](docs/adr/) (durable ADRs).
- **What changed in a release, and where to write it** (the `[Unreleased]` block the release Action promotes into the tag's GitHub Release) → [`CHANGELOG.md`](CHANGELOG.md).
- **What's the current scope and what's deferred** → [`docs/ROADMAP.md`](docs/ROADMAP.md).
- **Running the pipeline on a Mac with a real LLM and no GCP** (vllm-metal behind the production client, BigQuery/GCS emulators, public relational data, inspecting what landed, the opt-in tests) → [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) · setup: [`MAC_SETUP_FROM_SCRATCH.md`](MAC_SETUP_FROM_SCRATCH.md) §11 · [ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md) · why vllm-metal: [`docs/designs/2026-12-01-local-llm-server-bakeoff.md`](docs/designs/2026-12-01-local-llm-server-bakeoff.md).
- **What `b1_rag` asks the model, what a pool request costs and how to size it, flags for the vLLM server** → [ADR 0050](docs/adr/0050-llm-requests-sized-and-observable.md) · measured on the local loop: [`docs/designs/2026-12-04-llm-requests-b1.md`](docs/designs/2026-12-04-llm-requests-b1.md) · the probe: `scripts/local/pool_ladder.py` ([`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §8).
- **Which GPU, dtype and context a model can be served with, why a launch was moved to another GPU, adding a model or a GPU profile** → [ADR 0055](docs/adr/0055-serving-compatibility-registry.md) · the registry: [`compatibility/registry.yaml`](packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml). A launch's model is never replaced; what it cannot run with gives way (`serving_adjusted`).
- **A fine-tuned row model (`b5_nemo_safe_synthesizer`)**: what it decides, the fit stage and its gate, adapters on the server's command line, what is open → [ADR 0054](docs/adr/0054-b5-nemo-safe-synthesizer.md) · on a Mac: [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §5 · its worker image, a launch and its milestones: [`docs/RUN_PLAYBOOK.md`](docs/RUN_PLAYBOOK.md) §0c · the runtime: [`packages/sdfb-nemo/README.md`](packages/sdfb-nemo/README.md).
- **What a job recorded of its adapters, their fits and its model server** (the two optional tables, what a row can and cannot say, the sampler and its one key, the GUI's FINE-TUNING section) → [ADR 0056](docs/adr/0056-model-side-telemetry.md) · measured on the local loop: [`docs/designs/2026-12-17-fine-tuning-telemetry.md`](docs/designs/2026-12-17-fine-tuning-telemetry.md). A record of the run, never a part of it: nothing there may fail or hold a job.
- **Judging an engine change on a Mac** (generate, evaluate offline, compare two runs or two seed sweeps; the run history and the GUI on it; the skew scenarios; what the engines score before any change) → [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §8 · baseline: [`docs/designs/2026-12-03-local-inner-loop-baseline.md`](docs/designs/2026-12-03-local-inner-loop-baseline.md) · a million rows on the emulators: [`docs/designs/2026-12-03-local-loop-at-scale.md`](docs/designs/2026-12-03-local-loop-at-scale.md). Both report prompts have a local stack variant.
- **Personal-GCP E2E runs (T4, cost-capped)** → [`public_cloud/deploy/gcp/README.md`](public_cloud/deploy/gcp/README.md).
- **Syncing a release into the Dataflow Solution Guides** (this repo is the golden source; the DSG copy is generated, never hand-edited) → `/dsg-sync <tag>` · skill [`.claude/skills/dsg-sync/SKILL.md`](.claude/skills/dsg-sync/SKILL.md) · [ADR 0040](docs/adr/0040-dsg-donation-golden-source-sync.md). DSG-only files live in `dsg/`.

## Documentation convention — visual first

Design docs are **visual documents**, not prose with optional pictures. Any doc
covering geometry/math (embedding trigonometry, sampling distributions,
quantile bounds), architecture/DAG shape, or a new config flag MUST carry
rendered figures, inline mermaid, and a diagram per flag mode — a parameter
table alone is not sufficient. A stale figure is worse than none.

**The method is owned by the `visual-first-documentation` skill**
(`.claude/skills/visual-first-documentation/SKILL.md`): the source-of-truth
chain (a measured number is typed exactly once, in a figure script's `MEASURED`
block), the document contract, the form heuristic, and the claim-per-figure
rule that lets milestone reports, decks, and articles be *assembled* from the
same assets instead of redrawn. Load it before writing or updating such a doc.

Apply the same rule when *explaining* this work in conversation: lead with the
diagram or worked geometry, then the prose.

**Cite primary sources.** A design decision that leans on an external method
(a paper, an algorithm, a vendor mechanism like vLLM prefix caching or BQ
HLL++) links the primary source at the decision site — ADRs and design docs
carry the links; code comments name the ADR, not the URL. First applied
repo-wide in [ADR 0022](docs/adr/0022-stats-driven-generation.md). The rule
lives in the `visual-first-documentation` skill (§ Citations).
