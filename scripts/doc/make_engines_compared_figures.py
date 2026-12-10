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
"""Regenerate the engines-compared figures (design 2026-12-08).

    uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py
    uv run --no-sync python3 scripts/doc/make_engines_compared_figures.py --table

Writes, under docs/designs/assets/, one figure per claim:

  engines-dependence.png
      Counted over every pair of columns, b3 keeps the most of what a source
      ties together; b2's empirical backend keeps none of it.
  engines-tradeoff.png
      Column by column the engines are close; the pairs separate them.
  engines-detection.png
      Every engine is still easy to tell from its source on the wide tables.
  engines-cost.png
      b2 is the cheapest launch; b4 is one to two orders of magnitude slower.
  engines-spread.png
      At 100,000 rows b1's street address keeps 512 values; b2 invents one a
      row.

`--doc` writes the markdown tables of the design document between their
markers (`--table` prints them), so those are generated too, not typed.

Every number is in `MEASURED`: the scoreboards of five-seed sweeps of
`scripts/local/loop.py sweep` (`runs/local_loop/<RUN>/scoreboard.json`, local
and gitignored; the sweep names are in the design document), and the counts of
an independent check written for this comparison that imports no code of the
engines or of the evaluator (a pair is tied in the source when its strength,
Spearman's rho, Cramer's V or a rank correlation ratio by the two columns'
kinds, is at least 0.30, and lost when what landed keeps less than half of it;
first seed of each sweep).

Palette: one hue per engine, in a fixed order; the OKLab separation check runs
over the neighbours in that order on each regeneration.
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

INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
# The source, where a figure sets it beside the engines: a neutral, no hue.
SOURCE_GREY = "#8a96a3"
CVD_FLOOR = 15.0
# Fewer runs than this are too few for a mean (b4 on claims: 2 runs, 49 rows).
MIN_RUNS = 3
SRGB_CUTOFF = 0.04045

# One hue per engine, in this order everywhere. b2's empirical backend is the
# muted reference: it is the mode #38 replaces as b2's default.
ENGINES: dict[str, tuple[str, str]] = {
    "b1": ("b1_rag", "#2a78d6"),
    "b2_copula": ("b2_library, copula", "#1baf7a"),
    "b2_empirical": ("b2_library, empirical", "#b8c0c9"),
    "b3": ("b3_diffusion", "#7a3fd1"),
    "b4": ("b4_great", "#eb6834"),
}
DATASETS: dict[str, str] = {
    "payments": "payments (cards, transactions)",
    "claims": "claims (beneficiaries, claims)",
    "mortgages": "mortgages (applications)",
    "accidents": "accidents_es (accidents, people)",
    "housing": "housing_es (certificates)",
}

# ============================================================================
# MEASURED
# ============================================================================


class Reading(NamedTuple):
  """Five seeds of one engine on one dataset (fewer for b4: see B4), means
    over the runs. The table read is the dataset's headline table:
    transactions, inpatient_claims, applications, people, certificates."""
  runs: int
  rows_asked: int  # root rows asked of the launch
  launch_s: float
  launch_mib: float  # the launch process's peak resident memory
  auc: float  # table.detection_auc
  pmse: float  # table.pmse_ratio
  trend: float  # table.pair_trend_score
  columns_failing: float  # column metrics failing, every kind
  rules_broken: float  # within-row rules of the source the rows break
  rules: int  # within-row rules the source holds
  landed: float  # rows of the table read that landed


# Sweeps at the heads named in the design document, `loop.py sweep --seeds 5`
# at 5,000 root rows (60 cards; 2,500 accidents), Gemma 4 E4B for model-written
# text, 2026-12-06 to 2026-12-07.
READINGS: dict[tuple[str, str], Reading] = {
    ("payments", "b1"): Reading(5, 60, 33.4, 918, 0.999, 152.44, 0.677, 28.2, 3.0, 6, 24968),
    ("payments", "b2_copula"): Reading(5, 60, 19.6, 761, 0.908, 552.04, 0.97, 22.8, 2.0, 4, 25044),
    ("payments", "b2_empirical"):
        Reading(5, 60, 19.7, 760, 0.907, 545.16, 0.958, 22.8, 2.0, 4, 23808),
    ("payments", "b3"): Reading(5, 60, 57.0, 996, 0.999, 162.35, 0.693, 30.4, 3.0, 6, 27017),
    ("claims", "b1"): Reading(5, 5000, 129.7, 3594, 1.0, 18.42, 0.921, 168.0, 2.0, 5, 2885),
    ("claims", "b2_copula"): Reading(5, 5000, 68.1, 3412, 0.963, 15.5, 0.958, 73.0, 2.0, 5, 2845),
    ("claims", "b2_empirical"): Reading(5, 5000, 69.7, 3385, 1.0, 15.36, 0.847, 72.8, 4.0, 5, 2836),
    ("claims", "b3"): Reading(5, 5000, 140.7, 3420, 1.0, 18.43, 0.922, 167.0, 4.0, 5, 2935),
    ("claims", "b4"): Reading(2, 5000, 9523.0, 15180, 0.641, 0.55, 0.831, 73.0, 2.0, 5, 49),
    ("mortgages", "b1"): Reading(5, 5000, 117.9, 1075, 0.994, 17.69, 0.912, 79.0, 61.8, 120, 5000),
    ("mortgages", "b2_copula"):
        Reading(5, 5000, 30.3, 1009, 0.996, 24.79, 0.917, 40.8, 38.0, 121, 5000),
    ("mortgages", "b2_empirical"):
        Reading(5, 5000, 27.3, 984, 0.997, 23.66, 0.777, 69.8, 68.6, 121, 5000),
    ("mortgages", "b3"): Reading(5, 5000, 75.5, 1350, 0.992, 20.22, 0.92, 83.0, 80.2, 120, 5000),
    ("accidents", "b1"): Reading(5, 2500, 289.4, 868, 0.769, 1.02, 0.902, 4.2, 0.0, 3, 5843),
    ("accidents", "b2_copula"): Reading(5, 2500, 21.6, 803, 0.776, 0.99, 0.888, 4.0, 0.0, 3, 5851),
    ("accidents", "b2_empirical"):
        Reading(5, 2500, 22.1, 810, 0.95, 0.91, 0.699, 4.2, 3.0, 3, 5871),
    ("accidents", "b3"): Reading(5, 2500, 68.7, 974, 0.678, 1.69, 0.921, 5.0, 2.0, 3, 5888),
    ("accidents", "b4"): Reading(5, 2500, 3203.5, 6455, 0.6, 203.76, 0.89, 9.0, 2.4, 3, 5840),
    ("housing", "b1"): Reading(5, 5000, 381.4, 902, 1.0, 23.51, 0.886, 71.0, 24.8, 63, 5000),
    ("housing", "b2_copula"):
        Reading(5, 5000, 76.4, 1259, 0.999, 32.42, 0.89, 90.2, 26.4, 63, 5000),
    ("housing", "b2_empirical"):
        Reading(5, 5000, 74.7, 1204, 1.0, 27.7, 0.639, 89.0, 36.0, 63, 5000),
    ("housing", "b3"): Reading(5, 5000, 96.5, 1343, 0.999, 19.43, 0.923, 110.4, 31.2, 63, 5000),
}  # yapf: disable


class Checked(NamedTuple):
  """The independent check on the first seed: pairs of columns the source
    ties together and those lost (at most 45 columns, the fullest first),
    and a gradient-boosted model of one target trained on 70 % of the rows
    of each side and scored on the source's other 30 % (accuracy)."""
  table: str
  tied: int
  lost: int
  real: float | None = None
  synthetic: float | None = None


CHECKED: dict[tuple[str, str], Checked] = {
    ("claims", "b1"): Checked("beneficiaries", 93, 0),
    ("claims", "b2_copula"): Checked("beneficiaries", 93, 0),
    ("claims", "b2_empirical"): Checked("beneficiaries", 93, 93),
    ("claims", "b3"): Checked("beneficiaries", 93, 8),
    ("mortgages", "b1"): Checked("applications", 258, 211, 0.968, 0.767),
    ("mortgages", "b2_copula"): Checked("applications", 258, 189, 0.968, 0.659),
    ("mortgages", "b2_empirical"): Checked("applications", 258, 258, 0.968, 0.531),
    ("mortgages", "b3"): Checked("applications", 258, 100, 0.968, 0.905),
    ("accidents", "b1"): Checked("accidents", 6, 4),
    ("accidents", "b2_copula"): Checked("accidents", 6, 4),
    ("accidents", "b2_empirical"): Checked("accidents", 6, 6),
    ("accidents", "b3"): Checked("accidents", 6, 0),
    ("accidents", "b4"): Checked("accidents", 6, 6),
    ("housing", "b1"): Checked("certificates", 230, 104, 0.931, 0.561),
    ("housing", "b2_copula"): Checked("certificates", 230, 66, 0.931, 0.725),
    ("housing", "b2_empirical"): Checked("certificates", 230, 230, 0.931, 0.491),
    ("housing", "b3"): Checked("certificates", 230, 13, 0.931, 0.728),
}  # yapf: disable

class Columns(NamedTuple):
  """The independent check, each column on its own (first seed): a column
    with at most 50 distinct source values by total variation over its
    values, NULL one of them; a number or instant with more by the
    Kolmogorov-Smirnov statistic plus the change in its NULL share. A column
    is off at 0.10 or more. Keys are left out."""
  columns: int
  off: int
  mean: float


COLUMNS: dict[tuple[str, str], Columns] = {
    ("mortgages", "b1"): Columns(100, 2, 0.0173),
    ("mortgages", "b2_copula"): Columns(100, 3, 0.0214),
    ("mortgages", "b2_empirical"): Columns(100, 3, 0.0181),
    ("mortgages", "b3"): Columns(100, 2, 0.0215),
    ("housing", "b1"): Columns(68, 5, 0.0428),
    ("housing", "b2_copula"): Columns(68, 7, 0.0637),
    ("housing", "b2_empirical"): Columns(68, 7, 0.065),
    ("housing", "b3"): Columns(68, 6, 0.0579),
    ("claims", "b1"): Columns(31, 3, 0.0937),
    ("claims", "b2_copula"): Columns(31, 5, 0.1522),
    ("claims", "b2_empirical"): Columns(31, 5, 0.153),
    ("claims", "b3"): Columns(31, 1, 0.0313),
    ("accidents", "b1"): Columns(10, 1, 0.047),
    ("accidents", "b2_copula"): Columns(10, 1, 0.0808),
    ("accidents", "b2_empirical"): Columns(10, 1, 0.0799),
    ("accidents", "b3"): Columns(10, 1, 0.0845),
    ("accidents", "b4"): Columns(10, 3, 0.1344),
}  # yapf: disable

# Numbers the prose quotes beside the figures, from the same runs.
# The evaluator's view of the mortgage applications (first seed of `b1`'s
# sweep): the columns its pair metrics grade, and the independent check's
# tied category pairs with both or neither of their columns among them.
PAIR_VIEW = {
    "graded_columns": 20,
    "tied_category_pairs": 248,
    "both": 0,
    "neither": 230,
    "columns_in_tied": 40,
    "with_2_to_9_values": 36
}
# The evaluator's dependent pairs lost, `b1` on the mortgage applications
# (mean of five seeds): rank pairs, category pairs.
B1_EVALUATOR_LOST = {"rank": (6.6, 41.6), "category": (2.6, 25)}
# The check's tied pairs by kind, first seed: category pairs on the
# mortgage applications, category-number pairs on the certificates.
BY_KIND = {
    ("mortgages", "category"): {
        "tied": 248,
        "b1": 208,
        "b2_copula": 185,
        "b3": 100
    },
    ("housing", "mixed"): {
        "tied": 136,
        "b1": 77,
        "b2_copula": 39,
        "b3": 9
    },
}
# b4's first claims seed: sentences refused for naming a column twice, of
# rows drawn.
B4_DUPLICATE_COLUMN = (17_531, 21_411)
# The accidents' people (first seed): landed rows equal to a reference row
# on every column (b1, copula, b3) and held-out source rows that are.
PEOPLE_COPIES = {
    "b1": 0.627,
    "b2_copula": 0.626,
    "b3": 0.694,
    "held_out": 0.851
}

# Per-column distance on the payments' transactions (same check as COLUMNS).
TRANSACTIONS_COLUMNS = {
    "b1": Columns(10, 3, 0.1733),
    "b2_copula": Columns(10, 5, 0.3707),
    "b3": Columns(10, 3, 0.1939)
}
# Numeric columns with 500 or more distinct source values, first seed: the
# median share of landed values found only in the reference sample, and the
# same share in the source rows past the reference sample and its holdout.
COPYING = {
    ("mortgages", "b1"): (0.0, 0.0127),
    ("mortgages", "b2_copula"): (0.0175, 0.0127),
    ("mortgages", "b3"): (0.0487, 0.0127),
    ("housing", "b1"): (0.0, 0.0571),
    ("housing", "b2_copula"): (0.0327, 0.0571),
    ("housing", "b3"): (0.1032, 0.0571),
}
# The repository's evaluation report on the first seed of each sweep
# (`runs/evaluation_reports/local-engines-20261208/`, findings F-001, F-009,
# F-010, F-012, F-017, F-018): category pairs graded on the claims (b1 and
# b3, b2); b2's text-planned columns failing novelty; its widest invented
# code column against the source's distinct values; numeric columns
# failing the value-copying lift (b3, b2) of 79 and b3's highest lift;
# b2's NULL-pattern distance on the inpatient claims; the share of
# inpatient rows whose dates b3 puts out of order.
REPORT = {
    "claims_category_pairs": (208, 77),
    "b2_novelty": (87, 89),
    "b2_code_distinct": (9_169, 104),
    "copying_columns": (14, 17, 79),
    "b3_top_lift": 270.0,
    "b2_null_pattern_tvd": 0.7475,
    "b3_date_order": 0.1471
}

# Targets of the utility check (the decision on a mortgage application; a
# certificate's energy-consumption rating letter).
TARGETS = {"mortgages": "action_taken", "housing": "qualificaci_de_consum_d"}


class Scale(NamedTuple):
  """One launch of 100,000 rows of the dataset's widest table (500 cards on
    the payments), the source seeded whole (`loop.py run --fresh
    --source_rows 0 --eval_rows 30000`; the payments `--eval_roots 200`).
    Launch seconds and peak memory are the launch's own. The evaluator read
    a uniform 30,000-row sample a side (a closed sample of 200 cards on the
    payments), so these readings are not those of the 5,000-row sweeps:
    pMSE in particular grows with the rows it is computed on."""
  rows_source: int
  landed: int
  launch_s: float
  launch_mib: float
  auc: float
  trend: float
  rank_lost: int  # pair.spearman_delta: dependent in the source, lost
  rank_of: int


# 2026-12-08, Gemma 4 E4B for model-written text. `b1_39` is `b1_rag` at
# #39's head, which builds its own pools; the others put back the pools the
# sweeps stored (`--keep_pools`), so their certificates launch is not cold.
SCALE: dict[tuple[str, str], Scale] = {
    ("mortgages", "b1"): Scale(135_608, 100_000, 192.0, 1463, 0.999, 0.898, 12, 44),
    ("housing", "b1"): Scale(150_950, 100_000, 141.9, 1053, 1.000, 0.893, 0, 70),
    ("mortgages", "b2_copula"): Scale(135_608, 100_000, 116.8, 1365, 1.000, 0.930, 3, 40),
    ("housing", "b2_copula"): Scale(150_950, 100_000, 241.8, 1148, 1.000, 0.870, 0, 70),
    ("mortgages", "b3"): Scale(135_608, 100_000, 182.0, 1597, 0.998, 0.910, 12, 44),
    ("housing", "b3"): Scale(150_950, 100_000, 290.2, 1306, 1.000, 0.929, 1, 70),
    ("housing", "b1_39"): Scale(150_950, 100_000, 475.2, 1278, 1.000, 0.898, 0, 70),
    # The payments' transactions under 500 cards, read on 200 cards a side
    # (`runs/local_loop/20261208T*-big500cards-*`, the measurement copies
    # with #41's key-list fix).
    ("payments", "b1"): Scale(250_737, 204_903, 58.5, 1311, 0.999, 0.683, 0, 3),
    ("payments", "b2_copula"): Scale(250_737, 212_439, 43.7, 1113, 0.904, 0.909, 0, 3),
    ("payments", "b3"): Scale(250_737, 226_327, 110.8, 1344, 0.998, 0.716, 0, 3),
}  # yapf: disable
# Cards in the payments source, and cards each large launch was asked for.
# `peek.py fk` on b3's landed tables: duplicate keys and orphans (the last
# launch, the one the emulator still held).
PAYMENTS_CARDS = (571, 500)
PAYMENTS_KEY_VIOLATIONS = 0
# b1_rag at #41's head on the payments at 500 cards, closed sample of 200
# a side marked closed (`20261208T033245Z-*-big500cards-b1-closed`): rows
# landed and the evaluator's relationship readings on the edge.
CLOSED_B1 = {
    "landed": 221_495,
    "orphan_rate": 0.0,
    "fanout_tvd": 0.025,
    "fanout_mean_ratio": 0.946,
    "parent_coverage": 1.0,
    # The key check (the fk/pk prompt's local variant) on the whole tables:
    # payments a card landed and in the source, by SQL.
    "mean_landed": 442.99,
    "mean_source": 439.12,
}
# #39 on the certificates at 5,000 rows, its pools built cold as at 100,000
# (sweep `*-certificates-b1_rag-b39-codes`, five seeds, Gemma, 2026-12-06):
# launch seconds and the launch's peak MiB, means.
B39_SMALL = {"housing": (277.4, 970)}
# The mortgages' rank-dependent pairs lost at 5,000 rows (the sweeps of
# READINGS, mean of five seeds), of those graded, beside SCALE's.
RANK_LOST_SMALL = {
    "b1": (6.6, 41.6),
    "b2_copula": (3.0, 38.0),
    "b3": (9.8, 42.0)
}


class Spread(NamedTuple):
  """A model-written column of the certificates over the whole tables
    (`loop.py::text_spread`, by SQL): distinct values in the source and in
    the 100,000 landed rows, landed rows a distinct value, and the share of
    the commonest value on each side."""
  distinct_source: int
  distinct_landed: int
  rows_per_value: float
  top_source: float
  top_landed: float


SPREAD: dict[tuple[str, str], Spread] = {
    ("b1", "adre_a"): Spread(52_861, 512, 195.31, 0.0034, 0.0024),
    ("b1", "numero"): Spread(978, 512, 195.31, 0.0372, 0.0024),
    ("b1", "pis"): Spread(565, 516, 130.45, 0.1620, 0.1692),
    ("b1", "porta"): Spread(510, 514, 125.08, 0.2448, 0.2465),
    ("b1", "escala"): Spread(389, 238, 81.0, 0.3746, 0.3777),
    ("b1", "actuacions_rehabilitacio"): Spread(862, 498, 7.15, 0.2458, 0.2228),
    # #39's branch records no plan, so its scoreboard has no spread: the same
    # counts (`loop.py::value_spread`) by `peek.py sql` on its landed table.
    ("b1_39", "adre_a"): Spread(52_861, 512, 195.31, 0.0034, 0.0024),
    ("b1_39", "numero"): Spread(978, 408, 245.10, 0.0372, 0.0390),
    ("b1_39", "pis"): Spread(565, 161, 418.23, 0.1620, 0.1663),
    ("b1_39", "porta"): Spread(510, 120, 536.67, 0.2448, 0.2465),
    ("b1_39", "escala"): Spread(389, 51, 380.67, 0.3746, 0.3760),
    ("b1_39", "actuacions_rehabilitacio"): Spread(862, 488, 7.19, 0.2458, 0.2248),
    ("b2_copula", "adre_a"): Spread(52_861, 100_000, 1.0, 0.0034, 0.0000),
    ("b2_copula", "numero"): Spread(978, 4_735, 21.12, 0.0372, 0.0017),
    ("b2_copula", "pis"): Spread(565, 9_814, 6.85, 0.1620, 0.0029),
    ("b2_copula", "porta"): Spread(510, 32, 2015.38, 0.2448, 0.0328),
    ("b2_copula", "escala"): Spread(389, 107, 183.25, 0.3746, 0.0172),
    ("b2_copula", "actuacions_rehabilitacio"): Spread(862, 124, 29.77, 0.2458, 0.0198),
}  # yapf: disable
# b2_library routes to free text, and writes by shape one value a row, three
# more columns of the certificates that b1_rag samples from the source's own
# values (the town, its code, the postal code): distinct in the source,
# distinct in the 100,000 rows b2 landed.
B2_BY_SHAPE = {
    "poblacio": (958, 99_164),
    "codi_poblacio": (925, 62_962),
    "codi_postal": (1_277, 63_083),
}
# What the columns are (the certificates are Catalan): a street address, a
# house number, a floor, a door, a staircase, the renovation works done.
SPREAD_COLUMNS = {
    "adre_a": "street address",
    "numero": "house number",
    "pis": "floor",
    "porta": "door",
    "escala": "staircase",
    "actuacions_rehabilitacio": "renovation works",
}

# What the local stack could not do (batches of 2026-12-07 and 2026-12-08,
# `runs/local_loop/20261207T*` and `20261208T*`): every launch landed first.
LIMITS: tuple[tuple[str, str], ...] = (
    ("a million rows of a wide table",
     "the GCS emulator broke the load file's resumable upload at about "
     "1.17 GB"),
    ("300,000 rows",
     "the mortgages: the same upload; the certificates: the BigQuery "
     "emulator's SQLite ran out of memory on a query over the landed table"),
    ("100,000 rows, evaluated whole",
     "the export's sample query over the whole seeded source (68 to 100 "
     "columns) ran SQLite out of memory; a 30,000-row sample a side "
     "(`--eval_rows`) passes"),
    ("2,300 cards (1,009,974 payments landed), then 500 cards",
     "the closed sample's join of the payments to the kept cards: the "
     "emulator ran it row by row and dropped the connection, after 18 minutes "
     "at 500 cards. Fixed on this branch: a child is read by lists of its "
     "parent's kept keys, 45 to 58 s at 500 cards"),
)


class Yield(NamedTuple):
  """b4 per dataset: the rows it drew and the share a parser accepted, per
    seed; the widest table's columns and longest row in tokens; the outcome.
    Every fit was cut by `great.fit_seconds_max` (900 s, CPU)."""
  columns: int
  row_tokens: int
  drawn: tuple[int, ...]
  valid: tuple[int, ...]
  outcome: str


# `great_sampled` and `great_fitted` milestones of every b4 launch,
# 2026-12-07 (distilgpt2, 82 M parameters, 1,024 tokens of context).
B4: dict[str, Yield] = {
    "payments": Yield(5, 46, (21_463,), (20_840,),
                      "the gate failed it: 18 of 60 cards invalid"),
    "claims": Yield(29, 291, (21_411, 20_165, 13_952), (1_383, 167, 10),
                    "95 of 5,000 beneficiaries landed; one seed timed out"),
    "mortgages": Yield(64, 616, (12_864,), (0,),
                       "no valid row in 4 h; not scored"),
    "accidents": Yield(8, 100, (14_505, 10_875, 10_442, 10_765, 10_172),
                       (9_570, 9_176, 9_242, 9_179, 9_178), "five seeds scored"),
    # 2026-12-08, one seed of 1,000 rows, stopped at its 45-minute cap.
    "housing": Yield(55, 665, (1_664,), (0,),
                     "no valid row in 45 min; not scored"),
}  # yapf: disable

# ============================================================================


def _style(ax, axis="x"):
  ax.set_facecolor(SURFACE)
  for side in ("top", "right", "left"):
    ax.spines[side].set_visible(False)
  ax.spines["bottom"].set_color(GRID)
  ax.tick_params(colors=MUTED, labelsize=9, length=0)
  ax.grid(axis=axis, color=GRID, linewidth=0.8, alpha=0.9)
  ax.set_axisbelow(True)


def _suptitle(fig, text, sub):
  fig.text(0.015, 0.965, text, color=INK, fontsize=12.5, fontweight="600")
  fig.text(0.015, 0.915, sub, color=MUTED, fontsize=9.5)


def _save(fig, name: str) -> None:
  path = ASSETS / f"engines-{name}.png"
  fig.savefig(path, dpi=170, facecolor=SURFACE)
  plt.close(fig)
  print(f"wrote {path}")


def fig_dependence():
  """Per dataset: the share of the source's tied pairs each engine kept."""
  shown = [d for d in DATASETS if any(k[0] == d for k in CHECKED)]
  fig, axes = plt.subplots(1, len(shown), figsize=(11.6, 3.9), sharey=True)
  for ax, dataset in zip(axes, shown, strict=True):
    _style(ax)
    engines = [e for e in ENGINES if (dataset, e) in CHECKED]
    rows = [list(ENGINES).index(e) for e in engines]
    kept = []
    for engine in engines:
      c = CHECKED[(dataset, engine)]
      kept.append(1 - c.lost / c.tied)
    ax.barh(
        rows,
        kept,
        color=[ENGINES[e][1] for e in engines],
        height=0.62,
        edgecolor=SURFACE,
        linewidth=2)
    for row, engine in zip(rows, engines, strict=True):
      c = CHECKED[(dataset, engine)]
      ax.text(
          1.02,
          row,
          f"{c.lost} of {c.tied} lost",
          va="center",
          color=INK,
          fontsize=8.5)
    for row, engine in enumerate(ENGINES):
      if (dataset, engine) not in CHECKED:
        ax.text(
            0.02, row, "not measured", va="center", color=MUTED, fontsize=8.5)
    ax.set_xlim(0, 1.75)
    ax.set_xticks([0, 0.5, 1], ["0", "50%", "100%"])
    ax.set_title(
        f"{dataset} · {CHECKED[(dataset, engines[0])].table}",
        color=INK,
        fontsize=10,
        loc="left")
  axes[0].set_yticks(
      range(len(ENGINES)), [label for label, _ in ENGINES.values()],
      color=INK,
      fontsize=9.5)
  axes[0].invert_yaxis()
  fig.supxlabel(
      "share of the source's tied pairs that what landed keeps",
      color=MUTED,
      fontsize=9.5)
  _suptitle(
      fig, "Counted over every pair, b3 keeps the most of what a source "
      "ties together", "independent check, first seed of each five-seed "
      "sweep; a pair is tied at strength ≥ 0.30 and lost below half of it")
  fig.subplots_adjust(left=0.15, right=0.99, top=0.8, bottom=0.15, wspace=0.12)
  _save(fig, "dependence")


def fig_tradeoff():
  """Per wide table: distance per column against tied pairs lost."""
  shown = ("mortgages", "housing")
  fig, axes = plt.subplots(1, 2, figsize=(10.4, 4.2))
  for ax, dataset in zip(axes, shown, strict=True):
    _style(ax, axis="both")
    first = CHECKED[(dataset, "b1")]
    for engine, (label, color) in ENGINES.items():
      if (dataset, engine) not in CHECKED:
        continue
      x, c = COLUMNS[(dataset, engine)].mean, CHECKED[(dataset, engine)]
      ax.scatter(
          x,
          c.lost,
          s=90,
          color=color,
          edgecolor=SURFACE,
          linewidth=2,
          zorder=3)
      ax.annotate(
          label, (x, c.lost),
          xytext=(7, 4),
          textcoords="offset points",
          color=INK,
          fontsize=8.5)
    ax.set_xlim(0, 0.1)
    ax.set_ylim(bottom=0, top=first.tied * 1.08)
    ax.axhline(first.tied, color=MUTED, linewidth=1, ls=":")
    ax.set_title(
        f"{dataset} · {first.table}", color=INK, fontsize=10, loc="left")
    ax.set_xlabel(
        "mean distance of a column to its source", color=MUTED, fontsize=9)
  axes[0].set_ylabel("tied pairs lost", color=MUTED, fontsize=9)
  _suptitle(
      fig, "Column by column the engines are close; the pairs separate them",
      "independent check, first seed; lower left is better on both axes; "
      "the dotted line is every pair the source ties")
  fig.subplots_adjust(left=0.08, right=0.98, top=0.8, bottom=0.14, wspace=0.2)
  _save(fig, "tradeoff")


def _grouped(ax, value, log=True):
  datasets = list(DATASETS)
  width = 0.16
  for i, (engine, (label, color)) in enumerate(ENGINES.items()):
    xs, ys = [], []
    for d, dataset in enumerate(datasets):
      r = READINGS.get((dataset, engine))
      if r is None or r.runs < MIN_RUNS:
        continue
      xs.append(d + (i - 2) * width)
      ys.append(value(r))
    ax.bar(
        xs,
        ys,
        width=width,
        color=color,
        label=label,
        edgecolor=SURFACE,
        linewidth=1.5)
  ax.set_xticks(range(len(datasets)), datasets, color=INK, fontsize=9.5)
  if log:
    ax.set_yscale("log")


def fig_detection():
  """pMSE ratio per dataset and engine (1 = no better than chance)."""
  fig, ax = plt.subplots(figsize=(10.4, 4.2))
  _style(ax, axis="y")
  _grouped(ax, lambda r: r.pmse)
  ax.axhline(1, color=INK, linewidth=1, ls=":")
  ax.set_ylabel("table.pmse_ratio (log)", color=MUTED, fontsize=9.5)
  ax.legend(
      frameon=False,
      fontsize=9,
      labelcolor=INK,
      ncols=5,
      loc="upper center",
      bbox_to_anchor=(0.5, -0.1))
  _suptitle(
      fig, "Every engine is still easy to tell from its source on the wide "
      "tables", "headline table of each dataset, mean of five seeds; the "
      "dotted line is 1, a second source sample; b4 on claims (49 rows) left "
      "out")
  fig.subplots_adjust(left=0.08, right=0.98, top=0.82, bottom=0.2)
  _save(fig, "detection")


def fig_cost():
  """Seconds a launch takes per dataset and engine."""
  fig, ax = plt.subplots(figsize=(10.4, 4.2))
  _style(ax, axis="y")
  datasets = list(DATASETS)
  width = 0.16
  for i, (engine, (label, color)) in enumerate(ENGINES.items()):
    xs, ys = [], []
    for d, dataset in enumerate(datasets):
      r = READINGS.get((dataset, engine))
      if r is not None:
        xs.append(d + (i - 2) * width)
        ys.append(r.launch_s)
    ax.bar(
        xs,
        ys,
        width=width,
        color=color,
        label=label,
        edgecolor=SURFACE,
        linewidth=1.5)
  ax.set_xticks(range(len(datasets)), datasets, color=INK, fontsize=9.5)
  ax.set_yscale("log")
  ax.set_ylabel("launch seconds (log)", color=MUTED, fontsize=9.5)
  ax.legend(
      frameon=False,
      fontsize=9,
      labelcolor=INK,
      ncols=5,
      loc="upper center",
      bbox_to_anchor=(0.5, -0.1))
  _suptitle(
      fig, "b2 is the cheapest launch; b4 is one to two orders of magnitude "
      "slower", "Apple M6, local stack, mean of the runs; b1 and b3 include "
      "the model pool built for their text columns")
  fig.subplots_adjust(left=0.08, right=0.98, top=0.82, bottom=0.2)
  _save(fig, "cost")


def readings_table() -> str:
  lines = [
      "| dataset | engine | runs | launch s | peak MiB | rows landed | "
      "`detection_auc` | `pmse_ratio` | `pair_trend_score` | column metrics "
      "failing | rules broken |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for (dataset, engine), r in READINGS.items():
    lines.append(
        f"| {dataset} | {ENGINES[engine][0]} | {r.runs} | {r.launch_s:,.0f} "
        f"| {r.launch_mib:,.0f} | {r.landed:,.0f} | {r.auc:.3f} | "
        f"{r.pmse:,.2f} | {r.trend:.3f} | {r.columns_failing:.1f} | "
        f"{r.rules_broken:.1f} of {r.rules} |")
  return "\n".join(lines)


def utility_table() -> str:
  lines = [
      "| dataset | target | trained on the source | " +
      " | ".join(label for e, (label, _) in ENGINES.items() if e != "b4") +
      " |",
      "|---|---|---:|" + "---:|" * (len(ENGINES) - 1),
  ]
  for dataset, target in TARGETS.items():
    real = CHECKED[(dataset, "b1")].real
    cells = [
        f"{CHECKED[(dataset, e)].synthetic:.3f}" for e in ENGINES if e != "b4"
    ]
    lines.append(f"| {dataset} | `{target}` | {real:.3f} | " +
                 " | ".join(cells) + " |")
  return "\n".join(lines)


def yield_table() -> str:
  lines = [
      "| dataset | columns the model writes | longest row, tokens | rows "
      "drawn | rows valid, per seed | outcome |",
      "|---|---:|---:|---:|---|---|",
  ]
  for dataset, y in B4.items():
    shares = ", ".join(
        f"{v / d:.1%}" for v, d in zip(y.valid, y.drawn, strict=True))
    lines.append(f"| {dataset} | {y.columns} | {y.row_tokens} | "
                 f"{sum(y.drawn):,} | {shares} | {y.outcome} |")
  return "\n".join(lines)


def _label(engine: str) -> str:
  return "b1_rag on #39" if engine == "b1_39" else ENGINES[engine][0]


def scale_table() -> str:
  lines = [
      "| dataset | engine | rows in the source | rows landed | launch s, "
      "sweep | launch s, large | peak MiB, sweep → large | "
      "`detection_auc` | `pair_trend_score` | rank-dependent pairs lost |",
      "|---|---|---:|---:|---:|---:|---|---:|---:|---:|",
  ]
  for (dataset, engine), r in SCALE.items():
    small = READINGS.get((dataset, engine))
    seconds, mib = ((small.launch_s,
                     small.launch_mib) if small else B39_SMALL[dataset])
    before = f"{seconds:,.0f}"
    memory = f"{mib:,.0f} → {r.launch_mib:,.0f}"
    lines.append(f"| {dataset} | {_label(engine)} | {r.rows_source:,} | "
                 f"{r.landed:,} | {before} | {r.launch_s:,.0f} | {memory} | "
                 f"{r.auc:.3f} | {r.trend:.3f} | {r.rank_lost} of "
                 f"{r.rank_of} |")
  return "\n".join(lines)


def spread_table() -> str:
  engines = list(dict.fromkeys(engine for engine, _ in SPREAD))
  lines = [
      "| column | engine | distinct in the source | distinct landed | landed "
      "rows a value | commonest value's share, source → landed |",
      "|---|---|---:|---:|---:|---|",
  ]
  for column, gloss in SPREAD_COLUMNS.items():
    for engine in engines:
      r = SPREAD.get((engine, column))
      if r is None:
        continue
      lines.append(f"| `{column}` ({gloss}) | {_label(engine)} | "
                   f"{r.distinct_source:,} | {r.distinct_landed:,} | "
                   f"{r.rows_per_value:,.0f} | {r.top_source:.1%} → "
                   f"{r.top_landed:.1%} |")
  return "\n".join(lines)


def limits_table() -> str:
  lines = ["| Size | What failed |", "|---|---|"]
  lines += [f"| {size} | {failed} |" for size, failed in LIMITS]
  return "\n".join(lines)


def fig_spread():
  """Distinct values of each model-written column: source, and 100,000 rows
    landed by b1 at master and at #39 (a dot plot: the axis is a log)."""
  columns = list(SPREAD_COLUMNS)
  engines = list(dict.fromkeys(engine for engine, _ in SPREAD))
  fig, ax = plt.subplots(figsize=(10.4, 5.2))
  _style(ax, axis="x")
  markers = {
      "b1": ("o", ENGINES["b1"][1]),
      "b1_39": ("D", ENGINES["b1"][1]),
      "b2_copula": ("s", ENGINES["b2_copula"][1]),
      "b3": ("^", ENGINES["b3"][1]),
  }
  offsets = {
      e: (k - (len(engines) - 1) / 2) * 0.24 for k, e in enumerate(engines)
  }
  for c, column in enumerate(columns):
    source = next(SPREAD[(e, column)] for e in engines if (e, column) in SPREAD)
    landed = [(e, SPREAD[(e, column)].distinct_landed)
              for e in engines
              if (e, column) in SPREAD]
    for engine, value in landed:
      y = c + offsets[engine]
      ax.plot([source.distinct_source, value], [y, y],
              color=GRID,
              linewidth=2,
              zorder=1)
      marker, color = markers[engine]
      ax.scatter([value], [y],
                 s=64,
                 marker=marker,
                 facecolor=SURFACE if engine == "b1_39" else color,
                 edgecolor=color,
                 linewidth=2,
                 zorder=3)
      left = value <= source.distinct_source
      ax.annotate(
          f"{value:,}", (value, y),
          xytext=(-8 if left else 8, 0),
          textcoords="offset points",
          ha="right" if left else "left",
          va="center",
          color=INK,
          fontsize=8)
    band = (len(engines) - 1) / 2 * 0.24 + 0.12
    ax.plot(
        [source.distinct_source] * 2, [c - band, c + band],
        color=SOURCE_GREY,
        linewidth=2.5,
        zorder=2)
    ax.text(
        1.01,
        c,
        f"source {source.distinct_source:,}",
        color=MUTED,
        fontsize=8.5,
        va="center",
        ha="left",
        transform=ax.get_yaxis_transform())
  ax.set_yticks(
      range(len(columns)), [SPREAD_COLUMNS[c] for c in columns],
      color=INK,
      fontsize=9.5)
  ax.invert_yaxis()
  ax.set_xscale("log")
  ax.set_xlim(10, 300_000)
  ax.set_xlabel("distinct values (log)", color=MUTED, fontsize=9.5)
  handles = [
      plt.Line2D([], [],
                 marker="|",
                 linestyle="",
                 color=SOURCE_GREY,
                 markersize=12,
                 markeredgewidth=2.5,
                 label="source, whole table")
  ] + [
      plt.Line2D([], [],
                 marker=markers[e][0],
                 linestyle="",
                 markerfacecolor=SURFACE if e == "b1_39" else markers[e][1],
                 markeredgecolor=markers[e][1],
                 markeredgewidth=2,
                 markersize=8,
                 label=_label(e)) for e in engines
  ]
  fig.legend(
      handles=handles,
      frameon=False,
      fontsize=8.5,
      labelcolor=INK,
      ncols=len(handles),
      loc="upper center",
      bbox_to_anchor=(0.5, 0.885))
  _suptitle(
      fig, "At 100,000 rows b1's street address keeps 512 values; b2 invents "
      "one a row", "Distinct values; b1 draws a column from a pool of at most "
      "512, #39 draws the short codes from the source")
  fig.subplots_adjust(left=0.15, right=0.88, top=0.8, bottom=0.11)
  _save(fig, "spread")


DOC = (
    Path(__file__).resolve().parents[2] / "docs" / "designs" /
    "2026-12-08-engines-compared.md")
TABLES = {
    "utility": utility_table,
    "readings": readings_table,
    "yield": yield_table,
    "scale": scale_table,
    "spread": spread_table,
    "limits": limits_table,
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


def _check_palette():
  # Neighbours in the fixed order touch in every grouped bar; every figure
  # also names the engines (labels or a legend), so no pair relies on hue.
  colors = [color for _, color in ENGINES.values()]
  de, first, second = min(
      (100 * math.dist(_srgb_to_oklab(a), _srgb_to_oklab(b)), a, b)
      for a, b in itertools.pairwise(colors))
  flag = "ok" if de >= CVD_FLOOR else "FAIL"
  print(f"palette separation (OKLab dE x100, floor = {CVD_FLOOR:.0f}): worst "
        f"touching pair {first} vs {second} dE = {de:5.1f}  {flag}")
  if de < CVD_FLOOR:
    raise SystemExit("palette separation below floor")


def main() -> None:
  if "--table" in sys.argv[1:]:
    print("\n\n".join(table() for table in TABLES.values()))
    return
  if "--doc" in sys.argv[1:]:
    write_doc()
    return
  ASSETS.mkdir(parents=True, exist_ok=True)
  _check_palette()
  fig_dependence()
  fig_tradeoff()
  fig_detection()
  fig_cost()
  fig_spread()


if __name__ == "__main__":
  main()
