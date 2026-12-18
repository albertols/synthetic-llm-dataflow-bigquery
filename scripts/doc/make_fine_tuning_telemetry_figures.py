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
"""Regenerate the figures of "model-side telemetry" (design 2026-12-17).

    uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py
    uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py --table
    uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py --doc

Writes, under docs/designs/assets/, one figure per claim:

  fine-tuning-telemetry-overhead.png
      A generation with the sampler reading the server every 15 seconds
      writes rows as fast as one with no sampler, within the spread between
      launches.
  fine-tuning-telemetry-fit-curve.png
      The time cap ended the first local fit at step 30 of 313, with the
      loss still falling: the row keeps the curve and the plan it was cut
      from.
  fine-tuning-telemetry-closing-reading.png
      A bundle's row misses the requests answered since the last periodic
      reading, unless the end of the bundle asks for one more.
  fine-tuning-telemetry-quantile.png
      A latency quantile is read off the server's cumulative buckets, and is
      as fine as they are: nine requests in ten fall in one bucket.
  fine-tuning-telemetry-timeline.png
      A row's timeline holds one reading a period: what the server wrote
      between two of them, and how many completions were in flight.

  fine-tuning-telemetry-windows.png   (concept: no measured number)
      A cumulative counter read twice gives what happened in between: a row
      is a difference, so rows add up and a restart of the server is seen.

`--table` prints the numbers as the markdown tables the design document
carries; `--doc` writes them between its markers, so those are generated too,
not typed.

Every measured number is in `MEASURED`, read off the runs named there
(`scripts/local/loop.py` sweeps and launches under `runs/local_loop/` and
`runs/local_history/`; local and gitignored). A later run is a one-place
edit: replace its entry and run this script again.

Palette matches the design-doc asset set: BLUE = the reference or what is
kept, AQUA = the sampler on, ORANGE = what is lost. The OKLab separation
check runs on every regeneration.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless backend.
# pylint: disable=wrong-import-position

from __future__ import annotations

import importlib.util
import itertools
import math
import sys
from pathlib import Path
from typing import Any, NamedTuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

# The sampler's own constants: the figures and tables state what the code
# does, not a restatement of it.
from sdfb_beam.handlers.serving_meter import DEFAULT_PERIOD_S, SETTLE_S

REPO = Path(__file__).resolve().parents[2]
ASSETS = REPO / "docs" / "designs" / "assets"
DOC = REPO / "docs" / "designs" / "2026-12-17-fine-tuning-telemetry.md"

BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
SOFT = "#c9d3de"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045


def _sweeps_module() -> Any:
  """`scripts/local/sweeps.py`, loaded from its file: the loop's own
    statistics and its rule for what is more than noise. Standard library
    only."""
  spec = importlib.util.spec_from_file_location(
      "sdfb_local_sweeps", REPO / "scripts" / "local" / "sweeps.py")
  assert spec is not None and spec.loader is not None
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


SWEEPS = _sweeps_module()

ALONE, SESSION, GATES = "alone", "session", "gates"


class Launch(NamedTuple):
  """One generation of the overhead comparison."""
  seconds: float  # the generation stage's own: its `batch_done` lines, summed
  tokens: int  # completion tokens, from the answers' `usage`
  server_tokens: int | None  # the server's own counter; None: not sampled
  beside: str  # what else the machine was doing: ALONE, SESSION or GATES


class Closing(NamedTuple):
  """One launch's serving row: its requests, and those its histograms hold."""
  label: str
  requests: int  # counted by the client
  in_histograms: int  # the count of the row's end-to-end histogram


# --- MEASURED (the only place these numbers are typed) -----------------------
# 2026-12-18, Apple M6 / 32 GB, vllm-metal (vLLM 0.34.0), TinyLlama 1.1B,
# generator 0.13.0 on branch feat/fine-tuning-telemetry, clean trees.
#
# The fit: the first launch of `payments.transactions` with
# `b5_nemo_safe_synthesizer` at commit 39401a2 (`nemo.fit_seconds_cap: 900`),
# adapter 28bbc8064194e321. Its `adapter_fits` row, and the curve of its
# `progress` column (`sdfb_fit_progress.json` beside the manifest).
FIT_MODEL = "TinyLlama 1.1B"
FIT_ROWS = 10_000
FIT_STEPS, FIT_PLANNED = 30, 313
FIT_SECONDS, FIT_CAP = 922.5, 900
FIT_PARAMETERS, FIT_TRAINABLE = 1_109_059_584, 9_011_200
FIT_RANK = 32
FIT_PEAK_GB = 2.82
# The adapter's weights file, read from its header and its length.
FIT_TENSORS, FIT_BYTES = 176, 36_068_368
FIT_LOSS = (0.8586, 0.8679, 0.8454, 0.8014, 0.7779, 0.7588, 0.7360, 0.7012,
            0.6865, 0.6518, 0.6712, 0.6440, 0.6470, 0.6270, 0.6206, 0.6225,
            0.5992, 0.6054, 0.6118, 0.6010, 0.6245, 0.6272, 0.5845, 0.6180,
            0.6052, 0.5998, 0.5694, 0.5780, 0.5765, 0.5804)
assert len(FIT_LOSS) == FIT_STEPS

# The closing reading: three launches of 300 rows on that adapter, each with
# one `serving_telemetry` row. `requests` is the client's count (the launch's
# own `nemo_sampled drawn=`); `in_histograms` is the count of the row's `e2e`
# histogram. Readings were 15 seconds apart and each generation took about 34.
CLOSING = (
    Closing("periodic readings only\n39401a2", 305, 256),
    Closing("one more reading when idle\n4b8b16a", 303, 256),
    Closing("the bundle's end asks for one\nf4fdc88", 306, 306),
)
# The third launch: the server's counter of generated tokens and the sum of
# the answers' `usage` are the same number.
CLOSING_TOKENS = 41_850
# Milliseconds from a bundle's last answer to its row being read: on the
# second launch (the idle reading not yet back), and on the third (the
# closing reading included). The longest the third could have waited: 250.
READ_AFTER_IDLE_MS, READ_AFTER_CLOSING_MS = 20, 7

# The overhead comparison: sweeps of three seeds, 1,500 rows a launch on the
# stored adapter (no fit), `generation.batch_size: 512`, at commit 8d6a0d6.
#   loop.py sweep --table transactions --source_dataset payments \
#       --engine b5_nemo_safe_synthesizer --model models/tinyllama-1.1b-chat/v1 \
#       --config <the local b5 file + serving.telemetry_sample_seconds> \
#       --num_rows 1500 --seeds 3 --first_seed <101|104> --fresh
# The arms differ in that one key: 0 (no sampler thread) and 15. Sweeps are
# in the order they ran (seeds 101-103, but `off-b` and `on-b`: 104-106).
# What else the machine was doing is part of the record:
#   GATES    the session's own `run_gates.py` (its file scan during `off-a`,
#            its test suites during the first two launches of `on-a`)
#   SESSION  the session that ran the sweeps was writing files and running
#            small commands (an emulator query, an analysis script)
#   ALONE    nothing else: `off-c` and `on-d` were run for that, back to back
AB_ROWS = 1_500
AB_PERIOD = int(DEFAULT_PERIOD_S)
OVERHEAD: dict[str, tuple[str, tuple[Launch, ...]]] = {
    "off-a": ("off", (Launch(166.9, 206_865, None,
                             GATES), Launch(166.1, 208_206, None, GATES),
                      Launch(168.1, 206_603, None, GATES))),
    "on-a": ("on", (Launch(171.1, 207_130, 207_130,
                           GATES), Launch(177.2, 207_954, 207_954, GATES),
                    Launch(160.2, 206_756, 206_756, SESSION))),
    "off-b": ("off", (Launch(160.7, 207_013, None,
                             SESSION), Launch(160.6, 205_846, None, SESSION),
                      Launch(159.0, 207_495, None, SESSION))),
    "on-b": ("on", (Launch(161.2, 206_905, 206_905,
                           SESSION), Launch(160.7, 205_848, 205_848, SESSION),
                    Launch(163.5, 207_339, 207_339, SESSION))),
    "on-c": ("on", (Launch(165.7, 206_871, 206_871,
                           SESSION), Launch(165.6, 207_728, 207_728, SESSION),
                    Launch(160.6, 206_378, 206_378, SESSION))),
    "off-c": ("off", (Launch(159.9, 207_108, None,
                             ALONE), Launch(158.2, 207_991, None, ALONE),
                      Launch(159.2, 206_367, None, ALONE))),
    "on-d": ("on", (Launch(158.9, 207_039, 207_039,
                           ALONE), Launch(159.7, 208_126, 208_126, ALONE),
                    Launch(157.3, 206_369, 206_369, ALONE))),
}

# What the two sweeps with the machine to themselves landed, by the loop's
# own comparison (`loop.py compare <off-c> <on-d>`): the evaluator's readings
# of each sweep's rows, judged against the spread between seeds.
LOOP_READINGS, LOOP_MOVED = 37, 0

# One row in full: the third launch of `on-a`, 1,514 requests in one
# bundle of 150 seconds. Its time-to-first-token histogram as the row holds
# it (cumulative, upper bound in seconds -> requests); the server's bucket
# below the first, 0.02 s, held none.
TTFT_BUCKETS = ((0.02, 0), (0.04, 2), (0.06, 26), (0.08, 53), (0.1, 71),
                (0.25, 1450), (0.5, 1514))
TTFT_SUM = 236.927
# Its timeline: seconds since the first reading, and the server's counter of
# generated tokens and its completions in flight at that reading.
TIMELINE = ((0.0, 0, 0), (15.0, 22_410, 64), (30.0, 44_876, 63),
            (45.1, 67_402, 64), (60.1, 84_822, 64), (75.1, 106_093, 59),
            (90.1, 128_086, 64), (105.1, 143_631, 64), (120.1, 165_519, 64),
            (135.1, 186_959, 64), (150.0, 206_756, 0))
TIMELINE_REQUESTS = 1_514
# -----------------------------------------------------------------------------

# --- CONCEPT (no measured number) --------------------------------------------
# A server that writes 1,300 tokens a second while a bundle runs and nothing
# between bundles, read every 15 seconds. The two bundles end at 34 s and at
# 82 s, neither on a reading, which is the case the closing reading is for;
# the gap between them is longer than one period so that a reading falls in
# it and shows a counter that stands still.
CONCEPT_RATE = 1_300
CONCEPT_PERIOD = 15
CONCEPT_BUNDLES = ((0.0, 34.0), (52.0, 82.0))
CONCEPT_END = 90.0
# -----------------------------------------------------------------------------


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
      # One line of subtitle under the title, or two.
      pad=10 + 18 * (sub.count("\n") + 1) if sub else 10)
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
  fig.savefig(
      ASSETS / f"fine-tuning-telemetry-{name}.png", dpi=170, facecolor=SURFACE)
  plt.close(fig)


# --- the overhead comparison --------------------------------------------------


def _rate(launch: Launch) -> float:
  return AB_ROWS / launch.seconds


def _arm(arm: str, beside: tuple[str, ...]) -> list[Launch]:
  return [
      launch for side, launches in OVERHEAD.values() if side == arm
      for launch in launches if launch.beside in beside
  ]


class Arm(NamedTuple):
  """One arm's rows per second over its launches."""
  n: int
  mean: float
  sd: float


class Judged(NamedTuple):
  """The two arms and their difference, judged by the loop's rule."""
  off: Arm
  on: Arm
  delta: float
  share: float  # the difference over the mean with no sampler
  margin: float  # what the difference must exceed to be more than noise
  margin_share: float
  verdict: str


def _stats(arm: str, beside: tuple[str, ...]) -> dict[str, Any]:
  return SWEEPS.stats([_rate(launch) for launch in _arm(arm, beside)])


def overhead(beside: tuple[str, ...] = (ALONE,)) -> Judged:
  """The comparison by the loop's own rule (`scripts/local/sweeps.py`): the
    difference of the two arms' mean rows per second and the margin it must
    exceed to be more than the spread between launches. By default over the
    launches that had the machine to themselves."""
  off, on = _stats("off", beside), _stats("on", beside)
  delta = on["mean"] - off["mean"]
  margin = SWEEPS.margin(off, on)
  # Every arm here is a sweep of three launches or more: there is a spread.
  assert margin is not None
  return Judged(
      off=Arm(off["n"], off["mean"], off["sd"]),
      on=Arm(on["n"], on["mean"], on["sd"]),
      delta=delta,
      share=delta / off["mean"],
      margin=margin,
      margin_share=margin / off["mean"],
      verdict=SWEEPS.MOVED if abs(delta) > margin else SWEEPS.WITHIN)


def fig_overhead():
  result = overhead()
  fig, ax = plt.subplots(figsize=(9.6, 3.9))
  _style(ax)
  arms = (("off", "no sampler\n(0)", BLUE),
          ("on", f"a reading every\n{AB_PERIOD} seconds", AQUA))
  for row, (arm, _, color) in enumerate(arms):
    launches = _arm(arm, (ALONE, SESSION, GATES))
    # Launches of one arm land close together: each gets its own height.
    step = 0.5 / max(len(launches) - 1, 1)
    for index, launch in enumerate(launches):
      ax.scatter(
          _rate(launch),
          row - 0.25 + index * step,
          s=62,
          facecolor=color if launch.beside == ALONE else SURFACE,
          edgecolor=color,
          linewidth=1.6,
          marker="s" if launch.beside == GATES else "o",
          zorder=3)
    stats = result.off if arm == "off" else result.on
    ax.plot(
        [stats.mean] * 2, [row - 0.38, row + 0.38],
        color=INK,
        linewidth=1.6,
        zorder=4)
    ax.text(
        stats.mean,
        row - 0.46,
        f"{stats.mean:.2f} ± {stats.sd:.2f} rows/s",
        ha="center",
        va="bottom",
        color=INK,
        fontsize=9.5)
  ax.set_yticks([0, 1], [label for _, label, _ in arms], color=INK, fontsize=10)
  ax.set_ylim(1.55, -0.75)
  ax.set_xlabel(
      "rows written per second of generation", color=MUTED, fontsize=9.5)
  # The title is the verdict of the loop's rule, whichever it is.
  claim = {
      SWEEPS.WITHIN:
          "With the sampler on, a generation writes rows as fast as with "
          "it off",
      SWEEPS.MOVED: "The sampler moves what a generation writes a second",
  }[result.verdict]
  _title(
      ax, claim,
      f"{AB_ROWS:,} rows a launch, {FIT_MODEL} on a laptop · bar: the mean "
      "of the launches with the machine to themselves\n"
      f"their difference is {result.share:+.1%}; it would have to pass "
      f"{result.margin_share:.1%} to be more than the spread between "
      "launches")
  marks = (("o", INK, "nothing else"),
           ("o", SURFACE, "this session's commands"), ("s", SURFACE,
                                                       "a test run"))
  legend = ax.legend(
      handles=[
          plt.Line2D([], [],
                     linestyle="",
                     marker=marker,
                     markersize=7.5,
                     markerfacecolor=face,
                     markeredgecolor=INK,
                     markeredgewidth=1.6,
                     label=label) for marker, face, label in marks
      ],
      title="beside the launch, the machine ran",
      title_fontsize=9.5,
      alignment="left",
      loc="upper left",
      bbox_to_anchor=(0.0, 1.0),
      frameon=False,
      fontsize=9.5,
      labelcolor=INK)
  legend.get_title().set_color(MUTED)
  fig.subplots_adjust(left=0.17, right=0.97, top=0.76, bottom=0.15)
  _save(fig, "overhead")


_BESIDE = {
    ALONE: "to itself",
    SESSION: "shared with the session's own commands",
    GATES: "shared with a test run",
}


def _machine(launches: tuple[Launch, ...]) -> str:
  kinds = [launch.beside for launch in launches]
  if len(set(kinds)) == 1:
    return _BESIDE[kinds[0]]
  return "; ".join(
      f"{kinds.count(kind)} {_BESIDE[kind]}" for kind in dict.fromkeys(kinds))


def _judged(result: Judged) -> str:
  off, on = result.off, result.on
  return (f"no sampler {off.mean:.2f} ± {off.sd:.2f} rows per second "
          f"(n = {off.n}), a reading every {AB_PERIOD} seconds "
          f"{on.mean:.2f} ± {on.sd:.2f} (n = {on.n}); the difference "
          f"is {result.delta:+.2f} ({result.share:+.1%}) and must "
          f"exceed {result.margin:.2f} ({result.margin_share:.1%}) to "
          f"be more than the spread between launches: **{result.verdict}**")


def overhead_table() -> str:
  lines = [
      "| sweep | `telemetry_sample_seconds` | rows per second, launch by "
      "launch | tokens per second | the machine |",
      "|---|---:|---|---|---|",
  ]
  for name, (arm, launches) in OVERHEAD.items():
    rows = " · ".join(f"{_rate(launch):.2f}" for launch in launches)
    tokens = " · ".join(
        f"{launch.tokens / launch.seconds:,.0f}" for launch in launches)
    period = 0 if arm == "off" else AB_PERIOD
    lines.append(f"| `{name}` | {period} | {rows} | "
                 f"{tokens} | {_machine(launches)} |")
  sampled = [
      launch for _, launches in OVERHEAD.values() for launch in launches
      if launch.server_tokens is not None
  ]
  alone = _arm("on", (ALONE,))
  bundle = sum(launch.seconds for launch in alone) / len(alone)
  same = sum(launch.server_tokens == launch.tokens for launch in sampled)
  lines += [
      "",
      f"- **The machine to itself** (`off-c`, `on-d`): {_judged(overhead())}.",
      "- **Every launch but those beside the test run**: "
      f"{_judged(overhead((ALONE, SESSION)))}.",
      f"- In {same} of the {len(sampled)} launches with the sampler on, the "
      "server's own count of generated tokens is the sum of the answers' "
      "`usage`, to the token.",
      "- What those two sweeps landed is the same too: `loop.py compare` "
      f"finds {LOOP_MOVED} of the evaluator's {LOOP_READINGS} readings moved "
      "by more than the spread between seeds.",
      f"- The one wait the sampler adds is {SETTLE_S} s at most at the end "
      f"of a bundle: {SETTLE_S / bundle:.2%} of these bundles' "
      f"{bundle:.0f} seconds.",
  ]
  return "\n".join(lines)


# --- the fit ------------------------------------------------------------------


def fig_fit_curve():
  fig, (left, right) = plt.subplots(
      1,
      2,
      figsize=(11.6, 3.9),
      gridspec_kw={
          "wspace": 0.22,
          "width_ratios": (1.5, 1)
      })
  _style(left, axis="y")
  steps = range(1, FIT_STEPS + 1)
  left.plot(steps, FIT_LOSS, color=BLUE, linewidth=2.0, zorder=3)
  left.scatter([1, FIT_STEPS], [FIT_LOSS[0], FIT_LOSS[-1]],
               s=46,
               color=BLUE,
               edgecolor=SURFACE,
               linewidth=1.6,
               zorder=4)
  left.text(
      1.6, FIT_LOSS[0] + 0.012, f"{FIT_LOSS[0]:.2f}", color=INK, fontsize=9.5)
  left.text(
      FIT_STEPS,
      min(FIT_LOSS) - 0.018,
      f"{FIT_LOSS[-1]:.2f} at step {FIT_STEPS}: the cap ends the fit",
      color=INK,
      fontsize=9.5,
      ha="right",
      va="top")
  left.set_xlim(0, FIT_STEPS + 1)
  left.set_ylim(0.5, 0.92)
  left.set_xlabel("optimizer step", color=MUTED, fontsize=9.5)
  left.set_ylabel("training loss", color=MUTED, fontsize=9.5)
  _title(
      left, "The loss was still falling when the time cap ended the fit",
      f"{FIT_MODEL}, rsLoRA of rank {FIT_RANK}, {FIT_ROWS:,} rows · "
      "one point a step, as the row keeps it")

  _style(right)
  right.barh([0], [FIT_STEPS], color=BLUE, height=0.5, zorder=3)
  right.barh([0], [FIT_PLANNED - FIT_STEPS],
             left=[FIT_STEPS + 2],
             color=SOFT,
             height=0.5,
             zorder=3)
  right.text(
      0,
      -0.42,
      f"{FIT_STEPS} run · {FIT_SECONDS:.0f} s",
      color=INK,
      fontsize=9.5,
      va="bottom")
  right.text(
      FIT_PLANNED,
      -0.42,
      f"{FIT_PLANNED - FIT_STEPS} not run",
      color=INK,
      fontsize=9.5,
      va="bottom",
      ha="right")
  right.set_yticks([])
  right.set_ylim(0.9, -0.9)
  right.set_xlim(0, FIT_PLANNED * 1.02)
  right.set_xlabel("optimizer steps of one pass", color=MUTED, fontsize=9.5)
  _title(right, f"{FIT_STEPS / FIT_PLANNED:.0%} of the pass it planned",
         f"cap {FIT_CAP} s · {FIT_PLANNED} steps planned")
  fig.subplots_adjust(left=0.07, right=0.98, top=0.8, bottom=0.16)
  _save(fig, "fit-curve")


def fit_table() -> str:
  return "\n".join([
      "| | the first local fit |",
      "|---|---|",
      f"| base model | {FIT_MODEL}, {FIT_PARAMETERS:,} parameters |",
      f"| adapter | rsLoRA, rank {FIT_RANK}: {FIT_TRAINABLE:,} trainable "
      f"({FIT_TRAINABLE / FIT_PARAMETERS:.2%}) |",
      f"| steps | {FIT_STEPS} of {FIT_PLANNED} planned "
      f"({FIT_STEPS / FIT_PLANNED:.0%}) |",
      f"| ended by | the time cap: {FIT_SECONDS:.1f} s against "
      f"`nemo.fit_seconds_cap: {FIT_CAP}` |",
      f"| loss | {FIT_LOSS[0]:.3f} at step 1, {FIT_LOSS[-1]:.3f} at step "
      f"{FIT_STEPS}, lowest {min(FIT_LOSS):.3f} |",
      f"| peak memory | {FIT_PEAK_GB} GB |",
      f"| weights file | {FIT_TENSORS} tensors, {FIT_BYTES / 1e6:.1f} MB, "
      "read from its header and its length |",
  ])


# --- the closing reading ------------------------------------------------------


def fig_closing_reading():
  fig, ax = plt.subplots(figsize=(9.6, 3.7))
  _style(ax)
  rows = range(len(CLOSING))
  # A surface gap between the two parts of a bar, in requests.
  gap = 1.5
  for row, launch in zip(rows, CLOSING, strict=True):
    missing = launch.requests - launch.in_histograms
    ax.barh([row], [launch.in_histograms], color=BLUE, height=0.5, zorder=3)
    if missing:
      ax.barh([row], [missing - gap],
              left=[launch.in_histograms + gap],
              color=ORANGE,
              height=0.5,
              zorder=3)
    text = (f"{launch.in_histograms} of {launch.requests}" +
            (f" · {missing} not in the row" if missing else " · every request"))
    ax.text(
        launch.requests + 5, row, text, va="center", color=INK, fontsize=9.5)
  ax.set_yticks(
      list(rows), [launch.label for launch in CLOSING], color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, max(launch.requests for launch in CLOSING) * 1.42)
  ax.set_xlabel(
      "requests of the launch · blue: in the row's histograms · "
      "orange: answered after the last reading",
      color=MUTED,
      fontsize=9.5)
  _title(
      ax, "Without a closing reading, a row misses the last answers",
      "three launches of 300 rows, readings 15 seconds apart, a generation "
      "of about 34 seconds")
  fig.subplots_adjust(left=0.27, right=0.97, top=0.8, bottom=0.18)
  _save(fig, "closing-reading")


def closing_table() -> str:
  lines = [
      "| launch | at commit | requests | in the row's histograms |",
      "|---|---|---:|---:|",
  ]
  for launch in CLOSING:
    what, commit = launch.label.split("\n")
    lines.append(f"| {what} | `{commit}` | {launch.requests} | "
                 f"{launch.in_histograms} |")
  lines += [
      "",
      f"A row was read {READ_AFTER_IDLE_MS} ms after its bundle's last "
      f"answer at `4b8b16a`, and {READ_AFTER_CLOSING_MS} ms after it at "
      "`f4fdc88`, the closing reading included. On that third launch the "
      "server's count of generated tokens and the sum of the answers' "
      f"`usage` are both {CLOSING_TOKENS:,}.",
  ]
  return "\n".join(lines)


# --- a quantile off the buckets -----------------------------------------------


def bucket_quantile(q: float) -> float:
  """The `q` quantile of the time to first token, by linear interpolation
    inside the bucket that holds it (Prometheus' `histogram_quantile`; the
    GUI's `bucketQuantile`)."""
  total = TTFT_BUCKETS[-1][1]
  rank = q * total
  for (low, below), (high, upto) in itertools.pairwise(TTFT_BUCKETS):
    if upto >= rank:
      return low + (high - low) * (rank - below) / (upto - below)
  return TTFT_BUCKETS[-1][0]


def _widest_bucket() -> tuple[float, float, int]:
  """The bucket that holds the most requests: its two bounds and its count."""
  return max(
      ((low, high, upto - below)
       for (low, below), (high, upto) in itertools.pairwise(TTFT_BUCKETS)),
      key=lambda bucket: bucket[2])


def _even_mean() -> float:
  """The mean these requests would have if each bucket's were spread evenly
    between its two bounds, which is what the interpolation assumes."""
  total = TTFT_BUCKETS[-1][1]
  return sum(
      (low + high) / 2 * (upto - below)
      for (low, below), (high,
                         upto) in itertools.pairwise(TTFT_BUCKETS)) / total


def fig_quantile():
  total = TTFT_BUCKETS[-1][1]
  low, high, held = _widest_bucket()
  fig, ax = plt.subplots(figsize=(9.6, 4.2))
  _style(ax, axis="y")
  ax.axvspan(1000 * low, 1000 * high, color=SOFT, alpha=0.45, zorder=1)
  ax.text(
      1000 * low + 4,
      0.8, f"one bucket, {1000 * low:.0f} to {1000 * high:.0f} ms:\n"
      f"{held:,} of {total:,} requests",
      color=INK,
      fontsize=9.5)
  xs = [1000 * bound for bound, _ in TTFT_BUCKETS]
  ys = [count / total for _, count in TTFT_BUCKETS]
  ax.plot(xs, ys, color=BLUE, linewidth=2.0, zorder=3)
  ax.scatter(
      xs, ys, s=46, color=BLUE, edgecolor=SURFACE, linewidth=1.6, zorder=4)
  for q, nudge in ((0.5, 0.03), (0.95, -0.075)):
    at = 1000 * bucket_quantile(q)
    ax.plot([0, at, at], [q, q, 0],
            color=INK,
            linewidth=1.0,
            linestyle=(0, (4, 3)),
            zorder=2)
    ax.text(
        at + 8,
        q + nudge,
        f"p{100 * q:.0f} = {at:.0f} ms",
        color=INK,
        fontsize=9.5)
  ax.set_xlim(0, 1000 * TTFT_BUCKETS[-1][0] * 1.04)
  ax.set_ylim(0, 1.06)
  ax.set_yticks([0, 0.25, 0.5, 0.75, 0.95],
                ["0", "25 %", "50 %", "75 %", "95 %"])
  ax.set_xlabel(
      "time to first token, ms · a dot is a bound of the server's buckets",
      color=MUTED,
      fontsize=9.5)
  ax.set_ylabel("share of requests at or under", color=MUTED, fontsize=9.5)
  _title(
      ax, "A quantile is read off the server's buckets, "
      "and is as fine as they are",
      f"one launch's row: {total:,} requests, mean "
      f"{1000 * TTFT_SUM / total:.0f} ms · between two bounds the line is "
      "an assumption, not a measurement")
  fig.subplots_adjust(left=0.1, right=0.97, top=0.82, bottom=0.14)
  _save(fig, "quantile")


def quantile_table() -> str:
  total = TTFT_BUCKETS[-1][1]
  lines = [
      "| time to first token, at or under | requests | share |",
      "|---|---:|---:|",
  ]
  lines += [
      f"| {1000 * bound:.0f} ms | {count:,} | {count / total:.1%} |"
      for bound, count in TTFT_BUCKETS
  ]
  low, high, held = _widest_bucket()
  even, mean = 1000 * _even_mean(), 1000 * TTFT_SUM / total
  lines += [
      "",
      f"Mean {1000 * TTFT_SUM / total:.0f} ms (the histogram's sum over its "
      f"count: exact). p50 {1000 * bucket_quantile(0.5):.0f} ms and p95 "
      f"{1000 * bucket_quantile(0.95):.0f} ms are both read inside the bucket "
      f"from {1000 * low:.0f} to {1000 * high:.0f} ms, which holds {held:,} "
      f"of the {total:,} requests ({held / total:.0%}). Spread evenly inside "
      "their buckets, as the interpolation assumes, these requests would "
      f"average {even:.0f} ms: {even - mean:.0f} ms more than they did.",
  ]
  return "\n".join(lines)


# --- a row's timeline ---------------------------------------------------------


def fig_timeline():
  times = [t for t, _, _ in TIMELINE]
  tokens = [count for _, count, _ in TIMELINE]
  rates = [(later - earlier) / (t1 - t0)
           for (t0, earlier, _), (t1, later, _) in itertools.pairwise(TIMELINE)]
  fig, (top, bottom) = plt.subplots(
      2, 1, figsize=(9.6, 4.9), sharex=True, gridspec_kw={"hspace": 0.5})
  _style(top, axis="y")
  top.stairs(rates, times, color=BLUE, linewidth=2.0, zorder=3)
  mean = tokens[-1] / times[-1]
  top.axhline(mean, color=INK, linewidth=1.0, linestyle=(0, (4, 3)), zorder=2)
  top.text(
      times[-1],
      max(rates) * 1.07,
      f"dashed: {mean:,.0f} a second over the bundle",
      ha="right",
      color=INK,
      fontsize=9.5)
  top.set_ylim(0, max(rates) * 1.3)
  top.set_ylabel("tokens a second", color=MUTED, fontsize=9.5)
  _title(
      top, "A row's timeline: what the server wrote between two readings",
      f"one bundle, {TIMELINE_REQUESTS:,} requests, {tokens[-1]:,} tokens · "
      "the difference of the server's counter over each period")
  _style(bottom, axis="y")
  bottom.plot(
      times, [running for _, _, running in TIMELINE],
      color=BLUE,
      linewidth=2.0,
      zorder=3)
  bottom.scatter(
      times, [running for _, _, running in TIMELINE],
      s=46,
      color=BLUE,
      edgecolor=SURFACE,
      linewidth=1.6,
      zorder=4)
  bottom.set_ylim(0, 80)
  bottom.set_yticks([0, 32, 64])
  bottom.set_ylabel("in flight", color=MUTED, fontsize=9.5)
  bottom.set_xlabel(
      "seconds since the bundle's first reading", color=MUTED, fontsize=9.5)
  _title(bottom, "Completions in flight at each reading",
         "a gauge: the row keeps what each reading saw, and the peak")
  fig.subplots_adjust(left=0.1, right=0.97, top=0.86, bottom=0.11)
  _save(fig, "timeline")


# --- concept: a row is a difference -------------------------------------------


def _concept_counter(at: float) -> float:
  """The concept server's cumulative counter at second `at`."""
  return CONCEPT_RATE * sum(
      max(0.0,
          min(at, end) - start) for start, end in CONCEPT_BUNDLES)


def fig_windows():
  fig, ax = plt.subplots(figsize=(9.6, 4.3))
  _style(ax, axis="y")
  knots = sorted({0.0, CONCEPT_END, *(t for b in CONCEPT_BUNDLES for t in b)})
  ax.plot(
      knots, [_concept_counter(t) for t in knots],
      color=BLUE,
      linewidth=2.0,
      zorder=3)
  periodic = [float(t) for t in range(0, int(CONCEPT_END) + 1, CONCEPT_PERIOD)]
  ax.scatter(
      periodic, [_concept_counter(t) for t in periodic],
      s=46,
      color=BLUE,
      edgecolor=SURFACE,
      linewidth=1.6,
      zorder=4,
      label="a periodic reading")
  ends = [end for _, end in CONCEPT_BUNDLES]
  ax.scatter(
      ends, [_concept_counter(t) for t in ends],
      s=74,
      marker="D",
      color=ORANGE,
      edgecolor=SURFACE,
      linewidth=1.6,
      zorder=5,
      label="the closing reading of a bundle")
  top = _concept_counter(CONCEPT_END)
  earlier = 0.0
  for number, (start, end) in enumerate(CONCEPT_BUNDLES, start=1):
    now = _concept_counter(end)
    ax.axvspan(start, end, color=SOFT, alpha=0.4, zorder=1)
    ax.annotate(
        "",
        xy=(end + 2.2, now),
        xytext=(end + 2.2, earlier),
        arrowprops={
            "arrowstyle": "<->",
            "color": INK,
            "linewidth": 1.1
        })
    ax.text(
        end + 3.4, (now + earlier) / 2,
        f"row {number}:\n+{now - earlier:,.0f}",
        color=INK,
        fontsize=9.5,
        va="center")
    ax.text(
        (start + end) / 2,
        top * 1.1,
        f"bundle {number}",
        ha="center",
        color=MUTED,
        fontsize=9.5)
    earlier = now
  ax.set_xlim(-2, CONCEPT_END + 9)
  ax.set_ylim(0, top * 1.2)
  ax.yaxis.set_major_formatter(lambda value, _: f"{value:,.0f}")
  ax.set_xlabel("seconds", color=MUTED, fontsize=9.5)
  ax.set_ylabel("tokens the server has written", color=MUTED, fontsize=9.5)
  ax.legend(
      loc="upper left",
      bbox_to_anchor=(0.0, 0.9),
      frameon=False,
      fontsize=9.5,
      labelcolor=INK)
  _title(
      ax, "A row is the difference of two readings of a counter that only "
      "rises",
      "the rows of a job add up to what its server wrote; a counter lower "
      "than the reading before is a server that started again")
  fig.subplots_adjust(left=0.11, right=0.97, top=0.82, bottom=0.13)
  _save(fig, "windows")


# --- tables, palette, main ----------------------------------------------------

TABLES = {
    "overhead": overhead_table,
    "fit": fit_table,
    "closing": closing_table,
    "quantile": quantile_table,
}


def write_doc() -> None:
  """Puts each table between its `<!-- name:begin -->` and `<!-- name:end -->`
    markers in the design document."""
  text = DOC.read_text(encoding="utf-8")
  for name, table in TABLES.items():
    begin, end = f"<!-- {name}:begin -->", f"<!-- {name}:end -->"
    if begin not in text:
      continue
    head, rest = text.split(begin, 1)
    _, tail = rest.split(end, 1)
    text = f"{head}{begin}\n{table()}\n{end}{tail}"
  DOC.write_text(text, encoding="utf-8")
  print(f"wrote the tables of {DOC.name}")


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


# The hues one figure sets side by side: the two arms of the comparison, the
# two parts of a launch's bar, and the two kinds of reading. Each pair is
# also told apart by position, shape or a written label.
_TOUCHING = ((BLUE, AQUA), (BLUE, ORANGE))


def _check_palette():
  de, first, second = min(
      (100 * math.dist(_srgb_to_oklab(first), _srgb_to_oklab(second)), first,
       second) for first, second in _TOUCHING)
  flag = "ok" if de >= CVD_FLOOR else "FAIL"
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}): worst "
        f"touching pair {first} vs {second} dE = {de:5.1f}  {flag}")
  if de < CVD_FLOOR:
    raise SystemExit("palette separation below floor")


FIGURES = {
    "overhead": fig_overhead,
    "fit-curve": fig_fit_curve,
    "closing-reading": fig_closing_reading,
    "quantile": fig_quantile,
    "timeline": fig_timeline,
    "windows": fig_windows,
}


def main() -> None:
  if "--table" in sys.argv[1:]:
    print("\n\n".join(table() for table in TABLES.values()))
    return
  if "--doc" in sys.argv[1:]:
    write_doc()
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  for name, draw in FIGURES.items():
    draw()
    print(f"wrote {ASSETS / f'fine-tuning-telemetry-{name}.png'}")


if __name__ == "__main__":
  main()
