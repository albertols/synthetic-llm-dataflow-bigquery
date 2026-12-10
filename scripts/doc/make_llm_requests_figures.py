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
"""Regenerate the figures of "what b1_rag asks the model" (design 2026-12-04).

    uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py
    uv run --no-sync python3 scripts/doc/make_llm_requests_figures.py --table

Writes, under docs/designs/assets/, one figure per claim:

  llm-requests-one-column.png
      Wider rounds fill a pool in fewer round trips and less time, and the
      KV cache is what they spend; a sized ladder gets most of the time for
      three quarters of the cache.
  llm-requests-asked.png
      A fixed wide round over-asks in its last round; a sized ladder asks
      for what the pool needs.
  llm-requests-four-columns.png
      Four ladders of eighteen lists over-commit the cache: requests are
      preempted and no time is gained. An allowance shared between the
      ladders does not, and neither does the same allowance on a server
      that loaded the text model alone.
  llm-requests-yield.png
      The yield belongs to the column: seven values kept in ten for product
      titles, one in ten for family names.
  llm-requests-variety.png
      A pool filled in one round is less varied: every value comes from the
      first sampling level.
  llm-requests-pool-and-row.png
      A pooled title agrees with its row's department on one row in two,
      and never with its brand.
  llm-requests-row-structure.png
      On a table with an order no search finds, the coupled draw keeps it
      on all but one row in ten thousand, and the model's proposals add
      nothing to that.

  llm-requests-round-sizing.png   (concept: no measured number)
      Four lists a round need more rounds the lower the yield; rounds sized
      from what is missing need two or three at any yield.

`--table` prints the same numbers as the markdown tables the design document
carries, so those are generated too, not typed.

Every number is in `MEASURED`, read off the runs named there
(`scripts/local/pool_ladder.py` results under `runs/local_pool_ladder/`,
`scripts/local/loop.py` sweeps under `runs/local_loop/_sweeps/`; local and
gitignored). A later run is a one-place edit: replace its entry and run this
script again.

Palette matches the design-doc asset set: BLUE = what is kept or the source,
ORANGE = what is lost or a defect, AQUA = the sized ladder. The OKLab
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

# The ladder's own rule (`_round_lists`): the concept figure draws what the
# engine computes, not a restatement of it.
from sdfb_core.config.model import DEFAULT_CONFIG
from sdfb_core.engines.b1_rag.engine import _round_lists  # pylint: disable=protected-access

ASSETS = Path(__file__).resolve().parents[2] / "docs" / "designs" / "assets"

BLUE, ORANGE, AQUA, PURPLE = "#2a78d6", "#eb6834", "#1baf7a", "#7a3fd1"
INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
SOFT = "#c9d3de"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045


class Build(NamedTuple):
  """One column's cold pool build (`freetext_pool_built`), and the pool."""
  rounds: int
  widest: int  # the most lists one round asked
  seconds: float
  asked: int
  kept: int  # `llm_values`: new, in format, not a source value
  copies: int  # rejected as source values
  rejected: int  # rejected by the format gate
  topup: int  # values the shape fallback added when the model fell short
  distinct_2: float | None  # distinct word pairs over all word pairs


class Server(NamedTuple):
  """The model server while a launch built its pools (`/metrics`)."""
  sequences: int  # peak completions running
  kv_peak: float
  waiting: int  # peak requests waiting
  preemptions: int
  launch_seconds: float


# --- MEASURED (the only place these numbers are typed) -----------------------
# 2026-12-04, Apple M6 / 32 GB, vllm-metal (vLLM 0.34.0), generator 0.8.0 on
# branch feat/b1-llm-interactions, clean trees. Every pool has a target of
# 512 values, 32 a list (`free_text.pool_values_per_call`). The commits are
# named as this branch has them; the local run records name the same trees
# by the ids they had before the branch was rebased for its first push.
#
# One column: `thelook_text.catalog`, `name`, Gemma 4 E4B.
#   pool_ladder.py --table catalog --lists 4,12,18,25 \
#       --model models/gemma-4-e4b-it/v1                     (643bdd8)
#   pool_ladder.py --table catalog --lists 4 --fresh \
#       --set free_text.pool_max_sequences=25 --model …      (6a639b0)
# `distinct_2` of the fixed 12, 18 and 25 was computed from the same stored
# pools after the runs (the probe of that commit read back only the default
# setting's pool; fixed in 0afa4f3).
MODEL = "Gemma 4 E4B"
TARGET = 512
ROWS_PER_SEED = 5_000
# Below this share a bar's label gives the count of rows, not a percentage.
ONE_IN_A_THOUSAND = 0.001
ONE_COLUMN: dict[str, tuple[Build, Server]] = {
    "4 lists a round": (Build(6, 4, 227.3, 768, 553, 0, 178, 0,
                              0.742), Server(4, 0.20, 0, 0, 279.7)),
    "12 lists": (Build(3, 12, 154.9, 1152, 705, 0, 370, 0,
                       0.619), Server(12, 0.49, 0, 0, 232.2)),
    "18 lists": (Build(2, 18, 143.5, 1152, 732, 0, 374, 0,
                       0.563), Server(18, 0.72, 0, 0, 270.9)),
    "25 lists": (Build(1, 25, 117.3, 800, 579, 0, 206, 0,
                       0.544), Server(25, 0.99, 0, 0, 290.7)),
    "sized, at most 25": (Build(2, 20, 121.1, 768, 564, 0, 156, 0,
                                0.551), Server(20, 0.72, 1, 0, 141.7)),
}
SIZED = "sized, at most 25"
# The same column on a second model, Qwen 2.5 7B Instruct (ac6ce50):
#   pool_ladder.py --table catalog --lists 4 --fresh \
#       --model models/qwen-2.5-7b-instruct/v1
#   pool_ladder.py --table catalog --lists 4 \
#       --set free_text.pool_max_sequences=25 --model …
# The fixed ladder's pool holds 343 values of the model and 169 of the shape
# fallback, whose made-up words count as variety: QWEN_OWN_DISTINCT_2 is the
# reading over the model's 343 alone.
SECOND_MODEL = "Qwen 2.5 7B"
SECOND_COLUMN: dict[str, tuple[Build, Server]] = {
    "4 lists a round": (Build(8, 4, 898.2, 1024, 343, 0, 221, 169,
                              0.776), Server(4, 0.07, 4, 0, 916.8)),
    "sized, at most 25": (Build(1, 20, 72.9, 640, 572, 0, 15, 0,
                                0.339), Server(20, 0.16, 0, 0, 101.2)),
}
QWEN_OWN_DISTINCT_2 = 0.754
# Four columns at once: `thelook_text.people`, Gemma 4 E4B (6a639b0; the
# last one ceeb19f).
#   pool_ladder.py --table people --lists 4,18 --fresh --model …
#   pool_ladder.py --table people --lists 4 \
#       --set free_text.pool_max_sequences=72 --model …
#   pool_ladder.py --table people --lists 4 --fresh \
#       --set free_text.pool_max_sequences=24 --model …
# and, with the server started with `--server_args language-model-only`
# (ac6ce50), the allowance of 72 again:
#   pool_ladder.py --table people --lists 4 --fresh \
#       --set free_text.pool_max_sequences=72 --model …
# `waiting` is the peak of `vllm:num_requests_waiting` over one-second
# samples. It also catches the instant a wide round arrives and is admitted
# (the 72 of the last run, with a quarter of the cache in use and nothing
# preempted), so it is printed and not drawn: preemptions and cache usage
# are what say a cache was over-committed.
FOUR_COLUMNS: dict[str, tuple[dict[str, Build], Server]] = {
    "4 lists a round": ({
        "city": Build(7, 4, 150.3, 896, 544, 43, 14, 0, None),
        "street_address": Build(8, 4, 312.7, 1024, 392, 0, 543, 120, None),
        "first_name": Build(8, 4, 173.4, 1024, 387, 232, 3, 125, None),
        "last_name": Build(8, 4, 154.8, 1024, 98, 765, 2, 414, None),
    }, Server(16, 0.33, 0, 0, 340.1)),
    "18 lists": ({
        "city": Build(3, 18, 212.2, 1728, 681, 135, 14, 0, None),
        "street_address": Build(3, 18, 292.2, 1728, 589, 1, 989, 0, None),
        "first_name": Build(3, 18, 208.9, 1728, 425, 361, 0, 87, None),
        "last_name": Build(3, 18, 195.2, 1728, 144, 1351, 0, 368, None),
    }, Server(72, 1.00, 25, 39, 337.5)),
    "sized, at most 72": ({
        "city": Build(3, 18, 197.7, 1472, 544, 123, 5, 0, None),
        "street_address": Build(3, 18, 279.6, 1536, 526, 0, 867, 0, None),
        "first_name": Build(3, 18, 223.1, 1728, 454, 346, 2, 58, None),
        "last_name": Build(3, 18, 211.4, 1728, 163, 1425, 1, 349, None),
    }, Server(72, 1.00, 27, 30, 345.4)),
    "sized, at most 24": ({
        "city": Build(5, 6, 138.7, 960, 517, 53, 6, 0, None),
        "street_address": Build(6, 6, 259.9, 1152, 411, 1, 642, 101, None),
        "first_name": Build(6, 6, 162.8, 1152, 393, 193, 0, 119, None),
        "last_name": Build(6, 6, 141.3, 1152, 124, 812, 0, 388, None),
    }, Server(24, 0.435, 0, 0, 285.4)),
    "sized, at most 72, text-only server": ({
        "city": Build(3, 18, 195.9, 1280, 541, 75, 6, 0, None),
        "street_address": Build(3, 18, 266.2, 1408, 518, 1, 762, 0, None),
        "first_name": Build(3, 18, 199.5, 1728, 453, 345, 1, 59, None),
        "last_name": Build(3, 18, 186.3, 1728, 150, 1368, 1, 362, None),
    }, Server(72, 0.233, 72, 0, 290.8)),
}
# A pooled column against its row: `catalog`, 5,000 rows landed from the
# Gemma pool with the product's defaults (loop run
# 20261204T015808Z-catalog-b1_rag-gemma-lists4), against the 29,120 source
# rows. Shares of rows: the title names an audience ("Men's", "Women's");
# of those, the audience is the row's `department`; the title starts with
# the row's `brand`.
POOL_AND_ROW = {
    "names an audience": (0.620, 1.000),
    "…and it is the row's department": (0.997, 0.497),
    "starts with the row's brand": (0.805, 0.000),
}


# The row structure on `catalog` (5,000 rows, five seeds each, seeds 1 to 5,
# Gemma 4 E4B, a clean tree at ceeb19f): mean and sample standard deviation
# of the share of rows whose `cost` is above their `retail_price`, and the
# rank-dependent pairs lost of those dependent in the source.
#   loop.py sweep --table catalog --source_dataset thelook_text \
#       --num_rows 5000 --seeds 5 [--config …] -- --model_uri=…
# with no config (sweep 20261204T025926Z-catalog-b1_rag-catalog-indep),
# config/generator.local.coupled.example.yaml (…T030813Z…-catalog-coupled)
# and the same file with `generation.row_structure_llm: 'on'`
# (…T031924Z…-catalog-coupled-llm).
class Structure(NamedTuple):
  """One sweep of a row-structure setting on `catalog`."""
  broken: float  # rows with cost above retail price, mean of the seeds
  broken_sd: float
  lost: float  # rank-dependent pairs lost, mean
  dependent: int  # of this many dependent in the source
  auc: float  # table.detection_auc, mean


ROW_STRUCTURE: dict[str, Structure] = {
    "independent":
        Structure(0.27168, 0.00493, 1, 1, 0.9991),
    "coupled":
        Structure(0.00008, 0.00011, 0, 1, 0.9965),
    "coupled, with the model's proposals":
        Structure(0.00008, 0.00011, 0, 1, 0.9971),
}
# What the model proposed for `catalog` in that last sweep (one request of
# four answers, stored with the pools): candidates, and how many of them the
# reference rows bore out. All three named the key as what fixes another
# column; none named the order between the two amounts, which both of their
# descriptions state.
PROPOSED, PROPOSED_KEPT = 3, 0
# The same request on Qwen 2.5 7B (one loop run, seed 1, ac6ce50;
# …-catalog-b1_rag-qwen-coupled-llm): one candidate, naming the two amounts
# but as a value that fixes another, not as an order. Not borne out either;
# the run breaks the order on the row the coupled sweep's seed 1 does.
PROPOSED_SECOND, PROPOSED_SECOND_KEPT = 1, 0
# Of the 5,000 rows of each seed, the rows that break the order: the same in
# the two coupled sweeps, seed for seed.
BROKEN_ROWS_PER_SEED = (1, 0, 1, 0, 0)


# The server's start, Gemma 4 E4B, without the flag (how the client started
# it when this was measured) and with
# `language-model-only` (`serve_llm.py --model … [--server_args …]`, the
# weights in the page cache, a clean tree at ac6ce50): seconds from the
# command to `/v1/models` answering, the image and audio towers the log says
# were loaded (MiB; None: not loaded) and the KV-cache blocks set aside. One
# start without the flag is left out: the timing script lost track of it.
class Start(NamedTuple):
  """The starts of the local server under one command line."""
  ready_s: tuple[float, ...]
  towers_mib: float | None
  kv_blocks: tuple[int, ...]
  kv_gib: tuple[float, float]  # the smallest and the largest set aside


STARTUP: dict[str, Start] = {
    "without the flag":
        Start((30.9, 28.5, 27.5, 27.4), 911.9, (543, 578, 537, 537),
              (0.46, 0.49)),
    "with `language-model-only`":
        Start((17.1, 17.1, 16.9, 16.0, 15.8), None,
              (3110, 3110, 3110, 3110, 3110), (2.66, 2.66)),
}
TOWER_PARAMETERS = 478_088_384

# --- CONCEPT (no measured number; the engine's own rule, nothing random) -----
# How many rounds a ladder needs to fill a pool of 512 when every list keeps
# the same share of its 32 values: with four lists a round, and with rounds
# sized by `_round_lists` under a cap of 25 lists. The yields span what was
# measured on the five columns here (0.10 to 0.72) and on to nine kept in
# ten.
# Retrieval. Its one job in `b1_rag` is to choose the eight examples that
# seed a pool prompt (`rag.rag_top_k`), among the column's values, by
# embedder and by `--pool_seed_strategy`.
#
# RETRIEVAL: cold pool builds of `catalog.name` (Gemma 4 E4B, rounds of four
# lists, pool 512; a clean tree at e693755;
# `runs/local_pool_ladder/20261204T1[3-6]…-catalog-rag-*`), one tuple a
# build: (rounds, values asked, values kept, distinct-2 of the pool). The
# machine was running other work, so seconds are not kept.
HASHING, BGE = "hashing", "bge-small"
RETRIEVAL: dict[tuple[str, str], tuple[tuple[int, int, int, float], ...]] = {
    (HASHING, "centroid"): (
        (7, 896, 581, 0.73), (7, 896, 552, 0.73), (6, 768, 542, 0.72)),
    (HASHING, "kcenter"): (
        (6, 768, 626, 0.69), (6, 768, 626, 0.65), (5, 640, 547, 0.65)),
    (HASHING, "kcenter_rotate"): ((6, 768, 526, 0.68),),
    (BGE, "centroid"): (
        (6, 768, 532, 0.66), (8, 1024, 559, 0.70), (6, 768, 521, 0.68)),
    (BGE, "kcenter"): (
        (5, 640, 538, 0.68), (5, 640, 531, 0.65), (5, 640, 533, 0.68)),
    (BGE, "kcenter_rotate"): ((6, 768, 524, 0.72),),
}
# SEEDS_PICKED: `pool_ladder.py --table catalog --seeds --group_by category`
# at d191596, no model: per strategy, the seeds the two embedders have in
# common (of 8), then for each embedder the mean cosine between its seeds in
# the real embedder's space and the categories they span, of the 26 the
# 1,022 names fall in.
SEEDS_PICKED: dict[str, tuple[int, tuple[float, int], tuple[float, int]]] = {
    "centroid": (0, (0.618, 5), (0.660, 7)),
    "kcenter": (0, (0.523, 7), (0.398, 5)),
    "kcenter_rotate": (1, (0.523, 8), (0.386, 8)),
}
# The four `people` columns at `centroid`, one cold build per embedder
# (`…-people-rag-hash-centroid`, `…-people-rag-bge-centroid`): the yield.
PEOPLE_YIELD: dict[str, tuple[float, float]] = {
    "city": (0.67, 0.63),
    "street_address": (0.38, 0.29),
    "first_name": (0.34, 0.31),
    "last_name": (0.12, 0.06),
}
# Seconds to embed the 1,024 row documents on CPU, per setup of a cold
# launch (four launches, two setups each), and to read them back from the
# chunk store in a warm one (`b1_embed_done`, `b1_chunks_reused`).
EMBED_SECONDS = (6.0, 6.5, 6.3, 6.0, 5.9, 6.5, 5.7, 5.9)
REUSE_SECONDS = 2.3
# Readings of the evaluator that differ at all between the two embedders,
# of those it takes (loop runs `…-rag-hash` and `…-rag-bge`, seed 1), and
# the largest difference in the overall score.
EVALUATOR_DIFFERS = {"catalog": (7, 77, 0.0003), "people": (7, 83, 0.0014)}

CONCEPT_YIELDS = [y / 100 for y in range(10, 91)]
CONCEPT_CAP = 25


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


def _rounds(count: int) -> str:
  return "1 round" if count == 1 else f"{count} rounds"


def _save(fig, name: str) -> None:
  fig.savefig(ASSETS / f"llm-requests-{name}.png", dpi=170, facecolor=SURFACE)
  plt.close(fig)


def _hbars(ax, labels, values, colors, texts):
  """Horizontal bars, first label on top, each with its value written."""
  rows = range(len(labels))
  ax.barh(rows, values, color=colors, height=0.56)
  ax.set_yticks(list(rows), labels, color=INK, fontsize=10)
  ax.invert_yaxis()
  top = max(values)
  ax.set_xlim(0, top * 1.3)
  for row, (value, text) in enumerate(zip(values, texts, strict=True)):
    ax.text(
        value + top * 0.015, row, text, va="center", color=INK, fontsize=9.5)


def fig_one_column():
  labels = list(ONE_COLUMN)
  colors = [AQUA if label == SIZED else BLUE for label in labels]
  fig, (left, right) = plt.subplots(
      1, 2, figsize=(11.6, 3.9), gridspec_kw={"wspace": 0.55})
  _style(left)
  _hbars(left, labels, [b.seconds for b, _ in ONE_COLUMN.values()], colors, [
      f"{b.seconds:.0f} s · {_rounds(b.rounds)}"
      for b, _ in ONE_COLUMN.values()
  ])
  left.set_xlabel("seconds to fill the pool", color=MUTED, fontsize=9.5)
  _title(left, "Fewer, wider rounds fill the pool sooner",
         f"one column, a pool of {TARGET}, {MODEL} on a laptop")
  _style(right)
  _hbars(right, labels, [100 * s.kv_peak for _, s in ONE_COLUMN.values()],
         colors, [
             f"{s.kv_peak:.0%} · {s.sequences} at once"
             for _, s in ONE_COLUMN.values()
         ])
  right.set_xlabel("peak KV-cache usage, %", color=MUTED, fontsize=9.5)
  _title(right, "The KV cache is what they spend",
         "the server's own metric, sampled once a second")
  fig.subplots_adjust(left=0.13, right=0.97, top=0.8, bottom=0.16)
  _save(fig, "one-column")


def fig_asked():
  labels = list(ONE_COLUMN)
  fig, ax = plt.subplots(figsize=(8.6, 3.9))
  _style(ax)
  rows = range(len(labels))
  asked = [b.asked for b, _ in ONE_COLUMN.values()]
  kept = [b.kept for b, _ in ONE_COLUMN.values()]
  ax.barh(
      rows,
      asked,
      color=SOFT,
      height=0.56,
      label="asked and not kept",
      zorder=2)
  ax.barh(
      rows,
      kept,
      color=[AQUA if label == SIZED else BLUE for label in labels],
      height=0.56,
      label="kept",
      zorder=3)
  ax.axvline(TARGET, color=INK, linewidth=1.0, linestyle=(0, (4, 3)), zorder=4)
  ax.set_yticks(list(rows), labels, color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, max(asked) * 1.25)
  for row, (a, k) in enumerate(zip(asked, kept, strict=True)):
    ax.text(
        a + 14,
        row,
        f"{a:,} asked · {k} kept",
        va="center",
        color=INK,
        fontsize=9.5)
  ax.set_xlabel("values", color=MUTED, fontsize=9.5)
  _title(
      ax, "A fixed wide round over-asks in its last round",
      f"values asked of the model and values kept; dashed, the pool: {TARGET}")
  fig.subplots_adjust(left=0.2, right=0.97, top=0.8, bottom=0.16)
  _save(fig, "asked")


def fig_four_columns():
  labels = list(FOUR_COLUMNS)
  servers = [server for _, server in FOUR_COLUMNS.values()]
  colors = [AQUA if label.startswith("sized") else BLUE for label in labels]
  fig, axes = plt.subplots(
      1, 3, figsize=(13.8, 4.3), gridspec_kw={"wspace": 0.36})
  panels = (
      ("The KV cache", [100 * s.kv_peak for s in servers],
       [f"{s.kv_peak:.0%} · {s.sequences} at once" for s in servers
       ], "peak KV-cache usage, %"),
      ("Preempted", [s.preemptions for s in servers],
       [f"{s.preemptions}" for s in servers], "requests preempted"),
      ("Seconds, four pools", [s.launch_seconds for s in servers],
       [f"{s.launch_seconds:.0f} s" for s in servers], "launch seconds"),
  )
  for ax, (title, values, texts, xlabel) in zip(axes, panels, strict=True):
    _style(ax)
    _hbars(ax, labels, values, colors, texts)
    ax.set_xlabel(xlabel, color=MUTED, fontsize=9.5)
    _title(ax, title)
  for ax in axes[1:]:
    ax.set_yticklabels([])
  fig.subplots_adjust(left=0.2, right=0.98, top=0.88, bottom=0.14)
  _save(fig, "four-columns")


def _yield_rows() -> list[tuple[str, Build]]:
  """The five columns at four lists a round, best yield first."""
  rows = [("catalog · name", ONE_COLUMN["4 lists a round"][0])]
  rows += [(f"people · {column}", build)
           for column, build in FOUR_COLUMNS["4 lists a round"][0].items()]
  return sorted(rows, key=lambda row: -row[1].kept / row[1].asked)


def fig_yield():
  rows = _yield_rows()
  fig, ax = plt.subplots(figsize=(9.6, 3.9))
  _style(ax)
  parts = (
      ("kept", BLUE, lambda b: b.kept),
      ("a source value", ORANGE, lambda b: b.copies),
      ("off the column's format", PURPLE, lambda b: b.rejected),
      ("a repeat, or not parsed", SOFT,
       lambda b: b.asked - b.kept - b.copies - b.rejected),
  )
  left = [0.0] * len(rows)
  for name, color, part in parts:
    shares = [part(build) / build.asked for _, build in rows]
    ax.barh(
        range(len(rows)),
        shares,
        left=left,
        color=color,
        height=0.56,
        label=name,
        edgecolor=SURFACE,
        linewidth=1.5)
    left = [a + b for a, b in zip(left, shares, strict=True)]
  ax.set_yticks(
      range(len(rows)), [label for label, _ in rows], color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, 1.18)
  ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0],
                ["0", "25 %", "50 %", "75 %", "100 %"])
  for row, (_, build) in enumerate(rows):
    ax.text(
        1.015,
        row,
        f"yield {build.kept / build.asked:.2f}",
        va="center",
        color=INK,
        fontsize=9.5)
  ax.set_xlabel("share of the values asked for", color=MUTED, fontsize=9.5)
  _title(ax, "The yield belongs to the column",
         f"what became of the values asked for, four lists a round, {MODEL}")
  ax.legend(
      loc="upper center",
      bbox_to_anchor=(0.45, -0.2),
      ncol=4,
      frameon=False,
      fontsize=9.5,
      labelcolor=INK)
  fig.subplots_adjust(left=0.2, right=0.97, top=0.8, bottom=0.27)
  _save(fig, "yield")


def fig_variety():
  labels = list(ONE_COLUMN)
  values = [b.distinct_2 or 0.0 for b, _ in ONE_COLUMN.values()]
  fig, ax = plt.subplots(figsize=(8.6, 3.7))
  _style(ax)
  _hbars(ax, labels, values,
         [AQUA if label == SIZED else BLUE for label in labels], [
             f"{value:.2f} · {_rounds(b.rounds)}"
             for value, (b, _) in zip(values, ONE_COLUMN.values(), strict=True)
         ])
  ax.set_xlabel(
      "distinct word pairs over all word pairs of the pool",
      color=MUTED,
      fontsize=9.5)
  _title(ax, "A pool filled in fewer rounds is less varied",
         "every round after the first samples at a higher temperature")
  fig.subplots_adjust(left=0.2, right=0.97, top=0.8, bottom=0.17)
  _save(fig, "variety")


def fig_pool_and_row():
  labels = list(POOL_AND_ROW)
  fig, ax = plt.subplots(figsize=(8.8, 3.5))
  _style(ax)
  height = 0.34
  for offset, index, color, name in ((-height / 2, 0, BLUE, "source"),
                                     (height / 2, 1, ORANGE, "landed")):
    values = [100 * POOL_AND_ROW[label][index] for label in labels]
    rows = [row + offset for row in range(len(labels))]
    ax.barh(rows, values, color=color, height=height - 0.04, label=name)
    for row, value in zip(rows, values, strict=True):
      ax.text(
          value + 1.5,
          row,
          f"{value:.1f} %",
          va="center",
          color=INK,
          fontsize=9.5)
  ax.set_yticks(range(len(labels)), labels, color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_xlim(0, 122)
  ax.set_xlabel("share of rows, %", color=MUTED, fontsize=9.5)
  _title(ax, "A pooled title does not know its row",
         "the product title against two other columns of the same row")
  ax.legend(
      loc="lower right", frameon=False, fontsize=9.5, labelcolor=INK, ncol=2)
  fig.subplots_adjust(left=0.3, right=0.97, top=0.8, bottom=0.18)
  _save(fig, "pool-and-row")


def fig_row_structure():
  labels = list(ROW_STRUCTURE)
  means = [100 * setting.broken for setting in ROW_STRUCTURE.values()]
  fig, ax = plt.subplots(figsize=(9.4, 3.3))
  _style(ax)
  _hbars(ax, labels, means, [ORANGE, BLUE, AQUA], [
      f"{setting.broken:.2%} ± {100 * setting.broken_sd:.2f}"
      if setting.broken > ONE_IN_A_THOUSAND else f"{setting.broken:.3%} "
      f"(at most 1 row in {ROWS_PER_SEED:,})"
      for setting in ROW_STRUCTURE.values()
  ])
  ax.set_xlim(0, max(means) * 1.45)
  ax.set_xlabel(
      "rows whose cost is above their retail price, %",
      color=MUTED,
      fontsize=9.5)
  _title(ax, "Coupled keeps the order; the proposals add nothing to it",
         "five seeds each; the source breaks it on no row")
  fig.subplots_adjust(left=0.33, right=0.97, top=0.78, bottom=0.2)
  _save(fig, "row-structure")


def _rounds_needed(share: float, cap: int | None) -> int:
  """Rounds until a pool of `TARGET` is full when every list keeps `share`
    of its values: the ladder's own sizing, without its budget."""
  per_list = DEFAULT_CONFIG.free_text.pool_values_per_call
  base = DEFAULT_CONFIG.free_text.pool_parallel_choices
  kept, asked, rounds = 0.0, 0, 0
  while kept < TARGET:
    lists = _round_lists(
        math.ceil(TARGET - kept), per_list, round(kept), asked, base, cap)
    asked += lists * per_list
    kept += lists * per_list * share
    rounds += 1
  return rounds


def fig_round_sizing():
  fig, ax = plt.subplots(figsize=(8.8, 3.9))
  _style(ax, axis="y")
  for cap, color, name in ((None, BLUE, "four lists every round"),
                           (CONCEPT_CAP, AQUA,
                            f"sized, at most {CONCEPT_CAP} lists")):
    ax.step(
        CONCEPT_YIELDS, [_rounds_needed(y, cap) for y in CONCEPT_YIELDS],
        where="mid",
        color=color,
        linewidth=2.2,
        label=name)
  ax.set_xlabel(
      "yield: values kept over values asked for", color=MUTED, fontsize=9.5)
  ax.set_ylabel(f"rounds to fill a pool of {TARGET}", color=MUTED, fontsize=9.5)
  ax.set_ylim(0, None)
  _title(ax, "Rounds follow the yield only when they are fixed",
         "the ladder's own rule, every list keeping the same share")
  ax.legend(loc="upper right", frameon=False, fontsize=9.5, labelcolor=INK)
  fig.subplots_adjust(left=0.1, right=0.97, top=0.8, bottom=0.16)
  _save(fig, "round-sizing")


def _yields(builds: tuple[tuple[int, int, int, float], ...]) -> list[float]:
  return [kept / asked for _, asked, kept, _ in builds]


def fig_retrieval():
  """Every cold build's yield, by who chose the seeds and how."""
  strategies = ("centroid", "kcenter", "kcenter_rotate")
  fig, ax = plt.subplots(figsize=(8.6, 3.6))
  _style(ax)
  for row, strategy in enumerate(strategies):
    for embedder, color, marker, offset in ((HASHING, BLUE, "o", -0.14),
                                            (BGE, AQUA, "D", 0.14)):
      values = _yields(RETRIEVAL[(embedder, strategy)])
      # Builds of one cell sit a little apart, so that two with the same
      # yield are two dots.
      rows = [
          row + offset + 0.09 * (index - (len(values) - 1) / 2)
          for index in range(len(values))
      ]
      ax.scatter(
          values,
          rows,
          s=70,
          color=color,
          marker=marker,
          edgecolor=SURFACE,
          linewidth=1.5,
          zorder=3,
          label=embedder if row == 0 else None)
  ax.set_yticks(range(len(strategies)), strategies, color=INK, fontsize=10)
  ax.invert_yaxis()
  ax.set_ylim(len(strategies) - 0.5, -0.6)
  ax.set_xlim(0.45, 0.95)
  ax.set_xlabel(
      "yield: values kept over values asked, one dot a cold build",
      color=MUTED,
      fontsize=9.5)
  ax.legend(
      title="seeds chosen by",
      frameon=False,
      fontsize=9.5,
      title_fontsize=9.5,
      loc="lower right",
      labelcolor=INK)
  _title(ax, "How the seeds are chosen shows; who chooses them does not",
         f"catalog.name, {MODEL}, rounds of four lists, a pool of {TARGET}")
  fig.subplots_adjust(left=0.17, right=0.97, top=0.8, bottom=0.17)
  _save(fig, "retrieval")


def retrieval_table() -> str:
  """Per embedder and strategy: the builds, their yields and variety."""
  lines = [
      "| seeds chosen by | strategy | cold builds | rounds | yield | "
      "distinct-2 |",
      "|---|---|---:|---|---|---|",
  ]
  for (embedder, strategy), builds in RETRIEVAL.items():
    rounds = ", ".join(str(b[0]) for b in builds)
    yields = ", ".join(f"{value:.2f}" for value in _yields(builds))
    variety = ", ".join(f"{b[3]:.2f}" for b in builds)
    lines.append(f"| {embedder} | `{strategy}` | {len(builds)} | {rounds} | "
                 f"{yields} | {variety} |")
  return "\n".join(lines)


def seeds_table() -> str:
  """Per strategy: what the two embedders pick, without the model."""
  lines = [
      "| strategy | seeds in common, of 8 | mean cosine between the seeds: "
      "hashing | bge-small | categories spanned, of 26: hashing | bge-small |",
      "|---|---:|---:|---:|---:|---:|",
  ]
  for strategy, picked in SEEDS_PICKED.items():
    common, by_hashing, by_bge = picked
    lines.append(f"| `{strategy}` | {common} | {by_hashing[0]:.2f} | "
                 f"{by_bge[0]:.2f} | {by_hashing[1]} | {by_bge[1]} |")
  embed = _median(EMBED_SECONDS)
  people = "; ".join(
      f"`{column}` {a:.2f} and {b:.2f}" for column, (a,
                                                     b) in PEOPLE_YIELD.items())
  differs = "; ".join(
      f"`{table}` {n} of {total} readings differ, the overall score by "
      f"{delta:.4f}" for table, (n, total, delta) in EVALUATOR_DIFFERS.items())
  return "\n".join(lines) + (
      f"\n\nYield on the four `people` columns at `centroid`, hashing and "
      f"bge-small: {people}. What the evaluator reads of the rows that "
      f"landed: {differs}. Embedding the 1,024 row documents on CPU: "
      f"{embed:.1f} s (median of {len(EMBED_SECONDS)} setups); reading them "
      f"back from the chunk store in a warm launch: {REUSE_SECONDS} s.")


def one_column_table() -> str:
  """The one-column measurements as the table the design document carries."""
  lines = [
      "| a round asks | rounds | seconds | asked | kept | yield | peak KV "
      "cache | waiting | preempted | distinct-2 |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for label, (b, s) in ONE_COLUMN.items():
    lines.append(f"| {label} | {b.rounds} | {b.seconds:.0f} | {b.asked:,} | "
                 f"{b.kept} | {b.kept / b.asked:.2f} | {s.kv_peak:.0%} | "
                 f"{s.waiting} | {s.preemptions} | {b.distinct_2:.2f} |")
  return "\n".join(lines)


def second_model_table() -> str:
  """The one-column measurement on the second model."""
  lines = [
      "| a round asks | rounds | seconds | asked | kept | yield | from the "
      "shape fallback | peak KV cache | distinct-2 |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for label, (b, s) in SECOND_COLUMN.items():
    lines.append(f"| {label} | {b.rounds} | {b.seconds:.0f} | {b.asked:,} | "
                 f"{b.kept} | {b.kept / b.asked:.2f} | {b.topup} | "
                 f"{s.kv_peak:.0%} | {b.distinct_2:.2f} |")
  fixed = SECOND_COLUMN["4 lists a round"][0]
  lines += [
      "",
      f"{SECOND_MODEL}. Distinct-2 over the {fixed.kept} values of the fixed "
      f"ladder's pool that the model wrote: {QWEN_OWN_DISTINCT_2:.2f}."
  ]
  return "\n".join(lines)


def four_columns_table() -> str:
  """The four-column measurements, one line per setting."""
  lines = [
      "| a round asks | sequences at once | peak KV cache | waiting (peak) "
      "| preempted | rounds per column | seconds, four pools | values from "
      "the shape fallback |",
      "|---|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for label, (columns, s) in FOUR_COLUMNS.items():
    rounds = sorted({b.rounds for b in columns.values()})
    span = (f"{rounds[0]}"
            if len(rounds) == 1 else f"{rounds[0]} to {rounds[-1]}")
    lines.append(f"| {label} | {s.sequences} | {s.kv_peak:.0%} | {s.waiting} "
                 f"| {s.preemptions} | {span} | {s.launch_seconds:.0f} | "
                 f"{sum(b.topup for b in columns.values())} of "
                 f"{TARGET * len(columns):,} |")
  return "\n".join(lines)


def yield_table() -> str:
  """Per column at four lists a round: what became of the values asked."""
  lines = [
      "| column | asked | kept | a source value | off the format | yield | "
      "from the shape fallback |",
      "|---|---:|---:|---:|---:|---:|---:|",
  ]
  for label, b in _yield_rows():
    column = label.replace(" · ", ".")
    lines.append(f"| `{column}` | {b.asked:,} | {b.kept} | "
                 f"{b.copies} | {b.rejected} | {b.kept / b.asked:.2f} | "
                 f"{b.topup} |")
  return "\n".join(lines)


def row_structure_table() -> str:
  """The three sweeps on `catalog`."""
  lines = [
      "| row structure | rows with cost above retail price | rank-dependent "
      "pairs lost | `table.detection_auc` |",
      "|---|---:|---:|---:|",
  ]
  for label, setting in ROW_STRUCTURE.items():
    lines.append(f"| {label} | {setting.broken:.3%} ± "
                 f"{100 * setting.broken_sd:.3f} | {setting.lost:g} of "
                 f"{setting.dependent} | {setting.auc:.4f} |")
  per_seed = ", ".join(str(rows) for rows in BROKEN_ROWS_PER_SEED)
  lines += [
      "", f"Rows that break the order, of {ROWS_PER_SEED:,}, seed by seed, in "
      f"both coupled sweeps: {per_seed}. The model proposed {PROPOSED} "
      f"relations; the reference rows bore out {PROPOSED_KEPT}. "
      f"{SECOND_MODEL}, asked the same, proposed {PROPOSED_SECOND}; the "
      f"reference rows bore out {PROPOSED_SECOND_KEPT}."
  ]
  return "\n".join(lines)


def _median(values: tuple[float, ...]) -> float:
  ordered = sorted(values)
  middle = len(ordered) // 2
  if len(ordered) % 2:
    return ordered[middle]
  return (ordered[middle - 1] + ordered[middle]) / 2


def startup_table() -> str:
  """The server's start with and without the text-only flag."""
  labels = list(STARTUP)
  starts = list(STARTUP.values())
  ready = [
      f"{_median(start.ready_s):.1f} ({len(start.ready_s)} starts: "
      f"{min(start.ready_s):.1f} to {max(start.ready_s):.1f})"
      for start in starts
  ]
  towers = [
      "not loaded" if start.towers_mib is None else
      f"loaded: {TOWER_PARAMETERS / 1e6:.0f} M parameters, "
      f"{start.towers_mib:.0f} MiB" for start in starts
  ]
  blocks = []
  for start in starts:
    low, high = min(start.kv_blocks), max(start.kv_blocks)
    span = f"{low:,}" if low == high else f"{low:,} to {high:,}"
    gib = (f"{start.kv_gib[0]:.2f}" if start.kv_gib[0] == start.kv_gib[1] else
           f"{start.kv_gib[0]:.2f} to {start.kv_gib[1]:.2f}")
    blocks.append(f"{span} blocks ({gib} GiB)")
  lines = [
      f"| | {labels[0]} | {labels[1]} |",
      "|---|---|---|",
      f"| ready, seconds (median) | {ready[0]} | {ready[1]} |",
      f"| image and audio towers | {towers[0]} | {towers[1]} |",
      f"| KV cache set aside | {blocks[0]} | {blocks[1]} |",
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


# The hues that touch: neighbours in the stacked bar of the yield figure, and
# the bars of one figure that differ in colour.
_TOUCHING = ((BLUE, ORANGE), (ORANGE, PURPLE), (BLUE, AQUA), (ORANGE, AQUA))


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
    "one-column": fig_one_column,
    "asked": fig_asked,
    "four-columns": fig_four_columns,
    "yield": fig_yield,
    "variety": fig_variety,
    "pool-and-row": fig_pool_and_row,
    "row-structure": fig_row_structure,
    "round-sizing": fig_round_sizing,
    "retrieval": fig_retrieval,
}
TABLES = (one_column_table, four_columns_table, yield_table,
          row_structure_table, startup_table, second_model_table,
          retrieval_table, seeds_table)


def main() -> None:
  if "--table" in sys.argv[1:]:
    print("\n\n".join(table() for table in TABLES))
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  for name, draw in FIGURES.items():
    draw()
    print(f"wrote {ASSETS / f'llm-requests-{name}.png'}")


if __name__ == "__main__":
  main()
