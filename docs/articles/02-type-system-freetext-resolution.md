---
title: "LLM and Statistical Synthetic Data with Dataflow — Part 2: the type system, and how free-text is actually resolved"
series_index: 2
sources:
  - docs/DDL_CONTRACT_GUIDE.md
  - docs/adr/0005-live-select-reference-data.md
  - docs/adr/0013-distribution-estimator-spine.md
  - docs/adr/0019-rag-population-scoped-to-consumers.md
  - docs/adr/0020-freetext-pools-as-persisted-artifact.md
  - docs/adr/0022-stats-driven-generation.md
  - docs/adr/0023-source-domain-pool-rejection.md
  - docs/adr/0024-structured-prompt-constraint-templates.md
  - docs/adr/0026-measurement-first-mask-integrity.md
  - docs/adr/0028-constraint-router-relational-plan.md
  - docs/adr/0033-pool-ladder-integrity-at-scale.md
  - docs/adr/0034-generation-throughput-single-barrier-shared-engines.md
  - docs/adr/0048-row-coherent-sampling.md
  - docs/adr/0050-llm-requests-sized-and-observable.md
  - docs/designs/2026-07-24-reference-sample-scaling.md
  - docs/designs/2026-08-05-source-table-stats.md
figures:
  - docs/assets/diagrams/column-routes.svg
  - docs/designs/assets/sampling-error-dkw.png
  - docs/assets/diagrams/freetext-exits.svg
  - docs/designs/assets/constraint-router-pk-blocker.png
  - docs/designs/assets/constraint-router-outcomes.png
  - docs/designs/assets/r6-scale-format-gate.png
  - docs/assets/diagrams/pool-loop.svg
  - docs/designs/assets/r6-scale-pool-targets.png
  - docs/designs/assets/r6-scale-length-ceiling-concept.png
  - docs/designs/assets/r6-scale-pool-race.png
  - docs/designs/assets/r6-scale-where-time-went.png
  - docs/assets/diagrams/pool-reuse.svg
  - docs/designs/assets/prompt-constraints-evidence.png
  - docs/designs/assets/prompt-constraints-mask-collapse.png
medium_url: null
status: Draft
synced_at_commit: 0c15757
---

# LLM and Statistical Synthetic Data with Dataflow — Part 2: the type system, and how free-text is actually resolved

*Self-hosted LLM generation on Apache Beam, Dataflow and BigQuery. This is Part 2
of the series behind the Apache Beam Summit 2025 session "Building Banking
Synthetic Data for a Lakehouse with Gemma".*

[Part 1](01-building-banking-synthetic-data-intro.md) ended on one log line: the
`generation_plan`, which names the strategy for every column. This part covers the
strategy that people ask about first and trust least: free text, the only route
that reaches the LLM on its own.

The short version: **a STRING column takes one of five exits, and only one of
them calls vLLM. That exit builds a bounded pool of novel values once per column,
stores it, and the run samples from it.** The main gate on that pool asks one
question: does this value exist in the real table? If it does, the engine drops it.

Why not ask the LLM for every cell? It is about four orders of magnitude slower than
statistical sampling ([Yang et al. 2025](https://arxiv.org/abs/2507.19334)). It also
flattens distributions toward uniform
([Sidorenko 2025](https://arxiv.org/abs/2505.02659)). So the LLM runs O(1) times per
column, as [FASTGEN](https://arxiv.org/abs/2507.15839) argues, and NumPy samples the
rows on CPU. The LLM does what statistics cannot: it invents plausible *prose* that is
not a copy.

Under a figure, **the run showed** marks a measurement from a named end-to-end run, usually
a defect. **The code now** says what exists because of it. **Concept** marks a figure that
teaches with invented data. This article describes `b1_rag`, unless it says otherwise.

## Where Part 1 stopped: one route per column

*Every column takes exactly one route. Free text is the only route that
reaches the LLM on its own, and a constraint in the DDL can send more columns there:*

![Constants, numbers, dates, categories, identifiers and keys come from NumPy; free text, or a column with route llm, comes from a pool that vLLM writes](../assets/diagrams/column-routes.svg)

The router is not a trained classifier. It is a **profiler** that reads the BigQuery type,
the reference sample and the column's description. It then applies a fixed order
(`profile_columns`):

1. **Constraint.** `route: "llm"` in the description sends a STRING column to the LLM
   past the checks below. Any other type refuses it with a warning.
2. **Constant.** One distinct value and no NULL: the value is copied.
3. **Numeric.** Sampled through an inverse CDF over the sorted sample
   ([Devroye 1986, ch. II](https://luc.devroye.org/rnbookindex.html)). With 20 or
   fewer distinct values it is a code list, so categorical.
4. **STRUCT and REPEATED.** Categorical over the JSON rendering.
5. **String-like types.** The string profiler, below.
6. **Temporal.** Sampled between observed instants. The sentinel years 0001 and
   9999 return at their observed frequency.
7. **Anything else** is categorical.

NULLs and empty strings leave the values before this step and return at their
observed shares. A column that is 91 % empty stays 91 % empty.

The string profiler has its own rules:

| Rule | Default | What it decides |
|---|---|---|
| free-text test | more than 50 distinct values, **or** unique ratio ≥ 0.9 and mean length ≥ 20 | a STRING is free text unless it is a code list |
| closed vocabulary | at most 1 % of the sampled rows hold a value seen once | a long but closed list is categorical |
| short code | mean length ≤ 4 | categorical: a short code holds no prose |
| head values | share ≥ 5 %, at least 10 rows, at most 8 values | dominant literals such as `N/A` return at their exact share |
| temporal-shaped string | parses as a date or time | goes to the temporal sampler |
| identifier shape | fixed length ≥ 8, no whitespace, each position a literal or a narrow class | comes from mask tables and per-position alphabets |
| free-text seeds | up to 64 distinct examples | what the LLM can see as "values like these" |

Two rows are privacy decisions. The worst thing that a synthetic identifier can do is
collide with a real one. So identifiers follow the *shape* of the observed values, and the
engine checks them against the column's source domain. And an LLM asked for "values like
`N/A`" writes variations of `N/A`, so the engine copies that literal instead.

The columns of a row also stay together. By default, `b1_rag` links the typed columns with one
Gaussian copula and computes the columns that derive from others
([ADR 0048](../adr/0048-row-coherent-sampling.md)). A pooled text value is still drawn
without looking at the rest of its row.

## The 10k reference sample: what it sees, and what it cannot

The profiler decides from a **reference sample**. One query reads it at every launch,
live from the source table ([ADR 0005](../adr/0005-live-select-reference-data.md)):

```sql
SELECT * FROM `source` AS ref
ORDER BY FARM_FINGERPRINT(TO_JSON_STRING(ref))
LIMIT 10000            -- --reference_rows_limit
```

A hash of the rows is the `reference_digest`, the key of the stored pools, chunks and
statistics. The same table contents give the same digest, and the next run is warm.

**The run showed** why the order matters. The first runs used a bare `LIMIT`, which returns
rows that are stored together. On 2026-07-15, 51 % of the sample came from
one load batch. Columns with 897 distinct values became categoricals with at
most nine. **The code now** orders by a fingerprint of the whole row. This spreads the
sample over the table and repeats it on every launch.

Not everything depends on the size of the sample:

| Consumer | Needs from the sample | Sensitivity to size |
|---|---|---|
| column profiles | marginals and shapes | **high** |
| validation and evaluation baseline | the baseline to compare with | **high**: its error is the noise floor |
| retrieval chunks and prompt seeds | a few representative examples | low |
| `reference_digest` | determinism | none |

The privacy and cardinality questions go to the table, not to the sample. The set of
values that a pool must avoid is the column's **full** source domain, up to 1M distinct
values. The size of a pool uses the count of that same domain. `--source_stats=exact` adds one
scan of the whole table for distinct counts, quantiles and top values.

*What a sample buys: at n = 10k, every column's CDF is known to
within ±1.36 points of mass at 95 % confidence. The same curve is the
noise floor of any gate that compares the output with the sample:*

![DKW sampling error vs n](../designs/assets/sampling-error-dkw.png)

**Concept.** The curve is the DKW inequality with Massart's constant, ε = √(ln 40 / 2n).
Half the error costs four times the rows. The size follows the *estimate* you need, not the
output volume. Column by column:

- **Marginals are fine.** Deciles and common shares are known to about a point of mass.
- **Rare categories go first.** At 10k rows, a 0.1 % category appears about ten times, and a
  0.01 % category may not appear. What the sample misses, the output misses.
- **Tails are fragile.** p99 rests on a hundred points, and p99.9 on ten.
- **Cardinality is cut at the sample size.** This is the one estimate that the sample gets
  *systematically* wrong.
- **Segments inherit all of it.** A 1 % segment has 100 rows.

<!-- vale SDFB.Hyperbole = NO -->
**Pros and cons, honestly.**
<!-- vale SDFB.Hyperbole = YES -->

| Property | Why it matters |
|---|---|
| ✅ cheap and fast | one query, cents, seconds; profiling is driver-side and costs the DAG nothing |
| ✅ deterministic | same contents → same digest → warm pools, warm chunks, comparable validation scores |
| ✅ bounded blast radius | reference rows live in the driver and the workers' setup; nothing per-row ever touches the table |
| ✅ enough for what it is asked | marginals, types, shapes, and eight seeds plateau long before 10k |
| ⚠️ blind to rarity and tails | anything below ~0.1% share or beyond p99.9 is a guess |
| ⚠️ blind to cardinality | never trust a sample distinct count — the code no longer does |
| ⚠️ live, so it drifts | two runs on a changing table see different rows; compare digests before comparing scores |
| ⚠️ PII is not masked in the sample | a DEV-only assumption today; the sample is real data in the driver's memory and, redacted, in the logs |

**What you can set, and what happens when you do.**

<!-- vale SDFB.SentenceLength = NO -->
| Knob | Default | Effect | The aftermath |
|---|---|---|---|
| `--reference_rows_limit` | 10,000 | more rows → smaller ε (4× rows per halving), better tails and rare categories | a new digest: every pool and chunk rebuilds, the run is cold; driver memory and profiling time grow linearly; cardinality is *still* truncated at n |
| `--source_stats` | `sample` | `exact` adds one aggregate scan: HLL++ distinct, deciles, top-k over the whole table; exact distinct sizes the pool target | one BigQuery scan of the source per run; a failed scan degrades loudly to the sample tier (`source_stats_exact_failed`), never kills the run |
| `--source_stats_table` / `--source_stats_json` | off | persist the stats rows / artifact | rows keyed by `(table, digest, tier, profiler version)`; existing rows are never rewritten |
| `--reference_table` | required | which table the sample is drawn from | the digest is the *only* provenance of "what rows did we see"; a filtered or different reference changes the population silently — the digest changes, the log does not explain why |
| stratified sampling | not a flag | a per-stratum `QUALIFY ROW_NUMBER() OVER (PARTITION BY … ORDER BY FARM_FINGERPRINT(…))` query | the design doc's remedy for rare segments; not wired into the launcher today |

<!-- vale SDFB.SentenceLength = YES -->
The rule of thumb that falls out of this: **do not raise the sample to
fix cardinality or privacy — those are answered against the table. Raise
it when a tail or a rare category matters, and expect a cold run.**

## Five exits before the LLM

*A STRING column takes one of five exits. The LLM exit is a bounded pool,
built once per column and reference digest, and never a call per row:*

![Four questions in order lead to a byte template, a pattern sampler, an identifier sampler or a shape mix; only what is left goes to the LLM pool](../assets/diagrams/freetext-exits.svg)

The **constraint router** decides at launch, from the parsed constraint, and the
`generation_plan` records it:

- **Tier P, pattern sampler.** The constraint has an anchored regex of literals, classes, bounded
  repeats, groups and alternation. A seeded walk writes the values on CPU, with no
  LLM and no limit from the pool cap.
- **Tier B, byte template.** The values are binary data stored as STRING. A literal
  prefix and a random tail of the same length replace them. This tier wins over Tier P.
- **Identifier shape.** The profiler's mask tables and positional alphabets.
- **Expandable shape mix.** Values that fit per-position templates come from
  relaxed shapes. A column with any constraint never takes this exit: the operator asked for the
  constrained route.
- **Tier L, the LLM pool.** Prose with meaning. The rest of the article is about it.

### The run that made the router necessary

The pool has a cap. A cap is fine for prose and fatal for keys.

*512 values cannot key 1M rows. A declared primary key drew from a constrained pool,
while its own pattern described a space of 10²⁴ values:*

![PK blocker](../designs/assets/constraint-router-pk-blocker.png)

**The run showed** a key column with a good regex in its description. The pool route
used it only as a *prompt hint* and built 512 values. The uniqueness gate then
sent 999,488 of 1,000,000 rows to the dead-letter queue as `pk.duplicate`. That took 37 minutes
and 1,586 GPU-seconds. **The code now** turns such a pattern into a sampler. A launch
preflight also refuses a run whose key capacity is below `num_rows`.

*Guided decoding rejects nothing, a prose constraint leaked twelve rejects, and the
binary "fallback" landed source values against a constraint that said "never copied":*

![Router outcomes](../designs/assets/constraint-router-outcomes.png)

**The run showed** two things. On the left, a pattern compiled into the decoder's grammar gave no
off-format value, and the same intent in prose leaked twelve. On the right, the old binary
fallback had served 58 distinct **real** values from a domain of 19,815. **The code now**
enforces a `pattern` in a sampler, or in vLLM's
[structured-output grammar](https://docs.vllm.ai/en/latest/features/structured_outputs.html).
That copying fallback no longer exists.

## Steering a column: `llm_prompt_constraint` and `route: "llm"`

You steer a column with one JSON object in its BigQuery description. It belongs on the
**landing** table, and the launcher reads it live:

| Key | Limits | What it drives |
|---|---|---|
| `pattern` | anchored regex, ≤ 200 characters | **the Tier P sampler if it can be sampled, guided decoding otherwise** |
| `families` | `{prefix: share}` | the weights of Tier P families, not the prompt |
| `examples` | ≤ 8 of ≤ 64 characters, in the observed length and charset | the prompt, and the values to reject |
| `values` | ≤ 64 literals | the allowed values in the prompt |
| `length` | integer or `[min, max]` | the length hint, in place of the measured one |
| `prefix`, `suffix`, `charset`, `format`, `units`, `locale`, `notes` | short text | the prompt |
| `route` | `"auto"` (default) or `"llm"` | STRING only: sends the column to the free-text route |

An unknown key gives a warning. An object that does not parse stops the launch. The rendered
text is cut at 500 characters and is constant per column, at the end of the
prompt. That lets vLLM
[reuse the prefix](https://docs.vllm.ai/en/stable/design/prefix_caching/) round after round.

The advice to remember: **write `pattern` first, then `families`, then `charset`, then
prose.** A sampler or a grammar enforces a pattern. Prose is a request. And check your examples,
because the model imitates them:

*One example of the wrong length spoiled every round. It had 28 characters
on a fixed-width column of 31, and the gate refused 386 of 393 parsed values:*

![Format gate](../designs/assets/r6-scale-format-gate.png)

**The run showed**, on the left, three rounds that produced nothing until the shape fallback
took over. On the right, a source column stopped at 35 characters, and the synthetic
values ran to 62. **The code now** reports an off-format example at launch
(`prompt_constraint_example_off_format`). Two full rounds with no in-format value end the
ladder early (`freetext_pool_format_collapse`). And candidates for a fixed-width column are cut at the
observed maximum (`freetext_pool_length_clamped`).

A small constraint that also changes the route of a typed column:

```json
{"llm_prompt_constraint": {
  "format": "short store name as printed on a till receipt",
  "charset": "upper-case letters, digits, spaces and asterisks",
  "length": [8, 22],
  "examples": ["CAFE ARBOL*MADRID", "TFL TRAVEL CH"],
  "route": "llm"
}}
```

## The ladder: what one column costs the LLM

*A cold column costs a few requests for lists of values, not a request per value. Every
candidate passes the same checks in order: clamp, format, collapse, novelty, stagnation. A pool
can be short, but it holds no source value that the filter knows:*

![The answer of each vLLM call goes through the checks; a pool that is not full asks again at the next sampling level, and a full pool is stored and feeds the rows](../assets/diagrams/pool-loop.svg)

The prompt is the shared instruction, eight example values, the constraint and the length
hint. It is byte-identical in every round of a column. vLLM computes its prefix once, so a
round costs decode time only.

| Constant | Default | Why |
|---|---|---|
| pool cap | 512 values | a budget of GPU time |
| target | the smallest of 512, `num_rows` and the distinct count | the count comes from the exact statistics, else the source domain, else the sample |
| values per list | 32, as one JSON array | a request returns many values |
| lists per round | sized from what the pool still misses, at the yield so far | few round trips |
| lists in flight | 24, shared by the ladders that run together | more would overfill the KV cache |
| escalation | temperature 0.7 → 1.0 → 1.3, with `top_p` 1.0 and `top_k` 0 above the first | a stalled ladder needs more surprise |
| budget | 1,024 values asked for a target of 512 | bounded, whatever the model does |
| stagnation | fewer than 4 novel values for 3 rounds, after every level ran | stop asking |
| format collapse | 2 full rounds with no in-format value | stop asking earlier |
| rejection set | the sample, the source domain (≤ 1M distinct) and the examples | what a candidate must not be |
| parallel ladders | at most 4 per process | columns are independent, and the GPU is not |

Sized rounds are newer than the runs in the figures, which asked for four lists every time
([ADR 0050](../adr/0050-llm-requests-sized-and-observable.md)). They were measured on a laptop
with a local model, not yet on a cloud GPU. The price is a little variety, because one
early round writes most of the pool at the lowest temperature.

### What the 512 cap buys, and what it costs

- **It bounds the GPU cost per column.** The router figure shows a full
  pool at about 80 to 230 T4-seconds. The pool is stored, so you pay
  once per reference digest.
- **It is a ceiling on variety, on purpose.** Rows draw from the pool *with
  replacement*. In a 10M-row table, each of 512 values repeats tens of thousands of
  times. The LLM supplies *meaning*, and other samplers supply cardinality.
- **It is fatal for keys,** so the preflight refuses them.
- **A higher cap is not the fix it looks like.** The yield of novel values falls round after round.
  When a column needs cardinality, give it a `pattern` or a shape.
- **It has nothing to do with privacy.** The novelty check runs at any cap.

A related defect was a pool with the wrong target:

*A pool took its target from the 10k sample (94 distinct values), while the
source filter in the same setup held 4,022:*

![Pool targets](../designs/assets/r6-scale-pool-targets.png)

**The run showed** four of five pools at the cap and one at 94. **The code now** fetches the source
filter first and uses its count. The same column targets min(4,022, 512) = 512.

*A field stored at a fixed width has no long values. It has values
that were cut. The ceiling rule separates that shape from a long tail:*

![Length ceiling concept](../designs/assets/r6-scale-length-ceiling-concept.png)

**Concept.** The three distributions are invented, and the rule is the code's. When p95
equals the maximum, well above p05, the field is fixed-width and the engine cuts the
candidates. A true long tail stays as it is.

### The failovers, all of them loud

Every early exit is a place where a silent "good enough" could land memorized
data. So each one has a name in the logs:

- **Shape fallback** (`freetext_pool_shape_fallback`): every value was a copy or
  off-format. Novel values come from the column's own shapes.
- **Shape top-up** (`freetext_pool_shape_topup`): the pool is short, and novel template
  values fill the gap. If it is still short, `freetext_pool_undersized` says so.
- **Transient failure** (`freetext_pool_ladder_retried`): vLLM was not ready, or the
  GPU had no room yet. The column is built again, once, after the others.
- **`strict_freetext`**, the default with a real model: if no value is usable after every
  level, the run fails with `FreeTextEmptyYieldError`.

*One lost race for GPU memory failed a bundle whose three other ladders had already
finished:*

![Pool race](../designs/assets/r6-scale-pool-race.png)

**The run showed** a thread that gave up after five 20-second waits. Its error came
up at the end of the bundle, and 706 seconds of pool work were lost. **The code now** treats
"not ready" and "no room yet" as transient, retries that column once, and waits up to
12 times. Any other error still fails the bundle.

## Calls into vLLM, at a high level

Part 3 covers serving. The ladder needs four things from it:

- **Structured output.** Each request carries a JSON schema, and a `pattern` that
  no sampler can serve becomes part of the grammar. An array cut short by the token limit is dropped with
  a warning.
- **No request seed for several lists.** A fixed seed would make them identical. The stored
  pool and the seeded draws make the run repeatable instead.
- **Prefix caching from the prompt itself.** Only `kcenter_rotate`, a strategy that
  changes the examples every round, gives it up.
- **A measured memory budget.** The client sizes the KV cache from the free GPU memory. A
  request that does not fit waits (`vllm_unfittable_wait`).

*vLLM was busy for 7.9 minutes of a 93-minute relational run with 10M rows per table. Four T4s
billed 272 GPU-minutes:*

![Where time went](../designs/assets/r6-scale-where-time-went.png)

**The run showed** that everything after the pools was CPU work: draws, validation,
deduplication and load. That is the design as intended. Part 3 explains how the CPU side became
faster.

## RAG interplay: yes — and only as prompt seeds

**Retrieval runs once per pool build, to choose the eight examples in the prompt. It
does not run per row, and it serves no other column kind.** Embeddings play no part in the
statistics of the typed columns.

*Retrieval seeds a prompt. `freetext_pools` lets the second run skip the GPU, and
`b2_library` uses neither store:*

![The first b1_rag run retrieves eight examples, builds the pools and stores them; the next run reads them and never starts vLLM; b2_library builds 32 values in each process](../assets/diagrams/pool-reuse.svg)

Two kinds of chunk exist:

- **`free_text_col`:** the distinct values of each free-text column, at most 1,024. They are the
  seeds: eight per column, by centroid or by spread.
- **`row_doc`:** up to 1,024 reference rows, serialized as text in the manner of
  [GReaT](https://arxiv.org/abs/2210.06280). They are the fallback when a column has no chunks of
  its own.

A small open-weight model embeds both
([`bge-small-en-v1.5`](https://huggingface.co/BAAI/bge-small-en-v1.5), 384 dimensions), and
an exact [FAISS](https://github.com/facebookresearch/faiss) index searches them. On a cold run, the
pool stage embeds the values itself. A separate stage writes them to `rag_chunks`, and a
later run with the same digest reads them back (`b1_chunks_reused`). Part 4 has the details.

The model can echo an example, which is the extraction risk that
[Carlini et al. 2021](https://arxiv.org/abs/2012.07805) describe. The engine counts the echoes and
drops them.

## The pool store in BigQuery: build once, read forever

One 68-minute job built 108 pools: 36 times the same three columns, for 19.1
GPU-hours of LLM service. So pools became a **stored artifact**
([ADR 0020](../adr/0020-freetext-pools-as-persisted-artifact.md)):

- **The key** of `synthetic_rag.freetext_pools` is the reference digest and the model with its
  generation settings, with one row per column. A new sample, model or setting builds new pools. A
  new run does not.
- **The order** is store, then process cache, then build. A store that fails or is empty
  falls through to the ladder.
- **The generate stage waits.** One pool stage builds every column and loads the
  result. No generate bundle starts before the rows are readable.
- **Stored pools must prove that they are clean.** A launch preflight compares each
  one with the source domain. Any overlap deletes the digest's pools and rebuilds them. The log
  shows counts, never values.

On a warm run, the workers log `freetext_pools_warm` and the free-text route never starts vLLM. So
"O(1) times per run" is really O(1) per *reference digest*.

## And `engine=b2_library`?

`b2_library` was built to wrap [`sdgx`](https://github.com/hitsz-ids/synthetic-data-generator),
whose model is CTGAN ([Xu et al. 2019](https://arxiv.org/abs/1907.00503)). The version that the
project pins cannot run in its environment. So a NumPy sampler does the work today,
one column at a time, and the logs say so (`b2_backend_fallback`).

For free text, it builds a small pool of 32 values per column in each process, with
the same ladder, source rejection and `strict_freetext`. It does not use the stored pools, the
retrieved seeds or the constraint router. A `pattern` on a `b2_library` column
still steers the LLM but does not become a sampler. Part 5 is its deep dive.

## The measured state of free-text, and the lessons ledger

*Three columns with 0 % shape recall failed for three different reasons, and seven
more sat at the 512-value ceiling:*

![Prompt-constraints evidence](../designs/assets/prompt-constraints-evidence.png)

**The run showed**, on the left, three causes. Per-position draws gave an identifier masks that never
existed. A second column lost its whitespace runs before the gate could see them. The
eight seeds of a sparse column did not show its format. On the right, seven columns sat at the cap,
against source cardinalities of 20k to 146k.

**The code now** draws a *whole observed mask* for an identifier and then fills it. For the other
two, a candidate must match an observed mask in which runs of digits and letters collapse and
whitespace stays literal. The right panel is the cap doing its job.

*Drawing a whole observed mask and then filling it keeps the mix of masks.
Drawing each position on its own destroys it:*

![Mask collapse concept](../designs/assets/prompt-constraints-mask-collapse.png)

**Concept.** The fix for a collapsed mask is a sampling rule, not a prompt.

Four more lessons have no figure:

| The run showed | The code now |
|---|---|
| 108 pool builds in a 68-minute job, 19.1 GPU-hours | stored pools, and a barrier before the generate stage |
| warm pools replayed values that an old defect had memorized | the overlap preflight, which deletes and rebuilds |
| 56 CPU embedders starved the copy of the model | the embedding is bounded to two processes per job, and the pool stage waits |
| `b2_library` spent 35 minutes retrying a pool that could not succeed | an empty yield is remembered per column |

## What to remember

1. **Five exits, one LLM route.** Codes, identifiers and patterns never need the model.
2. **The ladder is bounded on every axis,** and every exit has a name in the logs.
3. **The 512 cap is a GPU budget and a ceiling on variety.** Cardinality comes from patterns
   and shapes.
4. **Novelty is checked against the source domain,** not against the sample. The rate of copies in what
   landed is measured after the run.
5. **`pattern` beats prose,** and the engine judges your examples before it uses them.
6. **RAG seeds prompts.** It does not generate rows.
7. **No silent fallback lands data.**

## Where this goes next

[Part 3](03-common-runtime-cpu-gpu-vllm.md) is the common runtime: the CPU/GPU split, vLLM inside
the Beam worker, uniqueness, the DLQ and autoscaling. [Part 4](04-b1-rag-deep-dive.md) opens the
retrieval of `b1_rag`.

Is one of these gates in the wrong place? Say so in the comments. A route that expands a small LLM pool with
templates is one candidate for the backlog. Constraint routing in `b2_library` is another.

## References

**The statistical side**

- Xu, Skoularidou, Cuesta-Infante, Veeramachaneni — *Modeling Tabular
  Data using Conditional GAN* (CTGAN), NeurIPS 2019 —
  [arXiv 1907.00503](https://arxiv.org/abs/1907.00503). The model that
  `sdgx` implements.
- [`sdgx` — Synthetic Data Generator](https://github.com/hitsz-ids/synthetic-data-generator)
  (hitsz-ids, Apache-2.0), the library `b2_library` was built for; the
  [Synthetic Data Vault](https://sdv.dev/) is the family it belongs to.
- Devroye — *Non-Uniform Random Variate Generation*, Springer 1986
  ([full text](https://luc.devroye.org/rnbookindex.html)), ch. II for
  the inverse-CDF sampling the numeric route uses.
- Dvoretzky, Kiefer & Wolfowitz — *Asymptotic Minimax Character of the
  Sample Distribution Function*, Ann. Math. Statist. 1956 —
  [doi:10.1214/aoms/1177728174](https://doi.org/10.1214/aoms/1177728174);
  Massart — *The Tight Constant in the Dvoretzky-Kiefer-Wolfowitz
  Inequality*, Ann. Probab. 1990 —
  [doi:10.1214/aop/1176990746](https://doi.org/10.1214/aop/1176990746).
  The bound behind "10k rows ≈ ±1.36% of mass".
- Heule, Nunkesser & Hall — *HyperLogLog in Practice*, EDBT 2013 —
  [Google Research](https://research.google.com/pubs/archive/40671.pdf);
  [BigQuery approximate aggregate functions](https://cloud.google.com/bigquery/docs/reference/standard-sql/approximate_aggregate_functions)
  and [hash functions](https://cloud.google.com/bigquery/docs/reference/standard-sql/hash_functions)
  (`FARM_FINGERPRINT`). The exact-tier stats and the deterministic sample.

**The LLM side of tabular and free-text synthesis**

- Borisov et al. — *Language Models are
  Realistic Tabular Data Generators* (GReaT), ICLR 2023 —
  [arXiv 2210.06280](https://arxiv.org/abs/2210.06280). Row-as-text
  serialization; the per-row generation cost this pipeline avoids.
- Nguyen, Schafft, Hale et al. — *FASTGEN: Fast and Cost-Effective
  Synthetic Tabular Data Generation with LLMs*, 2025 —
  [arXiv 2507.15839](https://arxiv.org/abs/2507.15839). The
  "LLM infers, statistics sample" design that both engines follow.
- Yang, Zhang, Prenkaj et al. — *Doubling Your Data in Minutes: Ultra-fast
  Tabular Data Generation via LLM-Induced Dependency Graphs*, 2025 —
  [arXiv 2507.19334](https://arxiv.org/abs/2507.19334). The ~9,500×
  cost gap between per-cell LLM generation and statistical sampling.
- Sidorenko — *A Note on Statistically Accurate Tabular Data Generation
  Using Large Language Models*, 2025 —
  [arXiv 2505.02659](https://arxiv.org/abs/2505.02659). Why per-cell LLM
  sampling flattens distributions toward uniform.
- Carlini et al. — *Extracting Training Data from Large
  Language Models*, USENIX Security 2021 —
  [arXiv 2012.07805](https://arxiv.org/abs/2012.07805). Why an echoed
  example is a leak.
- Willard & Louf — *Efficient Guided Generation for Large Language
  Models*, 2023 — [arXiv 2307.09702](https://arxiv.org/abs/2307.09702).
  The finite-state guided decoding behind `pattern` → grammar.

**Mechanisms and components**

- vLLM — [automatic prefix caching: design](https://docs.vllm.ai/en/stable/design/prefix_caching/)
  and [feature page](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html);
  [structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html).
- FAISS — [facebookresearch/faiss](https://github.com/facebookresearch/faiss);
  Douze, Guzhva, Deng et al. — *The Faiss library*, 2024 —
  [arXiv 2401.08281](https://arxiv.org/abs/2401.08281).
- BGE embedder — [`BAAI/bge-small-en-v1.5`](https://huggingface.co/BAAI/bge-small-en-v1.5)
  model card; Xiao, Liu, Zhang, Muennighoff — *C-Pack: Packed Resources
  for General Chinese Embeddings*, 2023 —
  [arXiv 2309.07597](https://arxiv.org/abs/2309.07597).

---

*Provenance (dropped on Medium): sources and figures are in the front-matter. Claims about the
code were verified at commit `0c15757`. The measurements come from the runs named with them, and
every number in a generated figure is typed once, in the `MEASURED` block of its
`scripts/doc/` script. The constants are defaults at that commit. External links
retrieved 2026-09-08.*
