# ADR 0053 — `b4_great`: a fine-tuned language model writes whole rows (the GReaT method in this repository's own code; local weights only; opt-in, on the local loop)

**Status:** ACCEPTED on the local loop only (2026-12-05). The engine, its config section and its tests are in; it is offered by `scripts/local/run_local.py` and `scripts/local/loop.py` and by nothing else. **The Dataflow path is designed below and not built**: the Composer DAG and the Flex template do not accept the name and the image is unchanged. **Not yet measured through the loop**: the numbers in this record are the feasibility spike's, on one table.
**Evidence:** a feasibility spike run on 2026-12-05 on an Apple M6 (its script and reports are not part of the repository; [Consequences](#consequences) carries every number taken from its report, and no other measured number). The opt-in tests and one CPU smoke check of the engine itself are in [Acceptance](#acceptance).
**Exception to:** [ADR 0013](0013-distribution-estimator-spine.md), which forbids routing the bulk rows through per-row decoding. This engine does exactly that, as a measured, opt-in alternative. **ADR 0013 stays in force for `b1_rag` and `b2_library`**, which remain the engines a launch gets by default and the only ones a Dataflow launch can name.
**Keeps:** [ADR 0001](0001-no-managed-gcp-services.md) (nothing managed, no external API: the model is fine-tuned and sampled in the worker process) · [ADR 0006](0006-generation-engine-abc.md) (the `GenerationEngine` contract, unchanged) · [ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md), [0046](0046-driving-key-candidate-keys.md) (keys, foreign keys and fan-out are not the model's) · [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) (one engine per process serves every thread) · [ADR 0043](0043-generator-config.md) (eight catalogued keys, none of which shapes a persisted cache) · [ADR 0047](0047-local-macos-inference-and-emulators.md) (the local stack it runs on).

## Context

`b1_rag` and `b2_library` draw each column from a distribution fitted once ([ADR 0013](0013-distribution-estimator-spine.md)). That is what makes a million rows cheap, and it is also why what they know about a row is what was put into them column by column: `b2_library` samples every column independently, and `b1_rag` couples columns through one Gaussian copula and a set of verified rules ([ADR 0048](0048-row-coherent-sampling.md)). Neither reads a row the way it was written.

The method that does is GReaT ([Borisov, Seßler, Leemann, Pawelczyk and Kasneci, ICLR 2023](https://arxiv.org/abs/2210.06280)): write each row as a sentence, fine-tune a small causal language model on those sentences, and sample new sentences from it. The model's next-token distribution is then a joint distribution over the row, whatever the types of its columns. ADR 0013 rejected it on cost, and its cost argument has not moved: decoding is per row and per token.

What has moved is that the question can be answered by measurement on this project's own loop ([ADR 0047](0047-local-macos-inference-and-emulators.md) D12), which scores what any engine lands against the same source. So the method is admitted as a fourth engine, where it can be compared, under three conditions this record fixes: it is opt-in, it is offered locally only, and it does not weaken any of the hard constraints (no hub at run time, no external API, no managed service).

A spike on 2026-12-05 established that this is feasible on a development Mac, offline, with the dependencies already in the lock, and that the published package is not the way to do it (D1).

## Decision

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  R["🐼 reference rows"]:::data
  W[("📄 base model<br/>local directory")]:::store
  subgraph once["setup: once per worker process"]
    P["⚙️ choose columns<br/>max_columns, 0.8 context"]:::cpu
    S["⚙️ rows as sentences<br/>order shuffled"]:::cpu
    F["🧠 fine-tune<br/>steps or seconds cap"]:::gpu
  end
  subgraph each["every batch"]
    B["⚙️ b2 rows<br/>keys, FK, free text"]:::cpu
    G["🧠 sample sentences<br/>temperature 1.0"]:::gpu
    V["🛡️ parse and type<br/>refuse, never repair"]:::cpu
    O["⚪ rows out<br/>short if refused"]:::data
  end
  R --> P --> S --> F
  W --> F
  F --> G --> V
  V -- "refused: draw again, bounded" --> G
  B --> O
  V --> O
```

Purple is model work: on CUDA when the process has one, on the CPU otherwise (D7). The sentence a row becomes, and the checks a sampled sentence must pass:

```text
carrier is north, parcels is 3, fee is 12.50, due_on is 2026-03-01
└─ name ─┘    └ value ┘                       one pair per column the model writes,
                                              in an order shuffled for every example
```

| The column is | It is written as | A sampled value is accepted when |
| :-- | :-- | :-- |
| categorical (a string, boolean or date column of few values) | the value; `(empty)` for an empty string | it is one of the reference rows' values (`domain:<column>` otherwise) |
| INT64 | digits | it is an integer inside the observed range |
| FLOAT64 | ten significant digits | it is finite and inside the observed range |
| NUMERIC, BIGNUMERIC | fixed point at the declared scale | it has exactly that scale and is inside the observed range |
| DATE, DATETIME, TIMESTAMP, TIME, or a string every value of which is an instant in one format | ISO text to the second; the column's own format for a string | it is a real instant inside the profile's range, or one of its sentinels |
| any of the above, NULL | `None` | the column is NULLABLE (`null:<column>` otherwise) |

A value that is not of the column's type is `type:<column>`, one outside the range `range:<column>`. A sentence is also refused when a part has no ` is ` (`no_separator`), names a column the model does not write (`unknown_column`), writes one twice (`duplicate_column`), leaves one out (`missing_column`), or does not end inside its token budget (`truncated`).

### D1 — the method, in this repository's code, and not the published package

The spike installed `be-great` 0.0.14 (MIT) beside the workspace's torch 2.11.0, transformers 5.8.1, numpy 2.3.5 and pandas 3.0.3 on CPython 3.14.10 with nothing downgraded, and its CPU fit works. It is still not adopted, for the reasons the spike's report gives:

- it saves the fitted model as a pickle (`torch.save` to `model.pt`);
- it has no typed rejection of what it samples, and no wall-clock cap on the fit;
- as shipped it ran out of memory on the Mac's GPU, because it pads each batch to its longest row (a pad-to-16 patch of its collator made it fit);
- it adds five dependencies the lock does not have: `datasets`, `accelerate`, `scikit-learn`, `scipy`, `chugchug`.

The method itself is a serialisation, a standard causal-LM fine-tuning and a parser. It is implemented in `sdfb_core/engines/b4_great/` on `transformers` and `torch`, which the lock already holds through the `embedding` extra. **`b4_great` adds no dependency and `uv.lock` is unchanged.**

| File | What it holds |
| :-- | :-- |
| `serialise.py` | a row as a sentence, a sentence as a typed row, and which columns the model can write. Pure Python: tested everywhere, without torch |
| `model.py` | `RowModel`: load from a local directory, fine-tune, sample. The only code that imports `torch` and `transformers`, inside its functions |
| `engine.py` | `B4GreatEngine`, a subclass of `B2LibraryEngine` |

### D2 — the base model is a local directory, and nothing is pickled

`great.base_model_uri` names a **directory**. Empty, which is the default, a `b4_great` launch stops in `setup()` with a message that says what to set; a value that is not an existing directory (a hub name such as `org/model`, a `gs://` location) is refused before `torch` is imported. `RowModel.load` sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` before importing `transformers` ([its offline mode](https://huggingface.co/docs/transformers/installation#offline-mode)) and passes `local_files_only=True` to every load, so the hub is not reachable even where another component imported `transformers` first. Weights are read with `use_safetensors=True` ([safetensors](https://github.com/huggingface/safetensors)): a directory holding only a pickled checkpoint does not load.

The fine-tuned weights stay in the worker process's memory. Nothing is written to disk, and a pickled copy of the engine carries no model and has to be set up again.

The base model the spike used and `scripts/local/bootstrap_macos.sh --great_weights` fetches once, at setup time, is [distilgpt2](https://huggingface.co/distilbert/distilgpt2): 82 M parameters, a 1,024-token context, 339 MB, Apache-2.0 per its model card (its hub repository has no LICENSE file). The download is pinned to one revision and the weights to their sha256.

### D3 — what the model does not write

`B4GreatEngine` subclasses `B2LibraryEngine`, so everything below is generated by B.2's own code and not by a copy of it. A batch is B.2's batch with the model's values put over the columns the model writes.

| Outside the model | Generated by |
| :-- | :-- |
| primary keys, identity columns, adopted candidate keys | B.2 and the generate DoFn, as for a `b2_library` launch ([ADR 0046](0046-driving-key-candidate-keys.md)) |
| foreign-key tuples; a driven child's inherited key, fan-out and PK-completing cells; conditional edges | `generate_for_keys` and the joint key draws ([ADR 0031](0031-joint-fk-key-draws.md), [0036](0036-parent-driven-fanout-generation.md), [0037](0037-multi-parent-children.md)) |
| free-text columns, shaped identifiers | the bounded model pool and the shape templates (`FreeTextHook`) |
| constants; nested and REPEATED columns; JSON, BYTES, GEOGRAPHY | B.2's profile |
| the columns past the limits of D5, or whose names or values a sentence cannot carry | B.2's samplers, named in `great_columns_fallback` |

The pool-build branch of a launch sets an engine up only to collect free-text pools. `b4_great` fits no model there.

### D4 — a refused row is drawn again, and never padded

A sentence that fails any check above is discarded whole. Nothing is repaired, clipped or completed from a reference row. The engine draws again, and one request never draws more than four sentences per row it was asked for. What it still lacks after that is **not emitted**: the batch comes back short, which the `GenerationEngine` contract allows, and `great_sampled` counts it (`short=`, at WARNING) with the rejections by reason. For a driven child a short batch means some children of some parent keys are missing.

The generate DoFn does not ask again for the rows a short batch lacks, and a row that was never emitted is not a dead-letter row. A launch with rejections therefore lands fewer rows than `num_rows`, and the gate does not see the difference: `great_sampled` is where it is counted.

### D5 — a wide table is split between the model and B.2

In `setup()` the engine measures, with the model's own tokenizer, what each candidate column costs in tokens over the first reference rows. It keeps the leading columns, in schema order, while they are at most `great.max_columns` (64) and their mean cost fits 0.8 of the model's context; the rest are B.2's, and `great_columns_fallback` names each with the limit it is past (`over_max_columns`, `over_context`). A reference row whose sentence is longer than the context is not a training example.

The spike measured about 11.0 tokens a column with distilgpt2's tokenizer on an invented schema: 60 columns are 661.6 tokens (65 % of the context), 80 are 878.1 (86 %), 100 are 1,100.2 (107 %, every row over), so about 92 columns of that shape fill the context. It trained no wide table.

Columns left to B.2 are drawn independently of the rows the model writes. Which columns to keep when not all fit is the simplest rule that can be explained, and is not a measured choice.

### D6 — a row starts from one column's reference marginal, at temperature 1.0

As in the paper, a row is sampled from the start `column is value,` with the value drawn at its share of the reference rows. The start column is the categorical column with the fewest values; rows that share a start value are decoded as one batch, so every batch has prompts of equal length and needs no padding, and a rejected row is drawn again from the same start, so that column keeps its marginal whatever is rejected. With no categorical column a row starts from nothing.

Sampling is ancestral over the whole vocabulary (no top-k, no nucleus) at `great.temperature`, **1.0 by default**: it samples the distribution the model learned. The spike measured what a lower temperature costs (Consequences): 0.7 raises the share of valid rows and sharpens every marginal.

### D7 — CUDA or CPU, never MPS

The device is CUDA when the process has one and the CPU otherwise. Apple's MPS is not picked and there is no key to ask for it: on a development Mac it shares its memory with the local model server, and the spike saw the Metal pool reach 8.05 GB during a fit. A local launch therefore fine-tunes on the CPU, bounded by `great.fit_seconds_max`.

### D8 — opt-in, and offered on the local loop only

`b4_great` is in the engine registry and passes the same contract tests as the other engines. It is offered where a developer can measure it and nowhere else: the `--engine` choices of `scripts/local/run_local.py` and `scripts/local/loop.py`. The Composer DAG's `engine` enum, the Flex template's parameter pattern and the Dockerfile are untouched, and a unit test pins that.

### D9 — eight keys, one marker

| Key (`great.`) | Default | What it is |
| :-- | :-- | :-- |
| `base_model_uri` | empty | the local directory of the base model (D2) |
| `fit_steps` | 1500 | optimizer steps, at most |
| `fit_seconds_max` | 900 | the fit stops here even when steps remain |
| `fit_batch_size` | 32 | rows per step |
| `learning_rate` | 0.0001 | AdamW peak, after 20 warm-up steps, decayed linearly to zero |
| `temperature` | 1.0 | sampling temperature (D6) |
| `max_columns` | 64 | columns the model writes, at most (D5) |
| `sample_batch` | 100 | rows per decoding call, at most |

None has a flag, none shapes a persisted cache, and no other engine reads them. Steps, batch, learning rate, temperature and sampling batch are the spike's settings.

Tests that fit and sample carry a new opt-in marker, `torch`, and run with `uv run pytest -m torch -q`: the default environment installs neither `torch` nor `transformers`. They fine-tune a randomly initialised model of a few tens of thousands of parameters whose vocabulary is the test's own invented rows, in a second or two on a CPU. That marker is run on its own: `torch` and `faiss` each bring an OpenMP runtime, and one macOS process cannot hold both. The same limit already applied to the default suite on a Mac whose environment has the `embedding` extra (existing tests import `torch` after others have loaded `faiss`), and this engine is the first reason to install that extra locally: the gates are run in an environment without it, as CI does.

## Alternatives considered

- **Depend on `be-great`.** Rejected in D1: a pickled model, no typed rejection, no time cap, five new dependencies.
- **Ask the served model to write rows in context**, with reference rows in the prompt and no fine-tuning. It would need no second model. The literature finds it fails on exactly what a table is made of: [Pelusi, Braghin and Trombetta, "Categorical Prior Lock-in: Why In-Context Learning Fails for Structured Data"](https://arxiv.org/abs/2606.11961) report that demonstrations improve the numeric columns while categorical columns of 12 to 494 values keep a total variation distance of at least 0.21 even at 100 demonstrations, and that fine-tuning on a tenth of each table lowers the mean categorical distance by a factor of 4.5 to 5.8. The same paper finds the fine-tuned model's samples closer to the original records than any in-context configuration's, which is the trade this engine takes and the reason its acceptance asks what is copied. In-context row writing is also the per-row use of the served model that ADR 0013 exists to prevent, at the cost of the large model.
- **REaLTabFormer** ([Solatorio and Dupriez, 2023](https://arxiv.org/abs/2302.02041)). It generates a parent table with an autoregressive GPT-2 and a child table with a sequence-to-sequence model conditioned on the parent. The child half duplicates what this project already does by construction (ADR 0036, 0037); the parent half is a second serialisation and training recipe to maintain beside GReaT's. Not tried.
- **Constrain the decoding so that every sentence parses**, instead of rejecting afterwards. It would remove the rejections, and it renormalises the distribution at every token, which moves the marginals in a way a discarded whole row does not. Left out until rejection is shown to cost too much.
- **Leave the method out.** The cost argument of ADR 0013 stands. What it does not answer is what the method lands on this project's tables, and the loop can now say.

## Consequences

Everything in this section was measured by the spike of 2026-12-05 on an Apple M6, with its own script on a public card-payments table, 2,000 reference rows and 9 columns, the base model loaded from a local directory with the hub switched off. **None of it is a measurement of the engine through the loop.** The spike fitted and sampled on the Mac's GPU, which the engine does not use (D7); its CPU figures are the ones that describe a local launch.

| Fine-tuning (GPU, 1,500 steps, batch 32, learning rate 1e-4) | |
| :-- | --: |
| seconds | 664.8 |
| loss, first to last | 5.29 → 0.82 |
| tokens a row | 60.1 |
| peak of the Metal pool | 8.05 GB |

| Sampling | valid typed rows | valid rows a second |
| :-- | --: | --: |
| GPU, batch 100, temperature 0.7 | 98.9 % | 85.9 |
| GPU, batch 100, temperature 1.0 | 95.3 % | 76.5 |
| GPU, batch 500, temperature 1.0 | 95.4 % | 116.6 |
| CPU (6 threads), batch 100, temperature 1.0 | 96.2 % | 19.5 |

| Aggregate | source | temperature 1.0 | temperature 0.7 |
| :-- | --: | --: | --: |
| share of the three commonest merchant categories | 0.3225 | 0.3382 | 0.4476 |
| amount, mean | 44.30 | 43.88 | 19.35 |
| amount, standard deviation | 93.65 | 122.92 | 49.97 |
| Spearman, amount × hour of day | 0.164 | 0.015 | 0.017 |
| online payments with no merchant state | 1.000 | 1.000 | 1.000 |
| rows identical to a training row | | 0.000 | 0.000 |

- **Temperature 1.0 is the default because 0.7 buys validity with fidelity.** At 0.7 the commonest categories take 45 % of the rows against 32 % in the source and the mean amount more than halves; at 1.0 both stay close. The price is 3.6 points of valid rows.
- **A hard dependency was kept and a weak one was not.** Every online payment came out with no merchant state, as in the source. The rank correlation between amount and hour, 0.164 in the source, came out at 0.015. One table, two pairs: this says the method can carry a rule, and does not say it carries dependence in general.
- **What is rejected.** At temperature 1.0, 250 of 5,300 sampled rows were refused: 99 for an invalid timestamp, 74 for a column written twice, 19 for an unknown column, 16 for a missing one, 12 for a missing separator, 28 for a value out of type in four other columns, 2 for a NULL in a column that is not nullable.
- **It is slow, as ADR 0013 said.** The spike extrapolates a million rows to about 2.4 to 3.6 hours on the Mac's GPU and about 14 hours on its CPU, with the fine-tuning on top. 5,000 valid rows took 45 to 66 seconds on the GPU (measured) and would take about 4.3 minutes on the CPU. The local loop's default of 5,000 rows is within reach; its million-row runs are not.
- **Offline holds.** With both offline variables set, proxies pointing at a closed port and the process in a no-network sandbox, loading, sampling (1,046 valid rows of 1,100) and 30 training steps completed, and an audit hook recorded no connection, DNS or socket event.
- **Not verified by the spike:** a million rows generated; any wide table trained; a second base model; fidelity beyond the aggregates above.

What follows from the design and has no number yet:

- **Setup is minutes, per worker process, per table.** `great.fit_seconds_max` bounds it at 15 minutes by default. One engine is shared by every thread of a process ([ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md)), so a table is fitted once per process, and the model is used by one thread at a time.
- **A launch can land fewer rows than it was asked for** (D4).
- **Instants are written to the second.** A TIMESTAMP, DATETIME or TIME value the model writes has no fraction of a second, whatever the source holds.
- **The profile's age floor rejects rows.** B.2's profile raises a temporal column's floor to ten years before now when its range straddles it (`generation.temporal_max_age_years_b2`). The model learns the older instants too, and each one it writes is refused (`range:<column>`): such a column lowers the yield by its share of old rows.
- **An integer code is a number.** B.2 profiles every INT64 column as numeric, so the model may write an integer inside the observed range that no source row holds. B.2 does the same, by interpolation.
- **Categorical values are the source's, verbatim**, as with B.2; a high-cardinality number or instant may also come back exactly as a reference row holds it, which B.2's interpolation does not do. The spike counted whole rows identical to a training row (none), not single values.
- **`generation.similarity` does not reach the model.** It still shapes the columns B.2 samples; the model's knob is `great.temperature`.
- **A second model shares the worker.** On a development Mac it takes CPU and memory beside the local model server. On Dataflow it would share the GPU with vLLM, which is the first thing the design below has to resolve.

## The Dataflow path (designed, not built)

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  B[("🪣 base model<br/>gs://…/models/")]:::store
  R["🐼 reference rows"]:::data
  T["🧠 fine-tune stage<br/>once per table, one L4"]:::gpu
  A[("🪣 fitted weights<br/>safetensors, per digest")]:::store
  G["🔀 generate DoFns<br/>load, batched decoding"]:::beam
  L[("🗄️ landing table")]:::store
  R --> T
  B --> T --> A --> G --> L
```

Fitting in every worker process, as the local engine does, would repeat minutes of GPU work per process and fit a slightly different model in each. On Dataflow the fit would be one stage per table:

1. **Fine-tune once per launch and table, on one L4**, in a stage ahead of generation, the way the free-text pool branch runs ahead of it ([ADR 0020](0020-freetext-pools-as-persisted-artifact.md)).
2. **Write the fitted weights to GCS as safetensors**, under the model layout, keyed by reference digest, base model and the `great` keys that shape the fit; a repeat launch on the same digest reads them. Those keys would then shape a persisted artifact and take the settings salt ([ADR 0043](0043-generator-config.md) D8), which they do not need today.
3. **Generate DoFns load the weights in `setup()`** and decode in batches on the worker's GPU, with the same parser and the same rejection.
4. **The base model is staged in the bucket** like every other model (`gs://{bucket}/synthetic/models/…`) and localised on the worker; nothing reaches the hub.

What would have to be measured before any of it is built:

- the valid rows a second of batched decoding on an L4 for a small base model, and the batch at which it stops rising;
- whether the row model and the vLLM server fit one L4 together, or the launch needs the free-text pools built first and the server stopped;
- the fine-tuning time on an L4 for 10,000 reference rows, and the loss at which more steps stop paying;
- the cost of a million rows against `b1_rag` on the same table, in GPU hours;
- that a launch which fits once lands the same rows whatever the number of workers.

## Acceptance

Met by this change:

- [x] **No new dependency.** `uv.lock` is unchanged; the engine imports `torch` and `transformers` only inside `RowModel`, and importing `sdfb_core.engines` imports neither (`test_importing_the_engine_imports_neither_torch_nor_transformers`).
- [x] **Local weights only.** An empty `great.base_model_uri`, a hub name, a `gs://` location and a file are each refused in `setup()`, before any import of torch (`test_b4_great.py`).
- [x] **The contract.** The five `GenerationEngine` contract tests pass for `B4GreatEngine` (`test_abc_contract.py`, `-m torch`).
- [x] **Rejection, not padding.** A model fitted for one step yields a short batch, counts the shortfall, draws at most four sentences per requested row, and emits no row of the reference sample (`test_an_unfitted_model_yields_short_and_never_pads`).
- [x] **Wide tables.** Columns past `great.max_columns` or past 0.8 of the context are B.2's and are named with their reason (`test_columns_past_the_maximum…`, `test_columns_past_the_context…`).
- [x] **Local only.** `b4_great` appears in neither the Composer DAG, the Flex template metadata nor the Dockerfile (`test_b4_great_is_offered_on_the_local_loop_only`, in `test_local_stack.py`).
- [x] **A smoke check of the engine on a real base model**, CPU only, invented rows: with the spike's local distilgpt2, 400 rows and 5 model columns, the fit stopped at its 75-second cap after 107 steps (loss 5.86 → 0.54) and a request for 100 rows returned 100 from 132 sentences (31 refused) in 7 seconds. It shows the engine runs end to end; it measures nothing.

Open, and each falsifiable on the local loop (`scripts/local/loop.py run … --engine b4_great`, [ADR 0047](0047-local-macos-inference-and-emulators.md) D12):

- [ ] **It lands.** A 5,000-row launch on one public scenario finishes with `great_fitted` and `great_sampled` in its log and lands at least 95 % of the rows asked for. Below that, the fit or the parser is at fault and the engine is not ready to compare.
- [ ] **It keeps the marginals at 1.0.** On that scenario the evaluator's marginal readings for the columns the model writes are not worse than `b2_library`'s beyond the seed-to-seed spread (`loop.py compare`, [ADR 0047](0047-local-macos-inference-and-emulators.md) D16). If they are, the default temperature is wrong or the method is.
- [ ] **It keeps dependence the others lose.** On a scenario where `b2_library` loses every dependent column pair, `b4_great` keeps a share of them that is above its own seed-to-seed spread. If it keeps none, the engine has no reason to exist and this record is withdrawn.
- [ ] **What is copied is stated.** The evaluator's copy readings for the numeric and temporal columns the model writes are reported next to `b2_library`'s, which interpolates those columns. A share of exact source values the deployment's thresholds would refuse closes the engine to that deployment.
- [ ] **The cost is stated.** The same launches report the fit's seconds and the valid rows a second on the CPU, next to `b1_rag`'s wall time for the same rows.

The Dataflow path is not started before the third criterion is met.
