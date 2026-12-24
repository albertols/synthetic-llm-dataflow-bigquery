---
title: "LLM and Statistical Synthetic Data with Dataflow — Part 1: why, what, and the shape of the machine"
series_index: 1
sources:
  - README.md
  - docs/DDL_CONTRACT_GUIDE.md
  - docs/adr/0013-distribution-estimator-spine.md
  - docs/adr/0014-vllm-model-client-owns-server.md
  - docs/adr/0022-stats-driven-generation.md
  - docs/adr/0024-structured-prompt-constraint-templates.md
  - docs/adr/0028-constraint-router-relational-plan.md
  - docs/adr/0030-single-job-relational-generation.md
  - docs/adr/0031-joint-fk-key-draws.md
  - docs/adr/0032-relationships-as-config.md
  - docs/adr/0033-pool-ladder-integrity-at-scale.md
  - docs/adr/0036-parent-driven-fanout-generation.md
  - docs/adr/0041-evaluation-standalone-package.md
  - docs/adr/0048-row-coherent-sampling.md
  - docs/adr/0054-b5-nemo-safe-synthesizer.md
figures:
  - docs/assets/diagrams/architecture-overview.svg
  - docs/assets/diagrams/validation-lines.svg
  - docs/assets/diagrams/column-routes.svg
  - docs/designs/assets/stats-inverse-cdf.png
  - docs/designs/assets/fk-orphan-rate.png
medium_url: null
status: Draft
synced_at_commit: 0c15757
---

# LLM and Statistical Synthetic Data with Dataflow — Part 1: why, what, and the shape of the machine

*Self-hosted LLM generation on Apache Beam, Dataflow and BigQuery. This is the series
behind the Apache Beam Summit 2025 session "Building Banking Synthetic Data
for a Lakehouse with Gemma" ([Beam Summit](https://beamsummit.org)).*

After a year of prototypes, the results were good enough to open-source the
repository under Apache-2.0. This series explains how it works, and why.

## The problem nobody is allowed to solve the easy way

For 15 years, every data team I have worked with has had the same
conversation. Someone needs realistic rows outside production: for an
integration test, a demo, an ML prototype or a partner. The table they need is
the one they cannot copy: accounts, movements, customer records.

Regulated industries such as banking block the easy exits:

- **Masking** degrades the statistics you wanted to keep. Masked joins stop
  joining, and masked amounts lose their skew.
- **Manual fixtures** do not scale past a demo. They encode one engineer's
  guesses about the data.
- **"Just ask ChatGPT for lookalike rows"** sends a real schema and real values
  to an external API. In a regulated industry, that sentence ends the meeting.

So the interesting version of the problem has hard constraints. Produce
**fictitious but realistic rows for any BigQuery table**, from its DDL and a
bounded reference sample. **No data, prompt or model call leaves your own cloud
project.** That means open-weight models only, no external LLM API, and no model
hub at runtime. Copying is something you prevent and measure, not something you
hope about.

### The questions I get first

- **Do you need the RAG engine (`b1_rag`)?** No. `b2_library` samples each column
  from its statistics, and the LLM writes only the free text. One flag swaps them.
- **Embedders and an index?** `b1_rag` embeds the sample with a small open-weight model,
  `bge-small-en-v1.5`, and searches it with exact FAISS. At 10,000 rows, approximate
  search saves nothing.
- **What does retrieval do?** It picks the example values that the prompt shows. Part 4
  is the deep dive.
- **Which LLM do you need?** Bring your own open-weight checkpoint. Qwen and Gemma are
  tested, and a registry says which GPU and precision each one needs.
- **Can you steer one column?** Yes. A JSON `llm_prompt_constraint` in the column's
  description sets a format, a pattern, allowed values or a prefix.
- **What statistics do you need?** Deciles, distribution shape, copy rate, entropy and
  interpolation. Part 8 teaches that list.
- **Does it scale?** A measured run sustained 10M rows at about 6.3k rows/s.

## The shape of the machine

One Dataflow job reads a table's DDL and a deterministic reference sample of at
most 10,000 rows. It generates rows on GPU workers, where a **vLLM server runs
inside the worker**. It validates everything in the pipeline, then writes to
BigQuery: the landing table, a dead-letter queue (DLQ) and an audit row.

*One Dataflow job generates parent and child tables, and nothing leaves the
project boundary:*

![One Dataflow job plans the row batches, generates rows with a vLLM server on its own GPU, validates them and writes landing tables, a dead-letter table and a summary](../assets/diagrams/architecture-overview.svg)

That is the generation half. The other half is the guardrail. An LLM can
invent a category that does not exist, bend a format, or repeat what it saw. So
no generated row lands before it clears the checks:

*The LLM proposes and the gates decide. Rejected rows land in the DLQ with their
error context, and too many blocking defects fail the job:*

![Each row passes the foreign key, Pydantic, Pandera and uniqueness checks; rejected rows go to the dlq table, and the blocker gate reads the counts after the load](../assets/diagrams/validation-lines.svg)

1. **Foreign keys.** A key drawn from a parent's pool must exist in that parent.
2. **Pydantic, per record.** Each value matches the source contract and the type of
   its landing column. A value that BigQuery itself refuses at load time would fail the
   whole load job, so the check runs before the load.
3. **Pandera, per batch.** The batch schema derives from the same contract, so the
   two cannot drift apart.
4. **Uniqueness.** Duplicate rows, primary keys and identity values are measured, and
   removed in the default mode.

After the load, the blocker gate compares the share of blocking defects with a
budget: 20 % in dev, 5 % in uat, 1 % in prd. Above it, the job fails.

One thing the job does not do is compare the landed rows with the source. The pool
filter keeps source values out of generated text. An optional, CPU-only second job measures copies
and fidelity in what landed. That evaluator is Part 10.

Three decisions define the architecture:

1. **The LLM runs O(1) times per run, never per row.** One prompt per row is
   unaffordable at 10M rows. Instead, the LLM writes a *pool of values per
   column, once*, and vectorized NumPy builds the rows.
2. **The LLM server lives inside the Beam worker.** Each worker copies the
   checkpoint from Cloud Storage to local SSD once. It then spawns one vLLM server,
   which its threads and processes share. There is no Vertex AI and no external serving layer.
3. **The engines are interchangeable behind one interface.** `b1_rag` retrieves
   representative examples for the prompt and keeps the relations between columns.
   `b2_library` samples each column on its own. Validation and audit
   do not change.

A third, opt-in engine is the exception to the first decision.
`b5_nemo_safe_synthesizer` fine-tunes the model once per table, and the model then
writes every row.

## One plan per run: how each column type is synthesized

The most useful log line that the pipeline emits is the `generation_plan`. For
every column, it names the strategy that produces the values. With it, you can audit a run
from the worker logs alone.

*Every column takes exactly one route. Free text is the only route that
reaches the LLM on its own, and a constraint in the DDL can send more columns there:*

![Constants, numbers, dates, categories, identifiers and keys come from NumPy; free text, or a column with route llm, comes from a pool that vLLM writes](../assets/diagrams/column-routes.svg)

- **Numbers and timestamps are not sampled uniformly.** Real amounts cluster and real events
  burst, and a uniform draw flattens both. An inverse CDF puts values where the
  source is dense. `b2_library` reads it from 11 deciles, and `b1_rag` from the whole
  sorted sample:

  *Inverse-CDF sampling keeps the shape of the distribution, and uniform sampling
  destroys it:*

  ![Inverse CDF](../designs/assets/stats-inverse-cdf.png)

- **Categoricals never invent a category.** A 40 % / 35 % / 25 % split of payment
  types stays that split, within sampling noise.
- **Identifiers do not reach the LLM by default.** Account-number-shaped strings come from
  mask tables and per-position alphabets. With the source domain attached, a value that
  exists in the source is drawn again.
- **Free text goes to the LLM,** which fills a bounded pool of novel values under
  guided JSON decoding. The run samples from that pool. If the LLM path is unhealthy, the run
  fails (`strict_freetext`). A silent fallback to source values would be a privacy leak
  with a green checkmark.
- **You can send any STRING column to the LLM.** Set `route: "llm"` in the column's
  `llm_prompt_constraint`. On an INT64, the run warns
  (`prompt_constraint_route_unsupported`) and keeps the typed route.

Part 2 covers the free-text route, and Part 8 the statistics.

<!-- vale SDFB.Hyperbole = NO -->
## The flagship result: referential integrity by construction
<!-- vale SDFB.Hyperbole = YES -->

Many tools generate one table. The harder case is relational: a parent table *and* its
child. **Every foreign key in the child must resolve to a generated parent row**, by
construction and not by repair.

You declare relationships in versioned YAML, never in table descriptions. One
Dataflow job generates parents first. Each landed parent key then gets its own children, in
the number that the source's parent-to-child ratio suggests. Any other foreign key is drawn
as a **whole key tuple**. A drawn key with no parent goes to the DLQ
as `fk.orphan` and does not land.

*Drawing the columns of a foreign key independently produces orphans. Drawing whole key
tuples produces none:*

![FK orphan rate](../designs/assets/fk-orphan-rate.png)

The acceptance pair ran at 1M and 10M rows per table. It landed **0 orphans in
10,000,000 child rows**, verified by an independent SQL full join. An early two-table
run, which drew each key column on its own, had produced 81.8 % orphans. Part 6
explains the difference.

## The vocabulary this series will use

Each term means what the code does:

1. **Reference sample:** the deterministic sample of at most 10,000 source rows that the
   column profiles come from.
2. **Fidelity:** how closely the synthetic statistics match the source's.
3. **Memorization:** a synthetic row or value that repeats a real one. It is measured
   after the run.
4. **Copy rate:** the share of a column's synthetic values that appear verbatim in the
   source.
5. **Pool:** a bounded, deduplicated set of LLM-written values for one free-text column,
   built once and sampled with replacement. It is why the LLM cost is O(1).
6. **Guided JSON decoding:** the decoder can only produce tokens that fit a schema.
7. **DLQ:** the table that receives every rejected row, with its error context.
8. **Blocker gate:** the check that fails the job when blocking defects exceed
   the environment's budget.
9. **Decile vector:** 11 quantiles that summarize the shape of a column.
10. **Entropy:** how evenly a column's values spread. It shows a collapsed generator.
11. **Orphan rate:** the share of child rows whose foreign key matches no parent.
12. **Generation plan:** the log of the strategy that each column got.

The project's [glossary](../GLOSSARY.md) has the rest.

## Where this series goes

1. **This article:** why, what, and the shape of the machine.
2. **Type system and free text:** the router, pools, thresholds and failovers.
3. **Common runtime:** the CPU/GPU split, vLLM inside Beam, uniqueness, the DLQ and
   autoscaling.
4. **`b1_rag` deep dive:** embedders, FAISS and the choice of examples.
5. **`b2_library` deep dive:** statistical sampling behind the same privacy gates.
6. **Relational generation by construction:** the story of 0 orphans in 10M rows.
7. **Integration testing with GitHub agents:** prompts as test interpreters, and
   redacted evidence.
8. **Stats, stress and scale:** the fidelity math and the 1M/10M performance anatomy.
9. **CI/CD and infrastructure:** Flex Templates, registries, precision and GPU machines.
10. **Evaluation framework:** scoring landed tables against their source.

Do you run Beam or Dataflow in production, or work on synthetic data or LLM serving?
Would you have made one of these decisions differently? Tell me in the comments. Corrections and
"have you tried X" both feed the backlog.

---

*Provenance (dropped on Medium): sources and figures are in the front-matter. Claims about the
code were verified at commit `0c15757`. The orphan and throughput measurements date from
v0.1.0. The Apache Beam firefly mascot in the draw.io figures is © the
Apache Software Foundation (beam.apache.org/community/mascot/, retrieved 2026-09-01, ASF
trademark) and identifies Apache Beam. The GCP product icons are Google's official diagram set.*
