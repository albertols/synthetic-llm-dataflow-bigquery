---
name: ddl-codegen
description: Recipe for the Pydantic ↔ Pandera ↔ BigQuery DDL codegen chain. One source of truth (Pydantic); Pandera and BQ DDL are derived. Load when working on `sdfb_core/contracts/`, `sdfb_core/codegen/`, or anything touching schema derivation.
---

# Skill — DDL codegen

The extractor (`scripts/extract_ddl.py`) writes `_ddl.json`, which feeds a Pydantic model. Pandera schemas and BigQuery DDL are **derived** from that model, never written by hand, so the validation layers cannot drift apart.

```
_ddl.json (BQ INFORMATION_SCHEMA dump)
    │
    ▼
TableSchema (Pydantic — sdfb_core/contracts/schema.py)
    │
    ├──> dynamic GeneratedRecord model (pydantic.create_model) ─> ValidateRecordDoFn
    │
    ├──> Pandera DataFrameSchema (sdfb_beam/codegen/derive_pandera.py) ─> PanderaValidateBatchDoFn
    │
    └──> BigQuery TableSchema dict (sdfb_core/codegen/derive_bq_ddl.py) ─> WriteToBigQuery(schema=...)
```

## BQ → Pydantic type map

| BQ type | Pydantic type | Notes |
|---|---|---|
| `STRING` | `str` | If `max_length` known, add `StringConstraints` |
| `INTEGER` / `INT64` | `int` | |
| `FLOAT` / `FLOAT64` | `float` | |
| `BOOLEAN` / `BOOL` | `bool` | |
| `NUMERIC` | `Decimal` | precision/scale enforced via constraints |
| `BIGNUMERIC` | `Decimal` | |
| `DATE` | `date` | |
| `DATETIME` | `datetime` (naive) | |
| `TIMESTAMP` | `datetime` (UTC) | |
| `TIME` | `time` | |
| `BYTES` | `bytes` | |
| `JSON` | `dict[str, Any]` | |
| `STRUCT<...>` | nested Pydantic model | recurse |
| `ARRAY<T>` | `list[T]` | preserve element mode |

Mode handling:
- `REQUIRED` → no default, `None` not allowed.
- `NULLABLE` → `T | None`, default `None`.
- `REPEATED` → `list[T]`, default `[]`.

REF: https://docs.cloud.google.com/bigquery/docs/schemas#creating_a_JSON_schema_file

## Primary keys

`_ddl.json["primary_keys"]` becomes:
1. A `model_validator(mode="after")` on `GeneratedRecord` that enforces the PK is set (non-null on all PK columns).
2. A `unique` check on the PK columns in the Pandera batch validator (enforces uniqueness across the batch).
3. The PK columns are NOT clustered by in the landing table (clustering is independent and column-cardinality-driven).

REF: https://docs.cloud.google.com/bigquery/docs/primary-foreign-keys

## Tests every codegen function must pass

In `packages/sdfb-tests/tests/unit/codegen/`:

1. **Round-trip** — `bq_ddl → Pydantic → bq_ddl` is identity (modulo description normalization).
2. **Pandera ⊇ Pydantic** — the Pandera-derived schema's failure set is a superset of the Pydantic model's failure set on a `hypothesis`-generated fuzz corpus.
3. **Nested structs** — a `STRUCT` of `ARRAY` of `STRUCT` round-trips correctly.
4. **All BQ types** — every type in the map above has a positive and negative test case.

## Which side is the source of truth

At runtime `_ddl.json` says which tables and columns exist, and the Pydantic model is regenerated from it. Every other schema comes from the Pydantic model. **Never hand-edit the derived Pandera or BigQuery DDL.**

## Current implementation

| Concern | File | Tests |
|---|---|---|
| `TableSchema` / `FieldSchema` Pydantic models | `packages/sdfb-core/src/sdfb_core/contracts/schema.py` | `tests/unit/codegen/test_schema_validation.py` |
| `GeneratedRecord` marker base | `packages/sdfb-core/src/sdfb_core/contracts/record.py` | `tests/unit/codegen/test_derive_pydantic.py` |
| BQ ↔ Python type map | `packages/sdfb-core/src/sdfb_core/codegen/types.py` | — |
| `derive_record_model()` | `packages/sdfb-core/src/sdfb_core/codegen/derive_pydantic.py` | `tests/unit/codegen/test_derive_pydantic.py` |
| `derive_bq_schema()` | `packages/sdfb-core/src/sdfb_core/codegen/derive_bq_ddl.py` | `tests/unit/codegen/test_derive_bq_ddl.py`, `test_round_trip.py` |
| `derive_pandera_schema()` | `packages/sdfb-beam/src/sdfb_beam/codegen/derive_pandera.py` | `tests/unit/codegen/test_derive_pandera.py` |
| DDL extractor (BQ → `_ddl.json`) | `packages/sdfb-beam/src/sdfb_beam/ddl/` | `tests/unit/ddl/test_extractor.py` |

Property test wiring the chain together: `tests/unit/codegen/test_property_pydantic.py` (hypothesis-generated records pass the derived Pydantic model on `customers` and `orders` fixtures).

## References

- Pydantic v2 dynamic models: https://docs.pydantic.dev/latest/concepts/models/#dynamic-model-creation
- Pandera DataFrameSchema: https://pandera.readthedocs.io/en/stable/
