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
"""Skewed, partitioned source tables for the local emulators: NYC taxi trips.

    uv run python scripts/local/skew_scenarios.py fetch        # once, 18 MB
    uv run python scripts/local/skew_scenarios.py check
    uv run python scripts/local/seed_emulators.py --scenario all

`thelook_ecommerce` gives the local stack its relational shapes. This module
gives it the shapes a single wide table has, the ones a generator that draws
each column on its own cannot reproduce:

  one fact stored twice      `pickup_datetime` and `data_file_month`
  an ordered pair            `pickup_datetime` <= `dropoff_datetime`
  a sum of parts, nearly     `total_amount` is the other amounts added up,
                             plus a surcharge the table has no column for
                             (2.50 on two trips in three)
  columns NULL together      `passenger_count`, `rate_code`,
                             `store_and_fwd_flag`, `airport_fee`, on the
                             rows whose `payment_type` is 0
  a closed code list         `pickup_location_id`, about 260 values held in
                             a STRING column
  a value given another      `tip_amount` is zero on every cash trip

The rows are `bigquery-public-data.new_york_taxi_trips.tlc_yellow_trips_2022`,
published as Parquet in the public bucket `public_data.py` reads from, which
needs no account. `fetch` downloads two monthly files into `data/nyc_taxi/`
(gitignored: no data is ever committed), pinned by size and MD5.

A scenario is a seeded choice of those rows, never an invented one: the same
real trips, picked so that the table is skewed in one named way. Every
scenario table is partitioned by day on `pickup_datetime`.

  trips               an even sample: the data's own skew and nothing else
  trips_hot_days      a few days hold most rows, many days hold a handful
  trips_heavy_zone    one pickup zone holds 40 % of the rows; forty zones
                      appear once
  trips_regime        two halves of the calendar that differ in every other
                      column: cash and short trips, then card and long trips
  trips_tiny          fourteen rows

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple
from urllib.request import urlopen

import numpy as np
import public_data
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

REPO = Path(__file__).resolve().parents[2]
CACHE = REPO / "data" / "nyc_taxi"
SOURCE_URL = ("https://storage.googleapis.com/data-analytics-demos/"
              "new-york-taxi-trips/tlc-yellow-trips-2022")
SOURCE_DATASET = "nyc_taxi"
LANDING_DATASET = "nyc_taxi_synthetic"
PARTITION_COLUMN = "pickup_datetime"
ZONE_COLUMN = "pickup_location_id"
# The columns that are NULL on the same rows.
NULL_BLOCK = ("passenger_count", "rate_code", "store_and_fwd_flag",
              "airport_fee")

# The export dated 2025-03-25: February and March 2022, one file each.
SNAPSHOT: dict[str, public_data.Snapshot] = {
    "taxi-000000000005":
        public_data.Snapshot(9_528_996, "I4znwNgq6LiZB/Vnz9wjIg=="),
    "taxi-000000000006":
        public_data.Snapshot(8_442_649, "dOr4yAq9RfbIBTy1/NJL7Q=="),
}

# What each column holds, in this project's words; the facts are those of
# the TLC trip record data dictionary. A launch reads its descriptions from
# the LANDING table and strips the source's, so the seed step provisions the
# landing table with them (`seed_emulators.provision_landing`); the source
# tables carry them too, for whoever reads the table.
DESCRIPTIONS: dict[str, str] = {
    "vendor_id":
        "Code of the provider that sent the record.",
    "pickup_datetime":
        "When the meter was engaged.",
    "dropoff_datetime":
        "When the meter was disengaged; never before the pickup.",
    "passenger_count":
        "Passengers in the vehicle, as entered by the driver.",
    "trip_distance":
        "Trip distance in miles, from the taximeter.",
    "rate_code":
        "Rate in effect at the end of the trip (standard, airport, "
        "negotiated, group).",
    "store_and_fwd_flag":
        "Y when the record was held in the vehicle before being sent, N "
        "otherwise.",
    "payment_type":
        "How the trip was paid: 1 credit card, 2 cash, 3 no charge, 4 "
        "dispute, 0 not recorded.",
    "fare_amount":
        "Time-and-distance fare from the meter.",
    "extra":
        "Extras and surcharges (rush hour, overnight).",
    "mta_tax":
        "Tax triggered by the metered rate in use.",
    "tip_amount":
        "Tip. Card tips are recorded; cash tips are not.",
    "tolls_amount":
        "Tolls paid in the trip.",
    "imp_surcharge":
        "Improvement surcharge assessed at the flag drop.",
    "airport_fee":
        "Fee for pickups at the two city airports.",
    "total_amount":
        "Total charged to the passenger: the amounts above added up, plus "
        "a congestion surcharge this table has no column for. Cash tips are "
        "not in it.",
    "pickup_location_id":
        "Taxi zone where the meter was engaged, a code from a closed list.",
    "dropoff_location_id":
        "Taxi zone where the meter was disengaged, a code from the same "
        "list.",
    "data_file_year":
        "Year of the monthly file the record was published in.",
    "data_file_month":
        "Month of the monthly file the record was published in; the month "
        "of the pickup, save for late records.",
}

DEFAULT_ROWS = 24_000
TINY_ROWS = 14
SEED = 20220301
_US_PER_DAY = 86_400_000_000
# A day with fewer rows than this is a stray date, not a day of the file.
_FULL_DAY_ROWS = 1_000
ZIPF_EXPONENT = 1.5
HEAVY_ZONE_SHARE = 0.4
SINGLETON_ZONES = 40
_CREDIT_CARD, _CASH = "1", "2"

Picker = Callable[[pa.Table, np.random.Generator, int], np.ndarray]


class Scenario(NamedTuple):
  """A named, seeded choice of rows from the public table."""
  rows: int
  about: str
  pick: Picker


def url(name: str) -> str:
  """Where the file `name` is published."""
  return f"{SOURCE_URL}/{name}.parquet"


def cache_path(name: str, cache: Path = CACHE) -> Path:
  return cache / f"{name}.parquet"


def cached(cache: Path = CACHE) -> bool:
  """True when every pinned file is on disk at its pinned size."""
  return all(
      cache_path(name, cache).is_file() and
      cache_path(name, cache).stat().st_size == pin.size
      for name, pin in SNAPSHOT.items())


def fetch(cache: Path = CACHE,
          opener: Callable[..., Any] = urlopen) -> list[Path]:
  """Download every pinned file that is not already in `cache`."""
  written = []
  for name, pin in SNAPSHOT.items():
    path = cache_path(name, cache)
    if public_data.fetch_pinned(url(name), pin, path, opener):
      written.append(path)
  return written


def read(cache: Path = CACHE) -> pa.Table:
  """The cached files as one table, in file order."""
  if not cached(cache):
    raise FileNotFoundError(
        f"no complete NYC taxi copy in {cache}: run "
        "`uv run python scripts/local/skew_scenarios.py fetch`")
  return pa.concat_tables(
      pq.read_table(cache_path(name, cache)) for name in sorted(SNAPSHOT))


def _days(table: pa.Table) -> np.ndarray:
  """Each row's pickup day, as days since the epoch."""
  micros = table.column(PARTITION_COLUMN).cast(pa.int64()).to_numpy()
  return micros // _US_PER_DAY


def _take(rng: np.random.Generator, candidates: np.ndarray,
          count: int) -> np.ndarray:
  """`count` of `candidates` without replacement, or all of them."""
  if count >= len(candidates):
    return candidates
  return rng.choice(candidates, size=count, replace=False)


def pick_even(table: pa.Table, rng: np.random.Generator,
              rows: int) -> np.ndarray:
  """Every row equally likely."""
  return _take(rng, np.arange(table.num_rows), rows)


def pick_hot_days(table: pa.Table, rng: np.random.Generator,
                  rows: int) -> np.ndarray:
  """Rows per day fall as a Zipf law over a seeded order of the days.

    The full days of the files are ranked in a seeded order and day `r`
    gets a share proportional to `r ** -ZIPF_EXPONENT`; every stray date
    keeps one row, so the table also has partitions of a single row.
    """
  days = _days(table)
  values, counts = np.unique(days, return_counts=True)
  full = rng.permutation(values[counts >= _FULL_DAY_ROWS])
  strays = values[counts < _FULL_DAY_ROWS]
  picked = [_take(rng, np.flatnonzero(days == day), 1) for day in strays]
  budget = rows - len(picked)
  weights = np.arange(1, len(full) + 1, dtype="float64")**-ZIPF_EXPONENT
  quotas = np.maximum(1, np.floor(budget * weights / weights.sum())).astype(int)
  # What flooring left over goes to the hottest day.
  quotas[0] += max(0, budget - int(quotas.sum()))
  for day, quota in zip(full, quotas, strict=True):
    picked.append(_take(rng, np.flatnonzero(days == day), int(quota)))
  return np.concatenate(picked)


def pick_heavy_zone(table: pa.Table, rng: np.random.Generator,
                    rows: int) -> np.ndarray:
  """One zone holds `HEAVY_ZONE_SHARE` of the rows and the
    `SINGLETON_ZONES` rarest zones appear once each; the rest of the table
    is an even sample of the other zones."""
  zones = np.asarray(table.column(ZONE_COLUMN).to_pylist(), dtype=object)
  values, counts = np.unique(zones.astype(str), return_counts=True)
  by_count = values[np.argsort(counts, kind="stable")]
  heavy, rare = by_count[-1], by_count[:SINGLETON_ZONES]
  text = zones.astype(str)
  picked = [_take(rng, np.flatnonzero(text == zone), 1) for zone in rare]
  picked.append(
      _take(rng, np.flatnonzero(text == heavy), int(rows * HEAVY_ZONE_SHARE)))
  rest = np.flatnonzero((text != heavy) & ~np.isin(text, rare))
  taken = sum(len(chosen) for chosen in picked)
  picked.append(_take(rng, rest, rows - taken))
  return np.concatenate(picked)


def pick_regime(table: pa.Table, rng: np.random.Generator,
                rows: int) -> np.ndarray:
  """Two regimes split at the middle day: before it only cash trips no
    longer than the median distance, from it on only card trips longer
    than the median. The partition column then tells every other column."""
  days = _days(table)
  values, counts = np.unique(days, return_counts=True)
  full = values[counts >= _FULL_DAY_ROWS]
  middle = full[len(full) // 2]
  in_files = np.isin(days, full)
  payment = np.asarray(table.column("payment_type").to_pylist(), dtype=object)
  distance = table.column("trip_distance").cast(
      pa.float64()).to_numpy(zero_copy_only=False)
  median = float(np.median(distance[in_files]))
  early = in_files & (days < middle) & (payment == _CASH) & (distance <= median)
  late = in_files & (days >= middle) & (payment == _CREDIT_CARD) & (
      distance > median)
  half = rows // 2
  return np.concatenate([
      _take(rng, np.flatnonzero(early), half),
      _take(rng, np.flatnonzero(late), rows - half),
  ])


SCENARIOS: dict[str, Scenario] = {
    "trips":
        Scenario(DEFAULT_ROWS, "an even sample", pick_even),
    "trips_hot_days":
        Scenario(DEFAULT_ROWS, "a few days hold most rows", pick_hot_days),
    "trips_heavy_zone":
        Scenario(DEFAULT_ROWS, "one zone holds 40 % of the rows, forty "
                 "appear once", pick_heavy_zone),
    "trips_regime":
        Scenario(DEFAULT_ROWS, "the two halves of the calendar differ in "
                 "every column", pick_regime),
    "trips_tiny":
        Scenario(TINY_ROWS, "fourteen rows", pick_even),
}


def build(name: str, base: pa.Table, rows: int | None = None) -> pa.Table:
  """Scenario `name` of `base`: real rows only, in pickup order.

    The same `base`, name and row count always give the same table: the
    generator is seeded from the scenario's position, not its name.
    """
  scenario = SCENARIOS[name]
  rng = np.random.default_rng([SEED, list(SCENARIOS).index(name)])
  indices = scenario.pick(base, rng, rows or scenario.rows)
  return base.take(pa.array(np.sort(indices))).sort_by(PARTITION_COLUMN)


def schema(table: pa.Table) -> list[dict[str, str]]:
  """The scenario tables' BigQuery schema, with the column descriptions."""
  return public_data.bigquery_schema(table, DESCRIPTIONS)


class Shape(NamedTuple):
  """How skewed a scenario table is, in the terms the scenarios are
    named for."""
  rows: int
  partitions: int
  top_partition_share: float
  single_row_partitions: int
  zones: int
  top_zone_share: float
  single_row_zones: int
  null_block_share: float


def shape(table: pa.Table) -> Shape:
  """Measure `table`'s partitions, pickup zones and NULL block."""
  _, per_day = np.unique(_days(table), return_counts=True)
  zone_counts = pc.value_counts(table.column(ZONE_COLUMN)).field("counts")
  per_zone = np.asarray(zone_counts.to_pylist())
  block = None
  for name in NULL_BLOCK:
    mask = pc.is_null(table.column(name))
    block = mask if block is None else pc.and_(block, mask)
  rows = table.num_rows
  return Shape(
      rows=rows,
      partitions=len(per_day),
      top_partition_share=float(per_day.max()) / rows,
      single_row_partitions=int((per_day == 1).sum()),
      zones=len(per_zone),
      top_zone_share=float(per_zone.max()) / rows,
      single_row_zones=int((per_zone == 1).sum()),
      null_block_share=float(pc.sum(block).as_py() or 0) / rows,
  )


_SUMMARY_COLUMNS = (("rows", 7), ("days", 6), ("top day", 9),
                    ("1-row days", 12), ("zones", 7), ("top zone", 10),
                    ("1-row zones", 13), ("NULL block", 12))


def summary(tables: dict[str, pa.Table]) -> str:
  """One line per scenario table: its size and its skew."""
  head = "table".ljust(18) + "".join(
      title.rjust(width) for title, width in _SUMMARY_COLUMNS)
  lines = [f"  {head}"]
  for name, table in tables.items():
    s = shape(table)
    cells = (f"{s.rows:,}", str(s.partitions), f"{s.top_partition_share:.1%}",
             str(s.single_row_partitions), str(s.zones),
             f"{s.top_zone_share:.1%}", str(s.single_row_zones),
             f"{s.null_block_share:.1%}")
    row = name.ljust(18) + "".join(
        cell.rjust(width)
        for cell, (_, width) in zip(cells, _SUMMARY_COLUMNS, strict=True))
    lines.append(f"  {row}")
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  """Fetch the public files, or report the shape of each scenario."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("fetch", help="download the pinned files once")
  commands.add_parser("check", help="the size and skew of every scenario")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  try:
    if args.command == "fetch":
      for path in fetch(CACHE):
        print(f"downloaded {path.relative_to(REPO)}")
      print(f"NYC taxi trips are in {CACHE.relative_to(REPO)}")
      return 0
    base = read(CACHE)
    print(summary({name: build(name, base) for name in SCENARIOS}))
  except (FileNotFoundError, public_data.SnapshotMismatchError) as error:
    # What to do next is in the message; a traceback would bury it.
    print(error, file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
