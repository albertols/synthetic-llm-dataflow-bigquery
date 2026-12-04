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
  synthetic_data_quality.*          every table of `config/bq_schema/`, the
  synthetic_rag.*                   schemas a deployment provisions: the DLQ
                                    and `validation_runs`, and the stores a
                                    launch reads and writes when its config
                                    names them (free-text pools, RAG chunks,
                                    source statistics, fan-out statistics)

and the bucket the launcher uses as its `--temp_location` in the GCS
emulator. Safe to run again: whatever exists is left as it is.

`--scenario NAME` (or `all`) also loads skewed, partitioned source tables
built from public NYC taxi trips (`skew_scenarios.py`), into `nyc_taxi`:

  nyc_taxi.<scenario>               one table per scenario, partitioned by
                                    day on `pickup_datetime`, its columns
                                    described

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
import open_data
import public_data
import pyarrow as pa
import skew_scenarios
import text_scenarios
from google.cloud import bigquery, storage
from sdfb_core.codegen.derive_bq_ddl import derive_bq_load_schema
from sdfb_tests.fixtures import load_ddl, load_reference

REPO = Path(__file__).resolve().parents[2]
BQ_SCHEMAS = REPO / "config" / "bq_schema"

SOURCE_DATASET = "synthetic_source"
LANDING_DATASET = "synthetic_data"
QUALITY_DATASET = "synthetic_data_quality"
BUCKET = emulator_shims.DEFAULT_BUCKET
FIXTURE_TABLES = ("customers", "orders")
SCHEMA_SUFFIX = ".schema.json"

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
    skew_scenarios.SOURCE_DATASET: skew_scenarios.LANDING_DATASET,
    text_scenarios.SOURCE_DATASET: text_scenarios.LANDING_DATASET,
    **{
        open_data.source_dataset(name): open_data.landing_dataset(name)
        for name in open_data.DATASETS
    },
}
ALL_SCENARIOS = "all"

# The emulator stores each query's result in a dataset of its own, named by
# a UUID, and never expires it (BigQuery's anonymous datasets last a day).
QUERY_RESULT_DATASET = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-")
# Past this many, a relational launch took twice as long as on a fresh
# emulator (measured, 2 GB VM); a few more and it was out of memory.
TIRED_AFTER_QUERIES = 150
# Rows per staged object and load job. A table of a million rows as one
# newline-delimited JSON object is half a gigabyte built in this process and
# handed to the emulator in one request.
LOAD_CHUNK_ROWS = 100_000

_LOAD_SAFE_KEYS = ("name", "type", "mode", "description")


def _load_safe(field: dict) -> dict:
  out = {k: field[k] for k in _LOAD_SAFE_KEYS if k in field}
  if "fields" in field:
    out["fields"] = [_load_safe(sub) for sub in field["fields"]]
  return out


def load_safe_schema(fields: list[dict]) -> list[bigquery.SchemaField]:
  """A schema file's fields as the emulator accepts them: name, type, mode
    and description at every level, nothing else."""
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
  schema = load_safe_schema(derive_bq_load_schema(ddl)["fields"])
  if not ensure_table(client, SOURCE_DATASET, name, schema,
                      ddl.table_info.description):
    return
  rows = load_reference(name)
  errors = client.insert_rows_json(f"{client.project}.{SOURCE_DATASET}.{name}",
                                   rows)
  if errors:
    raise SystemExit(f"seeding {name} failed: {errors[:3]}")
  print(f"  {len(rows)} reference rows")


def provisioned_tables(root: Path = BQ_SCHEMAS) -> list[tuple[str, str, Path]]:
  """Every `(dataset, table, schema file)` under `config/bq_schema/`.

    The folder is the dataset and the file name the table, the layout a
    deployment provisions from.
    """
  return sorted((path.parent.name, path.name.removesuffix(SCHEMA_SUFFIX), path)
                for path in root.glob(f"*/*{SCHEMA_SUFFIX}"))


def seed_provisioned(client: bigquery.Client, dataset: str, name: str,
                     path: Path) -> None:
  """One table of `config/bq_schema/`, from its schema file."""
  ensure_dataset(client, dataset)
  fields = json.loads(path.read_text(encoding="utf-8"))
  ensure_table(client, dataset, name, load_safe_schema(fields),
               f"Local emulator copy of {dataset}.{name}.")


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
               replace: bool = False,
               fields: list[dict] | None = None,
               partition_by: str | None = None) -> bool:
  """Load `table` as `dataset.name` through the GCS emulator.

    The rows go to the bucket as newline-delimited JSON and a load job reads
    them from there, the route the pipeline's own sinks take. `fields` is the
    schema when the one read from `table` is not enough (descriptions), and
    `partition_by` a column to partition the new table on, by day. Returns
    False when the table exists and `replace` is not set.
    """
  fqn = f"{client.project}.{dataset}.{name}"
  if name in {t.table_id for t in client.list_tables(dataset)}:
    if not replace:
      return False
    client.delete_table(fqn)
  schema = load_safe_schema(fields or public_data.bigquery_schema(table))
  if partition_by:
    # Created first: the emulator keeps the partitioning of a table it is
    # asked to create, which is what a launch reads back from the source.
    created = bigquery.Table(fqn, schema=schema)
    created.time_partitioning = bigquery.TimePartitioning(
        type_=bigquery.TimePartitioningType.DAY, field=partition_by)
    client.create_table(created)
  for part, start in enumerate(
      range(0, max(table.num_rows, 1), LOAD_CHUNK_ROWS)):
    blob = gcs.bucket(BUCKET).blob(
        f"{SEED_PREFIX}/{dataset}/{name}.{part:04d}.jsonl")
    blob.upload_from_string(
        public_data.ndjson(table.slice(start, LOAD_CHUNK_ROWS)),
        content_type="application/json")
    job = client.load_table_from_uri(
        f"gs://{BUCKET}/{blob.name}",
        fqn,
        job_config=bigquery.LoadJobConfig(
            schema=schema,
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND))
    job.result()
    # The staged copy is only the load job's input.
    blob.delete()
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


def seed_scenarios(client: bigquery.Client,
                   gcs: storage.Client,
                   names: tuple[str, ...],
                   replace: bool = False,
                   rows: int | None = None) -> None:
  """The named skew scenarios as partitioned source tables, with their
    landing tables provisioned empty and described (a launch reads its
    column descriptions there).

    The public files are downloaded first if they are not on disk. `rows`
    asks for that many rows instead of each scenario's own count (as many
    as the scenario's rule can supply, up to every trip in the files).
    """
  skew_scenarios.fetch()
  base = skew_scenarios.read()
  for dataset in (skew_scenarios.SOURCE_DATASET,
                  skew_scenarios.LANDING_DATASET):
    ensure_dataset(client, dataset)
  for name in names:
    table = skew_scenarios.build(name, base, rows)
    load_table(
        client,
        gcs,
        skew_scenarios.SOURCE_DATASET,
        name,
        table,
        replace,
        fields=skew_scenarios.schema(table),
        partition_by=skew_scenarios.PARTITION_COLUMN)
    provision_landing(client, skew_scenarios.LANDING_DATASET, name,
                      skew_scenarios.schema(table), replace)


def provision_landing(client: bigquery.Client,
                      dataset: str,
                      name: str,
                      fields: list[dict[str, str]],
                      replace: bool = False) -> bool:
  """Create `dataset.name` empty, with the described schema `fields`.

    A launch takes its column descriptions, and so every
    `llm_prompt_constraint`, from the LANDING table and never from the
    source (`run_pipeline.py::overlay_target_metadata`): a deployment
    provisions that table, described, before the first launch. Left to
    `create_if_not_exists`, the first launch creates it with no description
    and nothing steers a prompt. Returns False when the table exists and
    `replace` is not set.
    """
  fqn = f"{client.project}.{dataset}.{name}"
  if name in {t.table_id for t in client.list_tables(dataset)}:
    if not replace:
      return False
    client.delete_table(fqn)
  client.create_table(bigquery.Table(fqn, schema=load_safe_schema(fields)))
  print(f"provisioned {fqn}: described, empty")
  return True


def seed_text(client: bigquery.Client,
              gcs: storage.Client,
              names: tuple[str, ...],
              replace: bool = False) -> None:
  """The named text scenarios (`text_scenarios.py`): the public rows again
    as source tables, and their landing tables provisioned with the column
    descriptions that send text to the model. The public files are
    downloaded first if they are not on disk."""
  public_data.fetch()
  tables = public_data.read()
  for dataset in (text_scenarios.SOURCE_DATASET,
                  text_scenarios.LANDING_DATASET):
    ensure_dataset(client, dataset)
  for name in names:
    table = text_scenarios.build(name, tables)
    load_table(client, gcs, text_scenarios.SOURCE_DATASET, name, table, replace)
    provision_landing(client, text_scenarios.LANDING_DATASET, name,
                      text_scenarios.schema(name, table), replace)


def seed_open(client: bigquery.Client,
              gcs: storage.Client,
              names: tuple[str, ...],
              replace: bool = False,
              rows: int | None = None) -> None:
  """The named open datasets: each as a source dataset holding its tables,
    and a landing dataset holding the same tables empty and described.

    A dataset is downloaded first if it is not on disk. `rows` sizes the
    subset by its root table (default: the dataset's own count; 0: every
    row); the other tables hold the rows that descend from those.
    """
  for name in names:
    open_data.fetch(name)
    subset = open_data.subset(name, open_data.read(name), rows)
    source, landing = (open_data.source_dataset(name),
                       open_data.landing_dataset(name))
    for dataset in (source, landing):
      ensure_dataset(client, dataset)
    for table, data in subset.items():
      load_table(client, gcs, source, table, data, replace)
      provision_landing(client, landing, table,
                        open_data.schema(name, table, data), replace)


def seed(tables: tuple[str, ...] = FIXTURE_TABLES,
         public: bool | None = None,
         users: int = public_data.DEFAULT_USERS,
         replace: bool = False,
         scenarios: tuple[str, ...] = (),
         scenario_rows: int | None = None,
         texts: tuple[str, ...] = (),
         *,
         opens: tuple[str, ...] = (),
         open_rows: int | None = None) -> None:
  """Datasets, source tables with rows, provisioned tables and the bucket.

    `public` is three-valued: True downloads the public tables if they are
    not on disk, False leaves them out, None (the default) seeds them only
    when they are already on disk. `users` sizes their subset (0: every
    row), and `replace` reloads public tables that already exist.
    `scenarios` names the skew scenarios to load; none by default.
    `scenario_rows` sizes them (default: each scenario's own row count).
    `texts` names the text scenarios to load; none by default.
    `opens` names the open datasets to load (`open_data.py`), `open_rows`
    the rows of each one's root table.
    """
  client = bigquery.Client()
  for dataset in (SOURCE_DATASET, LANDING_DATASET, QUALITY_DATASET):
    ensure_dataset(client, dataset)
  for name in tables:
    seed_source(client, name)
  for dataset, name, path in provisioned_tables():
    seed_provisioned(client, dataset, name, path)
  gcs = storage.Client()
  ensure_bucket(gcs, BUCKET)
  if public is None:
    public = public_data.cached()
  if public:
    public_data.fetch()
    subset = public_data.closed_subset(public_data.read(), users or None)
    seed_public(client, gcs, subset, replace)
  if scenarios:
    seed_scenarios(client, gcs, scenarios, replace or bool(scenario_rows),
                   scenario_rows)
  if texts:
    seed_text(client, gcs, texts, replace)
  if opens:
    seed_open(client, gcs, opens, replace or open_rows is not None, open_rows)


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
      help="users in the thelook_ecommerce subset; 0 loads every row "
      "(926,398 over the six tables) (default: %(default)s)")
  parser.add_argument(
      "--replace",
      action="store_true",
      help="reload the public tables that already exist, e.g. after "
      "changing --users")
  parser.add_argument(
      "--scenario",
      action="append",
      choices=[*skew_scenarios.SCENARIOS, ALL_SCENARIOS],
      help="skew scenario to load into "
      f"{skew_scenarios.SOURCE_DATASET}, repeatable; `{ALL_SCENARIOS}` "
      "loads every one, downloading the public files first if needed "
      "(default: none)")
  parser.add_argument(
      "--rows",
      type=int,
      help="rows per skew scenario instead of its own count "
      f"({skew_scenarios.DEFAULT_ROWS:,}): the scenario is rebuilt at that "
      "size, up to every trip in the public files (about 1.1 million)")
  parser.add_argument(
      "--text",
      action="append",
      choices=[*text_scenarios.SCENARIOS, ALL_SCENARIOS],
      help="text scenario to load into "
      f"{text_scenarios.SOURCE_DATASET}, repeatable; `{ALL_SCENARIOS}` "
      "loads every one, downloading the public tables first if needed "
      "(default: none)")
  parser.add_argument(
      "--open",
      action="append",
      choices=[*open_data.DATASETS, ALL_SCENARIOS],
      help="open dataset to load (payments, claims, mortgages, housing_es, "
      f"accidents_es), repeatable; `{ALL_SCENARIOS}` loads every one, "
      "downloading it first if needed. Each lands in a dataset of its own "
      "name, with a described landing dataset `<name>_synthetic` "
      "(default: none)")
  parser.add_argument(
      "--open_rows",
      type=int,
      help="rows of an open dataset's root table instead of its own count "
      "(cards, beneficiaries, applications, certificates, accidents); the "
      "other tables hold the rows that descend from them; 0 loads every row")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  emulator_shims.install()
  emulator_shims.require_running()
  scenarios = tuple(args.scenario or ())
  if ALL_SCENARIOS in scenarios:
    scenarios = tuple(skew_scenarios.SCENARIOS)
  texts = tuple(args.text or ())
  if ALL_SCENARIOS in texts:
    texts = tuple(text_scenarios.SCENARIOS)
  opens = tuple(args.open or ())
  if ALL_SCENARIOS in opens:
    opens = tuple(open_data.DATASETS)
  seed(
      tuple(args.table) if args.table else FIXTURE_TABLES,
      args.public,
      args.users,
      args.replace,
      scenarios,
      args.rows,
      texts,
      opens=opens,
      open_rows=args.open_rows)
  print("emulators seeded")
  return 0


if __name__ == "__main__":
  sys.exit(main())
