# ADR 0031 — A foreign key is drawn as one whole tuple of its parent

**Status:** ACCEPTED (2026-08-23). On Dataflow: 0 orphans in 10M child rows ([ADR 0033](0033-pool-ladder-integrity-at-scale.md)).
**Supersedes:** the per-column FK pools of [ADR 0021](0021-relational-contract-in-descriptions.md) and [ADR 0030](0030-single-job-relational-generation.md) D2.
**Amended by:** [ADR 0032](0032-relationships-as-config.md) (D5) · [ADR 0035](0035-pk-capacity-fk-bound-members.md) (D6) · [ADR 0036](0036-parent-driven-fanout-generation.md) and [ADR 0037](0037-multi-parent-children.md) (which edges use a pool).
**More:** [full text](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0031-joint-fk-key-draws.md) · [design doc](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-23-referential-integrity-joint-fk-draws.md), both at v0.14.0

## Context

A composite foreign key (FK) is valid only as a whole tuple. The first pools drew each column on its own, which builds combinations that the parent never held.

![Without enforcement, 81.8% of child rows had no parent. Per-column pools orphan at least 97.3%, joint tuples none.](../designs/assets/fk-orphan-rate.png)

*Draws per column are worse than no enforcement. An orphan is a child row whose FK tuple no parent row holds. The hatched bar is derived, not measured (`make_fk_integrity_figures.py::fig_orphan_rate`).*

The first bar is a run of 2026-08-23: 817,627 orphans in 1,000,000 child rows. The run still read `PASSED`. Its edge was documented only, and no rule measured referential integrity.

## Decision

**D1. The tuple is the unit of the draw.** A pool holds whole parent key tuples. They come from a side input (parent in the same job) or from BigQuery (landed parent). Both engines draw one tuple per row and edge, in [`fk_keys.py::FkKeyPool`](../../packages/sdfb-core/src/sdfb_core/engines/fk_keys.py).

**D2. The draw keeps the child's column shares.** [Iterative proportional fitting](https://doi.org/10.1214/aoms/1177731829) weights the tuples until each column matches the shares in the child sample. A [Good–Turing floor](https://doi.org/10.1093/biomet/40.3-4.237) keeps a parent value reachable when the child sample lacks it. Without shared values, the draw is uniform.

![Fitted weights bring each FK column close to the child's own shares](../designs/assets/fk-marginal-fit.png)

*A concept case, not a run: the distance to the target falls from 0.477 (uniform) to 0.013 (fitted) (`make_fk_integrity_figures.py`).*

**D3. A NULL reference stays NULL.** A NULL FK means "no parent" (SQL `MATCH SIMPLE`). The draw repeats the child's NULL rate and sets the whole tuple to NULL. A pool leaves out parent keys that contain a NULL.

**D4. The rule `fk.orphan` measures the result.** [`EnforceFkIntegrityDoFn`](../../packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py) compares each row with the same pool and sends an orphan to the DLQ. An orphan means a generator defect.

> **`fk.orphan` does not count as a blocker today.** [`thresholds.yml`](../../config/thresholds.yml) declares it a BLOCKER, but `BLOCKER_RULE_IDS` in [`summary.py`](../../packages/sdfb-core/src/sdfb_core/validation/summary.py) lacks it. Read its count in `validation_runs.dlq_by_rule`.

**D5. The launch says what it will enforce, before it uses a GPU.** The `relationship_model` card marks each edge as enforced or documented. It is a WARNING when a table has documented edges only.

**D6. A cut pool is never silent.** A child cannot reference more distinct parents than its pool holds. The launch says so with `fk_key_pool_capped` (parent in the job) or `fk_pool_loaded capped=` (landed parent).

## Consequences

- An edge may reference any parent columns, not only the primary key.
- A pool and its check now cover `independent` and `external` edges only. Other roles copy or join the key (ADR 0037).
- FK columns skip the per-column samplers and the LLM.
- An empty pool stops the run.
- **Cost on a laptop:** 4.7 s to fit 100k keys of 3 columns, once per engine, and 1.1 s to draw 1M rows.

## Alternatives

- **Repair join after generation:** it shuffles the whole child, then makes the same draw.
- **Redraw a column until the tuple exists:** about 37 draws per row, and it distorts the shares.
- **Uniform draw of tuples:** correct keys, but it loses the column shares of [ADR 0025](0025-marginal-fidelity-by-construction.md).
- **Product of the column shares:** a value in many parent tuples collects too much weight. In a worked case, a 70% share landed at 84%.
- **A larger pool:** 5M tuples are hundreds of MB per worker.
- **A co-partitioned join (§6 of the design doc):** no cap, one shuffle of the child. It is not built for pools.
