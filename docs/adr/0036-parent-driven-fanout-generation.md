# ADR 0036 — A child table is generated from the landed keys of its parent

**Status:** ACCEPTED (2026-09-10). On Dataflow since 2026-09-13. D7 was added on 2026-12-16.
**Amends:** [ADR 0030](0030-single-job-relational-generation.md), [ADR 0031](0031-joint-fk-key-draws.md) and [ADR 0035](0035-pk-capacity-fk-bound-members.md), for the edge that drives a child.
**Amended by:** [ADR 0037](0037-multi-parent-children.md) (several parents) · [ADR 0038](0038-measured-conflicts-adjust-the-model.md) (D5: distinct keys; D6: adjusted tables) · [ADR 0039](0039-row-projection-before-the-graph.md) (the rows a child must land).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0036-parent-driven-fanout-generation.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-09-10-parent-driven-fanout-generation.md), both at v0.14.0

## Context

A primary key (PK) that contains a foreign key (FK) is unique inside each parent key, not across the table. Random draws across the table repeat: two launches lost 87.9% and 56.5% of their rows ([ADR 0035](0035-pk-capacity-fk-bound-members.md)). A larger sample of parents cannot fix that.

![Parent-driven fan-out](../designs/assets/fanout-generation.png)

*Left: parent keys times the source's children per parent give the size of the child. Right: random draws inside one parent key collide, and draws without replacement never do. Fan-out is the number of children of one parent key (`fanout.py::FanoutPlan`).*

## Decision

![The keys of the driving parent become requests; a conditional parent joins on the shared value and an independent parent feeds a pool](../assets/diagrams/driven-child-requests.svg)

*The child has one driving parent. The two other paths belong to ADR 0037 (`pipeline.py::_driven_requests`).*

**D1. Parent keys are the requests of the child.** The job takes the parent's rows after their uniqueness check, keeps the key columns and makes them distinct. The engine receives keys through `generate_for_keys`, not a row count. A driving edge needs no side input, no cap and no row join.

**D2. The full source gives the fan-out.** [`fanout_stats.py::measure_fanout`](../../packages/sdfb-beam/src/sdfb_beam/io/fanout_stats.py) counts the children per parent key, with the parents that have none. It also counts the joint values of the categorical columns that complete the PK. These values are the cell table.

- The reference sample is not enough. It almost never holds two rows of one parent.
- `--fk_fanout_stats_table` caches the result per source table, edge and model digest. Empty means: measure at each launch.
- **The cache is optional.** When it fails, the launch logs `fk_fanout_cache_unavailable` and measures.

**D3. The cells of one parent key are drawn without replacement.** The PK is then unique by construction. Preflight P4 compares the largest fan-out with the number of cells before the launch. When few of the cells are needed, the engine redraws repeats. Otherwise it uses a [weighted permutation](https://doi.org/10.1016/j.ipl.2005.11.003). When a member without a bound completes the PK, the cells may repeat.

**D4. One edge drives the child.** Its columns can carry inherited columns: values that the parent copied from its own parent. An edge that the driving parent already carries is `implied` and moves no data. ADR 0037 gives the complete rule.

> **Rev 2.** Without `drives: true`, the parent that descends from each other candidate drives. The launcher then widens the edge between the two parents with the columns that the child shares (`fk_edge_widened`). No log holds mermaid. `card.py --mermaid` prints it.

**D5. `--num_rows` sizes root tables only.** A child gets parent keys times the mean fan-out, and a grandchild continues from that number. `relational_single_job rows_detail=` prints each count. **A count that cannot be derived stops the launch.** It never falls back to `--num_rows`.

The seed of a key comes from the run id and the key. A retry therefore gives a key the same number of children and the same cells.

**D6. A driven child uses `--driven_uniqueness_mode` (default `streaming`).** The job counts duplicate rows and duplicate keys, but no barrier delays the load.

- A row that repeats completely counts under both rules, so the sum is an upper bound.
- A table with `identity` columns keeps `exact`, because those values are new for each row.
- The `fk.orphan` check does not cover a driving edge. An orphan query after the run is the independent proof.

**D7. A request is sized by rows, and a hot key is cut.** The job draws the fan-out of each key before the `Reshuffle`.

- Small keys share a request of about `generation.batch_size` rows.
- A larger key becomes several requests, each with its own slice of the children. The limit is 1,024 slices per key.
- All slices use the same draw of cells, so two slices never share a cell.
- `fk_fanout_planned` reports the drawn rows, the hottest key and the keys that were cut.

D7 answers a launch of 2026-12-15 (b5 engine, four L4 workers). There, the mean fan-out was 35.6, the median 0 and the maximum 248,239. Two of 846 keys held 83% of the rows, and one request held one key.

| Same table, before and after D7 | Before | After |
| :-- | --: | --: |
| Time to generate the table | 7 h 16 min | 5 min 49 s |
| Longest request | 22,767 s | 93 s |
| Generation of the whole launch | 7 h 56 min | 33 min |

*Reported from an operator's launch of 2026-12-16 on four L4 workers: 740 keys, 17 of them cut.*

## Consequences

- Ratio, PK and referential integrity hold by construction for the driving edge.
- **Cost of a child at scale:** one shuffle of the parent's narrow key tuples. This is a design estimate of about 5 GB per 100M keys, not a measurement. The pool, its weights and the uniqueness barrier are gone.
- The model digest covers `drives`, so a new driving edge is measured again.
- `request["n"]` holds the rows of a request. A crashed request counts at the gate with that number.
- Slices of one key have different batch ids. `keys_digest` tells them apart in the logs.
- The mean can be far from the draw on a long tail. The launch above projected 35,649 rows and drew 24,344 (ADR 0039 R2).

## Alternatives

- **Co-partitioned join (ADR 0031):** it covers all parents, but PK draws still collide. It also shuffles the whole child.
- **Fan-out for some edges and a join for the rest:** two mechanisms for one problem.
- **Fan-out from the reference sample:** it reads one child per parent everywhere.
- **Several requests at once inside an engine:** Beam already runs several requests on each worker.
