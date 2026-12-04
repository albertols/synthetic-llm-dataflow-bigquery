#!/usr/bin/env python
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
"""Regenerate the open-data figures (design 2026-12-04).

    uv run --no-sync python3 scripts/doc/make_open_data_figures.py
    uv run --no-sync python3 scripts/doc/make_open_data_figures.py --table

Writes, under docs/designs/assets/, one figure per claim:

  open-data-tables.png
      The new tables are wider and emptier than the loop's first ones: from
      5 to 100 columns, and up to three cells in four empty.
  open-data-baseline.png
      Drawn column by column, every new table loses the dependence its
      source has, as the first tables did.

`--table` prints the same numbers, and the key checks of the three relational
launches, as the markdown tables the design document carries, so those are
generated too, not typed.

Every number is in `MEASURED`: the tables as `scripts/local/open_data.py`
fetched them on the day named there (three of the five sources are live
portals: a later fetch is other rows), and the readings of one five-seed
sweep per dataset (`scripts/local/loop.py sweep`,
`runs/local_loop/_sweeps/<SWEEP>/sweep.json`, local and gitignored) and of
one relational launch per pair read back with `peek.py fk`.

Palette matches the design-doc asset set: BLUE = the source or what is kept,
ORANGE = what is lost, AQUA and PURPLE = two more kinds of column. The OKLab
separation check runs on every regeneration.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless backend.
# pylint: disable=wrong-import-position

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import NamedTuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "designs" / "assets"

BLUE, ORANGE, AQUA, PURPLE = "#2a78d6", "#eb6834", "#1baf7a", "#7a3fd1"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045
# Segments that touch in a bar, in order.
_TOUCHING = ((BLUE, AQUA), (AQUA, ORANGE), (ORANGE, PURPLE))

# ============================================================================
# MEASURED
# ============================================================================
FETCHED = "2026-12-04"


class Table(NamedTuple):
  """One table as fetched: its rows, its columns by kind, and how empty."""
  rows: int
  text: int  # STRING: free text, names and codes kept as text
  numbers: int  # INT64, FLOAT64, NUMERIC
  instants: int  # DATE, TIMESTAMP
  flags: int  # BOOL
  empty: float  # share of cells that are NULL
  sparse: int  # columns NULL on more than half the rows

  @property
  def columns(self) -> int:
    return self.text + self.numbers + self.instants + self.flags


# `open_data.py fetch all` on FETCHED, then each table's landing schema
# (`open_data.schema`) and its NULL counts. `claims` is a pinned file; the
# other four are a slice of a stream or of a live portal.
TABLES: dict[str, Table] = {
    "payments.cards": Table(571, 1, 2, 2, 0, 0.000, 0),
    "payments.transactions": Table(250_737, 8, 3, 1, 1, 0.097, 1),
    "claims.beneficiaries": Table(116_352, 18, 12, 2, 0, 0.031, 1),
    "claims.inpatient_claims": Table(66_705, 24, 7, 4, 0, 0.224, 7),
    "claims.outpatient_claims": Table(779_537, 67, 5, 2, 0, 0.740, 59),
    "mortgages.applications": Table(135_608, 77, 23, 0, 0, 0.316, 32),
    "housing_es.certificates": Table(150_950, 35, 25, 1, 7, 0.137, 9),
    "accidents_es.accidents": Table(21_688, 7, 3, 1, 0, 0.011, 0),
    "accidents_es.people": Table(51_067, 8, 1, 0, 2, 0.172, 1),
}


class Baseline(NamedTuple):
  """One five-seed sweep of `b1_rag` with every column drawn on its own
    (`generation.row_structure: independent`, the default of the branch the
    sweeps ran on). The pairs of columns the source ties together by rank
    and by category are counted over every table the launch landed, with
    how many of them were lost (a mean over the seeds). The classifier's
    AUC between the two sides and the within-row rules of the source that
    the landed rows break are those of the table named."""
  sweep: str
  table: str
  root_rows: int
  landed: tuple[int, int]  # rows of the table named: fewest, most
  rank_pairs: int
  rank_lost: float
  category_pairs: int
  category_lost: float
  auc: float
  rules: int
  rules_broken: float


# `loop.py sweep --seeds 5 --fresh --label open-baseline`, seeds 1 to 5, from
# a clean tree at 8113fb0; `pair.spearman_delta` and `pair.cramers_v_delta`
# of the dependence block, `table.detection_auc` and "rules broken" of the
# table named, each run's scoreboard for the rows that landed.
BASELINE: dict[str, Baseline] = {
    "payments":
        Baseline("20261204T162213Z-transactions-b1_rag-open-baseline",
                 "transactions", 60, (22_159, 29_274), 3, 3.0, 18, 18.0, 0.9999,
                 6, 3.0),
    "claims":
        Baseline("20261204T165708Z-inpatient_claims-b1_rag-open-baseline",
                 "inpatient_claims", 5_000, (2_821, 3_020), 41, 37.2, 121,
                 120.8, 1.0, 5, 4.0),
    "mortgages":
        Baseline("20261204T175814Z-applications-b1_rag-open-baseline",
                 "applications", 5_000, (5_000, 5_000), 42, 35.4, 25, 21.6,
                 0.9987, 120, 71.2),
    "housing_es":
        Baseline("20261204T172004Z-certificates-b1_rag-open-baseline",
                 "certificates", 5_000, (5_000, 5_000), 75, 72.8, 74, 69.8,
                 0.9995, 63, 37.0),
    "accidents_es":
        Baseline("20261204T162857Z-people-b1_rag-open-baseline", "people",
                 2_500, (5_753, 5_854), 0, 0.0, 18, 17.2, 0.9509, 3, 3.0),
}


class Keys(NamedTuple):
  """One relational launch (seed 1) read back with `peek.py fk`: the rows
    asked of the root table, the rows each table landed, and the rows that
    break a primary or a foreign key of the model."""
  model: str
  root_rows: int
  landed: dict[str, int]
  violations: int


# `run_local.py --relationships <model> --num_rows <root rows> -- --seed=1`
# on a fresh stack at 8113fb0, then `peek.py fk <model>` (exit 0 each).
KEYS: dict[str, Keys] = {
    "payments":
        Keys("open_payments.yaml", 60, {
            "cards": 60,
            "transactions": 36_386
        }, 0),
    "claims":
        Keys(
            "open_claims.yaml", 5_000, {
                "beneficiaries": 5_000,
                "inpatient_claims": 2_832,
                "outpatient_claims": 33_686
            }, 0),
    "accidents_es":
        Keys("open_accidents_es.yaml", 2_500, {
            "accidents": 2_500,
            "people": 5_938
        }, 0),
}

# ============================================================================


def _style(ax, axis="x"):
  ax.set_facecolor(SURFACE)
  for side in ("top", "right", "left"):
    ax.spines[side].set_visible(False)
  ax.spines["bottom"].set_color(GRID)
  ax.tick_params(colors=MUTED, labelsize=9.5, length=0)
  ax.grid(axis=axis, color=GRID, linewidth=0.8, alpha=0.9)
  ax.set_axisbelow(True)


def _title(ax, text, sub=""):
  ax.set_title(
      text,
      color=INK,
      fontsize=12,
      fontweight="600",
      loc="left",
      pad=28 if sub else 10)
  if sub:
    ax.text(
        0,
        1.03,
        sub,
        transform=ax.transAxes,
        color=MUTED,
        fontsize=9.5,
        va="bottom")


def _save(fig, name: str) -> None:
  fig.savefig(ASSETS / f"open-data-{name}.png", dpi=170, facecolor=SURFACE)
  plt.close(fig)


def fig_tables():
  """Columns per table by kind, and the share of empty cells."""
  labels = list(TABLES)
  kinds = (("text and codes", BLUE, [t.text for t in TABLES.values()]),
           ("numbers", AQUA, [t.numbers for t in TABLES.values()
                             ]), ("dates and instants", ORANGE,
                                  [t.instants for t in TABLES.values()]),
           ("yes / no", PURPLE, [t.flags for t in TABLES.values()]))
  fig, ax = plt.subplots(figsize=(9.4, 4.6))
  _style(ax)
  rows = range(len(labels))
  left = [0] * len(labels)
  for name, color, counts in kinds:
    ax.barh(
        rows,
        counts,
        left=left,
        color=color,
        height=0.6,
        label=name,
        edgecolor=SURFACE,
        linewidth=1.2)
    left = [a + b for a, b in zip(left, counts, strict=True)]
  for row, table in enumerate(TABLES.values()):
    ax.text(
        table.columns + 1.5,
        row,
        f"{table.columns} columns · {table.empty:.0%} of cells empty",
        va="center",
        color=INK,
        fontsize=9.5)
  ax.set_yticks(list(rows), labels, color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, 150)
  ax.set_xlabel("columns", color=MUTED, fontsize=9.5)
  ax.legend(
      frameon=False, fontsize=9.5, loc="lower right", labelcolor=INK, ncols=2)
  _title(ax, "The new tables are wider and emptier than the first ones",
         f"nine tables of five sources, as fetched on {FETCHED}")
  fig.subplots_adjust(left=0.25, right=0.97, top=0.84, bottom=0.13)
  _save(fig, "tables")


def fig_baseline():
  """Per dataset: the pairs its source ties together, and those lost."""
  labels = list(BASELINE)
  fig, ax = plt.subplots(figsize=(9.4, 3.9))
  _style(ax)
  rows = range(len(labels))
  total = [b.rank_pairs + b.category_pairs for b in BASELINE.values()]
  lost = [b.rank_lost + b.category_lost for b in BASELINE.values()]
  ax.barh(rows, total, color=BLUE, height=0.6, label="in the source")
  ax.barh(rows, lost, color=ORANGE, height=0.3, label="lost in what landed")
  for row, (have, gone) in enumerate(zip(total, lost, strict=True)):
    ax.text(
        have + max(total) * 0.015,
        row,
        f"{gone:.0f} of {have} lost",
        va="center",
        color=INK,
        fontsize=9.5)
  ax.set_yticks(list(rows), labels, color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, max(total) * 1.25)
  ax.set_xlabel(
      "pairs of columns tied together in the source, by rank or by category",
      color=MUTED,
      fontsize=9.5)
  ax.legend(frameon=False, fontsize=9.5, loc="lower right", labelcolor=INK)
  _title(ax, "Drawn column by column, every new table loses its dependence",
         "b1_rag with row_structure: independent, five seeds a dataset")
  fig.subplots_adjust(left=0.27, right=0.97, top=0.82, bottom=0.16)
  _save(fig, "baseline")


def tables_table() -> str:
  lines = [
      "| table | rows | columns | text and codes | numbers | dates and "
      "instants | yes / no | cells empty | columns more than half empty |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for name, t in TABLES.items():
    lines.append(f"| `{name}` | {t.rows:,} | {t.columns} | {t.text} | "
                 f"{t.numbers} | {t.instants} | {t.flags} | {t.empty:.0%} | "
                 f"{t.sparse} |")
  return "\n".join(lines)


def baseline_table() -> str:
  lines = [
      "| dataset | root rows asked | table read | its rows landed | "
      "rank-dependent pairs lost | category-dependent pairs lost | "
      "`table.detection_auc` | rules of the source broken |",
      "|---|---:|---|---:|---:|---:|---:|---:|",
  ]
  for name, b in BASELINE.items():
    fewest, most = b.landed
    landed = f"{most:,}" if fewest == most else f"{fewest:,} to {most:,}"
    lines.append(
        f"| `{name}` | {b.root_rows:,} | `{b.table}` | {landed} | "
        f"{b.rank_lost:.1f} of {b.rank_pairs} | {b.category_lost:.1f} of "
        f"{b.category_pairs} | {b.auc:.4f} | {b.rules_broken:.1f} of "
        f"{b.rules} |")
  return "\n".join(lines)


def keys_table() -> str:
  lines = [
      "| dataset | model | root rows asked | rows landed | rows breaking a "
      "key |",
      "|---|---|---:|---|---:|",
  ]
  for name, k in KEYS.items():
    landed = ", ".join(
        f"`{table}` {rows:,}" for table, rows in k.landed.items())
    lines.append(f"| `{name}` | `{k.model}` | {k.root_rows:,} | {landed} | "
                 f"{k.violations} |")
  return "\n".join(lines)


def _srgb_to_oklab(hexstr):
  r, g, b = (int(hexstr[i:i + 2], 16) / 255 for i in (1, 3, 5))

  def lin(u):
    return u / 12.92 if u <= SRGB_CUTOFF else ((u + 0.055) / 1.055)**2.4

  r, g, b = lin(r), lin(g), lin(b)
  l_ = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  m = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  s_ = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  return (
      0.2104542553 * l_ + 0.7936177850 * m - 0.0040720468 * s_,
      1.9779984951 * l_ - 2.4285922050 * m + 0.4505937099 * s_,
      0.0259040371 * l_ + 0.7827717662 * m - 0.8086757660 * s_,
  )


def _check_palette():
  de, first, second = min(
      (100 * math.dist(_srgb_to_oklab(first), _srgb_to_oklab(second)), first,
       second) for first, second in (*_TOUCHING, (BLUE, ORANGE)))
  flag = "ok" if de >= CVD_FLOOR else "FAIL"
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}): worst "
        f"touching pair {first} vs {second} dE = {de:5.1f}  {flag}")
  if de < CVD_FLOOR:
    raise SystemExit("palette separation below floor")


def main() -> None:
  if "--table" in sys.argv[1:]:
    print("\n\n".join((tables_table(), baseline_table(), keys_table())))
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  fig_tables()
  written = ASSETS / "open-data-tables.png"
  print(f"wrote {written}")
  fig_baseline()
  written = ASSETS / "open-data-baseline.png"
  print(f"wrote {written}")


if __name__ == "__main__":
  main()
