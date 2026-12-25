# Model storage layout

Where the model weights live, which files a directory needs, and how to stage a new model.

| You run | Weights come from | Server |
| :-- | :-- | :-- |
| tests, DirectRunner | none: `FakeModelClient` | none |
| the local stack on a Mac | `models/…` in the repository, in place | vllm-metal ([ADR 0047](adr/0047-local-macos-inference-and-emulators.md)) |
| Dataflow | `gs://{bucket}/synthetic/models/…`, copied once per worker to `/local-ssd/model` | vLLM on CUDA |

## 1. The layout

```text
gs://{bucket}/synthetic/models/
├── gemma4/e4b-it/v1/                 # Gemma 4 E4B, instruction-tuned
├── qwen3/4b-instruct-2507/v1/        # the model that also runs on a T4
├── qwen2.5/7b-instruct/v1/
├── smollm3/3b/v1/                    # base model for b5_nemo_safe_synthesizer
└── embedders/bge-small-en-v1.5/v1/   # embedder for b1_rag
```

- **A model is `{family}/{model}/{version}/`.** You pass the whole path: `--model_uri=gs://{bucket}/synthetic/models/gemma4/e4b-it/v1/`.
- **A version never changes.** New weights go to `v2/`. Do not write into `v1/` again.
- **`models/` in the repository has the same tree.** It is gitignored. The preflight looks for the local copy at the path of `--model-uri`.
- **A base model for `b5_nemo_safe_synthesizer` names its family in its path** ([ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md)). NeMo reads the family from the path: `smollm3`, `qwen`, `mistral`, `tinyllama`, `llama32`, `smollm2`, `nemotron` or `granite`. Without one, the launch stops before a worker starts. The adapters are not part of this layout. They go to `nemo.adapters_uri`.

[`config/models.yml`](../config/models.yml) lists every model with its source and licence. It also lists `gemma4/26b-a4b-awq`, whose download name is not confirmed and which has no registry entry.

## 2. Which files a directory needs

| File | LLM | Embedder |
| :-- | :-- | :-- |
| `config.json`, `tokenizer_config.json` | required | required |
| `tokenizer.json` | required, or `tokenizer.model`, or `vocab.json` with `merges.txt` | required |
| weights | one or more `*.safetensors` | `model.safetensors` |
| `model.safetensors.index.json` | required with more than one weight file | not used |
| `special_tokens_map.json` | optional: Qwen does not ship it | required |
| `generation_config.json`, `chat_template.jinja` | recommended; vLLM reads them | not used |
| `quant_config.json` | for an AWQ checkpoint | not used |

`scripts/deployment_prerequisites.py` checks the required files. ModelScope adds a small `configuration.json`, which does no harm.

**Use an instruction-tuned checkpoint** (`-it`, `-instruct`). A base model has no chat template and does not follow the JSON instructions.

**Do not upload** the rest of the embedder's repository: `modules.json`, `sentence_bert_config.json`, `1_Pooling/`, `onnx/` or `pytorch_model.bin`. The embedder uses plain `transformers` and does its own pooling ([`rag/embedding.py`](../packages/sdfb-core/src/sdfb_core/rag/embedding.py)).

## 3. Stage a model

1. Download it once, into the same path under `models/`:

   ```bash
   # Gemma, from Kaggle (first accept the licence on the model page)
   kaggle models instances versions download google/gemma-4/transformers/gemma-4-e4b-it/1 -p models/gemma4/e4b-it/v1
   # Qwen, from ModelScope
   modelscope download --model Qwen/Qwen3-4B-Instruct-2507 --local_dir models/qwen3/4b-instruct-2507/v1
   ```

   For a `b5` base model, [`scripts/weights/nemo_bases.py`](../scripts/weights/nemo_bases.py) `fetch` downloads a pinned revision and checks each file.
2. If the download is an archive, extract it in place and delete it.
3. Copy it to the bucket: `gcloud storage cp -r models/gemma4/e4b-it/v1 gs://{bucket}/synthetic/models/gemma4/e4b-it/`.
4. Add the model to the [compatibility registry](../packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml) ([ADR 0055](adr/0055-serving-compatibility-registry.md)): path, context, size of the weight files and KV-cache cost per token. The context is the smaller of `max_position_embeddings` in `config.json` and `model_max_length` in `tokenizer_config.json`.
5. Run `uv run python scripts/composer/sync_compatibility.py --fix`, which updates the DAG's copy.

Without a registry entry, vLLM serves the model on what its own files say, and nothing chooses a GPU for it. On a personal project, [`05_stage_models.sh`](../public_cloud/deploy/gcp/05_stage_models.sh) does the download and the copy in Cloud Build.

## 4. What a model runs on

The registry decides, and a launch corrects a value that cannot work (`serving_adjusted`).

| Model | Weight files | T4 | L4 |
| :-- | --: | :-- | :-- |
| Qwen3 4B | 8.04 GB | yes, in float16 | yes |
| Qwen 2.5 7B | 15.23 GB | no: too large | yes |
| Gemma 4 E4B | 15.99 GB | no: float16 output is empty | yes, in bfloat16 |

The reasons are in [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md) §1. vllm-metal has served Qwen 2.5 7B, Gemma 4 E4B and TinyLlama on a Mac, for correctness and not for speed.

## 5. How the weights load

![The first model call copies the weights from Cloud Storage to the worker's disk, starts one vLLM server and waits until it is ready; later calls use the same server](assets/diagrams/vllm-start-sequence.svg)

- `VLLMModelClient` copies the weights with the Python client for Cloud Storage. The image has no `gsutil` ([ADR 0014](adr/0014-vllm-model-client-owns-server.md)).
- `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` make any call to a model hub fail. So the directory must be complete.
- Gemma 4 needs vLLM 0.20 or later and `transformers` 5.5.0 or later. The `[gpu]` extra asks for `vllm>=0.21.0`.
- On a Mac, `VLLMLocalModelClient` starts `vllm serve <directory>` offline on `127.0.0.1:8000`. The relative path of the directory is the `model_uri` of the run.

## 6. Do not

- Do not commit weights, and do not put them in `packages/`.
- Do not call `from_pretrained("org/repo")` at run time.
- Do not store an archive of a model. vLLM reads a flat directory.
- Do not put two versions in one directory.
