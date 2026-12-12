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
"""

from __future__ import annotations

from pathlib import Path

from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    AdapterManifest,
    FitPlan,
    FitReport,
)

# NeMo Safe Synthesizer's default instruction and its `"column":<unk>`
# schema, in the plain template of its TinyLlama family.
_PROMPT = ("[INST] Generate a JSONL dataset with the following columns:  "
           "{schema} [/INST]")
FAKE_DEVICE = "none"


def fake_manifest(plan: FitPlan, *, rows: int = 0) -> AdapterManifest:
  """The manifest a fit of ``plan`` would leave, with nothing trained."""
  names = tuple(column.name for column in plan.columns)
  return AdapterManifest(
      key=plan.spec.key(),
      fit=FitReport(
          status="fitted",
          rows=rows,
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
    (out / MANIFEST_NAME).write_text(
        fake_manifest(plan, rows=len(rows)).model_dump_json(indent=1),
        encoding="utf-8")
    return 0


__all__ = ["FAKE_DEVICE", "FakeAdapterTrainer", "fake_manifest"]
