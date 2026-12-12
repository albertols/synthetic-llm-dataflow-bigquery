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
"""A base model small enough to fit in seconds on a CPU, built on the spot.

No weight is downloaded: the model is a randomly initialised two-layer Llama
and its tokenizer is trained here on a few lines of JSON. The directory is
named after a family NeMo Safe Synthesizer knows, which is how it picks one.

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

# Test module: pytest fixtures are intentional.
# pylint: disable=redefined-outer-name,import-outside-toplevel

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

COLUMNS = [
    {
        "name": "status",
        "wire": "str",
        "nullable": False
    },
    {
        "name": "quantity",
        "wire": "int",
        "nullable": True
    },
    {
        "name": "ratio",
        "wire": "float",
        "nullable": True
    },
    {
        "name": "shipped",
        "wire": "bool",
        "nullable": True
    },
]


def rows(n: int = 240) -> list[dict]:
  return [{
      "status": ("open", "paid", "void")[i % 3],
      "quantity": None if i % 5 == 0 else 1 + i % 4,
      "ratio": round(0.25 * (i % 9), 2),
      "shipped": i % 2 == 0,
  } for i in range(n)]


@pytest.fixture(scope="session")
def tiny_model(tmp_path_factory) -> Path:
  """A directory holding a tiny Llama and its tokenizer, named `tinyllama`."""
  from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
  from transformers import LlamaConfig, LlamaForCausalLM, PreTrainedTokenizerFast

  directory = tmp_path_factory.mktemp("models") / "tinyllama-test"
  directory.mkdir()
  tokenizer = Tokenizer(models.BPE(unk_token="<unk>"))
  tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
  tokenizer.decoder = decoders.ByteLevel()
  corpus = [json.dumps(row) for row in rows(200)] + [
      "[INST] Generate a JSONL dataset with the following columns: [/INST]"
  ]
  tokenizer.train_from_iterator(
      corpus,
      trainers.BpeTrainer(
          vocab_size=384,
          special_tokens=["<unk>", "<s>", "</s>"],
          initial_alphabet=pre_tokenizers.ByteLevel.alphabet()))
  fast = PreTrainedTokenizerFast(
      tokenizer_object=tokenizer,
      unk_token="<unk>",
      bos_token="<s>",
      eos_token="</s>",
      pad_token="</s>")
  fast.save_pretrained(directory)
  config = LlamaConfig(
      vocab_size=len(fast),
      hidden_size=48,
      intermediate_size=96,
      num_hidden_layers=2,
      num_attention_heads=4,
      max_position_embeddings=2048,
      bos_token_id=fast.bos_token_id,
      eos_token_id=fast.eos_token_id,
      pad_token_id=fast.pad_token_id)
  LlamaForCausalLM(config).save_pretrained(directory)
  return directory


@pytest.fixture
def job(tmp_path, tiny_model) -> dict:
  """A fit job as the generator writes one."""
  rows_path = tmp_path / "rows.jsonl"
  rows_path.write_text(
      "\n".join(json.dumps(row, separators=(",", ":")) for row in rows()),
      encoding="utf-8")
  return {
      "key": "0123456789abcdef",
      "spec": {
          "spec_version": 1,
          "runtime": "sdfb-nemo/1",
          "table": "demo.shop.orders",
          "reference_digest": "digest-1",
          "base_model": str(tiny_model),
          "columns": COLUMNS,
          "context_tokens": 1024,
          "gpu": "l4",
          "fit_records": 240,
          "fit_seconds_cap": 120,
          "records_per_example": None,
          "lora_rank": 8,
          "seed": 11,
      },
      "rows_path": str(rows_path),
      "base_model_dir": str(tiny_model),
      "out_dir": str(tmp_path / "out"),
      "work_dir": str(tmp_path / "work"),
      "device": "cpu",
      "heartbeat_seconds": 1,
  }


def run_fit(job: dict, tmp_path: Path) -> subprocess.CompletedProcess:
  """Run the fit the way the generator does: a process of its own."""
  job_path = tmp_path / "job.json"
  job_path.write_text(json.dumps(job), encoding="utf-8")
  return subprocess.run(
      [sys.executable, "-m", "sdfb_nemo.train", "--job",
       str(job_path)],
      capture_output=True,
      text=True,
      check=False,
      timeout=540)
