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
      ties together.
  local-loop-baseline-rules.png
      About half of the landed trips end before they start, whichever engine
      and whichever scenario.
  local-loop-baseline-partitions.png
      Where one day holds four source rows in ten, b1_rag lands three in a
      hundred there; b2_library lands three in ten.

  local-loop-compare-level.png   (concept: no measured number)
      Asked of thirty readings at 95 % each, unchanged code is usually
      accused of a change; asked of the comparison as a whole, one time in
      twenty.

`--table` prints the same numbers as the markdown table the design document
carries, so that table is generated too, not typed.

Every number is in `MEASURED`, read off the scoreboards of the baseline runs
named there (`scripts/local/loop.py`, `runs/local_loop/<RUN>/scoreboard.json`,
local and gitignored). A later run is a one-place edit: replace its entry and
run this script again.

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

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "designs" / "assets"

BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045


class Run(NamedTuple):
  """One baseline run's scoreboard, as read."""
  run: str
  # `pair.spearman_delta`: (lost, dependent in the source, invented).
  spearman: tuple[int, int, int]
  # `pair.cramers_v_delta`, the same three counts.
  cramers: tuple[int, int, int]
  corr_max: float  # table.corr_max_delta
  auc: float  # table.detection_auc
  # Share of landed rows that break a rule the source obeys; None when the
  # scenario's source has no such rule.
  ordered: float  # pickup_datetime <= dropoff_datetime
  month: float  # data_file_month is the month of pickup_datetime
  null_block: float | None  # the four columns NULL together
  # Largest day partition's share of the rows: (landed, source).
  top_partition: tuple[float, float]
  partition_tvd: float  # distance between the two spreads over days


# --- MEASURED (the only place these numbers are typed) -----------------------
# Twelve baseline runs of 2026-12-03 on an Apple M6 / 32 GB, generator 0.8.0
# at master 39da165 plus the local-loop branch (no engine change):
#   loop.py run --table <scenario> --source_dataset nyc_taxi --num_rows 5000 \
#       --label baseline --fresh -- --client_type=fake
# 24,000 source rows per scenario, 5,000 landed, reference sample 10,000.
# For b1_rag the fake client is exact: at the product's defaults these tables
# need no LLM call (`llm_route_unused`). One run per cell, the launch's own
# seed.
# `b2_library` sampled with its empirical backend (`b2_backend_fallback`):
# sdgx is not fitted (docs/designs/2026-11-16-b2-library-backend-assessment.md).
MEASURED: dict[tuple[str, str], Run] = {
    ("b1_rag", "trips"):
        Run("20261203T003122Z-trips-b1_rag-baseline", (18, 18, 0), (38, 38, 0),
            0.9986, 0.9993, 0.5066, 0.4986, 0.1238, (0.0342, 0.0229), 0.2480),
    ("b1_rag", "trips_hot_days"):
        Run("20261203T003214Z-trips_hot_days-b1_rag-baseline", (18, 18, 0),
            (41, 42, 0), 0.9866, 0.9996, 0.5080, 0.4280, 0.1262,
            (0.0312, 0.4262), 0.7223),
    ("b1_rag", "trips_heavy_zone"):
        Run("20261203T003311Z-trips_heavy_zone-b1_rag-baseline", (17, 17, 0),
            (34, 35, 0), 0.9769, 0.9998, 0.4986, 0.5056, 0.0968,
            (0.0336, 0.0225), 0.2409),
    ("b1_rag", "trips_regime"):
        Run("20261203T003409Z-trips_regime-b1_rag-baseline", (37, 37, 0),
            (57, 58, 0), 1.0038, 0.9997, 0.4952, 0.4972, None, (0.0342, 0.0208),
            0.2360),
    ("b2_library", "trips"):
        Run("20261203T003559Z-trips-b2_library-baseline", (18, 18, 0),
            (38, 38, 0), 1.0113, 0.9991, 0.4970, 0.4964, 0.1394,
            (0.0232, 0.0229), 0.0624),
    ("b2_library", "trips_hot_days"):
        Run("20261203T003651Z-trips_hot_days-b2_library-baseline", (18, 18, 0),
            (41, 42, 0), 0.9987, 0.9996, 0.5008, 0.3822, 0.1382,
            (0.3080, 0.4262), 0.3522),
    ("b2_library", "trips_heavy_zone"):
        Run("20261203T003744Z-trips_heavy_zone-b2_library-baseline",
            (17, 17, 0), (35, 35, 0), 0.9961, 0.9994, 0.4934, 0.4884, 0.1032,
            (0.0226, 0.0225), 0.0631),
    ("b2_library", "trips_regime"):
        Run("20261203T003838Z-trips_regime-b2_library-baseline", (37, 37, 0),
            (57, 58, 0), 0.9929, 0.9999, 0.4916, 0.5000, None, (0.0210, 0.0208),
            0.0518),
}
# The source's own exception rate for the ordered pair (`trips`, the rule's
# support in the scoreboard: 99.9 % of the source rows obey it). The other
# two rules hold on every source row.
SOURCE_ORDERED_BROKEN = 0.001
# `trips_tiny` (14 source rows, 5,000 asked): both engines landed 5,000 rows.
# It is not in the figures: on fourteen rows a correlation is noise. The
# design document states this one fact from here.
TINY_SOURCE_ROWS, TINY_LANDED = 14, 5_000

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
          f"{lost} of {dependent} lost, {invented} invented",
          va="center",
          color=INK,
          fontsize=10)
    ax.set_yticks(range(len(SCENARIOS)))
    ax.set_yticklabels(SCENARIOS, color=INK, fontsize=10.5)
    _percent(ax, 1.62)
    ax.set_xticks([0, 0.5, 1.0])
    ax.set_xticklabels(["0%", "50%", "100%"])
    ax.set_xlabel(
        "rank correlation (pair.spearman_delta)", color=MUTED, fontsize=9.5)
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
      values = [
          getattr(MEASURED[(engine, scenario)], field) for scenario in SCENARIOS
      ]
      values = [v for v in values if v is not None]
      mean = sum(values) / len(values)
      ax.barh(row, mean, height=0.5, color=ORANGE, alpha=0.55, zorder=2)
      ax.scatter(
          values, [row] * len(values),
          s=42,
          color=ORANGE,
          edgecolors=SURFACE,
          linewidths=1.4,
          zorder=4)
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
  axes[0].text(
      0,
      -0.2,
      "bar: mean of the scenarios   ·   dot: one scenario   ·   blue line: "
      "the source's own share",
      transform=axes[0].transAxes,
      color=MUTED,
      fontsize=9.5,
      va="top")
  fig.tight_layout(w_pad=2.0)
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
  source = MEASURED[("b1_rag", "trips_hot_days")].top_partition[1]
  bars = [("source", source, BLUE)] + [
      (engine, MEASURED[(engine, "trips_hot_days")].top_partition[0], ORANGE)
      for engine in ENGINES
  ]
  for row, (_, value, color) in enumerate(bars):
    left.barh(row, value, height=0.52, color=color, zorder=3)
    left.text(
        value + 0.008,
        row,
        f"{value:.0%}",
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
  _title(right, "Spread of the rows over the day partitions",
         "distance from the source's spread; 0 is the same spread")
  rows, labels = [], []
  for scenario in SCENARIOS:
    for engine in ENGINES:
      rows.append(MEASURED[(engine, scenario)].partition_tvd)
      labels.append(f"{scenario} · {engine}")
  positions = [i + (i // len(ENGINES)) * 0.6 for i in range(len(rows))]
  right.barh(positions, rows, height=0.62, color=ORANGE, zorder=3)
  for position, value in zip(positions, rows, strict=True):
    right.text(
        value + 0.012,
        position,
        f"{value:.2f}",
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


def markdown_table() -> str:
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
      block = "n/a" if m.null_block is None else f"{m.null_block:.1%}"
      lines.append(
          f"| `{scenario}` | `{engine}` | {m.spearman[0]} of {m.spearman[1]} "
          f"| {m.cramers[0]} of {m.cramers[1]} | {m.corr_max:.3f} "
          f"| {m.auc:.4f} | {m.ordered:.1%} | {block} "
          f"| {m.top_partition[0]:.1%} / {m.top_partition[1]:.1%} |")
  lines.append("")
  lines.append(f"`trips_tiny`: {TINY_SOURCE_ROWS} source rows, "
               f"{TINY_LANDED:,} rows landed by each engine.")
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
    print(markdown_table())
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
