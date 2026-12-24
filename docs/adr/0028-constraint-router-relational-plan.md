# ADR 0028 — Constraint router (program-first sampling) + relational contract in the generation plan

**Status:** ACCEPTED (2026-08-22), amended 2026-08-25. **Built only in part:** see the last column below.
**Amends:** [ADR 0026](0026-measurement-first-mask-integrity.md) D6 and [ADR 0027](0027-verified-wave4-operational-integrity.md) D6.
**Amended by:** [ADR 0029](0029-fk-model-scenarios-and-history-mappings.md) (D3), [ADR 0030](0030-single-job-relational-generation.md) and [ADR 0035](0035-pk-capacity-fk-bound-members.md) (D2).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0028-constraint-router-relational-plan.md)

## Context

A run of 1M rows failed after 37 minutes. Its primary key came from an LLM pool of 512 values, so 999,488 rows were duplicates. The declared foreign key was ignored without a message. A binary column held only copies of source values. No constraint in that run needed an LLM.

## Decision

**D1 — The cheapest generator that satisfies a constraint makes the values.**

| Tier | When | Generator | Built |
| :-- | :-- | :-- | :-- |
| P | `pattern` is supported | Seeded sampler that walks the regex | Yes, `b1_rag` |
| B | Binary values of known length | Fixed prefix and random bytes | Yes, `b1_rag` |
| S | A format in prose | Small LLM pool, then shapes | No |
| L | Meaning in prose | LLM pool | Yes |

| | Decision | State today |
| :-- | :-- | :-- |
| **D2** | The launch stops when the primary key cannot give `num_rows` unique values (preflight P4). | Built |
| **D3** | A declared foreign key is used or refused, never ignored. | Built, in another form: ADR 0029 derives the parent table, and an empty parent stops the job |
| **D4** | A column with a constraint never receives source values. If no byte template exists, preflight stops. | Tier B is built. The preflight stop is not: the column falls back to its shapes, which reject source values. |
| **D5** | Write constraints for machines first: `pattern`, then `families` (shares per prefix), then `charset`, then prose. Each clause has a hash, `clause_sha12`. | Built. The cache per clause is not. |
| **D6** | Feed vLLM well: constant text first in the prompt, columns in parallel, sampling values set per request. A job without LLM work runs on CPU workers. | Parallel columns and per-request values are built. The column name still comes early in the prompt, and the launcher does not choose CPU workers. |

UUID columns follow [RFC 9562](https://www.rfc-editor.org/rfc/rfc9562). The code is `sdfb_core/engines/constraint_sampler.py`.

## Amendment (2026-08-25)

A UUID column with a `pattern` was also the table's identity column, and identity synthesis overwrote its values.

- **A column made by Tier P or B keeps its values.** Identity synthesis skips it and logs `identity_constraint_owned`.
- **Identity still means unique.** The sampler rejects repeated values for identity columns, as it does for primary keys. It also rejects source values.

## Consequences

- A primary key with too few values stops the launcher, not a GPU run.
- A pattern column has an almost unlimited number of values and uses no GPU.
- `b2_library` has no router. Its constrained columns still use pools.

## Alternatives

- **Change digits of 512 pool values:** stays close to the pool and cannot follow family shares.
- **Remove the constraint from the key:** loses the format.
- **Ask the LLM for keys and retry duplicates:** LLM values follow patterns, and the pressure grows with the rows.

## Related

- Guide: [`DDL_CONTRACT_GUIDE.md`](../DDL_CONTRACT_GUIDE.md). Evidence: [figure](../designs/assets/constraint-router-outcomes.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-22-constraint-router-scale.md).
