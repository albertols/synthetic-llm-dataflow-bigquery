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
"""`generation.row_structure` on the B.1 engine (ADR 0048).

One reference table built to hold what a wide warehouse table holds inside a
row: an ordered pair of instants a few minutes apart, a total that is its
parts plus an amount no column carries, an integer that is the month of an
instant, a block of columns that is NULL as one, a status that follows an
amount, and a code list of two hundred values.

What is pinned:

  - `independent` (the default) fits no plan, and draws what it always drew
  - `coupled` keeps the rules of the row (order, sum, month, NULL block) at
    the source's own rate, and the dependence between columns the default
    loses
  - it does so without changing a column's own distribution, and without
    emitting a reference row
  - a batch seed repeats its rows; another seed gives other rows
  - columns something else owns (an identity column) are left alone
  - `closed_vocabulary_unseen_mass` keeps a saturated code list categorical
    and leaves an identifier column on its own route

Design: docs/DESIGN.md §2 Engines; §5 Fidelity (ADR 0048).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest
from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_core.config.resolve import parse_config_text, resolve
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationConfig, GenerationContext
from sdfb_core.engines.b1_rag import B1RagEngine, ColumnKind
from sdfb_core.engines.b1_rag.profile import profile_columns

ROWS = 4_000
_START = datetime(2022, 2, 1, tzinfo=UTC)
_NULL_BLOCK = ("riders", "rate", "flag")


def _config(text: str = ""):
  values = parse_config_text(f"config_version: 1\n{text}", source="test")
  return resolve({"run_id": "r"}, values).config


COUPLED = "generation:\n  row_structure: coupled\n"
CLOSED = "free_text:\n  closed_vocabulary_unseen_mass: 0.01\n"


@pytest.fixture(scope="module")
def schema() -> TableSchema:

  def col(name, kind, mode="NULLABLE", **extra):
    return {"name": name, "type": kind, "mode": mode, **extra}

  return TableSchema.model_validate({
      "table_info": {
          "table_id": "demo.trips"
      },
      "schema": [
          col("trip_id", "INT64", "REQUIRED"),
          col("opened", "TIMESTAMP"),
          col("closed", "TIMESTAMP"),
          col("month", "INT64"),
          col("distance", "FLOAT64"),
          col("fare", "NUMERIC", precision=12, scale=2),
          col("tip", "NUMERIC", precision=12, scale=2),
          col("total", "NUMERIC", precision=12, scale=2),
          col("payment", "STRING"),
          col("riders", "INT64"),
          col("rate", "STRING"),
          col("flag", "STRING"),
          col("zone", "STRING"),
          col("token", "STRING"),
      ],
  })


@pytest.fixture(scope="module")
def reference() -> list[dict]:
  rng = np.random.default_rng(21)
  rows = []
  for i in range(ROWS):
    opened = _START + timedelta(seconds=float(rng.uniform(0, 50 * 86_400)))
    distance = float(rng.gamma(2.0, 2.0))
    fare = Decimal(f"{3.0 + 2.5 * distance + rng.gamma(2.0, 0.5):.2f}")
    cash = rng.random() < 0.3
    tip = Decimal("0.00") if cash else (fare * Decimal("0.2")).quantize(
        Decimal("0.01"))
    surcharge = Decimal("2.50") if rng.random() < 0.6 else Decimal("0.00")
    unrecorded = rng.random() < 0.08  # the rows whose block is NULL
    rows.append({
        "trip_id":
            10_000 + i,
        "opened":
            opened,
        "closed":
            opened + timedelta(seconds=60 + float(rng.gamma(2.0, 400.0))),
        "month":
            opened.month,
        "distance":
            round(distance, 2),
        "fare":
            fare,
        "tip":
            tip,
        "total":
            fare + tip + surcharge,
        "payment":
            "cash" if cash else "card",
        "riders":
            None if unrecorded else int(rng.integers(1, 5)),
        "rate":
            None if unrecorded else str(
                rng.choice(["std", "apt"], p=[0.9, 0.1])),
        "flag":
            None if unrecorded else "N",
        # 200 codes, a few common: every one is seen many times.
        "zone":
            f"Z{int(rng.zipf(1.4)) % 200:03d}",
        # An identifier: a new value on every row.
        "token":
            f"T{rng.integers(0, 10**12):012d}",
    })
  return rows


def _engine(schema, reference, config_text="") -> B1RagEngine:
  engine = B1RagEngine()
  engine.setup(
      FakeModelClient(reference_pool=reference),
      GenerationContext(
          table_schema=schema,
          reference_rows=reference,
          reference_digest="digest",
          pipeline_run_id="run",
          identity_columns=["trip_id"],
          generator_config=_config(config_text),
      ))
  return engine


def _rows(engine, n=3_000, seed=5) -> list[dict]:
  return [
      r.model_dump()
      for r in engine.generate_batch(n, GenerationConfig(seed=seed))
  ]


@pytest.fixture(scope="module")
def independent(schema, reference):
  return _rows(_engine(schema, reference))


@pytest.fixture(scope="module")
def coupled(schema, reference):
  return _rows(_engine(schema, reference, COUPLED))


def _late(rows) -> float:
  pairs = [(r["opened"], r["closed"])
           for r in rows
           if r["opened"] is not None and r["closed"] is not None]
  return sum(a > b for a, b in pairs) / len(pairs)


def _split_blocks(rows) -> float:
  return sum(
      len({r[c] is None for c in _NULL_BLOCK}) > 1 for r in rows) / len(rows)


def _rank_correlation(rows, a, b) -> float:
  x = np.asarray([float(r[a]) for r in rows])
  y = np.asarray([float(r[b]) for r in rows])
  return float(np.corrcoef(x.argsort().argsort(), y.argsort().argsort())[0, 1])


def _share(rows, column, value) -> float:
  return sum(r[column] == value for r in rows) / len(rows)


def _ks(left, right) -> float:
  left, right = np.sort(np.asarray(left)), np.sort(np.asarray(right))
  grid = np.concatenate([left, right])
  return float(
      np.abs(
          np.searchsorted(left, grid, side="right") / len(left) -
          np.searchsorted(right, grid, side="right") / len(right)).max())


# ---------------------------------------------------------------------------
# the default is every release before the key
# ---------------------------------------------------------------------------
def test_the_default_fits_no_plan(schema, reference):
  engine = _engine(schema, reference)
  assert engine._row_plan is None
  assert _config().generation.row_structure == "independent"
  assert _config().free_text.closed_vocabulary_unseen_mass is None


def test_each_column_on_its_own_breaks_the_rules_of_the_row(independent):
  """The defect the key exists for, on this table."""
  assert _late(independent) > 0.3
  assert _split_blocks(independent) > 0.05
  assert abs(_rank_correlation(independent, "distance", "fare")) < 0.1


# ---------------------------------------------------------------------------
# coupled
# ---------------------------------------------------------------------------
def test_coupled_finds_what_the_row_computes(schema, reference):
  plan = _engine(schema, reference, COUPLED)._row_plan
  derived = {r.target: r for r in plan.relations}
  assert derived["closed"].kind == "lag" and derived["closed"].base == "opened"
  assert derived["month"].kind == "calendar_part"
  assert dict(derived["total"].parts) == {"fare": 1, "tip": 1}
  assert set(_NULL_BLOCK) in [set(g) for g in plan.null_groups]
  summary = plan.summary()
  assert summary["relations"] == len(plan.relations)
  assert summary["null_grouped_columns"] == len(_NULL_BLOCK)
  # The identity column is someone else's: not coupled, not derived.
  assert "trip_id" not in plan.value_latent


def test_coupled_keeps_the_rules_of_the_row(coupled, reference):
  assert _late(coupled) <= _late(reference) + 0.005
  assert _split_blocks(coupled) == 0.0
  assert all(r["month"] == r["opened"].month for r in coupled)
  for row in coupled:
    rest = row["total"] - row["fare"] - row["tip"]
    assert rest in (Decimal("0.00"), Decimal("2.50")), row
  # The amount no column carries keeps its share.
  rests = [r["total"] - r["fare"] - r["tip"] for r in coupled]
  assert sum(r == Decimal("2.50") for r in rests) / len(rests) == pytest.approx(
      0.6, abs=0.04)


def test_coupled_keeps_the_dependence_between_columns(coupled, reference):
  kept = _rank_correlation(coupled, "distance", "fare")
  assert kept == pytest.approx(
      _rank_correlation(reference, "distance", "fare"), abs=0.05)
  # A category that follows an amount: cash trips carry no tip.
  cash = [r for r in coupled if r["payment"] == "cash"]
  assert sum(r["tip"] == 0 for r in cash) / len(cash) > 0.9


def test_coupled_leaves_each_column_its_distribution(coupled, independent,
                                                     reference):
  for column in ("distance", "fare"):
    source = [float(r[column]) for r in reference]
    assert _ks([float(r[column]) for r in coupled], source) < 0.04, column
    assert _ks([float(r[column]) for r in independent], source) < 0.04, column
  assert _share(coupled, "payment", "cash") == pytest.approx(
      _share(reference, "payment", "cash"), abs=0.03)
  assert _share(coupled, "riders", None) == pytest.approx(
      _share(reference, "riders", None), abs=0.02)


def test_coupled_emits_no_reference_row(coupled, reference):
  """Nothing here keeps a reference row: no instant pair of the source
    comes back."""
  seen = {(r["opened"], r["closed"]) for r in reference}
  assert not any((r["opened"], r["closed"]) in seen for r in coupled)


def test_a_seed_repeats_a_batch_and_another_gives_other_rows(schema, reference):
  engine = _engine(schema, reference, COUPLED)
  assert _rows(engine, 200, seed=11) == _rows(engine, 200, seed=11)
  assert _rows(engine, 200, seed=11) != _rows(engine, 200, seed=12)


def test_teardown_drops_the_plan(schema, reference):
  engine = _engine(schema, reference, COUPLED)
  assert engine._row_plan is not None
  engine.teardown()
  assert engine._row_plan is None


# ---------------------------------------------------------------------------
# closed code lists
# ---------------------------------------------------------------------------
def test_a_saturated_code_list_stays_categorical_when_asked(schema, reference):
  default = profile_columns(schema, reference, config=_config())
  closed = profile_columns(schema, reference, config=_config(CLOSED))
  # Above 50 distinct values the default sends the list to the shape route.
  assert default["zone"].kind is ColumnKind.FREE_TEXT
  assert closed["zone"].kind is ColumnKind.CATEGORICAL
  assert set(closed["zone"].categories) <= {r["zone"] for r in reference}
  # An identifier is new on every row: no key makes it a code list.
  assert closed["token"].kind is ColumnKind.FREE_TEXT
  assert closed["payment"].kind is default["payment"].kind


def test_a_closed_code_list_lands_only_codes_of_the_source(schema, reference):
  rows = _rows(_engine(schema, reference, COUPLED + CLOSED))
  assert {r["zone"] for r in rows} <= {r["zone"] for r in reference}
