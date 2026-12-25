# ADR 0050 — Pool requests are measured and sized, and the vLLM server takes flags from the config

**Status:** Accepted on the local loop (2026-12-04). Both keys are defaults since that day ([revision](#revision-2026-12-04-both-keys-are-defaults)), and a third key since [2026-12-06](#revision-2026-12-06-a-short-code-is-sampled-not-asked-free_textcode_max_mean_len). Not measured on an L4 yet.
**Amended by:** [ADR 0055](0055-serving-compatibility-registry.md) D8 (when the server flags are dropped).
**Evidence:** [what `b1_rag` asks the model](../designs/2026-12-04-llm-requests-b1.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0050-llm-requests-sized-and-observable.md).
**Extends:** [ADR 0014](0014-vllm-model-client-owns-server.md). [ADR 0018](0018-parallel-batched-freetext-pools.md). [ADR 0033](0033-pool-ladder-integrity-at-scale.md). [ADR 0047](0047-local-macos-inference-and-emulators.md).
**Keeps:** [ADR 0013](0013-distribution-estimator-spine.md): the model is asked O(1) times per run, never per row.

## Context

`b1_rag` asks the model for the free-text pools, in rounds, before any row exists. It can also ask once per table for the relations between columns ([ADR 0048](0048-row-coherent-sampling.md) D5). Everything after that is NumPy on the CPU.

The cost of a round could not be measured without Dataflow, for three reasons:

- **No local launch reached the model.** The taxi tables have no free text. The text of the `thelook_ecommerce` tables grows from its shape at default settings, unless a column's description carries a constraint.
- **No local table could carry a constraint.** A launch reads descriptions from the landing table and drops the source's, because the source's text belongs to another team. The first launch created the local landing tables, with no description. So the descriptions of the taxi sources had never reached a prompt either.
- **The log did not say what a pool cost.** It gave the size and the seconds, not the rounds, the values asked for or the share kept.

Two settings were also fixed. Every round asked for the same four lists, whatever the pool still missed. A server flag could be changed only in code.

![One pool: a prompt goes to the vLLM server, new values in the right format are kept, and another round follows until the pool is full](../assets/diagrams/pool-loop.svg)

## Decision

| Key | Default | What it does |
|---|---|---|
| `free_text.pool_max_sequences` | `24` | the most completions that all ladders keep on the server at once (D3) |
| `serving.vllm_server_args` | `language-model-only` | extra flags for the vLLM command (D4) |
| `free_text.code_max_mean_len` | `4` | a string column this short is sampled, not asked (revision of 2026-12-06) |

### D1 — Two public scenarios whose text the model writes

`thelook_text.catalog` has one such column, so one ladder alone. `thelook_text.people` has four, so four ladders at once. Their constraints are on the landing tables, which are created empty and described before the launch, as a deployment does. Two more columns have a constraint that needs no model.

`catalog` also holds an order that no search finds: `cost <= retail_price`, whose gap is as wide as the two amounts. ADR 0048 D5 keeps its proposals for such a case.

### D2 — The pool milestone carries the ladder's own counts

`freetext_pool_built` logs the rounds, the values asked for, the values kept, and the `yield` (kept over asked). The yield is the number that sizes a request, and every launch now logs it. `scripts/local/pool_ladder.py` adds the server's own metrics: KV-cache use, waiting requests and preemptions.

### D3 — A round is sized from what the pool still misses

```
lists = min(c / ladders, max(n, ceil(1.1 × missing / (v × yield))))
```

`c` is `pool_max_sequences`, `n` is `pool_parallel_choices` (4) and `v` is `pool_values_per_call` (32). `ladders` is how many columns fill at once. The yield is 0.9 before the first round.

![Rounds to fill a pool of 512 against the yield: five to forty with four lists a round, one to seven with sized rounds under a cap of twenty-five lists](../designs/assets/llm-requests-round-sizing.png)

*Concept figure, from the engine's own rule: a sized ladder needs few rounds at almost any yield.*

- **The first round uses an assumed yield, because none is known yet.** A second, small round corrects it. A fixed wide round cannot: its last round is as wide as its first.
- The share `c / ladders` also binds below `n`, so many columns cannot overfill the KV cache.
- A ladder stops after it has asked for as many values as fixed rounds could. Each escalation level still gets its round. Otherwise a wide first round would cut off a column that needs a higher temperature.
- A ladder that kept nothing is not widened: its problem is the format or the prompt.
- Unset, every round asks for `n` lists.

### D4 — The server's command takes flags from the config (revised)

Write `flag` or `flag=value`, without dashes and separated by spaces. The launch refuses a flag that the client or another key owns, such as `model`, `port`, `dtype` or the LoRA flags. A given `gpu-memory-utilization` replaces the computed share. The computed share itself stays at 0.85 or less, since a T4 ran out of memory at 0.90.

It is one key, not one per flag. Which flags help depends on one checkpoint, on one GPU, under one vLLM release. That is what an environment's config file describes.

When the server exits at start and one of these flags can be the cause, the client starts it once more without them and logs `vllm_server_args_dropped`. A server that is slow to start keeps them.

### D5 — Which defaults move (revised)

This record moved none at first, because a laptop's server batches as another machine does. The revisions below moved three. `pool_parallel_choices` stays 4 and `row_structure_llm` stays `off`.

## Consequences

- **Limit: a pool ignores the row.** A product title agrees with its row's department on one row in two, whatever `row_structure` says. Pools per category would fix it and are not built.
- **Limit: variety.** A pool filled in one or two rounds takes its values from the first sampling levels, so its texts differ less. `pool_max_sequences: null` brings the fixed rounds back.
- The launch checks the form of a server flag, not its meaning. The worker finds a flag that the server does not know.
- A launch whose pools are stored starts no server. A fleet with no GPU could run it, but no launch surface offers a CPU profile, and this record does not add one.

## Alternatives

- **A larger fixed round.** One number cannot fit a column that keeps nine values in ten and one that keeps a third. Sized for the first, the second needs three wide rounds. Sized for the second, the first asks for too much.
- **A yield estimated before the first round,** from the profile or an earlier launch. The first round is that estimate, at no extra cost.
- **All escalation levels side by side in one round.** It would keep the variety that a wide round loses. But a level is a retry that happens only when needed. It is not built, and it is the next thing to measure.
- **One key per server flag.** It would follow vLLM's releases forever.
- **A higher limit than 0.85 in code.** The limit protects every card that nobody has measured.
- **Descriptions on `thelook_ecommerce` itself.** Its launches stand for a deployment with no descriptions, and their measured times would move.

## Acceptance

- **On a Mac, met:** a sized pool fills in fewer rounds and asks for no more values than a fixed one.
- **On an L4, open:** launch the same table cold with `pool_max_sequences` unset and set, three times each. Set, the pool phase is shorter, no request waits and `vllm:num_preemptions_total` stays 0. The pool's variety stays within what the evaluation tolerates. A multimodal checkpoint reaches `vllm_ready` with `language-model-only`, cold and warm.

## Revision 2026-12-04: both keys are defaults

The maintainer decided it before the L4 run, for the reason in [ADR 0048](0048-row-coherent-sampling.md#revision-2026-12-04-the-three-keys-are-the-defaults). The evidence is the local loop's. Sized rounds took about half the time for one text column. A text-only start is shorter and leaves several times the KV cache.

- **R1 — Why 24.** It was the fastest setting on the local server that preempted no request with four columns, which then get six lists each. The KV cache stayed under half full, and three times as many sequences filled it. An L4's cache is different: read `vllm:num_preemptions_total` and `vllm:kv_cache_usage_perc` there before you widen it. The cost is variety, on both models measured.
- **R2 — Why `language-model-only` is safe.**
  - vLLM has the flag since v0.21.0, this project's floor ([`arg_utils.py`](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/engine/arg_utils.py)).
  - A text-only checkpoint ignores it: vLLM reads it only for a model [that supports multimodal input](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/config/model.py).
  - A start that fails with it is tried once more without it (D4). The generation record still shows the configured value, so the milestone is what says that the server ran without.
- **R3 — Stored pools stay apart.** The first launch at the new default builds its pools again, and it is the launch that the acceptance wants to time. A file with `pool_max_sequences: null` finds the old pools.
- **R4 — The way back** is a `config_uri` file, never `sdfb_env.yaml`: `free_text.pool_max_sequences: null` and `serving.vllm_server_args: ''`. If the L4 acceptance fails for a key, its default goes back in one commit.

## Revision 2026-12-06: a short code is sampled, not asked (`free_text.code_max_mean_len`)

`b1_rag` asked the model for every string column of more than 50 distinct values. On the energy certificates of the local loop it asked for house numbers, floors and staircases. The values it can write for them are the source's own, and a pool refuses those ([ADR 0023](0023-source-domain-pool-rejection.md)).

- **Gemma 4 E4B:** the pools filled from the shape fallback, and every landed house number was one that the source never holds.
- **Qwen 2.5 7B, the model served on Dataflow:** the pool stayed empty and the launch failed twice (`FreeTextEmptyYieldError`). For one column 614 values were parsed, and 614 were refused as copies.

Now a string column whose values average at most four characters is sampled from its observed values. The check comes after the date and identifier routes, so it touches only a column that would reach the model. A column with a constraint is still asked. The launch logs `short_code_column`, and `0` turns the rule off. The key shapes three stores, so the first launch builds them again.

Measured on the local loop: the energy certificates, 5,000 rows, five seeds a side, Gemma 4 E4B:

| | Before | After |
|---|---|---|
| columns asked of the model | 5 | 2 |
| launch, seconds (mean) | 412 | 277 |
| failing `column.*` and `field.*` cells (mean) | 72.2 | 62.8 |
| `table.pmse_ratio` (mean) | 23.7 | 16.6 |

No other reading of 55 moved beyond the spread between seeds. On Qwen the launch now completes (three seeds).

With two columns left, the question of the allowance came back. Two cold pool builds each way gave no single answer, so the default stays 24:

| `pool_max_sequences` | Gemma 4 E4B, seconds | Qwen 2.5 7B, seconds |
|---|---|---|
| 24 | **277 and 267** | 317 and 322 |
| 48 | 316 and 361 | **273 and 250** |
