# Architecture Decision Records

Durable record of significant decisions taken on synthetic-dataflow-bigquery. Each ADR captures one decision in immutable form: once recorded, an ADR is amended only with a "Superseded by …" note pointing at a successor, never silently rewritten.

## When to write an ADR

- Locking a technology choice that constrains future work (model family, registry, region).
- Rejecting a managed service or external dependency for non-obvious reasons.
- Establishing a project-wide convention that future contributors will need to understand.
- Reversing a previous decision (write a new ADR that supersedes the old one).

Do NOT write an ADR for:
- Implementation details documented in the code itself.
- Recipes that belong in `.claude/skills/`.
- Per-task notes — those live in `docs/ROADMAP.md` or the task tracker.

## Format

Each ADR is a single markdown file:

```
docs/adr/NNNN-short-kebab-title.md
```

with these sections:

- **Status** — `accepted` / `superseded by NNNN` / `proposed`.
- **Context** — what's the situation that forces a decision?
- **Decision** — the choice, in one sentence.
- **Consequences** — what this enables, what it costs, what it forbids.

Keep ADRs tight — half a page is plenty. Detail belongs in the code or in skills.

## Index

- [0001 — No managed GCP services in the serving path](0001-no-managed-gcp-services.md)
- [0002 — Gemma 4 family as the M1 model shortlist](0002-gemma-4-model-shortlist.md)
- [0003 — Private third-party container registry (withdrawn; superseded by 0015)](0003-jfrog-image-registry.md)
- [0004 — europe-west3 as the Dataflow region](0004-europe-west3-region.md)
- [0005 — Live BQ SELECT for reference rows, not cached parquet](0005-live-select-reference-data.md)
- [0006 — `GenerationEngine` ABC + `ModelClient` Protocol shape](0006-generation-engine-abc.md)
- [0007 — DRY across documentation and code](0007-dry-documentation-policy.md)
- [0008 — Container image builds happen in CI, not on developer laptops](0008-ci-driven-builds.md)
- [0009 — Single image for Flex Template launcher AND Dataflow workers](0009-single-flex-template-image.md)
- [0010 — M4 local smoke test via MLX (no DirectRunner-with-Docker); superseded by 0047, the client is removed](0010-m4-local-smoke-mlx.md)
- [0011 — Adopt Beam's `VLLMCompletionsModelHandler` for §9](0011-adopt-beam-vllm-model-handler.md)
- [0012 — Network constraints for the GPU image build + Dataflow run (withdrawn)](0012-enterprise-image-build.md)
- [0013 — Synthesis engines use an LLM-as-distribution-estimator spine](0013-distribution-estimator-spine.md)
- [0014 — `VLLMModelClient` owns the vLLM OpenAI server (amends 0011)](0014-vllm-model-client-owns-server.md)
- [0015 — Dataflow worker image served via Artifact Registry (amends 0003)](0015-worker-image-via-artifact-registry.md)
- [0016 — Personal-project images build on Cloud Build (ADR 0008 carve-out)](0016-personal-gcp-cloud-build.md)
- [0017 — Custom RAG layer instead of `apache_beam.ml.rag`](0017-custom-rag-layer-over-beam-ml-rag.md)
- [0018 — Batched, parallel, cached free-text pool builds (B.1)](0018-parallel-batched-freetext-pools.md)
- [0019 — RAG population scoped to consumers; CUDA embed with VRAM demote](0019-rag-population-scoped-to-consumers.md)
- [0020 — Free-text pools are a persisted artifact, not per-worker work (amends 0018)](0020-freetext-pools-as-persisted-artifact.md)
- [0021 — Relational contract in BigQuery column descriptions](0021-relational-contract-in-descriptions.md)
- [0022 — source_table_stats as a bounded generation input](0022-stats-driven-generation.md)
- [0023 — Free-text pools reject against the full source domain; warm pools prove cleanliness](0023-source-domain-pool-rejection.md)
- [0024 — Structured prompt-constraint templates in column descriptions](0024-structured-prompt-constraint-templates.md)
- [0025 — Marginal fidelity by construction (B.1 inverse-CDF, positional alphabets, row-mass shapes)](0025-marginal-fidelity-by-construction.md)
- [0026 — Measurement first, then mask integrity (crosscheck sampling, mask tail bucket, numeric source scrub; amends 0025)](0026-measurement-first-mask-integrity.md)
- [0027 — Wave 4 verified; operational integrity (build stamp, DDL-pin drift guard, source-side k-anonymity, nudge-first scrub, head TV, binary fast-path; amends 0026)](0027-verified-wave4-operational-integrity.md)
- [0028 — Constraint router + relational plan (Tier P/B samplers, PK capacity preflight)](0028-constraint-router-relational-plan.md)
- [0029 — FK-model scenarios + history mappings (minimal-input launches, informational edges, alias registry)](0029-fk-model-scenarios-and-history-mappings.md)
- [0030 — Single-job relational generation (one Dataflow job, in-DAG FK key handoff)](0030-single-job-relational-generation.md)
- [0031 — Referential integrity by construction: joint FK key draws (IPF-fitted weights, fk.orphan gate; supersedes per-column pools)](0031-joint-fk-key-draws.md)
- [0032 — Relationships are config, not table descriptions (config/relationships/*.yaml; supersedes 0021)](0032-relationships-as-config.md)
- [0033 — Pool-ladder integrity at scale (transient-retry ladders, filter-sized targets, format-collapse exit, prose ceiling, warm-pool semantics; amends 0018/0022/0027)](0033-pool-ladder-integrity-at-scale.md)
- [0034 — Generation throughput: one dedup barrier, one engine per process, a fleet that starts full, lazy embedder, Storage-API domains, the multi-process SDK experiment (amends 0019/0030/0033)](0034-generation-throughput-single-barrier-shared-engines.md)
- [0035 — PK capacity counts FK-bound and categorical members; the FK key sample is sized by the child's PK (amends 0028/0030/0031)](0035-pk-capacity-fk-bound-members.md)
- [0036 — Parent-driven fan-out generation: children are generated from their parent's landed keys, not random draws (amends 0030/0031/0035)](0036-parent-driven-fanout-generation.md)
- [0037 — Multi-parent children: independent and conditional edges give every declared FK edge a role and a DAG path (amends 0036)](0037-multi-parent-children.md)
- [0038 — The source is the authority: a MEASURED model conflict adjusts the effective model and announces it; a self-contradiction still stops (`--on_model_conflict`; amends 0036/0037)](0038-measured-conflicts-adjust-the-model.md)
- [0039 — A launch projects its record counts, per table and in total, before the graph is built; four measured warnings say where that projection is unsound (extends 0036/0038)](0039-row-projection-before-the-graph.md)
- [0040 — Donated to the Dataflow Solution Guides; this repository stays the golden source (manifest-driven `/dsg-sync`, shared style and sensitive-content gates; amended 2026-09-19 after the first DSG review: one design document ships, one licence header, in-place publishing onto a PR under review)](0040-dsg-donation-golden-source-sync.md)
- [0041 — Evaluation is a standalone package and a separate job (`packages/sdfb-evaluation`, four tables, a metric catalogue as the single source of truth, status by effect size against a noise floor; supersedes the in-job evaluation proposal)](0041-evaluation-standalone-package.md)
- [0042 — A self-hosted platform GUI may read this project's BigQuery tables; managed dashboard services stay out (Looker, Looker Studio, Dataplex; read-only named queries with a bytes cap; not donated to the DSG; amends 0001)](0042-self-hosted-platform-gui.md)
- [0043 — Generator config: a typed model, a catalogue, file wins (every flag and tunable constant in `sdfb_core/config/`, rendered into `config/generator.yaml` and the GUI; `--config_uri` on every launch surface; a settings salt keeps the persisted stores honest; revised 2026-10-26: `generator.yaml` holds the default values, a Composer env overlay and the trigger override it, the DAG passes only what differs plus the yaml's digest, `vllm_dtype` follows `serving.gpu`)](0043-generator-config.md)
- [0044 — The generation record: `validation_runs` records what generated it (the Dataflow job, the generator version, the resolved config snapshot and digest, the relationships model; a table without the columns gets the old row; the evaluator and the GUI read it)](0044-generation-record.md)
- [0045 — Whole-model launches: `tables: all` generates every enabled table of one relationships model, per-table `source_table` and `num_rows`, deterministic batch jobs of at most K tables that never split a component, the generation DAG's `tables=all` branch and a CLI runner, one evaluation over every batch; revised 2026-10-26: one DAG, the separate model DAG deleted](0045-whole-model-launches.md)
- [0046 — A tuple that drives a grandchild is a candidate key of its owner: implied by the model's driving edges, confirmed 1:1 on the source, generated 1:1 with the PK by both engines from the row ordinal (no `unique:` key; `candidate_key_adopted`/`rejected`, `fk_parent_key_collapse`; extends 0036/0037)](0046-driving-key-candidate-keys.md)
- [0047 — A local Apple Silicon stack: `client_type=vllm_local` is the production `VLLMModelClient` with only the server command replaced (vllm-metal, chosen over vllm-mlx by a measured bake-off), and `scripts/local/` runs the unchanged launcher on `FnApiRunner` against BigQuery and GCS emulators through loopback-only shims, single-table or relational on the public `thelook_ecommerce` tables (downloaded once, never committed); the in-process MLX client is retired; development only, refused by the Flex template (supersedes 0010, extends 0014)](0047-local-macos-inference-and-emulators.md)
- [0048 — The columns of a row are drawn together: with `generation.row_structure: coupled` (opt-in, `b1_rag`) the engine's own marginals are fed by one Gaussian copula fitted on the reference sample, and the columns that are a function of others (a gap after its base, a sum of parts, a calendar part, a label) are computed instead of drawn; columns NULL on the same rows share one decision, temporals follow their observed instants; the model may propose relations, the data verifies them; plus `closed_vocabulary_unseen_mass` and `min_value_count` (extends 0013/0025/0026)](0048-row-coherent-sampling.md)
- [0050 — What `b1_rag` asks the model is measurable on a laptop (two public scenarios whose text the model writes, described on the landing table as a launch reads it; `freetext_pool_built` carries rounds, values asked and yield; `scripts/local/pool_ladder.py`), a pool round can be sized from what the pool still misses (`free_text.pool_max_sequences`, opt-in), and the vLLM server takes flags from the config (`serving.vllm_server_args`, opt-in). No default moves](0050-llm-requests-sized-and-observable.md)
- [0051 — A generation records how it produced each column (`derived.generation_plan`, asked of the engine before the job), and the evaluation reads it: a column the engine asked a model for is scored as text, not as a closed list; rules within a row become evaluator metrics and the GUI shows the engine's route beside the evaluator's kind](0051-column-routes-on-record.md)
- [0054 — `b5_nemo_safe_synthesizer`: NVIDIA NeMo Safe Synthesizer fine-tunes the launch's base model once per table, in a fit stage ahead of generation and in an environment of its own (`packages/sdfb-nemo`); the job's vLLM server is started with every table's LoRA adapter and writes the rows; keys stay with `b2_library`; a fit is found again by the hash of what decides it; opt-in](0054-b5-nemo-safe-synthesizer.md)
- [0055 — One compatibility registry (`sdfb_core/compatibility/registry.yaml`) holds what is known about GPU profiles, model families and staged checkpoints, and one resolver decides what a launch serves with: the model stays, and a dtype, a context or a GPU it cannot run with gives way to the nearest that works, with a WARNING; the Composer DAG reads a generated mirror; the model client caps the context at the checkpoint's own and logs why a server exited](0055-serving-compatibility-registry.md)
- [0056 — A job records its adapters and their fits in BigQuery: `adapter_fits`, beside `validation_runs` and named by no flag, holds one row per table of an engine that fine-tunes (the adapter's shape, its fit's report and loss curve, and whether this job trained or reused it); the row is built from the adapter store behind a shuffle and loaded best effort, so no table, no row and no failed load can stop a job; a fit leaves its curve and its origin as two files beside a manifest that is not touched; `serving_telemetry` holds one row per generation bundle (the model client's requests and tokens, what the engine drew, and the server's latency histograms and the GPU, read on a thread of its own by one process per worker); the GUI's FINE-TUNING section follows](0056-model-side-telemetry.md)
