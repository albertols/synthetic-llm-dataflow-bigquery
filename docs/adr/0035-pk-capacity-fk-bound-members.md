# ADR 0035 — The launch stops when a primary key cannot hold the rows asked for

**Status:** ACCEPTED (2026-09-10), revision 2 the same day.
**Amends:** [ADR 0028](0028-constraint-router-relational-plan.md) (check P4) · [ADR 0030](0030-single-job-relational-generation.md) and [ADR 0031](0031-joint-fk-key-draws.md) D6 (the fixed sample of 100k parent keys).
**Amended by:** [ADR 0036](0036-parent-driven-fanout-generation.md). A child that follows its parent's keys no longer draws its primary key at random. This check now covers root tables and external parents.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0035-pk-capacity-fk-bound-members.md) at v0.14.0

## Context

A primary key (PK) built from random draws repeats long before its space is full. Two launches on 2026-09-09 asked for 10M rows of a table whose PK held a foreign key and two small categories.

![PK capacity under random draws](../designs/assets/pk-capacity-random-draws.png)

*Left: with a capacity equal to the row count, 36.8% of rows are duplicates. The two crosses are the launches. Right: capacity grows with the parent keys that the child sees (`pk_capacity.py::expected_duplicate_share`).*

| Launch | Parent keys in the sample | Rows lost as `pk.duplicate` | Uniform formula |
| :-- | --: | --: | --: |
| 1 | 100,000 | 87.9% (8,789,594) | 87.9% |
| 2 | 1,000,000 | 56.5% (5,652,926) | 32% |

Both failed the gate after more than three hours. Launch 2 lost more than the formula says, because its two categories are skewed: 24 possible cells, but 12 in the sample.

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

A capacity below the row count stops the launch.

**D2. Random members are compared with the gate, on the joint values of the sample.** P4 predicts the share of duplicates from the observed combinations and their weights. It stops when that share is above `blocker_failure_ratio`. The message gives the largest row count that passes. From 1% up to the gate, it logs `pk_capacity_tight`.

**D3. The PK of the child sizes the sample of parent keys.** The target is 10 times the rows, which gives about 4.8% duplicates. The sample stays between 100k (`relational.fk_key_sample_floor`) and 1M (`relational.fk_key_sample_ceiling`). An edge outside the PK keeps the floor.

**D4. The ceiling stops the launch.** For the launches above, the way out was at most about 5.6M rows, or a PK member without a bound. Even the whole parent would leave 4% duplicates at 10M rows.

**D5. Worker logs give the relational contract one line per fact.** They are `relational_e2e`, and `relational_fk_edge` for each edge. The earlier JSON blocks were 40% of the log bytes of launch 2.

## Consequences

- The launch stops in seconds instead of hours.
- P4 counts only the edges that the launch draws. An edge to a disabled parent does not count.
- The formula uses `expm1`. With a very large key space, `1 - exp(-x)` rounds to 0 and predicts 100% duplicates.
- For an external parent, P4 uses the read limit as an upper bound.

## Alternatives

- **Send the whole parent:** 10M strings are hundreds of MB in each process.
- **Draw without replacement in the engine:** instances share no state, so two workers still collide. ADR 0036 solves this for driven children.
- **Refuse each PK with a foreign key:** the same shape passes at 1M rows.
- **Warn only:** the run would fail hours later.
