# What `b1_rag` asks the model, and what a request costs

**Status:** EVIDENCE for [ADR 0050](../adr/0050-llm-requests-sized-and-observable.md), measured on the local stack on 2026-12-04. Two keys come out of it (`free_text.pool_max_sequences`, `serving.vllm_server_args`). **Both are defaults since the same day** (`24` and `language-model-only`; ADR 0050, revision), and so is `row_structure: coupled` (ADR 0048, revision). Every measurement below set its keys cell by cell, so each row of each table says what it ran with, whatever the defaults are. **Nothing here was run on Dataflow or on a CUDA GPU**: §2 says what a laptop can and cannot say, §11 what an L4 has to confirm.
**Retrieval** (§12) was measured the same day with the real embedder: how a prompt's examples are chosen shows in the pool, and which embedder chooses them does not.
**Companions:** [the row-coherent sampling design](2026-12-03-row-coherent-sampling.md) (ADR 0048, whose proposals §8 measures on a second table) · [the loop's baseline](2026-12-03-local-inner-loop-baseline.md) · commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §4, §6 and §8.

## 1. Where the model is asked

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  L[("🗄️ landing table<br/>descriptions")]:::store --> P["🔀 pool branch<br/>once a launch"]:::beam
  P --> LAD["🧠 pool ladder<br/>one per text column"]:::gpu
  P -.-> REL["🧠 row relations<br/>one request a table"]:::gpu
  LAD --> S[("🗄️ freetext_pools")]:::store
  REL -.-> S
  S --> G["🔀 generate<br/>every batch"]:::beam
  G --> D["⚙️ NumPy draws<br/>no model"]:::cpu
  D --> T[("🗄️ landed rows")]:::store
```

Three things, all before the first row:

- **A pool of values per free-text column.** A ladder of round trips to the model fills it (`engine.py::_pool_llm_yield`); the pool is stored, and every later launch on the same sample and model reads it.
- **The relations between a table's columns**, when `generation.row_structure_llm` is on: one request a table, in the same branch, stored with the pools (ADR 0048 D5).
- **Nothing else.** The rows are NumPy draws on the worker's CPU. The embedder that picks the examples a pool prompt shows is not the language model.

**What is settled and what is not.** The pool is the settled part of `b1_rag`: the model writes a column's values once, they are kept, and rows draw from them. How a ladder's requests are sized, what the model is asked about a table besides its text, and what a pool is conditioned on are still moving; §3 to §8 measure them as they are today.

**Where the steering comes from.** A launch reads its column descriptions, and so every `llm_prompt_constraint`, from the landing table; the source's are stripped (`run_pipeline.py::overlay_target_metadata`). Until this change the local landing tables were created undescribed by the first launch, and no launch on the loop had ever called the model.

## 2. What was measured, and what a laptop can say

Two public scenarios (`scripts/local/text_scenarios.py`): `catalog`, every `thelook` product, one column the model writes (`name`); `people`, 30,000 `thelook` users, four columns the model writes at once. Each pool has the product's target of 512 values, 32 a list. The model is Gemma 4 E4B served by vllm-metal (vLLM 0.34.0) on an Apple M6 with 32 GB; `scripts/local/pool_ladder.py` launches the table cold once per setting and samples the server's `/metrics` once a second.

| | A laptop says | It does not |
|---|---|---|
| rounds, values asked, yield | yes: they belong to the model, the prompt and the column | |
| variety of a pool | yes | |
| which setting over-commits the cache | the shape: usage rises with the sequences in flight, then requests wait and are preempted | at how many sequences an L4 does |
| seconds | the order of the settings | an L4's seconds, or its tokens per second |
| start-up of the server | whether a flag changes what is loaded | CUDA compile and graph capture, which Metal has none of |

The metric names are vLLM's own (`vllm:kv_cache_usage_perc`, `vllm:num_requests_waiting`, `vllm:num_preemptions_total`), so the same command reads a CUDA server.

## 3. One column: fewer, wider rounds

![For one column and a pool of 512, the seconds to fill it fall from 227 with four lists a round to 117 with twenty-five in one round, while peak KV-cache usage rises from 20 % to 99 %; rounds sized from what is missing take 121 seconds at 72 %](assets/llm-requests-one-column.png)

*Claim: wider rounds fill a pool in fewer round trips and less time, and the KV cache is what they spend; a sized ladder gets most of the time for three quarters of the cache.*
A round is one HTTP request for `n` completions of the same prompt (vLLM's parallel sampling), so `n` is the number of sequences the server decodes together. Formally, a ladder of `r` rounds waits `r` times for the slowest list of a round, where one wide round waits once; the server's batch absorbs the rest until its KV cache is full ([vLLM, production metrics](https://docs.vllm.ai/en/stable/usage/metrics/)). Code: `engine.py::_pool_llm_yield`, `_Rounds`.

<!-- one-column:begin -->
| a round asks | rounds | seconds | asked | kept | yield | peak KV cache | waiting | preempted | distinct-2 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 6 | 227 | 768 | 553 | 0.72 | 20% | 0 | 0 | 0.74 |
| 12 lists | 3 | 155 | 1,152 | 705 | 0.61 | 49% | 0 | 0 | 0.62 |
| 18 lists | 2 | 144 | 1,152 | 732 | 0.64 | 72% | 0 | 0 | 0.56 |
| 25 lists | 1 | 117 | 800 | 579 | 0.72 | 99% | 0 | 0 | 0.54 |
| sized, at most 25 | 2 | 121 | 768 | 564 | 0.73 | 72% | 1 | 0 | 0.55 |
<!-- one-column:end -->

![Values asked and kept per setting: twelve and eighteen lists a round ask for 1,152 values to keep about 700, where four lists, twenty-five lists and the sized rounds ask for about 800](assets/llm-requests-asked.png)

*Claim: a fixed wide round over-asks in its last round; a sized ladder asks for what the pool needs.*
Every round of a fixed ladder is as wide as its first. With eighteen lists the first round keeps about 370 values and the second, as wide, asks for 576 more to find the 140 that are missing. The sized ladder's second round asks for what 140 values need at the yield its first round showed.

![Distinct word pairs over all word pairs of the pool: 0.74 with four lists and six rounds, 0.62 with twelve lists, about 0.55 when the pool is filled in one or two rounds](assets/llm-requests-variety.png)

*Claim: a pool filled in fewer rounds is less varied, because every round after the first samples at a higher temperature.*
The ladder's first round keeps the checkpoint's own sampling settings; each later round raises the temperature and lifts the truncation (`base.py::escalating_sampling`), which was built as a retry for a column that echoes its examples. A pool filled in one round takes every value from the first level. The reading is distinct-2, the share of distinct word pairs ([Li et al., *NAACL* 2016](https://aclanthology.org/N16-1014/)); mean cosine between values barely moves (0.09 to 0.11 on character n-gram vectors). **This is the cost of the faster ladder, and it is not solved here**: whether to raise the first round's temperature, or to run the levels side by side in one round, is the next thing to measure.

### A second model

The same column on Qwen 2.5 7B Instruct, at the default size and sized:

<!-- second-model:begin -->
| a round asks | rounds | seconds | asked | kept | yield | from the shape fallback | peak KV cache | distinct-2 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 8 | 898 | 1,024 | 343 | 0.33 | 169 | 7% | 0.78 |
| sized, at most 25 | 1 | 73 | 640 | 572 | 0.89 | 0 | 16% | 0.34 |

Qwen 2.5 7B. Distinct-2 over the 343 values of the fixed ladder's pool that the model wrote: 0.75.
<!-- second-model:end -->

- **The rounds after the first are where this model loses its yield.** At four lists a round only 128 values are asked at the first sampling level; the seven rounds after it sample hotter and unclamped, a fifth of what they return is off the column's format, and the ladder ends on its budget with a third of the pool supplied by the shape fallback. Those values are not titles: `Ywabef Men's Nskvsgh Idrrgg`.
- **Sized, the first round asks for the whole pool at the first level** and keeps nine values in ten: no fallback, a twelfth of the time.
- **And the variety is the price again, more steeply.** The sized pool reads `Orion Men's Slim Fit Denim Jacket`, `Quincy Men's Slim Fit Dress Shirt`: all plausible, and formulaic. The fixed ladder's 0.78 flatters it: the fallback's made-up words count as distinct pairs, and the model's own 343 values score 0.75.

Which of the two pools is the better synthetic column is a question for the evaluator on a launch, not for a count of word pairs; what the table settles is that the trade is not the same for two models, which is one more reason the key is a setting.

## 4. The yield belongs to the column

![What became of the values asked for, per column, at four lists a round: product titles keep 72 %, city names 61 %, street addresses and given names 38 %, family names 10 %; the rest are source values, off the column's format, or repeats](assets/llm-requests-yield.png)

*Claim: the yield belongs to the column: seven values kept in ten for product titles, one in ten for family names.*
A value is kept when it parses, is new to the pool, is in the column's format and is not a value of the source (`engine.py::_absorb_round`, `_FormatGate`; ADR 0023). Formally the yield is `kept / asked`, and a pool of `T` values needs about `T / (v x yield)` lists of `v` values: 22 for the product titles, 160 for the family names.

<!-- yield:begin -->
| column | asked | kept | a source value | off the format | yield | from the shape fallback |
|---|---:|---:|---:|---:|---:|---:|
| `catalog.name` | 768 | 553 | 0 | 178 | 0.72 | 0 |
| `people.city` | 896 | 544 | 43 | 14 | 0.61 | 0 |
| `people.street_address` | 1,024 | 392 | 0 | 543 | 0.38 | 120 |
| `people.first_name` | 1,024 | 387 | 232 | 3 | 0.38 | 125 |
| `people.last_name` | 1,024 | 98 | 765 | 2 | 0.10 | 414 |
<!-- yield:end -->

- **Names are a closed list.** Three family names in four that the model wrote were names the source already holds, and were rejected as copies. The ladder spent its budget and the shape fallback supplied 414 of the 512 values. A `route: llm` on such a column buys a pool that is mostly not the model's; the column is a category, or a closed code list (`free_text.closed_vocabulary_unseen_mass`).
- **The format gate costs yield on text with structure.** Half of the street addresses and a quarter of the product titles were rejected for a punctuation or spacing pattern the sample does not hold (`_FormatGate`, the run-collapsed mask of ADR 0034). That is the gate doing what it was built for; it is also why no single request size fits.
- **No fixed size fits both ends.** This is what the sized rounds of §6 are for.

## 5. Four columns at once: the allowance is the server's, not the ladder's

![Four columns at once: four lists a round keep 16 sequences in flight at 33 % of the cache; eighteen lists keep 72, fill the cache, have 39 requests preempted and take as long; an allowance of 24 shared between the ladders stays at 44 % with none preempted and is the fastest; the allowance of 72 on a server that loaded the text model alone uses 23 % of a larger cache with none preempted](assets/llm-requests-four-columns.png)

*Claim: four ladders of eighteen lists over-commit the cache: requests are preempted and no time is gained. An allowance shared between the ladders does not, and neither does the same allowance on a server that loaded the text model alone.*
The ladders of a table run side by side (`free_text.pool_build_max_workers`, four at most), so the sequences in flight are the lists of all of them. The number that is right for one column is four times too many for four. Hence the key is not a wider `pool_parallel_choices` but an allowance for the server, `free_text.pool_max_sequences`, which each ladder gets a share of (`engine.py::_lists_cap`).

<!-- four-columns:begin -->
| a round asks | sequences at once | peak KV cache | waiting (peak) | preempted | rounds per column | seconds, four pools | values from the shape fallback |
|---|---:|---:|---:|---:|---:|---:|---:|
| 4 lists a round | 16 | 33% | 0 | 0 | 7 to 8 | 340 | 659 of 2,048 |
| 18 lists | 72 | 100% | 25 | 39 | 3 | 338 | 455 of 2,048 |
| sized, at most 72 | 72 | 100% | 27 | 30 | 3 | 345 | 407 of 2,048 |
| sized, at most 24 | 24 | 44% | 0 | 0 | 5 to 6 | 285 | 608 of 2,048 |
| sized, at most 72, text-only server | 72 | 23% | 72 | 0 | 3 | 291 | 421 of 2,048 |
<!-- four-columns:end -->

The allowance of 72 is this laptop's cache over-committed on purpose, to show what the metrics look like when it is; 24 is the one that fits it, and the last line is the same 72 on a server with a larger cache (§9). An L4's number is its own (§11).

**Read preemptions, not the waiting peak.** `vllm:num_requests_waiting` also catches the instant a wide round arrives and is admitted: the last line shows 72 waiting with a quarter of the cache in use and nothing preempted. A cache that was over-committed says so in `vllm:num_preemptions_total` and in its usage.

## 6. The rule: a round is sized from what the pool still misses

![Rounds needed to fill a pool of 512 against the yield: with four lists every round, from five rounds at a yield of 0.9 to forty at 0.1; with rounds sized under a cap of twenty-five lists, one to seven](assets/llm-requests-round-sizing.png)

*Claim: with four lists a round the rounds follow the yield; sized from what is missing, a ladder needs two or three rounds at any yield a column here showed but the lowest.*
The figure is the engine's own rule (`engine.py::_round_lists`) run with every list keeping the same share; no measurement is in it. Formally, with `n` the fixed count, `v` the values a list, `c` the ladder's share of the allowance and `ŷ` the yield so far (0.9 before the first round):

```
lists(round) = min(c, max(n, ceil(1.1 x missing / (v x ŷ))))
```

### `free_text.pool_max_sequences`: unset | a count

| | unset (default) | set to `c` |
|---|---|---|
| a round asks | `pool_parallel_choices` lists, every round | what the missing values need at the yield so far |
| at most | `pool_parallel_choices` lists a ladder | `c` over the ladders running at once, which also binds below `pool_parallel_choices` |
| the first round | 4 lists | `ceil(1.1 x target / (v x 0.9))`: 20 lists for a pool of 512, if the share allows |
| the ladder's budget | `2 x ceil(target / (n x v))` rounds | it stops once it has asked for that many values, in fewer rounds; every escalation level still gets one |
| the stored pool | keyed as before | keyed apart: more of it comes from the first sampling level |

Three limits are built in. The first round is sized on an assumed yield because none is known; a small second round corrects it. A ladder that asked and kept nothing is not widened: its trouble is the format or the prompt. And the ladder stops once it has asked for the values the fixed one may, so a column with a hopeless yield costs what it cost before, in fewer round trips.

## 7. What a pool cannot keep: its row

![The product title against two other columns of its row: in the source 62 % of titles name an audience and it is the row's department on 99.7 % of those, and 80.5 % of titles start with the row's brand; in what landed every title names an audience, it is the row's department on 49.7 %, and none starts with the row's brand](assets/llm-requests-pool-and-row.png)

*Claim: a pooled title agrees with its row's department on one row in two, and never with its brand.*
A pool is a marginal: a set of values for one column, drawn for a row without looking at the row (`engine.py`, the free-text draw). `generation.row_structure: coupled` does not change that; a free-text column is outside the copula. The first bar is the constraint's doing, not the pool's: the description asked for "the brand, who it is for, then the item", and every title obeys it where six source titles in ten do. A constraint's `format` is a distribution, not only a shape.

The direction is a pool conditioned on another column: one pool per value of a category (a department, a product category), filled by the same ladder and drawn by the row's own value. It multiplies the ladders, which is what makes §5's allowance the right unit. It is not built here.

## 8. The row structure on a second table

`catalog` holds an order between two amounts whose gap is as wide as the amounts: `cost` is never above `retail_price`. The search of ADR 0048 derives a gap only when it is narrow against its columns, so this order is correlation to it; ADR 0048 D5 keeps `row_structure_llm` for this case, and the taxi table could not show it.

![Rows whose cost is above their retail price, five seeds each: 27.2 % with independent draws, 0.008 % with the coupled draw, and the same 0.008 % with the model's proposals added](assets/llm-requests-row-structure.png)

*Claim: on a table with an order no search finds, the coupled draw keeps it on all but one row in ten thousand, and the model's proposals add nothing to that.*
Drawn each on its own, the two amounts are in the wrong order on a quarter of the rows. Drawn together they are tied by a rank correlation close to one, and the order survives without anyone naming it. Formally the copula keeps `P(cost <= retail_price)` only as far as the pair's dependence implies it, which is what ADR 0048 lists as a limit; on this pair that is all but one row in ten thousand. Code: `engines/joint/coupling.py`, `engines/joint/propose.py`.

<!-- row-structure:begin -->
| row structure | rows with cost above retail price | rank-dependent pairs lost | `table.detection_auc` |
|---|---:|---:|---:|
| independent | 27.168% ± 0.493 | 1 of 1 | 0.9991 |
| coupled | 0.008% ± 0.011 | 0 of 1 | 0.9965 |
| coupled, with the model's proposals | 0.008% ± 0.011 | 0 of 1 | 0.9971 |

Rows that break the order, of 5,000, seed by seed, in both coupled sweeps: 1, 0, 1, 0, 0. The model proposed 3 relations; the reference rows bore out 0. Qwen 2.5 7B, asked the same, proposed 1; the reference rows bore out 0.
<!-- row-structure:end -->

What this says about the two settings of ADR 0048:

- **`generation.row_structure: coupled` is worth its cost on this table too.** The order holds, the one rank-dependent pair is kept, and the copying tests do not move (no exact or near match in any sweep). It also needs no model. Its measured price is unchanged from the taxi table: about 60 % more launch time at a million rows on the local runner, not yet measured on Dataflow. It is the default since 2026-12-04 (ADR 0048, revision), and a Dataflow launch decides whether it stays.
- **`generation.row_structure_llm: on` changed no row.** The model was shown six columns with their descriptions, two of which state the order in words. It proposed three relations, each naming the key as what fixes another column; none was the order, and the reference rows bore out none, so the plan is the coupled one and the two sweeps break the order on the same rows, seed for seed. A second model, Qwen 2.5 7B, named the right two columns and the wrong relation (the cost as what fixes the retail price, not an order between them); that was discarded too. On the taxi table the same key had proposed only what the search had already found (the row-coherent design, §3). On both tables measured its cost is one request a table and a rebuild of the stored pools when it is switched; its gain is nothing. The check on the data did its work: nothing wrong was applied.
- **What would change that reading:** a table where the coupled draw still breaks a rule the scoreboard lists, whose columns are described. Neither public table is one.

## 9. Flags for the server

`serving.vllm_server_args` adds flags to the command line the client builds. Measured here, on the one flag a laptop can show:

<!-- startup:begin -->
| | without the flag | with `language-model-only` |
|---|---|---|
| ready, seconds (median) | 28.0 (4 starts: 27.4 to 30.9) | 16.9 (5 starts: 15.8 to 17.1) |
| image and audio towers | loaded: 478 M parameters, 912 MiB | not loaded |
| KV cache set aside | 537 to 578 blocks (0.46 to 0.49 GiB) | 3,110 blocks (2.66 GiB) |
<!-- startup:end -->

Gemma 4 E4B reads images and audio as well as text, and the server loads those towers by default. `language-model-only` leaves them out: the start is shorter, and the local server, which sizes its KV cache from the memory it finds free, sets aside several times the blocks. On this laptop that changes what §5 measured: the 72 sequences that over-committed the cache fit in it.

The last line of §5's table is that measurement: the four ladders under the allowance of 72, on a server started with the flag, peak at 23 % of the cache with nothing preempted, in 291 seconds against 345.

The flag is vLLM's (`--language-model-only`, "disables all multimodal inputs"), so the key carries it to a CUDA server unchanged. Whether a cold start with it succeeds there, and what it frees on an L4, is for §11.

What a laptop cannot show is the other use of the key: a pinned `gpu-memory-utilization`. The production client derives the share from the free VRAM and caps it at 0.85, because a T4 overflowed at 0.90 with CUDA graphs on top of the budget (`vllm_client.py::_VLLM_MAX_DYNAMIC_UTILIZATION`). The cap stays; a deployment that has measured its card and its vLLM release pins another share in its config file, and the launch records it.

## 10. Where the GPU is needed

Only in the pool branch, once a launch, on the worker that runs it; and by the embedder, while it embeds. A launch whose pools and proposals are stored asks the model nothing:

- the launch after a cold one logs `pool_build_skipped`, `freetext_pool_store_hit` and `freetext_pools_warm`, and neither `vllm_ready` nor `vllm_reuse`: the server is not contacted (every second to fifth run of the sweeps of §8);
- the constraint router's columns never needed it (`constraint_sampler_active route=pattern`).

So a fleet can be fitted to that: one launch with a GPU builds the stores for a table (any `num_rows`; the stores are keyed by the reference sample, the model and the settings that shape them), and the launches that generate the rows need none. `llm_route_unused` already says so in the log of a launch that never needed the model. What is missing is a launch surface for it: `serving.gpu` names an L4 or a T4 and no CPU-only profile. That is not changed here.

## 11. What an L4 has to confirm

Both keys are defaults now, so a launch with no config file is the *set* arm of each comparison and a `config_uri` file with the old value is the other (ADR 0050, revision, R4). The first launch of an image with the new defaults builds its pools cold: it is the launch to time.

1. The same table and model launched cold with `pool_max_sequences` unset and set, three times each: with it set the pool phase is shorter, `vllm:num_preemptions_total` stays 0 and no request waits.
2. The allowance: the largest number of sequences at which the cache stays under about nine tenths with four ladders running, read off `pool_ladder.py`'s table or the same metrics on the worker.
3. The variety of the pool that landed, with the launch's evaluation: §3's loss is acceptable or it is not.
4. One launch with `vllm_server_args: language-model-only` on a multimodal checkpoint, cold and warm, that reaches `vllm_ready`; and the same with a pinned memory share.

## 12. Retrieval: who chooses a prompt's examples, and how

Retrieval has one job in `b1_rag`: among a column's values, choose the eight that seed its pool prompt (`rag.rag_top_k`). Two things decide them. The **embedder** places the values in a space: the hashing one by their characters, `bge-small-en-v1.5` (what a deployment sets with `--embedder_uri`) by their meaning. The **strategy** (`--pool_seed_strategy`) picks in that space: `centroid` takes the eight nearest the middle of the column, `kcenter` eight that are far from one another, `kcenter_rotate` the same from another start on each attempt. Nothing else reads a vector: the marginals come from the sample. Until this section the loop had only ever run the hashing embedder. Code: `rag/retrieval.py::select_seed_examples`, `engine.py::_column_seed_examples`.

![The yield of every cold build of the catalog's product titles: with centroid seeds between 0.55 and 0.71 whichever embedder chose them, with kcenter seeds between 0.82 and 0.85 for both](assets/llm-requests-retrieval.png)

*Claim: how the seeds are chosen shows in the pool, and who chooses them does not. Seeds that span the column keep more of what the model writes with either embedder; under either strategy the two embedders are within one build's spread of each other.*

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

What the two embedders pick, read without the model (`pool_ladder.py --seeds`), and what else was read:

<!-- seeds:begin -->
| strategy | seeds in common, of 8 | mean cosine between the seeds: hashing | bge-small | categories spanned, of 26: hashing | bge-small |
|---|---:|---:|---:|---:|---:|
| `centroid` | 0 | 0.62 | 0.66 | 5 | 7 |
| `kcenter` | 0 | 0.52 | 0.40 | 7 | 5 |
| `kcenter_rotate` | 1 | 0.52 | 0.39 | 8 | 8 |

Yield on the four `people` columns at `centroid`, hashing and bge-small: `city` 0.67 and 0.63; `street_address` 0.38 and 0.29; `first_name` 0.34 and 0.31; `last_name` 0.12 and 0.06. What the evaluator reads of the rows that landed: `catalog` 7 of 77 readings differ, the overall score by 0.0003; `people` 7 of 83 readings differ, the overall score by 0.0014. Embedding the 1,024 row documents on CPU: 6.0 s (median of 8 setups); reading them back from the chunk store in a warm launch: 2.3 s.
<!-- seeds:end -->

- **The two embedders never choose the same examples**, and it does not matter here. Under `centroid` the real embedder's eight are closer to one another than the hashing one's (the densest region of a semantic space is one kind of product); under `kcenter` they are further apart. Either way the pool, and the evaluator's reading of the rows that landed, come out the same within what one build or one seed varies.
- **`kcenter` is the finding.** Three cold builds a cell: no `centroid` build reaches the lowest `kcenter` one, with either embedder. A likely reason, not measured here: shown eight titles of one kind the model writes more titles of that kind, and more of them repeat what the pool already holds. The pool fills in a round less. Its variety is no higher (distinct-2 a little lower): the gain is in what is kept, not in how the kept values differ.
- **What this does not say.** One column, one model, rounds of four lists. With sized rounds (§6) most of a pool comes from the first round, where the seeds matter most, so the gain could be larger or smaller. `--pool_seed_strategy` is a launch flag: a Dataflow launch can set `kcenter` from the DAG, on the image as it is, and `freetext_pool_built` says what it kept. The default stays `centroid` until that has been read.
- **The real embedder costs seconds, once.** A cold launch embeds its 1,024 row documents twice (the pool branch and the generate step); a warm launch reads the vectors back from the chunk store (`b1_chunks_reused`) and loads neither the embedder nor the model. On an L4 the embedder takes the GPU while it embeds and hands it back before the server starts (ADR 0019).
- **On a Mac, torch and faiss each bring an OpenMP runtime**, and the second to load aborted every launch that used the real embedder. `run_local.py` now lets it in (`KMP_DUPLICATE_LIB_OK`); with the two loaded, torch must load first, which is the engine's order. A Linux worker's wheels do not clash.

## 13. Figure provenance

```bash
uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py           # the figures, with the palette check
uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py --table   # the tables above
```

Every number is in the script's `MEASURED` block, with the command and the commit each came from. Raw evidence: `runs/local_pool_ladder/<RUN>/results.json` with the launch logs and the pools, and `runs/local_loop/_sweeps/<SWEEP>/sweep.json` (local, gitignored). Palette: blue for what is kept or the source, orange for what is lost, aqua for the sized ladder; the OKLab separation of the hues that touch is checked on every regeneration.

| Figure | File | Content |
|---|---|---|
| One column | `assets/llm-requests-one-column.png` | seconds and peak KV cache per request size, MEASURED |
| Asked and kept | `assets/llm-requests-asked.png` | values asked and kept per request size, MEASURED |
| Variety | `assets/llm-requests-variety.png` | distinct-2 of the pool per request size, MEASURED |
| Yield | `assets/llm-requests-yield.png` | what became of the values asked, five columns, MEASURED |
| Four columns | `assets/llm-requests-four-columns.png` | cache, waiting and preempted requests, seconds, MEASURED |
| Round sizing | `assets/llm-requests-round-sizing.png` | rounds against yield, fixed and sized: CONCEPT, the engine's rule |
| Pool and row | `assets/llm-requests-pool-and-row.png` | a pooled title against its row, MEASURED |
| Row structure | `assets/llm-requests-row-structure.png` | an order no search finds, three settings, MEASURED |
| Retrieval | `assets/llm-requests-retrieval.png` | the yield of every cold build, by embedder and seed strategy, MEASURED |

Sources: vLLM's metrics ([docs.vllm.ai, production metrics](https://docs.vllm.ai/en/stable/usage/metrics/)) and server arguments ([docs.vllm.ai, `vllm serve`](https://docs.vllm.ai/en/stable/cli/serve/)), retrieved 2026-12-04; distinct-n: Li, Galley, Brockett, Gao and Dolan, "A Diversity-Promoting Objective Function for Neural Conversation Models", [NAACL 2016](https://aclanthology.org/N16-1014/).
