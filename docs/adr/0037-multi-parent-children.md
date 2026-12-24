# ADR 0037 — Each foreign key edge of a child gets a role and a path in the job

**Status:** ACCEPTED (2026-09-14). On Dataflow: five tables in launch `2026-09-13_06_10_16-12600311608685394436`.
**Amends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D1 and D4, which allowed one parent and implied edges only.
**Amended by:** [ADR 0038](0038-measured-conflicts-adjust-the-model.md) D10 (D6: the measured key decides, and the capacity check is the last resort).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0037-multi-parent-children.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-09-11-multi-parent-children.md), both at v0.14.0

## Context

A fact table with two dimensions and a diamond are ordinary shapes, but ADR 0036 stopped the launch for both. Two parents that write the same column would otherwise overwrite each other without a signal.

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

**D2. The first rule that matches chooses the driving edge.**

1. The child has one internal enforced edge.
2. One edge has `drives: true`.
3. One parent descends from each other candidate parent. There must be two different parents.
4. No rule matched: the first declared edge drives (ruling A). The launcher logs `fk_driving_edge_defaulted` as a WARNING.

Two edges with `drives: true` stop the launch.

**D3. A conditional edge offers a short list of candidates per shared value.** The job joins the driving keys with the other parent on the shared columns. The driving key gives the shared value, so it is always the same for both parents. The candidates give the other columns.

- For each shared value, the job keeps at most M candidates, in a fixed pseudo-random order.
- The engine combines cells and candidates in one walk, so two children of a key do not repeat a combination.
- **When the PK has no free member, the capacity of a key is cells × candidates.** Children above it are not generated, and `fanout_rows_capped` says so.
- An edge whose columns are outside the PK does not raise that capacity.
- When a member without a bound completes the PK, nothing is capped. The cells then follow their source weights, and the candidates repeat.

**D4. `--fk_candidate_cap` is M (default 64).**

![Candidate cap vs wrapping](../designs/assets/multi-parent-candidate-cap.png)

*A higher cap only recovers the repeats that the cap caused. Concept figure (`make_multi_parent_figures.py`).*

- The job never changes this value. A cap at the largest fan-out once gave each key of a shared value the same candidate.
- Instead, the launcher lowers the keys per request, so that keys × M × conditional edges stays below 100,000 tuples (`relational.max_conditional_values_per_request`).
- When one key alone passes that limit, the launcher logs `fk_candidate_request_unbounded`. Lower the cap.

**D5. A driving key without a candidate gets NULL, or it is dropped and counted (ruling B).**

| The other columns of the edge | Result |
| :-- | :-- |
| All NULLABLE in the landing and the generation schema, and none in the PK | the row lands with NULL there |
| Any other case, or no other columns at all | the key is dropped before generation, with a DLQ entry `fk.unmatched` |

When a schema mode or the PK prevents the NULL, the launcher logs `fk_nullable_schema_mismatch`. A DLQ entry has the weight of the rows that the key would give. An unmatched key is a fact of the source. An `fk.orphan` is a defect of the generator.

> **`fk.unmatched` is not a blocker today.** `BLOCKER_RULE_IDS` in [`summary.py`](../../packages/sdfb-core/src/sdfb_core/validation/summary.py) lacks it, so its weight raises only the total of the gate ratio. Read its count in `validation_runs.dlq_by_rule`.

**D6. Preflight P4 counts cells and conditional edges.** The largest fan-out must fit in cells × M for each conditional edge in the PK. This is an upper bound, because a key can have fewer candidates. An independent edge adds nothing: two children of a key can draw the same tuple.

**D7. Each role and each path has a log line.**

| Milestone | Where | Meaning |
| :-- | :-- | :-- |
| `fk_edge_role role= overlap=` | launcher | the role, and the shared columns |
| `relational_fk_edge mode= overlap=` | worker | the path that the edge took |
| `fanout_bound conditional= candidate_cap=` | worker | the plan of the engine |
| `fk_edge_overlap_external` | launcher, WARNING | an external edge shares a column with another edge |
| `batch_unmatched` | worker | the keys that D5 dropped |

## Consequences

- **Two edges that do not drive cannot write the same column.** The launch stops and names both edges and four ways out. The [relationship guide](../../config/relationships/README.md) lists them.
- **An external edge is the exception: it warns and does not stop.** The last edge that writes keeps the column, so the other tuple may not exist in its parent. Bring the parent into the launch to solve it.
- **Cost of a conditional edge:** one `Distinct`, one top-M combine and one join, all on narrow keys. The `Distinct` is skipped when the columns contain the parent's PK.
- **Limit:** candidates have equal weight. The source shares inside a shared value are not copied.
- **Limit:** the branches of a diamond are independent for each shared value. Their joint distribution is not copied.

## Alternatives

- **A pool for a diamond branch:** the pool draws a whole tuple, so it would overwrite the shared column.
- **Join the rows after generation:** it shuffles the whole child, and it changes columns after the PK was drawn.
- **Keep the stop:** the operator would have to drop a real parent.
- **Weight the candidates:** deferred. No evidence yet says that it matters.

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
| Ruling 14 | The id of an edge contains its parent. |
