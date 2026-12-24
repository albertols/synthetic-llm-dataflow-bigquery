# ADR 0028 — Constraint router (program-first sampling) + relational contract in the generation plan

**Status:** ACCEPTED (2026-08-22), amended 2026-08-25. **Built only in part:** see the last column below.
**Amends:** [ADR 0026](0026-measurement-first-mask-integrity.md) D6 and [ADR 0027](0027-verified-wave4-operational-integrity.md) D6.
**Amended by:** [ADR 0029](0029-fk-model-scenarios-and-history-mappings.md) (D3), [ADR 0030](0030-single-job-relational-generation.md) and [ADR 0035](0035-pk-capacity-fk-bound-members.md) (D2).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0028-constraint-router-relational-plan.md)

## Context

The first run with a primary and a foreign key (2026-08-21, 1M rows) failed after 37 minutes and 1,586 GPU-seconds. It showed four problems:

1. **The key came from a pool.** A column with a constraint always used a pool, and a pool holds 512 values. So 999,488 rows were duplicates. The engine did not know that the column was a key.
2. **The declared foreign key was ignored without a message.** One launch flag was missing. The report could read "0 orphans", but nothing had counted them.
3. **A binary column broke its own constraint.** The constraint said never to copy a source value. The fallback of ADR 0027 D6 filled the column with source values only.
4. **No constraint in that run needed an LLM.** Two patterns, a 24-digit hexadecimal key and a UUID, define 10²⁴ to 10³⁶ values. The LLM took 80 to 227 seconds for 512 of them, and its "random" digits followed patterns and repeated.

![A pool of 512 values cannot key a million rows, although the pattern allows 3.63e24. All GPU seconds were spent before generation started](../designs/assets/constraint-router-pk-blocker.png)

*The run of 2026-08-21. `PK_COL` is the declared primary key.*

## Decision

**D1 — The cheapest generator that satisfies a constraint makes the values.** The parsed fields of the constraint decide, before a value is drawn.

| Tier | When | Generator | Built |
| :-- | :-- | :-- | :-- |
| P | `pattern` is supported | Seeded sampler that walks the regex | Yes, `b1_rag` |
| B | Binary values of known length | Fixed prefix and random bytes | Yes, `b1_rag` |
| S | A format in prose | Small LLM pool, then shapes | No: deferred until a run shows that it helps |
| L | Meaning in prose | LLM pool | Yes |

![A free-text column leaves at the first test it passes: byte template, pattern sampler, identifier sampler, shape mix, and only then the LLM pool](../assets/diagrams/freetext-exits.svg)

*The order of the tests in `b1_rag`. Only the last exit calls the model.*

| | Decision | State today |
| :-- | :-- | :-- |
| **D2** | The launch stops when the primary key cannot give `num_rows` unique values (preflight P4). | Built |
| **D3** | A declared foreign key is used or refused, never ignored. | Built, in another form: ADR 0029 derives the parent table, and an empty parent stops the job |
| **D4** | A column with a constraint never receives source values. If no byte template exists, preflight stops. | Tier B is built. The preflight stop is not: the column falls back to its shapes, which reject source values. |
| **D5** | Write constraints for machines first: `pattern`, then `families` (shares per prefix), then `charset`, then prose. Each clause has a hash, `clause_sha12`. | Built. The cache per clause is not. |
| **D6** | Feed vLLM well: constant text first in the prompt, columns in parallel, sampling values set per request. A job without LLM work runs on CPU workers. | Parallel columns and per-request values are built. The column name still comes early in the prompt, and the launcher does not choose CPU workers. |

- **D2 narrows ADR 0026.** A constraint still owns the format. With Tier P or B the sampler applies it, so the column no longer needs a pool.
- **D3, first form:** a declared foreign key without `--fk_parent_landing` stopped the launch, and `skip` was the way out. ADR 0029 removed both on the same day.
- **D5:** `families` replaces percentages in prose, which only an LLM could read. Use the hash to compare a clause between runs, because column numbers can move.
- **D6:** the [prefix cache](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html) hit 73% to 89%, but only inside one column. Values per request are needed because the model's own `generation_config.json` replaced the defaults without a message. The format stays with [structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html) ([XGrammar](https://arxiv.org/abs/2411.15100)). In that run, the two patterns had no refused value, and the prose constraint had 12.

UUID columns follow [RFC 9562](https://www.rfc-editor.org/rfc/rfc9562). The code is `sdfb_core/engines/constraint_sampler.py`. Earlier work on the same idea: [exrex](https://github.com/asciimoo/exrex) and [Hypothesis `from_regex`](https://hypothesis.readthedocs.io/en/latest/data.html#hypothesis.strategies.from_regex).

## Amendment (2026-08-25)

A UUID column with a `pattern` was also the table's identity column, and identity synthesis overwrote its values.

- **A column made by Tier P or B keeps its values.** Identity synthesis skips it and logs `identity_constraint_owned`.
- **Identity still means unique.** The sampler rejects repeated values for identity columns, as it does for primary keys. It also rejects source values, which is why identity synthesis exists.

## Consequences

- A primary key with too few values stops the launcher, not a GPU run.
- A pattern column has an almost unlimited number of values and uses no GPU. GPU demand follows the columns that carry meaning.
- `b2_library` has no router. It builds its pools per batch, so the router needs another place there. Its constrained columns still use pools.

## Alternatives

- **Change digits of 512 pool values:** stays close to the pool and cannot follow family shares. It still pays the GPU for values that a grammar defines.
- **Remove the constraint from the key:** loses the format, and the DDL no longer documents it.
- **Ask the LLM for keys and retry duplicates:** LLM values follow patterns, and the pressure grows with the rows. A seeded sampler pays the same for each value.
- **Keep the foreign-key flag optional and silent:** each launch that forgets it repeats the false "0 orphans".

## Related

- Guide: [`DDL_CONTRACT_GUIDE.md`](../DDL_CONTRACT_GUIDE.md). Evidence: [figure](../designs/assets/constraint-router-outcomes.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-22-constraint-router-scale.md), with the acceptance list in section 6.
