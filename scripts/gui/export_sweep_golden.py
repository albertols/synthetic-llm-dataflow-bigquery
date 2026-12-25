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
"""The sweep golden: pairs of seed sweeps through the local loop's `compare`.

`scripts/gui/export_golden_fixtures.py` imports `sweep_golden()` from here and
writes `gui/packages/contracts/generated/golden/sweeps.json`; the GUI's
`gui/packages/stats/src/sweeps.golden.test.ts` replays every case through the
TypeScript port (`packages/stats/src/sweeps.ts`) and asserts the statistics,
the margins and the verdicts `scripts/local/sweeps.py` gives, so a sweep never
reads "moved" in the GUI and "within noise" in `loop.py compare`.

Each case is two lists of runs, each run a flat mapping of reading to number;
`summarise` turns each list into per-reading statistics and `compare` judges
them. The cases sit on each branch of `margin`:

    two sweeps of three seeds or more    Welch's standard error and degrees of
                                         freedom, Bonferroni over the readings
    one side a single run (or < 3 seeds) a prediction interval on the other
    neither side a spread                nothing judged: "spread unknown"
    no variance on either side           a margin of 0: any delta has moved

with readings present on one side only, unequal seed counts, and a dozen
readings whose shared-out level makes each margin wider. A table of critical
values of Student's t pins `critical` on its own.

Environment: `scripts/local/sweeps.py` imports only the standard library; it
is loaded from its file. Numbers that pass through `exp`, `log` or `lgamma`
(margins, critical values) are rounded to 10 significant digits so the file is
the same on every machine; means and standard deviations are correctly rounded
IEEE 754 and are rounded to 12 decimals as the other goldens are.

Design: docs/DESIGN.md §12 Platform GUI
(ADR 0042).
"""

from __future__ import annotations

import importlib.util
import math
from types import ModuleType
from typing import Any

import export_scoring_golden

_DECIMALS = 12
_SIGNIFICANT = 10
# The one reading of the dozen-readings case whose second sweep is shifted.
_SHIFTED = 3


def _import_sweeps() -> ModuleType:
  """`scripts/local/sweeps.py`, loaded from its file (it is not a package)."""
  path = export_scoring_golden.REPO / "scripts" / "local" / "sweeps.py"
  spec = importlib.util.spec_from_file_location("local_sweeps", path)
  assert spec is not None and spec.loader is not None
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def _fixed(value: float | None) -> float | None:
  """A correctly rounded number, to 12 decimals."""
  return None if value is None else round(value, _DECIMALS)


def _sig(value: float | None) -> float | str | None:
  """A transcendental result, to 10 significant digits; infinity as '+inf'."""
  if value is None:
    return None
  if math.isinf(value):
    return "+inf"
  return float(f"{value:.{_SIGNIFICANT}g}")


def _runs(values: dict[str, list[Any]]) -> list[dict[str, float]]:
  """Reading -> one number per seed, as a list of runs (a reading may skip a
  seed: None)."""
  count = max(len(v) for v in values.values())
  return [{
      name: series[i]
      for name, series in values.items()
      if i < len(series) and series[i] is not None
  }
          for i in range(count)]


# (note, the runs of side A, the runs of side B).
CASES: tuple[tuple[str, dict[str, list[Any]], dict[str, list[Any]]], ...] = (
    ("two five-seed sweeps: one reading moved, two within noise", {
        "overall_score": [0.81, 0.83, 0.82, 0.8, 0.84],
        "privacy_score": [0.91, 0.9, 0.92, 0.93, 0.91],
        "fidelity_score": [0.7, 0.72, 0.69, 0.71, 0.73],
    }, {
        "overall_score": [0.82, 0.8, 0.83, 0.81, 0.82],
        "privacy_score": [0.71, 0.73, 0.7, 0.72, 0.74],
        "fidelity_score": [0.71, 0.7, 0.72, 0.73, 0.7],
    }),
    ("unequal seed counts (three and seven): Welch's degrees of freedom", {
        "overall_score": [0.6, 0.66, 0.63],
    }, {
        "overall_score": [0.7, 0.71, 0.69, 0.72, 0.7, 0.71, 0.73],
    }),
    ("a single run against a five-seed sweep: a prediction interval", {
        "overall_score": [0.74],
        "diversity_score": [0.5],
    }, {
        "overall_score": [0.81, 0.83, 0.82, 0.8, 0.84],
        "diversity_score": [0.51, 0.49, 0.52, 0.5, 0.48],
    }),
    ("two seeds are no spread: the five-seed side's prediction interval", {
        "overall_score": [0.8, 0.95],
    }, {
        "overall_score": [0.81, 0.83, 0.82, 0.8, 0.84],
    }),
    ("two single runs: nothing is judged", {
        "overall_score": [0.8],
    }, {
        "overall_score": [0.6],
    }),
    ("two seeds a side: still no spread, nothing judged", {
        "overall_score": [0.8, 0.82],
    }, {
        "overall_score": [0.6, 0.61],
    }),
    ("readings on one side only: spread unknown, with no delta", {
        "overall_score": [0.8, 0.82, 0.81],
        "privacy_score": [0.9, 0.91, 0.92],
    }, {
        "overall_score": [0.79, 0.83, 0.8],
        "integrity_score": [1.0, 1.0, 1.0],
    }),
    ("no variance on either side: a margin of 0, so any delta has moved", {
        "integrity_score": [1.0, 1.0, 1.0],
        "metrics_fail": [2, 2, 2],
    }, {
        "integrity_score": [1.0, 1.0, 1.0],
        "metrics_fail": [3, 3, 3],
    }),
    ("a reading missing on one seed counts the seeds that have it", {
        "privacy_score": [0.9, None, 0.92, 0.91],
    }, {
        "privacy_score": [0.8, 0.82, 0.81, 0.83],
    }),
    ("a dozen readings: the level is shared out, so each margin is wider "
     "than alone", {
         f"r{i:02d}": [0.5 + 0.01 * ((i * 7 + k * 3) % 5) for k in range(5)]
         for i in range(12)
     }, {
         f"r{i:02d}": [
             0.5 + 0.01 * ((i * 5 + k * 2) % 5) + (0.03 if i == _SHIFTED else 0)
             for k in range(5)
         ] for i in range(12)
     }),
)

# Student's t: (degrees of freedom, alpha) pairs for the critical-value table.
CRITICAL = ((1, 0.05), (2, 0.05), (3, 0.05), (4.5, 0.05), (10, 0.05), (30,
                                                                       0.05),
            (1000, 0.05), (4, 0.004166666666666667), (8, 0.001), (0.5, 0.05))


def _summary(summary: dict[str, dict[str, Any]]) -> dict[str, Any]:
  return {
      name: {
          "n": s["n"],
          "mean": _fixed(s["mean"]),
          "sd": _fixed(s["sd"]),
          "min": s["min"],
          "max": s["max"],
      } for name, s in summary.items()
  }


def sweep_golden() -> dict[str, Any]:
  """The golden document written as `golden/sweeps.json`."""
  sweeps = _import_sweeps()
  cases = []
  for index, (note, a, b) in enumerate(CASES, start=1):
    runs_a, runs_b = _runs(a), _runs(b)
    sum_a, sum_b = sweeps.summarise(runs_a), sweeps.summarise(runs_b)
    rows = sweeps.compare(sum_a, sum_b)
    cases.append({
        "id": f"s{index:02d}",
        "note": note,
        "a": runs_a,
        "b": runs_b,
        "python": {
            "summary_a":
                _summary(sum_a),
            "summary_b":
                _summary(sum_b),
            "rows": [{
                "reading": row["reading"],
                "a": _fixed(row["a"]),
                "b": _fixed(row["b"]),
                "delta": _fixed(row["delta"]),
                "margin": _sig(row["margin"]),
                "verdict": row["verdict"],
            } for row in rows],
        },
    })
  return {
      "generated_by": "scripts/gui/export_golden_fixtures.py",
      "cases_from": "scripts/gui/export_sweep_golden.py",
      "python": export_scoring_golden.PYTHON,
      "source": "scripts/local/sweeps.py (summarise, margin, compare, "
                "critical)",
      "encoding": "runs are flat reading -> number mappings; margins and "
                  "critical values are rounded to 10 significant digits, "
                  "infinity is '+inf'; means and deviations to 12 decimals",
      "level": sweeps.LEVEL,
      "min_seeds": sweeps.MIN_SEEDS,
      "verdicts": [sweeps.MOVED, sweeps.WITHIN, sweeps.UNKNOWN],
      "critical": [{
          "df": df,
          "alpha": alpha,
          "value": _sig(sweeps.critical(df, alpha)),
      } for df, alpha in CRITICAL],
      "cases": cases,
  }
