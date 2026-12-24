# ADR 0005 — Live BQ SELECT for reference rows, not cached parquet

**Status:** ACCEPTED (2026-05-18). Sample size rules added from the 2026-07-24 design.

## Context

Both engines need real rows: `b1_rag` retrieves from them and `b2_library` fits on them. The rows can come from a live `SELECT` at each launch or from a parquet snapshot. A snapshot repeats exactly, but it needs a refresh job and a freshness rule.

## Decision

Each launch runs a **live `SELECT`**. The launcher takes `sampling.reference_rows_limit` rows (default 10,000), ordered by `FARM_FINGERPRINT` of the whole row. The same table contents give the same sample. A SHA-256 of the rows, `reference_digest`, goes to `validation_runs`.

## How many rows

**The sample size depends on what is estimated, never on the number of output rows.** The derivations and figures are in the [sampling design](../designs/2026-07-24-reference-sample-scaling.md).

| Question | Rule | At 10,000 rows |
| :-- | :-- | :-- |
| Error of a distribution (Dvoretzky–Kiefer–Wolfowitz) | n ≥ ln(40) / (2ε²) at 95 % | ε = 1.36 points |
| A category with share p appears | n ≈ 3/p | |
| Its share is known to about 10 % | n ≈ 100/p | |
| Rows behind a quantile q | n(1 − q) | |
| Unique identifiers for N output rows | keyspace K > N²/2 | not a sample question |

- Do not set a fidelity threshold below twice the noise floor of the sample.
- The launcher holds the rows in memory. The design puts the practical ceiling at about 50,000 to 100,000 rows.
- Do not use `TABLESAMPLE SYSTEM`: it samples storage blocks, not rows.

## Consequences

- There is no cache, refresh job or snapshot to manage.
- The sample limits which source rows a run can expose, and the digest makes the set auditable.
- When the source changes, the sample changes. Compare `reference_digest` before you compare two runs.
- Tests use a fixed fixture, never the live source.
- A snapshot flag, a stratified sample and a sample registry were proposed and not built.

## Related

- Code: `sdfb_beam/io/bq_sources.py` (`load_reference_rows`) and `sdfb_beam/io/digest.py` (`compute_reference_digest`).
- [ADR 0022](0022-stats-driven-generation.md): full-table statistics, for what a sample cannot give.
