# `b4_great` — a fine-tuned language model writes whole rows

**Local loop only.** Decision, alternatives, the spike's numbers and the
Dataflow design: [ADR 0053](../../../../../../docs/adr/0053-b4-language-model-row-writer.md).

The GReaT method ([Borisov et al., ICLR 2023](https://arxiv.org/abs/2210.06280))
in this repository's own code, on `transformers` and `torch` from the
`embedding` extra. No other dependency.

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  R["🐼 reference rows"]:::data --> S["⚙️ serialise.py<br/>rows as sentences"]:::cpu
  W[("📄 base model<br/>local directory")]:::store --> M["🧠 model.py<br/>fine-tune, sample"]:::gpu
  S --> M
  M --> P["🛡️ serialise.py<br/>parse and type"]:::cpu
  P -- "refused: draw again" --> M
  B["⚙️ b2_library<br/>everything else"]:::cpu --> O["⚪ rows"]:::data
  P --> O
```

| File | What it holds |
| :-- | :-- |
| `serialise.py` | `plan_columns` (which columns the model can write), `encode_row`, `parse_sentence`, one `ColumnCodec` per column. Pure Python |
| `model.py` | `RowModel`: `load` from a local directory (offline, safetensors), `fit` (capped in steps and seconds), `sample`. Imports `torch` and `transformers` inside its functions |
| `engine.py` | `B4GreatEngine(B2LibraryEngine)`: B.2 generates the rows, the model's values go over the columns it writes |

## Run it

```bash
scripts/local/bootstrap_macos.sh --great_weights       # once: distilgpt2 into models/distilgpt2/v1, and the embedding extra
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --engine b4_great --config config/generator.local.great.example.yaml
```

`great.base_model_uri` must name an existing local directory. Empty, or a
hub name, stops the launch in `setup()`.

## What the model writes, and what it does not

The model writes the columns B.2 would sample from a distribution:
categorical, numeric and temporal ones. Everything else is B.2's, by its own
code: keys and identity columns, foreign-key tuples, a driven child's
columns, free text (the model pool), shaped identifiers, constants, nested
and REPEATED columns. So are the columns past `great.max_columns` or past
0.8 of the model's context, in schema order, and a column whose name or
values a sentence cannot carry.

A sampled sentence is typed against the column's schema field and its B.2
profile, and refused whole on the first failure:

| Reason | The sentence |
| :-- | :-- |
| `truncated` | did not end inside its token budget |
| `no_separator` | has a part with no ` is ` |
| `unknown_column`, `duplicate_column`, `missing_column` | names a column the model does not write, writes one twice, leaves one out |
| `null:<column>` | writes `None` in a column that is not NULLABLE |
| `type:<column>` | writes text that is not a value of the column's type |
| `domain:<column>` | writes a categorical value the reference rows do not hold |
| `range:<column>` | writes a number or an instant outside the observed range |

A refused row is drawn again, at most four sentences per row asked for.
What is still missing is not emitted: the batch is short.

## Milestones

```
SDFB_MILESTONE name=great_columns_fallback columns=due_on count=1 note='…' reasons='{"due_on":"over_context"}'
SDFB_MILESTONE name=great_fitted columns=5 context=1024 device=cpu loss=0.542 loss_first=5.861 max_row_tokens=32 model_columns=carrier,zone,parcels,fee,due_on rows=400 rows_skipped=0 seconds=75.5 steps=107 stopped_by=wall_clock tokens_per_row=31.8
SDFB_MILESTONE name=great_sampled drawn=132 reasons='{"duplicate_column":21,"missing_column":5,…}' rejected=31 requested=100 short=0 valid=101
```

| Milestone | When | Read it for |
| :-- | :-- | :-- |
| `great_columns_fallback` (WARNING) | setup, when a column the model could have written is left to B.2 | which columns, and why: `over_max_columns`, `over_context`, `unserialisable_name`, `unserialisable_values`, `no_encodable_row` |
| `great_fitted` | setup, once per process and table | `steps`, `seconds`, `stopped_by` (`steps` or `wall_clock`), `loss`, `tokens_per_row`, `device`; `columns=0` means no model was fitted and the rows are B.2's |
| `great_sampled` | every request | `drawn`, `valid`, `rejected` and `reasons`; `short` above zero (WARNING) is rows the launch will not land |
| `great_rows_refused` (WARNING) | a parsed row the record model refused | should not happen; the row is not emitted |

The fitted line above is the CPU smoke check of ADR 0053 on invented rows,
not a measurement.

## Tests

```bash
uv run pytest packages/sdfb-tests/tests/unit/engines/test_b4_serialise.py -q   # everywhere
uv run pytest -m torch -q                                                       # needs the embedding extra
```

The `torch` tests fine-tune a small randomly initialised model whose
vocabulary is the test's own rows (`sdfb_tests/tiny_lm.py`). They read no
weights from `models/` and download nothing. Run the marker on its own:
`torch` and `faiss` each bring an OpenMP runtime, and one macOS process
cannot hold both.

For the same reason the default suite, and so `scripts/ci/run_gates.py`,
does not run on a Mac whose environment has the `embedding` extra: tests
that were there before this engine import `torch` after others have loaded
`faiss`, and the process aborts. CI installs neither. On a Mac, run the
gates in the environment without the extra and the `torch` tests in the one
with it:

```bash
uv sync --all-packages --group dev --extra local                     # the gates
uv sync --all-packages --group dev --extra local --extra embedding   # b4_great and -m torch
```

## Limits

- Fine-tuning runs in every worker process, before the first row. On a Mac
  it is the CPU: `great.fit_seconds_max` (900 s) usually ends it.
- Decoding is per row and per token. ADR 0013's cost argument applies in
  full; this engine is its measured exception, not its replacement.
- A launch can land fewer rows than asked for; `great_sampled` counts them.
- Instants are written to the second.
- `generation.similarity` does not reach the model; `great.temperature`
  does.
