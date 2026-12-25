# ADR 0026 — Measurement first, then mask integrity (wave 4: crosscheck sampling, mask tail bucket, numeric source scrub)

**Status:** ACCEPTED (2026-08-20). **Amends:** [ADR 0025](0025-marginal-fidelity-by-construction.md).
**Amended by:** [ADR 0027](0027-verified-wave4-operational-integrity.md) (order of the scrub, metric) and [ADR 0028](0028-constraint-router-relational-plan.md) (constrained columns).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0026-measurement-first-mask-integrity.md)

## Context

Two 1M-row runs (2026-08-20) confirmed the numbers and categories of ADR 0025: all 112 columns passed `decile_ks`. Many columns still showed bad shapes.

**Part of that was the measurement.** The check read the first rows in storage order, not a sample. Each column that seemed inverted was within 2 points of the exact share of the full table. One finding was withdrawn: a value did not leak from another column, it is a frequent value of its own.

**Four defects were real:**

- **Copies in an integer column (critical).** The column has 34,622 distinct values in a dense range, and 52% of the values were real, rare source values. ADR 0025 had left this risk open until a run measured it.
- **Lost masks.** The mask table keeps 1,024 masks. The rest was dropped, and the kept ones grew to fill the gap, up to 2.4 times their share. An identifier column with almost unique masks reached a shape recall of 0.005.
- **A wrong weight, new in ADR 0025.** The distinct values of the source were added to the sample rows and outvoted them. The main mask fell from 89.8% to 8.2% of the draws.
- **Retries that change the mask.** After a collision, the engine drew a new mask too. Mass left the small mask families: one fell from a share of 0.890 to 0.838 of the rows. Also, a position with only letters A to F counted as hexadecimal. It received a digit in 62.5% of the draws.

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

The reasons that the table does not show:

- **D1:** recall and precision only ask if a shape is present. Both read 1.0 when the shares are fully inverted, so a distance between shares was missing.
- **D2:** masks with equal counts are now ordered by a hash. The alphabetic order kept the masks that start with digits. A column with a few fixed masks gets no tail.
- **D4:** when 8 tries all collide, almost every value of that mask is real. One value then says little about one row ([k-anonymity](https://doi.org/10.1142/S0218488502001648)), and the share of the mask counts more than a new value.
- **D5:** the first version drew again, at most twice, and then moved the value by at most 8.
- **D6:** pools took 53% of the wall time of one table, partly for columns that never read them. Constrained columns had the opposite defect: they drew from shapes, and nothing applied their constraint.

![A capped table keeps 1,024 of 19,999 distinct masks, and the tail bucket restores 19,626. Ordering ties by text raised the share of digits from 56.2% to 63.1%](../designs/assets/wave4-mask-entropy.png)

*D2 on 20,000 seeded UUIDs, not a run.*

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
- D5 moves some integers by a few units. That is the price of the privacy fix.
- D2 and D4 are shared code. `b2_library` uses D2, but in a column that fills shapes it tries 3 times, and each try can pick another mask. D5 and D6 exist only in `b1_rag`.
- Not done: stored pools are not checked again for format, and stores are not separated by source table. Two tables with the same reference digest could read each other's rows, which needs an empty sample. No run showed either case.

## Alternatives

- **A larger mask cap:** memory grows with the source, and the error moves. One column has 210,000 masks, so no cap fits.
- **Send identifiers to the LLM (`route: "llm"`):** guided decoding gives correct values, but pays for values that the shapes give for free. It stays possible per column.
- **Replace every integer collision:** it would destroy the frequent values, and with them the shares that ADR 0025 guarantees.
- **D6 without the exception for constraints:** a `format` clause would have no effect.

## Related

- Evidence: [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-measurement-and-mask-integrity-wave4.md).
