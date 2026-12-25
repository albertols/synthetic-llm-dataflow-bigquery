# ADR 0053 — `b4_great`: a fine-tuned language model writes whole rows, on the local loop only

**Status:** ACCEPTED on the local loop only (2026-12-05). `run_local.py` and `loop.py` offer the engine, and nothing else does. The Dataflow path is [designed and not built](#the-dataflow-path-designed-not-built).
**Evidence:** a feasibility spike of 2026-12-05 on an Apple M6, on one table. Its script and reports are not in the repository. Sweeps through the loop followed on 2026-12-07: [the engines compared](../designs/2026-12-08-engines-compared.md), §6.
**Exception to:** [ADR 0013](0013-distribution-estimator-spine.md), which forbids decoding the bulk rows one by one. This engine does exactly that, opt-in, so that the method can be measured. ADR 0013 stays in force for `b1_rag` and `b2_library`.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md) (nothing managed, no external API). [ADR 0006](0006-generation-engine-abc.md) (the engine contract). [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md) and [0046](0046-driving-key-candidate-keys.md) (keys and fan-out are not the model's). [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (one engine per process). [ADR 0043](0043-generator-config.md) (catalogued keys). [ADR 0047](0047-local-macos-inference-and-emulators.md) (the local stack).
**Full text:** [this record before it was shortened](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/7d14472/docs/adr/0053-b4-language-model-row-writer.md)

## Context

`b1_rag` and `b2_library` draw each column from a distribution that is fitted once. That makes a million rows cheap. It also limits what they know about a row. `b2_library` samples every column on its own. `b1_rag` ties columns with one Gaussian copula and a set of verified rules ([ADR 0048](0048-row-coherent-sampling.md)). Neither reads a row the way it was written.

GReaT does ([Borisov et al., ICLR 2023](https://arxiv.org/abs/2210.06280)). It writes each row as a sentence, fine-tunes a small causal language model on the sentences, and samples new ones. The next-token distribution is then a joint distribution over the row, whatever the column types.

ADR 0013 rejected the method on cost, and that argument has not moved: decoding is per row and per token. What moved is that the local loop can now score any engine against the same source. The method is admitted under three conditions. It is opt-in, it is local only, and it weakens no hard constraint.

## Decision

![In setup the engine chooses columns, writes the reference rows as sentences and fine-tunes a local base model; each batch then samples sentences, draws refused ones again, and merges the model's columns with those of b2_library](../assets/diagrams/b4-row-model.svg)

*The model is fitted once per worker process. A refused sentence is drawn again within a bound (`engine.py::_fit_row_model`, `_sample_rows`).*

A row becomes one sentence, with its columns in a new random order for every training example:

```text
carrier is north, parcels is 3, fee is 12.50, due_on is 2026-03-01
```

| The column is | Written as | A sampled value is accepted when |
| :-- | :-- | :-- |
| categorical: a string, boolean or date of few values | the value; `(empty)` for an empty string | the reference rows hold it |
| INT64 | digits | it is an integer inside the observed range |
| FLOAT64 | ten significant digits | it is finite and inside the observed range |
| NUMERIC, BIGNUMERIC | fixed point at the declared scale | it has exactly that scale and is inside the range |
| a date or time type, or a string column that holds instants in one format | ISO text to the second; for a string, its own format | it is a real instant inside the profile's range, or one of its sentinels |
| any of these, NULL | `None` | the column is NULLABLE |

A sentence is also refused when a part has no ` is `, or when a column is unknown, written twice or missing. So is one that does not end inside its token budget. The [engine README](../../packages/sdfb-core/src/sdfb_core/engines/b4_great/README.md) lists the reason codes.

### D1 — The method in our own code, not the published package

The spike installed `be-great` 0.0.14 (MIT) beside torch 2.11.0, transformers 5.8.1, numpy 2.3.5 and pandas 3.0.3 on CPython 3.14.10. Nothing was downgraded, and its CPU fit works. It is still not adopted:

- It saves the fitted model as a pickle (`torch.save` to `model.pt`).
- It has no typed rejection of what it samples, and no time cap on the fit.
- As shipped, it ran out of memory on the Mac's GPU, because it pads each batch to its longest row. A pad-to-16 patch of its collator made it fit.
- It adds five dependencies that the lock does not hold: `datasets`, `accelerate`, `scikit-learn`, `scipy` and `chugchug`.

The method is a serialisation, a standard fine-tuning and a parser. `engines/b4_great/` implements it on `transformers` and `torch`, which the `embedding` extra already brings. **The engine adds no dependency, and `uv.lock` does not change.**

### D2 — The base model is a local directory, and nothing is pickled

- **`great.base_model_uri` names a directory.** When it is empty, the default, a launch stops in `setup()` and says what to set. A hub name or a `gs://` location is refused before `torch` is imported.
- **The Hub is out of reach.** The loader sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` before it imports `transformers` ([offline mode](https://huggingface.co/docs/transformers/installation#offline-mode)). Every load also passes `local_files_only=True`, in case another component imported the library first.
- **Only [safetensors](https://github.com/huggingface/safetensors) weights load.** A directory with only a pickled checkpoint does not.
- **The fitted weights stay in the process's memory.** Nothing goes to disk. A pickled copy of the engine carries no model and must be set up again.

The base model is [distilgpt2](https://huggingface.co/distilbert/distilgpt2): 82 M parameters, a context of 1,024 tokens, 339 MB. Its model card says Apache-2.0, and its repository has no LICENSE file. `bootstrap_macos.sh --great_weights` fetches it once, at one revision, and checks the sha256 of the weights.

### D3 — What the model does not write

The engine extends `B2LibraryEngine`. A batch is `b2_library`'s batch, with the model's values over the columns that the model writes. `b2_library`'s own code, not a copy, does the rest.

| Outside the model | Generated by |
| :-- | :-- |
| primary keys, identity columns, adopted candidate keys | `b2_library` and the generate DoFn |
| foreign-key tuples; a driven child's inherited key, fan-out and PK cells; conditional edges | `generate_for_keys` and the joint key draws |
| free text, shaped identifiers | the bounded pool and the shape templates (`FreeTextHook`) |
| constants; nested and REPEATED columns; JSON, BYTES, GEOGRAPHY | `b2_library`'s profile |
| columns past the limits of D5, or that a sentence cannot carry | `b2_library`'s samplers, named in `great_columns_fallback` |

The branch that only builds free-text pools fits no model.

### D4 — A refused row is drawn again, never padded

A sentence that fails a check is discarded whole. Nothing is repaired, clipped or completed from a reference row. One request draws at most four sentences per row that it was asked for.

What is still missing is **not emitted**. The engine contract allows a short batch, and `great_sampled` counts it (`short=`, a WARNING) with the reasons. For a driven child, some children of some parent keys are then missing.

Nothing asks again for those rows, and they are not dead-letter rows. A launch with rejections therefore lands fewer rows than `num_rows`, and the blocker gate does not see it. Only a table that lands no row at all fails ([ADR 0039](0039-row-projection-before-the-graph.md)).

### D5 — A wide table is split between the model and `b2_library`

`setup()` measures what each column costs in tokens, with the model's own tokenizer. It keeps the leading columns in schema order, up to `great.max_columns` (64) and up to 0.8 of the model's context on average. The rest are `b2_library`'s, and the log gives the limit that each one is past. A row longer than the context is not a training example.

The spike measured about 11.0 tokens per column on an invented schema. It trained no wide table.

| Columns | Tokens per row | Share of the context |
| --: | --: | --: |
| 60 | 661.6 | 65 % |
| 80 | 878.1 | 86 % |
| 100 | 1,100.2 | 107 %, every row too long |

About 92 columns of that shape fill the context. Columns left to `b2_library` are drawn independently of the model's. Schema order is the simplest rule to explain, not a measured choice.

### D6 — A row starts from one column's marginal, at temperature 1.0

As in the paper, a row starts from `column is value,`, with the value drawn at its share of the reference rows. The start column is the categorical column with the fewest values.

- Rows with the same start value are decoded together. Their prompts have equal length, so no padding is needed.
- A refused row is drawn again from the same start, so that column keeps its marginal whatever is refused.
- Without a categorical column, a row starts from nothing.

Sampling uses the whole vocabulary, with no top-k and no nucleus. `great.temperature` is **1.0**, which samples the distribution that the model learned. [Consequences](#consequences) shows what 0.7 costs.

### D7 — CUDA or CPU, never MPS

The engine uses CUDA when the process has it, and the CPU otherwise. It never picks Apple's MPS, and no key asks for it. On a Mac, the GPU shares its memory with the local model server. The spike saw the Metal pool reach 8.05 GB during a fit. A local fit therefore runs on the CPU, bounded by `great.fit_seconds_max`.

### D8 — Offered on the local loop only

The engine is in the registry and passes the contract tests of the other engines. Only `run_local.py` and `loop.py` offer it. The Composer DAG, the Flex template and the Dockerfile do not know the name, and a unit test holds that.

### D9 — Eight keys, one test marker

- **The fit:** at most `fit_steps` (1500) or `fit_seconds_max` (900), whichever comes first. `fit_batch_size` is 32. `learning_rate` (0.0001) is the AdamW peak after 20 warm-up steps, and then falls linearly to zero.
- **The rows:** `temperature` (1.0, D6), `max_columns` (64, D5), and `sample_batch` (100 rows per decoding call).
- **The model:** `base_model_uri` (empty, D2).

None has a flag, and none shapes a persisted cache. Steps, batch, learning rate, temperature and sampling batch are the spike's.

Tests that fit and sample carry the opt-in marker `torch`, because the default environment has neither `torch` nor `transformers`. They fine-tune a random model of a few tens of thousands of parameters, in a second or two on a CPU.

Run that marker on its own, and run the gates without the `embedding` extra, as CI does. `torch` and `faiss` each bring an OpenMP runtime, and one macOS process cannot hold both.

## Alternatives considered

- **Depend on `be-great`.** Rejected in D1.
- **Ask the served model to write rows in context, with no fine-tuning.** It needs no second model, but the literature finds that it fails on categories.
  - [Pelusi, Braghin and Trombetta](https://arxiv.org/abs/2606.11961) report that examples in the prompt improve numeric columns. Categorical columns of 12 to 494 values keep a total variation distance of at least 0.21, even with 100 examples.
  - Fine-tuning on a tenth of each table lowered the mean categorical distance by a factor of 4.5 to 5.8.
  - The fine-tuned samples were also closer to the original records. This engine takes that trade, which is why its acceptance asks what is copied.
  - It is also the per-row use of the large model that ADR 0013 exists to prevent.
- **[REaLTabFormer](https://arxiv.org/abs/2302.02041).** It writes a parent table with GPT-2, and a child table with a sequence-to-sequence model. The child half repeats what ADR 0036 and 0037 do by construction. The parent half is a second training recipe to maintain. Not tried.
- **Constrain the decoding so that every sentence parses.** It removes the rejections, but it renormalises the distribution at every token. That moves the marginals, and a discarded whole row does not. Left out until rejection is shown to cost too much.
- **Leave the method out.** The cost argument stands. It does not say what the method lands on this project's tables, and the loop can.

## Consequences

### What the spike measured

One public table of card payments, 2,000 reference rows, 9 columns, the Hub switched off. The spike used its own script, so **these are not measurements of the engine**. It fitted and sampled on the Mac's GPU, which the engine does not use (D7). Its CPU figures describe a local launch.

The fit ran 1,500 steps of 32 rows in 664.8 s. The loss went from 5.29 to 0.82, a row took 60.1 tokens, and the Metal pool peaked at 8.05 GB.

| Sampling | Valid typed rows | Valid rows per second |
| :-- | --: | --: |
| GPU, batch 100, temperature 0.7 | 98.9 % | 85.9 |
| GPU, batch 100, temperature 1.0 | 95.3 % | 76.5 |
| GPU, batch 500, temperature 1.0 | 95.4 % | 116.6 |
| CPU (6 threads), batch 100, temperature 1.0 | 96.2 % | 19.5 |

| Aggregate | Source | Temperature 1.0 | Temperature 0.7 |
| :-- | --: | --: | --: |
| share of the three commonest merchant categories | 0.3225 | 0.3382 | 0.4476 |
| amount, mean | 44.30 | 43.88 | 19.35 |
| amount, standard deviation | 93.65 | 122.92 | 49.97 |
| Spearman, amount × hour of day | 0.164 | 0.015 | 0.017 |
| online payments with no merchant state | 1.000 | 1.000 | 1.000 |
| rows identical to a training row | | 0.000 | 0.000 |

- **A temperature of 0.7 buys validity with fidelity.** The commonest categories take 45 % of the rows against 32 % in the source, and the mean amount more than halves. At 1.0 both stay close, for 3.6 points of valid rows. So 1.0 is the default.
- **A hard dependency was kept, and a weak one was not.** Every online payment came out with no merchant state, as in the source. The correlation of amount and hour fell from 0.164 to 0.015. This is one table and two pairs: the method can carry a rule, and nothing more is shown.
- **What was refused.** At temperature 1.0, 250 of 5,300 rows: 99 for an invalid timestamp and 74 for a column written twice. Then 19 for an unknown column, 16 for a missing one and 12 for a missing separator. The last 30 were 28 values of the wrong type in four other columns, and 2 NULLs that the column does not allow.
- **It is slow, as ADR 0013 said.** 5,000 valid rows took 45 to 66 s on the GPU, and would take about 4.3 minutes on the CPU. The spike extrapolates a million rows to 2.4 to 3.6 hours on the GPU and about 14 hours on the CPU, plus the fit.
- **Offline holds.** With the network blocked, loading, sampling (1,046 valid rows of 1,100) and 30 training steps completed. An audit hook recorded no connection, DNS or socket event.
- **Not verified by the spike:** a million rows, any wide table, a second base model, and fidelity beyond the table above.

### What the loop measured since

The sweeps of 2026-12-07 ran the engine itself, with a fit of 900 s on the CPU ([full tables](../designs/2026-12-08-engines-compared.md#6-b4_great-on-this-machine-narrow-tables-only)):

| Dataset | Columns the model writes | Rows valid |
| :-- | --: | :-- |
| payments | 5 | 97.1 % |
| accidents | 8 | 66.0 % to 90.2 % over five seeds |
| claims | 29 | 6.5 %, 0.8 % and 0.1 % |
| housing | 55 | 0 of 1,664 |
| mortgages | 64 | 0 of 12,864 |

- **It writes valid rows up to about ten columns** with this base model and this fit. On the claims, 95 of 5,000 beneficiaries landed.
- **It kept none of the tied pairs.** On the accidents, an independent check of the first seed found all 6 of the source's tied pairs lost. `b2_library` without its copula also loses all 6, and `b1_rag` loses 4.
- **It is slow.** A launch of the accidents took 3,204 s, against 289 s for `b1_rag`.

[ADR 0054](0054-b5-nemo-safe-synthesizer.md) took the method further, with a larger model and a longer fit.

### What follows from the design

- **Setup takes minutes, per worker process and table.** `great.fit_seconds_max` bounds it at 15 minutes by default. All threads of a process share one engine, and one thread at a time uses the model.
- **Instants are written to the second,** whatever the source holds.
- **The profile's age floor refuses rows.** `b2_library` raises the floor of a temporal column to ten years before now when its range straddles that point (`generation.temporal_max_age_years_b2`). The model learns the older instants too, and each one that it writes is refused.
- **An integer code is a number.** The model may write an integer inside the observed range that no source row holds. `b2_library` does the same, by interpolation.
- **Some single values are copied.** Categories are the source's, as with `b2_library`. A number or an instant may also return exactly as a reference row holds it, which interpolation does not do. The spike counted identical rows (none), not single values.
- **`generation.similarity` does not reach the model.** It still shapes the columns that `b2_library` samples. The model's setting is `great.temperature`.
- **A second model shares the worker.** On a Mac it takes CPU and memory beside the model server. On Dataflow it would share the GPU with vLLM, which the design below must solve first.

## The Dataflow path (designed, not built)

![Designed, not built: a fine-tune stage reads the reference rows and the base model, writes fitted weights to Cloud Storage, and the generate DoFns load them](../assets/diagrams/b4-dataflow-design.svg)

A fit in every worker process repeats minutes of GPU work, and gives a slightly different model in each. On Dataflow the fit would be one stage per table:

1. **Fine-tune once per launch and table, on one L4**, ahead of generation, as the free-text pool branch runs ahead of it ([ADR 0020](0020-freetext-pools-as-persisted-artifact.md)).
2. **Write the fitted weights to GCS as safetensors.** Their key is the reference digest, the base model and the `great` keys that shape the fit. A repeat launch reads them. Those keys would then take the settings salt ([ADR 0043](0043-generator-config.md) D8), which they do not need today.
3. **The generate DoFns load the weights in `setup()`** and decode in batches on the worker's GPU, with the same parser and the same rejection.
4. **The base model is staged in the bucket** like every other model (`gs://{bucket}/synthetic/models/…`). Nothing reaches the Hub.

Measure these before building any of it:

- the valid rows per second of batched decoding on an L4, and the batch where they stop rising
- whether the row model and the vLLM server fit one L4 together, or the pools must be built first and the server stopped
- the fit time on an L4 for 10,000 reference rows, and the loss where more steps stop paying
- the cost of a million rows against `b1_rag` on the same table, in GPU hours
- that a launch which fits once lands the same rows with any number of workers

## Acceptance

Met by this change:

- [x] **No new dependency.** `uv.lock` does not change, and importing `sdfb_core.engines` imports neither `torch` nor `transformers` (`test_importing_the_engine_imports_neither_torch_nor_transformers`).
- [x] **Local weights only.** An empty value, a hub name, a `gs://` location and a file are refused before `torch` is imported (`test_b4_great.py`).
- [x] **The contract.** The five contract tests pass (`test_abc_contract.py`, `-m torch`).
- [x] **Rejection, not padding.** After a fit of one step, a batch comes back short and is counted. It draws at most four sentences per row, and emits no reference row (`test_an_unfitted_model_yields_short_and_never_pads`).
- [x] **Wide tables.** Columns past a limit are `b2_library`'s, and the log names the reason (`test_columns_past_the_maximum…`, `test_columns_past_the_context…`).
- [x] **Local only.** The Composer DAG, the template metadata and the Dockerfile do not hold the name (`test_b4_great_is_offered_on_the_local_loop_only`).
- [x] **A smoke check on the real base model**, on the CPU with 400 invented rows and 5 model columns. The fit stopped at its cap of 75 s after 107 steps (loss 5.86 to 0.54). A request for 100 rows returned 100 from 132 sentences, 31 of them refused, in 7 s. It shows that the engine runs, and measures nothing.

Open. Each can fail on the local loop (`loop.py run … --engine b4_great`). The sweeps above give first readings. **On the accidents, the reading of the third criterion is negative.** The decision to keep or withdraw this record is open:

- [ ] **It lands.** A launch of 5,000 rows on one public scenario lands at least 95 % of the rows asked for, with `great_fitted` and `great_sampled` in its log. Below that, the fit or the parser is at fault.
- [ ] **It keeps the marginals at 1.0.** The evaluator's marginal readings for the model's columns are not worse than `b2_library`'s beyond the seed-to-seed spread. If they are, the default temperature is wrong or the method is.
- [ ] **It keeps dependence that others lose.** Where `b2_library` loses every dependent pair, `b4_great` keeps a share above its own seed-to-seed spread. If it keeps none, the engine has no reason to exist, and this record is withdrawn.
- [ ] **What is copied is stated.** The copy readings of the model's numeric and temporal columns are reported next to `b2_library`'s. A share of exact source values that a deployment's thresholds refuse closes the engine to that deployment.
- [ ] **The cost is stated.** The same launches report the fit's seconds and the valid rows per second on the CPU, next to `b1_rag`'s wall time for the same rows.

**The Dataflow path does not start before the third criterion is met.**
