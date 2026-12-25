---
name: reference-data
description: Recipe for the live BQ SELECT reference read + the canonical digest that captures which reference rows a job saw, for provenance. Load when working on `sdfb_beam/io/bq_sources.py`, `sdfb_beam/io/digest.py` or anything that consumes reference rows.
---

# Skill — reference data + provenance digest

**Every job reads its reference rows live, without a cache.** The digest records *which rows* it read, so you can trace a run after the table has changed.

## Read

The launcher reads the rows with the BigQuery client (`load_reference_rows` in `sdfb_beam/io/bq_sources.py`), not with `beam.io.ReadFromBigQuery`:

```sql
SELECT * FROM `<table>` AS ref
ORDER BY FARM_FINGERPRINT(TO_JSON_STRING(ref))
LIMIT <reference_rows_limit>
```

- The default is 10,000 rows (`sampling.reference_rows_limit`, `--reference_rows_limit`).
- **The `FARM_FINGERPRINT` order is mandatory.** A bare `LIMIT` returns one contiguous slice of storage. In the run of 2026-07-15, 51 % of the sample came from one load batch, and columns were classified wrongly.
- The order is deterministic: the same table contents give the same sample and the same `reference_digest`.
- **PII columns are NOT masked.** This was a DEV-only assumption. Decide on it before any PRD use.

## Canonical digest

```python
def compute_reference_digest(rows: Iterable[dict]) -> str:
    """SHA-256 of canonical-encoded reference rows.

    Sorting first makes the digest independent of the read order.
    """
    sorted_rows = sorted(
        rows,
        key=lambda r: json.dumps(r, sort_keys=True, default=str),
    )
    h = hashlib.sha256()
    for r in sorted_rows:
        h.update(json.dumps(r, sort_keys=True, default=str).encode())
    return h.hexdigest()
```

The digest lands in `validation_runs.reference_digest`, next to `reference_table`. The evaluator uses it to check that it draws the same sample.

## Trade-off of the live read

Two jobs see different reference rows when the table changed between them.

- **Compare digests before you compare scores.** With different reference rows, two fidelity scores are not comparable.
- **To reproduce a run**, check its digest first.
- **Tests use fixtures**, not a live read.

## Current implementation

| Concern | File | Tests |
|---|---|---|
| Driver-side BQ read (`SELECT … LIMIT N`) | `packages/sdfb-beam/src/sdfb_beam/io/bq_sources.py` | `tests/unit/io/test_bq_sources.py` |
| Canonical SHA-256 digest | `packages/sdfb-beam/src/sdfb_beam/io/digest.py` | covered via pipeline integration test |

ADR: [`docs/adr/0005-live-select-reference-data.md`](../../docs/adr/0005-live-select-reference-data.md).

## References

- `FARM_FINGERPRINT`: https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/hash_functions#farm_fingerprint
