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
"""Seed sweeps of the local loop (`scripts/local/sweeps.py`).

Pure arithmetic and two JSON files. What is pinned:

  - a sweep is a mean and a sample standard deviation per reading, over the
    runs that have a number for it
  - a difference is called `moved` only beyond a two-sided margin, 95 % for
    the comparison as a whole:
    Welch's for two sweeps, a prediction interval for one run against a
    sweep; with a single run on each side nothing is called
  - the same sweep against itself moves nothing, and a real shift is seen
  - the baseline of a (table, engine) is a named sweep

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import importlib
import math
import random
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"


@pytest.fixture(scope="module")
def sweeps():
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module("sweeps")


def _flats(seed: int, n: int, centre: float, spread: float) -> list[dict]:
  rng = np.random.default_rng(seed)
  return [{
      "trips · table.detection_auc": float(centre + rng.normal(0, spread)),
      "dependence lost · pair.spearman_delta": 18,
      "trips · status": "pass",
      "trips · only sometimes": float(i) if i % 2 else None,
  } for i in range(n)]


def test_a_sweep_is_a_mean_and_a_spread_per_reading(sweeps):
  summary = sweeps.summarise([{"a": 1.0, "b": 10}, {"a": 3.0, "b": 10}])
  assert summary["a"] == {
      "n": 2,
      "mean": 2.0,
      "sd": pytest.approx(math.sqrt(2.0)),
      "min": 1.0,
      "max": 3.0
  }
  assert summary["b"]["sd"] == 0.0


def test_only_numbers_are_readings_and_a_gap_is_not_a_zero(sweeps):
  summary = sweeps.summarise(_flats(0, 6, 0.9, 0.01))
  assert "trips · status" not in summary
  assert summary["trips · only sometimes"]["n"] == 3
  assert summary["trips · table.detection_auc"]["n"] == 6


def test_one_run_has_no_spread(sweeps):
  alone = sweeps.single({"a": 0.5})
  assert alone["a"]["n"] == 1 and alone["a"]["sd"] is None


@pytest.mark.parametrize("df, alpha, expected", [
    (1, 0.05, 12.706),
    (2, 0.05, 4.303),
    (4, 0.05, 2.776),
    (10, 0.05, 2.228),
    (30, 0.05, 2.042),
    (8, 0.001, 5.041),
    (4, 0.01, 4.604),
    (1e7, 0.05, 1.960),
])
def test_the_critical_value_is_students_t(sweeps, df, alpha, expected):
  """Against the printed table, to its three decimals."""
  assert sweeps.critical(df, alpha) == pytest.approx(expected, abs=6e-4)


def test_the_critical_value_widens_as_runs_get_fewer(sweeps):
  assert sweeps.critical(1) > sweeps.critical(2) > sweeps.critical(30)
  # Welch's degrees of freedom are not whole: no rounding to a table row.
  assert sweeps.critical(5) < sweeps.critical(4.9) < sweeps.critical(4)
  # A stricter level is a wider margin.
  assert sweeps.critical(8, 0.001) > sweeps.critical(8, 0.05)
  assert sweeps.critical(0) == math.inf
  assert sweeps.tail(sweeps.critical(6.5, 0.01), 6.5) == pytest.approx(0.01)


def test_a_sweep_against_itself_moves_nothing(sweeps):
  a = sweeps.summarise(_flats(1, 5, 0.9, 0.01))
  rows = {r["reading"]: r["verdict"] for r in sweeps.compare(a, a)}
  # The reading only two of the five runs have is too thin to judge.
  assert rows.pop("trips · only sometimes") == sweeps.UNKNOWN
  assert set(rows.values()) == {sweeps.WITHIN}


def test_two_sweeps_of_the_same_launch_stay_within_noise(sweeps):
  """Different seeds, same centre: the spread explains the difference."""
  a = sweeps.summarise(_flats(1, 5, 0.9, 0.01))
  b = sweeps.summarise(_flats(2, 5, 0.9, 0.01))
  (auc,) = [
      r for r in sweeps.compare(a, b)
      if r["reading"] == "trips · table.detection_auc"
  ]
  assert auc["verdict"] == sweeps.WITHIN
  assert abs(auc["delta"]) <= auc["margin"]


def test_a_real_shift_is_seen(sweeps):
  a = sweeps.summarise(_flats(1, 5, 0.99, 0.004))
  b = sweeps.summarise(_flats(2, 5, 0.90, 0.004))
  rows = {r["reading"]: r for r in sweeps.compare(a, b)}
  auc = rows["trips · table.detection_auc"]
  assert auc["verdict"] == sweeps.MOVED
  assert auc["delta"] == pytest.approx(-0.09, abs=0.01)
  # A reading that is the same number in every run on both sides did not.
  assert rows["dependence lost · pair.spearman_delta"]["verdict"] == (
      sweeps.WITHIN)


def test_the_level_is_for_the_comparison_as_a_whole(sweeps):
  """One reading compared alone is held to 95 %. Thirty compared together
    share that 5 % between them, so each margin is wider."""
  a = sweeps.summarise(_flats(1, 5, 0.9, 0.01))
  b = sweeps.summarise(_flats(2, 5, 0.9, 0.01))
  key = "trips · table.detection_auc"
  (alone,) = sweeps.compare({key: a[key]}, {key: b[key]})
  many_a = {f"reading {n}": a[key] for n in range(30)}
  many_b = {f"reading {n}": b[key] for n in range(30)}
  together = sweeps.compare(many_a, many_b)
  assert all(row["margin"] > alone["margin"] for row in together)
  # The margin of one reading among thirty is the margin at 5 % / 30.
  assert together[0]["margin"] == pytest.approx(
      sweeps._margin(a[key], b[key], 0.05 / 30))


def test_two_sweeps_of_unchanged_code_are_rarely_told_apart(sweeps):
  """What the shared level buys, on simulated sweeps of the same launch:
    thirty noisy readings, five seeds a side, 300 comparisons. Judged at
    95 % each, most comparisons would call something moved; judged as a
    whole, about one in twenty does."""
  rng = random.Random(20261203)

  def sweep():
    return sweeps.summarise([{
        f"reading {n}": rng.gauss(0.5, 0.01) for n in range(30)
    } for _ in range(5)])

  accused = each = 0
  for _ in range(300):
    a, b = sweep(), sweep()
    accused += any(
        row["verdict"] == sweeps.MOVED for row in sweeps.compare(a, b))
    each += any(
        abs(b[name]["mean"] -
            a[name]["mean"]) > sweeps._margin(a[name], b[name]) for name in a)
  assert accused / 300 < 0.08
  assert each / 300 > 0.5


def test_a_count_that_changes_between_two_constant_sweeps_moved(sweeps):
  a = sweeps.summarise([{"lost": 18}] * 3)
  b = sweeps.summarise([{"lost": 1}] * 3)
  (row,) = sweeps.compare(a, b)
  assert row["margin"] == 0.0 and row["verdict"] == sweeps.MOVED


def test_one_run_against_a_sweep_uses_where_one_more_run_would_land(sweeps):
  base = sweeps.summarise(_flats(1, 5, 0.9, 0.01))
  inside = sweeps.single({"trips · table.detection_auc": 0.905})
  outside = sweeps.single({"trips · table.detection_auc": 0.80})
  key = "trips · table.detection_auc"
  near = next(r for r in sweeps.compare(base, inside) if r["reading"] == key)
  far = next(r for r in sweeps.compare(base, outside) if r["reading"] == key)
  assert near["verdict"] == sweeps.WITHIN
  assert far["verdict"] == sweeps.MOVED
  # Wider than the margin between two sweeps of five: one run, not a mean.
  two = next(r for r in sweeps.compare(base, base) if r["reading"] == key)
  assert near["margin"] > two["margin"]
  # The order of the sides does not change the margin.
  back = next(r for r in sweeps.compare(inside, base) if r["reading"] == key)
  assert back["margin"] == pytest.approx(near["margin"])


def test_two_single_runs_are_not_judged(sweeps):
  rows = sweeps.compare(sweeps.single({"a": 1.0}), sweeps.single({"a": 2.0}))
  assert rows[0]["verdict"] == sweeps.UNKNOWN
  assert rows[0]["delta"] == 1.0 and rows[0]["margin"] is None
  text = sweeps.render_compare(rows, "A", "B")
  assert "no seed-to-seed spread" in text


def test_two_seeds_are_not_a_spread(sweeps):
  """Two seeds that happen to agree would make any later difference look
    real: a sweep needs three before its spread is used."""
  pair = sweeps.summarise([{"a": 0.0148}, {"a": 0.0148}])
  assert pair["a"]["sd"] == 0.0
  (row,) = sweeps.compare(pair, sweeps.single({"a": 0.0150}))
  assert row["verdict"] == sweeps.UNKNOWN and row["margin"] is None
  three = sweeps.summarise([{"a": 0.0148}] * 3)
  (row,) = sweeps.compare(three, sweeps.single({"a": 0.0150}))
  assert row["verdict"] == sweeps.MOVED


def test_a_reading_only_one_side_has_is_listed_not_judged(sweeps):
  rows = sweeps.compare(sweeps.summarise([{"a": 1}, {"a": 2}]), {})
  assert rows[0]["b"] is None and rows[0]["verdict"] == sweeps.UNKNOWN


def test_the_rendering_puts_what_moved_first(sweeps):
  a = sweeps.summarise(_flats(1, 5, 0.99, 0.004))
  b = sweeps.summarise(_flats(2, 5, 0.90, 0.004))
  text = sweeps.render_compare(sweeps.compare(a, b), "base", "change")
  lines = text.splitlines()
  assert lines[0] == "A = base" and lines[1] == "B = change"
  assert "1 of 2 readings moved" in text
  header = next(line for line in lines if line.startswith("reading"))
  body = lines[lines.index(header) + 1:]
  assert body[0].endswith(sweeps.MOVED)
  only = sweeps.render_compare(
      sweeps.compare(a, b), "base", "change", moved_only=True)
  assert sweeps.WITHIN not in only.split("verdict")[1]


def test_a_sweep_is_saved_found_and_made_the_baseline(sweeps, tmp_path):
  assert sweeps.names(tmp_path) == []
  assert sweeps.load(tmp_path, "nope") is None
  assert sweeps.baselines(tmp_path) == {}
  sweep = {
      "sweep": "20261203T120000Z-trips-b1_rag",
      "table": "trips",
      "engine": "b1_rag",
      "runs": ["r1", "r2"],
      "readings": sweeps.summarise([{
          "a": 1.0
      }, {
          "a": 2.0
      }]),
  }
  path = sweeps.save(tmp_path, sweep)
  assert path.name == "sweep.json"
  assert sweeps.names(tmp_path) == [sweep["sweep"]]
  assert sweeps.load(tmp_path, sweep["sweep"]) == sweep
  assert sweeps.set_baseline(tmp_path, sweep) == "trips/b1_rag"
  assert sweeps.baselines(tmp_path) == {"trips/b1_rag": sweep["sweep"]}
  # Another engine's baseline is its own.
  sweeps.set_baseline(tmp_path, {
      **sweep, "engine": "b2_library",
      "sweep": "s2"
  })
  assert sweeps.baselines(tmp_path) == {
      "trips/b1_rag": sweep["sweep"],
      "trips/b2_library": "s2"
  }
