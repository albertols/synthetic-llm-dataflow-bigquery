# `b5_nemo_safe_synthesizer` on the local stack: what a fine-tuned row model lands

**Status:** EVIDENCE, first pass (2026-12-11). Every number is a reading on the Apple Silicon local stack ([ADR 0047](../adr/0047-local-macos-inference-and-emulators.md)): NeMo Safe Synthesizer fine-tuning on Metal, vllm-metal serving, BigQuery and GCS emulators. **Nothing here is a reading on CUDA or on Dataflow**, and none can be turned into one: a fit on this machine is a fraction of the one NVIDIA's recipe gives on its own hardware.
**Decision record:** [ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) (what the engine is, the fit stage, what is open).
**Reads beside:** [`2026-12-08-engines-compared.md`](2026-12-08-engines-compared.md), whose stored sweeps of the other engines are the comparison here, on its protocol and with its evaluator.
**Regenerate:** `uv run --no-sync python3 scripts/doc/make_b5_nemo_figures.py` (figures), `--doc` (the tables below). Every number is typed once, in that script's `MEASURED` block.

## 1. The one table measured against the other engines

![b5-nemo-realism](assets/b5-nemo-realism.png)

**Claim: on the card payments, the fine-tuned row model's rows are the hardest to tell from the source, and they are the only ones that keep a zip code with its city.** The other engines sample each column from its own distribution (`b2_library`) or couple columns through one copula or one denoiser (`b1_rag`, `b3_diffusion`). A row model writes the row left to right, so a value it writes has read the values before it: that is what the rule readings count, and what the classifier of `table.detection_auc` no longer finds.

<!-- readings:begin -->
| engine | runs | cards asked | detection AUC | pMSE ratio | source rows with a neighbour | pair trend | breaks zip → state | breaks zip → city | closer to the sample than to held-out rows |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `b1_rag` | 5 | 60 | 0.999 | 152.4 | 4.4 % | 0.677 | not read | not read | 0.511 |
| `b2_library` | 5 | 60 | 0.908 | 552.0 | 0.1 % | 0.970 | 100.0 % | 100.0 % | 0.494 |
| `b3_diffusion` | 5 | 60 | 0.999 | 162.3 | 4.6 % | 0.693 | 95.7 % | 100.0 % | 0.509 |
| `b5_nemo_safe_synthesizer` | 1 | 12 | 0.699 | 12.0 | 31.1 % | 0.953 | 0.0 % | 1.9 % | 0.509 |
<!-- readings:end -->

How to read the row for b5, and what it does not say:

- **It is one run at a fifth of the size.** The other engines' rows are means of five seeds at 60 cards; b5's is one launch at 12 cards, on an adapter stopped by the clock after fifty optimizer steps. The gaps above are many times the other engines' spread between seeds; the second pass of the campaign repeats b5 at their protocol.
- **Keys are not the model's.** `card_id` and `user_id` reach every transaction from its card, by `b2_library`'s code, as for the other engines. The readings above are about the ten columns the model writes.
- **The model invents merchants.** It writes more distinct `merchant_id` values than the source holds, so the rule that a merchant has one category breaks in most rows. Identifier-like columns are what a row model has least reason to get right, and they are candidates for `b2_library`'s side of the row.
- **No copy was found.** No landed row equals a source row, and landed rows are as close to held-out source rows as to the rows the adapter was fitted on. That is one table and one adapter trained briefly: the copy readings matter more as fits get longer.

## 2. What the model writes, and what the engine accepts

![b5-nemo-records](assets/b5-nemo-records.png)

**Claim: fifty optimizer steps take a narrow table from two accepted records in three to nearly all.** The engine checks each record against the table's own profile and record model and draws again what it refuses ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D7); no launch below came out short. The two bars are also the two settings of `nemo.fit_seconds_cap` that were run: four minutes and fifteen.

<!-- launches:begin -->
| launch | base model | columns the model writes | optimizer steps | fit | loss | records written | accepted | rows short |
|---|---|---:|---:|---:|---|---:|---:|---:|
| `b5-smoke-2 (run_local.py)` | TinyLlama 1.1B | 11 | 11 | 248 s | 0.90 → 0.70 | 607 | 385 (63 %) | 0 |
| `b5-smoke-3 (run_local.py)` | TinyLlama 1.1B | 11 | found | — | — | 492 | 308 (63 %) | 0 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 10 | 50 | 914 s | 0.90 → 0.53 | 5,035 | 4,832 (96 %) | 0 |
<!-- launches:end -->

What is refused, by reason (`nemo_sampled`):

<!-- refusals:begin -->
| launch | reason | records |
|---|---|---:|
| `b5-smoke-2 (run_local.py)` | `unknown_column` | 64 |
| `b5-smoke-2 (run_local.py)` | `invalid_json` | 44 |
| `b5-smoke-2 (run_local.py)` | `missing_column` | 36 |
| `b5-smoke-2 (run_local.py)` | `truncated` | 24 |
| `b5-smoke-2 (run_local.py)` | `range:user_id` | 22 |
| `b5-smoke-2 (run_local.py)` | `domain:channel` | 20 |
| `b5-smoke-2 (run_local.py)` | `not_object` | 8 |
| `b5-smoke-2 (run_local.py)` | `record_model` | 1 |
| `b5-smoke-2 (run_local.py)` | `type:user_id` | 1 |
| `b5-smoke-2 (run_local.py)` | `duplicate_column` | 1 |
| `b5-smoke-2 (run_local.py)` | `type:zip` | 1 |
| `b5-smoke-3 (run_local.py)` | `invalid_json` | 73 |
| `b5-smoke-3 (run_local.py)` | `range:user_id` | 32 |
| `b5-smoke-3 (run_local.py)` | `domain:channel` | 22 |
| `b5-smoke-3 (run_local.py)` | `truncated` | 19 |
| `b5-smoke-3 (run_local.py)` | `unknown_column` | 14 |
| `b5-smoke-3 (run_local.py)` | `type:user_id` | 12 |
| `b5-smoke-3 (run_local.py)` | `duplicate_column` | 12 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `invalid_json` | 109 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `missing_column` | 42 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `range:amount` | 16 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `unknown_column` | 16 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `type:merchant_state` | 10 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `domain:channel` | 6 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `truncated` | 3 |
| `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | `record_model` | 1 |
<!-- refusals:end -->

The reasons name what to do about them. `invalid_json`, `unknown_column` and `missing_column` are an adapter that has not finished learning the format, and they fall with training. `range:<column>` and `domain:<column>` are values outside what the reference sample holds: the engine refuses them by design, as `b2_library` never writes one.

## 3. What a launch costs

![b5-nemo-launch](assets/b5-nemo-launch.png)

**Claim: a cold launch is mostly the fit; a launch that finds its adapter is generation only.** The adapter is stored under the hash of what decides it (the reference digest, the columns the model writes, the base model, the served context, the `nemo` keys), so the same launch again trains nothing. A seed is not part of that key: runs that differ only by seed sample one adapter.

On the campaign's relational launch the fit was capped at fifteen minutes and the rows took ten: on this machine a narrow table lands several rows a second once the first request is sized from what earlier batches saw.

## 4. Before the engine: the feasibility spike

The question the plan put first was whether NeMo's recipe writes valid rows on a wide table at all, since the smaller row-writing recipe of [`b4_great`](2026-12-08-engines-compared.md) wrote valid rows up to about ten columns and none at 64. The spike ran NeMo's own training backend on Metal and served the adapter with vllm-metal, with scratch scripts and no engine code. "Well-formed" below is a JSON object with exactly the table's columns: the spike had none of the engine's typed checks.

<!-- spike:begin -->
| table | base model | columns | tokens a record | records an example | optimizer steps | fit | loss | peak memory | completions | well-formed records | rows a second |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `payments.transactions` | TinyLlama 1.1B | 10 | 125 | 10 | 17 | 316 s | 0.92 → 0.66 | 18.4 GB | 64 | 99.8 % | 10.3 |
| `mortgages.applications` | SmolLM3 3B | 99 | 1,464 | 2 | 22 | 1,812 s | 0.60 → 0.26 | 15.8 GB | 24 | 64.4 % | 0.12 |
<!-- spike:end -->

- **The wide table is a go**, on an adapter that saw under a tenth of one pass over its training examples.
- **It is slow here.** A 99-column record is well over a thousand tokens, and a 3B model on Metal writes one valid wide row every several seconds. The campaign lands hundreds of wide rows on this machine, not thousands.
- **Three things about Metal** went into the runtime: PyTorch's AdamW in place of the paged optimizer (it needs CUDA), an explicit device map, and the allocator's cache released after every micro-batch (without it the first wide fit ran out of memory at a few GiB of live tensors).

## 5. What was learnt building it

| Finding | Where it went |
|---|---|
| NeMo Safe Synthesizer cannot share an environment with the generator: it pins another pandas, torch and transformers, and on import it replaces the root logger's handlers | `packages/sdfb-nemo`, a standalone project run as a process (ADR 0054 D2) |
| A fit in an engine's `setup()` would run once per SDK process | a fit stage in the DAG, gated ahead of every table (D3, D4) |
| The prompt is NeMo's: rebuilding it would drift | the fit records the prompt, the token budget and the sampling values in a manifest the engine replays (D1) |
| vLLM's own documentation calls loading an adapter at run time unfit for production | adapters on the server's command line, named by the launcher before the job (D5) |
| A side input can claim columns after the launch, which would move the adapter's key under the engine | the launcher computes the key once and the context carries it (D6) |
| The first real launch could not find its weights: the fit runs in a scratch directory and the local stack names the model by a relative path | the trainer resolves the paths it hands over |
| The unit tests waited on the machine-wide fit lock while a real fit held it | the lock's port can be named, and the tests take a private one |
| Asked in small rounds, the server decodes few completions at a time | a batch's first request is sized from the share earlier batches saw; the rows do not depend on it |
| A training step's memory grows with the example's length, and NeMo's recipe assumes 40 GB | the fit halves the records an example by itself when the accelerator runs out (not yet run on CUDA) |

## 6. What this does not say

- **Anything about a GPU.** Steps a minute, memory, the valid share an hour of fit reaches on an L4 or an A100: none is measured. The image has not been built, and the image's vLLM has not met a NeMo adapter (its source says it reads one: ADR 0054, Acceptance).
- **Whether the wide tables land in the engine.** The spike's wide adapter was sampled outside the engine; the campaign's wide launches are the reading.
- **Free text.** `nemo.text_columns` has two settings ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D11) and neither has been compared on a table with model-written text.
- **Seed spread for b5.** One run a table so far.

## 7. Acceptance, keyed to what a launch logs

| Reading | Where | Holds when |
|---|---|---|
| every table is fitted before any generates | `nemo_fit_published` or `nemo_fit_cached` for each table precedes the first `batch_start` | always |
| a repeat launch trains nothing | `nemo_fit_cached` for every table, no `nemo_fit_begin` | same reference sample, base model and `nemo` settings |
| no batch is padded | `nemo_sampled short=0`, or the shortfall named | `short` is the rows a batch could not get inside four draws a row |
| keys by construction | `peek.py fk <model>`: no orphan, no duplicate key | every relational launch |
| the model's rows are accepted | `valid / drawn` of `nemo_sampled` | above nine in ten on a narrow table after fifteen minutes of fit on this machine |

## 8. Figure provenance

| Figure | File | Content | Source |
|---|---|---|---|
| realism | `assets/b5-nemo-realism.png` | four of the evaluator's readings on `payments.transactions`, an engine a row | b5: the campaign run named in the launches table; others: stored five-seed sweeps (`b1-master`, `b2v2-copula`, `b3-fixed`) |
| records | `assets/b5-nemo-records.png` | per launch, the records the model wrote by fate | sums of `nemo_sampled` over each launch |
| launch | `assets/b5-nemo-launch.png` | a launch's seconds: fit, rows, the rest | `nemo_ready`, `batch_done` and the launch's first and last log lines |

Palette: the engines-compared figures' hue per engine, plus one for b5, checked on each regeneration (OKLab separation between neighbours); every mark carries its value, and stacked parts have a legend. External sources are cited in [ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md).
