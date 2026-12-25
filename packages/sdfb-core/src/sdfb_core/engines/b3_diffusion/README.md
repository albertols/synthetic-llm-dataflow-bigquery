# B.3 tabular diffusion engine (`b3_diffusion`)

`B3DiffusionEngine` fits one model of whole rows on the reference sample and emits the values that the model decodes. `b1_rag` and `b2_library` draw from column profiles instead.

- **Decision and measurements:** [ADR 0052](../../../../../../docs/adr/0052-b3-tabular-diffusion-engine.md).
- **Method:** TabDDPM ([Kotelnikov et al., ICML 2023](https://arxiv.org/abs/2209.15421)), written here on PyTorch alone.
- **Against the other engines:** [five open datasets](../../../../../../docs/designs/2026-12-08-engines-compared.md).

## What is inside the model, and what is not

![setup() profiles the sample, encodes each row as a vector, fits the denoiser once and calibrates the decoder; each batch samples and decodes rows, then adds keys, text and constants from the b2_library code](../../../../../../docs/assets/diagrams/b3-engine.svg)

| Column | Where its value comes from |
|---|---|
| INT64, FLOAT64, NUMERIC, BIGNUMERIC | the model: one normal score |
| DATE, DATETIME, TIMESTAMP, TIME, date-shaped STRING | the model: one normal score of the epoch |
| BOOL, STRING and any scalar that the profiler reads as a category | the model: one feature per value, up to `max_categories` |
| a STRING column of more than 50 values that the sample has saturated (`free_text.closed_vocabulary_unseen_mass`, the test of `b1_rag`) | the model, as a category: the most frequent values have a slot each, the rest share one |
| primary, identity and candidate keys; FK tuples; a driven child's driving and cell columns | the samplers of `b2_library`, then the shared key machinery (ADR 0031, 0036, 0037, 0046) |
| free text, JSON, shaped identifiers, a code list that the sample has not saturated | `FreeTextHook`, as in `b2_library` |
| constants; columns that the width cap leaves out | the empirical samplers of `b2_library` |
| STRUCT and REPEATED columns | a whole observed value, drawn at random |

A NULLABLE column that holds NULLs adds one feature, its NULL flag. The columns that are NULL on exactly the same rows are a NULL block and share one flag. A column whose value comes from outside the model has a flag too, unless a key mechanism writes it.

**In the log.** `generation_plan` says how the columns were split:

| Field | Meaning |
|---|---|
| `modelled`, `outside` | the columns inside the model; why each other column is outside |
| `width_capped` | the columns that the cap left out |
| `null_blocks` | every NULL flag and the columns behind it |
| `unseen_mass`, `unseen_mass_limit` | per string column tested as a code list: its share of rows with a value seen once, and the limit |

`b3_fit` reports the rows, the encoded width, the NULL flags, the steps, the seconds, the loss, the device and whether the clock stopped the fit. In the pool branch the engine fits nothing and logs `b3_fit_skipped`.

## Modules

| File | Responsibility |
|---|---|
| `encoding.py` | NumPy only. A row to a vector and back: `NumberCodec`, `CategoryCodec`, `TableEncoder`, and the `Calibration` that ties each decoded marginal to the sample's. |
| `model.py` | The cosine schedule, the denoiser as a dictionary of tensors, the DDIM sampler, and `torch_problem` / `require_torch`. PyTorch is imported inside the functions. |
| `fit.py` | `fit_model` (seeded, with a step budget and a time cap), `fit_seed`, `FittedModel.sample`. |
| `engine.py` | `B3DiffusionEngine`: lifecycle, the split of the columns, the overlay of keys, validation. Registers as `"b3_diffusion"`. |

## Settings

The `diffusion` section of `generator.yaml` ([ADR 0043](../../../../../../docs/adr/0043-generator-config.md)): `fit_steps`, `fit_seconds_max`, `batch_rows`, `hidden_width`, `layers`, `sample_steps`, `max_categories`, `max_encoded_width`. Set them in a `--config_uri` file. None shapes a persisted cache.

`generation.similarity` reaches the free-text pools only. Every other column follows the sample, whatever its value.

## What it guarantees, and what it does not

- **A decoded value fits its column.** It has the column's Python type and is inside the observed range. Its scale is the declared one, or the most decimals that the sample shows. A category is one that the sample holds. A REQUIRED column is never NULL.
- **A NULL block is NULL together or not at all,** on every row. The model decides where any other column is NULL. A NULL drawn for a NULLABLE column never becomes a value.
- **A value that the sample repeats comes back as it is or not at all.** Examples are a price point, a flag stored as a number and a placeholder date. Between two values seen once, the decoder interpolates, so a continuous column gives values that the sample does not hold.
- **Marginals are the sample's by construction** (the calibration). **Dependence between columns is the model's, and approximate.** On an invented table, an order between two dates held on 96 rows in 100. Independent draws held it on 57. This engine cannot give a rule that must hold on every row.
- **Rare categories come back exactly,** at their observed share. `generation.min_value_count` and `generation.row_structure` belong to `b1_rag` and are not read here.
- **The engine never drops a row.** One that the record model refuses is yielded unvalidated and reaches the dead-letter queue through the validation stage. `b3_rows_invalid` counts them.

## Running the tests

```bash
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b3_encoding.py \
              packages/sdfb-tests/tests/unit/engines/test_b3_without_torch.py -q   # no PyTorch needed
uv sync --frozen --all-packages --group dev --extra embedding                     # PyTorch
uv run pytest -m torch -q                                                         # the fitted engine
```

The default selection skips the `torch` marker, because CI has no PyTorch. On macOS, run the two selections apart. FAISS and PyTorch each load an OpenMP runtime, and a process that loads both can abort.
