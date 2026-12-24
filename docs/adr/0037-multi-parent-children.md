# ADR 0037 — Each foreign key edge of a child gets a role and a path in the job

**Status:** ACCEPTED (2026-09-14). On Dataflow: five tables in launch `2026-09-13_06_10_16-12600311608685394436`, with `driving` and `implied` edges.
**Amends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D1 and D4, which allowed one parent and implied edges only.
**Amended by:** [ADR 0038](0038-measured-conflicts-adjust-the-model.md) D10 (D6: the measured key decides, and the capacity check is the last resort).
**Keeps:** the model file and its format ([ADR 0032](0032-relationships-as-config.md)). No new YAML key: a model that stopped before now launches as it is.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0037-multi-parent-children.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-09-11-multi-parent-children.md), both at v0.14.0

## Context

ADR 0036 stopped the launch when a second edge was neither driving nor implied. That was right for the shapes it had seen: two parents that write the same column would otherwise overwrite each other without a signal.

On 2026-09-11 a model of five tables stopped at preflight three times in one evening, each time on another shape:

| Shape | Why it stopped | Fix |
| :-- | :-- | :-- |
| A root whose key column points to a disabled parent | P4 counted an edge that the launch never draws | [ADR 0035](0035-pk-capacity-fk-bound-members.md) |
| A key member with about 3.6e27 possible texts | the duplicate formula rounded to 100% | ADR 0035 |
| A 1:1 child whose PK is its driving edge | P4 asked for a cell table that cannot exist | a largest fan-out of 1 passes, and more than 1 is a fault of the PK |

A sweep of all shapes followed (`test_relationship_shapes.py`). Hubs, chains, trees, forests, and a child of both its parent and grandparent resolved. Two did not: a **fact table with two dimensions** and a **diamond**. Both are ordinary shapes. The operator could only detach a real parent, or mark an edge when no mark is correct.

![Star, diamond and grandparent shapes: one driving edge per child, and an independent, conditional or implied role for each other edge](../assets/diagrams/relationship-shapes.svg)

*Arrows go from a child to its parent. The letters are the primary key (`relationships.py::RelationshipRegistry.edge_roles`).*

## Decision

**D1. The columns and the graph decide the role of each enforced edge.**

| Role | When | Path in the job |
| :-- | :-- | :-- |
| `driving` | one per child, by D2 | the parent keys are the requests (ADR 0036) |
| `implied` | the driving parent already carries these columns | none: the values are copies |
| `conditional` | it shares a column with the driving edge | join on the shared columns, by D3 |
| `independent` | it shares no column with the driving edge | a pool of whole keys (ADR 0031) |
| `external` | the parent is outside the launch | a pool, read from the landed table |

- Columns are compared by their name in the child. One column has one value, so it must satisfy both parents.
- A conditional edge can have no other column. It is then a filter: the child's key must also exist in that parent.
- ADR 0036 D1 forbade pools beside a driving edge, because they could overwrite its columns. An edge that shares a column is now `conditional`, so a pool is safe again.

**D2. The first rule that matches chooses the driving edge.**

1. The child has one internal enforced edge.
2. One edge has `drives: true`.
3. One parent descends from each other candidate parent. There must be two different parents.
4. No rule matched: the first declared edge drives (ruling A, 2026-09-11). The launcher logs `fk_driving_edge_defaulted` as a WARNING.

Setting `enabled` is therefore enough to launch, and `drives: true` stays as the override. Two edges with `drives: true` stop the launch. The same edge declared twice is an error when the file is read, or "first declared" would have two answers.

Rule 3 needs two different parents because of a defect. Two edges to the *same* parent once passed it with nothing to compare. The log then said that the graph had decided, and the hint to use `drives: true` was missing.

**D3. A conditional edge offers a short list of candidates per shared value.** The job joins the driving keys with the other parent on the shared columns. The driving key gives the shared value, so it is always the same for both parents. The candidates give the other columns. The join moves narrow keys only, never rows.

- For each shared value, the job keeps at most M candidates, in a fixed pseudo-random order. A value that many rows share cannot grow the list.
- A parent row with NULL in a shared column is dropped and counted.
- The engine combines cells and candidates in one walk, so two children of a key do not repeat a combination.
- **When the PK has no free member, the capacity of a key is cells × candidates.** Children above it are not generated, and `fanout_rows_capped` says so.
- An edge whose columns are outside the PK does not raise that capacity.
- When a member without a bound completes the PK, nothing is capped. The cells then follow their source weights, and the candidates repeat.

The final review found four defects in the first version of this draw. Each one gives a rule:

| First version | What it did | Rule now |
| :-- | :-- | :-- |
| Cells and candidates advanced side by side | 2 cells and 2 candidates gave 2 combinations for 4 children, not 4. A fan-out above the cells raised an error and lost the whole request | one walk over the product (A1) |
| Cells were always dealt without replacement | a column with a 99:1 split came out 50:50 at a fan-out of 2 | cells lead the walk only when they complete the PK (E1) |
| Each conditional edge raised the capacity | 2 cells, 3 key candidates and 20 lookup candidates "allowed" 100 children. Only 6 were distinct, so 94 were duplicates, with no warning | only an edge that supplies a PK column counts (G1) |
| An edge without candidates switched the cap off | duplicates of the PK, with no warning | such an edge counts as one combination (E2) |

When a plan does not say whether an edge supplies a PK column, the engine assumes that it does not. That error caps too early and says so. The opposite error is silent.

**D4. `--fk_candidate_cap` is M (default 64).** The source's long tail decides which value is right, so it is a flag. The default is a judgement, not a measurement: most shared values should keep their full list, and a request stays bounded.

![Candidate cap vs wrapping](../designs/assets/multi-parent-candidate-cap.png)

*A higher cap only recovers the repeats that the cap caused. Concept figure (`make_multi_parent_figures.py`).*

- Raise it when variety inside one shared value matters more than the shuffle. Lower it when requests get too wide.
- The job never changes this value. An earlier fix limited it to the largest measured fan-out, to keep requests small. With a 1:1 driving edge that left one candidate per shared value. Each key with that value got the same one, and nine of ten parent rows were never used. The fix was withdrawn (F1).
- Instead, the launcher lowers the keys per request, so that keys × M × conditional edges stays below 100,000 tuples (`relational.max_conditional_values_per_request`). The limit counts tuples: an edge with two other columns carries twice as many values.
- When one key alone passes that limit, the launcher logs `fk_candidate_request_unbounded`. Lower the cap.

**D5. A driving key without a candidate gets NULL, or it is dropped and counted (ruling B).**

| The other columns of the edge | Result |
| :-- | :-- |
| All NULLABLE in the landing and the generation schema, and none in the PK | the row lands with NULL there |
| Any other case, or no other columns at all | the key is dropped before generation, with a DLQ entry `fk.unmatched` |

- A row with NULL there has no parent by design, and the orphan query leaves it out (ADR 0031).
- **Why both schemas and the PK.** The first version read the landing schema only. The record model then rejected the NULL, and the engine skipped the row without a log line. BigQuery accepts a NULL in a declared PK, but the record model does not. In a diamond, the last PK column comes from this edge, so that case is the normal one.
- **Which PK.** The `pk:` of the relationship model decides. The constraint in the BigQuery table counts only when the model declares none. On a usual setup that constraint is empty, so a check against it never fired.
- When a schema mode or the PK prevents the NULL, the launcher logs `fk_nullable_schema_mismatch`.
- The drop comes before generation, so no work is spent on a row that cannot be valid. A DLQ entry has the weight of the rows that the key would give.
- An unmatched key is a fact of the source. An `fk.orphan` is a defect of the generator. That is why they are two rules.

> **`fk.unmatched` is not a blocker today.** `BLOCKER_RULE_IDS` in [`summary.py`](../../packages/sdfb-core/src/sdfb_core/validation/summary.py) lacks it, so its weight raises only the total of the gate ratio. Read its count in `validation_runs.dlq_by_rule`.

**D6. Preflight P4 counts cells and conditional edges.** The largest fan-out must fit in cells × M for each conditional edge in the PK.

- This is an upper bound, because a key can have fewer candidates. A model with thin parents passes P4, and `fanout_rows_capped` reports the loss at run time.
- An independent edge adds nothing: its pool is drawn per row with replacement, so two children of a key can draw the same tuple. The first design counted the pool. It called keys safe that the engine then repeated, and it offered "a parent with more keys" as a remedy that never helped.
- A column outside the PK does not count. When a member without a bound completes the PK, P4 does not apply, and the run measures `pk.duplicate`.

**D7. Each role and each path has a log line.**

| Milestone | Where | Meaning |
| :-- | :-- | :-- |
| `fk_edge_role role= overlap=` | launcher | the role, and the shared columns |
| `relational_fk_edge mode= overlap=` | worker | the path that the edge took |
| `fanout_bound conditional= candidate_cap=` | worker | the plan of the engine |
| `fk_edge_overlap_external` | launcher, WARNING | an external edge shares a column with another edge |
| `batch_unmatched` | worker | the keys that D5 dropped |

## Consequences

- **Two edges that do not drive cannot write the same column.** The launch stops and names both edges and four ways out. The [relationship guide](../../config/relationships/README.md) lists them. Roles compare each edge with the driving edge only, so this needs its own check. Without it, two independent edges lose nearly all rows as `fk.orphan` after generation. Two conditional edges are worse: no gate covers them, and the broken rows land.
- **An external edge is the exception: it warns and does not stop.** None of the four ways out applies to a parent outside the launch. The last edge that writes keeps the column, so the other tuple may not exist in its parent. Bring the parent into the launch to solve it.
- **Cost of a conditional edge:** one `Distinct`, one top-M combine and one join, all on narrow keys. The `Distinct` is skipped when the columns contain the parent's PK.
- **Limit:** candidates have equal weight. The source shares inside a shared value are not copied.
- **Limit:** the branches of a diamond are independent for each shared value. Their joint distribution is not copied, but each branch keeps its own.
- **Not built:** a joint draw from the values that two parents have in common. It would replace the stop for two edges on one column.

## Alternatives

- **A pool for a diamond branch:** the pool draws a whole tuple, so it would write its own shared value. The driving key would then overwrite it, or not, by order. This is the silent defect that ADR 0036 D4 stopped.
- **Join the rows after generation:** it shuffles the whole child, the cost that [ADR 0034](0034-generation-throughput-single-barrier-shared-engines.md) removed. It also changes columns after the PK was drawn, so uniqueness is open again.
- **Keep the stop:** a stop is right when the alternative is silent corruption. It is wrong when a correct mechanism exists.
- **Weight the candidates:** deferred. The weights would need a fit for each shared value, and no evidence yet says that it matters.

## Acceptance

- [x] The registry resolves each shape of the sweep, and stops for two edges on one column (`test_relationship_shapes.py`, `test_relationship_models.py`).
- [x] Eight shapes run on DirectRunner with a fake model, and whole key tuples are checked (`test_fanout_shapes.py`). They include a graph of six tables with zero orphans.
- [ ] A star or a diamond on Dataflow. The full text marks this as done, but the launch that it cites had only `driving` and `implied` edges.

## References from the code

Comments cite this ADR by section (`§`) and by review name. Both come from the design doc.

| Section | Decision here | | Section | Decision here |
| :-- | :-- | :-- | :-- | :-- |
| §2 | D1 | | §6, rulings 12 and 13 | D6 |
| §3, ruling A | D2 | | §7 | D4 and the cost of an edge |
| §4, ruling B, ruling 14 | D3, D4 and D5 | | §8 | D7 |
| §5 | D1, `independent` | | §9 | the external exception and the two limits |

| Name | Rule |
| :-- | :-- |
| A1, E1 | One joint walk. Cells lead it only when they complete the PK. |
| A2 | An independent edge is not a factor of P4. |
| A4, F2, G2 | A NULL needs both schemas, and a column outside the PK that the run enforces. |
| A5 | After a drop, the request counts only the rows of the keys that stay. |
| E2 | An edge without a candidate counts as one combination. |
| E3, G4 | `fanout_rows_capped` appears once per process and table. |
| F1 | The cap is used as given. |
| F3, G3 | An external overlap warns, also in a launch of one table. |
| G1 | Only an edge that supplies a PK column raises the capacity. |
| G5 | `fk_candidate_request_unbounded` names a cap that passes the limit. |
| Ruling 14 | The id of an edge contains its parent. Without it, two edges on the same columns overwrote each other's candidates. |
