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
"""Regenerate the B.2 backend figures (designs 2026-11-16 and 2026-12-03).

    uv run --no-sync python3 scripts/doc/make_b2_library_figures.py
    uv run --no-sync python3 scripts/doc/make_b2_library_figures.py --table

Two MEASURED figures for docs/designs/2026-12-03-b2-sdgx-backend.md, from
the `SDGX` block below (the only place those numbers are typed; the runs
before any change are `make_local_loop_figures.MEASURED`, read from there):

  b2-sdgx-backends.png — an sdgx model brings back most of the rank
      dependence b2_library loses on every scenario; the copula is fitted in
      a second or two, the GAN in over a minute.
  b2-sdgx-moves.png — what the backend changes and what it cannot: columns
      NULL together stay together, an order between two columns is still
      broken, and a classifier still tells the sides apart.

`--table` prints the markdown table of that design document instead.

One CONCEPT figure for docs/designs/2026-11-16-b2-library-backend-assessment.md,
docs/designs/assets/b2-library-dependence.png. Claim (CONCEPT —
seeded, deterministic, no measured numbers; the measured compatibility
table is printed by `scripts/doc/probe_sdgx_compat.py`):

  Sampling each column on its own keeps every marginal and loses the
  dependence between columns; a Gaussian copula keeps both.

  left   — a source whose two skewed columns move together.
  middle — each column drawn through its own inverse CDF from independent
           uniforms, which is what `EmpiricalBackend.sample_columns`
           (`sdfb_core/engines/b2_library/backends.py`) does today.
  right  — the same two inverse CDFs fed by CORRELATED uniforms from a
           Gaussian copula fitted on the source's normal scores: the
           assessment's option B, not implemented.

Each panel prints its rank correlation and its largest marginal
Kolmogorov-Smirnov distance to the source, both computed here from the
seeded draw.

Palette matches the design-doc asset set: BLUE = truth / target,
ORANGE = defect, AQUA = healthy; PURPLE is the second model of the measured
figures. OKLab separation check runs on every regeneration.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless
# backend, and the sibling figure script after sys.path knows its directory.
# pylint: disable=wrong-import-position

from __future__ import annotations

import math
import sys
from pathlib import Path
from statistics import NormalDist

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_local_loop_figures as loop

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "designs" / "assets"

BLUE, ORANGE, AQUA, PURPLE = "#2a78d6", "#eb6834", "#1baf7a", "#9a2f8f"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045

# --- CONCEPT (seeded; parameters chosen to show the mechanism, not a run).
CONCEPT_SEED = 7
# Enough points to read a cloud's shape, few enough to see single points.
POINTS = 1_200
# Latent correlation of the source: strong enough that losing it is
# visible at a glance, short of a line.
SOURCE_RHO = 0.8
# Two differently skewed marginals (a lognormal and an exponential), so
# the figure shows the copula keeps marginals that are not normal.
A_LOG_MEAN, A_LOG_SIGMA = 3.0, 0.5
B_SCALE = 20.0
# Axes stop at this quantile of the source so a few tail points do not
# flatten the cloud.
AXIS_QUANTILE = 0.995

_NORMAL = NormalDist()
_cdf = np.vectorize(_NORMAL.cdf)
_inv_cdf = np.vectorize(_NORMAL.inv_cdf)


def _correlated_normals(rng, rho: float, n: int) -> np.ndarray:
  z1 = rng.standard_normal(n)
  z2 = rho * z1 + math.sqrt(1 - rho * rho) * rng.standard_normal(n)
  return np.column_stack([z1, z2])


def source_sample(rng) -> np.ndarray:
  z = _correlated_normals(rng, SOURCE_RHO, POINTS)
  a = np.exp(A_LOG_MEAN + A_LOG_SIGMA * z[:, 0])
  b = -B_SCALE * np.log(1 - _cdf(z[:, 1]))
  return np.column_stack([a, b])


def _through_marginals(source: np.ndarray, uniforms: np.ndarray) -> np.ndarray:
  """Each uniform column through its source column's empirical inverse CDF."""
  return np.column_stack(
      [np.quantile(source[:, j], uniforms[:, j]) for j in range(2)])


def independent_sample(rng, source: np.ndarray) -> np.ndarray:
  return _through_marginals(source, rng.random((POINTS, 2)))


def copula_sample(rng, source: np.ndarray) -> np.ndarray:
  """Fit a Gaussian copula on the source's normal scores, then sample."""
  ranks = source.argsort(axis=0).argsort(axis=0) + 1
  scores = _inv_cdf(ranks / (POINTS + 1))
  rho = float(np.corrcoef(scores, rowvar=False)[0, 1])
  return _through_marginals(source, _cdf(_correlated_normals(rng, rho, POINTS)))


def rank_correlation(sample: np.ndarray) -> float:
  ranks = sample.argsort(axis=0).argsort(axis=0)
  return float(np.corrcoef(ranks, rowvar=False)[0, 1])


def _ks(left: np.ndarray, right: np.ndarray) -> float:
  grid = np.sort(np.concatenate([left, right]))
  cdf_left = np.searchsorted(np.sort(left), grid, side="right") / len(left)
  cdf_right = np.searchsorted(np.sort(right), grid, side="right") / len(right)
  return float(np.abs(cdf_left - cdf_right).max())


def marginal_distance(sample: np.ndarray, source: np.ndarray) -> float:
  return max(_ks(sample[:, j], source[:, j]) for j in range(2))


def _style(ax):
  ax.set_facecolor(SURFACE)
  for side in ("top", "right"):
    ax.spines[side].set_visible(False)
  for side in ("left", "bottom"):
    ax.spines[side].set_color(GRID)
  ax.tick_params(colors=MUTED, labelsize=9, length=0)
  ax.grid(color=GRID, linewidth=0.8, alpha=0.9)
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
      fontsize=9,
      va="bottom")


def fig_dependence():
  rng = np.random.default_rng(CONCEPT_SEED)
  source = source_sample(rng)
  panels = (
      ("Source", "two skewed columns that move together", BLUE, source, None),
      ("Each column on its own", "EmpiricalBackend today: dependence lost",
       ORANGE, independent_sample(rng, source), source),
      ("Gaussian copula", "option B, not implemented: dependence kept", AQUA,
       copula_sample(rng, source), source),
  )
  limits = np.quantile(source, AXIS_QUANTILE, axis=0)
  fig, axes = plt.subplots(1, 3, figsize=(13.6, 4.7), sharex=True, sharey=True)
  fig.patch.set_facecolor(SURFACE)
  for ax, (title, sub, color, sample, reference) in zip(
      axes, panels, strict=True):
    _style(ax)
    _title(ax, title, sub)
    ax.scatter(
        sample[:, 0],
        sample[:, 1],
        s=9,
        color=color,
        alpha=0.5,
        linewidths=0,
        zorder=3)
    lines = [f"rank correlation {rank_correlation(sample):.2f}"]
    if reference is not None:
      lines.append("marginals: KS distance to source "
                   f"{marginal_distance(sample, reference):.2f}")
    # Under the axis, not on the plot: a box inside would hide points.
    ax.text(
        0,
        -0.17,
        "\n".join(lines),
        transform=ax.transAxes,
        ha="left",
        va="top",
        color=INK,
        fontsize=10,
        linespacing=1.5)
    ax.set_xlim(0, limits[0])
    ax.set_ylim(0, limits[1])
    ax.set_xlabel("column A", color=MUTED, fontsize=9.5)
  axes[0].set_ylabel("column B", color=MUTED, fontsize=9.5)
  fig.tight_layout(w_pad=2.2)
  fig.savefig(ASSETS / "b2-library-dependence.png", dpi=170)
  plt.close(fig)


# --- MEASURED: the sdgx backends (design 2026-12-03, ADR 0049) --------------
# b2_library on the four skew scenarios of the local loop, 2026-12-03, Apple
# M6 / 32 GB, sdgx 0.2.4 / torch 2.11.0 on the CPU, at this branch's head:
#   loop.py run --table <scenario> --source_dataset nyc_taxi --engine b2_library \
#       --num_rows 5000 --label <backend> --fresh --config <file> \
#       -- --client_type=fake --seed=7
# with config/generator.local.sdgx.example.yaml (sdgx_copula) and the same
# file with `b2_backend: sdgx_ctgan`. The `empirical` runs are the baseline's
# (`make_local_loop_figures.MEASURED`, engine b2_library): no engine change
# separates them, the default backend samples the same rows.
# In every run below `row.null_pattern_tvd` passes and so do the copying
# tests the loop prints; `table.pmse_ratio` fails in every one, as it does
# under `empirical`.
SDGX: dict[tuple[str, str], loop.Cell] = {
    ("sdgx_copula", "trips"):
        loop.Cell("20261203T024950Z-trips-b2_library-sdgx_copula", 1,
                  (3, 18, 0), (27, 38, 0), loop.R(0.697, 0.0),
                  loop.R(0.9992, 0.0), loop.R(0.416, 0.0), loop.R(0.207, 0.0),
                  loop.R(0.0, 0.0), loop.R(0.0246, 0.0), 0.0229,
                  loop.R(0.0646, 0.0)),
    ("sdgx_copula", "trips_hot_days"):
        loop.Cell("20261203T025051Z-trips_hot_days-b2_library-sdgx_copula", 1,
                  (2, 18, 0), (28, 42, 0), loop.R(0.4553, 0.0),
                  loop.R(0.9995, 0.0), loop.R(0.3858, 0.0), loop.R(0.186, 0.0),
                  loop.R(0.0, 0.0), loop.R(0.3014, 0.0), 0.4262,
                  loop.R(0.3571, 0.0)),
    ("sdgx_copula", "trips_heavy_zone"):
        loop.Cell("20261203T025148Z-trips_heavy_zone-b2_library-sdgx_copula", 1,
                  (7, 17, 0), (24, 35, 0), loop.R(0.468, 0.0),
                  loop.R(0.9996, 0.0), loop.R(0.441, 0.0), loop.R(0.2008, 0.0),
                  loop.R(0.0, 0.0), loop.R(0.025, 0.0), 0.0225,
                  loop.R(0.0685, 0.0)),
    ("sdgx_copula", "trips_regime"):
        loop.Cell("20261203T025246Z-trips_regime-b2_library-sdgx_copula", 1,
                  (6, 37, 0), (38, 58, 0), loop.R(0.427, 0.0),
                  loop.R(0.9989, 0.0), loop.R(0.452, 0.0), loop.R(0.2068,
                                                                  0.0), None,
                  loop.R(0.0234, 0.0), 0.0208, loop.R(0.0697, 0.0)),
    ("sdgx_ctgan", "trips"):
        loop.Cell("20261203T025444Z-trips-b2_library-sdgx_ctgan", 1, (8, 18, 0),
                  (19, 38, 1), loop.R(0.8581, 0.0), loop.R(0.9996, 0.0),
                  loop.R(0.5122, 0.0), loop.R(0.1344, 0.0), loop.R(0.0, 0.0),
                  loop.R(0.0244, 0.0), 0.0229, loop.R(0.0529, 0.0)),
    ("sdgx_ctgan", "trips_hot_days"):
        loop.Cell("20261203T025805Z-trips_hot_days-b2_library-sdgx_ctgan", 1,
                  (6, 18, 12), (18, 42, 7), loop.R(0.8437, 0.0),
                  loop.R(0.9993, 0.0), loop.R(0.4902, 0.0), loop.R(0.1368, 0.0),
                  loop.R(0.0, 0.0), loop.R(0.3296, 0.0), 0.4262,
                  loop.R(0.3307, 0.0)),
    ("sdgx_ctgan", "trips_heavy_zone"):
        loop.Cell("20261203T030128Z-trips_heavy_zone-b2_library-sdgx_ctgan", 1,
                  (6, 17, 0), (17, 35, 2), loop.R(0.8689, 0.0),
                  loop.R(0.9997, 0.0), loop.R(0.4926, 0.0), loop.R(0.1482, 0.0),
                  loop.R(0.0, 0.0), loop.R(0.0234, 0.0), 0.0225,
                  loop.R(0.0604, 0.0)),
    ("sdgx_ctgan", "trips_regime"):
        loop.Cell("20261203T030453Z-trips_regime-b2_library-sdgx_ctgan", 1,
                  (3, 37, 0), (16, 58, 0), loop.R(0.6878, 0.0),
                  loop.R(0.9998, 0.0), loop.R(0.5022, 0.0), loop.R(0.0922,
                                                                   0.0), None,
                  loop.R(0.0222, 0.0), 0.0208, loop.R(0.0565, 0.0)),
}
# `b2_backend_fitted seconds=` on `trips`: 10,000 reference rows, 17 coupled
# columns and the NULL pattern. Each of these launches fitted twice (the
# pool branch's engine fitted too, which this branch's last change stops);
# the faster of the two is typed, the other was 4.1 s and 75.5 s.
FIT_SECONDS = {
    "sdgx_copula": 1.46,
    "sdgx_ctgan": 72.56,
}
# `column.*` and `field.*` cells that fail (metric x column), per scenario in
# the order of `make_local_loop_figures.SCENARIOS`.
FAILING_CELLS = {
    "empirical": (38, 43, 41, 38),
    "sdgx_copula": (38, 44, 42, 38),
    "sdgx_ctgan": (38, 42, 43, 38),
}
# The relational launch (Solution Guides model, 400 users, three tables in
# one job, same seed): rank-dependent pairs (lost, dependent, invented) over
# the three tables, and `row.null_pattern_tvd` on `orders`, whose three
# timestamps are NULL in a nested order (pass below 0.10).
RELATIONAL = {
    # 20261203T003949Z-order_items-b2_library-baseline
    "empirical": ((12, 12, 0), 0.2632),
    # 20261203T025405Z-order_items-b2_library-sdgx_copula
    "sdgx_copula": ((0, 12, 0), 0.0235),
    # 20261203T030812Z-order_items-b2_library-sdgx_ctgan
    "sdgx_ctgan": ((12, 12, 1), 0.0278),
}
# `orders` has few columns, and `row.near_match_rate` fails on it under
# every backend, `empirical` included. With a holdout (`--reference_rows
# 1000`) the landed rows are as near to rows the engine never saw as to the
# reference rows, and `row.near_match_lift` passes.
# Run 20261203T031000Z-order_items-b2_library-sdgx_copula-holdout.
ORDERS_NEAR_ROWS = (65, 65)  # (near reference rows, near held-out rows)

BACKENDS = ("empirical", "sdgx_copula", "sdgx_ctgan")
COLOR = {"empirical": ORANGE, "sdgx_copula": AQUA, "sdgx_ctgan": PURPLE}


def run_of(backend: str, scenario: str) -> loop.Cell:
  if backend == "empirical":
    return loop.MEASURED[("b2_library", scenario)]
  return SDGX[(backend, scenario)]


def _legend(ax, extra: str = ""):
  ax.text(
      0,
      -0.15,
      "orange: empirical (each column on its own)   ·   green: sdgx_copula"
      "   ·   purple: sdgx_ctgan" + extra,
      transform=ax.transAxes,
      color=MUTED,
      fontsize=9.5,
      va="top")


def fig_backends():
  """Lost pairs per scenario and backend, and what the fit costs."""
  fig, axes = plt.subplots(
      1, 3, figsize=(15.0, 5.0), gridspec_kw={"width_ratios": [1, 1, 0.7]})
  fig.patch.set_facecolor(SURFACE)
  height = 0.26
  panels = (
      ("Rank-dependent pairs lost", "pair.spearman_delta: share of the pairs "
       "that depend on each other", lambda r: r.spearman),
      ("Association pairs lost", "pair.cramers_v_delta: the same, for "
       "categories and bins", lambda r: r.cramers),
  )
  for ax, (title, sub, counts) in zip(axes[:2], panels, strict=True):
    _style(ax)
    _title(ax, title, sub)
    for row, scenario in enumerate(loop.SCENARIOS):
      for slot, backend in enumerate(BACKENDS):
        lost, of, _ = counts(run_of(backend, scenario))
        y = row + (slot - 1) * height
        ax.barh(
            y, lost / of, height=height * 0.92, color=COLOR[backend], zorder=3)
        ax.text(
            lost / of + 0.015,
            y,
            f"{lost:g} of {of}",
            va="center",
            color=INK,
            fontsize=9)
    ax.set_yticks(range(len(loop.SCENARIOS)))
    ax.set_yticklabels(loop.SCENARIOS, color=INK, fontsize=10.5)
    ax.invert_yaxis()
    ax.set_xlim(0, 1.27)
    ax.set_xticks([0, 0.5, 1.0])
    ax.set_xticklabels(["0%", "50%", "100%"])
  axes[1].set_yticklabels([])
  ax = axes[2]
  _style(ax)
  _title(ax, "Fit, seconds", "trips, on the CPU")
  models = [b for b in BACKENDS if b in FIT_SECONDS]
  top = max(FIT_SECONDS.values())
  for row, backend in enumerate(models):
    ax.barh(
        row, FIT_SECONDS[backend], height=0.5, color=COLOR[backend], zorder=3)
    ax.text(
        FIT_SECONDS[backend] + top * 0.03,
        row,
        f"{FIT_SECONDS[backend]:.1f} s",
        va="center",
        color=INK,
        fontsize=10.5,
        fontweight="600")
  ax.set_yticks(range(len(models)))
  ax.set_yticklabels(models, color=INK, fontsize=10.5)
  ax.invert_yaxis()
  ax.set_xlim(0, top * 1.3)
  _legend(axes[0])
  fig.tight_layout(w_pad=1.6)
  fig.savefig(ASSETS / "b2-sdgx-backends.png", dpi=170)
  plt.close(fig)


def fig_moves():
  """What the backend changes on `trips`, and what it cannot."""
  fig, axes = plt.subplots(1, 3, figsize=(15.0, 4.2), sharey=True)
  fig.patch.set_facecolor(SURFACE)
  panels = (
      ("Columns NULL together, broken", "share of landed rows",
       lambda r: r.null_block.mean, lambda v: f"{v:.1%}", 0.19, 0.0),
      ("Pickup after its drop-off", "share of landed rows",
       lambda r: r.ordered.mean, lambda v: f"{v:.1%}", 0.66,
       loop.SOURCE_ORDERED_BROKEN),
      ("Detection AUC", "0.5: a classifier cannot tell the sides apart",
       lambda r: r.auc.mean, lambda v: f"{v:.4f}", 1.3, 0.5),
  )
  for ax, (title, sub, value, label, top, target) in zip(
      axes, panels, strict=True):
    _style(ax)
    _title(ax, title, sub)
    for row, backend in enumerate(BACKENDS):
      reading = value(run_of(backend, "trips"))
      ax.barh(row, reading, height=0.5, color=COLOR[backend], zorder=3)
      ax.text(
          reading + top * 0.015,
          row,
          label(reading),
          va="center",
          color=INK,
          fontsize=10.5,
          fontweight="600")
    ax.axvline(target, color=BLUE, linewidth=2.2, zorder=4)
    ax.set_yticks(range(len(BACKENDS)))
    ax.set_yticklabels(BACKENDS, color=INK, fontsize=10.5)
    ax.set_xlim(0, top)
  axes[0].invert_yaxis()
  axes[0].set_xticks([0, 0.05, 0.10, 0.15])
  axes[0].set_xticklabels(["0%", "5%", "10%", "15%"])
  axes[1].set_xticks([0, 0.2, 0.4, 0.6])
  axes[1].set_xticklabels(["0%", "20%", "40%", "60%"])
  axes[2].set_xticks([0, 0.5, 1.0])
  axes[0].text(
      0,
      -0.17,
      "blue line: the source's own share, or the reading of a classifier "
      "that cannot tell",
      transform=axes[0].transAxes,
      color=MUTED,
      fontsize=9.5,
      va="top")
  fig.tight_layout(w_pad=1.6)
  fig.savefig(ASSETS / "b2-sdgx-moves.png", dpi=170)
  plt.close(fig)


def sdgx_table() -> str:
  """The readings per scenario and backend, as the design document's table."""
  lines = [
      "| scenario | `b2_backend` | rank-dependent pairs lost | invented | "
      "association pairs lost | invented | NULL block broken | pickup after "
      "drop-off | month is not the pickup's | failing column cells | "
      "`table.detection_auc` |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for position, scenario in enumerate(loop.SCENARIOS):
    for backend in BACKENDS:
      run = run_of(backend, scenario)
      block = ("n/a"
               if run.null_block is None else f"{run.null_block.mean:.1%}")
      lines.append(
          f"| `{scenario}` | `{backend}` | {run.spearman[0]:g} of "
          f"{run.spearman[1]} | {run.spearman[2]:g} | {run.cramers[0]:g} of "
          f"{run.cramers[1]} | {run.cramers[2]:g} | {block} | "
          f"{run.ordered.mean:.1%} | {run.month.mean:.1%} | "
          f"{FAILING_CELLS[backend][position]:g} | {run.auc.mean:.4f} |")
  fits = ", ".join(f"`{backend}` {seconds:.1f} s"
                   for backend, seconds in FIT_SECONDS.items())
  hot = [run_of(b, "trips_hot_days") for b in BACKENDS]
  shares = ", ".join(f"`{b}` {cell.top_partition.mean:.1%}"
                     for b, cell in zip(BACKENDS, hot, strict=True))
  lines += [
      "",
      f"Fit on `trips` (10,000 reference rows, CPU): {fits}. Largest day "
      f"of `trips_hot_days`, {hot[0].top_partition_source:.1%} of the "
      f"source's rows: {shares}.",
      "",
      "| relational launch (three tables, one job) | rank-dependent pairs "
      "lost | invented | `row.null_pattern_tvd` on `orders` (fails from "
      "0.20) |",
      "|---|---:|---:|---:|",
  ]
  for backend in BACKENDS:
    (lost, of, invented), tvd = RELATIONAL[backend]
    lines.append(f"| `{backend}` | {lost} of {of} | {invented} | {tvd:.3f} |")
  near_reference, near_holdout = ORDERS_NEAR_ROWS
  lines += [
      "", "`orders` with a holdout, `sdgx_copula`: landed rows near a "
      f"reference row {near_reference}, near a held-out row {near_holdout}."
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
  names = {"BLUE": BLUE, "ORANGE": ORANGE, "AQUA": AQUA, "PURPLE": PURPLE}
  ks = list(names)
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}):")
  ok = True
  for i in range(len(ks)):
    for j in range(i + 1, len(ks)):
      de = 100 * math.dist(
          _srgb_to_oklab(names[ks[i]]), _srgb_to_oklab(names[ks[j]]))
      flag = "ok" if de >= CVD_FLOOR else "FAIL"
      ok = ok and de >= CVD_FLOOR
      print(f"  {ks[i]:>6} vs {ks[j]:<6} dE = {de:5.1f}  {flag}")
  if not ok:
    raise SystemExit("palette separation below floor")


def main() -> None:
  if "--table" in sys.argv[1:]:
    print(sdgx_table())
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  fig_dependence()
  fig_backends()
  fig_moves()
  for name in ("b2-library-dependence", "b2-sdgx-backends", "b2-sdgx-moves"):
    print("wrote", ASSETS / f"{name}.png")


if __name__ == "__main__":
  main()
