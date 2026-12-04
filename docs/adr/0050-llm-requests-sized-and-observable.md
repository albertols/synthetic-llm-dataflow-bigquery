# ADR 0050 — What `b1_rag` asks the model is measurable on a laptop, a pool round can be sized from what the pool still misses, and the vLLM server takes flags from the config

**Status:** ACCEPTED on the local loop (2026-12-04), every new behaviour opt-in. **Not yet run on Dataflow**: the two keys stay off by default, and the L4 acceptance below decides whether either becomes one.
**Evidence:** [`docs/designs/2026-12-04-llm-requests-b1.md`](../designs/2026-12-04-llm-requests-b1.md) (the loop's readings on two models, with what a laptop can and cannot say).
**Extends:** [ADR 0018](0018-parallel-batched-freetext-pools.md) (the pool ladder: its rounds can now differ in width) · [ADR 0033](0033-pool-ladder-integrity-at-scale.md) (the ladder's budget and its exits are kept) · [ADR 0014](0014-vllm-model-client-owns-server.md) (the client still owns the server; the config can add flags to its command) · [ADR 0047](0047-local-macos-inference-and-emulators.md) (two more public scenarios, and a probe) · [ADR 0048](0048-row-coherent-sampling.md) (its proposals are measured on a table where they can matter).
**Keeps:** [ADR 0013](0013-distribution-estimator-spine.md) (the model is asked O(1) times per run, never per row) · [ADR 0024](0024-structured-prompt-constraint-templates.md) / [ADR 0028](0028-constraint-router-relational-plan.md) (constraints and their router, unchanged) · [ADR 0043](0043-generator-config.md) (two catalogued file keys; the golden rows do not change).

## Context

`b1_rag` asks the model for three things, all before a row is generated: a pool of values for each free-text column (a ladder of round trips, ADR 0018), the relations between columns when `row_structure_llm` is on (one request a table, ADR 0048), and nothing else. Everything after is NumPy on the worker's CPU.

Until now none of that could be measured without a Dataflow job:

- **No local launch called the model.** The taxi scenarios hold numbers, codes and instants. The public `thelook` tables have free text, but at the product's defaults it is grown from its shape (`freetext_expansion: identifiers`), and the pool ladder runs only for a column whose description carries an `llm_prompt_constraint`.
- **No local table carried one, and none could have.** A launch reads its column descriptions from the LANDING table and strips the source's (`run_pipeline.py::overlay_target_metadata`: the source's prose belongs to another team). The local landing tables were created by the first launch, undescribed, so no description, constraint or not, ever reached a prompt: not the taxi sources' either.
- **A launch log did not say what a ladder cost.** `freetext_pool_built` gave the pool's size and seconds, not the rounds, the values asked for or the share of them kept.

Two settings of the ladder and of the server were also fixed where a deployment needs to move them: every round of a ladder asked the same four lists whatever the pool still missed, and the server's command line could be changed only by editing the client.

## Decision

Five parts. None changes a default.

### D1 — two public scenarios whose text the model writes, described on the landing table

`scripts/local/text_scenarios.py` builds `thelook_text.catalog` (every `products` row) and `thelook_text.people` (30,000 `users` rows) from the public files already on disk. `seed_emulators.py --text` loads the sources undescribed and provisions the LANDING tables empty and described (`provision_landing`), as a deployment's Terraform does. The descriptions carry prose for every column and an `llm_prompt_constraint` on six of them:

- four the model writes (`route: llm`): one in `catalog`, so a ladder alone; four in `people`, so four ladders at once;
- two the constraint router samples from a pattern without the model (`sku`, `email`).

`catalog` also holds an order no search finds: `cost <= retail_price`, whose gap is as wide as the two amounts. That is the case ADR 0048 D5 keeps `row_structure_llm` for.

`thelook_ecommerce` stays as it is. The taxi scenarios keep their rows, and gain what they lacked: their landing tables are provisioned described too. Their sources were described from the start (ADR 0047 D11), and no launch had read a word of it.

### D2 — the pool-built milestone carries the ladder's own counts

`freetext_pool_built` gains `rounds`, `lists` (a round's fixed count), `lists_max` (the widest round), `asked` (values requested), `parsed`, `llm_values` (kept: new, in format, not a source value), `copies`, `echoes` and `yield` (kept over asked). The yield is the number a request is sized from, and it is now in every launch log, on Dataflow as on a laptop.

`scripts/local/pool_ladder.py` reads it: one cold pool build per value of `free_text.pool_parallel_choices`, with the server's own metrics sampled once a second while the launch runs (`vllm:kv_cache_usage_perc`, `vllm:num_requests_waiting`, `vllm:num_preemptions_total`, the token counters) and the variety of the pool that landed. The metric names are vLLM's, and the local server (vllm-metal) exposes the same ones.

### D3 — a round is sized from what the pool still misses (`free_text.pool_max_sequences`)

Unset (the default), every round asks `pool_parallel_choices` lists, as before. Set to `c`, the round `r` of a ladder asks

```
n_r = min(c / ladders, max(n, ceil(1.1 x missing / (v x yield))))
```

lists, where `n` is `pool_parallel_choices`, `v` is `pool_values_per_call`, `missing` is the target less what the pool holds, `yield` is kept over asked so far (0.9 before the first round), and `ladders` is how many column ladders run at once (`pool_build_max_workers` at most). `c` is the most completions the ladders may have on the server together: the sequences its KV cache then holds.

- The first round is sized on an assumed yield because none is known; a second, small round corrects it. A fixed wide round cannot: its last round is as wide as its first and over-asks.
- A sized ladder stops once it has asked for as many values as the fixed one may (`2 x ceil(target / (n x v))` rounds of `n` lists): the round that takes it there is its last. One exception: every escalation level still gets its round, so a column that needs a higher temperature to yield anything is not cut off by a wide first round.
- A ladder that has asked and kept nothing is not widened.
- `c / ladders` binds below `n` too: with many columns at once it narrows the rounds instead of over-committing the cache.

The key shapes the pool (more of it comes from the first sampling level), so it salts the stored pools like `pool_parallel_choices` does.

### D4 — the server's command line takes flags from the config (`serving.vllm_server_args`)

A file key: `flag` or `flag=value` without the leading dashes, separated by spaces. `server_flags` reads it when the config is read and refuses a token that is not a flag, a flag given twice, and the flags the client or another key owns (`model`, `served-model-name`, `host`, `port`, `dtype`, `max-model-len`). Both clients put the flags on the command they build. One that pins `gpu-memory-utilization` replaces the share `VLLMModelClient` derives from the free VRAM (capped at 0.85 since a T4 overflowed at 0.90); the cap itself does not move.

One key and not one per flag: which flags help is a property of one checkpoint on one GPU under one vLLM release (`language-model-only` for a multimodal checkpoint served for text, a memory share, a cap on the sequences it batches), and that is what an environment's config file describes. The launch records the value with the rest of its configuration.

### D5 — no default moves

- `free_text.pool_parallel_choices` stays 4 and `pool_max_sequences` unset: the measurements here are a laptop's, where the server's batch is a different machine's.
- `generation.row_structure` stays `independent` (ADR 0048 D1: a Dataflow launch decides), and `row_structure_llm` stays `off`.

## Alternatives considered

- **A larger fixed `pool_parallel_choices`.** One number cannot fit a column that keeps nine values in ten and one that keeps a third: sized for the first it takes the second three wide rounds, sized for the second it over-asks the first. And every round stays as wide as the first, so the last one asks for values the pool has no room for.
- **Sizing from a yield estimated before the first round** (from the column's profile, or an earlier launch's milestone). The first round is the estimate, at no extra cost.
- **Running the escalation levels side by side in one round**, to keep the variety a single wide round loses. It changes what the levels are for (a retry that happens only when needed); not built, and named as the next thing to measure in the design document.
- **One key per server flag**, or raising the 0.85 cap in code. A key per flag follows vLLM's releases forever; the cap protects every card the client has not been measured on.
- **Describing `thelook_ecommerce` itself.** The relational launches mirror a deployment whose tables are not described; their measured timings would move.

## Consequences

- A launch log says what each ladder cost, so a request can be sized from a Dataflow job's own log.
- **Known limit: a pool is a marginal.** A pooled column is drawn independently of its row, whatever `row_structure` says: a product title that names an audience agrees with the row's department on one row in two. The design document measures it; pools conditioned on another column are the direction, and are not built here.
- **Known limit: variety.** A ladder that fills in one round takes every value from the first sampling level. The design document measures the loss.
- A flag the server does not know stops it at start, on the worker; `vllm_server_args` checks the form of a flag, not its meaning.
- The model stays out of generation. A launch whose pools and proposals are stored starts no server, which is what makes a CPU-only fleet for warm launches possible; the launch surfaces name two GPU profiles and no CPU one, and that is not changed here.

## Acceptance

Falsifiable with what exists today.

On a Mac (`docs/LOCAL_STACK.md` §8):

1. `seed_emulators.py --text all`, then a launch of `catalog`: `prompt_constraints_found columns=name,sku`, `constraint_sampler_active column=sku`, and one `freetext_pool_built column=name` with `rounds`, `asked` and `yield`.
2. `pool_ladder.py --table catalog --lists 4 --set free_text.pool_max_sequences=25`: the pool fills in fewer rounds than without the key, and `asked` is no more than without it.
3. With the default config, `pytest -m "not gpu and not gcp"` is green with the golden rows untouched, and no `freetext_pool_built` field that existed changes.
4. `serve_llm.py --server_args language-model-only` starts the local server with the flag on its command line.

On an L4, before either key becomes a default: the same table and model launched cold with `pool_max_sequences` unset and set, three times each. Set, the pool phase is shorter, `vllm:num_preemptions_total` stays 0 and no request waits; the pool's variety is within what the launch's evaluation tolerates. And one launch with `vllm_server_args: language-model-only` on a multimodal checkpoint, cold and warm, that reaches `vllm_ready`.
