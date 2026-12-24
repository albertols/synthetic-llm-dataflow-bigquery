# ADR 0038 — When the source disproves a declared primary key, the launch drops the key, says so and continues

**Status:** ACCEPTED (2026-09-14). On Dataflow: launch `2026-09-13_06_10_16-12600311608685394436` for D1 to D9. Its result led to D10.
**Amends:** [ADR 0036](0036-parent-driven-fanout-generation.md) D6 · [ADR 0037](0037-multi-parent-children.md) D6.
**Keeps:** [ADR 0032](0032-relationships-as-config.md). The run never edits the model file.
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0038-measured-conflicts-adjust-the-model.md) at v0.14.0

## Context

On 2026-09-12, a launch of five tables stopped and generated nothing. The model declared a primary key (PK) that the source repeats: 583,134 distinct keys in 1,172,025 rows, so 50.25% of the rows repeat a key. The declaration was wrong, and the measurement was right. The reference sample could not see it: it had 40 duplicates in 10,000 rows.

## Decision

**D1. The source decides what the data is.** When a measurement of the full source disproves a `pk:`, the launch drops that key from the model of this run. It announces the change and continues.

**D2. Nothing else about the table changes.** The fan-out, the driving edge and the FK draw stay as measured. The landing table therefore repeats keys like the source. The payload gets `exact_cells: false`. Without that, each parent key would give one row only.

**D3. The run still counts duplicates of the dropped key, but they do not block.** The table runs in `streaming` mode, so no row is removed. `validation_runs.excluded_blocker_rules` names the excluded rule. The rule leaves both sides of the gate ratio. Each other rule and each other table block as before.

**D4. The run proves that the copy is faithful.** It writes the repeat share of the source and of the landing table, over the same columns. The tolerance is ±0.05 (`guardrails.repeat_share_tolerance`).

> repeat share = 1 − distinct keys ÷ rows

**D5. A model that contradicts itself always stops.** Examples are an unknown column, a missing parent, two edges with `drives: true` and two edges that write one column. A measurement that is absent also stops.

**D6. A limit of the generator is not a conflict.** When a PK cannot hold `--num_rows`, the check of [ADR 0035](0035-pk-capacity-fk-bound-members.md) still stops the launch. The sample check P5 no longer stops a table that has a full measurement. It logs `preflight_pk_sample_stop_deferred`. A sample never changes the model.

**D7. The launch gives back the model that it used.** It writes the corrected YAML next to the staged files of the job, and logs it as `model_adjustment_model`. Paste it into `config/relationships/` to make the change permanent.

**D8. `--on_model_conflict` chooses what a conflict does.** Both values measure the same thing.

| Value | A repeat share that would pass the gate | A repeat share that would fail it |
| :-- | :-- | :-- |
| `adjust` (default) | the key stays; the few repeats count as `pk.duplicate` | the key is dropped, and the table generates |
| `stop` | the key stays | the launch stops and generates no table |

**D9. A child of an adjusted table is sized from the parent's distinct keys.** The parent's rows would ask for children that the job cannot produce. `model_adjustment_descendant_rows` reports the smaller count. The [amendment](#amendment-2026-11-13--a-child-is-sized-off-its-driving-edges-key-set) makes this rule exact.

**D10. The launch measures the declared PK itself and compares it with the gate.**

- One `GROUP BY` counts the rows and the distinct key tuples. NULL counts as a value. The result shares the cache of ADR 0036 D2.
- When the PK equals the driving edge, the fan-out already holds the answer, and no second query runs.
- A source share `s` lands as `s / (1 + s)` at the gate, because the gate divides by valid and rejected rows. With a gate of 0.2, the limit is a source share of 0.25.
- The capacity check of ADR 0037 D6 now decides only when no measurement exists.

D10 exists because the measured edge is not the key. On the launch above, one driving edge repeated 0.6175 of the rows. The declared PK of the same table failed the gate at 0.2908.

### Amendment (2026-11-13) — a child is sized off its driving edge's key set

A child follows the distinct values of the columns that it references. Those are the parent's PK only when the columns contain that PK. Otherwise the parent copied them from an owner further up.

- [`run_pipeline.py::driving_key_bound`](../../packages/sdfb-beam/src/sdfb_beam/cli/run_pipeline.py) follows the columns to their owner. The bound is the smallest row count on that path.
- `model_adjustment_descendant_rows` then shows `key_set=inherited` and the owner.
- When the owner is not in the job, D9 applies as before.

One launch planned 713,173,103 rows without this rule. The owner had 10M rows, so the correct plan was 356,491,000.

## Consequences

- An adjusted run cannot look like a clean one. It logs a `MODEL ADJUSTED` banner, one `model_adjusted` WARNING per change, and `model_adjustment_repeat_share` at the end.
- **`validation_runs` needs five more nullable columns:** `excluded_blocker_rules`, `source_repeat_share`, `landing_repeat_share`, `repeat_share_delta` and `repeat_share_within_tolerance`. Add them before the run, or the load fails.
- An adjusted table does not measure `identity.unique`.
- The change lasts for one launch. The next launch measures again, or reads the cache.
- FK integrity does not change. Children of the adjusted table use its distinct keys.

## Alternatives

- **Stop:** one wrong line costs a whole launch. It stays as `--on_model_conflict=stop`.
- **One row per parent key:** a smaller table, more unique than its source.
- **Add a column to complete the key:** the landing table does not have it.
- **Let the sample decide:** it is too small to prove or disprove a key.
- **Adjust without a message:** the key would differ from its declaration, and no log would say so.
- **Edit the model file:** a run must not change its own input.

## References from the code

Comments cite §3 for D3, §5 for the tolerance of D4, and §6 for D6. They also name the later fixes:

| Name | Rule | In |
| :-- | :-- | :-- |
| H, H1 | An excluded rule leaves both sides of the gate ratio. | D3 |
| H2 | A full measurement goes before the sample check P5. | D6 |
| H3 | Children follow the distinct keys of an adjusted parent. | D9 |
| H4 | Two repeat shares are compared only over the same columns. | D4 |
| J | The declared PK is measured on the source. | D10 |
