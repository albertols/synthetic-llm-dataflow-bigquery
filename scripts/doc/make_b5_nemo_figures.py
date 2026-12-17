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
"""Regenerate the figures of the b5_nemo_safe_synthesizer evidence
(design 2026-12-11).

    uv run --no-sync python3 scripts/doc/make_b5_nemo_figures.py
    uv run --no-sync python3 scripts/doc/make_b5_nemo_figures.py --table
    uv run --no-sync python3 scripts/doc/make_b5_nemo_figures.py --doc

Writes, under docs/designs/assets/, one figure per claim:

  b5-nemo-realism.png
      On the card payments, the fine-tuned row model is the engine a
      classifier tells from the source least, and the only one whose rows
      keep zip, city and state together.
  b5-nemo-tables.png
      With every fit capped at fifteen minutes on this machine, the narrow
      tables land and the wide ones land only when each completion is held
      to the record's schema: the campaign's tables by width.
  b5-nemo-fit-length.png
      On one narrow table, the share of the lines the engine accepts
      against the length of the fit.
  b5-nemo-fixes.png
      Four defects that launches on real tables found, before and after
      each fix.
  b5-nemo-launch.png
      A cold launch is mostly the fit; a launch that finds its adapter is
      generation only.
  b5-nemo-guide.png
      On Dataflow, held to the record's schema, an adapter that wrote
      nothing landed its table: the share of records accepted per table,
      on the same stored adapters, with the guide off and on.

`--doc` writes the markdown tables of the design document between their
markers (`--table` prints them), so those are generated too, not typed.

Every number is in `MEASURED`. The b5 launches are runs of
`scripts/local/loop.py` and `scripts/local/run_local.py` on the Apple Silicon
local stack (`runs/local_loop/<RUN>/`, local and gitignored; their names are
in the design document): the fit and sampling numbers are the sums of the
launch's own `nemo_ready` and `nemo_sampled` milestones, the readings are the
evaluator's, from the run's scoreboard. The other engines' readings are the
means of their stored five-seed sweeps on the same table
(`runs/local_loop/_sweeps/`), as `docs/designs/2026-12-08-engines-compared.md`
reads them. One block is not from this machine: `GUIDE_ON_DATAFLOW` is two
launches on L4 workers in an operator's project, read from their
de-identified run reports (the sums of each launch's `nemo_sampled`).

Palette: one hue per engine, the engines-compared figures' own, with one more
for b5; the OKLab separation check runs over the neighbours in that order on
each regeneration, and every mark is labelled, so no reading relies on hue.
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
DOC = (
    Path(__file__).resolve().parents[2] / "docs" / "designs" /
    "2026-12-11-b5-nemo-safe-synthesizer.md")

INK, MUTED, GRID, SURFACE = "#1c2530", "#5b6672", "#dfe4ea", "#ffffff"
# What the engine refuses, where a figure sets it beside what it accepts.
REFUSED_GREY = "#b8c0c9"
CVD_FLOOR = 15.0
SRGB_CUTOFF = 0.04045
# A share below this is written with a decimal; a stacked part narrower than
# these (of the axis) carries no label inside it.
ONE_DECIMAL_BELOW = 0.1
LABEL_FROM_SHARE = 0.045
LABEL_FROM_WIDTH = 0.07
# The reasons a launch's row of the refusals table names.
TOP_REASONS = 5

# One hue per engine, in this order everywhere: the first four are the
# engines-compared figures' (scripts/doc/make_engines_compared_figures.py).
ENGINES: dict[str, tuple[str, str]] = {
    "b1": ("b1_rag", "#2a78d6"),
    "b2": ("b2_library", "#1baf7a"),
    "b3": ("b3_diffusion", "#7a3fd1"),
    "b4": ("b4_great", "#eb6834"),
    "b5": ("b5_nemo_safe_synthesizer", "#c2185b"),
}

# ============================================================================
# MEASURED
# ============================================================================


class Fit(NamedTuple):
  """One table's fit, as the launch's `nemo_ready` milestone gives it."""
  steps: int  # optimizer steps taken
  seconds: float
  loss_first: float
  loss_last: float
  stopped_by: str  # "seconds" (nemo.fit_seconds_cap) or "records"
  records_per_example: int


class Launch(NamedTuple):
  """One b5 launch on the local stack: a table, its fit when the launch
    trained, and the sums of its `nemo_sampled` milestones."""
  run: str
  table: str
  base: str
  columns: int  # the columns the model writes
  fit: Fit | None  # None: the adapter was found (`nemo_fit_cached`)
  requested: int  # rows asked of the model
  drawn: int  # records the model wrote
  valid: int  # records the engine accepted
  short: int  # rows the batches came out short of
  reasons: dict[str, int]  # refusals by reason
  launch_s: float  # the whole launch (every table of it, for a model)
  # First to last `nemo_sampled` of this table; None when it was one batch.
  generate_s: float | None
  # The launch found the adapter `fit` describes; it did not train it.
  found: bool = False
  # nemo.record_guide of the launch.
  guide: str = "off"
  # What else tells this launch from another of the same table.
  variant: str = ""


# What a refusal reason is, for the figure: the record is not a JSON object
# of the table's columns, or a value is outside its column's type, domain or
# range.
MALFORMED = ("invalid_json", "truncated", "not_object")
WRONG_COLUMNS = ("unknown_column", "missing_column", "duplicate_column")

# The first real launches (2026-12-11, Apple M6, TinyLlama 1.1B on Metal,
# vllm-metal 0.34). `smoke` trained for four minutes (nemo.fit_seconds_cap
# 240), on the table alone, so the two key columns of the model below were
# the model's too; `payments` is the relational launch of the campaign
# (cards -> transactions, 12 cards asked), fitted for fifteen minutes.
LAUNCHES: dict[str, Launch] = {
    "smoke":
        Launch(
            run="b5-smoke-2 (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=11,
            fit=Fit(11, 248.1, 0.8951, 0.6955, "seconds", 10),
            requested=300,
            drawn=607,
            valid=385,
            short=0,
            reasons={
                "unknown_column": 64,
                "invalid_json": 44,
                "missing_column": 36,
                "truncated": 24,
                "range:user_id": 22,
                "domain:channel": 20,
                "not_object": 8,
                "record_model": 1,
                "type:user_id": 1,
                "duplicate_column": 1,
                "type:zip": 1,
            },
            launch_s=376.0,
            generate_s=110.2),
    "smoke_again":
        Launch(
            run="b5-smoke-3 (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=11,
            fit=None,
            requested=300,
            drawn=492,
            valid=308,
            short=0,
            reasons={
                "invalid_json": 73,
                "range:user_id": 32,
                "domain:channel": 22,
                "truncated": 19,
                "unknown_column": 14,
                "type:user_id": 12,
                "duplicate_column": 12,
            },
            launch_s=131.0,
            generate_s=113.5),
    "payments":
        Launch(
            run="20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(50, 913.8, 0.9019, 0.5287, "seconds", 10),
            requested=4655,
            drawn=5035,
            valid=4832,
            short=0,
            reasons={
                "invalid_json": 109,
                "missing_column": 42,
                "range:amount": 16,
                "unknown_column": 16,
                "type:merchant_state": 10,
                "domain:channel": 6,
                "truncated": 3,
                "record_model": 1,
            },
            launch_s=1601.0,
            generate_s=609.0),
    # The same model at the other engines' size, on the engine after every
    # fix of the campaign (6c8b49d, 2026-12-12): `loop.py sweep`, 60 cards
    # asked, seeds 1 to 3 (sweep `20261212T042436Z-…-b5-tiny-60-final`).
    # Each found the adapter `payments` fitted (key 76181f50…): the
    # reference sample is the table's, whatever the cards asked.
    "payments_seed1":
        Launch(
            run="20261212T042436Z-transactions-b5_nemo_safe_synthesizer-"
            "b5-tiny-60-final",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(50, 913.8, 0.9019, 0.5287, "seconds", 10),
            requested=32328,
            drawn=34188,
            valid=33256,
            short=0,
            reasons={
                "invalid_json": 270,
                "missing_column": 212,
                "unknown_column": 123,
                "range:amount": 119,
                "type:merchant_state": 79,
                "domain:channel": 64,
                "duplicate_column": 34,
                "truncated": 20,
                "type:occurred_at": 10,
                "type:errors": 1,
            },
            launch_s=4436.9,
            generate_s=4362.0,
            found=True,
            variant="60 cards, seed 1"),
    "payments_seed2":
        Launch(
            run="20261212T053937Z-transactions-b5_nemo_safe_synthesizer-"
            "b5-tiny-60-final",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(50, 913.8, 0.9019, 0.5287, "seconds", 10),
            requested=22842,
            drawn=24436,
            valid=23692,
            short=0,
            reasons={
                "invalid_json": 292,
                "missing_column": 116,
                "range:amount": 106,
                "unknown_column": 92,
                "type:merchant_state": 45,
                "domain:channel": 38,
                "duplicate_column": 35,
                "type:occurred_at": 11,
                "truncated": 9,
            },
            launch_s=3011.4,
            generate_s=2930.0,
            found=True,
            variant="60 cards, seed 2"),
    "payments_seed3":
        Launch(
            run="20261212T063045Z-transactions-b5_nemo_safe_synthesizer-"
            "b5-tiny-60-final",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(50, 913.8, 0.9019, 0.5287, "seconds", 10),
            requested=28380,
            drawn=30168,
            valid=29341,
            short=0,
            reasons={
                "invalid_json": 243,
                "missing_column": 211,
                "unknown_column": 121,
                "range:amount": 105,
                "type:merchant_state": 52,
                "domain:channel": 35,
                "duplicate_column": 22,
                "type:amount": 14,
                "truncated": 13,
                "type:occurred_at": 10,
                "type:errors": 1,
            },
            launch_s=3683.5,
            generate_s=3616.0,
            found=True,
            variant="60 cards, seed 3"),
    # Four lengths of fit on one table (2026-12-12): the card payments alone,
    # 2,000 reference rows, TinyLlama 1.1B, only nemo.fit_seconds_cap moving
    # (120, 240, 600, 900). Each read on the final engine; three of the four
    # adapters were fitted by an earlier launch of the same settings and
    # found. Twelve columns: with no relationship declared the two key
    # columns of the model are the model's, and so is `errors`, one value
    # and NULLs.
    "cap120":
        Launch(
            run="b5-cap120-final (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=12,
            fit=Fit(6, 144.1, 0.8459, 0.7569, "seconds", 10),
            requested=300,
            drawn=1120,
            valid=0,
            short=300,
            reasons={
                "invalid_json": 977,
                "type:user_id": 49,
                "truncated": 27,
                "not_object": 26,
                "type:card_id": 24,
                "missing_column": 10,
                "unknown_column": 7,
            },
            launch_s=111.0,
            generate_s=None,
            found=True),
    "cap240":
        Launch(
            run="b5-cap240-final (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=12,
            fit=Fit(11, 262.0, 0.8459, 0.6583, "seconds", 10),
            requested=300,
            drawn=694,
            valid=300,
            short=0,
            reasons={
                "invalid_json": 149,
                "unknown_column": 79,
                "missing_column": 50,
                "range:user_id": 34,
                "domain:merchant_state": 33,
                "truncated": 26,
                "duplicate_column": 11,
                "domain:channel": 5,
                "type:merchant_id": 3,
                "type:zip": 2,
                "record_model": 2,
            },
            launch_s=377.0,
            generate_s=None),
    "cap600":
        Launch(
            run="b5-cap600-final (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=12,
            fit=Fit(26, 613.5, 0.8459, 0.6049, "seconds", 10),
            requested=300,
            drawn=345,
            valid=312,
            short=0,
            reasons={
                "domain:channel": 9,
                "domain:merchant_state": 8,
                "domain:errors": 6,
                "range:user_id": 6,
                "record_model": 2,
                "invalid_json": 1,
                "truncated": 1,
            },
            launch_s=86.0,
            generate_s=None,
            found=True),
    "cap900":
        Launch(
            run="b5-cap900-final (run_local.py)",
            table="payments.transactions",
            base="TinyLlama 1.1B",
            columns=12,
            fit=Fit(39, 922.0, 0.8459, 0.5974, "seconds", 10),
            requested=300,
            drawn=325,
            valid=310,
            short=0,
            reasons={
                "domain:merchant_state": 6,
                "unknown_column": 3,
                "missing_column": 2,
                "record_model": 1,
                "range:user_id": 1,
                "range:amount": 1,
                "invalid_json": 1,
            },
            launch_s=82.0,
            generate_s=None,
            found=True),
    # The rest of the campaign's first pass (2026-12-11), every fit capped at
    # fifteen minutes. `trips` is NYC taxi trips, one table. `accidents` and
    # `people` are one relational launch (Madrid traffic accidents); its
    # 4,842 s hold a first fit attempt of `accidents` that stood still for
    # its whole 2,700 s bound before the second trained. The two wide tables
    # are single-table launches on SmolLM3 3B, two records an example.
    # The same table before the engine read an integer written as a float
    # (`3.0`): the launch that fitted the adapter, stopped by hand after two
    # batches. NeMo teaches an integer column that has NULLs as floats.
    "trips_before":
        Launch(
            run="20261211T161640Z-trips-b5_nemo_safe_synthesizer-b5-tiny",
            table="nyc_taxi.trips",
            base="TinyLlama 1.1B",
            columns=19,
            fit=Fit(26, 927.9, 0.4255, 0.2663, "seconds", 8),
            requested=1024,
            drawn=3749,
            valid=77,
            short=947,
            reasons={
                "type:passenger_count": 3581,
                "unknown_column": 40,
                "type:vendor_id": 17,
                "invalid_json": 9,
                "domain:vendor_id": 8,
                "type:fare_amount": 4,
                "domain:rate_code": 3,
                "domain:payment_type": 2,
                "type:rate_code": 2,
                "range:tolls_amount": 1,
                "type:airport_fee": 1,
                "type:tip_amount": 1,
                "type:trip_distance": 1,
                "range:tip_amount": 1,
                "range:data_file_month": 1,
            },
            # To its last batch: the launch was stopped, it did not end.
            launch_s=1834.0,
            generate_s=437.0),
    "trips":
        Launch(
            run="20261211T165838Z-trips-b5_nemo_safe_synthesizer-b5-tiny",
            table="nyc_taxi.trips",
            base="TinyLlama 1.1B",
            columns=19,
            fit=Fit(26, 927.9, 0.4255, 0.2663, "seconds", 8),
            requested=2000,
            drawn=2128,
            valid=2033,
            short=0,
            reasons={
                "type:vendor_id": 19,
                "unknown_column": 17,
                "record_model": 17,
                "domain:vendor_id": 11,
                "domain:rate_code": 4,
                "range:passenger_count": 4,
                "range:extra": 3,
                "range:airport_fee": 3,
                "range:data_file_month": 2,
                "invalid_json": 2,
                "type:fare_amount": 2,
                "domain:payment_type": 2,
                "range:trip_distance": 1,
                "range:fare_amount": 1,
                "type:passenger_count": 1,
                "type:tip_amount": 1,
                "range:mta_tax": 1,
                "range:imp_surcharge": 1,
                "type:rate_code": 1,
                "type:trip_distance": 1,
                "range:tip_amount": 1,
            },
            launch_s=561.6,
            generate_s=397.0,
            found=True),
    # The same adapter at the size of the other engines' stored sweeps
    # (5,000 rows), after the campaign's fixes.
    "trips_again":
        Launch(
            run="20261211T221413Z-trips-b5_nemo_safe_synthesizer-b5-tiny-5000",
            table="nyc_taxi.trips",
            base="TinyLlama 1.1B",
            columns=19,
            fit=Fit(26, 927.9, 0.4255, 0.2663, "seconds", 8),
            requested=5000,
            drawn=5401,
            valid=5114,
            short=0,
            reasons={
                "type:vendor_id": 60,
                "unknown_column": 39,
                "record_model": 36,
                "domain:rate_code": 22,
                "domain:vendor_id": 18,
                "range:tolls_amount": 17,
                "range:passenger_count": 14,
                "range:data_file_month": 11,
                "invalid_json": 10,
                "type:rate_code": 8,
                "range:airport_fee": 8,
                "type:trip_distance": 8,
                "type:fare_amount": 6,
                "range:extra": 4,
                "range:trip_distance": 3,
                "domain:payment_type": 3,
                "range:tip_amount": 3,
                "range:fare_amount": 2,
                "truncated": 2,
                "type:airport_fee": 2,
                "type:pickup_location_id": 2,
                "type:tip_amount": 1,
                "range:mta_tax": 1,
                "range:imp_surcharge": 1,
                "type:extra": 1,
                "type:tolls_amount": 1,
                "missing_column": 1,
                "type:store_and_fwd_flag": 1,
                "type:passenger_count": 1,
                "duplicate_column": 1,
            },
            launch_s=1426.5,
            generate_s=1253.0,
            found=True),
    "accidents":
        Launch(
            run="20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny",
            table="accidents_es.accidents",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(39, 904.7, 0.8686, 0.4600, "seconds", 9),
            requested=300,
            drawn=348,
            valid=173,
            short=127,
            reasons={
                "invalid_json": 85,
                "truncated": 52,
                "range:coordenada_x_utm": 19,
                "domain:distrito": 5,
                "domain:tipo_accidente": 5,
                "duplicate_column": 3,
                "type:people_involved": 1,
                "domain:cod_distrito": 1,
                "unknown_column": 1,
                "range:coordenada_y_utm": 1,
                "missing_column": 1,
                "domain:estado_meteorologico": 1,
            },
            launch_s=4842.0,
            generate_s=None),
    "people":
        Launch(
            run="20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny",
            table="accidents_es.people",
            base="TinyLlama 1.1B",
            columns=8,
            fit=Fit(83, 910.7, 0.4521, 0.0999, "seconds", 10),
            requested=415,
            drawn=444,
            valid=424,
            short=0,
            reasons={
                "invalid_json": 10,
                "domain:tipo_persona": 3,
                "domain:rango_edad": 2,
                "domain:tipo_vehiculo": 1,
                "unknown_column": 1,
                "domain:cod_lesividad": 1,
                "domain:lesividad": 1,
                "domain:sexo": 1,
            },
            launch_s=4842.0,
            generate_s=None),
    # The accidents model again, at the size of the other engines' stored
    # sweeps (2,500 accidents), on the engine after the campaign's fixes: a
    # completion read as a sequence of objects, and a column of one value
    # and NULLs written by the model (so `people` was fitted again, on nine
    # columns; the `accidents` adapter is the first pass's, found).
    "accidents_again":
        Launch(
            run="20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="accidents_es.accidents",
            base="TinyLlama 1.1B",
            columns=10,
            fit=Fit(39, 904.7, 0.8686, 0.4600, "seconds", 9),
            requested=2500,
            drawn=3284,
            valid=2549,
            short=0,
            reasons={
                "range:coordenada_x_utm": 322,
                "truncated": 166,
                "domain:tipo_accidente": 49,
                "missing_column": 42,
                "range:coordenada_y_utm": 41,
                "domain:distrito": 39,
                "invalid_json": 18,
                "record_model": 18,
                "unknown_column": 13,
                "domain:cod_distrito": 10,
                "type:people_involved": 9,
                "domain:estado_meteorologico": 7,
                "duplicate_column": 1,
            },
            launch_s=2097.9,
            generate_s=494.0,
            found=True),
    "people_again":
        Launch(
            run="20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="accidents_es.people",
            base="TinyLlama 1.1B",
            columns=9,
            fit=Fit(70, 908.9, 0.4171, 0.0809, "seconds", 10),
            requested=5927,
            drawn=6194,
            valid=6032,
            short=0,
            reasons={
                "domain:tipo_vehiculo": 67,
                "domain:tipo_persona": 29,
                "domain:lesividad": 19,
                "domain:rango_edad": 13,
                "domain:cod_lesividad": 11,
                "domain:sexo": 10,
                "invalid_json": 7,
                "truncated": 2,
                "type:person_no": 1,
                "range:person_no": 1,
                "unknown_column": 1,
                "type:cod_lesividad": 1,
            },
            launch_s=2097.9,
            generate_s=489.0),
    "certificates":
        Launch(
            run="20261211T192041Z-certificates-b5_nemo_safe_synthesizer-b5-smol",
            table="housing_es.certificates",
            base="SmolLM3 3B",
            columns=67,
            fit=Fit(16, 953.2, 0.8902, 0.6349, "seconds", 2),
            requested=150,
            drawn=1873,
            valid=0,
            short=150,
            reasons={
                "invalid_json": 1131,
                "domain:comarca": 208,
                "domain:zona_climatica": 102,
                "unknown_column": 77,
                "domain:nom_provincia": 65,
                "not_object": 58,
                "domain:codi_provincia": 56,
                "truncated": 55,
                "domain:us_edifici": 53,
                "missing_column": 16,
                "domain:codi_comarca": 13,
                "domain:eina_de_certificacio": 13,
                "duplicate_column": 13,
                "type:numero": 5,
                "type:pis": 2,
                "domain:motiu_de_la_certificacio": 1,
                "type:zona_climatica": 1,
                "domain:qualificaci_de_consum_d": 1,
                "range:metres_cadastre": 1,
                "type:escala": 1,
                "type:porta": 1,
            },
            launch_s=2778.4,
            generate_s=None),
    # thelook's star (2026-12-12): users, a ten-row table of distribution
    # centers (too few rows for a model: b2_library writes it), products,
    # orders and order_items, one relational launch of 200 users on the
    # final engine. Its four adapters were fitted by the first pass's launch
    # of the same model (4,475 s, four fits of fifteen minutes) and found.
    "thelook_users":
        Launch(
            run="20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="thelook_ecommerce.users",
            base="TinyLlama 1.1B",
            columns=14,
            fit=Fit(33, 926.0, 1.0254, 0.7917, "seconds", 10),
            requested=200,
            drawn=229,
            valid=201,
            short=0,
            reasons={
                "type:postal_code": 9,
                "range:age": 7,
                "invalid_json": 6,
                "domain:country": 4,
                "range:latitude": 1,
                "record_model": 1,
            },
            launch_s=692.5,
            generate_s=None,
            found=True),
    "thelook_orders":
        Launch(
            run="20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="thelook_ecommerce.orders",
            base="TinyLlama 1.1B",
            columns=7,
            fit=Fit(66, 913.0, 0.4575, 0.2827, "seconds", 10),
            requested=265,
            drawn=268,
            valid=266,
            short=0,
            reasons={
                "record_model": 2,
            },
            launch_s=692.5,
            generate_s=None,
            found=True),
    "thelook_products":
        Launch(
            run="20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="thelook_ecommerce.products",
            base="TinyLlama 1.1B",
            columns=7,
            fit=Fit(61, 909.6, 1.9696, 1.5597, "seconds", 10),
            requested=3203,
            drawn=5572,
            valid=3307,
            short=0,
            reasons={
                "invalid_json": 1163,
                "unknown_column": 707,
                "missing_column": 189,
                "duplicate_column": 86,
                "truncated": 56,
                "domain:category": 50,
                "type:cost": 8,
                "domain:department": 5,
                "range:cost": 1,
            },
            launch_s=692.5,
            generate_s=443.0,
            found=True),
    "thelook_order_items":
        Launch(
            run="20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2",
            table="thelook_ecommerce.order_items",
            base="TinyLlama 1.1B",
            columns=7,
            fit=Fit(51, 904.7, 0.6514, 0.4571, "seconds", 10),
            requested=380,
            drawn=519,
            valid=492,
            short=0,
            reasons={
                "truncated": 10,
                "range:inventory_item_id": 7,
                "invalid_json": 4,
                "domain:status": 2,
                "record_model": 2,
                "range:sale_price": 2,
            },
            launch_s=692.5,
            generate_s=None,
            found=True),
    # Who writes the free text (2026-12-12): thelook's product catalogue
    # (`thelook_text.catalog`: a name, a brand and an SKU among nine
    # columns), SmolLM3 3B, 300 rows, once with nemo.text_columns `model`
    # and once with `pool`. Two fits: the columns the model writes are part
    # of the adapter's key.
    "text_model":
        Launch(
            run="20261212T011250Z-catalog-b5_nemo_safe_synthesizer-b5-text-model",
            table="thelook_text.catalog",
            base="SmolLM3 3B",
            columns=9,
            fit=Fit(46, 909.4, 2.5917, 2.1636, "seconds", 10),
            requested=300,
            drawn=321,
            valid=302,
            short=0,
            reasons={
                "invalid_json": 10,
                "domain:category": 4,
                "range:id": 4,
                "domain:department": 1,
            },
            launch_s=1052.9,
            generate_s=None,
            variant="text by the model"),
    "text_pool":
        Launch(
            run="20261212T013100Z-catalog-b5_nemo_safe_synthesizer-b5-text-pool",
            table="thelook_text.catalog",
            base="SmolLM3 3B",
            columns=6,
            fit=Fit(103, 907.5, 1.6435, 0.9551, "seconds", 10),
            requested=300,
            drawn=451,
            valid=419,
            short=0,
            reasons={
                "truncated": 30,
                "domain:category": 2,
            },
            launch_s=974.4,
            generate_s=None,
            variant="text by the pool"),
    # The wide tables unguided again, on the final reader (2026-12-12), a few
    # rows each: `certificates` on the first pass's adapter, `applications`
    # on the 94-column adapter the guided launch below fitted.
    "certificates_again":
        Launch(
            run="20261212T003503Z-certificates-b5_nemo_safe_synthesizer-b5-smol-2",
            table="housing_es.certificates",
            base="SmolLM3 3B",
            columns=67,
            fit=Fit(16, 953.2, 0.8902, 0.6349, "seconds", 2),
            requested=40,
            drawn=250,
            valid=0,
            short=40,
            reasons={
                "domain:comarca": 63,
                "invalid_json": 58,
                "domain:zona_climatica": 27,
                "unknown_column": 22,
                "domain:codi_provincia": 22,
                "truncated": 17,
                "domain:us_edifici": 15,
                "domain:nom_provincia": 14,
                "domain:eina_de_certificacio": 5,
                "domain:codi_comarca": 4,
                "missing_column": 2,
                "domain:motiu_de_la_certificacio": 1,
            },
            launch_s=640.1,
            generate_s=None,
            found=True),
    "applications_again":
        Launch(
            run="20261212T004709Z-applications-b5_nemo_safe_synthesizer-b5-smol-2",
            table="mortgages.applications",
            base="SmolLM3 3B",
            columns=94,
            fit=Fit(13, 949.6, 0.6104, 0.4421, "seconds", 2),
            requested=40,
            drawn=300,
            valid=1,
            short=39,
            reasons={
                "invalid_json": 158,
                "domain:derived_msa_md": 30,
                "missing_column": 29,
                "unknown_column": 29,
                "truncated": 22,
                "range:application_id": 16,
                "duplicate_column": 4,
                "type:lei": 4,
                "type:application_id": 4,
                "type:derived_msa_md": 2,
                "domain:county_code": 1,
            },
            launch_s=709.5,
            generate_s=None,
            found=True),
    # The wide tables with each completion held to the record's schema
    # (nemo.record_guide: schema), 2026-12-12. `certificates` on the adapter
    # of the first pass, found. `applications` fitted again: with a column
    # of one value and NULLs now the model's, its plan has 94 columns.
    # `certificates_guided_first` is the first guided launch, whose schema
    # held the categories and not the numbers' ranges.
    "certificates_guided_first":
        Launch(
            run="20261211T232352Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided",
            table="housing_es.certificates",
            base="SmolLM3 3B",
            columns=67,
            fit=Fit(16, 953.2, 0.8902, 0.6349, "seconds", 2),
            requested=150,
            drawn=600,
            valid=4,
            short=146,
            reasons={
                "range:valor_aillaments_cte": 478,
                "range:valor_finestres_cte": 84,
                "range:valor_aillaments": 16,
                "range:any_construccio": 7,
                "range:metres_cadastre": 4,
                "range:utm_y": 3,
                "truncated": 3,
                "range:utm_x": 1,
            },
            launch_s=1268.8,
            generate_s=None,
            found=True,
            guide="schema"),
    "certificates_guided":
        Launch(
            run="20261211T235833Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided",
            table="housing_es.certificates",
            base="SmolLM3 3B",
            columns=67,
            fit=Fit(16, 953.2, 0.8902, 0.6349, "seconds", 2),
            requested=150,
            drawn=153,
            valid=151,
            short=0,
            reasons={"record_model": 2},
            launch_s=365.5,
            generate_s=None,
            found=True,
            guide="schema"),
    "applications_guided":
        Launch(
            run="20261212T000609Z-applications-b5_nemo_safe_synthesizer-b5-smol-guided",
            table="mortgages.applications",
            base="SmolLM3 3B",
            columns=94,
            fit=Fit(13, 949.6, 0.6104, 0.4421, "seconds", 2),
            requested=150,
            drawn=265,
            valid=153,
            short=0,
            reasons={
                "range:loan_amount": 46,
                "range:total_loan_costs": 35,
                "range:discount_points": 12,
                "truncated": 11,
                "range:property_value": 3,
                "range:total_points_and_fees": 3,
                "range:lender_credits": 2,
            },
            launch_s=1641.9,
            generate_s=None,
            guide="schema"),
    "applications":
        Launch(
            run="20261211T183016Z-applications-b5_nemo_safe_synthesizer-b5-smol",
            table="mortgages.applications",
            base="SmolLM3 3B",
            columns=92,
            fit=Fit(13, 916.4, 0.6257, 0.4534, "seconds", 2),
            requested=150,
            drawn=2405,
            valid=1,
            short=149,
            reasons={
                "invalid_json": 1879,
                "missing_column": 168,
                "domain:derived_msa_md": 104,
                "truncated": 79,
                "unknown_column": 64,
                "range:application_id": 51,
                "duplicate_column": 26,
                "type:application_id": 14,
                "type:lei": 8,
                "type:derived_msa_md": 8,
                "range:tract_owner_occupied_units": 1,
                "not_object": 1,
                "domain:county_code": 1,
            },
            launch_s=2934.0,
            generate_s=None),
}


class Keys(NamedTuple):
  """One parent-child edge of a relational launch, counted on the landed
    rows of the run's fixture (`runs/local_loop/<RUN>/fixture/`)."""
  launch: str  # key of LAUNCHES (the child's)
  edge: str
  parents: int  # parent rows landed
  children: int  # child rows landed
  duplicate_keys: int  # child rows sharing a primary key
  orphans: int  # child rows whose parent did not land
  per_parent: float  # children a parent, landed
  # The same in the source (`fk_fanout_measured`); None where the launch
  # did not measure that edge (its fan-out comes from another edge).
  per_parent_source: float | None


KEYS: tuple[Keys, ...] = (
    Keys("payments", "cards → transactions", 12, 4655, 0, 0, 387.9, 438.17),
    Keys("payments_seed1", "cards → transactions", 60, 32328, 0, 0, 538.8,
         438.17),
    Keys("payments_seed2", "cards → transactions", 60, 22842, 0, 0, 380.7,
         438.17),
    Keys("payments_seed3", "cards → transactions", 60, 28380, 0, 0, 473.0,
         438.17),
    # The parent came out short (173 of 300 asked): its children are those
    # of the parents that landed.
    Keys("people", "accidents → people", 173, 412, 0, 0, 2.38, 2.35),
    # The same model again at 2,500 accidents, after the fixes.
    Keys("people_again", "accidents → people", 2500, 5894, 0, 0, 2.36, 2.35),
    # thelook's star: five edges, a child of three parents among them.
    # "children a parent" counts the parents that have a child; the
    # source's is `fk_fanout_measured`'s mean where the launch measured it.
    Keys("thelook_products", "distribution_centers → products", 10, 3203, 0, 0,
         320.30, 341.00),
    Keys("thelook_orders", "users → orders", 200, 265, 0, 0, 1.64, 1.57),
    Keys("thelook_order_items", "orders → order_items", 265, 380, 0, 0, 1.43,
         1.43),
    Keys("thelook_order_items", "users → order_items", 200, 380, 0, 0, 2.35,
         None),
    Keys("thelook_order_items", "products → order_items", 3203, 380, 0, 0, 1.06,
         None),
)


class Spike(NamedTuple):
  """One fit and one sampling of the feasibility spike: NeMo Safe
    Synthesizer's own backend on Metal and vllm-metal serving its adapter,
    before any engine code existed. `accepted` counts records that are a
    JSON object of exactly the table's columns: the spike had no typed or
    domain checks."""
  table: str
  base: str
  columns: int
  tokens_per_record: int
  records_per_example: int
  steps: int
  fit_seconds: float
  loss_first: float
  loss_last: float
  peak_gb: float
  sequences: int  # completions asked of the server
  accepted_share: float  # of the records they held
  rows_per_second: float


# 2026-12-11, Apple M6 (32 GB), NeMo Safe Synthesizer 0.2.1, torch 2.13 on
# Metal, vllm-metal 0.34. Scratch scripts, not in the repository; the engine
# and the runtime were written from what they showed.
SPIKE: dict[str, Spike] = {
    "narrow":
        Spike("payments.transactions", "TinyLlama 1.1B", 10, 125, 10, 17, 315.7,
              0.921, 0.658, 18.4, 64, 0.998, 10.3),
    "wide":
        Spike("mortgages.applications", "SmolLM3 3B", 99, 1464, 2, 22, 1812.5,
              0.597, 0.261, 15.8, 24, 0.644, 0.12),
}


class Fix(NamedTuple):
  """One defect a launch on real data showed, as two launches of the same
    table: before the fix and after it (keys of LAUNCHES)."""
  what: str
  before: str
  after: str


FIXES: tuple[Fix, ...] = (
    Fix("an integer the model\nwrites as 3.0 is 3", "trips_before", "trips"),
    Fix("records on one line\nare each a record", "accidents",
        "accidents_again"),
    Fix("the guide holds a number\ninside its range",
        "certificates_guided_first", "certificates_guided"),
)

# The fourth defect is not about what is accepted: a column NULL in nearly
# every source row was left to b2_library as a constant and landed never
# NULL. `row.null_pattern_tvd` and `table.detection_auc` of
# `accidents_es.people`, in the first launch and in the one after the fix
# (LAUNCHES `people`, `people_again`). What is left after the fix is the
# model writing NULL in two columns less often than the source.
NULL_PATTERN_BEFORE, NULL_PATTERN_AFTER = 0.9973, 0.2038

# The fifth is about rows landed, not lines accepted: a timestamp with no
# offset in a batch failed the pipeline's check of the whole batch. Rows
# sampled and landed in the first seed of the payments sweep at 60 cards,
# before (`20261212T014749Z-…-b5-tiny-60`, 2,000 rows to the DLQ as
# `schema.column`; its third seed lost 5,000 and failed the gate) and after
# (LAUNCHES `payments_seed1`, none). Both found the same adapter.
STAMPS_BEFORE = (21808, 19808)
STAMPS_AFTER = (LAUNCHES["payments_seed1"].requested,
                LAUNCHES["payments_seed1"].requested)
PEOPLE_AUC_BEFORE, PEOPLE_AUC_AFTER = 1.0000, 0.7381


class Guided(NamedTuple):
  """One table of a five-table relational model on Dataflow (L4 workers,
    TinyLlama, an operator's project): the share of the records drawn that
    the engine accepted, on the same stored adapter, with
    `nemo.record_guide: off` (launch of 2026-12-16) and `schema`
    (2026-12-17). Sums of the launch's `nemo_sampled` milestones, valid over
    drawn, as its run report gives them: 1,081 of 1,162, 0 of 7, 3,237 of
    61,234 and 6,876 of 13,030 unguided; 1,015 of 1,021, 2,124 of 2,246,
    3,342 of 3,378, 6,134 of 6,152 and 8,883 of 11,377 guided. None: nothing
    was drawn, because the table's parent had landed no key."""
  table: str
  off: float | None
  schema: float


GUIDE_ON_DATAFLOW: tuple[Guided, ...] = (
    Guided("the root\n(its fit ended by itself)", 0.930, 0.994),
    Guided("a child whose adapter\nanswered with nothing", 0.000, 0.946),
    Guided("that table's child", None, 0.989),
    Guided("a child whose fit\nthe cap cut", 0.053, 0.997),
    Guided("that table's child\n(22 % of sequences end in whitespace)", 0.528,
           0.781),
)


class Text(NamedTuple):
  """One setting of nemo.text_columns on `thelook_text.catalog`: the
    evaluator's readings of the table and of its three text columns."""
  setting: str
  launch: str  # key of LAUNCHES
  auc: float  # table.detection_auc
  pmse: float  # table.pmse_ratio
  trend: float  # table.pair_trend_score
  coverage: float  # row.coverage
  # Per text column (name, brand, sku):
  copies: tuple[float, float, float]  # field.substantive_copy_rate
  novel: tuple[float, float, float]  # column.novelty_mass
  shape: tuple[float, float, float]  # field.shape_adherence


TEXT: tuple[Text, ...] = (
    Text("model", "text_model", 0.649, 2.6, 0.845, 0.873, (0.000, 0.017, 0.000),
         (1.000, 0.659, 1.000), (0.023, 0.853, 0.000)),
    Text("pool", "text_pool", 0.980, 9.9, 0.933, 0.940, (0.000, 0.000, 0.000),
         (1.000, 1.000, 1.000), (1.000, 1.000, 0.090)),
)


class Beside(NamedTuple):
  """One engine on one table, at the size of the stored sweeps: the
    evaluator's readings, means over the runs."""
  table: str
  asked: str  # what a launch asked for
  engine: str  # key of ENGINES
  sweep: str  # the stored sweep's label, or the campaign run's
  runs: int
  auc: float  # table.detection_auc; 0.5 is no better than chance
  pmse: float  # table.pmse_ratio
  trend: float  # table.pair_trend_score; 1 is the source
  coverage: float  # row.coverage: source rows with a synthetic neighbour
  density: float  # row.density: synthetic rows near the source
  # row.null_pattern_tvd: the total variation distance between the NULL
  # patterns of landed and source rows; 0 is the source. None: not read
  # on that table.
  null_pattern: float | None
  worst_rule: float  # the most broken of the rules the source obeys
  near_match: float  # row.near_match_rate
  dcr: float  # row.dcr_train_holdout_share; 0.5 is no leak


# The other engines: their latest stored five-seed sweeps on each table
# (`runs/local_loop/_sweeps/`). b5: ONE campaign run at the same size, on
# an adapter the clock stopped after fifteen minutes.
BESIDE: tuple[Beside, ...] = (
    Beside("accidents_es.people", "2,500 accidents", "b2", "b2v2-copula", 5,
           0.776, 0.99, 0.888, 0.943, 0.759, 0.007, 0.000, 0.277, 0.503),
    Beside("accidents_es.people", "2,500 accidents", "b3", "b3-fixed", 5, 0.678,
           1.69, 0.922, 0.977, 0.804, 0.017, 0.038, 0.219, 0.507),
    Beside("accidents_es.people", "2,500 accidents", "b4", "b4", 5, 0.600,
           203.8, 0.891, 0.105, 0.027, 0.997, 0.066, 0.638, 0.448),
    Beside("accidents_es.people", "2,500 accidents", "b5", "people_again", 1,
           0.738, 32.8, 0.874, 0.936, 0.973, 0.204, 0.002, 0.118, 0.501),
    Beside("nyc_taxi.trips", "5,000 rows", "b1", "default-is-coupled", 5, 0.907,
           1.13, 0.910, 0.808, 0.523, 0.003, 0.013, 0.000, 0.507),
    Beside("nyc_taxi.trips", "5,000 rows", "b2", "sdgx_copula-hashed-seeds", 5,
           1.000, 65.5, 0.828, 0.033, 0.017, 0.001, 0.412, 0.000, 0.495),
    Beside("nyc_taxi.trips", "5,000 rows", "b5", "trips_again", 1, 0.960, 30.8,
           0.811, 0.506, 0.285, 0.023, 0.004, 0.000, 0.496),
    # The wide tables. The other engines at 5,000 rows; b5 at 150 rows,
    # guided, on an adapter of a dozen optimizer steps. The pMSE ratio and
    # the two neighbour readings move with the number of rows landed, so
    # across these sizes only the classifier, the pair trend and the rules
    # read alike.
    Beside("housing_es.certificates", "5,000 rows", "b1", "b39-codes-qwen", 3,
           0.998, 16.8, 0.887, 0.053, 0.014, None, 0.874, 0.000, 0.505),
    Beside("housing_es.certificates", "5,000 rows", "b2", "b2v2-copula", 5,
           0.999, 32.4, 0.890, 0.097, 0.027, None, 1.000, 0.000, 0.503),
    Beside("housing_es.certificates", "5,000 rows", "b3", "b3-fixed", 5, 0.999,
           19.4, 0.923, 0.275, 0.101, None, 1.000, 0.000, 0.509),
    Beside("housing_es.certificates", "150 rows, guided", "b5",
           "certificates_guided", 1, 0.996, 1.3, 0.674, 0.033, 0.017, None,
           0.987, 0.000, 0.537),
    Beside("mortgages.applications", "5,000 rows", "b2", "b2v2-copula", 5,
           0.996, 24.8, 0.917, 0.048, 0.013, None, 0.820, 0.000, 0.496),
    Beside("mortgages.applications", "5,000 rows", "b3", "b3-fixed", 5, 0.992,
           20.2, 0.920, 0.444, 0.191, None, 1.000, 0.000, 0.506),
    Beside("mortgages.applications", "150 rows, guided", "b5",
           "applications_guided", 1, 1.000, 1.2, 0.718, 0.000, 0.000, None,
           1.000, 0.000, 0.533),
)


class Probe(NamedTuple):
  """A few completions of one stored adapter, read by structure only: a
    scratch script asked the local server for them as the engine does and
    counted. No text of a completion was read or kept, since two of the
    tables may not leave the machine."""
  table: str
  columns: int
  steps: int  # the adapter's optimizer steps
  guide: str  # nemo.record_guide of the requests
  requests: int
  seconds: int  # for all the requests, sent together
  complete: int  # records with every column of the table
  in_domain: int  # of those, every low-cardinality value one its column has
  values: int  # low-cardinality values in the complete records
  values_in_domain: int  # of those, one the source column has


# 2026-12-11, the adapters of the campaign's two wide launches (SmolLM3 3B,
# fifteen minutes of fit each), sixteen requests each. "Low-cardinality" is
# a column with at most 200 distinct values in the source: 35 of the 67
# columns of `certificates`, 74 of the 92 of `applications`. The guided
# requests carried the schema NeMo derives for the table (the adapter's
# `dataset_schema.json`), one record each.
PROBES: tuple[Probe, ...] = (
    Probe("housing_es.certificates", 67, 16, "off", 16, 150, 29, 0, 739, 418),
    Probe("housing_es.certificates", 67, 16, "schema", 16, 60, 15, 14, 399,
          398),
    Probe("mortgages.applications", 92, 13, "off", 16, 174, 8, 0, 439, 237),
)


class Reading(NamedTuple):
  """One engine on `payments.transactions`, the evaluator's readings: means
    over the runs."""
  runs: int
  cards: int  # root rows asked of the launch
  rows: int  # transactions landed (mean)
  auc: float  # table.detection_auc; 0.5 is no better than chance
  coverage: float  # row.coverage: source rows with a synthetic neighbour
  trend: float  # table.pair_trend_score; 1 is the source
  zip_state: float | None  # share of rows breaking zip -> merchant_state
  zip_city: float | None  # share of rows breaking zip -> merchant_city
  pmse: float  # table.pmse_ratio
  dcr: float  # row.dcr_train_holdout_share; 0.5 is no leak


# The other engines: their latest stored five-seed sweeps on this table
# (b1-master, b2v2-copula, b3-fixed; 60 cards asked, about 26,000
# transactions landed). b1's sweep predates the rule readings. b5: the
# means of its three-seed sweep at 60 cards (LAUNCHES `payments_seed1` to
# `payments_seed3`, `sweep.json`), one adapter fitted for fifteen minutes.
PAYMENTS_SEEDS = ("payments_seed1", "payments_seed2", "payments_seed3")
PAYMENTS: dict[str, Reading] = {
    "b1":
        Reading(5, 60, 26000, 0.999, 0.044, 0.677, None, None, 152.4, 0.511),
    "b2":
        Reading(5, 60, 26000, 0.908, 0.001, 0.970, 1.000, 1.000, 552.0, 0.494),
    "b3":
        Reading(5, 60, 26000, 0.999, 0.046, 0.693, 0.957, 1.000, 162.3, 0.509),
    "b5":
        Reading(
            len(PAYMENTS_SEEDS), 60,
            round(
                sum(LAUNCHES[key].requested for key in PAYMENTS_SEEDS) /
                len(PAYMENTS_SEEDS)), 0.7605, 0.1942, 0.9388, 0.0009, 0.0215,
            52.68, 0.5121),
}

# ============================================================================
# Figures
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
  # Placed in inches from the top edge, so a short figure does not clip them.
  height = fig.get_figheight()
  fig.text(
      0.015, 1 - 0.3 / height, text, color=INK, fontsize=12.5, fontweight="600")
  fig.text(0.015, 1 - 0.52 / height, sub, color=MUTED, fontsize=9.5)


def _legend(ax, tones, labels):
  """The parts of a stacked bar, named above the plot."""
  handles = [plt.Rectangle((0, 0), 1, 1, color=tone) for tone in tones]
  legend = ax.legend(
      handles,
      labels,
      loc="lower left",
      bbox_to_anchor=(0.0, 1.0),
      ncol=len(labels),
      frameon=False,
      fontsize=8.5,
      handlelength=1.1,
      handleheight=0.9,
      columnspacing=1.6)
  for text in legend.get_texts():
    text.set_color(INK)


def _save(fig, name: str) -> None:
  path = ASSETS / f"b5-nemo-{name}.png"
  fig.savefig(path, dpi=170, facecolor=SURFACE)
  plt.close(fig)
  print(f"wrote {path}")


def _share(value: float) -> str:
  if value >= ONE_DECIMAL_BELOW or value == 0:
    return f"{100 * value:.0f}%"
  return f"{100 * value:.1f}%"


def fig_realism():
  """Four readings of one table, one panel each, an engine a row."""
  panels = (
      ("auc", "a classifier tells the rows\nfrom the source (AUC)", (0.5, 1.0),
       lambda v: f"{v:.2f}", "0.5 is chance: lower is closer"),
      ("coverage", "source rows with a\nsynthetic neighbour", (0.0, 0.4),
       _share, "higher is better"),
      ("zip_city", "rows that break\nzip → city", (0.0, 1.0), _share,
       "the source breaks none: lower is better"),
      ("trend", "pair trend score", (0.0, 1.0), lambda v: f"{v:.2f}",
       "1 is the source: higher is better"),
  )
  engines = [e for e in ENGINES if e in PAYMENTS]
  fig, axes = plt.subplots(1, len(panels), figsize=(12.4, 4.0), sharey=True)
  for ax, (field, title, limits, fmt, sense) in zip(axes, panels, strict=True):
    _style(ax)
    low, high = limits
    for row, engine in enumerate(engines):
      value = getattr(PAYMENTS[engine], field)
      if value is None:
        ax.text(
            low + 0.02 * (high - low),
            row,
            "not read by that sweep",
            va="center",
            color=MUTED,
            fontsize=8.5)
        continue
      ax.barh(
          row,
          value - low,
          left=low,
          color=ENGINES[engine][1],
          height=0.6,
          edgecolor=SURFACE,
          linewidth=2)
      ax.text(
          max(value, low) + 0.025 * (high - low),
          row,
          fmt(value),
          va="center",
          color=INK,
          fontsize=9)
    ax.set_xlim(low, high + 0.2 * (high - low))
    ticks = [low, (low + high) / 2, high]
    ax.set_xticks(ticks, [_share(t) for t in ticks]
                  if fmt is _share else [f"{t:g}" for t in ticks])
    ax.set_title(title, color=INK, fontsize=9.5, loc="left")
    ax.set_xlabel(sense, color=MUTED, fontsize=8.5)
  axes[0].set_yticks(
      range(len(engines)), [ENGINES[e][0] for e in engines],
      color=INK,
      fontsize=9.5)
  axes[0].invert_yaxis()
  b5 = PAYMENTS["b5"]
  _suptitle(
      fig, "On the card payments, the fine-tuned row model's rows are the "
      "hardest to tell from the source",
      f"payments.transactions, the evaluator's readings, {b5.cards} cards "
      f"asked · b1, b2, b3: means of 5 seeds · b5: means of {b5.runs} "
      f"seeds, {b5.rows:,} rows a seed on average, one adapter")
  fig.subplots_adjust(left=0.165, right=0.99, top=0.72, bottom=0.15, wspace=0.1)
  _save(fig, "realism")


def _groups(launch: Launch) -> list[tuple[str, int]]:
  """A launch's records by fate: accepted, then refused by kind."""
  malformed = sum(launch.reasons.get(r, 0) for r in MALFORMED)
  columns = sum(launch.reasons.get(r, 0) for r in WRONG_COLUMNS)
  refused = launch.drawn - launch.valid
  return [("accepted", launch.valid), ("not a JSON record", malformed),
          ("wrong columns", columns),
          ("a value outside its type, domain or range",
           refused - malformed - columns)]


# The campaign's tables, each fitted for fifteen minutes on this machine:
# the launch of each on the engine as it is after the campaign's fixes,
# where there is one.
CAMPAIGN = ("thelook_orders", "thelook_order_items", "thelook_products",
            "thelook_users", "text_pool", "text_model", "people_again",
            "payments_seed1", "accidents_again", "trips_again",
            "certificates_again", "certificates_guided", "applications_again",
            "applications_guided")


def fig_tables():
  """Per campaign table, by width: what the engine accepted of what the
    model wrote, and the rows that landed of those asked."""
  shown = sorted((k for k in CAMPAIGN if k in LAUNCHES),
                 key=lambda k:
                 (LAUNCHES[k].columns, LAUNCHES[k].table, LAUNCHES[k].guide))
  fig, ax = plt.subplots(figsize=(12.4, 0.62 * len(shown) + 1.9))
  _style(ax)
  tones = [ENGINES["b5"][1], "#5b6672", "#8a96a3", REFUSED_GREY]
  for row, key in enumerate(shown):
    launch = LAUNCHES[key]
    left = 0.0
    for (_, count), tone in zip(_groups(launch), tones, strict=True):
      share = count / launch.drawn
      ax.barh(
          row,
          share,
          left=left,
          color=tone,
          height=0.6,
          edgecolor=SURFACE,
          linewidth=2)
      if share >= LABEL_FROM_SHARE:
        ax.text(
            left + share / 2,
            row,
            _share(share),
            ha="center",
            va="center",
            color=SURFACE if tone != REFUSED_GREY else INK,
            fontsize=8.5)
      left += share
    fit = launch.fit
    assert fit is not None
    guided = " · guided" if launch.guide == "schema" else ""
    if launch.variant:
      guided = f" · {launch.variant}"
    ax.text(
        -0.012,
        row, f"{launch.table}{guided}\n{launch.columns} columns · "
        f"{fit.steps} steps · {launch.base}",
        ha="right",
        va="center",
        color=INK,
        fontsize=8.5)
    landed = launch.requested - launch.short
    ax.text(
        1.012,
        row,
        f"{landed:,} of {launch.requested:,} rows landed",
        va="center",
        color=INK,
        fontsize=9)
  _legend(ax, tones, [label for label, _ in _groups(LAUNCHES[shown[0]])])
  ax.set_xlim(0, 1)
  ax.set_ylim(len(shown) - 0.5, -0.5)
  ax.set_yticks([])
  ax.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0", "25%", "50%", "75%", "100%"])
  ax.set_xlabel("share of what the completions held", color=MUTED, fontsize=9.5)
  _suptitle(
      fig, "Fifteen minutes of fit land the narrow tables; the wide ones land "
      "only held to the record's schema",
      "one launch a table, nemo.fit_seconds_cap 900, on Metal · tables by "
      "the number of columns the model writes · a refused record is drawn "
      "again within four draws a row, never repaired")
  fig.subplots_adjust(
      left=0.235,
      right=0.83,
      top=1 - 1.15 / fig.get_figheight(),
      bottom=0.62 / fig.get_figheight())
  _save(fig, "tables")


# One table, one base model, one reference sample: only the fit's cap moves.
FIT_LENGTHS = ("cap120", "cap240", "cap600", "cap900")


def fig_fit_length():
  """What a longer fit buys on one narrow table: the accepted share of the
    lines the model writes, against the seconds the fit was given."""
  shown = [LAUNCHES[key] for key in FIT_LENGTHS if key in LAUNCHES]
  if not shown:
    return
  fig, ax = plt.subplots(figsize=(8.6, 4.2))
  _style(ax, axis="y")
  seconds = [launch.fit.seconds for launch in shown if launch.fit]
  shares = [launch.valid / launch.drawn for launch in shown]
  ax.plot(
      seconds,
      shares,
      color=ENGINES["b5"][1],
      linewidth=2,
      marker="o",
      markersize=8,
      markeredgecolor=SURFACE,
      markeredgewidth=2)
  for launch, at, share in zip(shown, seconds, shares, strict=True):
    assert launch.fit is not None
    ax.annotate(
        f"{_share(share)}\n{launch.fit.steps} steps", (at, share),
        textcoords="offset points",
        xytext=(0, 12),
        ha="center",
        color=INK,
        fontsize=9)
  ax.set_ylim(0, 1.18)
  ax.set_xlim(0, max(seconds) * 1.1)
  ax.set_yticks([0, 0.25, 0.5, 0.75, 1], ["0", "25%", "50%", "75%", "100%"])
  ticks = [launch.fit.seconds for launch in shown if launch.fit]
  ax.set_xticks(ticks, [f"{t / 60:.0f} min" for t in ticks])
  ax.set_xlabel("the fit, on this machine", color=MUTED, fontsize=9.5)
  ax.set_ylabel(
      "lines the engine accepts", color=MUTED, fontsize=9.5, labelpad=8)
  first, last = shown[0], shown[-1]
  _suptitle(
      fig, f"A longer fit: from {_share(first.valid / first.drawn)} of the "
      f"lines accepted to {_share(last.valid / last.drawn)}",
      f"{first.table}, {first.columns} columns, {first.base} · "
      "nemo.fit_seconds_cap is the only setting that moves")
  fig.subplots_adjust(left=0.11, right=0.97, top=0.78, bottom=0.14)
  _save(fig, "fit-length")


def _before_after(ax, values: tuple[float, float], labels: tuple[str, str],
                  title: str, reading: str) -> None:
  """One reading before and after a fix: two bars, the second in b5's hue."""
  _style(ax)
  for at, (value, label) in enumerate(zip(values, labels, strict=True)):
    ax.barh(
        at,
        value,
        color=REFUSED_GREY if at == 0 else ENGINES["b5"][1],
        height=0.62,
        edgecolor=SURFACE,
        linewidth=2)
    ax.text(value + 0.02, at, label, va="center", color=INK, fontsize=8.5)
  ax.set_xlim(0, 1.45)
  ax.set_ylim(1.6, -0.6)
  ax.set_yticks([])
  ax.set_xticks([0, 0.5, 1], ["0", "50%", "100%"])
  ax.set_title(title, color=INK, fontsize=8.5, loc="left")
  ax.set_xlabel(reading, color=MUTED, fontsize=9)


def fig_fixes():
  """Before and after each defect the first launches found."""
  fig = plt.figure(figsize=(12.4, 6.4))
  grid = fig.add_gridspec(2, 2, width_ratios=[2.4, 1], hspace=1.25)
  left = fig.add_subplot(grid[:, 0])
  nulls = fig.add_subplot(grid[0, 1])
  stamps = fig.add_subplot(grid[1, 1])
  tones = [ENGINES["b5"][1], "#5b6672", "#8a96a3", REFUSED_GREY]
  _style(left)
  row = 0
  ticks: list[tuple[float, str]] = []
  for fix in FIXES:
    for when, key in (("before", fix.before), ("after", fix.after)):
      launch = LAUNCHES[key]
      start = 0.0
      for (_, count), tone in zip(_groups(launch), tones, strict=True):
        share = count / launch.drawn
        left.barh(
            row,
            share,
            left=start,
            color=tone,
            height=0.62,
            edgecolor=SURFACE,
            linewidth=2)
        if share >= LABEL_FROM_SHARE:
          left.text(
              start + share / 2,
              row,
              _share(share),
              ha="center",
              va="center",
              color=SURFACE if tone != REFUSED_GREY else INK,
              fontsize=8.5)
        start += share
      landed = launch.requested - launch.short
      left.text(
          1.012,
          row,
          f"{when}: {landed:,} of {launch.requested:,} rows",
          va="center",
          color=INK,
          fontsize=8.5)
      row += 1
    ticks.append((row - 1.5, f"{LAUNCHES[fix.after].table}\n{fix.what}"))
    row += 0.6
  _legend(left, tones,
          [label for label, _ in _groups(LAUNCHES[FIXES[0].after])])
  left.set_xlim(0, 1)
  left.set_ylim(row - 0.9, -0.6)
  left.set_yticks([at for at, _ in ticks], [name for _, name in ticks],
                  color=INK,
                  fontsize=8.5)
  left.set_xticks([0, 0.5, 1], ["0", "50%", "100%"])
  left.set_xlabel("share of what the completions held", color=MUTED, fontsize=9)

  _before_after(
      nulls, (NULL_PATTERN_BEFORE, NULL_PATTERN_AFTER),
      (f"before: {_share(NULL_PATTERN_BEFORE)}",
       f"after: {_share(NULL_PATTERN_AFTER)}"),
      "accidents_es.people\na column of one value and NULLs\nis the model's",
      "distance between the NULL patterns of\nlanded and source rows "
      "(total variation)")
  landed = (STAMPS_BEFORE[1] / STAMPS_BEFORE[0],
            STAMPS_AFTER[1] / STAMPS_AFTER[0])
  _before_after(
      stamps, landed,
      (f"before: {_share(landed[0])}", f"after: {_share(landed[1])}"),
      "payments.transactions, 60 cards\na timestamp is an instant in UTC;\n"
      "one with no offset is refused", "rows landed of the rows sampled")
  _suptitle(
      fig, "Five defects that launches on real tables found, before and "
      "after each fix",
      "the same adapter before and after, but for the NULL pattern, where "
      "the column was fitted again: a fix to how a completion is read or "
      "guided needs no new fit")
  fig.subplots_adjust(
      left=0.2,
      right=0.985,
      top=1 - 1.25 / fig.get_figheight(),
      bottom=0.72 / fig.get_figheight(),
      wspace=0.42)
  _save(fig, "fixes")


def fig_launch():
  """Where a launch's seconds go: cold, and with its adapter found."""
  shown = [("smoke", "first launch:\nthe adapter is fitted"),
           ("smoke_again", "the same launch again:\nthe adapter is found")]
  fig, ax = plt.subplots(figsize=(11.6, 3.2))
  _style(ax)
  tones = [ENGINES["b5"][1], "#5b6672", REFUSED_GREY]
  labels = ("fit", "rows through the adapter", "the rest of the launch")
  longest = max(LAUNCHES[key].launch_s for key, _ in shown)
  for row, (key, name) in enumerate(shown):
    launch = LAUNCHES[key]
    fit_s = launch.fit.seconds if launch.fit else 0.0
    rows_s = launch.generate_s or 0.0
    parts = (fit_s, rows_s, launch.launch_s - fit_s - rows_s)
    left = 0.0
    for seconds, tone in zip(parts, tones, strict=True):
      if seconds <= 0:
        continue
      ax.barh(
          row,
          seconds,
          left=left,
          color=tone,
          height=0.56,
          edgecolor=SURFACE,
          linewidth=2)
      if seconds / longest >= LABEL_FROM_WIDTH:
        ax.text(
            left + seconds / 2,
            row,
            f"{seconds / 60:.1f} min",
            ha="center",
            va="center",
            color=SURFACE if tone != REFUSED_GREY else INK,
            fontsize=8.5)
      left += seconds
    ax.text(
        left + 0.012 * longest,
        row,
        f"{launch.launch_s / 60:.1f} min · {launch.requested:,} rows",
        va="center",
        color=INK,
        fontsize=9)
    ax.text(
        -0.012 * longest,
        row,
        name,
        ha="right",
        va="center",
        color=INK,
        fontsize=9)
  _legend(ax, tones, labels)
  ax.set_xlim(0, longest * 1.2)
  ax.set_ylim(len(shown) - 0.5, -0.5)
  ax.set_yticks([])
  ticks = list(range(0, int(longest) + 1, 60))
  ax.set_xticks(ticks, [f"{t // 60}" for t in ticks])
  ax.set_xlabel("minutes", color=MUTED, fontsize=9.5)
  _suptitle(
      fig, "A cold launch is mostly the fit; a launch that finds its adapter "
      "is generation only",
      "payments.transactions, 300 rows, on the local stack · the fit is "
      "capped by nemo.fit_seconds_cap (4 min here) · the adapter is keyed by "
      "what decides it")
  fig.subplots_adjust(left=0.2, right=0.99, top=0.64, bottom=0.2)
  _save(fig, "launch")


# ============================================================================
# Tables
# ============================================================================


def fig_guide():
  """The share of records accepted per table, guide off and on (ADR 0054
    D15)."""
  tables = GUIDE_ON_DATAFLOW
  fig, ax = plt.subplots(figsize=(9.2, 4.3))
  fig.subplots_adjust(left=0.3, right=0.97, top=0.76, bottom=0.13)
  _style(ax)
  hue = ENGINES["b5"][1]
  for at, table in enumerate(tables):
    for offset, value, tone in ((-0.2, table.off, REFUSED_GREY),
                                (0.2, table.schema, hue)):
      shown = value or 0.0
      ax.barh(
          at + offset,
          shown,
          color=tone,
          height=0.36,
          edgecolor=SURFACE,
          linewidth=2)
      # One decimal: 99.7 % and 100 % are not the same launch.
      label = ("no parent key: nothing drawn"
               if value is None else f"{100 * value:.1f}%")
      ax.text(
          shown + 0.015,
          at + offset,
          label,
          va="center",
          color=INK,
          fontsize=8.5)
  ax.set_yticks(
      range(len(tables)), [table.table for table in tables],
      color=INK,
      fontsize=8.5)
  ax.set_ylim(len(tables) - 0.4, -0.6)
  ax.set_xlim(0, 1.32)
  ax.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0", "25%", "50%", "75%", "100%"])
  ax.set_xlabel(
      "records the engine accepted, of the records drawn",
      color=MUTED,
      fontsize=9)
  _legend(
      ax, (REFUSED_GREY, hue),
      ("record_guide: off (2026-12-16)", "record_guide: schema (2026-12-17)"))
  _suptitle(
      fig, "Held to the record's schema, an adapter that wrote nothing "
      "landed its table",
      "Five tables of one relational model on Dataflow (L4, TinyLlama), the "
      "same stored adapters in both launches")
  _save(fig, "guide")


def launches_table() -> str:
  lines = [
      "| table | launch | base model | columns the model writes | optimizer "
      "steps | fit | loss | record guide | lines written | accepted | rows "
      "landed of asked |",
      "|---|---|---|---:|---:|---:|---|---|---:|---:|---:|",
  ]
  for launch in LAUNCHES.values():
    fit = launch.fit
    steps = str(fit.steps) if fit else "found"
    if fit and launch.found:
      steps += " (found)"
    seconds = f"{fit.seconds:,.0f} s" if fit else "—"
    loss = f"{fit.loss_first:.2f} → {fit.loss_last:.2f}" if fit else "—"
    accepted = 100 * launch.valid / launch.drawn
    landed = launch.requested - launch.short
    lines.append(
        f"| `{launch.table}` | `{launch.run}` | {launch.base} | "
        f"{launch.columns} | {steps} | {seconds} | {loss} | `{launch.guide}` | "
        f"{launch.drawn:,} | "
        f"{launch.valid:,} ({accepted:.0f} %) | {landed:,} of "
        f"{launch.requested:,} |")
  return "\n".join(lines)


def keys_table() -> str:
  lines = [
      "| edge | parents landed | children landed | rows sharing a primary "
      "key | children without their parent | children a parent that has "
      "one | in the source |",
      "|---|---:|---:|---:|---:|---:|---:|",
  ]
  for keys in KEYS:
    source = ("not measured" if keys.per_parent_source is None else
              f"{keys.per_parent_source:,.2f}")
    lines.append(
        f"| {keys.edge} | {keys.parents:,} | {keys.children:,} | "
        f"{keys.duplicate_keys} | {keys.orphans} | {keys.per_parent:,.2f} | "
        f"{source} |")
  return "\n".join(lines)


def readings_table() -> str:
  lines = [
      "| engine | runs | cards asked | detection AUC | pMSE ratio | "
      "source rows with a neighbour | pair trend | breaks zip → state | "
      "breaks zip → city | closer to the sample than to held-out rows |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]

  def share(value):
    return "not read" if value is None else f"{100 * value:.1f} %"

  for engine, reading in PAYMENTS.items():
    lines.append(
        f"| `{ENGINES[engine][0]}` | {reading.runs} | {reading.cards} | "
        f"{reading.auc:.3f} | {reading.pmse:,.1f} | "
        f"{100 * reading.coverage:.1f} % | {reading.trend:.3f} | "
        f"{share(reading.zip_state)} | {share(reading.zip_city)} | "
        f"{reading.dcr:.3f} |")
  return "\n".join(lines)


def refusals_table() -> str:
  """Each launch's refusals: its five most frequent reasons, and the rest
    as one count."""
  lines = [
      "| table | launch | lines refused | most frequent reasons |",
      "|---|---|---:|---|",
  ]
  for launch in LAUNCHES.values():
    ranked = sorted(launch.reasons.items(), key=lambda item: -item[1])
    named = ", ".join(
        f"`{reason}` {count:,}" for reason, count in ranked[:TOP_REASONS])
    rest = sum(count for _, count in ranked[TOP_REASONS:])
    if rest:
      named += f", others {rest:,}"
    lines.append(f"| `{launch.table}` | `{launch.run}` | "
                 f"{launch.drawn - launch.valid:,} | {named} |")
  return "\n".join(lines)


def spike_table() -> str:
  lines = [
      "| table | base model | columns | tokens a record | records an "
      "example | optimizer steps | fit | loss | peak memory | completions "
      "| well-formed records | rows a second |",
      "|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|",
  ]
  for spike in SPIKE.values():
    lines.append(
        f"| `{spike.table}` | {spike.base} | {spike.columns} | "
        f"{spike.tokens_per_record:,} | {spike.records_per_example} | "
        f"{spike.steps} | {spike.fit_seconds:,.0f} s | "
        f"{spike.loss_first:.2f} → {spike.loss_last:.2f} | "
        f"{spike.peak_gb:.1f} GB | {spike.sequences} | "
        f"{100 * spike.accepted_share:.1f} % | {spike.rows_per_second:g} |")
  return "\n".join(lines)


def fixes_table() -> str:
  lines = [
      "| table | the fix | before | after |",
      "|---|---|---|---|",
  ]

  def reading(key: str) -> str:
    launch = LAUNCHES[key]
    landed = launch.requested - launch.short
    return (f"{100 * launch.valid / launch.drawn:.0f} % of lines accepted, "
            f"{landed:,} of {launch.requested:,} rows landed")

  for fix in FIXES:
    what = fix.what.replace("\n", " ")
    lines.append(f"| `{LAUNCHES[fix.after].table}` | {what} | "
                 f"{reading(fix.before)} | {reading(fix.after)} |")
  lines.append(
      "| `payments.transactions` | a timestamp is an instant in UTC; one with "
      f"no offset is refused | {STAMPS_BEFORE[1]:,} of {STAMPS_BEFORE[0]:,} "
      f"rows sampled landed | {STAMPS_AFTER[1]:,} of {STAMPS_AFTER[0]:,} |")
  lines.append(
      "| `accidents_es.people` | a column of one value and NULLs is the "
      f"model's | NULL-pattern distance {100 * NULL_PATTERN_BEFORE:.1f} %, "
      f"detection AUC {PEOPLE_AUC_BEFORE:.2f} | "
      f"{100 * NULL_PATTERN_AFTER:.1f} %, {PEOPLE_AUC_AFTER:.2f} |")
  return "\n".join(lines)


def text_table() -> str:
  lines = [
      "| `nemo.text_columns` | columns the model writes | optimizer steps | "
      "detection AUC | pMSE ratio | pair trend | source rows with a "
      "neighbour | copies of a source value (name / brand / sku) | values "
      "the source has not (name / brand / sku) | values of the source's "
      "shape (name / brand / sku) |",
      "|---|---:|---:|---:|---:|---:|---:|---|---|---|",
  ]

  def three(values: tuple[float, float, float]) -> str:
    return " / ".join(f"{100 * value:.1f} %" for value in values)

  for row in TEXT:
    launch = LAUNCHES[row.launch]
    assert launch.fit is not None
    lines.append(f"| `{row.setting}` | {launch.columns} | {launch.fit.steps} | "
                 f"{row.auc:.3f} | {row.pmse:.1f} | {row.trend:.3f} | "
                 f"{100 * row.coverage:.1f} % | {three(row.copies)} | "
                 f"{three(row.novel)} | {three(row.shape)} |")
  return "\n".join(lines)


def beside_table() -> str:
  lines = [
      "| table | asked | engine | runs | detection AUC | pMSE ratio | pair "
      "trend | source rows with a neighbour | synthetic rows near the "
      "source | NULL-pattern distance to the source | most broken rule | "
      "rows next to a source row | closer to the sample than to held-out "
      "rows |",
      "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
  ]
  for row in BESIDE:
    nulls = ("not read"
             if row.null_pattern is None else f"{100 * row.null_pattern:.1f} %")
    lines.append(
        f"| `{row.table}` | {row.asked} | `{ENGINES[row.engine][0]}` | "
        f"{row.runs} | {row.auc:.3f} | {row.pmse:,.1f} | {row.trend:.3f} | "
        f"{100 * row.coverage:.1f} % | {100 * row.density:.1f} % | "
        f"{nulls} | {100 * row.worst_rule:.1f} % | "
        f"{100 * row.near_match:.1f} % | {row.dcr:.3f} |")
  return "\n".join(lines)


def probes_table() -> str:
  lines = [
      "| table | columns | optimizer steps | `nemo.record_guide` | requests "
      "| seconds | records with every column | of those, every category one "
      "its column has | categories one their column has |",
      "|---|---:|---:|---|---:|---:|---:|---:|---:|",
  ]
  for probe in PROBES:
    share = 100 * probe.values_in_domain / probe.values
    lines.append(
        f"| `{probe.table}` | {probe.columns} | {probe.steps} | "
        f"`{probe.guide}` | {probe.requests} | {probe.seconds} | "
        f"{probe.complete} | {probe.in_domain} | {probe.values_in_domain:,} "
        f"of {probe.values:,} ({share:.0f} %) |")
  return "\n".join(lines)


TABLES = {
    "spike": spike_table,
    "launches": launches_table,
    "keys": keys_table,
    "probes": probes_table,
    "beside": beside_table,
    "fixes": fixes_table,
    "text": text_table,
    "readings": readings_table,
    "refusals": refusals_table,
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
  # Neighbours in the fixed order touch in every grouped figure; every mark
  # is also labelled, so no pair relies on hue.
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
  fig_realism()
  fig_tables()
  fig_fit_length()
  fig_fixes()
  fig_launch()
  fig_guide()


if __name__ == "__main__":
  main()
