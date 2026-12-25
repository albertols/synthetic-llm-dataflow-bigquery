# `b4_great` — a fine-tuned language model writes whole rows

**Offered on the local loop only.** The decision, the alternatives, the measurements and the Dataflow design are in [ADR 0053](../../../../../../docs/adr/0053-b4-language-model-row-writer.md).

This is the GReaT method ([Borisov et al., ICLR 2023](https://arxiv.org/abs/2210.06280)) in this repository's own code. It uses `transformers` and `torch` from the `embedding` extra, and no other dependency.

![In setup the engine chooses columns, writes the reference rows as sentences and fine-tunes a local base model; each batch then samples sentences, draws refused ones again, and merges the model's columns with those of b2_library](../../../../../../docs/assets/diagrams/b4-row-model.svg)

| File | What it holds |
| :-- | :-- |
| `serialise.py` | `plan_columns` (the columns that the model can write), `encode_row`, `parse_sentence`, and one `ColumnCodec` per column. Pure Python |
| `model.py` | `RowModel`: `load` from a local directory (offline, safetensors), `fit` (capped in steps and seconds), `sample`. It imports `torch` and `transformers` inside its functions |
| `engine.py` | `B4GreatEngine(B2LibraryEngine)`: `b2_library` generates the rows, and the model's values go over the columns that it writes |

## Run it

```bash
scripts/local/bootstrap_macos.sh --great_weights       # once: distilgpt2 into models/distilgpt2/v1, and the embedding extra
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --engine b4_great --config config/generator.local.great.example.yaml
```

`great.base_model_uri` must name an existing local directory. An empty value or a hub name stops the launch in `setup()`.

## What the model writes

The model writes the columns that `b2_library` would sample from a distribution: categories, numbers, dates and times.

`b2_library`'s own code writes everything else:

- keys, identity columns, foreign-key tuples and a driven child's columns
- free text (the model pool) and shaped identifiers
- constants, nested columns and REPEATED columns
- the columns past `great.max_columns` or past 0.8 of the model's context, in schema order
- a column whose name or values a sentence cannot carry

Each sampled sentence is checked against the schema field and the `b2_library` profile of its columns. The first failure refuses the whole sentence:

| Reason | The sentence |
| :-- | :-- |
| `truncated` | did not end inside its token budget |
| `no_separator` | has a part with no ` is ` |
| `unknown_column`, `duplicate_column`, `missing_column` | names a column that the model does not write, writes one twice, or leaves one out |
| `null:<column>` | writes `None` in a column that is not NULLABLE |
| `type:<column>` | writes text that is not a value of the column's type |
| `domain:<column>` | writes a category that the reference rows do not hold |
| `range:<column>` | writes a number or an instant outside the observed range |

A refused row is drawn again, at most four sentences per row asked for. What is still missing is not emitted, so the batch is short.

## Milestones

```
SDFB_MILESTONE name=great_columns_fallback columns=due_on count=1 note='…' reasons='{"due_on":"over_context"}'
SDFB_MILESTONE name=great_fitted columns=5 context=1024 device=cpu loss=0.542 loss_first=5.861 max_row_tokens=32 model_columns=carrier,zone,parcels,fee,due_on rows=400 rows_skipped=0 seconds=75.5 steps=107 stopped_by=wall_clock tokens_per_row=31.8
SDFB_MILESTONE name=great_sampled drawn=132 reasons='{"duplicate_column":21,"missing_column":5,…}' rejected=31 requested=100 short=0 valid=101
```

*The fitted line is ADR 0053's smoke check on invented rows, not a measurement.*

| Milestone | When | Read it for |
| :-- | :-- | :-- |
| `great_columns_fallback` (WARNING) | setup, when `b2_library` takes a column that the model could have written | which columns and why: `over_max_columns`, `over_context`, `unserialisable_name`, `unserialisable_values`, `no_encodable_row` |
| `great_fitted` | setup, once per process and table | `steps`, `seconds`, `stopped_by` (`steps` or `wall_clock`), `loss`, `tokens_per_row`, `device`. `columns=0`: no model was fitted, and the rows are `b2_library`'s |
| `great_sampled` | every request | `drawn`, `valid`, `rejected` and `reasons`. `short` above zero (WARNING) is rows that the launch will not land |
| `great_rows_refused` (WARNING) | the record model refused a parsed row | it should not happen, and the row is not emitted |

## Tests

```bash
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b4_serialise.py -q   # everywhere
uv sync --all-packages --group dev --extra local --extra embedding             # torch and transformers
uv run pytest -m torch -q                                                       # b4_great's opt-in tests
uv sync --all-packages --group dev --extra local                               # before the gates: takes the extra out
```

- The `torch` tests fine-tune a small random model whose vocabulary is the test's own rows (`sdfb_tests/tiny_lm.py`). They read no weights and download nothing.
- **Run the marker on its own.** `torch` and `faiss` each bring an OpenMP runtime, and one macOS process cannot hold both.
- **Run the gates without the extra.** With it, the default suite aborts on a Mac: older tests import `torch` after others have loaded `faiss`. CI installs neither.

## Limits

- **Narrow tables only, with this base model.** It wrote valid rows up to about ten columns, and none on 55 or 64 ([the engines compared](../../../../../../docs/designs/2026-12-08-engines-compared.md#6-b4_great-on-this-machine-narrow-tables-only)).
- **No tie between columns is shown to survive.** On the one table checked, all 6 tied pairs of the source were lost.
- Every worker process fine-tunes before its first row. On a Mac that is on the CPU, and `great.fit_seconds_max` (900 s) usually ends it.
- Decoding is per row and per token, so ADR 0013's cost argument applies in full. This engine is its measured exception, not its replacement.
- A launch can land fewer rows than you asked for. `great_sampled` counts them.
- Instants are written to the second.
- `generation.similarity` does not reach the model. `great.temperature` does.
