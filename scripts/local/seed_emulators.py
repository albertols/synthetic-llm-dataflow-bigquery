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
import sys
from pathlib import Path

import emulator_shims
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


def seed(tables: tuple[str, ...] = FIXTURE_TABLES) -> None:
  """Datasets, source tables with rows, quality tables and the bucket."""
  client = bigquery.Client()
  for dataset in (SOURCE_DATASET, LANDING_DATASET, QUALITY_DATASET):
    ensure_dataset(client, dataset)
  for name in tables:
    seed_source(client, name)
  for name in QUALITY_TABLES:
    seed_quality(client, name)
  ensure_bucket(storage.Client(), BUCKET)


def main(argv: list[str] | None = None) -> int:
  """Seed the emulators the shims point at."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument(
      "--table",
      action="append",
      choices=FIXTURE_TABLES,
      help="fixture table to seed, repeatable (default: all)")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  emulator_shims.install()
  seed(tuple(args.table) if args.table else FIXTURE_TABLES)
  print("emulators seeded")
  return 0


if __name__ == "__main__":
  sys.exit(main())
