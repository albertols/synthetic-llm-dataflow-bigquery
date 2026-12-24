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

The three columns are a constant, a code and a number. In the source the code has 571 distinct values, and the number has 35,818. In b2's output they had 8,824 and 3,511,709.

**The collision rate decided the size of C.** C gets its rows from the distinct tuples that B offers. b1 filters its numbers onto a smaller set of values, so more of its tuples collide. C landed 90M rows with b1 and 264M with b2. Nothing in the data asked for that difference.

The model had no way to say that the tuple is a key of A, because A has one `pk:`. But it already says something close: a driving edge claims that its columns identify the rows it fans out from. Whether they do so one to one is a fact of the data, and a launch can measure it.

*The same launches planned 713M rows for C. That was a separate sizing error, and [ADR 0038](0038-measured-conflicts-adjust-the-model.md) fixed it.*

## Decision

**D1. The model implies the key. Nobody declares it.** The columns of a driving edge are traced up to the table that generates them: the owner. When they do not contain the owner's PK, they are a candidate key. Code: `RelationshipRegistry.implied_candidate_keys`.

**D2. The source decides if the tuple is unique per PK.** One query counts the distinct PKs, tuples and pairs of both. The launch adopts the key when the three counts agree within ±0.1% of the PK count.

- **Why a tolerance:** a few dirty source rows must not cost the table its key. The generator makes the tuple exactly one to one anyway. A tuple that many keys share is far outside: the code alone has 571 values for 53,925 keys.
- **NULL counts as a value,** as in the PK check of ADR 0038.

| `candidate_key_rejected reason=` | Meaning |
| :-- | :-- |
| `not_one_to_one` | the source shares the tuple between keys |
| `owner_is_driven` | the owner has a parent, so its rows have no fixed number |
| `no_integral_discriminator` | no whole-number column without NULL |
| `capacity` | too few free values, see D5 |

A rejection never stops the launch: the columns generate one by one, as before. When the query fails, the sample decides, and `candidate_key_measure_fallback` says so. The sample is the weaker witness. It sees a shared tuple only when it holds both of its keys.

**D3. One column of the tuple comes from the row number.** This column is the discriminator: the whole-number column with the widest range in the sample. The other columns keep the draw of the engine, so the constant stays constant and the codes keep their shares. Each request of a root table carries `row_offset`, so each row has its own number across all workers. No barrier is needed. Code: [`candidate_keys.py::CandidateKeyEncoder`](../../packages/sdfb-core/src/sdfb_core/engines/candidate_keys.py).

- **Why the row number and not the PK value:** a PK value is not dense. On a table with `identity` columns the engine never sees it, because the job writes it after the engine.
- **Dropped rows do no harm.** A row that validation or the PK barrier drops takes its tuple with it. The landed rows therefore have as many distinct tuples as PKs.

**D4. The row number becomes a value in two steps, and both keep values distinct.**

1. A keyed permutation shuffles the row numbers. It uses the mixing steps of [SplitMix64](https://doi.org/10.1145/2660193.2660195), with [cycle walking](https://doi.org/10.1007/3-540-45760-7_9) to stay in range. The first batch therefore does not get the smallest values. It is not encryption.
2. The observed values cut the range into bands. Each band gets rows in proportion to its weight in the sample. The step uses only free whole numbers: never an observed value, and never a value of the known source domain.

The weight of a band is the mean share of its two observed ends. This is the curve that the number samplers of both engines already follow. A band never gets more rows than it has free numbers, and the rest flows to the other bands. Slot *k* of a band with *a* rows and *f* free numbers takes free number ⌊*k·f/a*⌋. Because *a* ≤ *f*, no two slots share one.

Example with observed values 10, 14 and 30, and six rows:

| Band | Free numbers | Rows | Values |
| :-- | :-- | --: | :-- |
| 10 to 14 | 11 to 13 | 3 | 11, 12, 13 |
| 14 to 30 | 15 to 29 | 3 | 15, 20, 25 |

**D5. When the bands are full, the range widens to the same number of digits.** With 30 rows, the two bands hold only 18 free numbers. The example widens to 10–99, and the other 12 rows land above 30. If that is still too small, the key is rejected with `reason=capacity`. The result is then a loss of fidelity, not a failed run.

The launcher checks this before any GPU time. The worker checks it again, because only the worker knows the source domain. The PK check of [ADR 0035](0035-pk-capacity-fk-bound-members.md) stops a launch at this point, because a PK space that is too small lands duplicate keys. A tuple space that is too small only gives today's collisions back.

**D6. The logs show if it worked.**

- `candidate_key_adopted` or `candidate_key_rejected`: one per key, on the launcher.
- `candidate_key_bound` or `candidate_key_unbound`: once per engine, on the workers.
- `fk_parent_key_collapse`: for each driving edge, the parent keys expected and offered. It is a WARNING below 0.99. The expected number can be a [sketch](https://doi.org/10.1007/3-540-45726-7_1), exact up to 65,536 values and about 0.8% off above. The line adds no shuffle. On the b1 launch it would have read 2,398,718 of about ten million.

## Consequences

- Both engines write the same discriminator, so they give the grandchild the same number of parents.
- The discriminator becomes unique in each row. It loses the repeats that it had in the source, where it was already close to unique.
- When a dense band is full, its extra rows move to the next bands, and no milestone reports it.
- **Privacy is stricter on this column.** b1's own filter keeps a value that enough source rows share, and b2 had no filter for numbers. The discriminator repeats no observed value and no value of the known source domain.
- **An owner that is driven itself is out of scope.** Its requests are batches of parent keys, so its rows have no dense number.
- **Cost:** one query per key and launch, without a cache because nothing else reads the result. The encoder takes about 11 µs per row on a laptop, measured over 20,000 rows in pure Python.
- A table without an adopted key generates the same rows as before.

## Alternatives

- **A `unique:` key in the model:** it repeats what the driving edge says. The operator would have to know the source, and a wrong key would make the output more unique than the source without any measurement. It is deferred, not refused: it is the place for a tuple that drives nothing, still with the measurement of D2.
- **Redraw a tuple that repeats:** each worker knows only its own tuples, so two workers still collide. The rate falls below 27% and never reaches zero. b1's set of emitted values ([ADR 0028](0028-constraint-router-relational-plan.md)) has the same limit.
- **A global barrier on the tuple:** it removes the duplicates instead of preventing them. The root lands fewer rows, 27% fewer with b2 and more with b1, so the engines still differ. It also adds the shuffle that [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) removed.
- **Spread the row number over all columns:** the capacity becomes the product of the columns, and the discriminator could repeat as in the source. But it replaces the engine's draw of the code, and b1 would have to decide again which codes are safe to show. It is the next step if launches report `reason=capacity`.
- **[Format-preserving encryption](https://doi.org/10.1007/978-3-642-05445-7_19)** (FF1 or FF3, NIST SP 800-38G)**:** secrecy is not needed here, because the value is synthetic either way. A block cipher for each row costs more than the arithmetic.

## Acceptance

- [x] The encoder, the registry, the launcher and both engines have unit tests (`test_candidate_keys.py`, `test_candidate_key_registry.py`, `test_candidate_key_launch.py`, `test_candidate_key_engines.py`). Each engine gives 20,000 rows in 8 batches as many distinct tuples as rows.
- [x] On DirectRunner, three tables with both engines offer one tuple per row of the root, and fewer without the key (`test_fanout_candidate_key.py`).
- [ ] On Dataflow, with both engines: the launch adopts the tuple, A has as many distinct tuples as rows, and `fk_parent_key_collapse` reads at least 0.99 for C. Before this ADR, b1 offered 2.4M keys, and C used 1.3M of b2's 7.3M.
