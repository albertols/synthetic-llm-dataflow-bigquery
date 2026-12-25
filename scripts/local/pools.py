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
"""Keep the free-text pools across a reset of the emulators.

A reset empties `synthetic_rag.freetext_pools`, so the next launch asks the
model for every pool again: minutes a column, and other values each time.
That is right for a cold measurement and wasteful for everything else (a
million-row run of a table whose pools a 5,000-row run already built).

    uv run python scripts/local/pools.py save       # the store's rows, to disk
    uv run python scripts/local/pools.py restore    # back into a fresh store
    uv run python scripts/local/pools.py list       # what is kept

The rows are kept as they are stored, under `runs/local_loop/_pools/`
(gitignored: a pool holds values a model wrote from a source's rows). A pool
is found again only under its own key (the reference digest, the model, the
column, the target and the settings it was built under), so restoring every
kept pool is safe: a launch whose source or settings differ does not find
one and builds its own.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import emulator_shims
import seed_emulators

REPO = Path(__file__).resolve().parents[2]
KEPT = REPO / "runs" / "local_loop" / "_pools" / "freetext_pools.jsonl"
DATASET = "synthetic_rag"
TABLE = "freetext_pools"
KEY = ("reference_digest", "model_uri", "column", "target")
Row = Mapping[str, Any]


def key_of(row: Row) -> tuple[Any, ...]:
  return tuple(row[name] for name in KEY)


def merged(kept: Sequence[Row], stored: Sequence[Row]) -> list[dict[str, Any]]:
  """`kept` with `stored` on top: one row a key, the store's when both
    have it (it is the newer build)."""
  rows = {key_of(row): dict(row) for row in kept}
  rows.update({key_of(row): dict(row) for row in stored})
  return list(rows.values())


def missing(kept: Sequence[Row], stored: Sequence[Row]) -> list[dict[str, Any]]:
  """The kept rows the store does not hold."""
  have = {key_of(row) for row in stored}
  return [dict(row) for row in kept if key_of(row) not in have]


def read_kept(path: Path = KEPT) -> list[dict[str, Any]]:
  if not path.is_file():
    return []
  return [
      json.loads(line)
      for line in path.read_text(encoding="utf-8").splitlines()
      if line.strip()
  ]


def write_kept(rows: Sequence[Row], path: Path = KEPT) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  part = path.with_suffix(".part")
  part.write_text(
      "".join(json.dumps(dict(row), sort_keys=True) + "\n" for row in rows),
      encoding="utf-8")
  part.replace(path)


def read_stored(client: Any) -> list[dict[str, Any]]:
  """The pool store's rows, or none when the emulator has no such table."""
  fqn = f"{client.project}.{DATASET}.{TABLE}"
  if TABLE not in {t.table_id for t in client.list_tables(DATASET)}:
    return []
  return [{
      name: (list(value) if isinstance(value, (list, tuple)) else value)
      for name, value in row.items()
  }
          for row in client.query(f"SELECT * FROM `{fqn}`")]


def save(client: Any, path: Path = KEPT) -> int:
  """Add the store's pools to the kept ones; returns how many are kept."""
  rows = merged(read_kept(path), read_stored(client))
  if rows:
    write_kept(rows, path)
  return len(rows)


def restore(client: Any, gcs: Any, path: Path = KEPT) -> int:
  """Load the kept pools the store lacks; returns how many were loaded."""
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
  rows = missing(read_kept(path), read_stored(client))
  if not rows:
    return 0
  blob = gcs.bucket(seed_emulators.BUCKET).blob(
      f"{seed_emulators.SEED_PREFIX}/{DATASET}/{TABLE}.kept.jsonl")
  blob.upload_from_string(
      "".join(json.dumps(row) + "\n" for row in rows),
      content_type="application/json")
  fqn = f"{client.project}.{DATASET}.{TABLE}"
  client.load_table_from_uri(
      f"gs://{seed_emulators.BUCKET}/{blob.name}",
      fqn,
      job_config=bigquery.LoadJobConfig(
          schema=client.get_table(fqn).schema,
          source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
          write_disposition=bigquery.WriteDisposition.WRITE_APPEND)).result()
  blob.delete()
  return len(rows)


def listing(rows: Sequence[Row]) -> str:
  if not rows:
    return "no pool is kept"
  lines = ["column | values | target | model | reference digest"]
  for row in sorted(
      rows, key=lambda r: (str(r["column"]), str(r["model_uri"]))):
    cells = (row["column"], len(row.get("values") or
                                []), row["target"], row["model_uri"],
             str(row["reference_digest"])[:12])
    lines.append(" | ".join(str(cell) for cell in cells))
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument("command", choices=["save", "restore", "list"])
  args = parser.parse_args(argv)
  if args.command == "list":
    print(listing(read_kept()))
    return 0
  emulator_shims.install()
  emulator_shims.require_running()
  from google.cloud import bigquery, storage  # pylint: disable=import-outside-toplevel
  client = bigquery.Client()
  if args.command == "save":
    print(f"{save(client)} pools kept in {KEPT.relative_to(REPO)}")
  else:
    print(f"{restore(client, storage.Client())} pools restored")
  return 0


if __name__ == "__main__":
  sys.exit(main())
