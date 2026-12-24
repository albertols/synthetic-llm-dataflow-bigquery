# ADR 0026 — Measurement first, then mask integrity (wave 4: crosscheck sampling, mask tail bucket, numeric source scrub)

**Status:** ACCEPTED (2026-08-20). **Amends:** [ADR 0025](0025-marginal-fidelity-by-construction.md).
**Amended by:** [ADR 0027](0027-verified-wave4-operational-integrity.md) (order of the scrub, metric) and [ADR 0028](0028-constraint-router-relational-plan.md) (constrained columns).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0026-measurement-first-mask-integrity.md)

## Context

Two 1M-row runs showed bad shapes in many columns. Part of that was the measurement: the check read the first rows in storage order, not a sample. Four defects were real, one of them critical. In one integer column, 52 % of the values were real, rare source values.

## Decision

A *mask* is the shape of a value: `A9` is one letter and one digit.

| | Decision |
| :-- | :-- |
| **D1** | **Fix the measurement first.** `freetext_crosscheck.py` samples by row fingerprint. It adds `shape_mass_tv`, the [total variation](https://doi.org/10.1111/j.1751-5823.2002.tb00178.x) distance between shapes. |
| **D2** | **Rare masks share a tail bucket.** The mask table is capped. Its dropped mass, plus one unit per mask seen once ([Good 1953](https://doi.org/10.1093/biomet/40.3-4.237)), goes to a tail that builds masks position by position. |
| **D3** | **The source domain never sets a weight.** It is used to reject real values and to know which characters are possible. Weights come from the sample rows. |
| **D4** | **A retry keeps the mask.** After a collision only the characters are drawn again, up to 8 times. A full mask accepts the collision. A position never gets a kind of character it did not show. |
| **D5** | **Integers that equal a rare source value are replaced.** This applies to integer columns with more than 100 distinct sample values. Frequent values stay exact. ADR 0027 D3 and D4 changed the method. |
| **D6** | **No pool for a column that never draws from it.** A column whose values come from its shapes skips the LLM (`freetext_pool_skipped_expandable`). A column with a constraint keeps its pool. |
| **D7** | **`freetext.copy_fraction` leaves out numbers.** Their collisions depend on the size of the range. `memorization_flags` still reports them. |

## When a column draws from its shapes

`free_text.freetext_expansion` decides, and D6 follows the same test:

| Value | Code-like columns | Other text |
| :-- | :-- | :-- |
| `off` | Pool | Pool |
| `identifiers` (default) | Observed shapes with new characters | Pool |
| `all` | Same as `identifiers` | Observed shapes. **Prose repeats source texts**, because a unique shape is the text itself |

A column is code-like when its shapes have at least two varying positions and no varying position holds a space. No value adds an LLM call. [Details of each value](../designs/2026-08-05-freetext-expansion-modes.md).

## Consequences

- For identifiers with almost unique masks, shape recall means nothing. ADR 0027 D5 gives the metric to read.
- D2 and D4 are shared code. `b2_library` uses D2, but in a column that fills shapes it tries 3 times, and each try can pick another mask. D5 and D6 exist only in `b1_rag`.
- Not done: stored pools are not checked again for format, and stores are not separated by source table.

## Alternatives

- **A larger mask cap:** memory grows with the source, and the error moves.
- **Send identifiers to the LLM:** pays for values that the shapes give for free.
- **Replace every integer collision:** it would destroy the frequent values.

## Related

- Evidence: [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-measurement-and-mask-integrity-wave4.md).
