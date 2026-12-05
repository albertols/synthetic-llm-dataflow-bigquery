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

Design: docs/DESIGN.md §5 Fidelity
(ADR 0048).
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
from sdfb_core.pools import FreeTextPool
from sdfb_core.pools.store import InMemoryFreeTextPoolStore

ROWS = 4_000
_START = datetime(2022, 2, 1, tzinfo=UTC)
_NULL_BLOCK = ("riders", "rate", "flag")


def _config(text: str = ""):
  values = parse_config_text(f"config_version: 1\n{text}", source="test")
  return resolve({"run_id": "r"}, values).config


COUPLED = "generation:\n  row_structure: coupled\n"
CLOSED = "free_text:\n  closed_vocabulary_unseen_mass: 0.01\n"
# What the three keys were before they became the defaults (2026-12-04), for
# the tests whose subject is what a key changes.
INDEPENDENT = "generation:\n  row_structure: independent\n"
OPEN = "free_text:\n  closed_vocabulary_unseen_mass: null\n"
NO_FLOOR = "generation:\n  min_value_count: 0\n"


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
  return _rows(_engine(schema, reference, INDEPENDENT))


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
# independent is every release before the key; the default is coupled
# ---------------------------------------------------------------------------
def test_independent_fits_no_plan(schema, reference):
  engine = _engine(schema, reference, INDEPENDENT)
  assert engine._row_plan is None


def test_the_default_draws_the_columns_of_a_row_together(schema, reference):
  config = _config()
  assert config.generation.row_structure == "coupled"
  assert config.generation.row_structure_llm == "off"
  assert config.generation.min_value_count == 10
  assert config.free_text.closed_vocabulary_unseen_mass == 0.01
  assert _engine(schema, reference)._row_plan is not None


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


def test_a_coupled_instant_is_not_a_rare_reference_instant(schema, reference):
  """Inverse transform is flat between two equal instants. An instant two
    rows share is spread to its neighbours; one a load job stamped on many
    rows is nobody's own and stays exact."""
  rows = [dict(row) for row in reference]
  twice = datetime(2022, 2, 20, 9, 30, 15, tzinfo=UTC)
  stamp = datetime(2022, 3, 1, 0, 0, 0, tzinfo=UTC)
  for row in rows[:2]:
    row["opened"] = twice
  for row in rows[100:400]:
    row["opened"] = stamp
  landed = _rows(_engine(schema, rows, COUPLED), n=20_000)
  opened = [r["opened"] for r in landed]
  assert twice not in opened
  assert sum(o == stamp for o in opened) / len(opened) == pytest.approx(
      300 / ROWS, abs=0.01)
  # The spread draws stay in the neighbourhood: within the day, here.
  near = [o for o in opened if abs((o - twice).total_seconds()) < 3_600]
  assert near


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
  default = profile_columns(schema, reference, config=_config(OPEN))
  closed = profile_columns(schema, reference, config=_config(CLOSED))
  # Above 50 distinct values the list goes to the shape route with the key off.
  assert default["zone"].kind is ColumnKind.FREE_TEXT
  assert closed["zone"].kind is ColumnKind.CATEGORICAL
  assert set(closed["zone"].categories) <= {r["zone"] for r in reference}
  # An identifier is new on every row: no key makes it a code list.
  assert closed["token"].kind is ColumnKind.FREE_TEXT
  assert closed["payment"].kind is default["payment"].kind


def test_a_closed_code_list_lands_only_codes_of_the_source(schema, reference):
  rows = _rows(_engine(schema, reference, COUPLED + CLOSED))
  assert {r["zone"] for r in rows} <= {r["zone"] for r in reference}


# ---------------------------------------------------------------------------
# relations the model proposes
# ---------------------------------------------------------------------------
PROPOSING = COUPLED.rstrip("\n") + "\n  row_structure_llm: 'on'\n"
_KEY = "__row.relations__"


@pytest.fixture(scope="module")
def renewals(schema, reference):
  """The table with one more instant: a renewal any time in the year after
    the trip opened. Ordered on every row, and far too loose for a search
    to call it a rule."""
  rng = np.random.default_rng(41)
  wider = schema.model_copy(
      update={
          "columns": [
              *schema.columns, schema.columns[1].model_copy(
                  update={"name": "renewed"})
          ]
      })
  rows = [{
      **row, "renewed":
          row["opened"] + timedelta(seconds=float(rng.uniform(0, 3e7)))
  } for row in reference]
  return wider, rows


class _Model:
  """A model client that answers with fixed relations and counts its calls."""

  def __init__(self, relations):
    self.relations, self.calls, self.prompts = relations, 0, []

  def generate_json(self, prompt, json_schema, **kwargs):
    self.calls += 1
    self.prompts.append((prompt, json_schema, kwargs))
    return [{"relations": self.relations}] * kwargs.get("n", 1)


def _context(table, rows, config_text, **extra):
  return GenerationContext(
      table_schema=table,
      reference_rows=rows,
      reference_digest="digest",
      pipeline_run_id="run",
      identity_columns=["trip_id"],
      generator_config=_config(config_text),
      **extra)


_GUESSES = [
    {
        "kind": "lag",
        "target": "renewed",
        "sources": ["opened"]
    },
    {
        "kind": "lag",
        "target": "opened",
        "sources": ["renewed"]
    },  # wrong
    {
        "kind": "sum",
        "target": "distance",
        "sources": ["fare", "tip"]
    },  # wrong
]


def _renewed_first(rows) -> float:
  return sum(r["renewed"] < r["opened"] for r in rows) / len(rows)


def test_the_model_is_not_asked_unless_the_key_is_on(renewals):
  table, rows = renewals
  model = _Model(_GUESSES)
  engine = B1RagEngine()
  engine.setup(model, _context(table, rows, COUPLED))
  assert model.calls == 0
  assert "renewed" not in {r.target for r in engine._row_plan.relations}
  # Coupled alone leaves a loose order broken on some rows.
  assert _renewed_first(_rows(engine)) > 0.005


def test_a_proposal_the_rows_bear_out_becomes_a_rule(renewals):
  table, rows = renewals
  model = _Model(_GUESSES)
  engine = B1RagEngine()
  engine.setup(model, _context(table, rows, PROPOSING))
  assert model.calls == 1  # one call per table, whatever the row count
  prompt, json_schema, kwargs = model.prompts[0]
  assert kwargs["n"] > 1
  names = json_schema["properties"]["relations"]["items"]["properties"]
  # Only columns a rule can read are offered: not the identity column, not
  # the identifier text.
  assert "renewed" in names["target"]["enum"]
  assert "trip_id" not in names["target"]["enum"]
  assert "token" not in names["target"]["enum"] and "token=" not in prompt
  plan = engine._row_plan
  derived = {r.target: r for r in plan.relations}
  assert derived["renewed"].base == "opened"
  # The two wrong guesses changed nothing, and what the data showed stays.
  assert plan.accepted_proposals == 1
  assert derived["closed"].base == "opened"
  assert "distance" not in derived
  assert _renewed_first(_rows(engine)) == 0.0


def test_the_pool_branch_stores_the_proposals_and_workers_read_them_back(
    renewals):
  table, rows = renewals
  branch = B1RagEngine()
  branch.setup(
      _Model(_GUESSES), _context(table, rows, PROPOSING, pool_branch=True))
  stored = branch._free_text_pools[_KEY]
  assert len(stored) == 1 and '"renewed"' in stored[0]

  context = _context(table, rows, PROPOSING)
  store = InMemoryFreeTextPoolStore([
      FreeTextPool(
          reference_digest="digest",
          model_uri=context.pool_key(),
          column=_KEY,
          target=1,
          values=tuple(stored),
          stagnated=False,
          attempts=1)
  ])
  silent = _Model([])
  worker = B1RagEngine()
  worker.setup(silent, context.model_copy(update={"pool_store": store}))
  # A worker with a store verifies what the branch stored and asks nothing.
  assert silent.calls == 0
  assert {r.target for r in worker._row_plan.relations} >= {"renewed"}

  # A worker whose store holds no proposals does not ask either: each
  # process would get its own answer.
  empty = B1RagEngine()
  empty.setup(
      silent,
      context.model_copy(update={"pool_store": InMemoryFreeTextPoolStore()}))
  assert silent.calls == 0
  assert "renewed" not in {r.target for r in empty._row_plan.relations}


def test_a_model_that_fails_proposes_nothing(renewals):
  table, rows = renewals

  class _Broken:

    def generate_json(self, *args, **kwargs):
      raise RuntimeError("no server")

  engine = B1RagEngine()
  engine.setup(_Broken(), _context(table, rows, PROPOSING))
  assert engine._row_plan is not None
  assert engine._row_plan.accepted_proposals == 0


# ---------------------------------------------------------------------------
# the value floor
# ---------------------------------------------------------------------------
FLOOR = "generation:\n  min_value_count: 10\n"


@pytest.fixture(scope="module")
def rare_schema() -> TableSchema:
  return TableSchema.model_validate({
      "table_info": {
          "table_id": "demo.fees"
      },
      "schema": [
          {
              "name": "branch",
              "type": "STRING",
              "mode": "NULLABLE"
          },
          {
              "name": "fee",
              "type": "NUMERIC",
              "mode": "NULLABLE",
              "scale": 2
          },
      ],
  })


@pytest.fixture(scope="module")
def rare_rows() -> list[dict]:
  """Three common branches and two that one and three rows hold; fees that
    are all different but for a standard one and one amount seen twice."""
  rng = np.random.default_rng(51)
  rows = []
  for i in range(600):
    rows.append({
        "branch": ["north", "south", "east"][i % 3],
        "fee": Decimal(f"{10 + rng.gamma(2.0, 20.0):.2f}")
    })
  rows[0]["branch"] = "once"
  for i in (1, 2, 3):
    rows[i]["branch"] = "thrice"
  for i in range(100, 160):
    rows[i]["fee"] = Decimal("25.00")  # a standard fee: common
  rows[4]["fee"] = rows[5]["fee"] = Decimal("777.77")  # held twice: rare
  return rows


class _Source:
  """A source-value store that knows what ten source rows share."""

  def __init__(self, frequent):
    self.frequent, self.asked = frequent, []

  def fetch_frequent(self, column, min_count):
    self.asked.append((column, min_count))
    return self.frequent.get(column)


def _floored(schema, rows, config_text, store=None, n=20_000):
  engine = B1RagEngine()
  engine.setup(
      FakeModelClient(reference_pool=rows),
      GenerationContext(
          table_schema=schema,
          reference_rows=rows,
          reference_digest="digest",
          pipeline_run_id="run",
          generator_config=_config(config_text),
          source_value_store=store,
      ))
  return [
      r.model_dump() for r in engine.generate_batch(n, GenerationConfig(seed=3))
  ]


def test_without_the_floor_a_rare_value_comes_back_as_it_is(
    rare_schema, rare_rows):
  rows = _floored(rare_schema, rare_rows, NO_FLOOR)
  assert {"once", "thrice"} <= {r["branch"] for r in rows}
  assert any(r["fee"] == Decimal("777.77") for r in rows)


def test_with_no_store_the_floor_drops_what_the_sample_holds_once(
    rare_schema, rare_rows):
  rows = _floored(rare_schema, rare_rows, FLOOR)
  branches = {r["branch"] for r in rows}
  # The sample cannot vouch for more than "seen twice".
  assert "once" not in branches and "thrice" in branches
  share = sum(r["branch"] == "north" for r in rows) / len(rows)
  assert share == pytest.approx(1 / 3, abs=0.02)
  fees = [r["fee"] for r in rows]
  # An amount the sample holds twice is moved a step off itself...
  assert Decimal("777.77") not in fees
  # ...and one it holds sixty times is a standard fee, emitted as it is.
  assert sum(f == Decimal("25.00") for f in fees) / len(fees) == pytest.approx(
      0.1, abs=0.02)


def test_with_a_store_the_floor_is_the_sources(rare_schema, rare_rows):
  """The source says which values ten of its rows share, whatever the
    sample happens to hold, and however it spells a number."""
  store = _Source({
      "branch": {"north", "south", "east", "once"},
      "fee": {"25", "777.770"},
  })
  rows = _floored(rare_schema, rare_rows, FLOOR, store)
  assert ("branch", 10) in store.asked and ("fee", 10) in store.asked
  branches = {r["branch"] for r in rows}
  assert "once" in branches and "thrice" not in branches
  assert any(r["fee"] == Decimal("777.77") for r in rows)


def test_a_column_the_floor_would_empty_keeps_what_it_has(rare_schema):
  rows = [{"branch": f"b{i}", "fee": Decimal(f"{i}.50")} for i in range(12)]
  rows += [{"branch": "b0", "fee": Decimal("0.50")}]
  store = _Source({"branch": set(), "fee": set()})
  out = _floored(rare_schema, rows, FLOOR, store, n=300)
  assert {r["branch"] for r in out} <= {r["branch"] for r in rows}
  assert len(out) == 300
