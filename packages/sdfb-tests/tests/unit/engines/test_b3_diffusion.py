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
"""`B3DiffusionEngine`, fitted for real (ADR 0052).

Every test here fits the diffusion model, so the module carries the opt-in
`torch` marker and is skipped by the default selection (CI has no PyTorch):

    uv sync --frozen --all-packages --group dev --extra embedding
    uv run pytest -m torch -q

The table is invented, with dependence planted in it: `tax` follows
`amount`, `spend` follows `tier`, `closed_on` never precedes `opened_on`.
An engine that draws each column on its own (`b2_library`'s empirical
backend, used here as the yardstick) keeps every marginal and none of that.

Design: docs/DESIGN.md §2 Engines; §4 Relational generation
(ADR 0036, 0052).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=redefined-outer-name,protected-access

from __future__ import annotations

import pickle
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sdfb_core.codegen import derive_record_model
from sdfb_core.config.model import GeneratorConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext
from sdfb_core.engines.b2_library import B2LibraryEngine
from sdfb_core.engines.b3_diffusion import B3DiffusionEngine
from sdfb_core.engines.b3_diffusion import engine as b3_engine
from sdfb_core.engines.b3_diffusion import fit
from sdfb_core.engines.generation_plan import clear_generation_plan_log
from sdfb_tests.fakes import FakeModelClient

pytestmark = pytest.mark.torch

_ROWS = 3000
_DRAWN = 4000
_TIER_SPEND = {"bronze": 100.0, "silver": 400.0, "gold": 900.0}
# Half the default width: fits in a few seconds on a laptop CPU, and holds
# the seven columns as well as the default does (measured 2026-12-05).
_SETTINGS = {
    "fit_steps": 2500,
    "batch_rows": 512,
    "hidden_width": 256,
    "layers": 3,
    "max_encoded_width": 128,
}


def _config(**overrides) -> GeneratorConfig:
  return GeneratorConfig.model_validate(
      {"diffusion": {
          **_SETTINGS,
          **overrides
      }})


def _schema(tier_max_length: int = 16) -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.d.invented_orders"
      },
      "primary_keys": ["order_id"],
      "schema": [
          {
              "name": "order_id",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "amount",
              "type": "FLOAT64",
              "mode": "REQUIRED"
          },
          {
              "name": "tax",
              "type": "NUMERIC",
              "mode": "REQUIRED",
              "precision": 12,
              "scale": 2
          },
          {
              "name": "tier",
              "type": "STRING",
              "mode": "REQUIRED",
              "max_length": tier_max_length
          },
          {
              "name": "spend",
              "type": "FLOAT64",
              "mode": "REQUIRED"
          },
          {
              "name": "discount",
              "type": "FLOAT64",
              "mode": "NULLABLE"
          },
          {
              "name": "opened_on",
              "type": "DATE",
              "mode": "REQUIRED"
          },
          {
              "name": "closed_on",
              "type": "DATE",
              "mode": "NULLABLE"
          },
          {
              "name": "source",
              "type": "STRING",
              "mode": "REQUIRED"
          },
      ],
  })


def _rows(n: int = _ROWS) -> list[dict]:
  rng = np.random.default_rng(20261205)
  tiers = list(_TIER_SPEND)
  out = []
  for i in range(n):
    amount = float(rng.gamma(2.0, 50.0))
    tier = tiers[int(rng.choice(3, p=[0.6, 0.3, 0.1]))]
    opened = date(2025, 1, 1) + timedelta(days=int(rng.integers(0, 500)))
    closed = (None if rng.random() < 0.25 else opened +
              timedelta(days=int(rng.integers(0, 60))))
    out.append({
        "order_id": 10_000 + i,
        "amount": amount,
        "tax": Decimal(f"{0.2 * amount + rng.normal(0.0, 1.5):.2f}"),
        "tier": tier,
        "spend": float(_TIER_SPEND[tier] + rng.normal(0.0, 40.0)),
        "discount": None if rng.random() < 0.3 else float(rng.uniform(0, 0.5)),
        "opened_on": opened,
        "closed_on": closed,
        "source": "import",
    })
  return out


def _ctx(rows, schema=None, config=None, **kwargs) -> GenerationContext:
  return GenerationContext(
      table_schema=schema or _schema(),
      reference_rows=rows,
      reference_digest="b3-invented",
      pipeline_run_id="b3-run",
      generator_config=config or _config(),
      **kwargs)


def _client(rows) -> FakeModelClient:
  return FakeModelClient(reference_pool=rows)


def _dump(records) -> list[dict]:
  return [record.model_dump() for record in records]


def _corr(rows, a: str, b: str) -> float:
  pairs = [(float(r[a]), float(r[b]))
           for r in rows
           if r[a] is not None and r[b] is not None]
  x, y = np.asarray(pairs).T
  return float(np.corrcoef(x, y)[0, 1])


def _tier_gap(rows) -> float:
  """Mean `spend` of gold rows minus that of bronze rows."""

  def mean(tier):
    return float(np.mean([r["spend"] for r in rows if r["tier"] == tier]))

  return mean("gold") - mean("bronze")


@pytest.fixture(scope="module")
def reference() -> list[dict]:
  return _rows()


@pytest.fixture(scope="module")
def fitted(reference):
  clear_generation_plan_log()
  engine = B3DiffusionEngine()
  engine.setup(_client(reference), _ctx(reference))
  return engine


@pytest.fixture(scope="module")
def drawn(fitted) -> list[dict]:
  return _dump(fitted.generate_batch(_DRAWN, GenerationConfig(seed=7)))


@pytest.fixture(scope="module")
def independent(reference) -> list[dict]:
  """The same table through per-column sampling: the yardstick."""
  engine = B2LibraryEngine(use_sdgx=False)
  engine.setup(_client(reference), _ctx(reference))
  return _dump(engine.generate_batch(_DRAWN, GenerationConfig(seed=7)))


def test_the_columns_are_split_between_the_model_and_b2s_samplers(fitted):
  assert fitted.modelled_columns == ("amount", "tax", "tier", "spend",
                                     "discount", "opened_on", "closed_on")
  assert fitted.outside_columns == {
      "order_id": b3_engine.OUTSIDE_KEY,
      "source": b3_engine.OUTSIDE_CONSTANT,
  }
  assert fitted._model.device == "cpu"
  assert fitted._model.steps == _SETTINGS["fit_steps"]
  assert fitted._model.stopped == "steps"


def test_every_requested_row_is_yielded_and_valid(reference, drawn):
  """Type, range and scale: what the record model and the landing table
    ask of a row, on rows the model produced."""
  assert len(drawn) == _DRAWN
  record = derive_record_model(_schema())
  for row in drawn:
    record.model_validate(row)

  def seen(name):
    return [r[name] for r in reference if r[name] is not None]

  for name, kind in (("amount", float), ("tax", Decimal), ("spend", float),
                     ("discount", float), ("opened_on", date), ("closed_on",
                                                                date)):
    values = [r[name] for r in drawn if r[name] is not None]
    # The exact type: a datetime is a date, a bool an int.
    assert {type(v) for v in values} == {kind}, name
    assert min(seen(name)) <= min(values), name
    assert max(values) <= max(seen(name)), name
  assert all(r["tax"].as_tuple().exponent == -2 for r in drawn)
  assert {r["tier"] for r in drawn} == set(_TIER_SPEND)
  assert {r["source"] for r in drawn} == {"import"}
  required = ("order_id", "amount", "tax", "tier", "spend", "opened_on",
              "source")
  assert all(r[name] is not None for r in drawn for name in required)


def test_the_values_are_the_models_own(reference, drawn):
  """Not a resample of the reference: a continuous column comes back as
    values the sample does not hold."""
  held = {r["amount"] for r in reference}
  fresh = sum(r["amount"] not in held for r in drawn)
  assert fresh / len(drawn) > 0.95
  assert len({r["amount"] for r in drawn}) > 0.95 * len(drawn)


def test_a_planted_dependence_between_two_numbers_is_kept(
    reference, drawn, independent):
  truth = _corr(reference, "amount", "tax")
  assert truth > 0.95
  assert abs(_corr(drawn, "amount", "tax") - truth) < 0.08
  # Drawn column by column, the same two columns are unrelated.
  assert abs(_corr(independent, "amount", "tax")) < 0.1


def test_a_planted_dependence_between_a_category_and_a_number_is_kept(
    reference, drawn, independent):
  truth = _tier_gap(reference)
  assert 700.0 < truth < 900.0
  assert abs(_tier_gap(drawn) - truth) < 0.12 * truth
  assert abs(_tier_gap(independent)) < 0.1 * truth
  shares = {
      tier: sum(r["tier"] == tier for r in drawn) / len(drawn)
      for tier in _TIER_SPEND
  }
  expected = {
      tier: sum(r["tier"] == tier for r in reference) / len(reference)
      for tier in _TIER_SPEND
  }
  for tier, share in shares.items():
    assert abs(share - expected[tier]) < 0.06, tier


def test_an_order_between_two_dates_is_kept(reference, drawn, independent):
  """`closed_on` is never before `opened_on` in the sample, and at most
    59 days after it in a range of 500. Nothing tells the model; it learns
    the order to within a few rows in a hundred (0.05 measured), where
    independent draws break it on more than four in ten. A rule that must
    hold on every row is not this engine's to give."""

  def broken(rows):
    both = [r for r in rows if r["closed_on"] is not None]
    return sum(r["closed_on"] < r["opened_on"] for r in both) / len(both)

  assert broken(reference) == 0.0
  assert broken(independent) > 0.3
  assert broken(drawn) < 0.10


def test_null_rates_are_preserved(reference, drawn):
  for name in ("discount", "closed_on"):
    expected = sum(r[name] is None for r in reference) / len(reference)
    got = sum(r[name] is None for r in drawn) / len(drawn)
    assert abs(got - expected) < 0.05, name


def test_marginals_stay_close_to_the_sample(reference, drawn):
  for name in ("amount", "spend"):
    ref = np.sort([r[name] for r in reference])
    got = np.sort([r[name] for r in drawn])
    grid = np.linspace(ref[0], ref[-1], 200)
    ks = np.max(
        np.abs(
            np.searchsorted(ref, grid) / len(ref) -
            np.searchsorted(got, grid) / len(got)))
    assert ks < 0.08, (name, ks)


def test_the_same_seed_gives_the_same_rows(fitted, drawn):
  again = _dump(fitted.generate_batch(_DRAWN, GenerationConfig(seed=7)))
  assert again == drawn
  other = _dump(fitted.generate_batch(200, GenerationConfig(seed=8)))
  assert other != drawn[:200]
  # A batch is a function of its seed, not of the batches before it.
  head = _dump(fitted.generate_batch(200, GenerationConfig(seed=8)))
  assert head == other


def test_two_fits_of_one_sample_are_the_same_model(reference, fitted, drawn):
  """The fit seed derives from the digest, the table, the settings and the
    encoded layout: a second worker process fits the same model."""
  del fitted, drawn  # two fresh, short fits: the claim is about fitting

  def fit_again(**settings):
    engine = B3DiffusionEngine()
    engine.setup(
        _client(reference),
        _ctx(reference[:600], config=_config(fit_steps=150, **settings)))
    rows = _dump(engine.generate_batch(300, GenerationConfig(seed=7)))
    return engine._model.loss, rows

  first, second = fit_again(), fit_again()
  assert first == second
  # Another setting is another seed, and another model.
  assert fit_again(sample_steps=51)[1] != first[1]
  assert fit_again(batch_rows=500)[0] != first[0]


def test_a_fitted_engine_survives_pickling(fitted):
  clone = pickle.loads(pickle.dumps(fitted))
  cfg = GenerationConfig(seed=11)
  assert _dump(clone.generate_batch(50, cfg)) == _dump(
      fitted.generate_batch(50, cfg))


def test_teardown_releases_the_model(reference):
  engine = B3DiffusionEngine()
  ctx = _ctx(reference[:200], config=_config(fit_steps=20))
  engine.setup(_client(reference), ctx)
  engine.setup(_client(reference), ctx)  # a no-op: fitted once
  assert len(list(engine.generate_batch(5, GenerationConfig(seed=1)))) == 5
  engine.teardown()
  assert engine._model is None and not engine.modelled_columns
  with pytest.raises(RuntimeError):
    list(engine.generate_batch(1, GenerationConfig(seed=1)))


def test_the_width_cap_names_what_it_leaves_out(reference, monkeypatch):
  """Six features: `amount`, `tax`, the three of `tier`, `spend`. The
    rest are drawn independently and the plan says which."""
  plans: list[dict] = []
  real = b3_engine.log_milestone

  def spy(name, **fields):
    if name == "generation_plan":
      plans.append(fields)
    return real(name, **fields)

  monkeypatch.setattr(b3_engine, "log_milestone", spy)
  clear_generation_plan_log()
  engine = B3DiffusionEngine()
  ctx = _ctx(
      reference[:500],
      config=_config(fit_steps=30, hidden_width=16, max_encoded_width=6))
  engine.setup(_client(reference), ctx)
  assert engine.modelled_columns == ("amount", "tax", "tier", "spend")
  capped = {
      name for name, why in engine.outside_columns.items()
      if why == b3_engine.OUTSIDE_WIDTH
  }
  assert capped == {"discount", "opened_on", "closed_on"}
  assert len(plans) == 1
  assert plans[0]["backend"] == "diffusion"
  assert plans[0]["width_capped"] == "closed_on,discount,opened_on"
  rows = _dump(engine.generate_batch(300, GenerationConfig(seed=3)))
  record = derive_record_model(_schema())
  assert len(rows) == 300
  for row in rows:
    record.model_validate(row)
  assert any(r["discount"] is None for r in rows)


def test_a_row_the_record_model_refuses_is_yielded_not_dropped(
    reference, monkeypatch):
  """The schema says `tier` holds four characters; the sample holds six.
    The engine yields every row as it is, for the pipeline to dead-letter,
    and says how many."""
  seen: list[dict] = []
  real = b3_engine.log_milestone

  def spy(name, **fields):
    if name == "b3_rows_invalid":
      seen.append(fields)
    return real(name, **fields)

  monkeypatch.setattr(b3_engine, "log_milestone", spy)
  schema = _schema(tier_max_length=4)
  engine = B3DiffusionEngine()
  engine.setup(
      _client(reference),
      _ctx(reference[:500], schema=schema, config=_config(fit_steps=30)))
  records = list(engine.generate_batch(64, GenerationConfig(seed=5)))
  assert len(records) == 64
  record = derive_record_model(schema)
  refused = 0
  for item in records:
    row = item.model_dump(warnings=False)
    assert set(row) == {c.name for c in schema.columns}
    try:
      record.model_validate(row)
    except ValueError:
      refused += 1
  # `gold` fits in four characters; `bronze` and `silver` do not.
  assert 0 < refused < 64
  assert seen == [{
      "level": seen[0]["level"],
      "engine": "b3_diffusion",
      "table": "p.d.invented_orders",
      "rows": refused,
      "of": 64,
      "first_error": seen[0]["first_error"],
  }]
  assert "tier" in seen[0]["first_error"]


def test_the_wall_clock_stops_a_fit_and_the_milestone_says_so(
    reference, monkeypatch):
  fits: list[dict] = []
  real = b3_engine.log_milestone

  def spy(name, **fields):
    if name == "b3_fit":
      fits.append(fields)
    return real(name, **fields)

  monkeypatch.setattr(b3_engine, "log_milestone", spy)
  clock = iter(range(0, 10**6, 10))
  monkeypatch.setattr(fit.time, "monotonic", lambda: float(next(clock)))
  engine = B3DiffusionEngine()
  engine.setup(
      _client(reference),
      _ctx(reference[:500], config=_config(fit_steps=400, fit_seconds_max=45)))
  assert len(fits) == 1
  assert fits[0]["stopped"] == "seconds"
  assert 0 < fits[0]["steps"] < 10 and fits[0]["planned_steps"] == 400
  # It still generates: a short fit is a worse model, not a failure.
  assert len(list(engine.generate_batch(5, GenerationConfig(seed=1)))) == 5


def test_generate_for_keys_lays_the_rows_over_the_parent_keys():
  """ADR 0036: a driven child. The driving column is the parent's key, the
    cell completes the PK without a repeat, and the other columns are the
    model's."""
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_lines"
      },
      "schema": [
          {
              "name": "PID",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "CAT",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "QTY",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "COST",
              "type": "FLOAT64",
              "mode": "REQUIRED"
          },
      ]
  })
  rng = np.random.default_rng(3)
  rows = []
  for i in range(900):
    qty = int(rng.integers(1, 40))
    rows.append({
        "PID": f"P{i // 3:04d}",
        "CAT": "abc"[i % 3],
        "QTY": qty,
        "COST": float(qty * 2.5 + rng.normal(0.0, 1.0)),
    })
  ctx = GenerationContext(
      table_schema=schema,
      reference_rows=rows,
      reference_digest="b3-fanout",
      pipeline_run_id="b3-run",
      pk_columns=["PID", "CAT"],
      generator_config=_config(fit_steps=600),
      fanout={
          "driving_cols": ["PID"],
          "histogram": {
              "1": 1,
              "3": 1
          },
          "cells": {
              "cols": ["CAT"],
              "rows": [["a"], ["b"], ["c"]],
              "counts": [1, 1, 1]
          },
          "exact_cells": True
      },
  )
  engine = B3DiffusionEngine()
  engine.setup(_client(rows), ctx)
  assert engine.modelled_columns == ("QTY", "COST")
  assert engine.outside_columns == {
      "PID": b3_engine.OUTSIDE_FANOUT,
      "CAT": b3_engine.OUTSIDE_FANOUT,
  }
  keys = [(f"K{i}",) for i in range(120)]
  cfg = GenerationConfig(seed=2, batch_size=32)
  out = _dump(engine.generate_for_keys(keys, cfg))
  assert out and all((r["PID"],) in keys for r in out)
  per_key: dict = {}
  for r in out:
    per_key.setdefault(r["PID"], []).append(r["CAT"])
  assert all(len(v) == len(set(v)) for v in per_key.values())
  assert {len(v) for v in per_key.values()} <= {1, 3}
  assert all(1 <= r["QTY"] <= 39 for r in out)
  # The model's columns keep their dependence under the keys.
  assert _corr(out, "QTY", "COST") > 0.9
  assert out == _dump(engine.generate_for_keys(keys, cfg))
  # Slices of a key's children (ADR 0036 D7): two requests, each with its
  # own slice of every key, give the children one request gives.
  children = sorted((r["PID"], r["CAT"]) for r in out)
  sliced = [(r["PID"], r["CAT"]) for span in ((0, 1), (1, 2)) for r in _dump(
      engine.generate_for_keys(keys, cfg, spans=[span] * len(keys)))]
  assert sorted(sliced) == children
  with pytest.raises(RuntimeError, match="fanout"):
    plain = B3DiffusionEngine()
    plain.setup(
        _client(rows),
        ctx.model_copy(update={
            "fanout": None,
            "reference_digest": "b3-plain"
        }))
    list(plain.generate_for_keys(keys, cfg))


def test_fk_tuples_keys_free_text_and_nested_columns_stay_outside():
  """One table with every kind of column the model must not hold."""
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_visits"
      },
      "primary_keys": ["visit_id"],
      "schema": [
          {
              "name": "visit_id",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "site_code",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "badge",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "note",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "minutes",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "kind",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "tags",
              "type": "STRING",
              "mode": "REPEATED"
          },
      ],
  })
  rng = np.random.default_rng(8)
  rows = [{
      "visit_id": i,
      "site_code": f"S{i % 6}",
      "badge": f"BX-{int(rng.integers(0, 10**6)):06d}",
      "note": f"an invented remark number {i} about nothing in particular",
      "minutes": int(rng.integers(5, 240)),
      "kind": ["walk-in", "booked"][i % 2],
      "tags": [["a"], ["a", "b"], []][i % 3],
  } for i in range(400)]
  parents = [("S100",), ("S200",), ("S300",)]
  ctx = GenerationContext(
      table_schema=schema,
      reference_rows=rows,
      reference_digest="b3-outside",
      pipeline_run_id="b3-run",
      pk_columns=["visit_id"],
      identity_columns=["visit_id"],
      generator_config=_config(fit_steps=60),
      fk_key_pools=[{
          "cols": ["site_code"],
          "keys": [list(k) for k in parents]
      }],
  )
  engine = B3DiffusionEngine()
  engine.setup(_client(rows), ctx)
  assert engine.modelled_columns == ("minutes", "kind")
  assert engine.outside_columns == {
      "visit_id": b3_engine.OUTSIDE_KEY,
      "site_code": b3_engine.OUTSIDE_FOREIGN_KEY,
      "badge": b3_engine.OUTSIDE_FREE_TEXT,
      "note": b3_engine.OUTSIDE_FREE_TEXT,
      "tags": b3_engine.OUTSIDE_NESTED,
  }
  out = _dump(engine.generate_batch(200, GenerationConfig(seed=4)))
  assert len(out) == 200
  assert {r["site_code"] for r in out} <= {k[0] for k in parents}
  assert all(r["tags"] in (["a"], ["a", "b"], []) for r in out)
  assert all(5 <= r["minutes"] <= 239 for r in out)
  assert {r["kind"] for r in out} == {"walk-in", "booked"}
  held = {r["badge"] for r in rows}
  assert all(r["badge"] not in held for r in out)
  assert all(len(r["badge"]) == 9 and r["badge"].startswith("BX-") for r in out)


_INJURIES = {"01": "none", "02": "minor", "03": "serious", "04": "fatal"}


def _people_schema() -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_people"
      },
      "schema": [
          {
              "name": "case_no",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "role",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "age",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "injury_code",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "injury",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "tested",
              "type": "BOOL",
              "mode": "NULLABLE"
          },
          {
              "name": "flagged",
              "type": "BOOL",
              "mode": "NULLABLE"
          },
      ]
  })


def _people_rows(n: int = 2400) -> list[dict]:
  """A driven child with the NULLs of a real one: two columns NULL on the
    same rows (a code and its label, absent for most passengers), one NULL
    on a few rows, and one that is NULL on all but a handful and holds a
    single value when it is not."""
  rng = np.random.default_rng(77)
  rows = []
  for i in range(n):
    role = ["driver", "passenger",
            "pedestrian"][int(rng.choice(3, p=[0.6, 0.3, 0.1]))]
    unhurt = rng.random() < (0.8 if role == "passenger" else 0.25)
    code = None if unhurt else list(_INJURIES)[int(
        rng.choice(4, p=[0.5, 0.3, 0.15, 0.05]))]
    rows.append({
        "case_no": f"C{i // 2:05d}",
        "role": role,
        "age": int(rng.integers(1, 95)),
        "injury_code": code,
        "injury": None if code is None else _INJURIES[code],
        "tested": None if rng.random() < 0.01 else bool(rng.random() < 0.9),
        "flagged": True if i % 150 == 0 else None,
    })
  return rows


def _null_pattern(rows, names) -> dict[str, float]:
  counts: dict[str, int] = {}
  for row in rows:
    key = "".join("1" if row[name] is None else "0" for name in names)
    counts[key] = counts.get(key, 0) + 1
  return {key: count / len(rows) for key, count in counts.items()}


def _pattern_distance(a: dict[str, float], b: dict[str, float]) -> float:
  return 0.5 * sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b))


@pytest.fixture(scope="module")
def people():
  rows = _people_rows()
  ctx = GenerationContext(
      table_schema=_people_schema(),
      reference_rows=rows,
      reference_digest="b3-people",
      pipeline_run_id="b3-run",
      generator_config=_config(fit_steps=1500),
      fanout={
          "driving_cols": ["case_no"],
          "histogram": {
              "1": 2,
              "2": 5,
              "3": 3
          },
          "cells": None,
          "exact_cells": False
      },
  )
  engine = B3DiffusionEngine()
  engine.setup(_client(rows), ctx)
  keys = [(f"K{i:05d}",) for i in range(1500)]
  out = _dump(
      engine.generate_for_keys(keys, GenerationConfig(seed=9, batch_size=500)))
  return rows, engine, out


def test_a_driven_child_keeps_the_null_pattern_of_its_rows(people):
  """The defect of the first local sweeps: a column that is NULL on all
    but a few rows, and holds one value on those, came back never NULL
    (b2's clamp returns a constant column's value for a NULL draw too), and
    the row NULL pattern of a child landed further from the source than
    independent draws would put it."""
  rows, engine, out = people
  names = ["injury_code", "injury", "tested", "flagged"]
  assert len(out) > 2000
  # Not a defect of the driven path: a root's batch goes through the same
  # clamp.
  batch = _dump(engine.generate_batch(2000, GenerationConfig(seed=3)))
  assert sum(r["flagged"] is None for r in batch) / len(batch) > 0.97
  for name in names:
    expected = sum(r[name] is None for r in rows) / len(rows)
    got = sum(r[name] is None for r in out) / len(out)
    assert abs(got - expected) < 0.03, (name, got, expected)
  assert {r["flagged"] for r in out} == {True, None}
  assert _pattern_distance(
      _null_pattern(rows, names), _null_pattern(out, names)) < 0.03


def test_a_null_block_comes_back_as_a_block(people):
  """The code and its label are NULL on the same rows of the sample, so
    they share one NULL flag: on every generated row both are NULL or
    neither is. The almost-always-NULL column, a constant outside the model,
    has its flag inside it."""
  _, engine, out = people
  assert engine.null_blocks == (("injury_code", "injury"), ("tested",),
                                ("flagged",))
  assert engine.outside_columns["flagged"] == b3_engine.OUTSIDE_CONSTANT
  assert "flagged" not in engine.modelled_columns
  assert all((r["injury_code"] is None) == (r["injury"] is None) for r in out)
  # Which label goes with which code is learned, not a rule: close, not
  # exact.
  paired = [r for r in out if r["injury_code"] is not None]
  wrong = sum(_INJURIES[r["injury_code"]] != r["injury"] for r in paired)
  assert wrong / len(paired) < 0.05

  # The NULLs follow the row: passengers are mostly unhurt in the sample.
  def unhurt(rows, role):
    held = [r for r in rows if r["role"] == role]
    return sum(r["injury_code"] is None for r in held) / len(held)

  assert unhurt(out, "passenger") - unhurt(out, "driver") > 0.4


def test_columns_outside_the_model_keep_their_nulls_tied_to_the_row():
  """A note and a reference are text and an identifier: their values are
    drawn outside the model. Both are absent on open tickets and present on
    closed ones. The model holds their NULL flag, so the pattern survives;
    drawn on their own (b2) their NULLs fall on any row."""
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_tickets"
      },
      "schema": [
          {
              "name": "status",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "hours",
              "type": "FLOAT64",
              "mode": "REQUIRED"
          },
          {
              "name": "resolution_note",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "closing_ref",
              "type": "STRING",
              "mode": "NULLABLE"
          },
      ],
  })
  rng = np.random.default_rng(12)
  rows = []
  for i in range(1500):
    is_open = rng.random() < 0.4
    rows.append({
        "status":
            "open" if is_open else "closed",
        "hours":
            float(rng.gamma(2.0, 3.0)),
        "resolution_note": (None if is_open else
                            f"an invented resolution, written for ticket {i}"),
        "closing_ref":
            (None if is_open else f"CR-{int(rng.integers(0, 10**7)):07d}"),
    })
  ctx = GenerationContext(
      table_schema=schema,
      reference_rows=rows,
      reference_digest="b3-tickets",
      pipeline_run_id="b3-run",
      generator_config=_config(fit_steps=1200))

  def absent_by_status(engine):
    engine.setup(_client(rows), ctx)
    out = _dump(engine.generate_batch(3000, GenerationConfig(seed=6)))
    shares = {}
    for status in ("open", "closed"):
      held = [r for r in out if r["status"] == status]
      shares[status] = sum(r["closing_ref"] is None for r in held) / len(held)
    return out, shares

  engine = B3DiffusionEngine()
  out, shares = absent_by_status(engine)
  assert engine.modelled_columns == ("status", "hours")
  assert engine.null_blocks == (("resolution_note", "closing_ref"),)
  assert shares["open"] > 0.95 and shares["closed"] < 0.05
  assert all(
      (r["resolution_note"] is None) == (r["closing_ref"] is None) for r in out)
  refs = [r["closing_ref"] for r in out if r["closing_ref"] is not None]
  assert refs and all(len(v) == 10 and v.startswith("CR-") for v in refs)
  _, independent = absent_by_status(B2LibraryEngine(use_sdgx=False))
  assert abs(independent["open"] - independent["closed"]) < 0.1


def _visits(n: int = 5000) -> tuple[TableSchema, list[dict]]:
  """Visits with a list of 120 invented codes, each ward with its own
    range of them, a second code that is only ever there with the first,
    and a reference that is unique per row."""
  schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.invented_stays"
      },
      "schema": [
          {
              "name": "ward",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "nights",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "code_1",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "code_2",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "stay_ref",
              "type": "STRING",
              "mode": "REQUIRED"
          },
      ],
  })
  rng = np.random.default_rng(41)
  wards = ["north", "south", "east"]
  rows = []

  def code(ward: int) -> str:
    # A skewed pick among the ward's 40 codes.
    rank = min(int(rng.exponential(8.0)), 39)
    return "NSE"[ward] + f"{rank:02d}.{rank % 7}"

  for i in range(n):
    ward = int(rng.integers(0, 3))
    first = None if rng.random() < 0.2 else code(ward)
    second = None if first is None or rng.random() < 0.5 else code(ward)
    rows.append({
        "ward": wards[ward],
        "nights": int(rng.integers(1, 30)),
        "code_1": first,
        "code_2": second,
        "stay_ref": f"ST{i:06d}",
    })
  return schema, rows


def test_a_long_code_list_is_a_category_with_a_shared_slot(monkeypatch):
  """Hundreds of codes are still a closed list. They enter the model (the
    most frequent with a slot each, the rest sharing one), so a code comes
    back as a code the sample holds, on a row of the ward it belongs to. As
    free text, b2's route, the same column is grown from its shape."""
  seen: list[dict] = []
  real = b3_engine.log_milestone

  def spy(name, **fields):
    if name == "closed_vocabulary":
      seen.append(fields)
    return real(name, **fields)

  monkeypatch.setattr(b3_engine, "log_milestone", spy)
  schema, rows = _visits()
  ctx = GenerationContext(
      table_schema=schema,
      reference_rows=rows,
      reference_digest="b3-stays",
      pipeline_run_id="b3-run",
      generator_config=_config(fit_steps=2000))
  engine = B3DiffusionEngine()
  engine.setup(_client(rows), ctx)
  assert {entry["column"] for entry in seen} == {"code_1", "code_2"}
  assert engine.modelled_columns == ("ward", "nights", "code_1", "code_2")
  # The reference is new on every row: text, and outside the model.
  assert engine.outside_columns == {"stay_ref": b3_engine.OUTSIDE_FREE_TEXT}
  codec = engine._encoder.codecs[2]
  assert codec.slots == 32 and len(codec.rest) > 60
  out = _dump(engine.generate_batch(4000, GenerationConfig(seed=2)))
  held = {r["code_1"] for r in rows} | {r["code_2"] for r in rows}
  assert {r["code_1"] for r in out} <= held
  assert {r["code_2"] for r in out} <= held
  # More codes come back than have a slot: the shared slot is resolved.
  assert len({r["code_1"] for r in out}) > 50

  # A code with a slot follows its ward. One from the shared slot is drawn
  # from the rest of the list whatever the row, so it is right one time in
  # three: what the shared slot costs.
  def own_ward(records) -> float:
    return sum(
        r["code_1"][0] == r["ward"][0].upper() for r in records) / len(records)

  coded = [r for r in out if r["code_1"] is not None]
  slotted = [r for r in coded if r["code_1"] in codec.values]
  shared = [r for r in coded if r["code_1"] not in codec.values]
  assert own_ward(slotted) > 0.75
  assert 0.2 < own_ward(shared) < 0.5
  assert len(shared) < 0.4 * len(coded)
  # The second code is never there without the first (two NULL blocks, one
  # inside the other): learned, so rarely. Independent draws: 8 in 100.
  orphan = sum(r["code_1"] is None and r["code_2"] is not None for r in out)
  assert orphan / len(out) < 0.05
  for name in ("code_1", "code_2"):
    expected = sum(r[name] is None for r in rows) / len(rows)
    assert abs(sum(r[name] is None for r in out) / len(out) - expected) < 0.03

  # With the key off, the profiler's ceiling decides: text again.
  off = GeneratorConfig.model_validate({
      "diffusion": {
          **_SETTINGS, "fit_steps": 40
      },
      "free_text": {
          "closed_vocabulary_unseen_mass": None
      },
  })
  plain = B3DiffusionEngine()
  plain.setup(
      _client(rows),
      ctx.model_copy(update={
          "generator_config": off,
          "reference_digest": "b3-stays-off"
      }))
  assert plain.modelled_columns == ("ward", "nights")
  assert plain.null_blocks == (("code_1",), ("code_2",))
