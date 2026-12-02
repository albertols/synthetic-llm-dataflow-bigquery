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
"""Seed the local emulators with what a generation run expects to find.

    uv run python scripts/local/seed_emulators.py
    uv run python scripts/local/seed_emulators.py --public --users 5000

Creates, in the BigQuery emulator's project (`sdfb-local`):

  synthetic_source.<table>          one source table per test fixture, from
                                    its `_ddl.json` (column descriptions
                                    included) with the fixture's reference rows
  synthetic_data                    the landing dataset (tables are created by
                                    a launch run with `create_if_not_exists`)
  synthetic_data_quality.dlq        from `config/bq_schema/`, the schemas a
  synthetic_data_quality.validation_runs   deployment provisions

and the bucket the launcher uses as its `--temp_location` in the GCS
emulator. Safe to run again: whatever exists is left as it is.

With the public tables on disk (`public_data.py fetch`), or `--public` to
download them first, it also loads a referentially closed subset of
`thelook_ecommerce`, the dataset the Dataflow Solution Guides deployment
generates from:

  thelook_ecommerce.<table>         six related source tables
  thelook_synthetic.products        the catalog a launch draws product keys
                                    from when `products` is not generated
  gs://sdfb-local/seed/<dataset>/<table>.jsonl
                                    the rows each load job read

Three emulator behaviours shape this script (goccy/bigquery-emulator 0.8.1):

  - it answers "already exists" with a 500, not a 409, so nothing here relies
    on `exists_ok`; existence is read first
  - it rejects a numeric `maxLength` / `precision` / `scale` in a table
    schema, so schemas are reduced to name, type, mode and description
    (`derive_bq_load_schema`, the projection the pipeline's own load jobs use)
  - its reply to an uploaded load job carries no state, which the Python
    client reads as "not started"; rows are written with `insert_rows_json`

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import emulator_shims
import public_data
import pyarrow as pa
from google.cloud import bigquery, storage
from sdfb_core.codegen.derive_bq_ddl import derive_bq_load_schema
from sdfb_tests.fixtures import load_ddl, load_reference

REPO = Path(__file__).resolve().parents[2]
BQ_SCHEMAS = REPO / "config" / "bq_schema"

SOURCE_DATASET = "synthetic_source"
LANDING_DATASET = "synthetic_data"
QUALITY_DATASET = "synthetic_data_quality"
BUCKET = "sdfb-local"
FIXTURE_TABLES = ("customers", "orders")
QUALITY_TABLES = ("dlq", "validation_runs")

# The public tables keep to their own datasets: the fixtures also have an
# `orders`, with another schema.
PUBLIC_SOURCE_DATASET = "thelook_ecommerce"
PUBLIC_LANDING_DATASET = "thelook_synthetic"
# Copied into the landing dataset too, as the Solution Guides deployment
# does: the parent `order_items.product_id` is drawn from when a model
# leaves `products` out of the launch.
PUBLIC_CATALOG = "products"
SEED_PREFIX = "seed"
# Where a launch lands by default, per source dataset.
LANDING_FOR = {
    SOURCE_DATASET: LANDING_DATASET,
    PUBLIC_SOURCE_DATASET: PUBLIC_LANDING_DATASET,
}

# The emulator stores each query's result in a dataset of its own, named by
# a UUID, and never expires it (BigQuery's anonymous datasets last a day).
QUERY_RESULT_DATASET = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-")
# Past this many, a relational launch took twice as long as on a fresh
# emulator (measured, 2 GB VM); a few more and it was out of memory.
TIRED_AFTER_QUERIES = 150

_LOAD_SAFE_KEYS = ("name", "type", "mode", "description")


def _load_safe(field: dict) -> dict:
  out = {k: field[k] for k in _LOAD_SAFE_KEYS if k in field}
  if "fields" in field:
    out["fields"] = [_load_safe(sub) for sub in field["fields"]]
  return out


def _schema(fields: list[dict]) -> list[bigquery.SchemaField]:
  return [bigquery.SchemaField.from_api_repr(_load_safe(f)) for f in fields]


def ensure_dataset(client: bigquery.Client, dataset: str) -> None:
  """Create `dataset` unless the emulator already lists it."""
  if dataset not in {d.dataset_id for d in client.list_datasets()}:
    client.create_dataset(dataset)
    print(f"created dataset {client.project}.{dataset}")


def queries_held(client: bigquery.Client) -> int:
  """How many query results the emulator has piled up since it started."""
  return sum(
      bool(QUERY_RESULT_DATASET.match(dataset.dataset_id))
      for dataset in client.list_datasets())


def tired(client: bigquery.Client) -> str:
  """What to tell the user when the emulator has piled up enough results
    to slow down, else the empty string."""
  held = queries_held(client)
  if held < TIRED_AFTER_QUERIES:
    return ""
  return (f"note: the BigQuery emulator is holding the results of {held} "
          "queries; it never frees them, slows down as they pile up and "
          "eventually runs out of memory. `scripts/local/stack.sh reset` "
          "starts it clean in seconds (landed tables are discarded).")


def ensure_table(client: bigquery.Client, dataset: str, name: str,
                 schema: list[bigquery.SchemaField], description: str) -> bool:
  """Create the table unless it exists; True when it was created."""
  if name in {t.table_id for t in client.list_tables(dataset)}:
    return False
  table = bigquery.Table(f"{client.project}.{dataset}.{name}", schema=schema)
  table.description = description
  client.create_table(table)
  print(f"created table {client.project}.{dataset}.{name}")
  return True


def seed_source(client: bigquery.Client, name: str) -> None:
  """One fixture's source table and its reference rows."""
  ddl = load_ddl(name)
  schema = _schema(derive_bq_load_schema(ddl)["fields"])
  if not ensure_table(client, SOURCE_DATASET, name, schema,
                      ddl.table_info.description):
    return
  rows = load_reference(name)
  errors = client.insert_rows_json(f"{client.project}.{SOURCE_DATASET}.{name}",
                                   rows)
  if errors:
    raise SystemExit(f"seeding {name} failed: {errors[:3]}")
  print(f"  {len(rows)} reference rows")


def seed_quality(client: bigquery.Client, name: str) -> None:
  """A quality table from the schema file a deployment provisions."""
  path = BQ_SCHEMAS / QUALITY_DATASET / f"{name}.schema.json"
  fields = json.loads(path.read_text(encoding="utf-8"))
  ensure_table(client, QUALITY_DATASET, name, _schema(fields),
               f"Local emulator copy of {QUALITY_DATASET}.{name}.")


def ensure_bucket(client: storage.Client, name: str) -> None:
  """Create the temp bucket unless the emulator already lists it."""
  if name not in {b.name for b in client.list_buckets()}:
    client.create_bucket(name)
    print(f"created bucket gs://{name}")


def load_table(client: bigquery.Client,
               gcs: storage.Client,
               dataset: str,
               name: str,
               table: pa.Table,
               replace: bool = False) -> bool:
  """Load `table` as `dataset.name` through the GCS emulator.

    The rows go to the bucket as newline-delimited JSON and a load job reads
    them from there, the route the pipeline's own sinks take. Returns False
    when the table exists and `replace` is not set.
    """
  fqn = f"{client.project}.{dataset}.{name}"
  if name in {t.table_id for t in client.list_tables(dataset)}:
    if not replace:
      return False
    client.delete_table(fqn)
  blob = gcs.bucket(BUCKET).blob(f"{SEED_PREFIX}/{dataset}/{name}.jsonl")
  blob.upload_from_string(
      public_data.ndjson(table), content_type="application/json")
  job = client.load_table_from_uri(
      f"gs://{BUCKET}/{blob.name}",
      fqn,
      job_config=bigquery.LoadJobConfig(
          schema=_schema(public_data.bigquery_schema(table)),
          source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON))
  job.result()
  (count,) = client.query(f"SELECT COUNT(*) AS n FROM `{fqn}`").result()
  landed = count["n"]
  if landed != table.num_rows:
    raise SystemExit(f"seeding {fqn} failed: {landed} of {table.num_rows} rows")
  print(f"loaded {fqn}: {table.num_rows:,} rows")
  return True


def seed_public(client: bigquery.Client,
                gcs: storage.Client,
                tables: public_data.Tables,
                replace: bool = False) -> None:
  """The public tables as sources, and the catalog in the landing dataset.

    `tables` is verified first: nothing is loaded from a set with a
    duplicate key or an orphan foreign key.
    """
  public_data.verify(tables)
  for dataset in (PUBLIC_SOURCE_DATASET, PUBLIC_LANDING_DATASET):
    ensure_dataset(client, dataset)
  for name, table in tables.items():
    load_table(client, gcs, PUBLIC_SOURCE_DATASET, name, table, replace)
  load_table(client, gcs, PUBLIC_LANDING_DATASET, PUBLIC_CATALOG,
             tables[PUBLIC_CATALOG], replace)


def seed(tables: tuple[str, ...] = FIXTURE_TABLES,
         public: bool | None = None,
         users: int = public_data.DEFAULT_USERS,
         replace: bool = False) -> None:
  """Datasets, source tables with rows, quality tables and the bucket.

    `public` is three-valued: True downloads the public tables if they are
    not on disk, False leaves them out, None (the default) seeds them only
    when they are already on disk. `users` sizes their subset (0: every
    row), and `replace` reloads public tables that already exist.
    """
  client = bigquery.Client()
  for dataset in (SOURCE_DATASET, LANDING_DATASET, QUALITY_DATASET):
    ensure_dataset(client, dataset)
  for name in tables:
    seed_source(client, name)
  for name in QUALITY_TABLES:
    seed_quality(client, name)
  gcs = storage.Client()
  ensure_bucket(gcs, BUCKET)
  if public is None:
    public = public_data.cached()
  if public:
    public_data.fetch()
    subset = public_data.closed_subset(public_data.read(), users or None)
    seed_public(client, gcs, subset, replace)


def main(argv: list[str] | None = None) -> int:
  """Seed the emulators the shims point at."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument(
      "--table",
      action="append",
      choices=FIXTURE_TABLES,
      help="fixture table to seed, repeatable (default: all)")
  parser.add_argument(
      "--public",
      action=argparse.BooleanOptionalAction,
      help="seed thelook_ecommerce, downloading it first if needed "
      "(default: only when it is already in data/)")
  parser.add_argument(
      "--users",
      type=int,
      default=public_data.DEFAULT_USERS,
      help="users in the thelook_ecommerce subset; 0 loads every row, which "
      "needs a larger VM than the default 2 GB (default: %(default)s)")
  parser.add_argument(
      "--replace",
      action="store_true",
      help="reload the public tables that already exist, e.g. after "
      "changing --users")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  emulator_shims.install()
  emulator_shims.require_running()
  seed(
      tuple(args.table) if args.table else FIXTURE_TABLES, args.public,
      args.users, args.replace)
  print("emulators seeded")
  return 0


if __name__ == "__main__":
  sys.exit(main())
