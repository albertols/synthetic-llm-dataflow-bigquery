# sdfb-nemo — the fit of `b5_nemo_safe_synthesizer`

[NVIDIA NeMo Safe Synthesizer](https://github.com/NVIDIA-NeMo/Safe-Synthesizer)
fine-tunes a small language model on a table and samples rows from it. The
generator's `b5_nemo_safe_synthesizer` engine uses it for the fine-tuning, and
this project is where that runs: **a standalone uv project with its own lock**,
like `packages/sdfb-evaluation`, because NeMo pins a stack the generator's
workspace cannot hold (pandas 2, its own torch and transformers). It imports
nothing from `sdfb_core` or `sdfb_beam`. The decision record is
[ADR 0054](../../docs/adr/0054-b5-nemo-safe-synthesizer.md).

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  J["📄 job.json<br/>spec · rows · paths"]:::store
  F["🔀 fit stage<br/>(sdfb-beam)"]:::beam
  T["🧠 python -m sdfb_nemo.train<br/>NeMo process_data + train"]:::gpu
  A["📄 adapter + sdfb_manifest.json"]:::store
  F --> J --> T --> A --> F
```

## What it is given, and what it leaves

`python -m sdfb_nemo.train --job job.json`, run with this project's
interpreter. The job names the adapter's key, the fit's spec (columns with
their JSON kinds, the base model as the launch names it, the served context,
the `nemo` settings that shape training, a seed), the training rows as JSON
lines, the base model's directory, and where to write.

| Exit | Meaning | Left in `out_dir` |
| --: | :-- | :-- |
| 0 | fitted | `adapter_config.json`, `adapter_model.safetensors`, NeMo's `metadata_v2.json` and `dataset_schema.json`, and `sdfb_manifest.json` |
| 2 | this table cannot be fitted as asked; a retry would not change it | `sdfb_manifest.json` with `fit.status = failed` and the reason |
| 1 | anything else; a retry may succeed | nothing |

The manifest is the contract with the engine
(`src/sdfb_nemo/manifest.schema.json`, exported from the engine's own model and
held equal by a test on each side). It records what NeMo's generation would
send, read from the objects NeMo trained with: the schema prompt, the token
budget, the sampling values. The engine replays it and holds no copy of NeMo's
prompt templates.

## What it changes in NeMo, and what it does not

Training is NeMo's `HuggingFaceBackend`: LoRA through PEFT, its optimizer, its
schedule, its example assembly. `backend.py` subclasses it for three things:

| Change | Why |
| :-- | :-- |
| the example assembler is seeded | upstream shuffles unseeded, so two fits of one table would differ |
| a watch: a wall-clock cap, a heartbeat line, the loss curve | a fit is one long call inside a Dataflow stage |
| precision and optimizer off upstream's hardware | float16 below CUDA compute capability 8.0 (a T4); on Apple's Metal and on a CPU, PyTorch's AdamW and an explicit device map |

On CUDA with accelerated bfloat16 (an L4, an A100) the precision and the
optimizer are upstream's. Off, always: telemetry, the Hugging Face Hub, Weights
& Biases, PII replacement (its planner needs a 75 GiB GPU or an external
endpoint) and NeMo's own evaluation.

## Commands

```bash
uv sync --project packages/sdfb-nemo                       # torch for this machine: Metal on a Mac, CUDA on Linux
uv run --project packages/sdfb-nemo pytest packages/sdfb-nemo/tests -q
```

The tests fit a randomly initialised two-layer model on a CPU in a few
seconds; no weight is downloaded.
