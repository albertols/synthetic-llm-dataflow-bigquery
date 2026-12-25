# synthetic-dataflow-bigquery — Claude Code project context

> **Always-loaded.** Keep tight. Detailed recipes live in `.claude/skills/`; specialized work belongs to sub-agents in `.claude/agents/`. Locked decisions live in [`docs/adr/`](docs/adr/README.md).

## Mission

Generate fictitious but realistic rows for a BigQuery table, from its DDL and a live reference sample. The pipeline is Apache Beam (Python) on Dataflow with L4 GPU workers. The LLM runs **inside** the DAG: the engine calls a `ModelClient` that owns a vLLM server on the worker. The model gets O(1) calls per run, so this is deliberately **not** `RunInference` (ADR 0014).

Four engines share one interface: `b1_rag` (default), `b2_library`, `b4_great` and `b5_nemo_safe_synthesizer`. The last two are opt-in and write rows with a fine-tuned model. `b4_great` runs on the **local loop only** (ADR 0053). `b5` fine-tunes the base model once per table in a fit stage (ADR 0054).

## Hard constraints — do not violate without explicit user confirmation

1. **No Vertex AI in the serving path.** If a design step needs it, stop and propose a self-hosted alternative on L4 workers.
2. **No HuggingFace Hub at runtime.** Weights live in `gs://{bucket}/synthetic/models/{family}/{model}/{version}/`. `transformers` and `safetensors` may read files, but never call `from_pretrained("org/repo")`. The GPU container sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`.
3. **No Dataplex, no Looker/Looker Studio, no managed dashboard services, no managed DQ scans.** Results land in the BigQuery tables `synthetic_data_quality.*` and in GCS files. The self-hosted GUI (`gui/`, ADR 0042) reads BigQuery read-only.
4. **No external LLM APIs** (GPT, Claude, Grok, Deepseek). They break the self-hosting contract.

Rationale: [ADR 0001](docs/adr/0001-no-managed-gcp-services.md), [0011](docs/adr/0011-adopt-beam-vllm-model-handler.md), [0014](docs/adr/0014-vllm-model-client-owns-server.md), [0042](docs/adr/0042-self-hosted-platform-gui.md). The local stack keeps all four ([ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md)).

**Relational generation is shipped.** One launch generates a whole connected group of `config/relationships/*.yaml` in ONE job. Children come from their parent's landed keys, so ratio, PK uniqueness and referential integrity hold by construction (ADR 0036). A child may have several parents (ADR 0037). When the source proves the model wrong, the launch adjusts it and says so (ADR 0038). The relationship model is the ONLY source of keys: table descriptions are never read for them (ADR 0032).

## Hardware split

- **Any laptop:** pure-Python work, unit tests, DirectRunner with mocked inference. Anything that imports `apache_beam[gcp]`, `vllm`, `torch` or `google.cloud.*` runs here **only with mocks**.
- **Apple Silicon Mac, local stack** (ADR 0047): the pipeline end to end with a **real LLM** and BigQuery/GCS emulators, no GCP. It measures correctness, never L4/T4 throughput. Nothing in `packages/` may import `scripts/local/`. Public data goes into `data/` and is never committed. **Real rows of `housing_es` and `mortgages` never leave `data/`**, not even as an example.
- **A machine with GCP credentials:** Dataflow launches, BigQuery reads, GPU timing.

Tests: mark GPU or GCP tests `@pytest.mark.gpu` / `@pytest.mark.gcp` (the default run excludes them). Local-stack tests carry `local_llm` and/or `emulator`, and `b4_great`'s carry `torch`: skipped unless `-m` names the marker. Run `-m torch` alone, with the `embedding` extra. Run the gates **without** that extra, as CI does: torch and faiss cannot share one macOS process.

Machine setup: [`MAC_SETUP_FROM_SCRATCH.md`](MAC_SETUP_FROM_SCRATCH.md).

## Verify workspace health

One command runs every gate of `.github/workflows/ci.yml` and ends in one verdict. **Use it before saying the gates pass or pushing**, and report its last line as it is: `ALL N GATES PASSED`, `FAILED: …` or `INCOMPLETE: …`. Never judge a gate through a pipe (`… | tail`): the status read is the pager's.

```bash
uv sync --group dev
uv run python scripts/ci/run_gates.py                 # exit 0 only when every gate passed
uv run python scripts/ci/run_gates.py --only pylint   # one gate while fixing it; the verdict says "subset"
```

The gates one by one:

```bash
uv run pytest -m "not gpu and not gcp" -q   # expect all green
uv run ruff check .
uv run mypy packages/sdfb-core/src          # hard CI gate — expect 0 errors
uv run yapf --diff -r --style yapf packages scripts composer public_cloud dsg docker   # expect no output
uv run pylint --rcfile dsg/pylintrc packages scripts composer public_cloud dsg docker  # expect 10.00/10
uv run python scripts/dsg/precheck.py       # sensitive content — expect 0 findings
uv run python scripts/dsg/headers.py        # licence headers (`--fix` inserts)
uv run python scripts/doc/sync_design_refs.py   # `Design:` docstring lines vs docs/DESIGN.md (`--fix` rewrites)
uv run python scripts/doc/render_diagrams.py    # stale diagrams (`--fix` renders)
uv run python scripts/doc/check_docs.py         # links, figures, mermaid; `--english` for the word rules
```

Standalone projects (always give the explicit test path; a bare `pytest` picks up the root config):

```bash
uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"
uv run --project packages/sdfb-evaluation mypy packages/sdfb-evaluation/src   # hard CI gate
uv sync --project packages/sdfb-nemo          # once: its own torch, about 1.2 GB; CI workflow nemo.yml, not in run_gates.py
uv run --project packages/sdfb-nemo --frozen pytest packages/sdfb-nemo/tests -q
uvx uv@0.11.15 lock --project packages/sdfb-nemo   # after a change to its pyproject
cd gui && npm run check                       # CI workflow gui.yml, not in run_gates.py
```

Local stack (after `scripts/local/bootstrap_macos.sh --weights --data`; every command: [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md)):

```bash
scripts/local/stack.sh up                                    # emulators + seed (`reset`: a clean slate)
uv run python scripts/local/run_local.py --table customers   # the pipeline, end to end
uv run python scripts/local/peek.py runs                     # what landed
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi --fresh   # launch, evaluate, one scoreboard
uv run python scripts/local/loop.py sweep --table trips --source_dataset nyc_taxi --seeds 5 --fresh   # a mean and a spread
uv run python scripts/local/loop.py compare <A> <B>          # `moved` only beyond the seed-to-seed spread
uv run pytest -m "local_llm or emulator" -q                  # its opt-in tests
uv sync --all-packages --group dev --extra local --extra embedding && uv run pytest -m torch -q   # b4_great's tests; drop the extra before the gates
```

Python is **Google style, 2-space indent** (yapf `--style yapf`, pylint with `dsg/pylintrc`). Format with `uv run yapf -i -r --style yapf <paths>`. Add a pylint pragma only for an intentional pattern, on the reported line, with a reason.

## Package map

| Package | What it is |
| :-- | :-- |
| `packages/sdfb-core/` | no Beam, no GCP, no torch: contracts, codegen, engines, prompts, config, compatibility registry |
| `packages/sdfb-beam/` | the pipeline, DoFns and `ModelClient`s. Extras: `[gpu]`, `[embedding]`, `[library]`, `[local]` |
| `packages/sdfb-tests/` | imports both; pytest, hypothesis, DirectRunner fixtures |
| `packages/sdfb-evaluation/` | **standalone** (own lock, imports none of the above, ADR 0041): a CPU job that scores landed tables → `synthetic_data_quality.evaluation_*` |
| `packages/sdfb-nemo/` | **standalone** (own lock, ADR 0054): NeMo fine-tuning, run as a process by the fit stage. No import in either direction |

Import direction is **strict**: `sdfb-beam` depends on `sdfb-core`, never the other way. Engines live in `sdfb-core`; only DoFn wrappers and `ModelClient` implementations live in `sdfb-beam`.

## Entry points

| To change | Start at |
| :-- | :-- |
| the engine or model seam | `packages/sdfb-core/src/sdfb_core/engines/base.py` (`GenerationEngine`, `ModelClient`) |
| a setting or its default | `sdfb_core/config/`: `generator.yaml` holds every value (`config/generator.yaml` links to it), `catalogue.yaml` the prose its comments are rendered from (ADR 0043) |
| the DAG of the pipeline | `packages/sdfb-beam/src/sdfb_beam/pipeline.py` (`build_pipeline()`), launched by `sdfb_beam/cli/run_pipeline.py` |
| the generation record, the version | `sdfb_core/record.py`, `sdfb_core/version.py` (ADR 0044) |
| `b4_great` (local loop only) | `engines/b4_great/` in core: `serialise.py` (pure Python), `model.py` (the only torch code), `engine.py` (a `B2LibraryEngine` subclass). Needs `great.base_model_uri`; not in `composer/` or the Flex template |
| b5 | `engines/b5_nemo_safe_synthesizer/` in core; `sdfb_beam/dofns/adapters.py`, `sdfb_beam/nemo/`; `packages/sdfb-nemo/`; `docker/nemo/Dockerfile` |
| which GPU, dtype and context a model gets | `sdfb_core/compatibility/registry.yaml` (ADR 0055); then `scripts/composer/sync_compatibility.py --fix` |
| the Composer DAG | `composer/synthetic_beam_bigquery.py`, with `sdfb_batches.py` (planner mirror) and `sdfb_env.yaml` (overlay) (ADR 0045 D6) |
| whole-model launches | `sdfb_core/launch/`, `scripts/launch/run_model.py` (ADR 0045) |
| the evaluator | `sdfb_evaluation/cli/main.py` (`sdfb-eval`), `catalogue/metrics.yaml` |
| the DDL extractor | `sdfb_beam/ddl/cli.py`, shim `scripts/extract_ddl.py` |
| the Flex Template entry | `docker/flex_entry.py` (`--sdfb_job`: generation or evaluation) |
| the local stack | `scripts/local/`: `run_local.py` (launcher), `loop.py` (inner loop), `history.py` and `sweeps.py` (kept runs), `*_scenarios.py` and `open_data.py` (data), `pool_ladder.py` (request probe); client `sdfb_beam/handlers/vllm_local_client.py` |

Scripts live under `scripts/<scope>/`, never at the root ([`scripts/README.md`](scripts/README.md)). CI builds the images, never a laptop ([ADR 0008](docs/adr/0008-ci-driven-builds.md)).

## Skills and agents

Load a recipe from `.claude/skills/` when its task comes up: `engine-contract`, `beam-dofn`, `model-handler`, `ddl-codegen`, `validation-mode-a`, `reference-data`, `gpu-dockerfile`, `refactor-cleanup`, `nemo-engine`, `evaluation-framework`, `visual-first-documentation`, `release-report`, `dsg-sync`, and for a personal GCP project `gcp-project-ops`, `gcp-e2e-run`, `gcp-cost-audit`.

Sub-agents (`.claude/agents/`) own one concern each: `ddl-codegen-agent`, `beam-pipeline-author`, `b1-rag-engineer`, `b2-library-engineer`, `gpu-image-builder`, `evaluation-interpreter` (de-identified bundles only), and the personal GCP campaign `gcp-deploy-runner` → `e2e-interpreter` → `gcp-po-auditor`.

Status and open work: [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Anti-patterns — do not do these

- Do not import `apache_beam` inside `sdfb-core`. Engines must be testable without Beam.
- Do not construct the engine inside `process()`. Engines are heavy; build them in `setup()`.
- Do not call `WriteToBigQuery` with `STREAMING_INSERTS` for batch synthetic. Use `FILE_LOADS`.
- Do not catch `ValidationError` and silently drop. Route to a tagged DLQ output with full error context.
- Do not import `nemo_safe_synthesizer`, or anything of `packages/sdfb-nemo`, into `sdfb-core` or `sdfb-beam`: it pins another pandas, torch and transformers and replaces the root logger's handlers. The two sides meet in a job file and a manifest (ADR 0054).
- Do not fit a model in an engine's `setup()`: an engine is built once per SDK process. A fit is a stage of the DAG (`FitAdapterDoFn`), gated ahead of generation.
- Do not write a model's context, a GPU's machine type or a "this model needs that GPU" rule anywhere but the compatibility registry. Do not hand-edit its mirror in `composer/sdfb_batches.py` (ADR 0055).
- Do not add feature flags or abstractions for hypothetical future cases. Three similar lines beat a premature abstraction.
- Do not propose Vertex AI, Dataplex, Looker/Looker Studio or any other managed dashboard service, OpenLineage, Marquez, Dagster, or external LLM APIs. Out of scope.

## When in doubt

| Question | Read |
| :-- | :-- |
| What a term means | [`docs/GLOSSARY.md`](docs/GLOSSARY.md) |
| How it works; what was decided and why | [`docs/DESIGN.md`](docs/DESIGN.md); [`docs/adr/`](docs/adr/) |
| What to create before a run (buckets, tables, roles) | [`docs/DEPLOYMENT_PREREQUISITES.md`](docs/DEPLOYMENT_PREREQUISITES.md) |
| How to launch, watch and judge a run | [`docs/RUN_PLAYBOOK.md`](docs/RUN_PLAYBOOK.md) |
| What a log line means | [`docs/LOG_MILESTONES.md`](docs/LOG_MILESTONES.md): a new milestone gets a row there |
| What the untracked GitHub workflows must do | [`docs/DEPLOY_WORKFLOWS.md`](docs/DEPLOY_WORKFLOWS.md) |
| Moving a deployment to a new release; its open acceptance | [`docs/UPGRADE_ACCEPTANCE.md`](docs/UPGRADE_ACCEPTANCE.md) |
| Launching `b5_nemo_safe_synthesizer` | [`docs/NEMO_LAUNCH.md`](docs/NEMO_LAUNCH.md); decision [ADR 0054](docs/adr/0054-b5-nemo-safe-synthesizer.md); runtime [`packages/sdfb-nemo/README.md`](packages/sdfb-nemo/README.md) |
| `b4_great`: what the model writes, its milestones, its limits | [ADR 0053](docs/adr/0053-b4-language-model-row-writer.md); [engine README](packages/sdfb-core/src/sdfb_core/engines/b4_great/README.md) |
| Declaring PK, FK and identity | [`config/relationships/README.md`](config/relationships/README.md), [ADR 0032](docs/adr/0032-relationships-as-config.md) |
| Declaring per-column prompt constraints | [`docs/DDL_CONTRACT_GUIDE.md`](docs/DDL_CONTRACT_GUIDE.md) |
| Which GPU, dtype and context a model gets, and why a launch was moved | [ADR 0055](docs/adr/0055-serving-compatibility-registry.md). A launch's model is never replaced |
| What `b1_rag` asks the model, and how requests are sized | [ADR 0050](docs/adr/0050-llm-requests-sized-and-observable.md), measured in [`2026-12-04-llm-requests-b1.md`](docs/designs/2026-12-04-llm-requests-b1.md) |
| Running on a Mac with a real LLM and no GCP; judging an engine change there | [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) (§8: the loop), [baseline](docs/designs/2026-12-03-local-inner-loop-baseline.md), [a million rows](docs/designs/2026-12-03-local-loop-at-scale.md) |
| A personal GCP project (T4, cost cap) | [`public_cloud/deploy/gcp/README.md`](public_cloud/deploy/gcp/README.md) |
| A defect report on a landed run | [validation prompt](.github/prompts/end_to_end_validation_report_generation.prompt.md) |
| How good the landed data is | [evaluation prompt](.github/prompts/end_to_end_evaluation_report_generation.prompt.md); on the code side, the `evaluation-interpreter` agent |
| Did PK/FK enforcement happen | [key validator prompt](.github/prompts/e2e_fk_pk_validator.prompt.md) |
| What changed in a release, and where to write it | [`CHANGELOG.md`](CHANGELOG.md): the `[Unreleased]` block |
| Syncing a release into the Dataflow Solution Guides | `/dsg-sync <tag>`, [skill](.claude/skills/dsg-sync/SKILL.md), [ADR 0040](docs/adr/0040-dsg-donation-golden-source-sync.md). The DSG copy is generated, never hand-edited; DSG-only files live in `dsg/` |

## Documentation convention — visual first

**Load the `visual-first-documentation` skill before you write, shorten or
illustrate any document** ([ADR 0057](docs/adr/0057-diagrams-and-plain-english.md)).
In short:

- **Figures first.** draw.io for the main architecture figures, D2 for modules,
  flows and sequences, both in `docs/assets/diagrams/`. No new mermaid block.
  A config flag gets one panel per value. A stale figure is worse than none.
- **Colour names the technology:** orange Beam, blue Google Cloud, purple vLLM,
  green NVIDIA, slate our Python. Icons come from `docs/assets/icons/` only.
- **Short plain English:** at most 25 words in a sentence, active voice, one name
  per thing, no hyperbole. Acronyms and common technical terms are welcome.
- **A measured number is typed once,** in the `MEASURED` block of a figure script.
- **Cite the primary source** (paper, vendor page) in the ADR or design document.
  Code comments name the ADR, never the URL.

When you *explain* this work in conversation, lead with the figure too.
