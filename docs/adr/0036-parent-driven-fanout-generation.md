# ADR 0036 — A child table is generated from the landed keys of its parent

**Status:** ACCEPTED (2026-09-10). On Dataflow since 2026-09-13. D7 was added on 2026-12-16.
**Amends:** [ADR 0030](0030-single-job-relational-generation.md), [ADR 0031](0031-joint-fk-key-draws.md) and [ADR 0035](0035-pk-capacity-fk-bound-members.md), for the edge that drives a child. Their rules stay for root tables and external parents.
**Amended by:** [ADR 0037](0037-multi-parent-children.md) (several parents) · [ADR 0038](0038-measured-conflicts-adjust-the-model.md) (D5: distinct keys; D6: adjusted tables) · [ADR 0039](0039-row-projection-before-the-graph.md) (the rows a child must land).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0036-parent-driven-fanout-generation.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-09-10-parent-driven-fanout-generation.md), both at v0.14.0

## Context

A primary key (PK) that contains a foreign key (FK) is unique inside each parent key, not across the table. Random draws across the table repeat: two launches of 10M rows lost 87.9% and then 56.5% of their rows to `pk.duplicate` ([ADR 0035](0035-pk-capacity-fk-bound-members.md)).

A larger sample of parents cannot fix that. With all 10M parent keys in the side input, about 4% of the rows still collide. ADR 0035 therefore named a co-partitioned join as the only way past the ceiling. This ADR found another one: do not draw the key at all. Take the parent keys as given, and draw the rest of the PK without replacement inside each key.

![Parent-driven fan-out](../designs/assets/fanout-generation.png)

*Left: parent keys times the source's children per parent give the size of the child. Right: random draws inside one parent key collide, and draws without replacement never do. Fan-out is the number of children of one parent key (`fanout.py::FanoutPlan`).*

## Decision

![The keys of the driving parent become requests; a conditional parent joins on the shared value and an independent parent feeds a pool](../assets/diagrams/driven-child-requests.svg)

*The child has one driving parent. The two other paths belong to ADR 0037 (`pipeline.py::_driven_requests`).*

### D1. Parent keys are the requests of the child

The job takes the parent's rows after their uniqueness check and keeps the key columns. A `Reshuffle` moves the work off the parent's write path, so generation spreads over the fleet. The engine receives keys through `generate_for_keys`, next to `generate_batch` for root tables. A driving edge needs no side input, no cap and no row join.

Two details were settled during the implementation:

- **A `Distinct` runs on the keys, unless they contain a declared parent PK.** Without a declared PK, nothing proves that a key is unique. The seed belongs to the key, so a repeated key would give children with the same PK.
- **A request carries its expected rows (`n`).** The blocker gate uses that number when a request crashes. Without it, a lost batch of keys would count as one row.

### D2. The full source gives the fan-out

[`fanout_stats.py::measure_fanout`](../../packages/sdfb-beam/src/sdfb_beam/io/fanout_stats.py) counts the children per parent key, with the parents that have none. It also counts the joint values of the categorical columns that complete the PK. These values are the cell table.

- **The reference sample is not enough.** It holds 5,000 rows and almost never two rows of one parent, so it reads one child per parent everywhere.
- **The cache is optional.** `--fk_fanout_stats_table` keeps the result per source table, edge and model digest. Empty means: measure at each launch. When the cache fails, the launch logs `fk_fanout_cache_unavailable` and measures.
- **The digest covers `drives`.** Otherwise a change of the driving edge would reuse the fan-out of the old one, and give the child wrong keys.
- **Columns are checked before the first query.** A typing error in the model is then a schema error, not a BigQuery error three queries later. A failed measurement is a preflight stop, reported together with the stops of the other tables.

### D3. The cells of one parent key are drawn without replacement

The PK is then unique by construction, because the source PK guarantees that a key never has more children than cells.

| Case | Draw |
| :-- | :-- |
| Few of the cells are needed (at most half) | draw again when a cell repeats: the cost follows the number of children |
| More than half are needed | a [weighted permutation](https://doi.org/10.1016/j.ipl.2005.11.003) of all cells. The paper selects only the first *k*; we sort all of them, which is simpler and fast enough for these tables |
| A column without a bound completes the PK (number, date, pattern) | cells may repeat and only follow the weights, because that column makes the PK unique |

More children than cells means that the declared PK is not a key. Preflight P4 finds this from the measured fan-out before the launch. The engine checks it again, but there it signals that the source changed after the measurement.

### D4. One edge drives the child

Before this ADR, the engine wrote the columns of each FK in turn. The last edge won, and broke the integrity of the earlier ones with no signal. Now each edge has a role (`fk_edge_role` logs it):

- **`driving`:** the parent whose keys generate the child. A single edge drives by itself.
- **`implied`:** the driving parent already carries these columns, because it copied them from the other parent. The edge moves no data. This works through several generations.
- **`external`:** the parent is not in this model. Its keys come from a pool.

The search for implied edges remembers a table together with the columns it was reached with. In a diamond, the same table is reached twice with different columns, and those are two different questions.

The rule for a child with several parents changed twice:

| Revision | What happened | Rule |
| :-- | :-- | :-- |
| First version | an edge that was neither driving nor implied could overwrite shared columns | the launch stops and names the edit |
| Rev 2, 2026-09-10 | a launch stopped on two unmarked edges; setting `enabled` must be enough | the parent that descends from each other candidate drives. The launcher widens the edge between the two parents with the shared columns (`fk_edge_widened`) |
| Rev 3, 2026-09-11 | the stop refused two cases that are safe when they are kept apart | [ADR 0037](0037-multi-parent-children.md) adds `independent` (no shared column) and `conditional` (shared columns) |

`drives: true` stays as the override. Rev 2 also removed mermaid from all logs; `card.py --mermaid` prints it.

### D5. `--num_rows` sizes root tables only

A child gets parent keys times the mean fan-out, and a grandchild continues from that derived number. `relational_single_job rows_detail=` prints each count. The design doc refused `--num_rows` for a child. The implementation derives and prints the count instead, because one flag serves the whole launch.

**A count that cannot be derived stops the launch.** It never falls back to `--num_rows`, which has nothing to do with the source ratio.

The seed of a key comes from the run id and the key. A retry therefore gives a key the same number of children and the same cells. The other columns need more care: `b1_rag` samples them in chunks, so it derives a new seed per chunk. With one seed, a hot key would repeat the same values in each chunk. `b2_library` draws from one random stream and does not need this.

### D6. A driven child uses `--driven_uniqueness_mode` (default `streaming`)

The PK is unique by construction, so the full-row barrier of [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) gives nothing here. The job still counts duplicates, but no barrier delays the load.

- **It counts duplicate rows and duplicate keys.** A row digest alone would miss the failure that matters: the same PK with different free columns. The run would read PASSED. A row that repeats completely counts under both rules, so the sum is an upper bound, which is the safe side for a gate.
- **A table with `identity` columns keeps `exact`,** because those values are new for each row and the construction does not cover them.
- **The `fk.orphan` check does not cover a driving edge.** It needs the parent keys as a side input, which D1 removed. An orphan query after the run is the independent proof.

### D7. A request is sized by rows, and a hot key is cut (2026-12-16)

D1 grouped keys by the mean fan-out. A launch of five tables on 2026-12-15 (b5 engine, 1,000 root rows, four L4 workers) showed that a mean can describe no key at all. All tables except three keys were done after 1 h 07 min, and the launch ended after 8 h 15 min.

| The driving edge of the slow table | |
| :-- | --: |
| Fan-out in the source | mean 35.6 · median 0 · p95 16 · maximum 248,239 |
| Keys per request | 1 |
| Parent keys | 846, of which 694 had no child |
| Keys with 1 to 177 children | 149 |
| Keys with 1,176, 9,537 and 9,598 children | 3 |
| Rows of the table on the last two keys | 83% |
| Time for each of those two, on one worker | 6 h 05 min and 6 h 19 min |

Nothing after the `Reshuffle` can cut a request, so the autoscaler had no work for the other workers. The slow engine made this visible, but every engine had the same shape.

The number of children is the first draw of the key's own seed. The job can therefore read it before the `Reshuffle`, without an engine:

- **Pack:** small keys share a request of about `generation.batch_size` rows. A key with no child costs almost nothing.
- **Cut:** a larger key becomes several requests, each with its own slice of the children. The limit is 1,024 slices per key, because each slice draws all cells of the key again.
- **Same children:** all slices use the same draw of cells, so two slices never share a cell. D3 holds across requests, for each engine.
- **Report:** `fk_fanout_planned` gives the drawn rows, the hottest key and the keys that were cut. It is a WARNING when a key was cut.

| Same table, before and after D7 | Before | After |
| :-- | --: | --: |
| Time to generate the table | 7 h 16 min | 5 min 49 s |
| Longest request | 22,767 s | 93 s |
| Generation of the whole launch | 7 h 56 min | 33 min |

*Reported from an operator's launch of 2026-12-16 on four L4 workers: 740 keys, 17 of them cut, 46.5% of the rows on the hottest key.*

## Consequences

- Ratio, PK and referential integrity hold by construction for the driving edge.
- **Cost of a child at scale:** one shuffle of the parent's narrow key tuples. This is a design estimate of about 5 GB per 100M keys, not a measurement. The pool, its weights and the uniqueness barrier are gone. The design doc expected that barrier to be the largest stage at 100M rows.
- The side-input pools of ADR 0031 and the sizing of ADR 0035 stay in the code, for root tables and external parents.
- The digest of each model changed once with this ADR, so the first launch after it measured every driving edge again.
- `fk_fanout_stats` is a new, optional BigQuery table. It has no partition, because each read is a lookup by three keys.
- D7: the number of requests follows the rows, not the keys. A sparse edge runs fewer requests, and an edge with hot keys runs more.
- D7: slices of one key have different batch ids. `keys_digest` contains the start of the slice, so the logs do not show a slice as a repeated request.
- The mean can be far from the draw on a long tail. The launch of D7 projected 35,649 rows and drew 24,344. No sample of 846 keys reproduces such a mean (ADR 0039 R2).

## Alternatives

- **Co-partitioned join (ADR 0031 §6).** It covers all parents, but coverage is not a key. The join still draws the rest of the PK at random inside each partition, so the collisions of ADR 0035 return. They reach about 4% with the whole parent, and more with skew. It also shuffles the whole child again, which ADR 0034 had just removed. It stays the way out for a table that D3 cannot key.
- **Fan-out for edges in a PK, and a join for the rest.** Two mechanisms for one problem. ADR 0034 rejected two uniqueness paths for the same reason: one well-tested mechanism is better than two half-tested ones.
- **Fan-out from the reference sample.** It cannot see the ratio or the rare cells (D2).
- **Several requests at once inside an engine (D7).** This would help the slow engine only. Beam already runs several requests on each worker: the same launch averaged fourteen on its root table. A cut key gets this for free, with every engine.

## Acceptance

- [x] The draws, the roles, preflight, the launch and the cache have unit tests (`test_fanout.py`, `test_relationship_models.py`, `test_preflight_fanout.py`, `test_fanout_launch_wiring.py`, `test_fanout_stats.py`).
- [x] Three tables on DirectRunner hold every FK, PK and ratio (`test_fanout_three_tables.py`).
- [x] D7: batches of 4 rows land the same children as no cut (`test_fanout_rows_per_request.py`). The launch above shows it on Dataflow.
- [ ] Three tables from a root of 10M rows on Dataflow: `pk.duplicate` reads 0 on both children, and the orphan query returns 0.
