# B.3 tabular diffusion engine (`b3_diffusion`)

`B3DiffusionEngine` is the third `GenerationEngine` behind the shared ABC.
`b1_rag` and `b2_library` draw each column from a profile of the reference
sample. This engine fits one model of whole rows on that sample and emits the
values the model decodes.

Design of record: [ADR 0052](../../../../../../docs/adr/0052-b3-tabular-diffusion-engine.md).
Method: TabDDPM ([Kotelnikov et al., ICML 2023](https://arxiv.org/abs/2209.15421)),
written here on PyTorch alone.

## What is inside the model, and what is not

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  REF["🐼 reference rows"]:::data
  P["⚙️ profile columns<br/>b2's profiler"]:::cpu
  subgraph inside["inside the model"]
    E["⚙️ encode<br/>scores, slots, NULL flags"]:::cpu
    F["⚙️ fit once per process<br/>seeded, steps + clock"]:::cpu
    S["🎲 DDIM sample<br/>chunks of 8,192"]:::cpu
    D["⚙️ decode<br/>calibrated on the model"]:::cpu
  end
  subgraph outside["outside the model"]
    K["🔑 keys, FK tuples,<br/>fan-out, candidate keys"]:::cpu
    T["🧠 free text, shaped<br/>identifiers: FreeTextHook"]:::gpu
    C["⚙️ constants, nested,<br/>over the width cap"]:::cpu
  end
  R["✅ rows<br/>validated, never dropped"]:::cpu
  REF --> P --> E --> F --> S --> D --> R
  P --> K --> R
  P --> T --> R
  P --> C --> R
```

| Column | Where it is generated |
|---|---|
| INT64, FLOAT64, NUMERIC, BIGNUMERIC | the model: one normal score |
| DATE, DATETIME, TIMESTAMP, TIME, date-shaped STRING | the model: one normal score of the epoch |
| BOOL, STRING and any scalar the profiler reads as a category | the model: one feature per value, up to `max_categories` |
| a STRING column of more than 50 values that the sample has saturated (`free_text.closed_vocabulary_unseen_mass`, b1's test) | the model, as a category: the most frequent values a slot each, the rest one shared slot |
| a NULLABLE column that holds NULLs in the sample | one more feature, its NULL flag, shared by the columns NULL on exactly the same rows (a NULL block); also for a column whose value is drawn outside the model, unless a key mechanism writes it |
| primary, identity and candidate keys; FK tuples; a driven child's driving and cell columns | b2's samplers, then the shared key machinery (ADR 0031, 0036, 0037, 0046) |
| free text, JSON, shaped identifiers, a code list the sample has not saturated | `FreeTextHook`, as in b2 |
| constants; columns the width cap leaves out | b2's empirical samplers |
| STRUCT and REPEATED columns | a whole observed value, drawn at random |

The `generation_plan` milestone names the columns inside (`modelled`), why
each other column is outside (`outside`), the ones the cap left out
(`width_capped`), every NULL flag and the columns behind it (`null_blocks`)
and, for each string column tested as a code list, its share of rows holding
a value seen once against the limit (`unseen_mass`, `unseen_mass_limit`).
`b3_fit` reports the rows, the encoded width, the NULL flags, the steps, the
seconds, the loss, the device and whether the clock stopped the fit. In the
pool branch the engine fits nothing and logs `b3_fit_skipped`.

## Modules

| File | Responsibility |
|---|---|
| `encoding.py` | NumPy only. A row to a vector and back: `NumberCodec`, `CategoryCodec`, `TableEncoder`, and the `Calibration` that ties each decoded marginal to the sample's. |
| `model.py` | The cosine schedule, the denoiser as a dictionary of tensors, the DDIM sampler, and `torch_problem` / `require_torch`. PyTorch is imported inside the functions. |
| `fit.py` | `fit_model` (seeded, a step budget and a wall-clock cap), `fit_seed`, `FittedModel.sample`. |
| `engine.py` | `B3DiffusionEngine`: lifecycle, the split of the columns, the overlay of keys, validation. Registers as `"b3_diffusion"`. |

## Settings

The `diffusion` section of `generator.yaml` (ADR 0043): `fit_steps`,
`fit_seconds_max`, `batch_rows`, `hidden_width`, `layers`, `sample_steps`,
`max_categories`, `max_encoded_width`. Set them in a `--config_uri` file.
None shapes a persisted cache. `generation.similarity` reaches the
free-text pools only; the model's columns and the columns drawn outside it
follow the sample whatever its value.

## What it guarantees, and what it does not

- A decoded value is the column's own: its Python type, inside the observed
  range, at the declared scale (or the most decimals the sample shows), one
  of the observed categories. A REQUIRED column is never NULL.
- The columns of a NULL block are NULL together or not at all, on every row.
  Where any other column is NULL is the model's, with the rest of the row,
  whether its value comes from the model or from outside it; a NULL drawn
  for a NULLABLE column is never turned into a value.
- A value the sample repeats (a price point, a flag stored as a number, a
  placeholder date) comes back as it is or not at all. Between two values
  seen once the decoder interpolates, so a continuous column comes back as
  values the sample does not hold.
- Marginals are the sample's by construction (the calibration). Dependence
  between columns is the model's and is approximate: on an invented table
  an order between two dates held on 96 rows in 100, where independent draws
  held it on 57. A rule that must hold on every row is not this engine's to
  give.
- Rare categories are emitted exactly, at their observed share.
  `generation.min_value_count` and `generation.row_structure` are `b1_rag`'s
  and are not read here.
- The engine never drops a row. One the record model refuses is yielded
  unvalidated and reaches the dead-letter queue through the pipeline's
  validation stage; `b3_rows_invalid` counts them.

## Running the tests

```bash
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b3_encoding.py \
              packages/sdfb-tests/tests/unit/engines/test_b3_without_torch.py -q   # no PyTorch needed
uv sync --frozen --all-packages --group dev --extra embedding                     # PyTorch
uv run pytest -m torch -q                                                         # the fitted engine
```

The `torch` marker is opt-in: the default selection skips it, as CI has no
PyTorch. On macOS run the two selections apart: FAISS and PyTorch each load
an OpenMP runtime, and a process that loads both can abort.
