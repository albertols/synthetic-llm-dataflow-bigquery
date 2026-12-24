# ADR 0025 — Marginal fidelity by construction (B.1 inverse-CDF, empirical categoricals, positional alphabets, row-mass shape weighting)

**Status:** ACCEPTED (2026-08-20).
**Amended by:** [ADR 0026](0026-measurement-first-mask-integrity.md) (the source domain is never a weight). **Extended by:** [ADR 0048](0048-row-coherent-sampling.md), which couples columns and keeps each marginal.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0025-marginal-fidelity-by-construction.md)

## Context

`b1_rag` mixed observed values with even random ones, in the ratio of `similarity` (0.5 by default). Two runs of 1M rows (2026-08-11, tables of 67 and 45 columns) showed five defects of the samplers:

| Values | Defect | Measured |
| :-- | :-- | :-- |
| Numbers | the mix averages an observed value with a random one | decile KS of 0.40 to 0.90 on 22 columns |
| Categories | the mix pulls each skewed column toward flat | a column with almost one value landed nearly flat over 37 |
| Identifiers | characters came from the whole column, so a fixed prefix or UUID digit was lost | shape recall 0.38, shape precision 0.10 |
| Shapes | weights counted distinct values, not rows, and frequent values were counted twice | a shape with 32% of the rows was reported at 92% |
| Evidence | only the sample was read, at most 10,000 rows | the source had 52,000 distinct values |

*[ADR 0026](0026-measurement-first-mask-integrity.md) found later that the shape numbers came in part from a bad measurement.*

![All source values lie in a narrow band. The old mix kept 4% of the draws in the band, and inverse transform sampling keeps 100%](../designs/assets/marginal-wave3-invcdf-band.png)

*A concept case, not a run. The mix fails by its form, at any `similarity`.*

[ADR 0022](0022-stats-driven-generation.md) had planned inverse sampling for `b2_library` only, and kept the mix here until a later comparison run.

## Decision

1. **Numbers:** inverse transform sampling ([Devroye 1986](http://luc.devroye.org/rnbookindex.html)) over the full sorted sample. A draw falls between two observed values, so it stays in range.
2. **Categories:** the observed frequencies, exactly.
3. **`similarity` is not a fidelity setting.** It changes only how close the retrieved examples are and the LLM temperature. To reproduce the source marginal is the contract of the engine, not a preference.
4. **Identifiers:** each position draws from the characters seen at that position, among values of the same length. A position with one character stays fixed, which keeps prefixes and UUID version digits.
5. **Shapes are weighted by rows, not by distinct values.** Frequent values are drawn separately, at their exact share. The engine keeps 32 shapes, not 8. A shape without a variable position can only repeat its source value, so it does not count as coverage.
6. **Identifier columns read the full source domain** ([ADR 0023](0023-source-domain-pool-rejection.md)), so that new values are not real ones.
7. **A gate for numbers:** `numeric.decile_ks` warns at 0.2 and fails at 0.4, after the run. Before, no rule scored this gap. `freetext.copy_fraction` leaves out dates and frequent values.

## Consequences

- A failure in one of these areas is a code defect. Do not try to fix it with a prompt constraint.
- The same seed gives other values than before this ADR.
- On dense integer ranges, a rounded draw can equal a real value. This ADR left that as a risk to watch. The next run confirmed it, and ADR 0026 D5 handles it.
- **Dates:** ADR 0048 D4 replaced the interim mix that this ADR left in place. It stayed at first because the age limit owned that distribution, and exact dates would have failed the copy check. The age limit stays: `generation.temporal_max_age_years_b1` (10 years), with its own key for `b2_library`.
- Each worker reads the source domain once per identifier column.
- `b2_library` still weights shapes by distinct values. Its coverage test divides by distinct values too, so both must change together.

## Alternatives

- **Keep the mix until the comparison with `b2_library`:** its error comes from its form, not from its settings. The run would compare a broken engine with a correct one.
- **A mixture: an even draw with probability `1 − similarity`.** At the default, half of the mass stays flat. The KS is then about 0.45 on banded columns, which fails the gate.
- **11 quantile points, as in `b2_library`:** the full sample is already in memory and is more exact. With 11 points, up to 10% of the mass can spread between an outlier and the band. `b2_library` keeps them because its profile holds no rows.
- **A special type for UUIDs:** decision 4 covers it without new code.
- **Characters per position and per mask, not per length:** small groups come close to a copy, and the length already fixes each constant character.
- **A constraint `prefix` that steers the shapes:** the engine now finds the prefix by itself, so no case needed it.

## Related

- Evidence: [figure](../designs/assets/marginal-wave3-evidence.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-marginal-fidelity-wave3.md).
