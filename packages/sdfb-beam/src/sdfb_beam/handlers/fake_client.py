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
"""Deterministic `ModelClient` for laptop / DirectRunner testing.

Two construction modes (exactly one must be given):

  - `canned`: `FakeModelClient(responses=[{...}, {...}])`
      Cycles through the response list in order, one per `generate_json`
      call (regardless of `n` — `n` advances the cursor by `n`). Use when
      a test needs known outputs in known order.

  - `echo`: `FakeModelClient(reference_pool=[{...}, ...])`
      For each requested record, hashes `(prompt, json_schema, idx, seed)`
      to pick an index into the pool. Same hash key → same draw, across
      processes / Beam workers. Use for DirectRunner end-to-end tests and
      reproducibility checks.

Schema-aware (generate-from-schema) mode is intentionally not
implemented: real LLM outputs are noisy, and the `reference_pool`
strategy gives the engine valid records to round-trip through the
validation stack — closer to what production looks like with a
constrained-decoding-enabled vLLM.

The class is a structural `ModelClient` (Protocol; runtime-checkable).
It does not subclass anything from `sdfb_core.engines.base` — engines
test interchangeability via `isinstance(client, ModelClient)`. It is a
`TextCompletionClient` too (ADR 0054): `complete_text` answers a schema
prompt with JSON lines of the same rows.

Design: docs/DESIGN.md §2 Engines; §7 Validation and the dead-letter queue
(ADR 0054, 0056).
"""

# f-string fields keep single quotes: yapf 0.43 cannot parse PEP 701
# quote reuse, and pylint reads those quotes as inconsistent.
# pylint: disable=inconsistent-quotes

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from sdfb_core.engines.base import Completion

from sdfb_beam.handlers.serving_meter import ServingMeter

# The columns a schema prompt names, as NeMo Safe Synthesizer writes one:
# `"column":<unk>` for each (ADR 0054).
_PROMPT_COLUMN = re.compile(r'"([^"]+)":<unk>')
# Records in one fake completion: more than one, so a caller that expects
# several rows per completion is exercised.
FAKE_RECORDS_PER_COMPLETION = 3


class _Usage(NamedTuple):
  """What a completion's `usage` holds."""

  prompt_tokens: int
  completion_tokens: int


class FakeModelClient:
  """Deterministic test/dev implementation of the `ModelClient` Protocol."""

  def __init__(
      self,
      *,
      responses: list[dict] | None = None,
      reference_pool: list[dict] | None = None,
  ) -> None:
    if (responses is None) == (reference_pool is None):
      raise ValueError(
          "FakeModelClient: pass exactly one of `responses=` or "
          "`reference_pool=`. Got "
          f"responses={'set' if responses is not None else 'unset'}, "
          f"reference_pool={'set' if reference_pool is not None else 'unset'}.")
    self._responses: list[dict] | None = list(responses) if responses else None
    self._reference_pool: list[dict] | None = (
        list(reference_pool) if reference_pool else None)
    self._mode: str = "canned" if responses else "echo"
    self._idx: int = 0
    self.call_count: int = 0
    # ADR 0054 — the rows `complete_text` echoes for one adapter, by the
    # name requests send as `model`. A launch with the fake client fills
    # it per table (`sdfb_beam.nemo.launch.serve_adapters`), so one fake
    # serves every table of a job as a model server serves every adapter.
    self.adapter_pools: dict[str, list[dict]] = {}
    # The schema each `complete_text` call was given (None: unguided).
    self.schemas_seen: list[Mapping[str, object] | None] = []
    # ADR 0056: the requests counted for `serving_telemetry` rows, as the
    # vLLM client counts its own. None until `meter_requests` asks.
    self._meter: ServingMeter | None = None

  @property
  def mode(self) -> str:
    return self._mode

  def generate_json(
      self,
      prompt: str,
      json_schema: dict,
      *,
      # ModelClient Protocol signature; the fake ignores the sampling knobs.
      max_tokens: int = 2048,  # pylint: disable=unused-argument
      temperature: float = 0.7,  # pylint: disable=unused-argument
      n: int = 1,
      seed: int | None = None,
      top_p: float | None = None,  # pylint: disable=unused-argument
      top_k: int | None = None,  # pylint: disable=unused-argument
  ) -> list[dict]:
    self.call_count += 1
    if self._mode == "canned":
      assert self._responses is not None
      out: list[dict] = []
      for _ in range(n):
        out.append(self._responses[self._idx % len(self._responses)])
        self._idx += 1
      return out

    # echo mode
    assert self._reference_pool is not None
    pool = self._reference_pool
    out = []
    for i in range(n):
      h = self._hash(prompt, json_schema, i, seed)
      out.append(pool[h % len(pool)])
    return out

  def complete_text(
      self,
      prompt: str,
      *,
      # TextCompletionClient Protocol signature; the fake ignores the
      # sampling knobs and serves any model name.
      model: str,
      seeds: Sequence[int],
      max_tokens: int,  # pylint: disable=unused-argument
      temperature: float,  # pylint: disable=unused-argument
      top_p: float = 1.0,  # pylint: disable=unused-argument
      repetition_penalty: float = 1.0,  # pylint: disable=unused-argument
      max_in_flight: int = 64,  # pylint: disable=unused-argument
      json_schema: Mapping[str, object] | None = None,
  ) -> list[Completion]:
    """One completion per seed, as a fine-tuned row model writes them:
        `FAKE_RECORDS_PER_COMPLETION` JSON lines, each holding the columns
        the prompt names; one line, as a server held to ``json_schema``
        writes, when a schema is given. The values are this fake's own rows: the canned
        ones in order, or a pool's picked by hash of (prompt, seed,
        position), so the same seed gives the same text. The pool is
        ``model``'s when `adapter_pools` holds one, the fake's own
        otherwise."""
    self.call_count += 1
    self.schemas_seen.append(json_schema)
    columns = _PROMPT_COLUMN.findall(prompt)
    adapter_pool = self.adapter_pools.get(model)
    records = 1 if json_schema is not None else FAKE_RECORDS_PER_COMPLETION
    completions = []
    for seed in seeds:
      lines = []
      for position in range(records):
        if adapter_pool:
          row = adapter_pool[self._hash(prompt, {}, position, seed) %
                             len(adapter_pool)]
        elif self._mode == "canned":
          assert self._responses is not None
          row = self._responses[self._idx % len(self._responses)]
          self._idx += 1
        else:
          assert self._reference_pool is not None
          pool = self._reference_pool
          row = pool[self._hash(prompt, {}, position, seed) % len(pool)]
        lines.append(
            json.dumps({name: row.get(name) for name in columns},
                       default=str,
                       separators=(",", ":")))
      completions.append(
          Completion(text="\n".join(lines), finish_reason="stop"))
    if self._meter is not None:
      # A server's `usage`, counted in words: the same call, the same
      # numbers.
      asked = len(prompt.split())
      self._meter.begin()
      self._meter.end([(0.0, _Usage(asked, len(completion.text.split())))
                       for completion in completions])
    return completions

  def meter_requests(self, sample_seconds: float) -> None:  # pylint: disable=unused-argument
    """Count `complete_text` requests from now on (ADR 0056). There is no
        server to sample, whatever ``sample_seconds`` says."""
    if self._meter is None:
      self._meter = ServingMeter()

  def drain_telemetry(self) -> dict[str, Any] | None:
    """What was counted since the last call, as columns of a
        `serving_telemetry` row; None when nothing was."""
    row = self._meter.drain() if self._meter is not None else None
    if row is not None:
      row["server"] = {"fake": True}
    return row

  @staticmethod
  def _hash(
      prompt: str,
      json_schema: dict[str, Any],
      idx: int,
      seed: int | None,
  ) -> int:
    h = hashlib.sha256()
    h.update(prompt.encode("utf-8"))
    h.update(b"\x00")
    h.update(
        json.dumps(json_schema, sort_keys=True, default=str).encode("utf-8"))
    h.update(b"\x00")
    h.update(str(idx).encode("utf-8"))
    if seed is not None:
      h.update(b"\x00")
      h.update(str(seed).encode("utf-8"))
    # First 8 bytes → 64-bit int; plenty of room for pool indices.
    return int.from_bytes(h.digest()[:8], "big")
