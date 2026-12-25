# Architecture Decision Records

Each ADR records one decision that limits future work, and why we took it.

**A decision never changes in place.** A new ADR replaces it, and the old one names its successor. The text around a decision may be shortened. The ADR then links its full text at the last tag that held it ([ADR 0057](0057-diagrams-and-plain-english.md)).

## When to write an ADR

Write one when you:

- choose a technology that limits later work, such as a model family, a registry or a region
- reject a managed service or a dependency for a reason that is not obvious
- set a convention for the whole project
- reverse an earlier decision

Do not write one for:

- details that the code shows
- recipes, which belong in `.claude/skills/`
- notes about a task, which belong in the [roadmap](../ROADMAP.md) or the task tracker

## Format

The file is `docs/adr/NNNN-short-kebab-title.md`. Its sections are:

| Section | Content |
| :-- | :-- |
| **Status** | `PROPOSED`, `ACCEPTED`, `SUPERSEDED` or `WITHDRAWN`, with the date and a link to the ADR that amends or replaces it |
| **Context** | The situation that forces a decision |
| **Decision** | The choice |
| **Consequences** | What it gives, what it costs and what it forbids |
| **Alternatives** | What we did not choose, and why (optional) |

Keep it compact, and keep what you explored: options, measurements, dead ends and revisions. Follow the [documentation skill](../../.claude/skills/visual-first-documentation/SKILL.md). Code cites decisions by number (`ADR 0027 D2`), so never renumber them.

## Index

Read the ADR for which part a later one changed. Numbers 0052, 0053 and 0056 belong to open pull requests.

| ADR | Decision | Status |
| :-- | :-- | :-- |
| [0001](0001-no-managed-gcp-services.md) | No managed GCP services in the serving path | Accepted, amended by 0014 and 0042 |
| [0002](0002-gemma-4-model-shortlist.md) | Gemma 4 family as the M1 model shortlist | Accepted |
| [0003](0003-jfrog-image-registry.md) | Private container registry | Withdrawn, replaced by 0015 |
| [0004](0004-europe-west3-region.md) | `europe-west3` as the M1 Dataflow region | Accepted |
| [0005](0005-live-select-reference-data.md) | Reference rows come from a live `SELECT`, and how many to take | Accepted |
| [0006](0006-generation-engine-abc.md) | One engine interface and one model client protocol | Accepted |
| [0007](0007-dry-documentation-policy.md) | One home for each fact, in documents and code | Accepted, amended by 0057 |
| [0008](0008-ci-driven-builds.md) | CI builds the container images, never a laptop | Accepted, amended by 0016 |
| [0009](0009-single-flex-template-image.md) | One image for the launcher and the workers | Accepted |
| [0010](0010-m4-local-smoke-mlx.md) | Local test on a Mac with MLX | Superseded by 0047 |
| [0011](0011-adopt-beam-vllm-model-handler.md) | Serve the model with vLLM through Beam's handler | Accepted, amended by 0014 |
| [0012](0012-enterprise-image-build.md) | Image build on a restricted network | Withdrawn, replaced by 0015. Two rules stay. |
| [0013](0013-distribution-estimator-spine.md) | The LLM estimates distributions and never writes each row | Accepted, `b5` is the exception (0054) |
| [0014](0014-vllm-model-client-owns-server.md) | `VLLMModelClient` owns the vLLM server | Accepted, extended by 0050 |
| [0015](0015-worker-image-via-artifact-registry.md) | Workers and launcher pull the image from Artifact Registry | Accepted |
| [0016](0016-personal-gcp-cloud-build.md) | Cloud Build builds the images of a personal project | Accepted |
| [0017](0017-custom-rag-layer-over-beam-ml-rag.md) | Our own RAG layer, not `apache_beam.ml.rag` | Accepted, amended by 0019 |
| [0018](0018-parallel-batched-freetext-pools.md) | Free-text pools: several answers per request, columns in parallel, a cache | Accepted, amended by 0020, 0033 and 0050 |
| [0019](0019-rag-population-scoped-to-consumers.md) | Embed only what the engine reads, and leave the GPU before vLLM starts | Accepted, amended by 0034 |
| [0020](0020-freetext-pools-as-persisted-artifact.md) | Free-text pools are stored in BigQuery | Accepted, amended by 0023 |
| [0021](0021-relational-contract-in-descriptions.md) | Relationships in table descriptions | Superseded by 0032. Three rules stay. |
| [0022](0022-stats-driven-generation.md) | Source statistics as a limited input to generation | Accepted, amended by 0033 |
| [0023](0023-source-domain-pool-rejection.md) | A pool value must not exist in the source | Accepted |
| [0024](0024-structured-prompt-constraint-templates.md) | Structured prompt constraints in column descriptions | Accepted, amended by 0027, extended by 0028 |
| [0025](0025-marginal-fidelity-by-construction.md) | Each column follows its source distribution by construction | Accepted, amended by 0026, extended by 0048 |
| [0026](0026-measurement-first-mask-integrity.md) | Fix the measurement first, then the shapes and the integer copies | Accepted, amended by 0027 and 0028 |
| [0027](0027-verified-wave4-operational-integrity.md) | Build stamp, live schema first, and a better integer scrub | Accepted, amended by 0028 and 0033 |
| [0028](0028-constraint-router-relational-plan.md) | A constraint goes to the cheapest generator that satisfies it | Accepted, amended by 0029, 0030 and 0035. Built in part. |
| [0029](0029-fk-model-scenarios-and-history-mappings.md) | Launch scenarios for related tables, and stable aliases in reports | Accepted, amended by 0030 and 0032 |
| [0030](0030-single-job-relational-generation.md) | Related tables generate in one Dataflow job | Accepted, amended by 0031, 0034, 0035 and 0036 |
| [0031](0031-joint-fk-key-draws.md) | Foreign keys are drawn as whole tuples | Accepted, amended by 0035 and 0036 |
| [0032](0032-relationships-as-config.md) | Relationships are configuration, not descriptions | Accepted, supersedes 0021 |
| [0033](0033-pool-ladder-integrity-at-scale.md) | Free-text pool builds that survive large runs | Accepted, amended by 0034 and 0050 |
| [0034](0034-generation-throughput-single-barrier-shared-engines.md) | Generation throughput: one dedup barrier, one engine per process, a full fleet from the start | Accepted |
| [0035](0035-pk-capacity-fk-bound-members.md) | Primary key capacity counts foreign key and category columns | Accepted, amended by 0036 |
| [0036](0036-parent-driven-fanout-generation.md) | Children are generated from their parent's landed keys | Accepted, amended by 0037 and 0038 |
| [0037](0037-multi-parent-children.md) | A child can have several parents | Accepted, amended by 0038 |
| [0038](0038-measured-conflicts-adjust-the-model.md) | When the source contradicts the model, the launch adjusts the model and says so | Accepted |
| [0039](0039-row-projection-before-the-graph.md) | A launch shows its row counts before it builds the graph | Accepted |
| [0040](0040-dsg-donation-golden-source-sync.md) | This repository is the source of the Dataflow Solution Guides copy | Accepted |
| [0041](0041-evaluation-standalone-package.md) | Evaluation is a separate package and a separate job | Accepted |
| [0042](0042-self-hosted-platform-gui.md) | A self-hosted GUI may read the project's tables | Accepted, extended by 0047 |
| [0043](0043-generator-config.md) | One typed configuration file holds every setting | Accepted, amended by 0055 |
| [0044](0044-generation-record.md) | `validation_runs` records what generated each run | Accepted |
| [0045](0045-whole-model-launches.md) | `tables: all` generates a whole model in batch jobs | Accepted |
| [0046](0046-driving-key-candidate-keys.md) | A key that drives a grandchild must be unique in its table | Accepted |
| [0047](0047-local-macos-inference-and-emulators.md) | The pipeline on a Mac, with a real LLM and emulators | Accepted, supersedes 0010 |
| [0048](0048-row-coherent-sampling.md) | The columns of a row are drawn together | Accepted, the default (`row_structure: coupled`) |
| [0049](0049-b2-sdgx-joint-model.md) | `b2_library` ties the columns of a row together with its own copula | Accepted on the local stack, revised 2026-12-06, not run on Dataflow |
| [0050](0050-llm-requests-sized-and-observable.md) | Requests to the LLM are sized and measurable | Accepted, both settings are defaults. Amended by 0055. |
| [0051](0051-column-routes-on-record.md) | A run records how it produced each column | Accepted |
| [0054](0054-b5-nemo-safe-synthesizer.md) | `b5_nemo_safe_synthesizer` fine-tunes a model per table | Proposed, amended by 0055 |
| [0055](0055-serving-compatibility-registry.md) | One registry says what each model can be served with | Proposed |
| [0057](0057-diagrams-and-plain-english.md) | draw.io and D2 diagrams, and short plain English | Accepted |
