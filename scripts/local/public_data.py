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
"""Public relational data for the local emulators: `thelook_ecommerce`.

    uv run python scripts/local/public_data.py fetch            # once, 47 MB
    uv run python scripts/local/public_data.py check --users 2000

The Dataflow Solution Guides deployment generates from snapshots of
`bigquery-public-data.thelook_ecommerce`. Querying that dataset needs a
Google Cloud project; the same tables are also published as Parquet in a
public bucket that needs no account, the one Google's Analytics Lakehouse
solution copies from:

    https://storage.googleapis.com/data-analytics-demos/thelook_ecommerce/

`fetch` downloads six of them into `data/thelook_ecommerce/` (gitignored:
no data is ever committed) and refuses a file whose size or MD5 is not the
one pinned in `SNAPSHOT`, so every clone seeds from the same bytes. The
seventh table, `events`, is 207 MB and holds no key the models use.

The rest of this module is pure table work, with no network and no emulator:

  closed_subset   a deterministic sample that is closed under every foreign
                  key in `FOREIGN_KEYS`: no row in it points at a row that
                  was left out
  verify          the check behind that claim, run before anything is loaded
  bigquery_schema / ndjson
                  what `seed_emulators.py` loads into the BigQuery emulator

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import decimal
import hashlib
import json
import math
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from urllib.request import urlopen

import pyarrow as pa
import pyarrow.parquet as pq

REPO = Path(__file__).resolve().parents[2]
CACHE = REPO / "data" / "thelook_ecommerce"
SOURCE_URL = ("https://storage.googleapis.com/data-analytics-demos/"
              "thelook_ecommerce")
DEFAULT_USERS = 2000


class Snapshot(NamedTuple):
  """One published object: its byte size and base64 MD5, as GCS reports."""
  size: int
  md5: str


# The export dated 2025-03-25. An object replaced upstream fails `fetch`;
# re-pin it here after checking its keys with `check`.
SNAPSHOT: dict[str, Snapshot] = {
    "distribution_centers": Snapshot(1_699, "KwM7WDvgMue/m8XemXRohA=="),
    "products": Snapshot(3_331_116, "PiBMLALm8iews87oUa9q9Q=="),
    "users": Snapshot(8_786_323, "dTwEhuLA0SUcRrzbK1gJkg=="),
    "orders": Snapshot(4_756_407, "29VXwTN5sNLj49Uz7RxfDA=="),
    "order_items": Snapshot(9_794_745, "1oTnBJWuVNXxTgAWzgvvHg=="),
    "inventory_items": Snapshot(20_292_486, "mYVBMLOFanH1ONV1bCvVEw=="),
}

PRIMARY_KEYS: dict[str, str] = {
    "distribution_centers": "id",
    "products": "id",
    "users": "id",
    "orders": "order_id",
    "order_items": "id",
    "inventory_items": "id",
}


class ForeignKey(NamedTuple):
  """`child.cols` references `parent.ref_cols`, as whole tuples."""
  child: str
  cols: tuple[str, ...]
  parent: str
  ref_cols: tuple[str, ...]


# Every edge a local relationship model may declare. The composite ones are
# the widened driving edges of those models: a child row must match its
# parent on the whole tuple, not column by column.
FOREIGN_KEYS: tuple[ForeignKey, ...] = (
    ForeignKey("products", ("distribution_center_id",), "distribution_centers",
               ("id",)),
    ForeignKey("inventory_items",
               ("product_id", "product_distribution_center_id"), "products",
               ("id", "distribution_center_id")),
    ForeignKey("inventory_items", ("product_distribution_center_id",),
               "distribution_centers", ("id",)),
    ForeignKey("orders", ("user_id",), "users", ("id",)),
    ForeignKey("order_items", ("order_id", "user_id"), "orders",
               ("order_id", "user_id")),
    ForeignKey("order_items", ("user_id",), "users", ("id",)),
    ForeignKey("order_items", ("product_id",), "products", ("id",)),
    ForeignKey("order_items", ("inventory_item_id", "product_id"),
               "inventory_items", ("id", "product_id")),
)

Tables = dict[str, pa.Table]


class SnapshotMismatchError(RuntimeError):
  """A downloaded object is not the pinned one."""


class IntegrityError(RuntimeError):
  """A duplicate primary key or an orphan foreign key."""


def url(name: str) -> str:
  """Where `name`'s Parquet export is published."""
  return f"{SOURCE_URL}/{name}/{name}-000000000000.parquet"


def _shown(path: Path) -> str:
  """`path` as a message shows it: relative to the repository if inside."""
  return str(path.relative_to(REPO) if path.is_relative_to(REPO) else path)


def cache_path(name: str, cache: Path = CACHE) -> Path:
  return cache / f"{name}.parquet"


def cached(cache: Path = CACHE) -> bool:
  """True when every pinned table is on disk at its pinned size."""
  return all(
      cache_path(name, cache).is_file() and
      cache_path(name, cache).stat().st_size == pin.size
      for name, pin in SNAPSHOT.items())


def _md5(data: bytes) -> str:
  digest = hashlib.md5(data, usedforsecurity=False).digest()
  return base64.b64encode(digest).decode("ascii")


def fetch_pinned(source: str,
                 pin: Snapshot,
                 path: Path,
                 opener: Callable[..., Any] = urlopen) -> bool:
  """Download `source` to `path` unless it is there at the pinned size.

    The file is written only after its size and MD5 matched the pin, so an
    interrupted or altered download never becomes the cached copy. Returns
    True when it downloaded.
    """
  if path.is_file() and path.stat().st_size == pin.size:
    return False
  path.parent.mkdir(parents=True, exist_ok=True)
  with opener(source, timeout=120) as response:
    data = response.read()
  if len(data) != pin.size or _md5(data) != pin.md5:
    raise SnapshotMismatchError(
        f"{source} is {len(data)} bytes with MD5 {_md5(data)}; the "
        f"pinned snapshot is {pin.size} bytes with MD5 {pin.md5}. The "
        "public export was replaced: check the new file, then update "
        "its entry in SNAPSHOT.")
  part = path.with_suffix(".part")
  part.write_bytes(data)
  part.replace(path)
  return True


def fetch(cache: Path = CACHE,
          opener: Callable[..., Any] = urlopen) -> list[Path]:
  """Download every pinned table that is not already in `cache`."""
  written = []
  for name, pin in SNAPSHOT.items():
    path = cache_path(name, cache)
    if fetch_pinned(url(name), pin, path, opener):
      written.append(path)
  return written


def read(cache: Path = CACHE) -> Tables:
  """The cached tables, whole."""
  if not cached(cache):
    raise FileNotFoundError(
        f"no complete thelook_ecommerce copy in {_shown(cache)}: run "
        "`uv run python scripts/local/public_data.py fetch`")
  return {name: pq.read_table(cache_path(name, cache)) for name in SNAPSHOT}


def _keys(table: pa.Table, cols: tuple[str, ...],
          names: tuple[str, ...]) -> pa.Table:
  """The distinct, fully non-null `cols` tuples of `table`, named `names`."""
  keys = table.select(list(cols)).drop_null().rename_columns(list(names))
  return keys.group_by(list(names)).aggregate([])


def _semi(child: pa.Table, cols: tuple[str, ...], keys: pa.Table,
          order: str) -> pa.Table:
  """The rows of `child` whose `cols` tuple is in `keys`, in `order`."""
  kept = child.join(keys, keys=list(cols), join_type="left semi")
  return kept.sort_by(order)


def orphans(tables: Tables, edge: ForeignKey) -> int:
  """Child rows whose non-null key tuple no parent row carries."""
  child = tables[edge.child].select(list(edge.cols)).drop_null()
  parents = _keys(tables[edge.parent], edge.ref_cols, edge.cols)
  return child.join(
      parents, keys=list(edge.cols), join_type="left anti").num_rows


def duplicate_keys(tables: Tables,
                   name: str,
                   primary_keys: Mapping[str, str] | None = None) -> int:
  """Rows beyond the first for each primary-key value, plus null keys."""
  column = tables[name].column((primary_keys or PRIMARY_KEYS)[name])
  distinct = len(column.drop_null().unique())
  return len(column) - distinct


def _listed(cols: tuple[str, ...]) -> str:
  return ", ".join(cols)


def problems(tables: Tables,
             primary_keys: Mapping[str, str] | None = None,
             foreign_keys: Sequence[ForeignKey] | None = None) -> list[str]:
  """Every duplicate primary key and orphan foreign key, as sentences.

    The keys are thelook's unless another source's are given
    (`scripts/local/open_data.py`)."""
  primary_keys = PRIMARY_KEYS if primary_keys is None else primary_keys
  foreign_keys = FOREIGN_KEYS if foreign_keys is None else foreign_keys
  found = []
  for name in tables:
    duplicates = duplicate_keys(tables, name, primary_keys)
    if duplicates:
      found.append(f"{name}.{primary_keys[name]}: {duplicates} duplicate or "
                   "null keys")
  for edge in foreign_keys:
    missing = orphans(tables, edge)
    if missing:
      found.append(f"{edge.child}({_listed(edge.cols)}) -> {edge.parent}"
                   f"({_listed(edge.ref_cols)}): {missing} orphans")
  return found


def verify(tables: Tables) -> None:
  """Raise unless every key is unique and every foreign key resolves."""
  found = problems(tables)
  if found:
    raise IntegrityError("; ".join(found))


def _drop_orphans(tables: Tables,
                  primary_keys: Mapping[str, str] | None = None,
                  foreign_keys: Sequence[ForeignKey] | None = None) -> Tables:
  """Remove child rows with no parent until none is left."""
  primary_keys = PRIMARY_KEYS if primary_keys is None else primary_keys
  foreign_keys = FOREIGN_KEYS if foreign_keys is None else foreign_keys
  out = dict(tables)
  changed = True
  while changed:
    changed = False
    for edge in foreign_keys:
      child = out[edge.child]
      kept = _semi(child, edge.cols,
                   _keys(out[edge.parent], edge.ref_cols, edge.cols),
                   primary_keys[edge.child])
      if kept.num_rows != child.num_rows:
        out[edge.child] = kept
        changed = True
  return out


def closed_subset(tables: Tables, users: int | None = DEFAULT_USERS) -> Tables:
  """A sample of `tables` that is closed under `FOREIGN_KEYS`.

    `users` users are taken evenly across the id range; then their orders,
    those orders' items, and the inventory items and products those items
    reference. Every distribution center is kept. `None`, or a count the
    table does not exceed, keeps every row that has its parents. The same
    input and count always give the same rows, in primary-key order.
    """
  out = {
      name: table.sort_by(PRIMARY_KEYS[name]) for name, table in tables.items()
  }
  total = out["users"].num_rows
  if users is not None and 0 < users < total:
    out["users"] = out["users"].take(
        [index * total // users for index in range(users)])
    out["orders"] = _semi(out["orders"], ("user_id",),
                          _keys(out["users"], ("id",), ("user_id",)),
                          "order_id")
    order_keys = ("order_id", "user_id")
    out["order_items"] = _semi(out["order_items"], order_keys,
                               _keys(out["orders"], order_keys, order_keys),
                               "id")
    out["inventory_items"] = _semi(
        out["inventory_items"], ("id",),
        _keys(out["order_items"], ("inventory_item_id",), ("id",)), "id")
    referenced = pa.concat_tables([
        _keys(out["order_items"], ("product_id",), ("id",)),
        _keys(out["inventory_items"], ("product_id",), ("id",)),
    ])
    out["products"] = _semi(out["products"], ("id",), referenced, "id")
  return _drop_orphans(out)


def subset_under(tables: Tables, rows: int | None, *, root: str,
                 primary_keys: Mapping[str, str],
                 foreign_keys: Sequence[ForeignKey]) -> Tables:
  """`rows` rows of table `root`, taken evenly across its key, and of
    every other table the rows that descend from them.

    The general form of `closed_subset`, for a source whose foreign keys
    all point up to `root`. `None`, or a count the table does not exceed,
    keeps every row that has its parents. The same input and count always
    give the same rows, in primary-key order.
    """
  out = {
      name: table.sort_by(primary_keys[name]) for name, table in tables.items()
  }
  total = out[root].num_rows
  if rows is not None and 0 < rows < total:
    out[root] = out[root].take([index * total // rows for index in range(rows)])
    reached, pending = {root}, [root]
    while pending:
      parent = pending.pop()
      for edge in foreign_keys:
        if edge.parent == parent and edge.child not in reached:
          out[edge.child] = _semi(out[edge.child], edge.cols,
                                  _keys(out[parent], edge.ref_cols, edge.cols),
                                  primary_keys[edge.child])
          reached.add(edge.child)
          pending.append(edge.child)
  return _drop_orphans(out, primary_keys, foreign_keys)


_BIGQUERY_TYPES: tuple[tuple[Callable[[pa.DataType], bool], str], ...] = (
    (pa.types.is_boolean, "BOOL"),
    (pa.types.is_integer, "INT64"),
    (pa.types.is_floating, "FLOAT64"),
    (pa.types.is_string, "STRING"),
    (pa.types.is_large_string, "STRING"),
    (pa.types.is_timestamp, "TIMESTAMP"),
    (pa.types.is_date, "DATE"),
    (pa.types.is_decimal, "NUMERIC"),
)


def bigquery_schema(
    table: pa.Table,
    descriptions: dict[str, str] | None = None) -> list[dict[str, str]]:
  """`table`'s columns as BigQuery schema fields, every one NULLABLE, with
    the `descriptions` given for them."""
  fields = []
  for field in table.schema:
    for matches, bq_type in _BIGQUERY_TYPES:
      if matches(field.type):
        entry = {"name": field.name, "type": bq_type, "mode": "NULLABLE"}
        if descriptions and field.name in descriptions:
          entry["description"] = descriptions[field.name]
        fields.append(entry)
        break
    else:
      raise TypeError(f"{field.name}: no BigQuery type for {field.type}")
  return fields


def _json_value(value: Any) -> Any:
  if isinstance(value, datetime.datetime):
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")
  if isinstance(value, datetime.date):
    return value.isoformat()
  if isinstance(value, float) and not math.isfinite(value):
    return None
  if isinstance(value, decimal.Decimal):
    # As text, which a NUMERIC column reads exactly; trailing zeros of the
    # export's scale (9) are noise.
    return format(value.normalize(), "f")
  return value


def ndjson_rows(table: pa.Table) -> Iterator[dict[str, Any]]:
  """`table`'s rows as JSON-ready dicts (timestamps as UTC strings)."""
  for row in table.to_pylist():
    yield {name: _json_value(value) for name, value in row.items()}


def ndjson(table: pa.Table) -> bytes:
  """`table` as newline-delimited JSON, the format a load job reads."""
  lines = (
      json.dumps(row, separators=(",", ":"), allow_nan=False)
      for row in ndjson_rows(table))
  return ("\n".join(lines) + "\n").encode("utf-8")


def summary(tables: Tables) -> str:
  """Row counts, key uniqueness and orphans, one line per table or edge."""
  lines = [
      f"  {name:<22}{tables[name].num_rows:>9,} rows   "
      f"{duplicate_keys(tables, name)} duplicate keys" for name in tables
  ]
  for edge in FOREIGN_KEYS:
    lines.append(f"  {edge.child}({_listed(edge.cols)}) -> {edge.parent}: "
                 f"{orphans(tables, edge)} orphans")
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  """Fetch the public tables, or report the keys of the cached copy."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("fetch", help="download the pinned tables once")
  check = commands.add_parser(
      "check", help="row counts and key integrity of a closed subset")
  check.add_argument(
      "--users",
      type=int,
      default=DEFAULT_USERS,
      help="users in the subset; 0 keeps every row (default: %(default)s)")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  try:
    if args.command == "fetch":
      for path in fetch(CACHE):
        print(f"downloaded {_shown(path)}")
      print(f"thelook_ecommerce is in {_shown(CACHE)}")
      return 0
    tables = closed_subset(read(CACHE), args.users or None)
    print(summary(tables))
    verify(tables)
  except (FileNotFoundError, SnapshotMismatchError, IntegrityError) as error:
    # What to do next is in the message; a traceback would bury it.
    print(error, file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
