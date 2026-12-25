# ADR 0031 — A foreign key is drawn as one whole tuple of its parent

**Status:** ACCEPTED (2026-08-23). On Dataflow: 0 orphans in 10M child rows ([ADR 0033](0033-pool-ladder-integrity-at-scale.md)).
**Supersedes:** the per-column FK pools of [ADR 0021](0021-relational-contract-in-descriptions.md) and [ADR 0030](0030-single-job-relational-generation.md) D2.
**Amended by:** [ADR 0032](0032-relationships-as-config.md) (D5) · [ADR 0035](0035-pk-capacity-fk-bound-members.md) (D6) · [ADR 0036](0036-parent-driven-fanout-generation.md) and [ADR 0037](0037-multi-parent-children.md) (which edges use a pool).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0031-joint-fk-key-draws.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-23-referential-integrity-joint-fk-draws.md), both at v0.14.0

## Context

A composite foreign key (FK) is valid only as a whole tuple. The first pools drew each column on its own, which builds combinations that the parent never held.

The first two-table job (2026-08-23, 1M rows per table) looked clean: an empty DLQ, unique primary keys and good column shares. Yet 817,627 of its 1,000,000 child rows had no parent, and it read `PASSED`. No rule measured referential integrity, so neither of two causes was visible:

1. **The edge was documented only.** It still grouped both tables into one job of 49 minutes, and nothing enforced it. The only sign was a WARNING after the graph was built.
2. **Enforcement would have been worse.** The parent has 1,000,000 keys, and its three columns hold 1, 1,664 and 22,345 values. A draw per column finds a real key in at most 2.69% of the rows.

![Without enforcement, 81.8% of child rows had no parent. Per-column pools orphan at least 97.3%, joint tuples none.](../designs/assets/fk-orphan-rate.png)

*Draws per column are worse than no enforcement. An orphan is a child row whose FK tuple no parent row holds. The hatched bar is derived, not measured (`make_fk_integrity_figures.py::fig_orphan_rate`).*

## Decision

**D1. The tuple is the unit of the draw.** A pool holds whole parent key tuples. They come from a side input (parent in the same job) or from BigQuery (landed parent). Both engines draw one tuple per row and edge, with the same code: [`fk_keys.py::FkKeyPool`](../../packages/sdfb-core/src/sdfb_core/engines/fk_keys.py).

**D2. The draw keeps the child's column shares.** [Iterative proportional fitting](https://doi.org/10.1214/aoms/1177731829) weights the tuples until each column matches the shares in the child sample. A [Good–Turing floor](https://doi.org/10.1093/biomet/40.3-4.237) keeps a parent value reachable when the child sample lacks it. Without shared values, the draw is uniform.

![Fitted weights bring each FK column close to the child's own shares](../designs/assets/fk-marginal-fit.png)

*A concept case, not a run: the distance to the target falls from 0.477 (uniform) to 0.013 (fitted) (`make_fk_integrity_figures.py`).*

**D3. A NULL reference stays NULL.** A NULL FK means "no parent" (SQL `MATCH SIMPLE`). The draw repeats the child's NULL rate and sets the whole tuple to NULL. A row with a partial NULL counts as NULL too, because that is the usual case. The first pools allowed no NULL, which invented relationships and changed the NULL rate. A pool leaves out parent keys that contain a NULL, because SQL equality never matches one.

**D4. The rule `fk.orphan` measures the result.** [`EnforceFkIntegrityDoFn`](../../packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py) compares each row with the same pool and sends an orphan to the DLQ. An orphan means a generator defect. That is the purpose of the rule: "0 orphans" becomes a measured fact of each run, not a claim about the code. A table without an enforced edge keeps its DAG.

> **`fk.orphan` does not count as a blocker today.** [`thresholds.yml`](../../config/thresholds.yml) declares it a BLOCKER, but `BLOCKER_RULE_IDS` in [`summary.py`](../../packages/sdfb-core/src/sdfb_core/validation/summary.py) lacks it. Read its count in `validation_runs.dlq_by_rule`.

**D5. The launch says what it will enforce, before it uses a GPU.** The `relationship_model` card marks each edge as enforced or documented. It is a WARNING when a table has documented edges only. The first form also printed the edit that would enforce such an edge. ADR 0032 replaced it with the card.

**D6. A cut pool is never silent.** A child cannot reference more distinct parents than its pool holds. The first limit was 100,000 keys, and a larger parent was cut without a message. The launch now says so with `fk_key_pool_capped` (parent in the job) or `fk_pool_loaded capped=` (landed parent).

## Consequences

- An edge may reference any parent columns, not only the primary key.
- A pool and its check now cover `independent` and `external` edges only. Other roles copy or join the key (ADR 0037).
- FK columns skip the per-column samplers and the LLM. Before, they were sampled and then overwritten.
- An empty pool stops the run.
- **Cost on a laptop:** 4.7 s to fit 100k keys of 3 columns, once per engine, and 1.1 s to draw 1M rows. A pool build takes about 400 s.
- The edge of the first run needed one change in its model before anything was enforced. The next runs had it, and landed 0 orphans at 1M and 10M rows (ADR 0033).

## Alternatives

- **Repair join after generation:** it shuffles the whole child, then makes the same draw later and at a higher cost.
- **Redraw a column until the tuple exists:** about 37 draws per row, and it distorts the shares.
- **Uniform draw of tuples:** the simplest correct draw, but it loses the column shares of [ADR 0025](0025-marginal-fidelity-by-construction.md) (0.477 against 0.013 above).
- **Product of the column shares:** a value in many parent tuples collects too much weight. In a worked case, a 70% share landed at 84%.
- **A larger pool:** 5M tuples are hundreds of MB per worker. ADR 0035 later raised the limit per edge, up to a ceiling.
- **A co-partitioned join (§6 of the design doc):** no cap, one shuffle of the child. It is not built for pools. ADR 0036 found another way for the edge that drives a child.
- **Do not group tables that share documented edges only:** it would have saved the parent of the first run. It also reverses ADR 0029, where a launch of one member means the whole model. D5 shows the cost instead.
