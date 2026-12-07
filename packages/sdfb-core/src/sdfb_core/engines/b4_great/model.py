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
"""The causal language model of b4_great: load, fine-tune, sample (ADR 0053).

`RowModel` is the only code of the engine that touches `torch` and
`transformers`, and it imports them inside its functions: importing this
module needs neither.

  load     from a LOCAL DIRECTORY, offline. `HF_HUB_OFFLINE` and
           `TRANSFORMERS_OFFLINE` are set before `transformers` is imported
           and every load passes `local_files_only=True`; the weights are
           read as safetensors, never as a pickle.
  fit      causal-LM fine-tuning on sentences, capped in steps and in
           wall-clock time. The caller hands a function that writes a
           batch, so a row is written in a new column order every time it
           is drawn.
  sample   ancestral sampling at a temperature from a start prompt, in one
           batch of equal prompts (no padding). A sequence that does not
           end inside the token budget comes back as None.

The fine-tuned weights stay in this process's memory: nothing is written to
disk and nothing is pickled.

The device is CUDA when there is one and the CPU otherwise. Apple's MPS is
never picked: on a development Mac it shares its memory with the local
model server (ADR 0047).

Design: docs/DESIGN.md §2 Engines; §3 Serving; §6 Throughput
(ADR 0034, 0047, 0053).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

# Steps the learning rate climbs over before its linear decay.
_WARMUP_STEPS = 20
_GRADIENT_CLIP = 1.0
# The loss reported as final is the mean of this many last steps.
_FINAL_LOSS_STEPS = 20

_OFFLINE_ENV = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")


class BaseModelError(RuntimeError):
  """`great.base_model_uri` does not name a usable local model."""


@dataclass(frozen=True)
class FitReport:
  """What one fine-tuning did."""

  steps: int
  seconds: float
  loss_first: float | None
  loss: float | None
  stopped_by: str  # "steps" | "wall_clock"
  device: str


def resolve_base_model(uri: str) -> str:
  """``uri`` when it is an existing local directory; an error that says
  what to do otherwise. Never a hub name, never a remote location."""
  if not uri or not uri.strip():
    raise BaseModelError(
        "b4_great needs a base model: great.base_model_uri is empty. Set it, "
        "in the launch's config file, to a LOCAL directory that holds a "
        "causal language model (config.json, the tokenizer files, "
        "model.safetensors). `scripts/local/bootstrap_macos.sh "
        "--great_weights` fetches distilgpt2 once into models/distilgpt2/v1.")
  if not os.path.isdir(uri):
    raise BaseModelError(
        f"great.base_model_uri={uri!r} is not an existing local directory. "
        "b4_great loads its base model from disk only: a hub name "
        "(org/model) or a remote location is refused, and nothing is "
        "downloaded at run time.")
  return uri


def pick_device(torch: Any) -> str:
  """CUDA when available, else the CPU. Never MPS."""
  cuda = getattr(torch, "cuda", None)
  return "cuda" if cuda is not None and cuda.is_available() else "cpu"


class RowModel:
  """A causal language model over row sentences, on one device."""

  # transformers' lazy module is not safe to import from several threads
  # at once (the embedder's finding, `rag/embedding.py`).
  _load_lock = threading.Lock()

  def __init__(self, torch: Any, tokenizer: Any, model: Any,
               device: str) -> None:
    self._torch = torch
    self._tokenizer = tokenizer
    self._model = model
    self.device = device
    self._eos = int(tokenizer.eos_token_id)
    # One engine serves every thread of its process (ADR 0034); the model
    # and the global torch seed are used by one of them at a time.
    self._lock = threading.Lock()

  @classmethod
  def load(cls, base_dir: str) -> RowModel:
    """Load the tokenizer and the weights from ``base_dir``, offline."""
    base_dir = resolve_base_model(base_dir)
    with cls._load_lock:
      for name in _OFFLINE_ENV:
        os.environ[name] = "1"
      import torch
      from transformers import AutoModelForCausalLM, AutoTokenizer

      # Any: these are typed only where the `embedding` extra is installed.
      tokenizer: Any = AutoTokenizer.from_pretrained(
          base_dir, local_files_only=True)
      if tokenizer.eos_token_id is None:
        raise BaseModelError(
            f"the tokenizer in {base_dir!r} has no end-of-sequence token; "
            "b4_great marks where a row starts and ends with it")
      model: Any = AutoModelForCausalLM.from_pretrained(
          base_dir, local_files_only=True, use_safetensors=True)
      device = pick_device(torch)
      model.to(device)
      model.eval()
    return cls(torch, tokenizer, model, device)

  @property
  def context(self) -> int:
    """Tokens the model reads at once."""
    config = self._model.config
    for name in ("n_positions", "max_position_embeddings", "n_ctx"):
      size = getattr(config, name, None)
      if isinstance(size, int) and size > 0:
        return size
    raise BaseModelError("the base model's config does not state its context")

  def token_ids(self, text: str) -> list[int]:
    return list(self._tokenizer(text)["input_ids"])

  def count_tokens(self, text: str) -> int:
    """Tokens of ``text`` alone, without the two that frame a row."""
    return len(self.token_ids(text))

  def fit(
      self,
      next_batch: Callable[[], Sequence[str]],
      *,
      steps: int,
      seconds_max: float,
      learning_rate: float,
      seed: int,
  ) -> FitReport:
    """Fine-tune on the sentences ``next_batch`` writes, one batch a step,
    until ``steps`` are done or ``seconds_max`` have passed."""
    torch = self._torch
    with self._lock:
      torch.manual_seed(seed)
      model = self._model
      model.train()
      optimizer = torch.optim.AdamW(
          model.parameters(), lr=learning_rate, weight_decay=0.0)
      schedule = torch.optim.lr_scheduler.LambdaLR(
          optimizer, lambda step: min(1.0, (step + 1) / _WARMUP_STEPS) * max(
              0.0, 1 - step / steps))
      losses: list[float] = []
      stopped_by = "steps"
      started = time.perf_counter()
      try:
        while len(losses) < steps:
          if time.perf_counter() - started > seconds_max:
            stopped_by = "wall_clock"
            break
          ids, mask, labels = self._training_tensors(next_batch())
          loss = model(input_ids=ids, attention_mask=mask, labels=labels).loss
          loss.backward()
          torch.nn.utils.clip_grad_norm_(model.parameters(), _GRADIENT_CLIP)
          optimizer.step()
          schedule.step()
          optimizer.zero_grad()
          losses.append(float(loss.item()))
      finally:
        model.eval()
      seconds = time.perf_counter() - started
    last = losses[-_FINAL_LOSS_STEPS:]
    return FitReport(
        steps=len(losses),
        seconds=seconds,
        loss_first=losses[0] if losses else None,
        loss=sum(last) / len(last) if last else None,
        stopped_by=stopped_by,
        device=self.device,
    )

  def _training_tensors(self, sentences: Sequence[str]) -> tuple[Any, Any, Any]:
    """Each sentence framed by the end-of-sequence token, padded to the
    longest of the batch; padding is masked and carries no loss."""
    torch = self._torch
    rows = [[self._eos, *self.token_ids(text), self._eos] for text in sentences]
    width = max(len(row) for row in rows)
    ids = torch.full((len(rows), width), self._eos, dtype=torch.long)
    labels = torch.full((len(rows), width), -100, dtype=torch.long)
    mask = torch.zeros((len(rows), width), dtype=torch.long)
    for at, row in enumerate(rows):
      tokens = torch.tensor(row, dtype=torch.long)
      ids[at, :len(row)] = tokens
      labels[at, :len(row)] = tokens
      mask[at, :len(row)] = 1
    return ids.to(self.device), mask.to(self.device), labels.to(self.device)

  def sample(
      self,
      prompt: str,
      count: int,
      *,
      temperature: float,
      max_new_tokens: int,
      seed: int | None,
  ) -> list[str | None]:
    """``count`` sentences that start with ``prompt`` (which may be empty),
    the prompt included. None stands for a sequence that did not end
    within ``max_new_tokens``."""
    torch = self._torch
    start = [self._eos, *(self.token_ids(prompt) if prompt else [])]
    with self._lock:
      if seed is not None:
        torch.manual_seed(seed)
      ids = torch.tensor([start] * count, dtype=torch.long, device=self.device)
      with torch.no_grad():
        out = self._model.generate(
            input_ids=ids,
            attention_mask=torch.ones_like(ids),
            do_sample=True,
            temperature=temperature,
            top_k=0,
            top_p=1.0,
            max_new_tokens=max_new_tokens,
            pad_token_id=self._eos,
            eos_token_id=self._eos,
        )
      sequences = out.cpu().tolist()
    sentences: list[str | None] = []
    for sequence in sequences:
      body = sequence[1:]
      if self._eos not in body[len(start) - 1:]:
        sentences.append(None)
        continue
      sentences.append(self._tokenizer.decode(body[:body.index(self._eos)]))
    return sentences

  def release(self) -> None:
    """Drop the weights and hand the device's cache back."""
    with self._lock:
      self._model = None
      if self.device == "cuda":
        self._torch.cuda.empty_cache()
