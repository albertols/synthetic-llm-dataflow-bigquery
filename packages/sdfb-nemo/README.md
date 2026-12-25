# sdfb-nemo — the fit of `b5_nemo_safe_synthesizer`

**This project fine-tunes a small language model on one table with [NVIDIA NeMo Safe Synthesizer](https://github.com/NVIDIA-NeMo/Safe-Synthesizer).** The engine `b5_nemo_safe_synthesizer` then writes the rows with the adapter ([ADR 0054](../../docs/adr/0054-b5-nemo-safe-synthesizer.md)).

It is a standalone uv project with its own lock, because NeMo pins another pandas, torch and transformers than the workspace. It imports nothing from `sdfb_core` or `sdfb_beam`, and they import nothing from it.

![The fit stage starts one NeMo process per table on the worker, stores the adapter and its manifest, and generation waits until every fit has ended](../../docs/assets/diagrams/b5-fit-stage.svg)

## What it is given, and what it leaves

The fit stage runs `python -m sdfb_nemo.train --job job.json` with this project's interpreter. The job file names:

- the adapter's key
- the fit's spec: the columns with their JSON kinds, the base model, the served context, the `nemo` training settings and a seed
- the training rows as JSON lines
- the base model's directory, and where to write

| Exit | Meaning | Left in `out_dir` |
| --: | :-- | :-- |
| 0 | fitted | `adapter_config.json`, `adapter_model.safetensors`, NeMo's `metadata_v2.json` and `dataset_schema.json`, and `sdfb_manifest.json` |
| 2 | this table cannot be fitted as asked, or the fit ran out of GPU memory; a retry would not change it | `sdfb_manifest.json` with `fit.status = failed` and the reason |
| 1 | anything else; a retry may succeed | nothing |

**The manifest is the contract with the engine** (`src/sdfb_nemo/manifest.schema.json`; a test on each side holds the schema equal). It records the schema prompt, the token budget and the sampling values that NeMo's own generation would use. The engine replays it, so it holds no copy of NeMo's prompt templates.

## What it changes in NeMo, and what it does not

Training is NeMo's `HuggingFaceBackend`: LoRA through PEFT, with its optimizer, schedule and example assembly. `backend.py` changes three things:

| Change | Why |
| :-- | :-- |
| the example assembler is seeded | upstream shuffles unseeded, so two fits of one table would differ |
| a watch: a wall-clock cap, a heartbeat line, the loss curve | a fit is one long call inside a Dataflow stage |
| precision and optimizer off upstream's hardware | float16 below CUDA compute capability 8.0 (a T4); on Apple's Metal and on a CPU, PyTorch's AdamW and an explicit device map |

On an L4 or an A100 (accelerated bfloat16) the precision and the optimizer are upstream's.

**Always off:** telemetry, the Hugging Face Hub, Weights & Biases, NeMo's own evaluation, and PII replacement. The last one needs a 75 GiB GPU or an external endpoint.

## Commands

```bash
uv sync --project packages/sdfb-nemo                       # torch for this machine: Metal on a Mac, CUDA on Linux
uv run --project packages/sdfb-nemo pytest packages/sdfb-nemo/tests -q
```

The tests fit a random two-layer model on a CPU in a few seconds and download no weights. They are not in `scripts/ci/run_gates.py`; the workflow `nemo.yml` runs them.

To build the worker image, read [`DEPLOY_WORKFLOWS.md`](../../docs/DEPLOY_WORKFLOWS.md#workflow-1-the-second-image-for-fine-tuning). To launch the engine, read [`NEMO_LAUNCH.md`](../../docs/NEMO_LAUNCH.md).
