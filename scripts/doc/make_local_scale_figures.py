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
"""Regenerate the local-loop scale figures (design 2026-12-03).

    uv run --no-sync python3 scripts/doc/make_local_scale_figures.py
    uv run --no-sync python3 scripts/doc/make_local_scale_figures.py --table

Writes, under docs/designs/assets/, one figure per claim:

  local-scale-ladder-seconds.png
      A million generated rows go through the whole loop on the emulators in
      minutes, and no one stage is most of it.
  local-scale-ladder-memory.png
      At a million rows the BigQuery emulator stays well inside the VM; the
      largest holder of memory is the pipeline's own process.

`--table` prints the same numbers as the markdown tables the design document
carries, so those are generated too, not typed.

Every number is in `MEASURED`, read off the scoreboards of the runs named
there (`scripts/local/loop.py`, `runs/local_loop/<RUN>/scoreboard.json`,
local and gitignored). A later run is a one-place edit: replace its entry and
run this script again.

Palette: the design-doc asset set's four hues in their fixed order (BLUE a
store, ORANGE Beam code, AQUA CPU tooling, PURPLE), validated with the
dataviz skill's `validate_palette.js`; the OKLab separation check runs on
every regeneration.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless backend.
# pylint: disable=wrong-import-position

from __future__ import annotations

import itertools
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
MIB_PER_GIB = 1024
# Inches kept under an axis for its tick labels, its label and the legend.
LEGEND_BAND_IN = 1.05
# A bar this long, in seconds, still gets a tick per minute.
MINUTE_TICKS_UP_TO = 900


class Rung(NamedTuple):
  """One loop run of the ladder, as its scoreboard records it."""
  label: str  # what the figure calls it
  run: str
  engine: str
  tables: int  # generated and evaluated
  loaded_rows: int  # source rows seeded into the emulator, all tables
  source_rows: int  # of the tables evaluated
  landed_rows: int  # generated, all tables
  evaluated: tuple[int, int] | None  # rows per side the evaluator saw
  # Seconds per step: reset, seed, launch, export, evaluate.
  seconds: tuple[float, float, float, float, float]
  emulator_peak_mib: int  # the BigQuery emulator's container
  launch_peak_mib: int  # the pipeline's process
  evaluate_peak_mib: int  # the evaluator's process


class Launch(NamedTuple):
  """One launch timed on its own, with an option of the local runner."""
  option: str
  engine: str
  seconds: float  # wall clock of `run_local.py`
  peak_mib: int  # the process's maximum resident set size
  finished: bool


# --- MEASURED (the only place these numbers are typed) -----------------------
# The ladder of 2026-12-03 on an Apple M6 / 32 GB, generator 0.8.0 on branch
# feat/local-inner-loop at 39926ab (a clean tree), one `loop.py run --fresh`
# per rung, seed 7:
#   loop.py run --table trips --source_dataset nyc_taxi --engine <engine> \
#       --source_rows <N> --num_rows <M> --fresh -- --client_type=fake --seed=7
#   loop.py run --table order_items --source_dataset thelook_ecommerce \
#       --relationships config/relationships/gcp_public_fk_example.yaml \
#       --users <N> --num_rows <N> --fresh -- --client_type=fake --seed=7
# `--source_rows 1200000` is every trip in the public files (1,114,244);
# `--users 0` is every row of the six public tables (926,398), of which the
# launch generates and the loop evaluates three. The rung marked real model
# is the 1.1M one again without `--client_type=fake`, with
# `--freetext_expansion=off` so that the model is asked.
# Seconds and `process_peak_mib` are the scoreboard's; the emulator's peak is
# its `emulator_peak_mib`, sampled from `docker stats` every two seconds
# from the reset on.
MEASURED: tuple[Rung, ...] = (
    Rung("24k → 5k", "20261203T154903Z-trips-b1_rag-ladder-24000-5000",
         "b1_rag", 1, 24_000, 24_000, 5_000, None, (5.9, 2.6, 12.3, 2.2, 28.1),
         949, 586, 1_266),
    Rung("100k → 100k", "20261203T154958Z-trips-b1_rag-ladder-100000-100000",
         "b1_rag", 1, 100_000, 100_000, 100_000, None,
         (5.6, 6.9, 23.8, 14.7, 94.3), 1_885, 994, 3_195),
    Rung("250k → 250k", "20261203T155229Z-trips-b1_rag-ladder-250000-250000",
         "b1_rag", 1, 250_000, 250_000, 250_000, (100_000, 100_000),
         (5.7, 15.4, 42.6, 31.8, 95.7), 1_869, 1_774, 3_275),
    Rung("1.1M → 1M", "20261203T155548Z-trips-b1_rag-ladder-1200000-1000000",
         "b1_rag", 1, 1_114_244, 1_114_244, 1_000_000, (100_000, 100_000),
         (6.1, 65.6, 153.0, 89.0, 96.8), 1_791, 4_620, 3_239),
    Rung("1.1M → 1M · b2_library",
         "20261203T160247Z-trips-b2_library-ladder-1200000-1000000",
         "b2_library", 1, 1_114_244, 1_114_244, 1_000_000, (100_000, 100_000),
         (6.2, 65.3, 162.3, 90.4, 97.8), 1_590, 4_361, 3_012),
    Rung("1.1M → 1M · real model",
         "20261203T172625Z-trips-b1_rag-ladder-real-1200000-1000000", "b1_rag",
         1, 1_114_244, 1_114_244, 1_000_000, (100_000, 100_000),
         (6.6, 64.3, 295.5, 90.2, 94.0), 1_723, 4_162, 3_250),
    Rung("relational · 20k users",
         "20261203T160957Z-order_items-b1_rag-ladder-rel-20000-20000", "b1_rag",
         3, 138_874, 81_616, 81_676, None, (6.3, 9.8, 45.0, 12.3, 87.0), 2_022,
         1_722, 2_718),
    Rung("relational · every user",
         "20261203T161244Z-order_items-b1_rag-ladder-rel-0-100000", "b1_rag", 3,
         926_398, 406_810, 406_406, None, (6.1, 36.5, 93.1, 42.3, 229.3), 3_393,
         2_347, 5_578),
)
# The real-model rung above (`--freetext_expansion=off`, no `--client_type`:
# the launch starts vllm-metal itself and the two zone-code columns get a
# pool from the model): seconds until the server answered, seconds to build
# each pool and its size, and the Mac's memory while the launch ran, sampled
# every ten seconds (`memory_pressure`, `sysctl vm.swapusage`): the lowest
# free share, and swap in use before the run and at its highest, in MiB.
REAL_SERVER_READY_S = 15.8
REAL_POOLS = ((94.3, 246), (129.9, 260))
REAL_LOWEST_FREE, REAL_SWAP_BEFORE_MIB, REAL_SWAP_PEAK_MIB = 0.17, 3_847, 10_444
# Both relational rungs: the largest `table.pk_duplicate_rate` over the three
# tables and the largest `relationship.orphan_rate` over the three edges.
RELATIONAL_PK_DUPLICATES, RELATIONAL_ORPHANS = 0.0, 0.0
# The export stage above reads a source it has read before from the loop's
# own cache (`runs/local_loop/_sources/`, one read per table content). The
# first export of the 1,114,244-row source, read from the emulator, in
# seconds (run 20261203T150756Z-trips-b1_rag-scale-1m-1m, same branch, at
# ba2569a plus the load split):
FIRST_EXPORT_SECONDS_1M = 132.9
# Launch-only timings of the local runner's options, the same day and code:
# a 250,000-row `trips` source, 250,000 rows generated, fake client, seed 7,
# `run_local.py` under `/usr/bin/time -l`. The eight launches ran in this
# order on one emulator with no reset between them, so a later launch is
# slower by what the emulator had piled up; the repeated default measures
# that drift. The two that did not finish stopped inside Beam's in-process
# runner with `NotImplementedError: Invalid PaneInfoEncoding`.
THREADS = "--direct_num_workers=4 --direct_running_mode=multi_threading"
RUNNER_OPTIONS: tuple[Launch, ...] = (
    Launch("default", "b1_rag", 43.1, 1_770, True),
    Launch(THREADS, "b1_rag", 98.0, 11_026, False),
    Launch("--uniqueness_mode=streaming", "b1_rag", 49.7, 833, True),
    Launch("default, again", "b1_rag", 53.9, 1_704, True),
    Launch("default", "b2_library", 56.1, 1_664, True),
    Launch(THREADS, "b2_library", 77.0, 10_467, False),
    Launch("--uniqueness_mode=streaming", "b2_library", 54.8, 784, True),
    Launch("default, again", "b2_library", 60.6, 1_650, True),
)
# The Colima VM the ladder ran in (`stack.sh vm`), and the Go heap limit the
# stack gave the BigQuery emulator inside it (60 %).
VM_MIB, EMULATOR_LIMIT_MIB = 7_923, 4_753

STEPS = ("reset and seed", "launch", "export", "evaluate")
STEP_COLORS = (BLUE, ORANGE, AQUA, PURPLE)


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


def _legend_below(fig, ax, handles, labels):
  """The legend under the axis, clear of its tick labels and its title."""
  inches = fig.get_size_inches()[1]
  fig.subplots_adjust(bottom=LEGEND_BAND_IN / inches)
  fig.legend(
      handles,
      labels,
      loc="lower left",
      bbox_to_anchor=(ax.get_position().x0, 0.14 / inches),
      frameon=False,
      fontsize=9.5,
      labelcolor=INK,
      ncol=len(labels),
      borderaxespad=0,
      handletextpad=0.6,
      columnspacing=2.0)


def _steps(rung: Rung) -> tuple[float, float, float, float]:
  """The four stages drawn: the reset is folded into the seeding."""
  reset, seed, launch, export, evaluate = rung.seconds
  return reset + seed, launch, export, evaluate


def _clock(seconds: float) -> str:
  minutes, rest = divmod(round(seconds), 60)
  return f"{minutes} min {rest:02d} s" if minutes else f"{rest} s"


def fig_seconds():
  """One stacked bar per rung; the total is written at its end."""
  fig, ax = plt.subplots(figsize=(12.6, 0.62 * len(MEASURED) + 2.1))
  fig.patch.set_facecolor(SURFACE)
  _style(ax)
  _title(
      ax, "The loop, end to end, by rung",
      "seconds per stage on the emulators: source rows → generated rows · "
      "fake client unless the rung says otherwise")
  longest = max(sum(_steps(rung)) for rung in MEASURED)
  for row, rung in enumerate(MEASURED):
    left = 0.0
    for value, color in zip(_steps(rung), STEP_COLORS, strict=True):
      ax.barh(
          row,
          value,
          left=left,
          height=0.56,
          color=color,
          edgecolor=SURFACE,
          linewidth=2,
          zorder=3)
      left += value
    ax.text(
        left + longest * 0.012,
        row,
        _clock(left),
        va="center",
        color=INK,
        fontsize=10.5,
        fontweight="600")
  ax.set_yticks(range(len(MEASURED)))
  ax.set_yticklabels([rung.label for rung in MEASURED], color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, longest * 1.16)
  ticks = range(0,
                int(longest) + 1, 60 if longest <= MINUTE_TICKS_UP_TO else 300)
  ax.set_xticks(list(ticks))
  ax.set_xticklabels([f"{t // 60} min" for t in ticks])
  handles = [plt.Rectangle((0, 0), 1, 1, color=color) for color in STEP_COLORS]
  fig.tight_layout()
  _legend_below(fig, ax, handles, STEPS)
  fig.savefig(ASSETS / "local-scale-ladder-seconds.png", dpi=170)
  plt.close(fig)


_HOLDERS = (
    ("BigQuery emulator (in the VM)", "emulator_peak_mib", BLUE),
    ("pipeline process", "launch_peak_mib", ORANGE),
    ("evaluator process", "evaluate_peak_mib", AQUA),
)


def fig_memory():
  """Three dots per rung on one axis, and the VM's size as a line."""
  fig, ax = plt.subplots(figsize=(12.6, 0.62 * len(MEASURED) + 2.3))
  fig.patch.set_facecolor(SURFACE)
  _style(ax)
  _title(
      ax, "Peak memory, by rung",
      "GiB · the emulator's ceiling is the VM; the two processes run on the "
      "Mac itself")
  for row, rung in enumerate(MEASURED):
    values = [getattr(rung, field) / MIB_PER_GIB for _, field, _ in _HOLDERS]
    ax.plot([min(values), max(values)], [row, row],
            color=GRID,
            linewidth=2,
            zorder=2)
    for value, (_, _, color) in zip(values, _HOLDERS, strict=True):
      ax.scatter([value], [row],
                 s=92,
                 color=color,
                 edgecolors=SURFACE,
                 linewidths=2,
                 zorder=4)
    ax.text(
        max(values) + 0.14,
        row,
        " · ".join(f"{value:.1f}" for value in values),
        va="center",
        color=INK,
        fontsize=10)
  vm = VM_MIB / MIB_PER_GIB
  ax.axvline(vm, color=MUTED, linewidth=1.4, linestyle=(0, (4, 3)), zorder=1)
  ax.text(
      vm - 0.08,
      -0.62,
      f"the VM: {vm:.1f} GiB",
      color=MUTED,
      fontsize=9.5,
      ha="right",
      va="center")
  ax.set_yticks(range(len(MEASURED)))
  ax.set_yticklabels([rung.label for rung in MEASURED], color=INK, fontsize=10)
  ax.set_ylim(len(MEASURED) - 0.4, -1.0)
  top = max([vm] + [
      getattr(rung, field) / MIB_PER_GIB
      for rung in MEASURED
      for _, field, _ in _HOLDERS
  ])
  ax.set_xlim(0, top + 1.9)
  ax.set_xlabel(
      "values at the row's end: emulator · pipeline · evaluator",
      color=MUTED,
      fontsize=9.5)
  handles = [
      plt.Line2D([], [],
                 marker="o",
                 linestyle="",
                 markersize=9,
                 color=color,
                 markeredgecolor=SURFACE) for _, _, color in _HOLDERS
  ]
  fig.tight_layout()
  _legend_below(fig, ax, handles, [name for name, _, _ in _HOLDERS])
  fig.savefig(ASSETS / "local-scale-ladder-memory.png", dpi=170)
  plt.close(fig)


def markdown_table() -> str:
  """The ladder as the tables the design document carries."""
  lines = [
      "| rung | engine | source rows in the emulator | generated "
      "| evaluated per side | seed | launch | export | evaluate "
      "| end to end |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for rung in MEASURED:
    reset, seed, launch, export, evaluate = rung.seconds
    seen = "whole" if rung.evaluated is None else " / ".join(
        f"{n:,}" for n in rung.evaluated)
    lines.append(f"| {rung.label} | `{rung.engine}` | {rung.loaded_rows:,} | "
                 f"{rung.landed_rows:,} | {seen} | {reset + seed:.0f} s | "
                 f"{launch:.0f} s | {export:.0f} s | {evaluate:.0f} s | "
                 f"{_clock(sum(rung.seconds))} |")
  lines += [
      "", "| rung | BigQuery emulator | share of the VM | pipeline process "
      "| evaluator process | rows generated per second |",
      "|---|---:|---:|---:|---:|---:|"
  ]
  for rung in MEASURED:
    lines.append(
        f"| {rung.label} | {rung.emulator_peak_mib / MIB_PER_GIB:.1f} GiB | "
        f"{rung.emulator_peak_mib / VM_MIB:.0%} | "
        f"{rung.launch_peak_mib / MIB_PER_GIB:.1f} GiB | "
        f"{rung.evaluate_peak_mib / MIB_PER_GIB:.1f} GiB | "
        f"{rung.landed_rows / rung.seconds[2]:,.0f} |")
  pools = " and ".join(
      f"{seconds:.0f} s ({size} values)" for seconds, size in REAL_POOLS)
  lines += [
      "", "With the real model: the server answered after "
      f"{REAL_SERVER_READY_S:.0f} s and the two pools took {pools}. While "
      "the launch ran, the Mac's free memory fell to "
      f"{REAL_LOWEST_FREE:.0%} and its swap in use rose from "
      f"{REAL_SWAP_BEFORE_MIB / MIB_PER_GIB:.1f} to "
      f"{REAL_SWAP_PEAK_MIB / MIB_PER_GIB:.1f} GiB."
  ]
  lines += [
      "", "| launch option | engine | launch | pipeline process | ended |",
      "|---|---|---:|---:|---|"
  ]
  for launch in RUNNER_OPTIONS:
    option = launch.option if launch.option.startswith(
        "default") else f"`{launch.option}`"
    ended = "landed" if launch.finished else "**failed**"
    lines.append(f"| {option} | `{launch.engine}` | {launch.seconds:.0f} s | "
                 f"{launch.peak_mib / MIB_PER_GIB:.1f} GiB | {ended} |")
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
  """The pairs that touch: neighbours in the stacked bar and its legend, and
    every pair of the three hues of the memory figure, where any two dots
    can sit side by side."""
  holders = [color for _, _, color in _HOLDERS]
  touching = set(itertools.pairwise(STEP_COLORS))
  touching |= set(itertools.combinations(holders, 2))
  de, first, second = min(
      (100 * math.dist(_srgb_to_oklab(first), _srgb_to_oklab(second)), first,
       second) for first, second in touching)
  flag = "ok" if de >= CVD_FLOOR else "FAIL"
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}): worst "
        f"touching pair {first} vs {second} dE = {de:5.1f}  {flag}")
  if de < CVD_FLOOR:
    raise SystemExit("palette separation below floor")


def main() -> None:
  if "--table" in sys.argv[1:]:
    print(markdown_table())
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  fig_seconds()
  fig_memory()
  for name in ("seconds", "memory"):
    print(f"wrote {ASSETS / f'local-scale-ladder-{name}.png'}")


if __name__ == "__main__":
  main()
