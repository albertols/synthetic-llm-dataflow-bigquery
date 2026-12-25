#!/usr/bin/env bash
#  Copyright 2026 The synthetic-llm-dataflow-bigquery Authors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.

# One-time setup of the Apple Silicon local stack (ADR 0047). Safe to re-run:
# every step checks what is already there.
#
#   scripts/local/bootstrap_macos.sh              tools + Python client
#   scripts/local/bootstrap_macos.sh --weights    also download the model
#   scripts/local/bootstrap_macos.sh --data       also download the public
#                                                 tables (thelook_ecommerce,
#                                                 NYC taxi trips)
#   scripts/local/bootstrap_macos.sh --open_data  also download the open
#                                                 datasets (card payments,
#                                                 claims, mortgages, two
#                                                 Spanish registers; 67 MB
#                                                 kept)
#   scripts/local/bootstrap_macos.sh --great_weights
#                                                 also download the base
#                                                 model of the b4_great
#                                                 engine (distilgpt2,
#                                                 339 MB) and install torch
#                                                 and transformers (the
#                                                 `embedding` extra)
#   scripts/local/bootstrap_macos.sh --weights --data
#
# Installs, with Homebrew:
#   colima, docker, docker-compose   a headless Docker runtime for the
#                                    BigQuery and GCS emulators
#   vllm-metal                       the local LLM server, in its own
#                                    Python 3.12 (it does not support 3.14)
# and, with uv, the `local` extra: the `openai` client the model client uses.
#
# The weights are a ONE-OFF download made here, at setup time, into models/
# (gitignored). Nothing reaches for the Hugging Face Hub at runtime: the
# server is started offline, and b4_great loads its base model from the
# directory with the hub switched off (ADR 0053). The base model is pinned to
# one revision and its weights to their checksum; they are safetensors, the
# pickled `pytorch_model.bin` is never fetched. The public tables are a
# one-off download too,
# 65 MB into data/ (gitignored), from a public bucket that needs no account;
# scripts/local/public_data.py and skew_scenarios.py pin their checksums.

set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MODEL_REPO="Qwen/Qwen2.5-7B-Instruct"
MODEL_DIR="${repo}/models/qwen-2.5-7b-instruct/v1"
MODEL_FILES=(
  config.json generation_config.json merges.txt
  model-00001-of-00004.safetensors model-00002-of-00004.safetensors
  model-00003-of-00004.safetensors model-00004-of-00004.safetensors
  model.safetensors.index.json tokenizer.json tokenizer_config.json vocab.json
)

# The base model b4_great fine-tunes (Apache-2.0 per its model card).
GREAT_REPO="distilbert/distilgpt2"
GREAT_REVISION="2290a62682d06624634c1f46a6ad5be0f47f38aa"
GREAT_DIR="${repo}/models/distilgpt2/v1"
GREAT_FILES=(
  config.json generation_config.json merges.txt model.safetensors
  tokenizer.json tokenizer_config.json vocab.json
)
GREAT_SHA256="e1ff18884359fe8beb795a5f414feb85a6ce3d929ad019c0d958c039d2b94a1b"

weights=false
great_weights=false
data=false
open_data=false
for arg in "$@"; do
  case "${arg}" in
    --weights) weights=true ;;
    --great_weights) great_weights=true ;;
    --data) data=true ;;
    --open_data) open_data=true ;;
    *)
      echo "usage: $0 [--weights] [--great_weights] [--data] [--open_data]" >&2
      exit 2
      ;;
  esac
done

if [ "$(uname -s)" != "Darwin" ] || [ "$(uname -m)" != "arm64" ]; then
  echo "the local stack is for Apple Silicon Macs" >&2
  exit 1
fi
command -v brew >/dev/null 2>&1 || {
  echo "Homebrew is required: see MAC_SETUP_FROM_SCRATCH.md" >&2
  exit 1
}

for formula in colima docker docker-compose; do
  brew list --formula "${formula}" >/dev/null 2>&1 || brew install "${formula}"
done

if ! command -v vllm >/dev/null 2>&1; then
  brew tap vllm-project/vllm-metal https://github.com/vllm-project/vllm-metal
  brew install vllm-project/vllm-metal/vllm-metal
fi

# b4_great needs torch and transformers, which the `embedding` extra brings.
# Once its base model is here the extra stays: a sync without it would
# remove them again. With the extra installed the default test suite does
# not run on a Mac (torch and faiss in one process); to run the gates,
# `uv sync --all-packages --group dev --extra local` takes it out again.
extras=(--extra local)
if [ "${great_weights}" = true ] || [ -f "${GREAT_DIR}/model.safetensors" ]; then
  extras+=(--extra embedding)
fi
(cd "${repo}" && uv sync --all-packages --group dev "${extras[@]}")

if [ "${weights}" = true ]; then
  if [ -f "${MODEL_DIR}/model-00004-of-00004.safetensors" ]; then
    echo "weights already at ${MODEL_DIR}"
  else
    mkdir -p "${MODEL_DIR}"
    uvx --from huggingface_hub hf download "${MODEL_REPO}" "${MODEL_FILES[@]}" \
      --local-dir "${MODEL_DIR}"
    rm -rf "${MODEL_DIR}/.cache"
  fi
fi

if [ "${great_weights}" = true ]; then
  if [ -f "${GREAT_DIR}/model.safetensors" ]; then
    echo "b4_great base model already at ${GREAT_DIR}"
  else
    mkdir -p "${GREAT_DIR}"
    uvx --from huggingface_hub hf download "${GREAT_REPO}" "${GREAT_FILES[@]}" \
      --revision "${GREAT_REVISION}" --local-dir "${GREAT_DIR}"
    rm -rf "${GREAT_DIR}/.cache"
  fi
  echo "${GREAT_SHA256}  ${GREAT_DIR}/model.safetensors" | shasum -a 256 -c -
  echo "b4_great: set great.base_model_uri to models/distilgpt2/v1" \
    "(config/generator.local.great.example.yaml does)"
fi

if [ "${data}" = true ]; then
  (cd "${repo}" && uv run python scripts/local/public_data.py fetch)
  (cd "${repo}" && uv run python scripts/local/skew_scenarios.py fetch)
fi

if [ "${open_data}" = true ]; then
  (cd "${repo}" && uv run python scripts/local/open_data.py fetch all)
fi

echo "done. Next: scripts/local/stack.sh up (docs/LOCAL_STACK.md)"
