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
"""Regenerate the local-loop baseline figures (design 2026-12-03).

    uv run --no-sync python3 scripts/doc/make_local_loop_figures.py
    uv run --no-sync python3 scripts/doc/make_local_loop_figures.py --table

Writes, under docs/designs/assets/, one figure per claim:

  local-loop-baseline-dependence.png
      On every skew scenario both engines lose every column pair the source
      ties together, on every seed.
  local-loop-baseline-rules.png
      About half of the landed trips end before they start, whichever engine,
      scenario and seed.
  local-loop-baseline-partitions.png
      Where one day holds four source rows in ten, b1_rag lands three in a
      hundred there; b2_library lands three in ten.

  local-loop-compare-level.png   (concept: no measured number)
      Asked of thirty readings at 95 % each, unchanged code is usually
      accused of a change; asked of the comparison as a whole, one time in
      twenty.

`--table` prints the same numbers as the markdown tables the design document
carries, so those are generated too, not typed.

Every number is in `MEASURED`, read off the baseline sweeps named there
(`scripts/local/loop.py sweep`, `runs/local_loop/_sweeps/<SWEEP>/sweep.json`
and its runs' scoreboards, local and gitignored): a mean and a sample
standard deviation over five seeds per cell. A later sweep is a one-place
edit: replace its entry and run this script again.

Palette matches the design-doc asset set: BLUE = the source, ORANGE = a
defect. The OKLab separation check runs on every regeneration.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless backend.
# pylint: disable=wrong-import-position

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import NamedTuple

# The loop's own comparison (`scripts/local/sweeps.py`): the margins printed
# by `--table` are computed by the code that judges a change, not restated.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local"))
import sweeps

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "designs" / "assets"

BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045


class R(NamedTuple):
  """A reading over a sweep's seeds: mean and sample standard deviation."""
  mean: float
  sd: float


class Cell(NamedTuple):
  """One baseline sweep: an engine on a scenario, over its seeds."""
  sweep: str
  seeds: int
  # `pair.spearman_delta`: (mean lost, dependent in the source, mean
  # invented). The source is the same on every seed, so the middle one is
  # a count.
  spearman: tuple[float, int, float]
  # `pair.cramers_v_delta`, the same three.
  cramers: tuple[float, int, float]
  corr_max: R  # table.corr_max_delta
  auc: R  # table.detection_auc
  # Share of landed rows that break a rule the source obeys; None when the
  # scenario's source has no such rule.
  ordered: R  # pickup_datetime <= dropoff_datetime
  month: R  # data_file_month is the month of pickup_datetime
  null_block: R | None  # the four columns NULL together
  top_partition: R  # the largest day partition's share of the landed rows
  top_partition_source: float  # the largest day partition's, of the source
  partition_tvd: R  # distance between the two spreads over days


# --- MEASURED (the only place these numbers are typed) -----------------------
# Eight baseline sweeps of 2026-12-03 on an Apple M6 / 32 GB, generator 0.8.0
# on branch feat/local-inner-loop at 1e57366 (a clean tree; no engine
# change). They predate the fix of the batch seeds (NEIGHBOUR_* below): the
# seeds were spaced so that no two shared a batch, which is what the fix
# gives any two seeds, and the sweep made after it moved no reading against
# them.
#   loop.py sweep --table <scenario> --source_dataset nyc_taxi \
#       --engine <engine> --num_rows 5000 --seeds 5 --label baseline \
#       --fresh -- --client_type=fake
# 24,000 source rows per scenario, 5,000 landed per run, reference sample
# 10,000; seeds 1, 1000004, 2000007, 3000010, 4000013 (no batch of draws in
# common). Each `R` is the sweep's mean and sample standard deviation of a
# reading in `sweep.json`; the pair counts are means over the five
# scoreboards. For b1_rag the fake client is exact: at the product's defaults
# these tables need no LLM call (`llm_route_unused`).
# `b2_library` sampled with its empirical backend (`b2_backend_fallback`):
# sdgx is not fitted (docs/designs/2026-11-16-b2-library-backend-assessment.md).
MEASURED: dict[tuple[str, str], Cell] = {
    ("b1_rag", "trips"):
        Cell("20261203T164132Z-trips-b1_rag-baseline", 5,
             (18, 18, 0), (38, 38, 0), R(1.0039, 0.0166), R(0.9995, 0.0004),
             R(0.4979, 0.0026), R(0.5003, 0.0078), R(0.1293, 0.0050),
             R(0.0343, 0.0022), 0.0229, R(0.2482, 0.0084)),
    ("b2_library", "trips"):
        Cell("20261203T170158Z-trips-b2_library-baseline", 5, (18, 18, 0),
             (37.8, 38, 0), R(1.0049, 0.0197), R(0.9995, 0.0002),
             R(0.4989, 0.0085), R(0.4950, 0.0062), R(0.1344, 0.0045),
             R(0.0232, 0.0010), 0.0229, R(0.0558, 0.0070)),
    ("b1_rag", "trips_heavy_zone"):
        Cell("20261203T165220Z-trips_heavy_zone-b1_rag-baseline", 5,
             (17, 17, 0), (34.8, 35, 0), R(0.9933, 0.0020), R(0.9997, 0.0003),
             R(0.4983, 0.0072), R(0.5089, 0.0093), R(0.1012, 0.0038),
             R(0.0337, 0.0006), 0.0225, R(0.2453, 0.0047)),
    ("b2_library", "trips_heavy_zone"):
        Cell("20261203T171140Z-trips_heavy_zone-b2_library-baseline", 5,
             (17, 17, 0), (34.4, 35, 0), R(1.0049, 0.0197), R(0.9996, 0.0003),
             R(0.4990, 0.0085), R(0.4952, 0.0065), R(0.1052, 0.0035),
             R(0.0231, 0.0011), 0.0225, R(0.0575, 0.0047)),
    ("b1_rag", "trips_hot_days"):
        Cell("20261203T164649Z-trips_hot_days-b1_rag-baseline", 5,
             (17.8, 18, 0), (40.2, 42, 0), R(0.9924, 0.0035), R(0.9997, 0.0001),
             R(0.4931, 0.0060), R(0.4198, 0.0067), R(0.1328, 0.0040),
             R(0.0326, 0.0023), 0.4262, R(0.7207, 0.0010)),
    ("b2_library", "trips_hot_days"):
        Cell("20261203T170645Z-trips_hot_days-b2_library-baseline", 5,
             (17.8, 18, 0), (39.6, 42, 0), R(1.0058, 0.0141), R(0.9995, 0.0001),
             R(0.4968, 0.0085), R(0.3796, 0.0111), R(0.1378, 0.0046),
             R(0.3085, 0.0086), 0.4262, R(0.3406, 0.0084)),
    ("b1_rag", "trips_regime"):
        Cell("20261203T165708Z-trips_regime-b1_rag-baseline", 5, (37, 37, 0),
             (57.2, 58, 0), R(0.9965, 0.0131), R(0.9998, 0.0002),
             R(0.4984, 0.0024), R(0.4984, 0.0040), None, R(0.0344,
                                                           0.0008), 0.0208,
             R(0.2407, 0.0040)),
    ("b2_library", "trips_regime"):
        Cell("20261203T171635Z-trips_regime-b2_library-baseline",
             5, (36.8, 37, 0), (56.6, 58, 0), R(1.0059, 0.0224),
             R(0.9995, 0.0004), R(0.4988, 0.0084), R(0.4978, 0.0026), None,
             R(0.0217, 0.0009), 0.0208, R(0.0613, 0.0038)),
}
# The source's own exception rate for the ordered pair (`trips`, the rule's
# support in the scoreboard: 99.9 % of the source rows obey it). The other
# two rules hold on every source row.
SOURCE_ORDERED_BROKEN = 0.001
# `trips_tiny` (14 source rows, 5,000 asked): both engines landed 5,000 rows.
# It is not in the figures: on fourteen rows a correlation is noise. The
# design document states this one fact from here.
TINY_SOURCE_ROWS, TINY_LANDED = 14, 5_000
# Two sweeps of the same code on seeds that share no batch (`trips`,
# `b1_rag`: the baseline sweep above against
# 20261203T172130Z-trips-b1_rag-again, `--first_seed 500001`): how many
# readings `loop.py compare` called moved, of how many it judged.
SAME_CODE_MOVED, SAME_CODE_JUDGED = 0, 26
# How many readings one scoreboard of one table holds: what the comparison's
# 5 % is shared over when the margins of `--table` are computed.
READINGS_PER_SCOREBOARD = SAME_CODE_JUDGED
# Neighbouring seeds, before and after the pipeline stopped adding a batch's
# id to an explicit seed (`sdfb_core.seeding.derive_seeded_batch_seed`,
# commit fa66258 of 2026-12-04). `trips`, `b1_rag`, the fake client, 5,000
# rows a launch, seeds 1 and 2:
#   summed  the first sweeps of 2026-12-03, on seeds 1 to 5. They were one
#           run five times and were not kept; the count is what remains.
#   hashed  the runs seeded 1 and 2 of the sweep NEIGHBOUR_SWEEP (seeds 1 to
#           5, a clean tree at 770fc52), counted row for row in their
#           `fixture/trips.synthetic.json`. No two of its five launches
#           share a row.
NEIGHBOUR_ROWS = 5_000
NEIGHBOURS_SHARED_SUMMED = 4_976
NEIGHBOURS_SHARED_HASHED = 0
# That sweep: its mean and spread on the ordered-pair rule, and what
# `loop.py sweep --against baseline` printed for it against the baseline
# sweep of the same cell (other seeds, the commit before the fix).
NEIGHBOUR_SWEEP = "20261203T232106Z-trips-b1_rag-hashed-seeds"
NEIGHBOUR_ORDERED = R(0.4982, 0.0046)
NEIGHBOUR_MOVED, NEIGHBOUR_JUDGED = 0, 26

# --- CONCEPT (no measured number; exact arithmetic, nothing random) ----------
# Why `scripts/local/sweeps.py::compare` holds a comparison to 95 % as a
# whole and not reading by reading. The curves are the chance that at least
# one of m independent readings is called moved between two sweeps of the
# same code:
#   each reading at level a          1 - (1 - a)^m
#   the level shared out, a / m      1 - (1 - a / m)^m   (at most a: Bonferroni)
# CONCEPT_LEVEL is the loop's (`sweeps.LEVEL`); CONCEPT_READINGS spans one
# reading to twice a scoreboard; CONCEPT_SCOREBOARD is about what one
# scoreboard of a single table holds, where the figure is annotated.
CONCEPT_LEVEL = 0.95
CONCEPT_READINGS = range(1, 61)
CONCEPT_SCOREBOARD = 30

ENGINES = ("b1_rag", "b2_library")
SCENARIOS = ("trips", "trips_hot_days", "trips_heavy_zone", "trips_regime")


def _style(ax):
  ax.set_facecolor(SURFACE)
  for side in ("top", "right", "left"):
    ax.spines[side].set_visible(False)
  ax.spines["bottom"].set_color(GRID)
  ax.tick_params(colors=MUTED, labelsize=9.5, length=0)
  ax.grid(axis="x", color=GRID, linewidth=0.8, alpha=0.9)
  ax.set_axisbelow(True)


def _title(ax, text, sub):
  ax.set_title(
      text, color=INK, fontsize=12.5, fontweight="600", loc="left", pad=30)
  ax.text(
      0,
      1.03,
      sub,
      transform=ax.transAxes,
      color=MUTED,
      fontsize=9.5,
      va="bottom")


def _percent(ax, top: float):
  ax.set_xlim(0, top)
  ticks = [t / 10 for t in range(0, int(top * 10) + 1, 2)]
  ax.set_xticks(ticks)
  ax.set_xticklabels([f"{t:.0%}" for t in ticks])


def fig_dependence():
  """Every bar is full: no dependent pair survives."""
  fig, axes = plt.subplots(1, 2, figsize=(12.6, 4.4), sharey=True)
  fig.patch.set_facecolor(SURFACE)
  for ax, engine in zip(axes, ENGINES, strict=True):
    _style(ax)
    _title(
        ax, engine, "pairs that depend on each other in the source: "
        "share lost in what landed")
    for row, scenario in enumerate(SCENARIOS):
      lost, dependent, invented = MEASURED[(engine, scenario)].spearman
      ax.barh(row, lost / dependent, height=0.52, color=ORANGE, zorder=3)
      ax.text(
          lost / dependent + 0.015,
          row,
          f"{lost:g} of {dependent} lost, {invented:g} invented",
          va="center",
          color=INK,
          fontsize=10)
    ax.set_yticks(range(len(SCENARIOS)))
    ax.set_yticklabels(SCENARIOS, color=INK, fontsize=10.5)
    _percent(ax, 1.62)
    ax.set_xticks([0, 0.5, 1.0])
    ax.set_xticklabels(["0%", "50%", "100%"])
    ax.set_xlabel(
        "rank correlation (pair.spearman_delta) · mean of the seeds",
        color=MUTED,
        fontsize=9.5)
  # The panels share the axis: inverting it once puts `trips` on top in both.
  axes[0].invert_yaxis()
  fig.tight_layout(w_pad=2.0)
  fig.savefig(ASSETS / "local-loop-baseline-dependence.png", dpi=170)
  plt.close(fig)


_RULES = (
    ("ordered", "pickup not after drop-off", SOURCE_ORDERED_BROKEN),
    ("month", "file month is the pickup's month", 0.0),
    ("null_block", "four columns NULL together", 0.0),
)


def fig_rules():
  """Bars are the mean over the scenarios; dots are the scenarios."""
  fig, axes = plt.subplots(1, 2, figsize=(12.6, 4.2), sharey=True)
  fig.patch.set_facecolor(SURFACE)
  for ax, engine in zip(axes, ENGINES, strict=True):
    _style(ax)
    _title(ax, engine, "share of landed rows that break a rule the source "
           "obeys")
    for row, (field, _, source) in enumerate(_RULES):
      cells = [
          getattr(MEASURED[(engine, scenario)], field) for scenario in SCENARIOS
      ]
      cells = [cell for cell in cells if cell is not None]
      values = [cell.mean for cell in cells]
      mean = sum(values) / len(values)
      ax.barh(row, mean, height=0.5, color=ORANGE, alpha=0.55, zorder=2)
      # The seeds' spread, one standard deviation each way: where it shows
      # at all it is narrower than the dot.
      ax.errorbar(
          values, [row] * len(values),
          xerr=[cell.sd for cell in cells],
          fmt="none",
          ecolor=INK,
          elinewidth=1.4,
          capsize=3.5,
          zorder=4)
      ax.scatter(
          values, [row] * len(values),
          s=42,
          color=ORANGE,
          edgecolors=SURFACE,
          linewidths=1.4,
          zorder=5)
      ax.plot([source, source], [row - 0.34, row + 0.34],
              color=BLUE,
              linewidth=2.6,
              solid_capstyle="round",
              zorder=5)
      ax.text(
          max(values) + 0.02,
          row,
          f"{mean:.0%}",
          va="center",
          color=INK,
          fontsize=10.5,
          fontweight="600")
    ax.set_yticks(range(len(_RULES)))
    ax.set_yticklabels([label for _, label, _ in _RULES],
                       color=INK,
                       fontsize=10.5)
    _percent(ax, 0.66)
  axes[0].invert_yaxis()
  fig.tight_layout(w_pad=2.0)
  # A note for the figure, not a label of the first panel: placed after the
  # layout, so that the panels are not squeezed to make room for it.
  fig.subplots_adjust(bottom=0.2)
  fig.text(
      axes[0].get_position().x0,
      0.05, "bar: mean of the scenarios   ·   dot: one scenario, mean of five "
      "seeds, with their spread (±1 sd)   ·   blue line: the source's own "
      "share",
      color=MUTED,
      fontsize=9.5,
      va="center")
  fig.savefig(ASSETS / "local-loop-baseline-rules.png", dpi=170)
  plt.close(fig)


def fig_partitions():
  """Left: the hot day's share. Right: the spread over days, all scenarios."""
  fig, (left, right) = plt.subplots(
      1, 2, figsize=(12.6, 4.2), gridspec_kw={"width_ratios": [1, 1.25]})
  fig.patch.set_facecolor(SURFACE)
  _style(left)
  _title(left, "trips_hot_days: the largest day partition",
         "its share of the rows, in the source and in what each engine landed")
  source = MEASURED[("b1_rag", "trips_hot_days")].top_partition_source
  bars = [("source", R(source, 0.0), BLUE)] + [
      (engine, MEASURED[(engine, "trips_hot_days")].top_partition, ORANGE)
      for engine in ENGINES
  ]
  for row, (_, value, color) in enumerate(bars):
    left.barh(row, value.mean, height=0.52, color=color, zorder=3)
    if value.sd:
      left.errorbar([value.mean], [row],
                    xerr=[value.sd],
                    fmt="none",
                    ecolor=INK,
                    elinewidth=1.4,
                    capsize=3.5,
                    zorder=4)
    left.text(
        value.mean + value.sd + 0.008,
        row,
        f"{value.mean:.0%}",
        va="center",
        color=INK,
        fontsize=10.5,
        fontweight="600")
  left.set_yticks(range(len(bars)))
  left.set_yticklabels([label for label, _, _ in bars],
                       color=INK,
                       fontsize=10.5)
  left.invert_yaxis()
  _percent(left, 0.5)

  _style(right)
  _title(
      right, "Spread of the rows over the day partitions",
      "distance from the source's spread; 0 is the same · five seeds, "
      "±1 sd")
  rows, labels = [], []
  for scenario in SCENARIOS:
    for engine in ENGINES:
      rows.append(MEASURED[(engine, scenario)].partition_tvd)
      labels.append(f"{scenario} · {engine}")
  positions = [i + (i // len(ENGINES)) * 0.6 for i in range(len(rows))]
  right.barh(
      positions, [value.mean for value in rows],
      height=0.62,
      color=ORANGE,
      zorder=3)
  right.errorbar([value.mean for value in rows],
                 positions,
                 xerr=[value.sd for value in rows],
                 fmt="none",
                 ecolor=INK,
                 elinewidth=1.4,
                 capsize=3,
                 zorder=4)
  for position, value in zip(positions, rows, strict=True):
    right.text(
        value.mean + value.sd + 0.012,
        position,
        f"{value.mean:.2f}",
        va="center",
        color=INK,
        fontsize=10)
  right.set_yticks(positions)
  right.set_yticklabels(labels, color=INK, fontsize=9.5)
  right.invert_yaxis()
  right.set_xlim(0, 0.86)
  fig.tight_layout(w_pad=2.4)
  fig.savefig(ASSETS / "local-loop-baseline-partitions.png", dpi=170)
  plt.close(fig)


def fig_compare_level():
  """Two curves over the number of readings, annotated at one scoreboard."""
  alpha = 1 - CONCEPT_LEVEL
  readings = list(CONCEPT_READINGS)
  each = [1 - (1 - alpha)**m for m in readings]
  whole = [1 - (1 - alpha / m)**m for m in readings]
  fig, ax = plt.subplots(figsize=(10.4, 4.6))
  fig.patch.set_facecolor(SURFACE)
  _style(ax)
  ax.grid(axis="y", color=GRID, linewidth=0.8, alpha=0.9)
  ax.grid(axis="x", visible=False)
  _title(
      ax, "Two sweeps of the same code: how often is something called moved?",
      "chance that at least one reading clears its margin, by how many "
      "readings are compared")
  ax.plot(readings, each, color=ORANGE, linewidth=2, zorder=3)
  ax.plot(readings, whole, color=BLUE, linewidth=2, zorder=3)
  at = CONCEPT_SCOREBOARD
  for series, color in ((each, ORANGE), (whole, BLUE)):
    ax.scatter([at], [series[at - 1]],
               s=70,
               color=color,
               edgecolors=SURFACE,
               linewidths=2,
               zorder=5)
  ax.axvline(at, color=GRID, linewidth=1.2, zorder=1)
  ax.text(
      at + 1.2,
      each[at - 1] - 0.07,
      f"{CONCEPT_LEVEL:.0%} for each reading\n{each[at - 1]:.0%} at {at} "
      "readings",
      color=INK,
      fontsize=10.5,
      va="top")
  ax.text(
      at + 1.2,
      whole[at - 1] + 0.035,
      f"{CONCEPT_LEVEL:.0%} for the comparison as a whole (what `compare` "
      f"does)\n{whole[at - 1]:.0%} at any number of readings",
      color=INK,
      fontsize=10.5,
      va="bottom")
  ax.text(
      at - 0.8,
      0.985,
      "one scoreboard",
      color=MUTED,
      fontsize=9.5,
      ha="right",
      va="top")
  ax.set_xlim(0, readings[-1] + 1)
  ax.set_ylim(0, 1.0)
  ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0])
  ax.set_yticklabels(["0%", "25%", "50%", "75%", "100%"])
  ax.set_xlabel("readings compared", color=MUTED, fontsize=9.5)
  fig.tight_layout()
  fig.savefig(ASSETS / "local-loop-compare-level.png", dpi=170)
  plt.close(fig)


def _spread(value: R, digits: int, percent: bool = False) -> str:
  """`mean ± sd` in a table cell."""
  if percent:
    return f"{value.mean:.{digits}%} ± {value.sd * 100:.{digits}f}"
  return f"{value.mean:.{digits}f} ± {value.sd:.{digits}f}"


def baseline_table() -> str:
  """The baseline as the table the design document carries."""
  lines = [
      "| scenario | engine | rank-dependent pairs lost | association pairs "
      "lost | `table.corr_max_delta` | `table.detection_auc` | pickup after "
      "drop-off | NULL block broken | largest partition, landed / source |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for scenario in SCENARIOS:
    for engine in ENGINES:
      m = MEASURED[(engine, scenario)]
      block = "n/a" if m.null_block is None else _spread(m.null_block, 1, True)
      lines.append(f"| `{scenario}` | `{engine}` | {m.spearman[0]:g} of "
                   f"{m.spearman[1]} | {m.cramers[0]:g} of {m.cramers[1]} "
                   f"| {_spread(m.corr_max, 3)} | {_spread(m.auc, 4)} "
                   f"| {_spread(m.ordered, 1, True)} | {block} "
                   f"| {_spread(m.top_partition, 1, True)} / "
                   f"{m.top_partition_source:.1%} |")
  lines.append("")
  lines.append(f"`trips_tiny`: {TINY_SOURCE_ROWS} source rows, "
               f"{TINY_LANDED:,} rows landed by each engine.")
  return "\n".join(lines)


_NOISE = (
    ("`table.corr_max_delta`", "corr_max", 3, False),
    ("`table.detection_auc`", "auc", 4, False),
    ("pickup after drop-off", "ordered", 1, True),
    ("file month is not the pickup's", "month", 1, True),
    ("NULL block broken", "null_block", 1, True),
    ("largest partition's share", "top_partition", 1, True),
    ("partition share distance", "partition_tvd", 3, False),
)


def noise_table() -> str:
  """Per reading: the widest seed-to-seed spread of the eight cells, and
    what a change must exceed for `compare` to call it moved, for two
    sweeps of five seeds and for one run against the baseline."""
  seeds = next(iter(MEASURED.values())).seeds
  alpha = (1 - sweeps.LEVEL) / READINGS_PER_SCOREBOARD
  lines = [
      "| reading | widest spread of a cell (1 sd) | two sweeps of "
      f"{seeds} must differ by | one run against the baseline by |",
      "|---|---:|---:|---:|"
  ]
  for label, field, digits, percent in _NOISE:
    cells = [getattr(cell, field) for cell in MEASURED.values()]
    sd = max(cell.sd for cell in cells if cell is not None)
    side = {"n": seeds, "sd": sd, "mean": 0.0}
    alone = {"n": 1, "sd": None, "mean": 0.0}
    margins = [
        sweeps.margin(side, side, alpha),
        sweeps.margin(side, alone, alpha)
    ]
    shown = [sd, *margins]
    text = [
        f"{value * 100:.{digits}f} points" if percent else f"{value:.{digits}f}"
        for value in shown
    ]
    lines.append(f"| {label} | {text[0]} | {text[1]} | {text[2]} |")
  lines.append("")
  lines.append(
      f"The level is {sweeps.LEVEL:.0%} for a comparison of "
      f"{READINGS_PER_SCOREBOARD} readings, one scoreboard of one table. Two "
      "sweeps of the same code on seeds that share no batch: "
      f"{SAME_CODE_MOVED} of {SAME_CODE_JUDGED} readings moved.")
  return "\n".join(lines)


def seeds_table() -> str:
  """Neighbouring seeds before and after the pipeline's fix: the rows two
    launches share, and the sweep on seeds 1 to 5 against the baseline."""
  baseline = MEASURED[("b1_rag", "trips")]
  lines = [
      "| a batch's seed, in a launch with an explicit seed | rows the "
      "launches seeded 1 and 2 landed the same | pickup after drop-off, "
      "seeds 1 to 5 | readings moved against the baseline |",
      "|---|---:|---:|---:|",
      f"| `seed + batch id` (until 2026-12-04) | {NEIGHBOURS_SHARED_SUMMED:,} "
      f"of {NEIGHBOUR_ROWS:,} | not kept | not judged |",
      f"| a hash of the pair (now) | {NEIGHBOURS_SHARED_HASHED:,} of "
      f"{NEIGHBOUR_ROWS:,} | {_spread(NEIGHBOUR_ORDERED, 1, True)} | "
      f"{NEIGHBOUR_MOVED} of {NEIGHBOUR_JUDGED} |",
      "",
      "The baseline of that cell (`trips`, `b1_rag`), on seeds 1,000,003 "
      f"apart: {_spread(baseline.ordered, 1, True)}.",
  ]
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
  de = 100 * math.dist(_srgb_to_oklab(BLUE), _srgb_to_oklab(ORANGE))
  flag = "ok" if de >= CVD_FLOOR else "FAIL"
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}): "
        f"BLUE vs ORANGE dE = {de:5.1f}  {flag}")
  if de < CVD_FLOOR:
    raise SystemExit("palette separation below floor")


def main() -> None:
  if "--table" in sys.argv[1:]:
    print(baseline_table())
    print()
    print(noise_table())
    print()
    print(seeds_table())
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  fig_dependence()
  fig_rules()
  fig_partitions()
  fig_compare_level()
  for name in ("baseline-dependence", "baseline-rules", "baseline-partitions",
               "compare-level"):
    print(f"wrote {ASSETS / f'local-loop-{name}.png'}")


if __name__ == "__main__":
  main()
