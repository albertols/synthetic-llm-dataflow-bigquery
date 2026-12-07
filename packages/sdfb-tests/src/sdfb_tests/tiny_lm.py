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
"""A causal language model small enough to fine-tune inside a unit test.

`write_tiny_model` writes a model directory the way a real one is laid out
(config.json, tokenizer files, model.safetensors), so `b4_great` loads it
through the code path it uses for a real base model. The model is a
randomly initialised GPT-2 of a few tens of thousands of parameters (two
layers, 32 wide); its tokenizer is word-level and its vocabulary is the
words of the test's own rows, written as `b4_great` writes them. Fitting
and sampling take a second or two on a CPU.

What such a model learns in that time is the grammar: one pair per column,
values of the column's type. It does not learn which values go together;
that takes the pretrained model a launch uses, and is not asserted on it.

Nothing is downloaded and nothing under `models/` is read. `torch`,
`transformers` and `tokenizers` are imported inside the function: tests
that call it carry the `torch` marker (ADR 0053).

Design: docs/DESIGN.md §2 Engines
(ADR 0053).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from sdfb_core.config.model import GeneratorConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.engines.b2_library.fidelity import profile_table
from sdfb_core.engines.b4_great.serialise import (NULL_TEXT, encode_pair,
                                                  plan_columns)
from sdfb_core.engines.base import GenerationContext

_UNKNOWN, _END = "<unk>", "<end>"


def vocabulary(schema: TableSchema, rows: Sequence[dict]) -> list[str]:
  """Every word a sentence of ``rows`` can hold, with and without the comma
  that ends a pair."""
  codecs, _ = plan_columns(schema, profile_table(schema, list(rows)), ())
  words = {"is", NULL_TEXT}
  for row in rows:
    for codec in codecs:
      words.update((encode_pair(codec, row.get(codec.name)) or "").split())
  return sorted(words | {f"{word}," for word in words})


def write_tiny_model(directory: Path,
                     schema: TableSchema,
                     rows: Sequence[dict],
                     *,
                     context: int = 64,
                     width: int = 32,
                     layers: int = 2) -> str:
  """Write the model directory and return its path."""
  import torch
  from tokenizers import Tokenizer, models, pre_tokenizers
  from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

  words = [_UNKNOWN, _END, *vocabulary(schema, rows)]
  vocab = {word: index for index, word in enumerate(words)}
  tokenizer = Tokenizer(models.WordLevel(vocab=vocab, unk_token=_UNKNOWN))
  tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
  PreTrainedTokenizerFast(
      tokenizer_object=tokenizer, eos_token=_END,
      unk_token=_UNKNOWN).save_pretrained(directory)
  torch.manual_seed(0)
  config = GPT2Config(  # pylint: disable=unexpected-keyword-arg  # transformers declares these fields at run time
      vocab_size=len(vocab),
      n_positions=context,
      n_embd=width,
      n_layer=layers,
      n_head=2,
      bos_token_id=vocab[_END],
      eos_token_id=vocab[_END])
  GPT2LMHeadModel(config).save_pretrained(directory, safe_serialization=True)
  return str(directory)


# A fit the tiny model completes in a second or two and that leaves most
# sampled rows valid; a test overrides what it is about.
_FAST_FIT = {
    "fit_steps": 600,
    "fit_seconds_max": 60,
    "fit_batch_size": 16,
    "learning_rate": 0.01,
    "sample_batch": 64,
}


def with_tiny_model(ctx: GenerationContext,
                    directory: Path,
                    *,
                    context: int = 64,
                    width: int = 32,
                    layers: int = 2,
                    **great: object) -> GenerationContext:
  """``ctx`` configured for `b4_great`, with a tiny base model written into
  ``directory`` for its table. ``great`` overrides keys of the `great`
  section; ``context``, ``width`` and ``layers`` size the model."""
  base = write_tiny_model(
      directory,
      ctx.table_schema,
      ctx.reference_rows,
      context=context,
      width=width,
      layers=layers)
  config = GeneratorConfig.model_validate(
      {"great": {
          **_FAST_FIT, "base_model_uri": base,
          **great
      }})
  return ctx.model_copy(update={"generator_config": config})
