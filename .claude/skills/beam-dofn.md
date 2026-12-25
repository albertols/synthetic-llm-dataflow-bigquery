---
name: beam-dofn
description: Recipe for writing and testing Beam DoFns in this project — lifecycle hooks, tagged outputs, side inputs, DLQ pattern, metrics, and the testing pattern with `TestPipeline`. Load when authoring or modifying anything in `sdfb_beam/dofns/`.
---

# Skill — writing a Beam DoFn

## Lifecycle hooks — when to use which

| Hook | Called | Use for |
|---|---|---|
| `__init__` | Pipeline build time (driver) | Args only. Must be picklable. **No model loading.** |
| `setup` | Once per DoFn instance, several times in one process | Loading models, embedding indexes, BQ clients. Heavy init. `GenerateRecordsDoFn` shares one engine per process (`_acquire_shared_engine`). |
| `start_bundle` | Once per bundle | Light per-bundle state. Usually a no-op. |
| `process` | Per element | Pure per-element work. **NO heavy init here.** |
| `finish_bundle` | Once per bundle | Flushing buffers. |
| `teardown` | Once per DoFn instance, best effort | Releasing GPU memory, closing connections. |

**Anti-pattern:** building the LLM client in `process()`. Always `setup()`.

REF: https://beam.apache.org/documentation/programming-guide/#parallel-processing

## Tagged outputs for DLQ

```python
class ValidateRecordDoFn(beam.DoFn):
    def process(self, record):
        try:
            yield GeneratedRecord.model_validate(record)
        except ValidationError as e:
            yield beam.pvalue.TaggedOutput("invalid", {
                "raw_record": record,
                "error_type": "pydantic",
                "error_detail": e.errors(),
                "rule_id": "schema.types",     # the key the BLOCKER gate counts by
                "stage": "pre_write",
            })
```

Then in the pipeline:
```python
result = pcoll | beam.ParDo(ValidateRecordDoFn()).with_outputs("invalid", main="main")
valid, invalid = result.main, result.invalid
```

Three tags in this project, and all of them flatten into the DLQ table:

| Tag | Emitted by |
|---|---|
| `invalid` | `ValidateRecordDoFn`, `PanderaValidateBatchDoFn`, `EnforceFkIntegrityDoFn` |
| `failed` | `GenerateRecordsDoFn`: an engine failure, or a child without a parent key |
| `duplicates` | `EnforceUniqueness`: repeated rows, identity values and primary keys |

REF: https://beam.apache.org/documentation/programming-guide/#additional-outputs

## Side inputs

The schema and the reference rows are **not** side inputs. The launcher reads them and hands them to the DoFn in `GenerationContext`. Side inputs do two jobs here:

- **Data:** the landed parent keys (`fk_side`, `AsSingleton`) and the duplicate groups of `EnforceUniqueness` (`AsDict`).
- **Order:** an `AsList` or `AsIter` input that the DoFn never reads. It makes generation wait for the pools or the fitted adapters, and the BLOCKER gate wait for the load jobs.

Treat a side input as broadcast and read-only.

## Metrics

```python
from apache_beam.metrics import Metrics

class GenerateRecordsDoFn(beam.DoFn):
    def __init__(self, ...):
        self.yielded = Metrics.counter("generation", "yielded")
        self.failed = Metrics.counter("generation", "failed")
        self.latency_dist = Metrics.distribution("generation", "batch_msec")
```

These surface in Cloud Monitoring with no extra wiring.

REF: https://beam.apache.org/documentation/programming-guide/#metrics

## Testing pattern

For every DoFn:
1. **Direct call test** — invoke `process()` directly with a fake element:
   ```python
   def test_validate_record_rejects_bad_type():
       out = list(ValidateRecordDoFn().process({"id": "not-an-int"}))
       assert all(isinstance(x, beam.pvalue.TaggedOutput) for x in out)
   ```
2. **TestPipeline test** — full DAG with `assert_that`:
   ```python
   from apache_beam.testing.test_pipeline import TestPipeline
   from apache_beam.testing.util import assert_that, equal_to

   with TestPipeline() as p:
       out = (p | beam.Create([...]) | beam.ParDo(MyDoFn()))
       assert_that(out, equal_to([...]))
   ```

Mark integration tests `@pytest.mark.integration`. They run with `DirectRunner` on the laptop.

## Current implementation

| DoFn | File | Tests |
|---|---|---|
| `GenerateRecordsDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/generate.py` | `tests/unit/dofns/test_generate*.py` |
| `ValidateRecordDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/validate_record.py` | `tests/unit/dofns/test_validate_record.py` |
| `PanderaValidateBatchDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/pandera_batch.py` | `tests/unit/dofns/test_pandera_batch.py` |
| `EnforceUniqueness` (transform) | `packages/sdfb-beam/src/sdfb_beam/dofns/uniqueness.py` | `tests/unit/dofns/test_uniqueness_*.py` |
| `EnforceFkIntegrityDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/fk_integrity.py` | `tests/unit/dofns/test_fk_integrity.py` |
| `BuildFreeTextPoolsDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/pools.py` | `tests/unit/pools/` |
| `FitAdapterDoFn` (b5 only) | `packages/sdfb-beam/src/sdfb_beam/dofns/adapters.py` | `tests/unit/nemo/` |
| `TruncateEmptyLandingDoFn` | `packages/sdfb-beam/src/sdfb_beam/dofns/empty_landing.py` | `tests/unit/test_no_rows_gate.py` |

Pipeline composition: `packages/sdfb-beam/src/sdfb_beam/pipeline.py`. End-to-end DirectRunner test: `packages/sdfb-tests/tests/integration/test_pipeline_end_to_end.py`.

## References

- Beam programming guide: https://beam.apache.org/documentation/programming-guide/
- DLQ pattern: https://beam.apache.org/documentation/patterns/bigqueryio/
- Testing: https://beam.apache.org/documentation/pipelines/test-your-pipeline/