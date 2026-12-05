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
"""`B4GreatEngine`: a fine-tuned language model writes whole rows (ADR 0053).

Two halves. What needs no model runs everywhere: the registration, the
refusal of a base model that is not a local directory, where the engine is
offered. What fits and samples carries the opt-in `torch` marker and uses a
small randomly initialised model written for the test's own invented rows
(`sdfb_tests.tiny_lm`): no weights are read from `models/`, nothing is
downloaded, and a fit takes a second or two on a CPU.

    uv run pytest -m torch -q
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel,protected-access,redefined-outer-name

from __future__ import annotations

import importlib.util
import json
import logging
import os
import pickle
import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sdfb_core.config.model import DEFAULT_CONFIG, GeneratorConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import (GenerationConfig, GenerationContext,
                               GenerationEngine, get_engine)
from sdfb_core.engines.b2_library import B2LibraryEngine
from sdfb_core.engines.b4_great import B4GreatEngine
from sdfb_core.engines.b4_great.model import BaseModelError
from sdfb_core.observability import parse_milestone
from sdfb_tests.fakes import FakeModelClient

_REPO = Path(__file__).resolve().parents[5]

_SCHEMA = TableSchema.model_validate({
    "table_info": {
        "table_id": "p.d.shipments"
    },
    "schema": [
        {
            "name": "shipment_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "carrier",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "zone",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "parcels",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "fee",
            "type": "NUMERIC",
            "mode": "NULLABLE",
            "precision": 10,
            "scale": 2
        },
        {
            "name": "due_on",
            "type": "DATE",
            "mode": "REQUIRED"
        },
        {
            "name": "depot",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "note",
            "type": "STRING",
            "mode": "NULLABLE"
        },
    ],
    "primary_keys": ["shipment_id"],
})
_ZONE_OF = {"north": "arctic", "south": "tropic", "east": "steppe"}
_MODEL_COLUMNS = ["carrier", "zone", "parcels", "fee", "due_on"]


def _rows(count: int = 90) -> list[dict]:
  """Invented shipments. `zone` is a function of `carrier`."""
  rng = random.Random(4)
  rows = []
  for i in range(count):
    carrier = rng.choice(sorted(_ZONE_OF))
    rows.append({
        "shipment_id": 1000 + i,
        "carrier": carrier,
        "zone": _ZONE_OF[carrier],
        "parcels": rng.randint(1, 6),
        "fee": None if i % 9 == 0 else Decimal(rng.randint(10, 60)) / 10,
        "due_on": date(2026, 3, 1) + timedelta(days=rng.randint(0, 9)),
        "depot": "hub",
        "note": f"leave parcel {i} at door {rng.random()}",
    })
  return rows


def _ctx(rows: list[dict] | None = None, **fields) -> GenerationContext:
  return GenerationContext(
      table_schema=_SCHEMA,
      reference_rows=_rows() if rows is None else rows,
      reference_digest="b4-test",
      pipeline_run_id="b4-run",
      pk_columns=["shipment_id"],
      **fields)


def _client() -> FakeModelClient:
  return FakeModelClient(responses=[{"values": ["ring the bell twice"]}])


def _milestones(caplog, name: str) -> list[dict]:
  parsed = (parse_milestone(r.getMessage()) for r in caplog.records)
  return [m for m in parsed if m and m.get("name") == name]


# --------------------------------------------------- no model needed ------


def test_the_engine_is_registered_and_is_b2_for_what_it_does_not_write():
  assert get_engine("b4_great") is B4GreatEngine
  assert B4GreatEngine.name == "b4_great"
  assert issubclass(B4GreatEngine, B2LibraryEngine)
  assert issubclass(B4GreatEngine, GenerationEngine)


def test_the_defaults_are_the_ones_the_spike_measured():
  great = DEFAULT_CONFIG.great
  assert great.base_model_uri == ""
  # 1.0 keeps the marginals; 0.7 sharpened them (ADR 0053).
  assert great.temperature == 1.0
  assert (great.fit_steps, great.fit_batch_size,
          great.learning_rate) == (1500, 32, 1e-4)
  assert great.sample_batch == 100


def test_an_empty_base_model_stops_setup_and_says_what_to_set():
  engine = B4GreatEngine()
  with pytest.raises(BaseModelError) as refused:
    engine.setup(_client(), _ctx())
  message = str(refused.value)
  assert "great.base_model_uri is empty" in message
  assert "bootstrap_macos.sh --great_weights" in message
  with pytest.raises(RuntimeError):
    list(engine.generate_batch(1, GenerationConfig(seed=1)))


@pytest.mark.parametrize(
    "uri", ["distilgpt2", "some-org/some-model", "gs://bucket/models/m/v1/"])
def test_a_base_model_that_is_not_a_local_directory_is_refused(uri):
  """A hub name is never resolved: the refusal comes before any import of
    torch or transformers, so this test needs neither."""
  config = GeneratorConfig.model_validate({"great": {"base_model_uri": uri}})
  with pytest.raises(BaseModelError, match="not an existing local directory"):
    B4GreatEngine().setup(_client(), _ctx(generator_config=config))


def test_a_file_is_not_a_base_model_directory(tmp_path):
  weights = tmp_path / "model.safetensors"
  weights.write_bytes(b"")
  config = GeneratorConfig.model_validate(
      {"great": {
          "base_model_uri": str(weights)
      }})
  with pytest.raises(BaseModelError):
    B4GreatEngine().setup(_client(), _ctx(generator_config=config))


def test_the_pool_build_branch_fits_no_model(tmp_path, caplog):
  """`BuildFreeTextPoolsDoFn` sets an engine up for its free-text pools and
    never generates with it. A second fine-tuning there would double the
    setup cost of every launch that has a pool store."""
  config = GeneratorConfig.model_validate(
      {"great": {
          "base_model_uri": str(tmp_path)
      }})
  caplog.set_level(logging.INFO)
  engine = B4GreatEngine()
  engine.setup(_client(), _ctx(generator_config=config, pool_branch=True))
  assert engine._row_model is None
  assert not _milestones(caplog, "great_fitted")
  engine.teardown()


def _script(name: str):
  path = _REPO / "scripts" / "local" / f"{name}.py"
  spec = importlib.util.spec_from_file_location(f"b4_local_{name}", path)
  module = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = module
  sys.path.insert(0, str(path.parent))
  try:
    spec.loader.exec_module(module)
  finally:
    sys.path.remove(str(path.parent))
  return module


def test_the_local_launcher_offers_the_engine():
  run_local = _script("run_local")
  args, passthrough = run_local.parse_args(
      ["--table", "customers", "--engine", "b4_great", "--run_id", "r1"])
  assert "--engine=b4_great" in run_local.build_argv(args, passthrough)


def test_the_engine_is_offered_on_the_local_loop_only():
  """This release does not launch it on Dataflow: neither the Composer DAG
    nor the Flex template accepts the name, and the image is unchanged."""
  for path in ("composer/synthetic_beam_bigquery.py",
               "composer/sdfb_batches.py", "docker/flex_template_metadata.json",
               "docker/Dockerfile"):
    assert "b4_great" not in (_REPO / path).read_text(encoding="utf-8"), path
  for script in ("run_local.py", "loop.py"):
    text = (_REPO / "scripts" / "local" / script).read_text(encoding="utf-8")
    assert '"b4_great"' in text, script


# ------------------------------------------------- fit and sample ---------


@pytest.fixture(scope="module")
def fitted(tmp_path_factory):
  """One engine fitted on the invented shipments, and its setup log."""
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(_ctx(), tmp_path_factory.mktemp("tiny-lm"))
  engine = B4GreatEngine()
  handler = _Records()
  logger = logging.getLogger()
  logger.addHandler(handler)
  previous = logger.level
  logger.setLevel(logging.INFO)
  try:
    engine.setup(_client(), ctx)
  finally:
    logger.removeHandler(handler)
    logger.setLevel(previous)
  yield engine, ctx, handler.milestones
  engine.teardown()


class _Records(logging.Handler):
  """Keeps the milestones logged while it is attached."""

  def __init__(self) -> None:
    super().__init__(level=logging.INFO)
    self.milestones: list[dict] = []

  def emit(self, record: logging.LogRecord) -> None:
    parsed = parse_milestone(record.getMessage())
    if parsed:
      self.milestones.append(parsed)


@pytest.mark.torch
def test_setup_reports_the_fit(fitted):
  _, _, milestones = fitted
  fits = [m for m in milestones if m["name"] == "great_fitted"]
  assert len(fits) == 1
  fit = fits[0]
  assert fit["model_columns"] == ",".join(_MODEL_COLUMNS)
  assert int(fit["columns"]) == len(_MODEL_COLUMNS)
  assert (int(fit["steps"]), fit["stopped_by"]) == (600, "steps")
  assert fit["device"] in ("cpu", "cuda")  # never mps
  assert float(fit["loss"]) < float(fit["loss_first"])
  assert float(fit["tokens_per_row"]) > len(_MODEL_COLUMNS) * 3
  assert float(fit["seconds"]) < 60
  assert (int(fit["rows"]), int(fit["rows_skipped"])) == (90, 0)
  # Nothing was left to B.2 that the model could have written.
  assert not [m for m in milestones if m["name"] == "great_columns_fallback"]
  plan = [m for m in milestones if m["name"] == "generation_plan"]
  assert [(m["engine"], m["backend"]) for m in plan] == [("b4_great", "great")]


@pytest.mark.torch
def test_setup_loads_offline(fitted):
  # Set before `transformers` is imported, and left set for the process.
  assert fitted[0]._row_model is not None
  assert os.environ["HF_HUB_OFFLINE"] == "1"
  assert os.environ["TRANSFORMERS_OFFLINE"] == "1"


@pytest.mark.torch
def test_rows_are_typed_and_inside_the_reference_support(fitted, caplog):
  engine, ctx, _ = fitted
  caplog.set_level(logging.INFO)
  out = [
      r.model_dump() for r in engine.generate_batch(
          60, GenerationConfig(seed=5, batch_size=60))
  ]
  assert 30 <= len(out) <= 60
  rows = ctx.reference_rows
  fees = [r["fee"] for r in rows if r["fee"] is not None]
  days = [r["due_on"] for r in rows]
  for row in out:
    assert row["carrier"] in _ZONE_OF
    assert row["zone"] in _ZONE_OF.values()
    assert isinstance(row["parcels"], int) and 1 <= row["parcels"] <= 6
    assert row["fee"] is None or (isinstance(row["fee"], Decimal) and
                                  min(fees) <= row["fee"] <= max(fees))
    assert isinstance(row["due_on"], date)
    assert min(days) <= row["due_on"] <= max(days)
    # B.2's: the constant is copied, the free text is the model pool's.
    assert row["depot"] == "hub"
    assert row["note"] is None or isinstance(row["note"], str)
  sampled = _milestones(caplog, "great_sampled")
  assert len(sampled) == 1
  one = sampled[0]
  assert int(one["requested"]) == 60
  assert int(one["valid"]) + int(one["rejected"]) == int(one["drawn"])
  assert int(one["drawn"]) <= 60 * 4
  assert int(one["short"]) == 60 - len(out)
  assert sum(json.loads(one["reasons"]).values()) == int(one["rejected"])


@pytest.mark.torch
def test_a_row_starts_from_the_reference_marginal_of_one_column(fitted):
  """Each row starts from `carrier is <value>,` with the value drawn at its
    share of the reference rows, and a rejected row is drawn again from the
    same start: the column keeps its marginal whatever the model rejects."""
  engine, ctx, _ = fitted
  shares = {prompt: weight for prompt, weight in engine._start_prompts}
  assert set(shares) == {f"carrier is {name}," for name in _ZONE_OF}
  rows = ctx.reference_rows
  for name in _ZONE_OF:
    observed = sum(r["carrier"] == name for r in rows) / len(rows)
    assert shares[f"carrier is {name},"] == pytest.approx(observed)
  out = [
      r.model_dump() for r in engine.generate_batch(
          300, GenerationConfig(seed=11, batch_size=300))
  ]
  assert len(out) >= 250
  for name in _ZONE_OF:
    landed = sum(row["carrier"] == name for row in out) / len(out)
    assert landed == pytest.approx(shares[f"carrier is {name},"], abs=0.1)


@pytest.mark.torch
def test_the_same_seed_gives_the_same_rows(fitted):
  engine, _, _ = fitted
  cfg = GenerationConfig(seed=21, batch_size=16)
  first = [r.model_dump() for r in engine.generate_batch(40, cfg)]
  again = [r.model_dump() for r in engine.generate_batch(40, cfg)]
  other = [
      r.model_dump() for r in engine.generate_batch(
          40, GenerationConfig(seed=22, batch_size=16))
  ]
  assert first and first == again
  assert first != other


@pytest.mark.torch
def test_keys_stay_with_b2(fitted):
  """The primary key is not a model column, and what lands in it is what
    `b2_library` gives it."""
  engine, _, _ = fitted
  assert "shipment_id" not in engine._codecs
  out = [
      r.model_dump() for r in engine.generate_batch(
          20, GenerationConfig(seed=3, batch_size=20))
  ]
  assert out and all(isinstance(row["shipment_id"], int) for row in out)


@pytest.mark.torch
def test_an_unfitted_model_yields_short_and_never_pads(tmp_path, caplog):
  """One step of fine-tuning: nearly no sentence parses. The batch comes
    back short, the shortfall is counted, the draws are bounded, and no
    reference row is used to fill it."""
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(_ctx(), tmp_path, fit_steps=1)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  caplog.set_level(logging.INFO)
  out = [
      r.model_dump() for r in engine.generate_batch(
          50, GenerationConfig(seed=5, batch_size=50))
  ]
  assert len(out) < 25
  one = _milestones(caplog, "great_sampled")[0]
  assert int(one["short"]) == 50 - len(out) > 0
  assert int(one["requested"]) < int(one["drawn"]) <= 50 * 4
  reference = {
      tuple(row[c] for c in _MODEL_COLUMNS) for row in ctx.reference_rows
  }
  assert not [
      row for row in out if tuple(row[c] for c in _MODEL_COLUMNS) in reference
  ]
  engine.teardown()


@pytest.mark.torch
def test_the_fit_stops_at_the_time_cap(tmp_path, caplog):
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(
      _ctx(), tmp_path, fit_steps=10_000_000, fit_seconds_max=1)
  caplog.set_level(logging.INFO)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  fit = _milestones(caplog, "great_fitted")[0]
  assert fit["stopped_by"] == "wall_clock"
  assert 0 < int(fit["steps"]) < 10_000_000
  assert float(fit["seconds"]) < 5
  engine.teardown()


@pytest.mark.torch
def test_columns_past_the_maximum_are_sampled_by_b2(tmp_path, caplog):
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(_ctx(), tmp_path, max_columns=2)
  caplog.set_level(logging.INFO)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  assert _milestones(caplog,
                     "great_fitted")[0]["model_columns"] == "carrier,zone"
  fallback = _milestones(caplog, "great_columns_fallback")
  assert len(fallback) == 1
  assert fallback[0]["columns"] == "parcels,fee,due_on"
  assert json.loads(fallback[0]["reasons"]) == {
      "parcels": "over_max_columns",
      "fee": "over_max_columns",
      "due_on": "over_max_columns",
  }
  out = [
      r.model_dump() for r in engine.generate_batch(
          30, GenerationConfig(seed=5, batch_size=30))
  ]
  # B.2's samplers filled them: every row is complete and in support.
  assert out and all(1 <= row["parcels"] <= 6 for row in out)
  assert all(isinstance(row["due_on"], date) for row in out)
  engine.teardown()


@pytest.mark.torch
def test_columns_past_the_context_are_sampled_by_b2(tmp_path, caplog):
  """A pair costs three tokens here (name, `is`, value); 0.8 of a 20-token
    context, less the two that frame a row, holds four pairs."""
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(_ctx(), tmp_path, context=20)
  caplog.set_level(logging.INFO)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  fit = _milestones(caplog, "great_fitted")[0]
  assert fit["model_columns"] == "carrier,zone,parcels,fee"
  assert int(fit["context"]) == 20
  fallback = _milestones(caplog, "great_columns_fallback")[0]
  assert json.loads(fallback["reasons"]) == {"due_on": "over_context"}
  assert list(engine.generate_batch(10, GenerationConfig(seed=5)))
  engine.teardown()


@pytest.mark.torch
def test_a_driven_child_keeps_its_parent_keys(tmp_path):
  """ADR 0036 through B.2's own code: the fan-out and the inherited key are
    not the model's, and each child still gets a row written by it."""
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(
      _ctx(
          fanout={
              "driving_cols": ["shipment_id"],
              "histogram": {
                  "1": 1,
                  "2": 1
              },
              "cells": None,
              "exact_cells": False,
          }), tmp_path)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  assert "shipment_id" not in engine._codecs
  keys = [(7000 + i,) for i in range(20)]
  out = [
      r.model_dump() for r in engine.generate_for_keys(
          keys, GenerationConfig(seed=2, batch_size=8))
  ]
  assert out and all((row["shipment_id"],) in keys for row in out)
  per_key: dict[int, int] = {}
  for row in out:
    per_key[row["shipment_id"]] = per_key.get(row["shipment_id"], 0) + 1
    assert row["carrier"] in _ZONE_OF
  assert set(per_key.values()) <= {1, 2}
  engine.teardown()


@pytest.mark.torch
def test_no_model_column_means_b2s_rows_and_no_model(tmp_path, caplog):
  """Every column is someone else's: nothing is fitted, nothing is loaded."""
  from sdfb_tests.tiny_lm import with_tiny_model

  ctx = with_tiny_model(
      _ctx(identity_columns=["carrier", "zone", "parcels", "fee", "due_on"]),
      tmp_path)
  caplog.set_level(logging.INFO)
  engine = B4GreatEngine()
  engine.setup(_client(), ctx)
  fit = _milestones(caplog, "great_fitted")[0]
  assert (int(fit["columns"]), int(fit["steps"])) == (0, 0)
  assert engine._row_model is None
  assert len(list(engine.generate_batch(5, GenerationConfig(seed=1)))) == 5
  assert not _milestones(caplog, "great_sampled")
  engine.teardown()


@pytest.mark.torch
def test_the_fitted_model_is_never_pickled(tmp_path):
  from sdfb_tests.tiny_lm import with_tiny_model

  engine = B4GreatEngine()
  engine.setup(_client(), with_tiny_model(_ctx(), tmp_path, fit_steps=5))
  copy = pickle.loads(pickle.dumps(engine))
  assert copy._row_model is None
  with pytest.raises(RuntimeError, match="before setup"):
    list(copy.generate_batch(1, GenerationConfig(seed=1)))
  # The original is untouched.
  assert engine._row_model is not None
  engine.teardown()
  assert engine._row_model is None
