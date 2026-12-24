# ADR 0025 — Marginal fidelity by construction (B.1 inverse-CDF, empirical categoricals, positional alphabets, row-mass shape weighting)

**Status:** ACCEPTED (2026-08-20).
**Amended by:** [ADR 0026](0026-measurement-first-mask-integrity.md) (the source domain is never a weight). **Extended by:** [ADR 0048](0048-row-coherent-sampling.md), which couples columns and keeps each marginal.
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0025-marginal-fidelity-by-construction.md)

## Context

`b1_rag` mixed observed values with even random ones. Two runs of 1M rows showed that this cannot work for skewed or banded columns. A decile KS of 0.40 to 0.90 was measured on 22 numeric columns. Skewed categories came out almost flat.

![A skewed column and its inverse CDF](../designs/assets/stats-inverse-cdf.png)

## Decision

1. **Numbers:** inverse transform sampling ([Devroye 1986](http://luc.devroye.org/rnbookindex.html)) over the full sorted sample. A draw falls between two observed values, so it stays in range.
2. **Categories:** the observed frequencies, exactly.
3. **`similarity` is not a fidelity setting.** It changes only how close the retrieved examples are and the LLM temperature.
4. **Identifiers:** each position draws from the characters seen at that position. A position with one character stays fixed, which keeps prefixes and UUID version digits.
5. **Shapes are weighted by rows, not by distinct values.** Frequent values are drawn separately, at their exact share.
6. **Identifier columns read the full source domain** ([ADR 0023](0023-source-domain-pool-rejection.md)), so that new values are not real ones.
7. **A gate for numbers:** `numeric.decile_ks` warns at 0.2 and fails at 0.4, after the run. `freetext.copy_fraction` leaves out dates and frequent values.

## Consequences

- A failure in one of these areas is a code defect. Do not try to fix it with a prompt constraint.
- On dense integer ranges, a rounded draw can equal a real value. ADR 0026 D5 handles this.
- **Dates:** ADR 0048 D4 replaced the interim mix that this ADR left in place. The age limit stays: `generation.temporal_max_age_years_b1` (10 years), with its own key for `b2_library`.
- Each worker reads the source domain once per identifier column.
- `b2_library` still weights shapes by distinct values.

## Alternatives

- **Keep the mix:** its error comes from its form, not from its settings.
- **11 quantile points, as in `b2_library`:** the full sample is already in memory and is more exact.
- **A special type for UUIDs:** decision 4 covers it without new code.

## Related

- Evidence: [figure](../designs/assets/marginal-wave3-evidence.png) and [design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-20-marginal-fidelity-wave3.md).
