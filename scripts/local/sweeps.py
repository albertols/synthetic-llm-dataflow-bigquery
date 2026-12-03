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
"""Seed sweeps for the local loop: what a reading is, and what is noise.

One loop run is one seed. Two runs that differ only in their seed do not
score the same, so a difference between two single runs says nothing until
it is larger than that spread. A sweep is the same launch over several
seeds; this module turns its scoreboards into one mean and one standard
deviation per reading, and compares two of them (or a run against one) with
the spread in hand.

  summarise(flats)      per reading: n, mean, sd, min, max
  compare(a, b)         per reading: the difference, the margin a difference
                        must exceed (95 % for the whole comparison), and
                        `moved` or `within noise`
  save / load           `runs/local_loop/_sweeps/<SWEEP>/sweep.json`
  baselines             which sweep is the reference for a (table, engine)

The margin is a two-sided interval on the difference: Welch's standard error
and degrees of freedom for two sweeps, a prediction interval when one side
is a single run. Its level is 95 % for the comparison as a whole, not per
reading: a scoreboard has some thirty readings, and at 95 % each, one or two
of them would be called moved between two sweeps of the same code. So the
level is shared out over the readings judged (Bonferroni), and `moved` means
what a reader takes it to mean: if nothing changed, the chance that any
reading at all is called moved is at most 5 %.

With one run on each side there is no spread to judge by, and the comparison
says so instead of calling anything. A sweep of fewer than three seeds
counts as no spread either: two seeds that happen to agree would make every
later difference look real.

No I/O beyond the two JSON files; `loop.py` owns the runs.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SWEEPS_DIR = "_sweeps"
BASELINES_FILE = "_baselines.json"
MOVED, WITHIN, UNKNOWN = "moved", "within noise", "spread unknown"
# The level of a comparison as a whole.
LEVEL = 0.95
# Differences below this are the same number written twice.
_EQUAL = 1e-12
# The fewest seeds whose spread is taken as one.
MIN_SEEDS = 3
# Numerics of the t distribution: continued-fraction terms and precision,
# the halvings of the search for a critical value, and where it gives up.
_BETA_TERMS, _BETA_EXACT = 300, 1e-14
_BISECTIONS, _T_CEILING = 80, 1e12
# A whole number up to here is printed as one; beyond, in scientific form.
_WHOLE_SHOWN = 1e9


def _beta_fraction(a: float, b: float, x: float) -> float:
  """The continued fraction of the incomplete beta function (modified
    Lentz), for x below the function's turning point."""
  tiny = 1e-300
  c, d = 1.0, 1.0 - (a + b) * x / (a + 1.0)
  d = 1.0 / (d if abs(d) > tiny else tiny)
  value = d
  for m in range(1, _BETA_TERMS):
    for numerator in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                      -(a + m) * (a + b + m) * x / ((a + 2 * m) *
                                                    (a + 2 * m + 1))):
      d = 1.0 + numerator * d
      d = 1.0 / (d if abs(d) > tiny else tiny)
      c = 1.0 + numerator / c
      c = c if abs(c) > tiny else tiny
      value *= d * c
    if abs(d * c - 1.0) < _BETA_EXACT:
      break
  return value


def _incomplete_beta(a: float, b: float, x: float) -> float:
  """The regularised incomplete beta function I_x(a, b)."""
  if x <= 0.0:
    return 0.0
  if x >= 1.0:
    return 1.0
  front = math.exp(
      math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) +
      b * math.log1p(-x))
  if x < (a + 1.0) / (a + b + 2.0):
    return front * _beta_fraction(a, b, x) / a
  return 1.0 - front * _beta_fraction(b, a, 1.0 - x) / b


def tail(t: float, df: float) -> float:
  """P(|T| > t) for Student's t with `df` degrees of freedom."""
  return _incomplete_beta(df / 2.0, 0.5, df / (df + t * t))


def critical(df: float, alpha: float = 1 - LEVEL) -> float:
  """The two-sided critical value of Student's t: the `c` with
    P(|T| > c) = `alpha`. Infinite below one degree of freedom."""
  if df < 1 or alpha <= 0:
    return math.inf
  low, high = 0.0, 1.0
  while tail(high, df) > alpha:
    low, high = high, high * 2
    if high > _T_CEILING:
      return math.inf
  for _ in range(_BISECTIONS):
    middle = (low + high) / 2
    if tail(middle, df) > alpha:
      low = middle
    else:
      high = middle
  return high


def stats(values: Sequence[float]) -> dict[str, Any]:
  """n, mean, sample standard deviation (None for one value), min, max."""
  n = len(values)
  mean = sum(values) / n
  sd = None
  if n > 1:
    sd = math.sqrt(sum((v - mean)**2 for v in values) / (n - 1))
  return {
      "n": n,
      "mean": mean,
      "sd": sd,
      "min": min(values),
      "max": max(values)
  }


def summarise(flats: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
  """Per reading, its statistics over the runs that have a number for it."""
  readings: dict[str, list[float]] = {}
  for flat in flats:
    for name, value in flat.items():
      if isinstance(value, (int, float)) and not isinstance(value, bool):
        readings.setdefault(name, []).append(float(value))
  return {name: stats(values) for name, values in sorted(readings.items())}


def _variance(side: Mapping[str, Any]) -> float | None:
  """A side's variance, when it has enough seeds for one."""
  if side.get("sd") is None or side["n"] < MIN_SEEDS:
    return None
  return float(side["sd"]**2)


def _margin(a: Mapping[str, Any],
            b: Mapping[str, Any],
            alpha: float = 1 - LEVEL) -> float | None:
  """What |mean(b) - mean(a)| must exceed to be more than seed noise at
    level `alpha`; None when neither side has a spread."""
  var_a, var_b = _variance(a), _variance(b)
  if var_a is None and var_b is None:
    return None
  if var_a is not None and var_b is not None:
    se2 = var_a / a["n"] + var_b / b["n"]
    if se2 <= 0:
      return 0.0
    # Welch-Satterthwaite.
    df = se2**2 / ((var_a / a["n"])**2 / (a["n"] - 1) + (var_b / b["n"])**2 /
                   (b["n"] - 1))
    return critical(df, alpha) * math.sqrt(se2)
  # One side is a single run: where one more run of the other would land.
  many = a if var_a is not None else b
  variance = var_a if var_a is not None else var_b
  assert variance is not None
  return critical(many["n"] - 1, alpha) * math.sqrt(variance *
                                                    (1 + 1 / many["n"]))


def compare(a: Mapping[str, Mapping[str, Any]],
            b: Mapping[str, Mapping[str, Any]],
            level: float = LEVEL) -> list[dict[str, Any]]:
  """Every reading either side has, with its verdict.

    `level` is for the comparison as a whole: it is shared out over the
    readings that can be judged, so each one is held to a stricter margin
    the more of them there are.
    """
  both = [
      name for name in sorted(set(a) | set(b))
      if name in a and name in b and _margin(a[name], b[name]) is not None
  ]
  alpha = (1 - level) / max(len(both), 1)
  rows = []
  for name in sorted(set(a) | set(b)):
    left, right = a.get(name), b.get(name)
    row: dict[str, Any] = {
        "reading": name,
        "a": None if left is None else left["mean"],
        "b": None if right is None else right["mean"],
        "delta": None,
        "margin": None,
        "verdict": UNKNOWN,
    }
    if left is not None and right is not None:
      row["delta"] = right["mean"] - left["mean"]
      row["margin"] = _margin(left, right, alpha)
      if row["margin"] is not None:
        row["verdict"] = (
            MOVED if abs(row["delta"]) > max(row["margin"], _EQUAL) else WITHIN)
    rows.append(row)
  return rows


def _number(value: Any) -> str:
  if value is None:
    return "-"
  if float(value).is_integer() and abs(value) < _WHOLE_SHOWN:
    return str(int(value))
  return f"{value:.4g}"


def render_compare(rows: Sequence[Mapping[str, Any]],
                   a: str,
                   b: str,
                   moved_only: bool = False) -> str:
  """The comparison as text: the readings that moved first."""
  order = {MOVED: 0, UNKNOWN: 1, WITHIN: 2}
  shown = sorted((r for r in rows if not moved_only or r["verdict"] == MOVED),
                 key=lambda r: (order[r["verdict"]], r["reading"]))
  moved = sum(r["verdict"] == MOVED for r in rows)
  judged = sum(r["verdict"] != UNKNOWN for r in rows)
  lines = [f"A = {a}", f"B = {b}", ""]
  if judged:
    lines.append(f"{moved} of {judged} readings moved by more than the "
                 f"seed-to-seed spread ({LEVEL:.0%} for the comparison as a "
                 "whole).")
  else:
    lines.append("Neither side is a sweep: there is no seed-to-seed spread to "
                 "judge a difference by. `loop.py sweep` gives one.")
  lines.append("")
  width = max((len(r["reading"]) for r in shown), default=7)
  lines.append("  ".join([
      "reading".ljust(width),
      *(title.rjust(10) for title in ("A", "B", "B - A", "margin")), "verdict"
  ]))
  for row in shown:
    lines.append("  ".join([
        row["reading"].ljust(width),
        *(_number(row[key]).rjust(10) for key in ("a", "b", "delta", "margin")),
        row["verdict"]
    ]))
  return "\n".join(lines)


def single(flat: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
  """One run's readings in a sweep's shape (n = 1, no spread)."""
  return summarise([flat])


def save(runs_dir: Path, sweep: Mapping[str, Any]) -> Path:
  """Write a sweep under `<runs_dir>/_sweeps/<name>/sweep.json`."""
  path = runs_dir / SWEEPS_DIR / str(sweep["sweep"]) / "sweep.json"
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(
      json.dumps(sweep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
  return path


def load(runs_dir: Path, name: str) -> dict[str, Any] | None:
  path = runs_dir / SWEEPS_DIR / name / "sweep.json"
  if not path.is_file():
    return None
  loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
  return loaded


def names(runs_dir: Path) -> list[str]:
  root = runs_dir / SWEEPS_DIR
  if not root.is_dir():
    return []
  return sorted(p.name for p in root.iterdir() if (p / "sweep.json").is_file())


def baseline_key(table: str, engine: str) -> str:
  return f"{table}/{engine}"


def baselines(runs_dir: Path) -> dict[str, str]:
  """`table/engine` -> the sweep that is its reference."""
  path = runs_dir / BASELINES_FILE
  if not path.is_file():
    return {}
  loaded: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
  return loaded


def set_baseline(runs_dir: Path, sweep: Mapping[str, Any]) -> str:
  """Make `sweep` the reference for its table and engine; returns the key."""
  key = baseline_key(str(sweep["table"]), str(sweep["engine"]))
  current = baselines(runs_dir)
  current[key] = str(sweep["sweep"])
  runs_dir.mkdir(parents=True, exist_ok=True)
  (runs_dir / BASELINES_FILE).write_text(
      json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
  return key
