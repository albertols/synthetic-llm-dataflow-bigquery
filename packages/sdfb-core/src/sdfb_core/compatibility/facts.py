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
"""What a checkpoint's own files say, and the memory arithmetic of a server.

Two readers of the same numbers: a worker, which has the checkpoint on its
disk and a real card to measure (`sdfb_beam.handlers.vllm_client`), and the
resolver, which has the registry's copy and a GPU profile and decides before
any machine exists (`resolve`).

    native_context     the longest context a vLLM server accepts for a
                       checkpoint: vLLM refuses a --max-model-len above it
    kv_bytes_per_token what one token of context costs in the KV cache
    fit_context        the longest context a memory budget hosts

`native_context` is deliberately the lower bound of vLLM's own rule
(`vllm.config.model._get_and_verify_max_len`, read at 0.34.0): the smallest
of the position limits in config.json and the tokenizer's model_max_length.
vLLM multiplies that by a RoPE scaling factor for some RoPE types and lets
config.json's model_max_length raise it; which types changed between
releases, and a value at or under the lower bound is accepted by every one.

Design: docs/DESIGN.md §3 Serving
(ADR 0055).
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A served context below this cannot answer a free-text pool request: one
# asks for 2,048 tokens beside its prompt (b1_rag, b2_library).
MIN_POOL_CONTEXT = 4096
# The share of a card vLLM is given when the launch pins none, and what is
# left free beside it (WS6 F1, F3: a Beam harness keeps a CUDA context, and
# CUDA graphs land on top of the budget).
MEMORY_SHARE = 0.85
MEMORY_MARGIN_BYTES = 1024 * 1024**2
# vLLM's own use beyond the weights: load overhead, the activation peak of
# its profiling run, CUDA-graph pools (about 0.94 GiB measured on a T4,
# 2026-07-29).
NON_KV_OVERHEAD_BYTES = int(1.25 * 1024**3)
# vLLM rounds KV capacity to blocks of this many tokens.
CONTEXT_ALIGN = 16

# The config.json keys vLLM reads a position limit from
# (`ModelArchConfigConvertorBase.derive_max_model_len_and_key`).
_CONTEXT_KEYS = ("max_position_embeddings", "n_positions", "max_seq_len",
                 "seq_length", "model_max_length", "max_target_positions",
                 "max_sequence_length", "max_seq_length", "seq_len")
# A tokenizer with no limit of its own writes a huge number.
_NO_LIMIT = 10**9


def text_config(config: Mapping[str, Any]) -> Mapping[str, Any]:
  """The language model's part of ``config``: a multimodal checkpoint keeps
    it under `text_config`."""
  nested = config.get("text_config")
  return nested if isinstance(nested, Mapping) else config


def _limit(value: Any) -> int | None:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return int(value) if 0 < value < _NO_LIMIT else None


def native_context(
    config: Mapping[str, Any],
    tokenizer_config: Mapping[str, Any] | None = None) -> int | None:
  """The longest context every vLLM release accepts for this checkpoint, or
    None when its files name no limit."""
  text = text_config(config)
  limits = [_limit(text.get(key)) for key in _CONTEXT_KEYS]
  if tokenizer_config:
    limits.append(_limit(tokenizer_config.get("model_max_length")))
  found = [limit for limit in limits if limit is not None]
  return min(found) if found else None


def kv_bytes_per_token(config: Mapping[str, Any],
                       dtype_bytes: int = 2) -> int | None:
  """KV-cache bytes one token costs, from a config.json dict.

    2 (K and V) x layers x key-value heads x head size x dtype bytes. Qwen3
    4B (36 x 8 x 128, float16) is 144 KiB a token: the "1.12 GiB KV cache is
    needed" vLLM reported for 8,192 tokens on the 2026-07-29 run. None when
    the config lacks the geometry.
    """
  layers = config.get("num_hidden_layers")
  kv_heads = config.get("num_key_value_heads") or config.get(
      "num_attention_heads")
  head_dim = config.get("head_dim")
  if head_dim is None:
    hidden = config.get("hidden_size")
    heads = config.get("num_attention_heads")
    if hidden and heads:
      head_dim = hidden // heads
  if not (layers and kv_heads and head_dim):
    return None
  return 2 * int(layers) * int(kv_heads) * int(head_dim) * dtype_bytes


def fit_context(
    requested: int,
    *,
    budget_bytes: int,
    weights_bytes: int,
    kv_bytes_per_token: int,  # pylint: disable=redefined-outer-name
    overhead_bytes: int = NON_KV_OVERHEAD_BYTES,
) -> int:
  """The longest context ``budget_bytes`` hosts, at most ``requested``.

    vLLM's own check (`_check_enough_kv_cache_memory`) as arithmetic: what
    the budget leaves after the weights and the overhead, divided by the
    cost of a token, down to a whole block. 0 when not one block fits.
    """
  kv_budget = budget_bytes - weights_bytes - overhead_bytes
  if kv_budget <= 0:
    return 0
  fitted = (kv_budget // kv_bytes_per_token) // CONTEXT_ALIGN * CONTEXT_ALIGN
  return min(int(requested), int(fitted))


def card_budget(memory_bytes: int, free_bytes: int | None = None) -> int:
  """What vLLM may take of a card: `MEMORY_SHARE` of it, and never more
    than what is free less the margin. A card with nothing else on it when
    ``free_bytes`` is not given."""
  share = int(MEMORY_SHARE * memory_bytes)
  if free_bytes is None:
    return share
  return min(free_bytes - MEMORY_MARGIN_BYTES, share)


@dataclass(frozen=True)
class CheckpointFacts:
  """What a checkpoint directory says of itself."""
  config: Mapping[str, Any]
  context: int | None
  dtype: str
  model_type: str


def read_json(path: Path) -> dict[str, Any] | None:
  """``path`` as a JSON object, or None when it is absent or unreadable."""
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError):
    return None
  return data if isinstance(data, dict) else None


def checkpoint_facts(model_dir: str | Path) -> CheckpointFacts | None:
  """The facts of the checkpoint in ``model_dir``, or None without a
    readable config.json."""
  folder = Path(model_dir)
  config = read_json(folder / "config.json")
  if config is None:
    return None
  return CheckpointFacts(
      config=config,
      context=native_context(config,
                             read_json(folder / "tokenizer_config.json")),
      dtype=str(config.get("torch_dtype") or config.get("dtype") or ""),
      model_type=str(config.get("model_type") or ""),
  )


def capped_context(requested: int | None, native: int | None) -> int | None:
  """The context a server is started with: ``requested``, never above the
    checkpoint's own. None = start it without a cap."""
  if requested is None:
    return None
  if native is None:
    return requested
  return min(requested, native)


__all__ = [
    "CONTEXT_ALIGN",
    "MEMORY_MARGIN_BYTES",
    "MEMORY_SHARE",
    "MIN_POOL_CONTEXT",
    "NON_KV_OVERHEAD_BYTES",
    "CheckpointFacts",
    "capped_context",
    "card_budget",
    "checkpoint_facts",
    "fit_context",
    "kv_bytes_per_token",
    "native_context",
    "read_json",
    "text_config",
]
