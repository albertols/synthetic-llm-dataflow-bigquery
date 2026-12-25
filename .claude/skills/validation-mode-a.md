---
name: validation-mode-a
description: Recipe for the in-pipeline (Mode A) validation stack — four lines of defense (Pydantic per-record, Pandera per-batch, uniqueness, referential integrity), DLQ schema, fail-fast thresholds. Load when working on `sdfb_beam/dofns/validate_*`, `pandera_*`, or the DLQ write.
---

# Skill — Mode A in-pipeline validation

**Mode A runs INSIDE the Beam DAG, BEFORE `WriteToBigQuery`.** It has four lines of defense, and each sends its rejects to the DLQ.

## Line 1 — per-record Pydantic

`ValidateRecordDoFn` (see `beam-dofn.md`). Tags `invalid` for any Pydantic `ValidationError`. Cheap, runs on every record.

The record model is the **source** contract, and the landing table may type a column differently. Two load-safety rules (`error_type="load_safety"`) catch values that the source contract accepts and the FILE_LOADS job would reject. **One such row fails the whole load, and the whole job:**

| rule_id | Severity | Catches |
|---|---|---|
| `schema.non_finite` | (undeclared) | a NaN / ±Infinity float (`json.dumps` writes invalid JSON) |
| `schema.landing_type` | BLOCKER | text that BigQuery's JSON load cannot read as the landing type (`'2847-46-81'` into DATE). It covers a STRING source column that lands as DATE, DATETIME, TIMESTAMP, TIME, INT64, NUMERIC, BIGNUMERIC, FLOAT64 or BOOL. `error_detail` lists each failing column with `source_type`, `landing_type`, `value`, `reason` |

The landing schema comes from `resolve_schemas` (`PipelineConfig.landing_schema`). **When the landing table is absent or unreachable, `schema.landing_type` checks nothing.** Parsing lives in `sdfb_core/validation/landing_type.py`. It rejects only what the load cannot read: where BigQuery is lenient or undocumented, the value passes.

REF: https://docs.pydantic.dev/latest/

## Line 2 — per-batch Pandera

`PanderaValidateBatchDoFn`. Batches built by `beam.BatchElements(min_batch_size=1000, max_batch_size=10000)`. The Pandera schema is **derived from the same Pydantic model** via `sdfb_beam/codegen/derive_pandera.py` — one source of truth, no drift.

```python
self.schema.validate(df, lazy=True)  # collect-all-failures
```

Failing rows go to the DLQ with `error_type="pandera"` (`schema.batch`, or `schema.column` when a whole column fails its type). Passing rows continue.

## Lines 3 and 4 — uniqueness and referential integrity

Line 3, `EnforceUniqueness`, diverts repeated rows, identity values and primary keys. Line 4, `EnforceFkIntegrityDoFn`, diverts a child whose parent key did not land.

| `rule_id` | `error_type` | Counts toward the BLOCKER gate |
|---|---|---|
| `row.duplicate`, `identity.unique`, `pk.duplicate` | `uniqueness` | yes |
| `fk.orphan`, `fk.unmatched` | `referential_integrity` | no |

## The load itself has no DLQ

**The pipeline does not read `WriteToBigQuery(...).failed_rows`.** `FILE_LOADS` rejects a whole load, not one row, so a bad value must be caught by the lines above. That is why the `load_safety` rules exist.

REF: https://beam.apache.org/documentation/patterns/bigqueryio/

## DLQ table schema (`{project}.synthetic_data_quality.dlq`)

Partitioned by DAY on `dlq_inserted_at`. The schema file is `config/bq_schema/synthetic_data_quality/dlq.schema.json`.

| Column | Type | Notes |
|---|---|---|
| `dlq_inserted_at` | TIMESTAMP | partition key |
| `run_id` | STRING | links to `validation_runs` |
| `raw_record` | STRING | the rejected payload, as JSON text |
| `error_type` | STRING | `pydantic` / `load_safety` / `pandera` / `uniqueness` / `referential_integrity` / `engine` |
| `error_detail` | STRING | the structured error, as JSON text |
| `rule_id` | STRING | the rule, as in `config/thresholds.yml` |
| `pipeline_step` | STRING | which DoFn produced the rejection |
| `stage` | STRING | `pre_write`, or `pre_generate` for `fk.unmatched` |

## Failing the job (BLOCKER gate)

The gate raises `BlockerThresholdExceeded`, and Dataflow marks the job FAILED, when the share of rows that fail a BLOCKER rule passes `blocker_failure_ratio` in `config/thresholds.yml`.

- The rules that count are `BLOCKER_RULE_IDS` in `sdfb_core/validation/summary.py`. A new BLOCKER rule needs an entry there too.
- An `engine_failure` counts with the size of the batch it lost.
- `TableLandedNoRows` fails the job when a table lands none of its rows.
- A rule below BLOCKER never fails the job.

## What does not belong here

**Statistical comparison with the source is not Mode A.** It is the job of `packages/sdfb-evaluation` (ADR 0041), which runs after the landing. Do not add GX, Soda, SDMetrics or Evidently to Mode A files. If a request reaches for those, push back and confirm the scope first.

## Current implementation

| Line of defense | File | Tests |
|---|---|---|
| Per-record Pydantic | `packages/sdfb-beam/src/sdfb_beam/dofns/validate_record.py` | `tests/unit/dofns/test_validate_record.py`, `test_validate_load_safety.py`, `test_validate_landing_type.py` |
| Per-batch Pandera | `packages/sdfb-beam/src/sdfb_beam/dofns/pandera_batch.py` | `tests/unit/dofns/test_pandera_batch.py` |
| Uniqueness | `packages/sdfb-beam/src/sdfb_beam/dofns/uniqueness.py` | `tests/unit/dofns/test_uniqueness_*.py` |
| Referential integrity | `packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py` | `tests/unit/dofns/test_fk_integrity.py` |
| BLOCKER gate | `_BlockerGateDoFn` in `packages/sdfb-beam/src/sdfb_beam/pipeline.py` | `tests/integration/test_validation_runs.py` |

Thresholds per environment and `rule_id` are in `config/thresholds.yml`, which the launcher reads at job start (`resolve_thresholds`).

## References

- Pandera: https://pandera.readthedocs.io/en/stable/
- Pandera lazy validation: https://pandera.readthedocs.io/en/stable/lazy_validation.html
