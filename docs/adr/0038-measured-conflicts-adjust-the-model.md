# ADR 0038 — When the source disproves a declared primary key, the launch drops the key, says so and continues

**Status:** ACCEPTED (2026-09-14). On Dataflow: launch `2026-09-13_06_10_16-12600311608685394436` for D1 to D9. Its result led to D10. D9 was amended on 2026-11-13.
**Amends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D6 · [ADR 0037](0037-multi-parent-children.md) D6.
**Keeps:** [ADR 0032](0032-relationships-as-config.md). The run never edits the model file.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0038-measured-conflicts-adjust-the-model.md) at v0.14.0

## Context

On 2026-09-12, a launch of five tables stopped and generated nothing. The model declared a primary key (PK) of one column, and that column was also the driving edge of the table. The full-source measurement, which the launch had just paid for, showed that the source repeats it:

| | Rows | Repeats |
| :-- | --: | :-- |
| Full source | 1,172,025 | 583,134 distinct keys, median 2 rows per key, at most 13. So 50.25% of the rows repeat a key |
| Reference sample | 10,000 | 40 duplicates (0.4%) |

The source also has orphans: only 52,545 of those keys exist in the parent. The log first divided by the parents and gave a mean of 22.3 beside a maximum of 13.

Two facts were in conflict, and they are not of the same kind. The `pk:` is a declaration, and a person can be wrong about the data. The measurement *is* the data. The launcher believed the declaration.

That is the wrong side. The goal is a table shaped like the source, and the source repeats this key. A stop leaves the operator with nothing. A table with unique keys would be worse: more unique than its source, with no line that says so.

The sample could not see the repeats. That gap is the limit that this ADR draws: a full measurement may change the model, and a sample may not.

## Decision

**D1. The source decides what the data is.** When a measurement of the full source disproves a `pk:`, the launch drops that key from the model of this run. It announces the change and continues.

**D2. Nothing else about the table changes.** The fan-out, the driving edge and the FK draw stay as measured. The landing table therefore repeats keys like the source. The payload gets `exact_cells: false`. Without that, the engine would cap each parent key at its cells, and a table without a PK has none. Each parent key would then give one row only, and the measured fan-out would be lost without a signal. The same change repaired each child that never declared a PK.

**D3. The run still counts duplicates of the dropped key, but they do not block.** The table runs in `streaming` mode, so no row is removed. `validation_runs.excluded_blocker_rules` names the excluded rule. Each other rule and each other table block as before.

**The rule leaves both sides of the gate ratio** (fix H1). In `streaming` mode the duplicates are already among the valid rows. If they stay in the total, they dilute every other failure of that table:

| 1,400 rows lost to an engine failure, gate 0.01 | Ratio | Verdict |
| :-- | --: | :-- |
| Duplicates left in the total | 0.00886 | passes, wrongly |
| Duplicates out of both sides | 0.01343 | fails |

*Computed for the table above: 105,609 rows, of which 50.25% repeat a key.*

**D4. The run proves that the copy is faithful.** It writes the repeat share of the source and of the landing table, over the same columns. The tolerance is ±0.05 (`guardrails.repeat_share_tolerance`).

> repeat share = 1 − distinct keys ÷ rows

- **Why 0.05.** The copy is faithful by construction, so only sampling noise remains: below half a point at 52,545 parent keys. Rounding adds a little. A source with orphans adds more, because the child copies only the part that has a parent. Five points cover all three.
- **What it still catches.** A fan-out cut to one child would land near 0.00, and a doubled one near 0.75.
- **Same columns, or no verdict.** The first version measured the driving edge, which is not always the PK. A fix first marked such shares as not comparable (H4). D10 then measured the PK itself, so the mark was removed. A launch without a measured share writes none.

**D5. A model that contradicts itself always stops.** No data can resolve it. Examples are an unknown column, a missing parent, two edges with `drives: true` and two edges that write one column. A measurement that is absent also stops: it proves nothing.

**D6. A limit of the generator is not a conflict.** When a PK cannot hold `--num_rows`, the check of [ADR 0035](0035-pk-capacity-fk-bound-members.md) still stops the launch. A change of the model would not help there. Fewer rows would.

**The sample check P5 no longer stops a table that has a full measurement** (fix H2). P5 runs before P4, so a sample with half of its keys repeated ended the whole launch before `--on_model_conflict` was read. Its reasons are also false for a driven child, which does not draw its PK at random and does not use `--num_rows`. P5 now logs `preflight_pk_sample_stop_deferred`. It still stops a table without a measurement, such as a root, or a child whose parent is outside the launch. A sample never changes the model.

**D7. The launch gives back the model that it used.** It writes the corrected YAML next to the staged files of the job, with a comment that names the measurement. It also logs it as `model_adjustment_model`, because the log always survives. Paste it into `config/relationships/` to make the change permanent.

**D8. `--on_model_conflict` chooses what a conflict does.** Both values measure the same thing. They differ on one question: is a launch worth more than a declaration?

| Value | A repeat share that would pass the gate | A repeat share that would fail it |
| :-- | :-- | :-- |
| `adjust` (default) | the key stays; the few repeats count as `pk.duplicate` | the key is dropped, and the table generates |
| `stop` | the key stays | the launch stops and generates no table |

**D9. A child of an adjusted table is sized from the parent's distinct keys** (fix H3). The parent's rows would ask for children that the job cannot produce. On the launch above, one child would have been asked for 220,215 rows, and about 109,556 were possible. `validation_runs` would have shown a shortfall with no cause. `model_adjustment_descendant_rows` reports the smaller count. The [amendment](#amendment-2026-11-13--a-child-is-sized-off-its-driving-edges-key-set) makes this rule exact.

**D10. The launch measures the declared PK itself and compares it with the gate** (fix J).

D1 to D9 went live on 2026-09-13. The key of the first table was dropped, its child was sized correctly, and three tables generated. Then that child failed the gate at 0.2908 against 0.2, with 179,853 duplicates. Its PK had a second column outside the driving edge, so nothing had measured it. The sample had shown 47 duplicates in 10,000 rows. The driving edge alone repeats 0.6175 of the rows: one table, two column sets, two different shares.

- One `GROUP BY` counts the rows and the distinct key tuples. NULL counts as a value. A count over joined text would drop tuples with NULL, and understate the repeats of sparse columns.
- The result shares the cache of ADR 0036 D2. When the PK equals the driving edge, the fan-out already holds the answer, and no second query runs.
- **The gate is the limit, not zero.** A source with 0.4% of repeats must not lose its key. The DLQ takes those few rows. `preflight_pk_source_repeats` gives the share. The operator's own threshold decides.
- A source share `s` lands as `s / (1 + s)` at the gate, because the gate divides by valid and rejected rows. With a gate of 0.2, a source share of 0.25 is the limit. A comparison with `s` itself would drop the key at a share of 0.22, on a run that would pass.
- **The capacity check of ADR 0037 D6 now decides only when no measurement exists.** Capacity is an estimate. When it disagrees with a measurement that kept the key, the launch logs `preflight_pk_capacity_below_fanout` and does nothing else.

### Amendment (2026-11-13) — a child is sized off its driving edge's key set

A child follows the distinct values of the columns that it references. Those are the parent's PK only when the columns contain that PK. Otherwise the parent copied them from an owner further up.

A review of 2026-09-13 had recorded this as a known limit. In the case that it reproduced, a child with a wider edge got about half of its rows. A launch in November showed the opposite error, too many rows:

| Table | Rows | Role |
| :-- | --: | :-- |
| Root | 10,000,000 | owns the three columns |
| Its child, adjusted | 59,126,428, with 20,005,378 distinct PKs | copies the three columns |
| The grandchild, planned from the child's PKs | 713,173,103 | driven by the three columns, mean fan-out 35.6491 |
| The grandchild, planned from the owner | 356,491,000 | the correct plan |

The child's copies cannot hold more distinct values than the root has rows. b1 landed 12.6% of the plan and b2 37%. Both runs still read `PASSED`, because nothing compared the two numbers.

- [`run_pipeline.py::driving_key_bound`](../../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py) follows the columns to their owner. The bound is the smallest row count on that path.
- `model_adjustment_descendant_rows` then shows `key_set=inherited` and the owner.
- When the owner is not in the job, D9 applies as before.
- A table below 0.9 of its rows now logs `row_projection_shortfall` ([ADR 0039](0039-row-projection-before-the-graph.md)).
- [ADR 0046](0046-driving-key-candidate-keys.md) keeps the owner's copied columns distinct. The bound holds without it, because it counts landed rows.

## Consequences

- An adjusted run cannot look like a clean one. It logs a `MODEL ADJUSTED` banner, one `model_adjusted` WARNING per change, and `model_adjustment_repeat_share` at the end.
- **`validation_runs` needs five more nullable columns:** `excluded_blocker_rules`, `source_repeat_share`, `landing_repeat_share`, `repeat_share_delta` and `repeat_share_within_tolerance`. Add them before the run, or the load fails. A sixth, `repeat_share_note`, was removed with D10; a table that has it can keep it.
- **Cost:** one scan of the PK columns per driven child whose PK is not its driving edge, then the cache.
- An adjusted table does not measure `identity.unique`, because `streaming` counts whole rows and PKs only. Identity values are still new in each row, so this loses a report and not a guarantee. The `exact` mode would remove the very duplicates that the table must land.
- The change lasts for one launch. The next launch measures again, or reads the cache.
- FK integrity does not change. The sample of parent keys keeps the size that the declared PK asks for, which is the larger one. Children of the adjusted table use its distinct keys, or a repeated key would give children with the same PK.

## Alternatives

- **Stop:** one wrong line costs a whole launch, for a fact that the launch had already measured. It stays as `--on_model_conflict=stop`.
- **One row per parent key:** a table about half the size of its source, and more unique. A simple "drop the PK" would have done this silently (D2).
- **Add a column to complete the key:** the landing table does not have it, so the load would fail.
- **Let the sample decide:** it is too small to prove or disprove a key.
- **Adjust without a message:** the one dangerous option. The key would differ from its declaration, and no log would say so.
- **Edit the model file:** a run must not change its own input. The next launch would show a change that nobody made.

## Acceptance

- [x] Unit tests cover the adjustment, both values of the flag, the gate ratio, P5, the sizing and the emitted YAML (`test_model_adjustment.py`, `test_validation_core.py`, `test_driving_key_bound.py`).
- [x] On DirectRunner, two shapes copy their source (`test_fanout_adjusted_pk.py`). One lands 386 rows from 200 parent keys, with a repeat share of 0.4819 against 0.5000.
- [ ] On Dataflow, the five tables land together with D10, and the first adjusted table reads `repeat_share_within_tolerance = true`.

## References from the code

Comments cite §3 for D3, §5 for the tolerance of D4, and §6 for D6. They also name the later fixes:

| Name | Rule | In |
| :-- | :-- | :-- |
| H, H1 | An excluded rule leaves both sides of the gate ratio. | D3 |
| H2 | A full measurement goes before the sample check P5. | D6 |
| H3 | Children follow the distinct keys of an adjusted parent. | D9 |
| H4 | Two repeat shares are compared only over the same columns. | D4 |
| J | The declared PK is measured on the source. | D10 |
