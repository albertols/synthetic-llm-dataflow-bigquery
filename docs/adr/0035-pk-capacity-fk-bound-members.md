# ADR 0035 — The launch stops when a primary key cannot hold the rows asked for

**Status:** ACCEPTED (2026-09-10), revision 2 the same day.
**Amends:** [ADR 0028](0028-constraint-router-relational-plan.md) (check P4) · [ADR 0030](0030-single-job-relational-generation.md) and [ADR 0031](0031-joint-fk-key-draws.md) D6 (the fixed sample of 100k parent keys).
**Amended by:** [ADR 0036](0036-parent-driven-fanout-generation.md). A child that follows its parent's keys no longer draws its primary key at random. This check now covers root tables and external parents.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0035-pk-capacity-fk-bound-members.md) at v0.14.0

## Context

A primary key (PK) built from random draws repeats long before its space is full. Two launches on 2026-09-09 asked for 10M rows of a table whose PK held a foreign key and two small categories.

Earlier launches of that table passed, because its parent was disabled. The foreign key column then generated from a text pattern with about 10³⁶ values. Enabling the parent joined three rules that were each correct alone:

1. The foreign key column now draws from the parent's keys, not from the pattern (ADR 0031).
2. The child saw a sample of at most 100,000 parent keys, 1% of the 10M that landed (ADR 0030).
3. The two categories multiply that by about 12 only.

So the PK had about 1.2M possible values for 10M rows. P4 stayed silent, because it counted neither foreign keys nor categories.

![PK capacity under random draws](../designs/assets/pk-capacity-random-draws.png)

*Left: with a capacity equal to the row count, 36.8% of rows are duplicates. The two crosses are the launches. Right: capacity grows with the parent keys that the child sees (`pk_capacity.py::expected_duplicate_share`).*

| Launch | Parent keys in the sample | Rows lost as `pk.duplicate` | Uniform formula |
| :-- | --: | --: | --: |
| 1 | 100,000 | 87.9% (8,789,594) | 87.9% |
| 2, with revision 1 of this ADR | 1,000,000 | 56.5% (5,652,926) | 32% |

Both failed the gate of 0.2 after more than three hours. Launch 1 took the next table down with it. The uniqueness barrier did its job. The fault was to launch at all.

**What launch 2 taught.** Revision 1 multiplied the distinct values of each column and assumed equal weights. For the two categories that gives 24 cells and about 18% of duplicates, just under the gate. The sample holds only 12 of the 24 cells, and they are skewed. Collisions concentrate in the heavy cells, so the launch lost even more than the 32% of 12 equal cells.

## Decision

**D1. P4 counts foreign keys and categories.** [`preflight.py::_check_pk_capacity`](../../packages/sdfb-beam/src/sdfb_beam/cli/preflight.py) multiplies the capacity of the PK members.

| Member | Capacity |
| :-- | :-- |
| Foreign key edge, counted once | the parent key tuples that the child sees |
| Category | its values in the sample |
| `values` list | the length of the list |
| Constant | 1 |
| Pattern | the number of texts it can make |
| Text from a pool | `free_text.free_text_pool_max` |
| Any other type | no limit: the whole key passes |

A capacity below the row count stops the launch. A pattern is not a random draw: its generator rejects values that it already emitted (ADR 0028), so only this rule applies to it.

**D2 (rev. 2). Random members are compared with the gate, on the joint values of the sample.** P4 predicts the share of duplicates from the observed combinations and their weights:

> distinct rows = Σ over cells c of U · (1 − e^(−N · p_c / U))

N is the row count, p_c the weight of a cell, and U the capacity of the other members. With equal weights this is the uniform formula of revision 1.

- P4 stops when the predicted share is above `blocker_failure_ratio`. The message names the cells, their effective number after skew (inverse Simpson index) and the largest row count that passes.
- From 1% up to the gate, it logs `pk_capacity_tight`. Such a launch passes, but lands fewer rows than asked.

**D3. The PK of the child sizes the sample of parent keys.** The target is 10 times the rows, which gives about 4.8% duplicates. The sample stays between 100k (`relational.fk_key_sample_floor`) and 1M (`relational.fk_key_sample_ceiling`). An edge outside the PK keeps the floor, and so does a PK with a member without a bound. A launch that was already fine therefore uses no more memory. At 1M rows, the table above gets a sample of 833k keys and passes.

**D4. The ceiling stops the launch.** It is not a silent limit: the message says that the sample is at its ceiling. For the launches above, the way out was at most about 5.6M rows, or a PK member without a bound. Even the whole parent would leave 4% duplicates at 10M rows. The message names the co-partitioned join of ADR 0031 as the way past the ceiling. ADR 0036 found another one.

**D5. Worker logs give the relational contract one line per fact.** They are `relational_e2e`, and `relational_fk_edge` for each edge. Before, each engine instance repeated indented JSON and a mermaid block, eight times per table. They were 40% of the log bytes of launch 2, and hid the lines that explained the failure.

## Consequences

- The launch stops in seconds instead of hours.
- P4 profiles the reference sample once more per table, on the launcher. This takes milliseconds.
- For an external parent, P4 uses the read limit as an upper bound, because it does not know the true number of keys. It can miss a stop, but never causes a false one.

Two false stops on the first launches after this ADR added two rules:

- **P4 counts only the edges that the launch draws.** An edge to a disabled parent does not count. P4 had counted one at the 1M ceiling and predicted 56.5% for a root table.
- **The formula uses `expm1`.** With a very large key space (3.6e27 texts), `1 - exp(-x)` rounds to 0 and predicts 100% duplicates.

## Alternatives

- **Send the whole parent:** 10M strings are hundreds of MB in each process, and a worker can run eight processes ([ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md)). ADR 0031 rejected this too.
- **Draw without replacement in the engine:** engine instances share no state, so two workers still collide. A version that works gives each row number its own key. That is another generator, so it was deferred. ADR 0036 solves this for driven children, and [ADR 0046](0046-driving-key-candidate-keys.md) uses row numbers for one case.
- **Refuse each PK with a foreign key:** too broad, because the same shape passes at 1M rows.
- **Warn only:** a warning at the start that the gate will fail three hours later is a stop with extra cost.

## Acceptance

- [x] Unit tests reproduce the 87.9% of launch 1, and a loss between 45% and 65% for the skew of launch 2 (`test_pk_capacity.py`).
- [x] The launch shape stops at 10M rows and passes at 1M (`test_preflight_relational_capacity.py`).
- [x] Launch 2 showed the sized sample on Dataflow: 1,000,000 keys on this edge, and the 100k floor on the edges of the next table.
- [ ] A Dataflow launch under the reported row count that lands within the predicted share. ADR 0036 now generates that child from its parent's keys, so another table must show this.
