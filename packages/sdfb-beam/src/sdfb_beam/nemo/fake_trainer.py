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
"""A fit that trains nothing, for a launch with no model
(`serving.client_type: fake`).

It writes what a real fit writes for generation to replay: a manifest whose
prompt names the model's columns the way NeMo Safe Synthesizer's does. With
`FakeModelClient.complete_text` answering that prompt, a launch walks the
whole graph (the fit stage, its barrier, the engine, the writes) on a CPU
worker with no weights. There is no adapter file: nothing serves one.

Beside the manifest it leaves the curve a fit leaves (ADR 0056), the same
few points every time, so the launch's `adapter_fits` row is whole too.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

from __future__ import annotations

import json
from pathlib import Path

from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    AdapterManifest,
    FitPlan,
    FitReport,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.telemetry import PROGRESS_NAME

# NeMo Safe Synthesizer's default instruction and its `"column":<unk>`
# schema, in the plain template of its TinyLlama family.
_PROMPT = ("[INST] Generate a JSONL dataset with the following columns:  "
           "{schema} [/INST]")
FAKE_DEVICE = "none"
# A curve that falls, as one does: five logged steps, ten seconds apart.
FAKE_LOSSES = (1.0, 0.7, 0.5, 0.4, 0.35)
FAKE_PARAMETERS = {"total": 1_000_000, "trainable": 8_000}


def fake_progress(plan: FitPlan) -> dict:
  """The curve file a fit of ``plan`` would leave, with nothing trained."""
  return {
      "progress_version": 1,
      "key": plan.spec.key(),
      "logged": len(FAKE_LOSSES),
      "points": [{
          "step": step,
          "seconds": 10.0 * step,
          "loss": loss,
          "learning_rate": 2e-4 * (len(FAKE_LOSSES) - step) / len(FAKE_LOSSES),
          "memory_gb": None,
      } for step, loss in enumerate(FAKE_LOSSES, start=1)],
      "training": {
          "per_device_train_batch_size": 1,
          "gradient_accumulation_steps": 8,
          "learning_rate": 2e-4,
      },
      "parameters": dict(FAKE_PARAMETERS),
  }


def fake_manifest(plan: FitPlan, *, rows: int = 0) -> AdapterManifest:
  """The manifest a fit of ``plan`` would leave, with nothing trained."""
  names = tuple(column.name for column in plan.columns)
  return AdapterManifest(
      key=plan.spec.key(),
      fit=FitReport(
          status="fitted",
          rows=rows,
          optimizer_steps=len(FAKE_LOSSES),
          planned_steps=len(FAKE_LOSSES),
          loss_first=FAKE_LOSSES[0],
          loss_last=FAKE_LOSSES[-1],
          stopped_by="records",
          device=FAKE_DEVICE,
      ),
      columns=names,
      prompt=_PROMPT.format(schema=",".join(
          f'"{name}":<unk>' for name in names)),
      max_tokens=256,
      records_per_example=3,
      context_tokens=plan.spec.context_tokens,
      base_family="fake",
      versions={"runtime": plan.spec.runtime},
  )


class FakeAdapterTrainer:
  """Stands where the subprocess trainer stands; writes a manifest only."""

  # Nothing is trained: a launch with the fake client pulls no weights.
  needs_base_model = False

  def fit(
      self,
      plan: FitPlan,
      rows: list[dict],
      out_dir: str,
      *,
      # The subprocess trainer's signature; nothing is read or scratched.
      base_model_dir: str = "",  # pylint: disable=unused-argument
      scratch_dir: str = "",  # pylint: disable=unused-argument
  ) -> int:
    """Write the fake manifest of ``plan`` into ``out_dir``; return the
        status of a fit that succeeded."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / PROGRESS_NAME).write_text(
        json.dumps(fake_progress(plan)), encoding="utf-8")
    (out / MANIFEST_NAME).write_text(
        fake_manifest(plan, rows=len(rows)).model_dump_json(indent=1),
        encoding="utf-8")
    return 0


__all__ = [
    "FAKE_DEVICE",
    "FAKE_LOSSES",
    "FAKE_PARAMETERS",
    "FakeAdapterTrainer",
    "fake_manifest",
    "fake_progress",
]
