# ADR 0050 — Pool requests are measured and sized, and the vLLM server takes flags from the config

**Status:** Accepted on the local loop (2026-12-04). Both keys are defaults since that day ([revision](#revision-2026-12-04-both-keys-are-defaults)), and a third key since [2026-12-06](#revision-2026-12-06-a-short-code-is-sampled-not-asked-free_textcode_max_mean_len). Not measured on an L4 yet.
**Amended by:** [ADR 0055](0055-serving-compatibility-registry.md) D8 (when the server flags are dropped).
**Evidence:** [what `b1_rag` asks the model](../designs/2026-12-04-llm-requests-b1.md). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0050-llm-requests-sized-and-observable.md).
**Extends:** [ADR 0014](0014-vllm-model-client-owns-server.md). [ADR 0018](0018-parallel-batched-freetext-pools.md). [ADR 0033](0033-pool-ladder-integrity-at-scale.md). [ADR 0047](0047-local-macos-inference-and-emulators.md).
**Keeps:** [ADR 0013](0013-distribution-estimator-spine.md): the model is asked O(1) times per run, never per row.

## Context

`b1_rag` asks the model for the free-text pools, in rounds, before any row exists. No local launch reached the model, so the cost of a round could not be measured without Dataflow. Every round asked for the same four lists, whatever the pool still missed. A server flag could be changed only in code.

![One pool: a prompt goes to the vLLM server, new values in the right format are kept, and another round follows until the pool is full](../assets/diagrams/pool-loop.svg)

## Decision

| Key | Default | What it does |
|---|---|---|
| `free_text.pool_max_sequences` | `24` | the most completions that all ladders keep on the server at once (D3) |
| `serving.vllm_server_args` | `language-model-only` | extra flags for the vLLM command (D4) |
| `free_text.code_max_mean_len` | `4` | a string column this short is sampled, not asked (revision of 2026-12-06) |

### D1 — Two public scenarios whose text the model writes

`thelook_text.catalog` has one such column and `thelook_text.people` has four. Their constraints are on the landing tables, where a launch reads them.

### D2 — The pool milestone carries the ladder's own counts

`freetext_pool_built` logs the rounds, the values asked for, the values kept, and the `yield` (kept over asked). `scripts/local/pool_ladder.py` adds the server's own metrics.

### D3 — A round is sized from what the pool still misses

```
lists = min(c / ladders, max(n, ceil(1.1 × missing / (v × yield))))
```

`c` is `pool_max_sequences`, `n` is `pool_parallel_choices` (4) and `v` is `pool_values_per_call` (32). `ladders` is how many columns fill at once. The yield is 0.9 before the first round.

- The share `c / ladders` also binds below `n`, so many columns cannot overfill the KV cache.
- A ladder stops after it has asked for as many values as fixed rounds could. Each escalation level still gets its round.
- A ladder that kept nothing is not widened: its problem is the format or the prompt.
- Unset, every round asks for `n` lists.

### D4 — The server's command takes flags from the config (revised)

Write `flag` or `flag=value`, without dashes and separated by spaces. The launch refuses a flag that the client or another key owns, such as `model`, `port`, `dtype` or the LoRA flags. A given `gpu-memory-utilization` replaces the computed share. When the server exits at start and one of these flags can be the cause, the client starts it once more without them and logs `vllm_server_args_dropped`. A server that is slow to start keeps them.

### D5 — Which defaults move (revised)

This record moved none at first. The revisions below moved three. `pool_parallel_choices` stays 4 and `row_structure_llm` stays `off`.

## Consequences

- **Limit: a pool ignores the row.** A product title agrees with its row's department on one row in two. Pools per category would fix it and are not built.
- **Limit: variety.** A pool filled in one or two rounds takes its values from the first sampling levels, so its texts differ less. `pool_max_sequences: null` brings the fixed rounds back.
- A launch whose pools are stored starts no server.

## Alternatives

- **A larger fixed round.** One number cannot fit a column that keeps nine values in ten and one that keeps a third.
- **One key per server flag.** It would follow vLLM's releases forever.

## Acceptance

- **On a Mac, met:** a sized pool fills in fewer rounds and asks for no more values than a fixed one.
- **On an L4, open:** launch the same table cold with `pool_max_sequences` unset and set, three times each. Set, the pool phase is shorter and `vllm:num_preemptions_total` stays 0. A multimodal checkpoint reaches `vllm_ready` with `language-model-only`.

## Revision 2026-12-04: both keys are defaults

The maintainer decided it before the L4 run, for the reason in [ADR 0048](0048-row-coherent-sampling.md#revision-2026-12-04-the-three-keys-are-the-defaults).

- **R1 — Why 24.** It was the fastest setting on the local server that preempted no request with four columns. An L4's cache is different: read `vllm:num_preemptions_total` and `vllm:kv_cache_usage_perc` there before you widen it.
- **R2 — Why `language-model-only` is safe.** vLLM has the flag since v0.21.0, this project's floor ([`arg_utils.py`](https://github.com/vllm-project/vllm/blob/v0.26.0/vllm/engine/arg_utils.py)). A text-only checkpoint ignores it.
- **R3 — Stored pools stay apart.** The first launch at the new default builds its pools again.
- **R4 — The way back** is a `config_uri` file, never `sdfb_env.yaml`: `free_text.pool_max_sequences: null` and `serving.vllm_server_args: ''`.

## Revision 2026-12-06: a short code is sampled, not asked (`free_text.code_max_mean_len`)

The model was asked for house numbers, floors and staircases. The values it can write for them are the source's own, and a pool refuses those ([ADR 0023](0023-source-domain-pool-rejection.md)). With Qwen 2.5 7B the pool stayed empty and the launch failed.

Now a string column whose values average at most four characters is sampled from its observed values. A column with a constraint is still asked. The launch logs `short_code_column`, and `0` turns the rule off. The key shapes three stores, so the first launch builds them again.

Measured on the local loop: the energy certificates, 5,000 rows, five seeds a side, Gemma 4 E4B:

| | Before | After |
|---|---|---|
| columns asked of the model | 5 | 2 |
| launch, seconds (mean) | 412 | 277 |
| failing `column.*` and `field.*` cells (mean) | 72.2 | 62.8 |
| `table.pmse_ratio` (mean) | 23.7 | 16.6 |

No other reading of 55 moved beyond the spread between seeds. With two columns left, 24 was the faster allowance on Gemma and 48 on Qwen, so the default stays 24.
