# ADR 0046 — A tuple that drives a grandchild gets one value per row of the table that owns it

**Status:** ACCEPTED (2026-11-13), proven on a laptop with both engines. A Dataflow run at 10M rows has not confirmed it yet.
**Extends:** [ADR 0036](0036-parent-driven-fanout-generation.md) (inherited columns) · [ADR 0037](0037-multi-parent-children.md) (the driving rule).
**Keeps:** [ADR 0032](0032-relationships-as-config.md) (no new YAML key) · [ADR 0023](0023-source-domain-pool-rejection.md) (no source value is copied).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0046-driving-key-candidate-keys.md) at v0.14.0

## Context

A table can drive its child with columns that are not its primary key (PK). Take three tables: A is the root, B copies three columns from A, and C is driven by those three columns. In the source, the three columns identify each row of A. The engines draw each column alone, so two rows of A can get the same tuple. C then loses parent keys.

| Table A | Rows | Distinct PK | Distinct tuples |
| :-- | --: | --: | --: |
| Source | 163,394 | 53,925 | 53,925 |
| Generated, b2 | 10,000,000 | 10,000,000 | 7,296,165 (27% collide) |

*Two launches on the same model, one per engine. With b1, only 2,398,718 parent keys reached the grandchild.*

## Decision

**D1. The model implies the key. Nobody declares it.** The columns of a driving edge are traced up to the table that generates them: the owner. When they do not contain the owner's PK, they are a candidate key. Code: `RelationshipRegistry.implied_candidate_keys`.

**D2. The source decides if the tuple is unique per PK.** One query counts the distinct PKs, tuples and pairs of both. The launch adopts the key when the three counts agree within ±0.1% of the PK count.

| `candidate_key_rejected reason=` | Meaning |
| :-- | :-- |
| `not_one_to_one` | the source shares the tuple between keys |
| `owner_is_driven` | the owner has a parent, so its rows have no fixed number |
| `no_integral_discriminator` | no whole-number column without NULL |
| `capacity` | too few free values, see D5 |

A rejection never stops the launch: the columns generate one by one, as before. When the query fails, the sample decides, and `candidate_key_measure_fallback` says so.

**D3. One column of the tuple comes from the row number.** This column is the discriminator: the whole-number column with the most distinct values in the sample. The other columns keep the draw of the engine. Each request of a root table carries `row_offset`, so each row has its own number across all workers. No barrier is needed. Code: [`candidate_keys.py::CandidateKeyEncoder`](../../packages/sdfb-core/src/sdfb_core/engines/candidate_keys.py).

**D4. The row number becomes a value in two steps, and both keep values distinct.**

1. A keyed permutation shuffles the row numbers. It uses the mixing steps of [SplitMix64](https://doi.org/10.1145/2660193.2660195), with [cycle walking](https://doi.org/10.1007/3-540-45760-7_9) to stay in range. It is not encryption.
2. The observed values cut the range into bands. Each band gets rows in proportion to its weight in the sample. The step uses only free whole numbers: never an observed value, and never a value of the known source domain.

Example with observed values 10, 14 and 30, and six rows:

| Band | Free numbers | Rows | Values |
| :-- | :-- | --: | :-- |
| 10 to 14 | 11 to 13 | 3 | 11, 12, 13 |
| 14 to 30 | 15 to 29 | 3 | 15, 20, 25 |

**D5. When the bands are full, the range widens to the same number of digits.** With 30 rows, the example widens to 10–99. If that is still too small, the key is rejected with `reason=capacity`. The result is then a loss of fidelity, not a failed run.

**D6. The logs show if it worked.**

- `candidate_key_adopted` or `candidate_key_rejected`: one per key, on the launcher.
- `candidate_key_bound` or `candidate_key_unbound`: once per engine, on the workers.
- `fk_parent_key_collapse`: for each driving edge, the parent keys expected and offered. It is a WARNING below 0.99. The expected number can be a [sketch](https://doi.org/10.1007/3-540-45726-7_1), exact up to 65,536 values.

## Consequences

- Both engines write the same discriminator, so they give the grandchild the same number of parents.
- The discriminator becomes unique in each row. It loses the repeats that it had in the source.
- When a dense band is full, its extra rows move to the next bands, and no milestone reports it.
- **Cost:** one query per key and launch, without a cache, and about 11 µs per row on a laptop.
- A table without an adopted key generates the same rows as before.

## Alternatives

- **A `unique:` key in the model:** it repeats what the driving edge says. It is the place for a tuple that drives nothing.
- **Redraw a tuple that repeats:** each worker knows only its own tuples.
- **A global barrier on the tuple:** the root lands fewer rows, after one more shuffle.
- **Spread the row number over all columns:** more capacity, but it replaces more draws. It is the next step if launches report `reason=capacity`.
- **Format-preserving encryption:** secrecy is not needed here, and it costs more per row.
