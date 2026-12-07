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
"""`b3_diffusion` through the Beam pipeline, in process (ADR 0052).

The engine fits a PyTorch model, so these carry the opt-in `torch` marker:

    uv run pytest -m torch -q

The pipeline, its validation stages and its sinks are the ones every engine
runs through; nothing here is specific to the runner. Every row is invented.

Design: docs/DESIGN.md §2 Engines
(ADR 0052).
"""

from __future__ import annotations

import json
from pathlib import Path

import apache_beam as beam
import numpy as np
import pytest
from apache_beam.options.pipeline_options import PipelineOptions
from sdfb_beam.io.local_sinks import WriteToJsonLines
from sdfb_beam.pipeline import PipelineConfig, build_pipeline
from sdfb_core.config.model import GeneratorConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.validation import Thresholds
from sdfb_tests.fakes import FakeModelClient

pytestmark = [pytest.mark.torch, pytest.mark.integration]

_ROWS = 120
_CONFIG = GeneratorConfig.model_validate({
    "diffusion": {
        "fit_steps": 1500,
        "batch_rows": 256,
        "hidden_width": 128,
        "layers": 3,
        "max_encoded_width": 64,
    }
})


def _schema(plan_max_length: int) -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_accounts"
      },
      "primary_keys": ["account_id"],
      "schema": [
          {
              "name": "account_id",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "plan",
              "type": "STRING",
              "mode": "REQUIRED",
              "max_length": plan_max_length
          },
          {
              "name": "seats",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "monthly_fee",
              "type": "NUMERIC",
              "mode": "NULLABLE",
              "precision": 10,
              "scale": 2
          },
          # A continuous column: without one, a third of the rows are the
          # same solo account and the pipeline rejects the repeats
          # (`row.duplicate`), whatever the engine.
          {
              "name": "usage_gb",
              "type": "FLOAT64",
              "mode": "REQUIRED"
          },
      ],
  })


def _reference() -> list[dict]:
  rng = np.random.default_rng(31)
  rows = []
  for i in range(400):
    plan = ["solo", "team", "company"][int(rng.choice(3, p=[0.5, 0.3, 0.2]))]
    seats = int({
        "solo": 1,
        "team": rng.integers(2, 20),
        "company": rng.integers(20, 400)
    }[plan])
    rows.append({
        "account_id": 5_000 + i,
        "plan": plan,
        "seats": seats,
        "monthly_fee": None if i % 6 == 0 else f"{seats * 9.5:.2f}",
        "usage_gb": float(rng.gamma(2.0, 12.0)),
    })
  return rows


def _read(prefix: Path) -> list[dict]:
  rows: list[dict] = []
  for path in sorted(prefix.parent.glob(prefix.name + "*")):
    rows.extend(json.loads(line) for line in path.read_text().splitlines())
  return rows


def _run(tmp: Path, schema: TableSchema, reference: list[dict]) -> dict:
  config = PipelineConfig(
      table_schema=schema,
      engine_name="b3_diffusion",
      model_client=FakeModelClient(reference_pool=reference),
      num_rows=_ROWS,
      batch_size=40,
      seed=5,
      run_id=f"b3-pipeline-{tmp.name}",
      reference_table="p.src.invented_accounts",
      landing_table="p.land.invented_accounts",
      identity_columns=("account_id",),
      thresholds=Thresholds(env="dev", blocker_failure_ratio=1.0),
      fail_on_blocker=False,
      generator_config=_CONFIG,
  )
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_pipeline(
        p,
        reference_rows=reference,
        config=config,
        landing_sink=WriteToJsonLines(str(tmp / "landing"), num_shards=1),
        dlq_sink=WriteToJsonLines(str(tmp / "dlq"), num_shards=1),
        validation_runs_sink=WriteToJsonLines(str(tmp / "vr"), num_shards=1),
    )
  return {
      "landing": _read(tmp / "landing"),
      "dlq": _read(tmp / "dlq"),
      "runs": _read(tmp / "vr"),
  }


def test_a_launch_lands_valid_rows_and_records_the_engine(tmp_path):
  reference = _reference()
  out = _run(tmp_path, _schema(plan_max_length=16), reference)
  assert len(out["landing"]) == _ROWS and not out["dlq"]
  assert len(out["runs"]) == 1
  run = out["runs"][0]
  assert run["engine"] == "b3_diffusion"
  assert run["status"] == "PASSED" and run["valid_count"] == _ROWS
  rows = out["landing"]
  # The key is the pipeline's (identity synthesis), not the model's.
  assert len({r["account_id"] for r in rows}) == _ROWS
  assert {r["plan"] for r in rows} <= {"solo", "team", "company"}
  assert all(1 <= r["seats"] <= 399 for r in rows)
  # The model's own values keep what ties the columns: a solo plan has one
  # seat in the sample, and the fee follows the seats.
  solo = [r for r in rows if r["plan"] == "solo"]
  assert solo and sum(r["seats"] <= 2 for r in solo) / len(solo) > 0.8
  priced = [(r["seats"], float(r["monthly_fee"]))
            for r in rows
            if r["monthly_fee"] is not None]
  seats, fees = np.asarray(priced).T
  # Rank correlation: a few 300-seat accounts would decide Pearson's.
  ranks = [np.argsort(np.argsort(v, kind="stable")) for v in (seats, fees)]
  assert np.corrcoef(ranks[0], ranks[1])[0, 1] > 0.8
  assert any(r["monthly_fee"] is None for r in rows)


def test_a_row_the_contract_refuses_reaches_the_dead_letter_queue(tmp_path):
  """The landing schema says `plan` holds four characters and the sample
    holds `company`. The engine does not drop those rows: the pipeline's
    validation stage rejects each one, with its rule and its error."""
  reference = _reference()
  out = _run(tmp_path, _schema(plan_max_length=4), reference)
  assert out["dlq"], "refused rows must be dead-lettered, not dropped"
  assert len(out["landing"]) + len(out["dlq"]) == _ROWS
  assert {r["plan"] for r in out["landing"]} <= {"solo", "team"}
  for rejected in out["dlq"]:
    assert rejected["rule_id"] and rejected["error_detail"]
    assert "plan" in rejected["error_detail"], rejected
  assert len(out["runs"]) == 1
  run = out["runs"][0]
  assert run["valid_count"] == len(out["landing"])
  assert run["dlq_count"] == len(out["dlq"])
