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
"""Look inside the local emulators: tables, rows, runs, keys and objects.

    uv run python scripts/local/peek.py tables
    uv run python scripts/local/peek.py schema thelook_ecommerce.users
    uv run python scripts/local/peek.py head thelook_synthetic.orders -n 5
    uv run python scripts/local/peek.py sql "SELECT status, COUNT(*) AS n \\
        FROM thelook_synthetic.orders GROUP BY status"
    uv run python scripts/local/peek.py runs
    uv run python scripts/local/peek.py dlq --run_id local-20261202T101500Z
    uv run python scripts/local/peek.py fk \\
        config/relationships/gcp_public_fk_example.yaml \\
        --dataset thelook_synthetic
    uv run python scripts/local/peek.py gcs ls seed/
    uv run python scripts/local/peek.py gcs cat seed/thelook_ecommerce/users.jsonl

Read-only, and it needs nothing but the project's own environment: no `bq`,
no `gsutil`, no Google Cloud SDK. It talks to the two emulators through the
same shims the launcher uses, so it only ever reaches this machine.

`fk` is the local counterpart of the deployment's key validation: for every
table of a relationship model that has landed in `--dataset` it counts the
primary-key values more than one row carries, and for every enforced edge
the child keys that no parent row carries. It exits 1 when it finds either.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path
from typing import Any, NamedTuple

import emulator_shims
import seed_emulators
from google.cloud import bigquery, storage
from sdfb_core.contracts.relationships import (
    RelationshipModel,
    parse_relationship_model,
)

QUALITY = seed_emulators.QUALITY_DATASET
MAX_CELL = 64


class KeyCheck(NamedTuple):
  """One primary key or foreign key of a landed table, and its violations."""
  table: str
  check: str
  rows: int
  violations: int


def cell(value: Any) -> str:
  """One value as table text: short, single-line."""
  if value is None:
    return "NULL"
  if isinstance(value, datetime.datetime):
    return value.strftime("%Y-%m-%d %H:%M:%S")
  text = " ".join(str(value).split())
  return text if len(text) <= MAX_CELL else text[:MAX_CELL - 1] + "…"


def render(headers: list[str], rows: list[list[Any]]) -> str:
  """An aligned text table."""
  body = [[cell(value) for value in row] for row in rows]
  widths = [
      max(len(str(header)), *(len(row[index])
                              for row in body)) if body else len(str(header))
      for index, header in enumerate(headers)
  ]
  lines = [
      "  ".join(str(h).ljust(w) for h, w in zip(headers, widths, strict=True)),
      "  ".join("-" * w for w in widths)
  ]
  lines += [
      "  ".join(v.ljust(w)
                for v, w in zip(row, widths, strict=True))
      for row in body
  ]
  return "\n".join(line.rstrip() for line in lines)


def quoted(*names: str) -> str:
  """Column names as a backtick-quoted, comma-separated list."""
  return ", ".join(f"`{name}`" for name in names)


def listed(cols: tuple[str, ...]) -> str:
  """Column names as they read in a sentence."""
  return ", ".join(cols)


def duplicate_key_sql(table: str, pk: tuple[str, ...]) -> str:
  """Counts the key values that more than one row of `table` carries."""
  return (f"SELECT COUNT(*) AS n FROM (SELECT {quoted(*pk)} FROM `{table}` "
          f"GROUP BY {quoted(*pk)} HAVING COUNT(*) > 1)")


def orphan_sql(child: str, cols: tuple[str, ...], parent: str,
               ref_cols: tuple[str, ...]) -> str:
  """Counts the distinct non-null `child` keys that no `parent` row carries.

    A set difference, not a join: the emulator has no indexes, and an anti
    join of two 70,000-row tables did not finish in ten minutes where this
    takes two seconds.
    """
  present = " AND ".join(f"`{col}` IS NOT NULL" for col in cols)
  return (f"SELECT COUNT(*) AS n FROM (SELECT {quoted(*cols)} FROM `{child}` "
          f"WHERE {present} EXCEPT DISTINCT SELECT {quoted(*ref_cols)} "
          f"FROM `{parent}`)")


def _scalar(client: bigquery.Client, sql: str) -> int:
  (row,) = client.query(sql).result()
  return int(row["n"])


def key_checks(client: bigquery.Client, model: RelationshipModel,
               dataset: str) -> list[KeyCheck]:
  """Every key of `model` that can be checked on what landed in `dataset`.

    A table that has not landed is left out, and so is an edge whose parent
    has not; an external parent is looked up in `dataset` under its table
    name, where a launch reads it.
    """
  landed = {t.table_id: t for t in client.list_tables(dataset)}
  prefix = f"{client.project}.{dataset}"
  checks = []
  for name, relations in model.tables.items():
    if name not in landed or not relations.enabled:
      continue
    rows = _scalar(client, f"SELECT COUNT(*) AS n FROM `{prefix}.{name}`")
    if relations.pk:
      checks.append(
          KeyCheck(
              name, f"pk({listed(relations.pk)}) unique", rows,
              _scalar(client, duplicate_key_sql(f"{prefix}.{name}",
                                                relations.pk))))
    for edge in relations.fk:
      parent = edge.ref.rsplit(".", 1)[-1]
      if not edge.enforced or parent not in landed:
        continue
      checks.append(
          KeyCheck(
              name, f"({listed(edge.cols)}) -> {parent}"
              f"({listed(edge.ref_cols)})", rows,
              _scalar(
                  client,
                  orphan_sql(f"{prefix}.{name}", edge.cols,
                             f"{prefix}.{parent}", edge.ref_cols))))
  return checks


def _tables(client: bigquery.Client, args: argparse.Namespace) -> int:
  del args
  rows, hidden = [], 0
  for dataset in client.list_datasets():
    if seed_emulators.QUERY_RESULT_DATASET.match(dataset.dataset_id):
      hidden += 1
      continue
    tables = list(client.list_tables(dataset.dataset_id))
    if not tables:
      rows.append([dataset.dataset_id, "(empty)", ""])
    for table in tables:
      rows.append([
          dataset.dataset_id, table.table_id,
          client.get_table(table.reference).num_rows or 0
      ])
  print(render(["dataset", "table", "rows"], rows))
  if hidden:
    print(f"({hidden} query-result datasets not shown)")
  if note := seed_emulators.tired(client):
    print(note)
  return 0


def _schema(client: bigquery.Client, args: argparse.Namespace) -> int:
  table = client.get_table(f"{client.project}.{args.table}")
  if table.description:
    print(table.description)
  print(
      render(["column", "type", "mode", "description"],
             [[f.name, f.field_type, f.mode, f.description or ""]
              for f in table.schema]))
  return 0


def _query(client: bigquery.Client, sql: str, limit: int) -> None:
  result = client.query(sql).result()
  names = [field.name for field in result.schema]
  rows = [list(row.values()) for row in result]
  print(render(names, rows[:limit]))
  if len(rows) > limit:
    print(f"({len(rows) - limit} more rows; raise --max_rows)")


def _head(client: bigquery.Client, args: argparse.Namespace) -> int:
  # A query, not `tabledata.list`: the emulator ignores `maxResults` there
  # and sends the whole table.
  _query(client,
         f"SELECT * FROM `{client.project}.{args.table}` LIMIT {args.n}",
         args.n)
  return 0


def _sql(client: bigquery.Client, args: argparse.Namespace) -> int:
  _query(client, args.query, args.max_rows)
  return 0


def _runs(client: bigquery.Client, args: argparse.Namespace) -> int:
  _query(
      client, "SELECT run_id, landing_table, engine, status, "
      "num_rows_requested AS requested, valid_count AS valid, "
      "dlq_count AS dlq, created_at "
      f"FROM `{client.project}.{QUALITY}.validation_runs` "
      f"ORDER BY created_at DESC LIMIT {args.n}", args.n)
  return 0


def _dlq(client: bigquery.Client, args: argparse.Namespace) -> int:
  table = f"`{client.project}.{QUALITY}.dlq`"
  where = f"WHERE run_id = '{args.run_id}'" if args.run_id else ""
  _query(
      client, f"SELECT run_id, rule_id, stage, COUNT(*) AS n FROM {table} "
      f"{where} GROUP BY run_id, rule_id, stage ORDER BY n DESC", 100)
  print()
  _query(
      client, "SELECT rule_id, error_detail, raw_record "
      f"FROM {table} {where} ORDER BY dlq_inserted_at DESC LIMIT {args.n}",
      args.n)
  return 0


def _fk(client: bigquery.Client, args: argparse.Namespace) -> int:
  path = Path(args.model)
  model = parse_relationship_model(
      path.read_text(encoding="utf-8"), source=str(path))
  checks = key_checks(client, model, args.dataset)
  if not checks:
    print(f"no table of {model.model} has landed in {args.dataset}")
    return 2
  print(
      render(["table", "check", "rows", "violations"],
             [list(check) for check in checks]))
  return 1 if any(check.violations for check in checks) else 0


def _gcs(client: bigquery.Client, args: argparse.Namespace) -> int:
  del client
  bucket, _, path = args.path.removeprefix("gs://").partition("/")
  if not args.path.startswith("gs://"):
    bucket, path = seed_emulators.BUCKET, args.path
  gcs = storage.Client()
  if args.action == "ls":
    blobs = list(gcs.list_blobs(bucket, prefix=path))
    print(
        render(["object", "bytes", "updated"],
               [[f"gs://{bucket}/{b.name}", b.size, b.updated] for b in blobs]))
    return 0
  data = gcs.bucket(bucket).blob(path).download_as_bytes(
      start=0, end=args.max_bytes - 1)
  sys.stdout.write(data.decode("utf-8", errors="replace"))
  return 0


def build_parser() -> argparse.ArgumentParser:
  """The command line: one sub-command per thing to look at."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)

  commands.add_parser(
      "tables", help="every table and its row count").set_defaults(run=_tables)

  schema = commands.add_parser("schema", help="a table's columns")
  schema.add_argument("table", help="dataset.table")
  schema.set_defaults(run=_schema)

  head = commands.add_parser("head", help="a table's first rows")
  head.add_argument("table", help="dataset.table")
  head.add_argument("-n", type=int, default=5)
  head.set_defaults(run=_head)

  sql = commands.add_parser("sql", help="run one GoogleSQL query")
  sql.add_argument("query")
  sql.add_argument("--max_rows", type=int, default=50)
  sql.set_defaults(run=_sql)

  runs = commands.add_parser(
      "runs", help="the latest rows of validation_runs, one per table landed")
  runs.add_argument("-n", type=int, default=10)
  runs.set_defaults(run=_runs)

  dlq = commands.add_parser("dlq", help="rejected rows, by rule, with samples")
  dlq.add_argument("--run_id")
  dlq.add_argument("-n", type=int, default=5)
  dlq.set_defaults(run=_dlq)

  fk = commands.add_parser(
      "fk", help="duplicate keys and orphans of a relationship model's tables")
  fk.add_argument("model", help="the relationship model file the run used")
  fk.add_argument(
      "--dataset",
      default=seed_emulators.PUBLIC_LANDING_DATASET,
      help="where the run landed (default: %(default)s)")
  fk.set_defaults(run=_fk)

  gcs = commands.add_parser("gcs", help="objects in the GCS emulator")
  gcs.add_argument("action", choices=["ls", "cat"])
  gcs.add_argument(
      "path",
      nargs="?",
      default="",
      help=f"gs://bucket/prefix, or a path in gs://{seed_emulators.BUCKET}")
  gcs.add_argument("--max_bytes", type=int, default=2000)
  gcs.set_defaults(run=_gcs)
  return parser


def main(argv: list[str] | None = None) -> int:
  """Run one look at the emulators."""
  args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
  emulator_shims.install()
  emulator_shims.require_running()
  return int(args.run(bigquery.Client(), args))


if __name__ == "__main__":
  sys.exit(main())
