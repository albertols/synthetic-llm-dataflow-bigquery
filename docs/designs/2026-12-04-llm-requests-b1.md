# What `b1_rag` asks the model, and what a request costs

**Status:** Evidence for [ADR 0050](../adr/0050-llm-requests-sized-and-observable.md), measured on the local stack on 2026-12-04. **Nothing here ran on Dataflow or on a CUDA GPU** (§2, §11).
**Also backs:** [ADR 0048](../adr/0048-row-coherent-sampling.md) D5 (§8). **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §5, §6 and §8.

`free_text.pool_max_sequences`, `serving.vllm_server_args` and `row_structure: coupled` became defaults that same day. Each measurement below set its keys itself, so the tables do not depend on the defaults.

## 1. Where the model is asked

![One pool: a prompt goes to the vLLM server, new values in the right format are kept, and another round follows until the pool is full](../assets/diagrams/pool-loop.svg)

The model works before the first row, in one branch of the DAG:

- **A pool of values per free-text column.** A ladder of rounds fills it (`engine.py::_pool_llm_yield`). The pool is stored, and later launches on the same sample and model read it.
- **The relations between a table's columns,** when `generation.row_structure_llm` is on: one request per table.

The rows are NumPy draws on the CPU. The embedder that picks a prompt's examples is another model (§12).

## 2. What was measured, and what a laptop can say

Two public scenarios (`scripts/local/text_scenarios.py`): `catalog`, whose `name` the model writes, and `people`, 30,000 users with four such columns at once. Each pool has a target of 512 values, 32 per list. The model is Gemma 4 E4B on vllm-metal (vLLM 0.34.0), on an Apple M6 with 32 GB. `scripts/local/pool_ladder.py` launches the table cold once per setting and reads the server's `/metrics` once a second.

| | A laptop says | It does not say |
|---|---|---|
| rounds, values asked, yield, variety | yes: they belong to the model, the prompt and the column | |
| the KV cache | the shape: usage rises with the sequences in flight, then requests wait and are preempted | at how many sequences an L4 does |
| seconds | the order of the settings | an L4's seconds or tokens per second |
| server start | whether a flag changes what is loaded | CUDA compile and graph capture |

## 3. One column: fewer, wider rounds

![Seconds to fill a pool of 512 fall from 227 with four lists a round to 117 with twenty-five, while the peak KV cache rises from 20 % to 99 %; sized rounds take 121 seconds at 72 %](assets/llm-requests-one-column.png)

*Wider rounds fill a pool in less time, and they spend KV cache. A sized ladder gets most of the time for three quarters of the cache.* A round is one HTTP request for `n` completions of one prompt, so `n` is the number of sequences decoded together.

<!-- one-column:begin -->
| a round asks | rounds | seconds | asked | kept | yield | peak KV cache | waiting | preempted | distinct-2 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 6 | 227 | 768 | 553 | 0.72 | 20% | 0 | 0 | 0.74 |
| 12 lists | 3 | 155 | 1,152 | 705 | 0.61 | 49% | 0 | 0 | 0.62 |
| 18 lists | 2 | 144 | 1,152 | 732 | 0.64 | 72% | 0 | 0 | 0.56 |
| 25 lists | 1 | 117 | 800 | 579 | 0.72 | 99% | 0 | 0 | 0.54 |
| sized, at most 25 | 2 | 121 | 768 | 564 | 0.73 | 72% | 1 | 0 | 0.55 |
<!-- one-column:end -->

![Twelve and eighteen lists a round ask for 1,152 values to keep about 700; the other settings ask for about 800](assets/llm-requests-asked.png)

*A fixed wide round asks for too much in its last round.* With eighteen lists, the first round keeps about 370 values. The second asks for 576 more to find the 140 that are missing.

![Share of distinct word pairs: 0.74 with four lists a round, 0.62 with twelve, about 0.55 when one or two rounds fill the pool](assets/llm-requests-variety.png)

*A pool filled in fewer rounds is less varied.* Each round after the first samples at a higher temperature (`base.py::escalating_sampling`), so one wide round takes every value from the first level. The reading is distinct-2, the share of distinct word pairs ([Li et al. 2016](https://aclanthology.org/N16-1014/)). Mean cosine between values hardly moves, 0.09 to 0.11 on character n-gram vectors. **This cost is not solved.** Two options are not measured: a warmer first round, or all levels side by side in one round.

### A second model

<!-- second-model:begin -->
| a round asks | rounds | seconds | asked | kept | yield | from the shape fallback | peak KV cache | distinct-2 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 8 | 898 | 1,024 | 343 | 0.33 | 169 | 7% | 0.78 |
| sized, at most 25 | 1 | 73 | 640 | 572 | 0.89 | 0 | 16% | 0.34 |

Qwen 2.5 7B. Distinct-2 over the 343 values of the fixed ladder's pool that the model wrote: 0.75.
<!-- second-model:end -->

- **Four lists a round.** Only 128 values are asked at the first sampling level. The seven later rounds sample hotter, and a fifth of their values are off the column's format. The ladder ends on its budget, and the shape fallback supplies a third of the pool with values such as `Ywabef Men's Nskvsgh Idrrgg`.
- **Sized.** The first round asks for the whole pool at the first level and keeps nine values in ten, in a twelfth of the time. The values are plausible and formulaic: `Orion Men's Slim Fit Denim Jacket`, `Quincy Men's Slim Fit Dress Shirt`.
- **The 0.78 flatters the fixed ladder,** because made-up words count as distinct pairs.

The trade differs between two models, so the key is a setting. Which pool makes the better column is a question for the evaluator, not for a count of word pairs.

## 4. The yield belongs to the column

![Values kept per column at four lists a round: titles 72 %, cities 61 %, street addresses and given names 38 %, family names 10 %](assets/llm-requests-yield.png)

*Product titles keep seven values in ten, family names one in ten.* A value is kept when it parses, is new to the pool, has the column's format and is not a source value (`engine.py::_absorb_round`, [ADR 0023](../adr/0023-source-domain-pool-rejection.md)). A pool of `T` values needs about `T / (v x yield)` lists of `v` values: 22 for the titles, 160 for the family names.

<!-- yield:begin -->
| column | asked | kept | a source value | off the format | yield | from the shape fallback |
|---|---:|---:|---:|---:|---:|---:|
| `catalog.name` | 768 | 553 | 0 | 178 | 0.72 | 0 |
| `people.city` | 896 | 544 | 43 | 14 | 0.61 | 0 |
| `people.street_address` | 1,024 | 392 | 0 | 543 | 0.38 | 120 |
| `people.first_name` | 1,024 | 387 | 232 | 3 | 0.38 | 125 |
| `people.last_name` | 1,024 | 98 | 765 | 2 | 0.10 | 414 |
<!-- yield:end -->

- **Names are a closed list.** Three family names in four that the model wrote were already in the source. The shape fallback supplied 414 of the 512 values. Do not put `route: llm` on such a column: treat it as a category or a closed code list.
- **The format gate costs yield on structured text.** It rejected half of the street addresses and a quarter of the titles, for punctuation or spacing that the sample does not hold (`_FormatGate`).

## 5. Four columns at once: the allowance is the server's

![Four columns at once: eighteen lists a round fill the cache and preempt 39 requests; a shared allowance of 24 stays at 44 % with none preempted and is the fastest](assets/llm-requests-four-columns.png)

*Four ladders of eighteen lists overfill the cache and gain no time. A shared allowance of 24 does not.* The ladders of a table run side by side, up to `free_text.pool_build_max_workers` (four), so their lists add up. That is why the key is an allowance for the server and not a wider round (`engine.py::_lists_cap`).

<!-- four-columns:begin -->
| a round asks | sequences at once | peak KV cache | waiting (peak) | preempted | rounds per column | seconds, four pools | values from the shape fallback |
|---|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 16 | 33% | 0 | 0 | 7 to 8 | 340 | 659 of 2,048 |
| 18 lists | 72 | 100% | 25 | 39 | 3 | 338 | 455 of 2,048 |
| sized, at most 72 | 72 | 100% | 27 | 30 | 3 | 345 | 407 of 2,048 |
| sized, at most 24 | 24 | 44% | 0 | 0 | 5 to 6 | 285 | 608 of 2,048 |
| sized, at most 72, text-only server | 72 | 23% | 72 | 0 | 3 | 291 | 421 of 2,048 |
<!-- four-columns:end -->

The 72 overfills this laptop's cache on purpose, to show what the metrics look like. The last line is the same 72 on a server with a larger cache (§9).

**Read preemptions, not the waiting peak.** `vllm:num_requests_waiting` also counts the instant when a wide round arrives. The last line shows 72 waiting, with a quarter of the cache in use and nothing preempted.

## 6. The rule: a round is sized from what the pool still misses

![Rounds to fill a pool of 512 against the yield: five to forty with four lists a round, one to seven with sized rounds under a cap of twenty-five lists](assets/llm-requests-round-sizing.png)

*Concept figure: a sized ladder needs two or three rounds at any yield seen here but the lowest.* It runs the engine's own rule (`engine.py::_round_lists`), with no measurement in it. The formula and its limits are ADR 0050 D3. For a pool of 512 the first round asks for 20 lists, if the ladder's share allows it. The fixed ladder's budget is `2 x ceil(target / (n x v))` rounds, and a sized ladder stops once it has asked for that many values.

## 7. What a pool cannot keep: its row

![In the source 62 % of titles name an audience, which is the row's department on 99.7 % of those, and 80.5 % start with the row's brand; landed, 100 %, 49.7 % and none](assets/llm-requests-pool-and-row.png)

*A pooled title agrees with its row's department on one row in two, and never with its brand.* A pool is a set of values for one column, drawn without a look at the row. `row_structure: coupled` does not change that, because free text is outside the copula.

The first bar comes from the constraint, not from the pool. The description asked for "the brand, who it is for, then the item", and every title obeys. In the source six in ten do. A constraint's `format` sets a distribution, not only a shape.

One pool per department or category would fix this. It multiplies the ladders, and it is not built.

## 8. The row structure on a second table

In `catalog`, `cost` is never above `retail_price`, and their gap is as wide as the amounts. The search of ADR 0048 derives narrow gaps only, so it does not find this order.

![Rows whose cost is above their retail price, five seeds each: 27.2 % with independent draws, 0.008 % with the coupled draw, and the same 0.008 % with the model's proposals added](assets/llm-requests-row-structure.png)

*The coupled draw keeps the order on all but one row in ten thousand. The model's proposals add nothing.* The rank correlation of the two amounts is close to one, so the order survives without a rule.

<!-- row-structure:begin -->
| row structure | rows with cost above retail price | rank-dependent pairs lost | `table.detection_auc` |
|---|---:|---:|---:|
| independent | 27.168% ± 0.493 | 1 of 1 | 0.9991 |
| coupled | 0.008% ± 0.011 | 0 of 1 | 0.9965 |
| coupled, with the model's proposals | 0.008% ± 0.011 | 0 of 1 | 0.9971 |

Rows that break the order, of 5,000, seed by seed, in both coupled sweeps: 1, 0, 1, 0, 0. The model proposed 3 relations; the reference rows bore out 0. Qwen 2.5 7B, asked the same, proposed 1; the reference rows bore out 0.
<!-- row-structure:end -->

- **`coupled` pays here too.** The rank-dependent pair is kept, and no sweep has an exact or near match.
- **`row_structure_llm: on` changed no row.** The model saw six described columns, and two descriptions state the order in words. Its three relations each named the key as what fixes another column. Qwen 2.5 7B named the right two columns and the wrong relation. The check on the data discarded all of them.
- **What would change that reading:** a table with described columns where the coupled draw still breaks a rule. Neither public table is one.

## 9. Flags for the server

<!-- startup:begin -->
| | without the flag | with `language-model-only` |
|---|---|---|
| ready, seconds (median) | 28.0 (4 starts: 27.4 to 30.9) | 16.9 (5 starts: 15.8 to 17.1) |
| image and audio towers | loaded: 478 M parameters, 912 MiB | not loaded |
| KV cache set aside | 537 to 578 blocks (0.46 to 0.49 GiB) | 3,110 blocks (2.66 GiB) |
<!-- startup:end -->

Gemma 4 E4B also reads images and audio, and the server loads those towers by default. `language-model-only` leaves them out. The start is shorter, and the local server finds more free memory for its KV cache. In §5, the 72 sequences that overfilled the cache then fit: 23 % at the peak, 291 seconds against 345.

The key can also pin `gpu-memory-utilization`. The client caps its own share at 0.85, because a T4 ran out of memory at 0.90 with CUDA graphs on top. A laptop cannot measure this.

## 10. Where the GPU is needed

Only in the pool branch, once per launch, and by the embedder while it embeds. A launch whose pools and proposals are stored logs `pool_build_skipped`, `freetext_pool_store_hit` and `freetext_pools_warm`. It logs neither `vllm_ready` nor `vllm_reuse`: seeds two to five of each sweep in §8 never contacted the server.

So one GPU launch can build a table's stores, and later launches need no GPU. No launch surface offers this yet: `serving.gpu` has no CPU-only profile.

## 11. What an L4 has to confirm

ADR 0050, Acceptance, lists the cold launches to compare. Read four things in them:

1. **Preemptions:** with the allowance set, `vllm:num_preemptions_total` stays 0 and the pool phase is shorter.
2. **The allowance:** the largest number of sequences that keeps the cache under about nine tenths with four ladders.
3. **The variety** of the landed pool, through the launch's evaluation (§3).
4. **The server's start** with `language-model-only` on a multimodal checkpoint, cold and warm, and with a pinned memory share.

## 12. Retrieval: who chooses a prompt's examples, and how

Retrieval has one job in `b1_rag`: it chooses the eight values that seed a column's pool prompt (`rag.rag_top_k`). Two things decide them (`rag/retrieval.py::select_seed_examples`):

| | Values | What it does |
|---|---|---|
| **Embedder** | hashing, or `bge-small-en-v1.5` (`--embedder_uri`) | places the values in a space, by their characters or by their meaning |
| **Strategy** (`--pool_seed_strategy`) | `centroid` (default) | takes the eight nearest the middle of the column |
| | `kcenter` | takes eight that are far from one another |
| | `kcenter_rotate` | the same, from another start on each attempt |

![The yield of every cold build of the catalog's product titles: with centroid seeds between 0.55 and 0.71 whichever embedder chose them, with kcenter seeds between 0.82 and 0.85 for both](assets/llm-requests-retrieval.png)

*The strategy shows in the pool, and the embedder does not.* Seeds that span the column keep more of what the model writes, with either embedder.

<!-- retrieval:begin -->
| seeds chosen by | strategy | cold builds | rounds | yield | distinct-2 |
|---|---|---:|---|---|---|
| hashing | `centroid` | 3 | 7, 7, 6 | 0.65, 0.62, 0.71 | 0.73, 0.73, 0.72 |
| hashing | `kcenter` | 3 | 6, 6, 5 | 0.82, 0.82, 0.85 | 0.69, 0.65, 0.65 |
| hashing | `kcenter_rotate` | 1 | 6 | 0.68 | 0.68 |
| bge-small | `centroid` | 3 | 6, 8, 6 | 0.69, 0.55, 0.68 | 0.66, 0.70, 0.68 |
| bge-small | `kcenter` | 3 | 5, 5, 5 | 0.84, 0.83, 0.83 | 0.68, 0.65, 0.68 |
| bge-small | `kcenter_rotate` | 1 | 6 | 0.68 | 0.72 |
<!-- retrieval:end -->

What the two embedders pick, read without the model (`pool_ladder.py --seeds`):

<!-- seeds:begin -->
| strategy | seeds in common, of 8 | mean cosine between the seeds: hashing | bge-small | categories spanned, of 26: hashing | bge-small |
|---|---:|---:|---:|---:|---:|
| `centroid` | 0 | 0.62 | 0.66 | 5 | 7 |
| `kcenter` | 0 | 0.52 | 0.40 | 7 | 5 |
| `kcenter_rotate` | 1 | 0.52 | 0.39 | 8 | 8 |
<!-- seeds:end -->

What else was read, hashing against bge-small at `centroid`:

| Reading | Hashing | bge-small |
|---|---:|---:|
| yield, `people.city` | 0.67 | 0.63 |
| yield, `people.street_address` | 0.38 | 0.29 |
| yield, `people.first_name` | 0.34 | 0.31 |
| yield, `people.last_name` | 0.12 | 0.06 |

Of the evaluator's readings of the landed rows, 7 of 77 differ on `catalog` and 7 of 83 on `people`. The overall score moves by 0.0003 and 0.0014. The real embedder takes 6.0 s for 1,024 row documents on the CPU (median of 8 setups). A warm launch reads them back in 2.3 s.

- **The two embedders almost never choose the same examples, and it does not matter here.** The pools and the evaluator's readings differ by no more than one build or one seed does.
- **`kcenter` is the finding.** No `centroid` build reaches the lowest `kcenter` build, in three cold builds per cell. The pool fills in about one round less. Its variety is no higher.
- **Limits.** One column, one model and rounds of four lists. With sized rounds the first round fills most of the pool, so the gain could be larger or smaller. The default stays `centroid` until a Dataflow launch has compared them.
- **The real embedder costs seconds, once.** A cold launch embeds its 1,024 row documents twice, in the pool branch and in the generate step. A warm launch reads the vectors back (`b1_chunks_reused`). On an L4 the embedder leaves the GPU before the server starts ([ADR 0019](../adr/0019-rag-population-scoped-to-consumers.md)).
- **On a Mac, torch and faiss each bring an OpenMP runtime,** and the second one aborted the launch. `run_local.py` sets `KMP_DUPLICATE_LIB_OK`, and torch must load first. Linux wheels do not clash.

## 13. Provenance

```bash
uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py           # the figures
uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py --table   # the tables
```

Each number is typed once, in the script's `MEASURED` block, with its command and commit. The raw files are local: `runs/local_pool_ladder/<RUN>/results.json` and `runs/local_loop/_sweeps/<SWEEP>/sweep.json`. The metric names are [vLLM's own](https://docs.vllm.ai/en/stable/usage/metrics/), so `pool_ladder.py` reads a CUDA server too. The flags are those of [`vllm serve`](https://docs.vllm.ai/en/stable/cli/serve/).

**Full text:** [this document at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-04-llm-requests-b1.md).
