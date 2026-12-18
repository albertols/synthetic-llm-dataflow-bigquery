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
"""The local inner loop: generate, evaluate, read one scoreboard.

    uv run python scripts/local/loop.py run --table trips \\
        --source_dataset nyc_taxi --num_rows 5000 --label baseline
    uv run python scripts/local/loop.py sweep --table trips \\
        --source_dataset nyc_taxi --seeds 5 --fresh
    uv run python scripts/local/loop.py compare <RUN_OR_SWEEP> <RUN_OR_SWEEP>
    uv run python scripts/local/loop.py history

`run` does, for one table (or one relational launch), what a Dataflow run and
its evaluation do in the cloud, on this machine and in about two minutes:

  1. launch       `run_local.py`, the unchanged launcher on the emulators
  2. export       the source and the landed rows, read back from the BigQuery
                  emulator into the evaluator's offline fixture format. The
                  source rows are in the launch's own reference order
                  (`load_reference_rows`), so the evaluator's reference panel
                  is the sample the generator saw
  3. evaluate     `sdfb-eval run --fixture_dir`, the standalone evaluator
                  (ADR 0041) with no call to GCP, then `sdfb-eval report`
  4. digest       `scripts/e2e/evaluation_digest.py`, the evidence pack the
                  evaluation report prompt reads (`real/` and aliased `oss/`)
  5. scoreboard   the numbers an engine change is judged by, on one screen

Everything lands under `runs/local_loop/<RUN>/` (gitignored):

    launch.log   fixture/   evaluation/   report.json   digest/
    scoreboard.json   scoreboard.md

`eval` is `run` without step 1, for rows that are already landed. `show`
prints a scoreboard again and `compare` puts two side by side.

**History.** A run also keeps what its launch wrote (its `validation_runs`
rows, which the emulator loses at the next reset) and hands them to the
evaluator, so the evaluation names the generation it scored: the run ids,
the generator's version, its configuration. Both go to the ledger under
`runs/local_history/<RUN>/` and from there to the run history the GUI reads
(`history.py`, `stack.sh gui`). `history` lists the ledger: what ran, on
which code and configuration, what it scored and what it cost.

**Seeds.** One run is one seed, and two seeds do not score the same. `sweep`
repeats a run over several seeds and keeps a mean and a spread per reading
(`sweeps.py`); `compare` then calls a difference `moved` only when it
exceeds that spread, and `baseline set` names the sweep later runs are
measured against (`run --against baseline`).

The BigQuery emulator keeps the result of every query it ever ran, and a
whole table read back is its largest. So the source side of an export is
read once per source table and kept in `runs/local_loop/_sources/`, keyed
by the table's row count and a checksum of its rows; and `--fresh` resets
the stack (`stack.sh reset`) and reseeds the source before the run, which
is the way to a long series of runs without the emulator running out of
memory.

The scoreboard reads the evaluator's metrics as they are, the rules the
source obeys within a row among them (`pair.rule_violation_rate`, ADR 0051
D3), and adds one thing the catalogue does not hold: how rows spread over
the day partitions (`row_checks.py`). It grades nothing: a pass or a fail
is the evaluator's.

Design: docs/DESIGN.md §1 Architecture; §11 Evaluation (sdfb-evaluation)
(ADR 0047, 0051).
"""

# f-string fields keep single quotes: yapf 0.43 cannot parse PEP 701 quote
# reuse, and pylint reads those quotes as inconsistent.
# pylint: disable=inconsistent-quotes

from __future__ import annotations

import argparse
import base64
import datetime
import decimal
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import emulator_shims
import history
import pools
import row_checks
import run_local
import runlock
import seed_emulators
import sweeps

REPO = Path(__file__).resolve().parents[2]
RUNS = REPO / "runs" / "local_loop"
SOURCES = RUNS / "_sources"
STACK = REPO / "scripts" / "local" / "stack.sh"
EVALUATOR = REPO / "packages" / "sdfb-evaluation"
DIGEST = REPO / "scripts" / "e2e" / "evaluation_digest.py"
DIGEST_DIR = "digest"
DEFAULT_REFERENCE_ROWS = 10_000
# The most rows of a table handed to the evaluator, per side. A larger table
# is evaluated on a uniform sample of that size and counted whole by SQL.
DEFAULT_EVAL_ROWS = 100_000
DEFAULT_SEEDS = 5
# The container whose memory a run's peak is read from, and how often.
EMULATOR_CONTAINER = "sdfb-local-bigquery-1"
MEMORY_POLL_S = 2.0
_MEMORY_UNITS = {"KiB": 1 / 1024, "MiB": 1.0, "GiB": 1024.0}
# Above this a reading is printed as a count, not to four decimals.
_LARGE = 100
# How many failing columns a scoreboard line names before it says "…".
_COLUMNS_SHOWN = 6

# The evaluator's own readings a change to an engine is judged by, in the
# order the scoreboard prints them. (metric id, what it says in a few words)
STRUCTURE = (
    ("table.pair_trend_score", "pair score (1 is the source)"),
    ("table.corr_max_delta", "largest correlation gap"),
    ("table.corr_rms_delta", "typical correlation gap"),
    ("table.detection_auc", "a classifier tells the sides apart"),
    ("table.pmse_ratio", "the same, as a ratio to its baseline"),
    ("row.null_pattern_tvd", "NULL patterns the source never has"),
    ("row.coverage", "source rows with a synthetic neighbour"),
    ("row.density", "synthetic rows near the source"),
)
PRIVACY = (
    ("row.exact_match_rate", "rows equal to a source row"),
    ("row.near_match_rate", "rows next to a source row"),
    ("row.dcr_train_holdout_share", "closer to the sample than to held-out "
     "rows (0.5 is no leak)"),
    ("row.memorization_lift", "copies of the sample over copies of "
     "held-out rows"),
)
PAIR_METRICS = ("pair.spearman_delta", "pair.pearson_delta",
                "pair.cramers_v_delta", "pair.nmi_delta",
                "pair.contingency_tvd")
# The evaluator's row for each rule the source obeys within a row.
RULE_METRIC = "pair.rule_violation_rate"


class StepFailedError(SystemExit):
  """A step of the loop exited with an error; its log says why."""


def _shown(path: Path) -> str:
  """`path` as a message shows it: relative to the repository if inside."""
  return str(path.relative_to(REPO) if path.is_relative_to(REPO) else path)


# --------------------------------------------------------------------------
# rows out of the emulator
# --------------------------------------------------------------------------
def json_cell(value: Any) -> Any:
  """A BigQuery cell as the evaluator's fixture format writes it."""
  if isinstance(value, datetime.datetime):
    return value.isoformat()
  if isinstance(value, (datetime.date, datetime.time)):
    return value.isoformat()
  if isinstance(value, decimal.Decimal):
    return format(value, "f")
  if isinstance(value, bytes):
    return base64.b64encode(value).decode("ascii")
  if isinstance(value, list):
    return [json_cell(item) for item in value]
  return value


def _fields(table: Any) -> list[dict[str, str]]:
  return [{
      "name": field.name,
      "type": field.field_type,
      "mode": field.mode or "NULLABLE"
  } for field in table.schema]


def _partition_column(table: Any) -> str | None:
  partitioning = getattr(table, "time_partitioning", None)
  return getattr(partitioning, "field", None) or None


def content_key(client: Any, fqn: str) -> tuple[int, str]:
  """(rows, checksum) of a table: the same rows give the same key, whatever
    emulator they were loaded into. One small result, unlike the rows."""
  (row,) = client.query(
      "SELECT COUNT(*) AS n, BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(ref))) "
      f"AS x FROM `{fqn}` AS ref").result()
  return int(row["n"]), str(row["x"])


def read_source(client: Any, fqn: str, rows: int) -> list[dict[str, Any]]:
  """The first `rows` source rows in the order a launch ranks them for its
    sample.

    That order is a hash of each row, so any prefix of it is a uniform
    sample of the table: the first rows are the launch's reference sample,
    the next as many its holdout, and whatever follows a sample of the
    rest. One query serves all three.
    """
  from sdfb_beam.io.bq_sources import load_reference_rows  # pylint: disable=import-outside-toplevel
  return load_reference_rows(table=fqn, limit=rows, client=client)


def sample_size(total: int, eval_rows: int, reference_rows: int) -> int:
  """How many rows of a `total`-row source go to the evaluator: all of
    them up to `eval_rows`, and never fewer than the reference sample and
    its holdout. `eval_rows` 0 means all of them."""
  if eval_rows <= 0:
    return total
  return min(total, max(eval_rows, 2 * reference_rows))


def export_source(client: Any,
                  fqn: str,
                  names: Sequence[str],
                  path: Path,
                  eval_rows: int = 0,
                  reference_rows: int = 0) -> tuple[int, int]:
  """Write `fqn`'s rows to `path` in reference order; returns (rows in the
    table, rows written).

    Read from the emulator once per table content and sample size (module
    docstring), then linked from `SOURCES`.
    """
  total, checksum = content_key(client, fqn)
  rows = sample_size(total, eval_rows, reference_rows)
  cached = SOURCES / f"{fqn.split('.', 1)[1]}.{rows}.{checksum}.json"
  if not cached.is_file():
    SOURCES.mkdir(parents=True, exist_ok=True)
    part = cached.with_suffix(".part")
    _write_rows(part, names, read_source(client, fqn, rows))
    part.replace(cached)
  try:
    os.link(cached, path)
  except OSError:
    shutil.copyfile(cached, path)
  return total, rows


def read_landed(client: Any,
                fqn: str,
                eval_rows: int = 0) -> tuple[int, list[dict[str, Any]]]:
  """(rows landed, the rows for the evaluator): every landed row, or a
    uniform sample of `eval_rows` of them when there are more.

    Queries, not `list_rows`: the emulator's row listing answers with the
    rows of another dataset's table of the same name. The sample is the
    first rows by a hash of each row, the rule the source side uses.
    """
  (count,) = client.query(f"SELECT COUNT(*) AS n FROM `{fqn}`").result()
  total = int(count["n"])
  sql = f"SELECT * FROM `{fqn}`"
  if 0 < eval_rows < total:
    sql = (f"SELECT * FROM `{fqn}` AS syn ORDER BY "
           f"FARM_FINGERPRINT(TO_JSON_STRING(syn)) LIMIT {int(eval_rows)}")
  return total, [dict(row.items()) for row in client.query(sql)]


def partition_shares(client: Any, fqn: str, column: str) -> dict[str, int]:
  """Rows per day of `column` over the whole table, counted by the
    emulator: exact, whatever the evaluator was handed."""
  rows = client.query(
      f"SELECT CAST(DATE(`{column}`) AS STRING) AS day, COUNT(*) AS n "
      f"FROM `{fqn}` WHERE `{column}` IS NOT NULL GROUP BY day")
  return {str(row["day"]): int(row["n"]) for row in rows}


def whole_table(client: Any, source_fqn: str, landing_fqn: str,
                column: str | None) -> dict[str, Any]:
  """What is true of both whole tables when the evaluator saw a sample:
    how the rows spread over the partition days, both sides."""
  if not column:
    return {}
  source = partition_shares(client, source_fqn, column)
  landed = partition_shares(client, landing_fqn, column)
  total_source, total_landed = sum(source.values()), sum(landed.values())
  if not total_source or not total_landed:
    return {}
  top = max(source, key=lambda day: source[day])
  distance = sum(
      abs(
          source.get(day, 0) / total_source - landed.get(day, 0) / total_landed)
      for day in set(source) | set(landed)) / 2
  return {
      "partition": {
          "column": column,
          "days_source": len(source),
          "days_synthetic": len(landed),
          "share_tvd": round(distance, 6),
          "top_day": top,
          "top_share_source": round(source[top] / total_source, 6),
          "top_share_synthetic": round(landed.get(top, 0) / total_landed, 6),
      }
  }


MODEL_POOL = "freetext_llm_pool"


def model_columns(launch: Sequence[Mapping[str, Any]],
                  landing_fqn: str) -> list[str]:
  """The columns of `landing_fqn` the launch asked a model for: its
    record's `derived.generation_plan` (ADR 0051), from the launch's own
    `validation_runs` rows. None for a launch that recorded no plan."""
  for row in launch:
    config = row.get("config")
    try:
      snapshot = json.loads(config) if isinstance(config, str) else config
    except ValueError:
      continue
    derived = (snapshot or {}).get("derived") or {}
    plan = (derived.get("generation_plan") or {}).get(landing_fqn)
    if plan:
      return sorted(c for c, route in plan.items() if route == MODEL_POOL)
  return []


def value_spread(client: Any, fqn: str, column: str) -> dict[str, int]:
  """How the non-NULL values of `column` spread over the whole table,
    counted by the emulator: its rows, its distinct values, and the rows of
    its most frequent value."""
  (row,) = client.query(
      "SELECT COUNT(*) AS distinct_values, SUM(n) AS value_rows, MAX(n) AS top "
      f"FROM (SELECT `{column}` AS v, COUNT(*) AS n FROM `{fqn}` "
      f"WHERE `{column}` IS NOT NULL GROUP BY v)").result()
  return {
      "rows": int(row["value_rows"] or 0),
      "distinct": int(row["distinct_values"] or 0),
      "top": int(row["top"] or 0),
  }


def text_spread(client: Any, source_fqn: str, landing_fqn: str,
                columns: Sequence[str]) -> list[dict[str, Any]]:
  """Per model-written column, over both whole tables: how many distinct
    values the source holds and how many landed, how many landed rows share
    a value on average, and the share of its most frequent value. A pool is
    a fixed number of values whatever the rows asked for, so this is where a
    large launch shows it: the evaluator reads a sample, and a sample of
    100,000 rows cannot tell 512 values from many."""
  spread = []
  for column in columns:
    source = value_spread(client, source_fqn, column)
    landed = value_spread(client, landing_fqn, column)
    if not landed["rows"]:
      continue
    spread.append({
        "column": column,
        "distinct_source": source["distinct"],
        "distinct_synthetic": landed["distinct"],
        "rows_per_value": round(landed["rows"] / landed["distinct"], 2),
        "top_share_source": round(source["top"] / max(source["rows"], 1), 6),
        "top_share_synthetic": round(landed["top"] / landed["rows"], 6),
    })
  return spread


def _write_rows(path: Path, names: Sequence[str],
                rows: Sequence[Mapping[str, Any]]) -> None:
  path.write_text(
      json.dumps([{
          name: json_cell(row.get(name)) for name in names
      } for row in rows],
                 separators=(",", ":")),
      encoding="utf-8")


def launch_rows(client: Any, run_id: str) -> list[dict[str, Any]]:
  """The `validation_runs` rows launch `run_id` wrote, oldest first, as JSON
    cells.

    A relational launch records one row per table, under run ids that extend
    the launch's. The emulator loses these rows at its next reset, and they
    are the only record of which code and configuration generated what the
    evaluation scores: the loop hands them to the evaluator and keeps them
    in the ledger (`history.py`).
    """
  return _rows_of_launch(client, "validation_runs", run_id)


def _rows_of_launch(client: Any, table: str,
                    run_id: str) -> list[dict[str, Any]]:
  """The rows launch `run_id` wrote to `table` of the quality dataset,
    oldest first, as JSON cells."""
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
  project = emulator_shims.DEFAULT_PROJECT
  job = client.query(
      "SELECT * FROM "
      f"`{project}.{seed_emulators.QUALITY_DATASET}.{table}` "
      "WHERE run_id = @run OR STARTS_WITH(run_id, CONCAT(@run, '-')) "
      "ORDER BY created_at",
      job_config=bigquery.QueryJobConfig(query_parameters=[
          bigquery.ScalarQueryParameter("run", "STRING", run_id)
      ]))
  return [{
      column: json_cell(value) for column, value in row.items()
  } for row in job.result()]


def telemetry_rows(client: Any, run_id: str) -> dict[str, list[dict[str, Any]]]:
  """The rows launch `run_id` wrote to the telemetry tables (ADR 0056), by
    table: what it recorded about its adapters and its model server. Like
    the `validation_runs` rows, the emulator loses them at its next reset,
    so the loop keeps them in the ledger. A table the emulator does not
    have, or that does not answer, gives no row: the run is kept without."""
  from google.api_core import exceptions  # pylint: disable=import-outside-toplevel
  rows: dict[str, list[dict[str, Any]]] = {}
  for table in history.TELEMETRY_TABLES:
    try:
      rows[table] = _rows_of_launch(client, table, run_id)
    except exceptions.GoogleAPIError:
      rows[table] = []
  return rows


def landed_tables(rows: Sequence[Mapping[str, Any]],
                  landing_dataset: str) -> list[str]:
  """The tables a launch landed in `landing_dataset`, in the order it
    recorded them (`launch_rows`)."""
  prefix = f"{emulator_shims.DEFAULT_PROJECT}.{landing_dataset}."
  names = [
      str(row["landing_table"])[len(prefix):]
      for row in rows
      if str(row.get("landing_table") or "").startswith(prefix)
  ]
  return list(dict.fromkeys(names))


def launch_fields(rows: Sequence[Mapping[str, Any]],
                  relationships: str | None) -> dict[str, str]:
  """What no `validation_runs` row records about the launch, for the
    evaluator's fixture: when it ran, and which relationship model it
    applied."""
  times = sorted(
      str(row[column])
      for row in rows
      for column in ("launched_at", "created_at")
      if row.get(column))
  fields = {"started_at": times[0], "finished_at": times[-1]} if times else {}
  if relationships:
    from sdfb_core.contracts.relationships import parse_relationship_model  # pylint: disable=import-outside-toplevel
    text = (REPO / relationships).read_text(encoding="utf-8")
    fields["model_name"] = parse_relationship_model(
        text, source=relationships).model
    digest = next((row["relationships_digest"]
                   for row in rows
                   if row.get("relationships_digest")), None)
    if digest:
      fields["model_sha"] = str(digest)
  return fields


def _model_tables(path: str | None) -> dict[str, Any]:
  if not path:
    return {}
  from sdfb_core.contracts.relationships import parse_relationship_model  # pylint: disable=import-outside-toplevel
  text = (REPO / path).read_text(encoding="utf-8")
  return dict(parse_relationship_model(text, source=path).tables)


class ClosedSampleError(SystemExit):
  """A relationship model a closed sample cannot be cut from."""


def closed_order(tables: Sequence[str],
                 model: Mapping[str, Any]) -> list[tuple[str, Any]]:
  """The tables of a relational launch parents first, each with the edge to
    its parent among `tables` (None for a root). A table with two parents
    among `tables` is refused: the rows kept for one parent would point at
    rows of the other that were left out."""
  order: list[tuple[str, Any]] = []
  waiting = list(tables)
  while waiting:
    placed = 0
    for name in list(waiting):
      relations = model.get(name)
      edges = [
          edge for edge in (relations.fk if relations else ())
          if edge.ref in tables
      ]
      if len(edges) > 1:
        raise ClosedSampleError(
            f"--eval_roots: `{name}` has {len(edges)} parents in this launch; "
            "a closed sample needs one parent a table (leave --eval_roots "
            "out and the launch is evaluated whole)")
      if edges and edges[0].ref not in dict(order):
        continue
      order.append((name, edges[0] if edges else None))
      waiting.remove(name)
      placed += 1
    if not placed:
      raise ClosedSampleError(
          f"--eval_roots: no order of {waiting} puts parents first")
  return order


def root_query(fqn: str, roots: int) -> str:
  """The first `roots` rows of a root table in the launch's own ranking."""
  return (f"SELECT * FROM `{fqn}` AS ref ORDER BY "
          f"FARM_FINGERPRINT(TO_JSON_STRING(ref)) LIMIT {int(roots)}")


def _key_literal(value: Any) -> str:
  if isinstance(value, bool) or not isinstance(value, (int, str)):
    raise ClosedSampleError(
        f"--eval_roots: a key value of type {type(value).__name__}; a closed "
        "sample keys on INT64 and STRING columns")
  return str(value) if isinstance(value, int) else json.dumps(
      value, ensure_ascii=False)


def parent_keys(edge: Any, parent_rows: Sequence[Mapping[str,
                                                         Any]]) -> set[tuple]:
  """The key tuples of the kept parent rows that a child row can point at
    (a tuple holding a NULL points at none)."""
  keys = (
      tuple(row.get(column) for column in edge.ref_cols) for row in parent_rows)
  return {key for key in keys if None not in key}


def child_query(fqn: str, edge: Any, keys: set[tuple]) -> str | None:
  """The rows of a child table that may hang from the kept `keys` of its
    parent: each key column within the values kept for it, one list a
    column (None: no key kept, so no row). The lists keep a superset of the
    rows when the key has two columns; `hangs_from` is exact. A join to the
    parent's query is what this replaces: the BigQuery emulator evaluated it
    row by row and dropped the connection on a quarter of a million rows."""
  if not keys:
    return None
  lists = []
  for index, column in enumerate(edge.cols):
    values = sorted({key[index] for key in keys}, key=str)
    lists.append(f"ref.`{column}` IN ({', '.join(map(_key_literal, values))})")
  where = " AND ".join(lists)
  return (f"SELECT * FROM `{fqn}` AS ref WHERE {where} ORDER BY "
          "FARM_FINGERPRINT(TO_JSON_STRING(ref))")


def hangs_from(edge: Any, keys: set[tuple], row: Mapping[str, Any]) -> bool:
  return tuple(row.get(column) for column in edge.cols) in keys


def closed_rows(client: Any, project: str, dataset: str, tables: Sequence[str],
                model: Mapping[str, Any], roots: int) -> dict[str, list[dict]]:
  """Per table of a relational launch, its rows in a closed sample: `roots`
    rows of each table that has no parent among `tables` (the first in the
    order a launch ranks rows, so a uniform sample), and of every other
    table the rows that hang from the kept rows of its parent. No kept row
    points at a row that was left out, so orphans and fan-out read the same
    as on the whole tables. Rows come back in the launch's own ranking."""
  kept: dict[str, list[dict]] = {}
  for name, edge in closed_order(tables, model):
    fqn = f"{project}.{dataset}.{name}"
    if edge is None:
      kept[name] = [
          dict(row.items()) for row in client.query(root_query(fqn, roots))
      ]
      continue
    keys = parent_keys(edge, kept[edge.ref])
    sql = child_query(fqn, edge, keys)
    rows = [] if sql is None else (
        dict(row.items()) for row in client.query(sql))
    kept[name] = [row for row in rows if hangs_from(edge, keys, row)]
  return kept


def closed_panel(parents: int, kept: int, reference_rows: int) -> int:
  """How many leading rows of a closed sample's source file are the
    launch's reference sample with as many held-out rows after them: the
    whole panel for a parentless table that kept that many rows, none
    otherwise. With none, the evaluator leaves out the tests that compare
    the two (it says so) instead of running them on rows that are not the
    reference sample."""
  if parents or kept < 2 * reference_rows:
    return 0
  return reference_rows


def _closed_sides(client: Any, closed: Mapping[str, Mapping[str, list[dict]]],
                  name: str, source_fqn: str, landing_fqn: str, path: Path,
                  names: Sequence[str]) -> tuple[int, int, int, list[dict]]:
  """One table's two sides of a closed sample: the source rows written to
    `path`; (rows in the source, source rows kept, rows landed, the landed
    rows kept)."""
  source_rows, landed_rows = (
      content_key(client, fqn)[0] for fqn in (source_fqn, landing_fqn))
  _write_rows(path, names, closed["source"][name])
  return (source_rows, len(closed["source"][name]), landed_rows,
          closed["synthetic"][name])


def export(
    client: Any,
    out: Path,
    *,
    tables: Sequence[str],
    source_dataset: str,
    landing_dataset: str,
    engine: str,
    reference_rows: int,
    relationships: str | None,
    launch: Sequence[Mapping[str, Any]] = (),
    eval_rows: int = 0,
    eval_roots: int = 0,
    pool_rows: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
  """Write the evaluator fixture for `tables` under `out`.

    `launch` are the launch's own `validation_runs` rows (`launch_rows`):
    with them the evaluation names the generation it scores. `pool_rows` are
    the rows of the launch's free-text pool store: the evaluator's pool
    tests need them, and the emulator loses them at its next reset. A table with
    more than `eval_rows` rows goes to the evaluator as a uniform sample of
    that size, with its true row count beside it (0: always whole). The
    tables of a relational launch are never sampled table by table: the
    rows would lose the parents their children point at. They go whole, or
    with `eval_roots` as a closed sample (`closed_rows`). Returns what the
    scoreboard needs besides the evaluation: per table, its schema, its
    partition column, its row counts and where its rows are.
    """
  out.mkdir(parents=True, exist_ok=True)
  project = emulator_shims.DEFAULT_PROJECT
  model = _model_tables(relationships)
  closed: dict[str, dict[str, list[dict]]] = {}
  if relationships and eval_roots > 0:
    closed = {
        side: closed_rows(client, project, dataset, tables, model, eval_roots)
        for side, dataset in (("source", source_dataset), ("synthetic",
                                                           landing_dataset))
    }
  elif relationships:
    eval_rows = 0
  specs, meta = [], {}
  for name in tables:
    source_fqn = f"{project}.{source_dataset}.{name}"
    landing_fqn = f"{project}.{landing_dataset}.{name}"
    source_table = client.get_table(source_fqn)
    fields = _fields(source_table)
    names = [field["name"] for field in fields]
    relations = model.get(name)
    panel_rows = None
    if closed:
      (source_rows, source_kept, landed_rows,
       landed) = _closed_sides(client, closed, name, source_fqn, landing_fqn,
                               out / f"{name}.source.json", names)
      parents = sum(
          edge.ref in tables for edge in (relations.fk if relations else ()))
      panel_rows = closed_panel(parents, source_kept, reference_rows)
    else:
      source_rows, source_kept = export_source(
          client,
          source_fqn,
          names,
          out / f"{name}.source.json",
          eval_rows=eval_rows,
          reference_rows=reference_rows)
      landed_rows, landed = read_landed(client, landing_fqn, eval_rows)
    _write_rows(out / f"{name}.synthetic.json", names, landed)
    sampled = source_kept < source_rows or len(landed) < landed_rows
    specs.append({
        "name":
            name,
        "schema":
            fields,
        "pk":
            list(relations.pk) if relations else [],
        "identity":
            list(relations.identity) if relations else [],
        "edges": [{
            "cols": list(edge.cols),
            "ref": edge.ref,
            "ref_cols": list(edge.ref_cols),
            "enforced": edge.enforced
        }
                  for edge in (relations.fk if relations else ())
                  if edge.ref in tables],
        "panel_rows":
            min(reference_rows, source_rows)
            if panel_rows is None else panel_rows,
        "landing_table":
            landing_fqn,
        "source_table":
            source_fqn,
        # The tables' true counts, when the files hold a sample of them.
        **({
            "rows_source": source_rows,
            "rows_synthetic": landed_rows
        } if sampled else {}),
        # A closed sample: the evaluator reads its edges as whole.
        **({
            "closed": True
        } if closed else {}),
    })
    column = _partition_column(source_table)
    meta[name] = {
        "fields": fields,
        "partition_column": column,
        "rows_source": source_rows,
        "rows_synthetic": landed_rows,
    }
    text = text_spread(client, source_fqn, landing_fqn,
                       model_columns(launch, landing_fqn))
    if text:
      meta[name]["text"] = text
    note = ""
    if sampled:
      meta[name]["rows_evaluated"] = [source_kept, len(landed)]
      meta[name]["whole"] = whole_table(client, source_fqn, landing_fqn, column)
      if closed:
        meta[name]["closed_roots"] = eval_roots
      note = f" (evaluated on {source_kept:,} and {len(landed):,})"
    print(f"exported {name}: {source_rows:,} source rows, "
          f"{landed_rows:,} landed rows{note}")
  # Parents first, as the evaluator's manifest asks.
  order = {name: index for index, name in enumerate(tables)}
  specs.sort(key=lambda spec: (len(spec["edges"]), order[spec["name"]]))
  manifest: dict[str, Any] = {
      "project": project,
      "params": {
          "engine": engine
      },
      "tables": specs
  }
  if launch:
    manifest["validation_runs"] = [dict(row) for row in launch]
    manifest["launch"] = launch_fields(launch, relationships)
  if pool_rows:
    manifest["freetext_pools"] = [{
        name: json_cell(value) for name, value in row.items()
    } for row in pool_rows]
  (out / "fixture.json").write_text(
      json.dumps(manifest, indent=1), encoding="utf-8")
  return meta


def typed_rows(path: Path, fields: Sequence[Mapping[str, str]]) -> list[dict]:
  """A fixture rows file with temporal cells back as Python values (what
    `row_checks` spreads over days)."""
  temporal = {
      field["name"]: field["type"]
      for field in fields
      if field["type"] in ("TIMESTAMP", "DATETIME", "DATE")
  }
  rows = json.loads(path.read_text(encoding="utf-8"))
  for row in rows:
    for name, kind in temporal.items():
      value = row.get(name)
      if value is not None:
        row[name] = (
            datetime.date.fromisoformat(value)
            if kind == "DATE" else datetime.datetime.fromisoformat(value))
  return rows


# --------------------------------------------------------------------------
# the steps that are other programs
# --------------------------------------------------------------------------
def peak_mib(max_rss: int, platform: str = sys.platform) -> int:
  """`ru_maxrss` in MiB: macOS reports bytes, Linux kibibytes."""
  return round(max_rss / (1024 * 1024 if platform == "darwin" else 1024))


def _step(name: str,
          argv: Sequence[str],
          log: Path,
          peaks: dict[str, int] | None = None) -> float:
  """Run one step with its output in `log`; stop the loop if it fails.
    Returns the seconds it took, and notes in `peaks` the most memory any
    one of the step's processes held, in MiB."""
  started = time.monotonic()
  with log.open(
      "w", encoding="utf-8") as handle, subprocess.Popen(
          argv, cwd=REPO, stdout=handle, stderr=subprocess.STDOUT) as process:
    # `wait4` and not `wait`: it returns this child's own resource usage.
    _, status, usage = os.wait4(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(status)
  seconds = time.monotonic() - started
  if process.returncode:
    tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
    print("\n".join(tail), file=sys.stderr)
    raise StepFailedError(f"{name} failed (exit {process.returncode}): "
                          f"{_shown(log)}")
  if peaks is not None:
    peaks[name] = peak_mib(usage.ru_maxrss)
  print(f"{name}: {seconds:.0f} s")
  return seconds


def fresh_stack(
    source_dataset: str,
    table: str,
    log: Path,
    source_rows: int | None = None,
    peaks: dict[str, int] | None = None,
    users: int | None = None,
    after_reset: Callable[[], None] | None = None) -> dict[str, float]:
  """Reset the emulators and seed them again. The fixtures and the default
    subset of the public tables come back on their own; this adds `table`
    when it is a skew scenario (at `source_rows` rows when given) or a text
    scenario, the whole dataset when it is an open one (`source_rows` rows
    of its root table, 0 for every row), or reloads the public tables at
    `users` users when that is asked of them (0: every row). The run history
    is not reset.
    `after_reset` is called once the emulators are new. Returns each step's
    seconds."""
  seconds = {"reset": _step("reset", [str(STACK), "reset"], log, peaks)}
  if after_reset is not None:
    after_reset()
  seed = [sys.executable, str(REPO / "scripts" / "local" / "seed_emulators.py")]
  if source_dataset == seed_emulators.skew_scenarios.SOURCE_DATASET:
    size = ["--rows", str(source_rows)] if source_rows else []
    seed += ["--scenario", table, *size]
  elif source_dataset == seed_emulators.text_scenarios.SOURCE_DATASET:
    seed += ["--text", table]
  elif source_dataset in seed_emulators.open_data.DATASETS:
    # 0 is "every row" for an open dataset, and a size like any other.
    size = ["--open_rows", str(source_rows)] if source_rows is not None else []
    seed += ["--open", source_dataset, *size]
  elif (source_dataset == seed_emulators.PUBLIC_SOURCE_DATASET and
        users is not None):
    seed += ["--public", "--users", str(users), "--replace"]
  else:
    return seconds
  seconds["seed"] = _step("seed", seed, log.with_name("seed.log"), peaks)
  return seconds


class MemoryPeak:
  """The BigQuery emulator's peak memory while a block runs, in MiB.

    `docker stats` is sampled every two seconds on a thread; `peak` is None
    when Docker never answered (another runtime, or no container by that
    name). `restart` forgets what was seen so far: a run that resets the
    emulator first must not count what the previous run left in it.
    """

  def __init__(self, container: str = EMULATOR_CONTAINER) -> None:
    self._container = container
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._watch, daemon=True)
    self._lock = threading.Lock()
    self._epoch = 0
    self.peak: int | None = None

  def restart(self) -> None:
    """Start the peak again; a sample already on its way is dropped."""
    with self._lock:
      self._epoch += 1
      self.peak = None

  def note(self, used: float | None, epoch: int) -> None:
    """Count one sample taken during `epoch`."""
    with self._lock:
      if used is not None and epoch == self._epoch:
        self.peak = max(self.peak or 0, round(used))

  @staticmethod
  def parse(usage: str) -> float | None:
    """`1.935GiB / 7.738GiB` -> 1981.4 (MiB); None for anything else."""
    match = re.match(r"\s*([0-9.]+)\s*(KiB|MiB|GiB)", usage)
    if match is None:
      return None
    return float(match.group(1)) * _MEMORY_UNITS[match.group(2)]

  def _watch(self) -> None:
    while not self._stop.is_set():
      epoch = self._epoch
      try:
        done = subprocess.run([
            "docker", "stats", "--no-stream", "--format", "{{.MemUsage}}",
            self._container
        ],
                              capture_output=True,
                              text=True,
                              timeout=15,
                              check=False)
        used = self.parse(done.stdout)
      except (OSError, subprocess.SubprocessError):
        used = None
      self.note(used, epoch)
      self._stop.wait(MEMORY_POLL_S)

  def __enter__(self) -> MemoryPeak:
    self._thread.start()
    return self

  def __exit__(self, *exc: object) -> None:
    self._stop.set()
    self._thread.join(timeout=20)


def launch_argv(args: argparse.Namespace, run_id: str,
                passthrough: Sequence[str]) -> list[str]:
  """`run_local.py`'s argv for this run."""
  argv = [
      sys.executable,
      str(REPO / "scripts" / "local" / "run_local.py"), "--table", args.table,
      "--source_dataset", args.source_dataset, "--landing_dataset",
      args.landing_dataset, "--engine", args.engine, "--num_rows",
      str(args.num_rows), "--run_id", run_id
  ]
  if args.relationships:
    argv += ["--relationships", args.relationships]
  if args.config:
    argv += ["--config", args.config]
  if getattr(args, "model", None):
    argv += ["--model", args.model]
  return [
      *argv, "--", f"--reference_rows_limit={args.reference_rows}", *passthrough
  ]


def evaluate(
    run_dir: Path,
    peaks: dict[str, int] | None = None
) -> tuple[dict[str, Any], dict[str, float]]:
  """Steps 3 and 4: the evaluator on the fixture, its report, the digest.
    Returns the report and the seconds of each step; `peaks` as in `_step`."""
  evaluation = run_dir / "evaluation"
  tool = ["uv", "run", "--project", str(EVALUATOR), "sdfb-eval"]
  seconds = {}
  seconds["evaluate"] = _step("evaluate", [
      *tool, "run", "--fixture_dir",
      str(run_dir / "fixture"), "--sink", "local_json", "--output_local",
      str(evaluation)
  ], run_dir / "evaluate.log", peaks)
  (written,) = [path for path in evaluation.iterdir() if path.is_dir()]
  report = run_dir / "report.json"
  with report.open("w", encoding="utf-8") as handle:
    done = subprocess.run(
        [*tool, "report", "--local",
         str(written), "--format", "json"],
        cwd=REPO,
        stdout=handle,
        stderr=subprocess.PIPE,
        text=True,
        check=False)
  if done.returncode:
    raise StepFailedError(f"report failed: {done.stderr[-500:]}")
  seconds["digest"] = _step("digest", [
      sys.executable,
      str(DIGEST), "digest", "--report-json",
      str(report), "--out-root",
      str(run_dir), "--report-id", DIGEST_DIR
  ], run_dir / "digest.log")
  return json.loads(report.read_text(encoding="utf-8")), seconds


# --------------------------------------------------------------------------
# the scoreboard
# --------------------------------------------------------------------------
def _reading(row: Mapping[str, Any]) -> dict[str, Any]:
  return {
      "value": row.get("value"),
      "status": row.get("status"),
      "baseline": row.get("baseline_value"),
  }


def _detail(row: Mapping[str, Any]) -> dict[str, Any]:
  detail = row.get("detail") or {}
  return json.loads(detail) if isinstance(detail, str) else dict(detail)


def _rounded(value: Any) -> Any:
  return round(value, 6) if isinstance(value, float) else value


def rules_of(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
  """The evaluator's `pair.rule_violation_rate` rows of a table as the
    scoreboard's rules (kind, every column, the calendar part, the share
    of the source rows that obey it, its chance and the share of landed
    rows that break it), worst first; a rule no landed row could be
    counted against has no violations (None)."""
  out = []
  for row in rows:
    detail = _detail(row)
    out.append({
        "kind":
            detail.get("rule"),
        "columns":
            list(
                detail.get("columns") or
                [row.get("column_name"),
                 row.get("column_name_2")]),
        "detail":
            detail.get("rule_detail") or "",
        "source_support":
            _rounded(detail.get("support")),
        "chance":
            _rounded(detail.get("chance")),
        "violations":
            _rounded(row.get("value")),
    })
  out.sort(key=lambda item:
           (item["violations"] is None, -(item["violations"] or 0.0)))
  return out


def _table_board(name: str, metrics: Sequence[Mapping[str, Any]],
                 meta: Mapping[str, Any], fixture: Path) -> dict[str, Any]:
  mine = [row for row in metrics if row.get("table_name") == name]
  by_id: dict[str, list[Mapping[str, Any]]] = {}
  for row in mine:
    by_id.setdefault(str(row["metric_id"]), []).append(row)
  single = {
      metric: _reading(rows[0])
      for metric, rows in by_id.items()
      if len(rows) == 1
  }
  columns = {}
  for metric, rows in sorted(by_id.items()):
    if metric.split(".")[0] in ("column", "field"):
      fails = [
          str(row["column_name"]) for row in rows if row["status"] == "fail"
      ]
      graded = sum(row["status"] in ("pass", "warn", "fail") for row in rows)
      if fails:
        columns[metric] = {"fail": len(fails), "of": graded, "columns": fails}
  pairs = {}
  for metric in PAIR_METRICS:
    rows = by_id.get(metric, [])
    pairs[metric] = {
        "graded": sum(r["status"] in ("pass", "warn", "fail") for r in rows),
        "fail": sum(r["status"] == "fail" for r in rows),
    }
  board: dict[str, Any] = {
      "rows_source": meta["rows_source"],
      "rows_synthetic": meta["rows_synthetic"],
      # Present when the evaluator saw a sample: how many rows of each side,
      # and what was counted over the whole tables instead.
      **{
          key: meta[key]
          for key in ("rows_evaluated", "whole", "closed_roots", "text")
          if key in meta
      },
      "structure": {
          m: single[m] for m, _ in STRUCTURE if m in single
      },
      "privacy": {
          m: single[m] for m, _ in PRIVACY if m in single
      },
      "scores": {
          m: single[m]["value"] for m in sorted(single) if m.endswith("_score")
      },
      "pairs": pairs,
      "columns": columns,
      "rules": rules_of(by_id.get(RULE_METRIC, [])),
  }
  if meta.get("partition_column"):
    fields = meta["fields"]
    board["partition"] = row_checks.partition_skew(
        typed_rows(fixture / f"{name}.source.json", fields),
        typed_rows(fixture / f"{name}.synthetic.json", fields),
        meta["partition_column"])
  return board


def _dependence(digest: Mapping[str, Any]) -> dict[str, Any]:
  """Per pair metric: of the pairs that depend on each other in the source,
    how many the landed rows lost; and how many it invented."""
  out: dict[str, dict[str, int]] = {}
  for cell in (digest.get("pairs") or {}).get("by_kind") or []:
    entry = out.setdefault(
        str(cell["metric_id"]), {
            "source_dependent": 0,
            "lost": 0,
            "invented": 0
        })
    entry["source_dependent"] += int(cell.get("source_dependent") or 0)
    entry["lost"] += int(cell.get("source_dependent_fail") or 0)
    entry["invented"] += int(cell.get("invented") or 0)
  return out


def scoreboard(run_dir: Path, report: Mapping[str, Any],
               meta: Mapping[str, Any], header: Mapping[str, Any]) -> dict:
  """The run's scoreboard, from the evaluator's rows and the fixture."""
  digest_path = run_dir / DIGEST_DIR / "real" / "evaluation_digest.json"
  digest = json.loads(digest_path.read_text(encoding="utf-8"))
  metrics = report["metrics"]
  return {
      **header,
      "evaluation_id": report.get("evaluation_id"),
      "status": report.get("status"),
      "dependence": _dependence(digest),
      "tables": {
          name: _table_board(name, metrics, table_meta, run_dir / "fixture")
          for name, table_meta in meta.items()
      },
  }


def _number(value: Any) -> str:
  if value is None:
    return "—"
  if isinstance(value, float):
    return f"{value:.4f}" if abs(value) < _LARGE else f"{value:,.1f}"
  return str(value)


def _text_lines(table: Mapping[str, Any]) -> list[str]:
  """The spread of the columns a model wrote, over the whole tables."""
  if not table.get("text"):
    return []
  lines: list[str] = []
  lines += [
      "", "| column a model wrote | distinct in the source | distinct "
      "landed | landed rows a value | most frequent value's share "
      "(source) |", "|---|---:|---:|---:|---:|"
  ]
  for cell in table["text"]:
    lines.append(f"| `{cell['column']}` | {cell['distinct_source']:,} | "
                 f"{cell['distinct_synthetic']:,} | "
                 f"{_number(cell['rows_per_value'])} | "
                 f"{cell['top_share_synthetic']:.2%} "
                 f"({cell['top_share_source']:.2%}) |")
  return lines


def _sample_lines(table: Mapping[str, Any]) -> list[str]:
  """What to say above a table that was evaluated on a sample."""
  if "rows_evaluated" not in table:
    return []
  lines: list[str] = []
  kept_source, kept_landed = table["rows_evaluated"]
  how = "a uniform sample"
  if table.get("closed_roots"):
    how = (f"a closed sample (the rows that hang from "
           f"{table['closed_roots']:,} root rows a side)")
  lines += [
      f"Evaluated on {how}: {kept_source:,} source rows and "
      f"{kept_landed:,} landed rows. The readings below are of the "
      "sample.", ""
  ]
  whole = (table.get("whole") or {}).get("partition")
  if whole:
    lines += [
        f"Over the whole tables, by `{whole['column']}`: "
        f"{whole['days_synthetic']} days landed for "
        f"{whole['days_source']} in the source; the source's largest day "
        f"holds {whole['top_share_synthetic']:.1%} of the landed rows "
        f"(source {whole['top_share_source']:.1%}); share distance "
        f"{whole['share_tvd']:.3f}.", ""
    ]
  return lines


def render(board: Mapping[str, Any]) -> str:
  """The scoreboard as markdown."""
  lines = [
      f"# {board['run']}", "",
      f"engine `{board['engine']}` · {board['num_rows']:,} rows asked · "
      f"evaluation `{board['evaluation_id']}` ({board['status']})", ""
  ]
  if board.get("pools_restored"):
    lines += [
        f"{board['pools_restored']} stored pools were put back after the "
        "reset: a pool this launch found was not built by it, and its "
        "launch time is not a cold launch's.", ""
    ]
  dependence = board.get("dependence") or {}
  if dependence:
    lines += [
        "## Dependence between columns", "",
        "| metric | dependent in the source | lost | invented |",
        "|---|---:|---:|---:|"
    ]
    for metric, cell in sorted(dependence.items()):
      lines.append(f"| `{metric}` | {cell['source_dependent']} | "
                   f"{cell['lost']} | {cell['invented']} |")
    lines.append("")
  for name, table in board["tables"].items():
    lines += [
        f"## {name}", "", f"{table['rows_source']:,} source rows, "
        f"{table['rows_synthetic']:,} landed.", ""
    ]
    lines += _sample_lines(table)
    lines += ["| reading | value | baseline | status |", "|---|---:|---:|---|"]
    labels = dict(STRUCTURE + PRIVACY)
    for group in ("structure", "privacy"):
      for metric, reading in table[group].items():
        lines.append(
            f"| `{metric}` — {labels[metric]} | {_number(reading['value'])} "
            f"| {_number(reading['baseline'])} | {reading['status']} |")
    partition = table.get("partition")
    if partition:
      lines += [
          "", f"Partitions on `{partition['column']}`: "
          f"{partition['partitions_synthetic']} landed for "
          f"{partition['partitions_source']} in the source; the largest "
          f"holds {partition['top_share_synthetic']:.1%} of the rows "
          f"(source {partition['top_share_source']:.1%}); share distance "
          f"{partition['share_tvd']:.3f}."
      ]
    lines += _text_lines(table)
    rules = table["rules"]
    if rules:
      lines += [
          "", "| rule the source obeys | holds in the source | "
          "broken in landed rows |", "|---|---:|---:|"
      ]
      for rule in rules:
        what = " , ".join(f"`{c}`" for c in rule["columns"])
        detail = f" ({rule['detail']})" if rule["detail"] else ""
        lines.append(f"| {rule['kind']}{detail}: {what} | "
                     f"{rule['source_support']:.1%} | "
                     f"{_number(rule['violations'])} |")
    if table["columns"]:
      lines += ["", "| column metric | failing | columns |", "|---|---:|---|"]
      for metric, cell in table["columns"].items():
        shown = ", ".join(f"`{c}`" for c in cell["columns"][:_COLUMNS_SHOWN])
        more = "" if len(cell["columns"]) <= _COLUMNS_SHOWN else ", …"
        lines.append(
            f"| `{metric}` | {cell['fail']} of {cell['of']} | {shown}{more} |")
    lines.append("")
  return "\n".join(lines)


def _flat(board: Mapping[str, Any]) -> dict[str, Any]:
  """One number per line, for `compare`."""
  flat: dict[str, Any] = {}
  for metric, cell in (board.get("dependence") or {}).items():
    flat[f"dependence lost · {metric}"] = cell["lost"]
    # How many pairs the evaluation graded as dependent: two runs whose
    # engines route other columns to the model grade other pair sets, and
    # their counts of lost pairs are then not comparable (ADR 0051).
    if cell.get("source_dependent") is not None:
      flat[f"dependence graded · {metric}"] = cell["source_dependent"]
  for name, table in board["tables"].items():
    for group in ("structure", "privacy"):
      for metric, reading in table[group].items():
        flat[f"{name} · {metric}"] = reading["value"]
    if "partition" in table:
      flat[f"{name} · partition share distance"] = table["partition"][
          "share_tvd"]
      flat[f"{name} · largest partition's share"] = table["partition"][
          "top_share_synthetic"]
    whole = (table.get("whole") or {}).get("partition")
    if whole:
      flat[f"{name} · partition share distance, whole tables"] = whole[
          "share_tvd"]
    # Counted over the whole tables: a pool's size against the rows.
    for cell in table.get("text") or []:
      flat[f"{name} · distinct values landed · {cell['column']}"] = cell[
          "distinct_synthetic"]
      flat[f"{name} · landed rows a value · {cell['column']}"] = cell[
          "rows_per_value"]
    # Each rule on its own line: an engine change is usually about one.
    for rule in table["rules"]:
      detail = f" ({rule['detail']})" if rule["detail"] else ""
      flat[f"{name} · rule broken · {rule['kind']}{detail}: "
           f"{', '.join(rule['columns'])}"] = rule["violations"]
    broken = [r["violations"] for r in table["rules"] if r["violations"]]
    flat[f"{name} · rules broken (of {len(table['rules'])})"] = len(broken)
    flat[f"{name} · worst rule violation"] = max(broken, default=0.0)
    flat[f"{name} · column metrics failing"] = sum(
        cell["fail"] for cell in table["columns"].values())
  return flat


def render_compare(a: Mapping[str, Any], b: Mapping[str, Any]) -> str:
  """Two scoreboards, line by line, with the difference."""
  left, right = _flat(a), _flat(b)
  lines = [
      f"| reading | {a['run']} | {b['run']} | change |", "|---|---:|---:|---:|"
  ]
  for key in [*left, *(k for k in right if k not in left)]:
    x, y = left.get(key), right.get(key)
    change = "—"
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
      change = f"{y - x:+.4f}" if isinstance(y - x, float) else f"{y - x:+d}"
    lines.append(f"| {key} | {_number(x)} | {_number(y)} | {change} |")
  return "\n".join(lines)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def _run_dir(run: str) -> Path:
  path = RUNS / run
  if not (path / "scoreboard.json").is_file():
    raise SystemExit(f"no scoreboard in {_shown(path)}; runs: "
                     f"{', '.join(_runs()) or 'none yet'}")
  return path


def _runs() -> list[str]:
  if not RUNS.is_dir():
    return []
  return sorted(path.name
                for path in RUNS.iterdir()
                if (path / "scoreboard.json").is_file())


def _board(run: str) -> dict[str, Any]:
  return json.loads((_run_dir(run) / "scoreboard.json").read_text("utf-8"))


def _flag(passthrough: Sequence[str], name: str) -> str | None:
  """The value of launcher flag `--name` among the flags after `--`."""
  for index, item in enumerate(passthrough):
    if item == f"--{name}" and index + 1 < len(passthrough):
      return passthrough[index + 1]
    if item.startswith(f"--{name}="):
      return item.split("=", 1)[1]
  return None


def facts_of(header: Mapping[str, Any], args: argparse.Namespace,
             report: Mapping[str, Any], board: Mapping[str, Any],
             rows: Sequence[Mapping[str,
                                    Any]], sweep: str | None) -> dict[str, Any]:
  """What the ledger keeps of a run besides its rows (`history.py`): the
    request, the code and configuration that answered it, what it cost and
    its headline readings."""
  seconds = header["seconds"]
  landed = sum(int(row.get("valid_count") or 0) for row in rows) or sum(
      table["rows_synthetic"] for table in board["tables"].values())
  launch = seconds.get("launch")
  first: Mapping[str, Any] = rows[0] if rows else {}
  evaluation = report.get("evaluation") or {}
  rank = (board.get("dependence") or {}).get("pair.spearman_delta")
  return {
      **{
          key: header[key]
          for key in ("run", "run_id", "engine", "num_rows", "source_dataset",
                      "landing_dataset", "reference_rows", "flags", "seconds",
                      "emulator_peak_mib")
      },
      "process_peak_mib": header.get("process_peak_mib"),
      "table": args.table,
      "label": args.label,
      "config": args.config,
      "relationships": args.relationships,
      "sweep": sweep,
      "seed": _flag(header["flags"], "seed"),
      "evaluation_id": board.get("evaluation_id"),
      "generator_version": first.get("generator_version"),
      "config_digest": first.get("config_digest"),
      "relationship_model": evaluation.get("relationship_model"),
      "rows_landed": landed,
      "rows_per_second": round(landed / launch, 1) if launch else None,
      "headline": {
          "status":
              board.get("status"),
          "overall_score":
              evaluation.get("overall_score"),
          "rank_pairs": [
              rank["lost"], rank["source_dependent"], rank["invented"]
          ] if rank else None,
      },
  }


def keep(run: str,
         run_dir: Path,
         rows: Sequence[Mapping[str, Any]],
         facts: Mapping[str, Any],
         telemetry: Mapping[str, list[dict[str, Any]]] | None = None) -> str:
  """Write the run's ledger entry and publish it to the run history; one
    line saying what happened. A run whose evaluation cannot be traced to
    its generation stays in the ledger, unpublished. ``telemetry`` is the
    launch's rows of the telemetry tables (`telemetry_rows`)."""
  from google.api_core import exceptions  # pylint: disable=import-outside-toplevel
  written = [
      path for path in (run_dir / "evaluation").iterdir() if path.is_dir()
  ]
  entry = history.record(
      run,
      validation_runs=[dict(row) for row in rows],
      evaluation=written[0],
      facts=dict(facts),
      telemetry=telemetry)
  reasons = history.unlinked(entry)
  if reasons:
    return "history: kept in the ledger, not published: " + "; ".join(reasons)
  try:
    served = history.client()
    if history.is_empty(served):
      history.ensure_tables(served)
    history.publish(entry, served)
  except (exceptions.GoogleAPIError, OSError) as error:
    return ("history: kept in the ledger; the run history does not answer "
            f"({type(error).__name__}). `scripts/local/stack.sh up` serves it")
  return "history: published (`scripts/local/stack.sh gui` shows it)"


def kept_pools(step: str) -> int:
  """`save` the pool store before a reset, or `restore` it after one;
    returns how many pools that concerned. Nothing is saved from emulators
    that are not up: there is nothing to read."""
  emulator_shims.install()
  from google.cloud import bigquery, storage  # pylint: disable=import-outside-toplevel
  if step == "save":
    try:
      emulator_shims.require_running()
    except SystemExit:
      return 0
    return pools.save(bigquery.Client())
  return pools.restore(bigquery.Client(), storage.Client())


def run_once(args: argparse.Namespace,
             passthrough: Sequence[str],
             sweep: str | None = None) -> dict[str, Any]:
  """`run` and `eval`: steps 1 to 5 (or 2 to 5), then the ledger. Returns
    the run's scoreboard."""
  stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
  label = f"-{args.label}" if args.label else ""
  run = f"{stamp}-{args.table}-{args.engine}{label}"
  run_dir = RUNS / run
  run_dir.mkdir(parents=True)
  run_id = args.run_id or f"loop-{stamp}"
  seconds: dict[str, float] = {}
  peaks: dict[str, int] = {}
  restored = None
  with MemoryPeak() as memory:
    if args.command != "eval":
      if args.fresh:
        if args.keep_pools:
          kept_pools("save")
        seconds.update(
            fresh_stack(args.source_dataset, args.table, run_dir / "reset.log",
                        args.source_rows, peaks, args.users, memory.restart))
        if args.keep_pools:
          restored = kept_pools("restore")
          print(f"pools: {restored} restored")
      seconds["launch"] = _step("launch", launch_argv(args, run_id,
                                                      passthrough),
                                run_dir / "launch.log", peaks)
    emulator_shims.install()
    emulator_shims.require_running()
    from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
    client = bigquery.Client()
    # Without a launch of its own, `eval` finds one only when told its id.
    rows = (
        launch_rows(client, run_id)
        if args.command != "eval" or args.run_id else [])
    tables = [args.table]
    if args.relationships and args.command != "eval":
      tables = landed_tables(rows, args.landing_dataset) or tables
    started = time.monotonic()
    meta = export(
        client,
        run_dir / "fixture",
        tables=tables,
        source_dataset=args.source_dataset,
        landing_dataset=args.landing_dataset,
        engine=args.engine,
        reference_rows=args.reference_rows,
        relationships=args.relationships,
        launch=rows,
        eval_rows=args.eval_rows,
        eval_roots=args.eval_roots,
        pool_rows=pools.read_stored(client))
    seconds["export"] = time.monotonic() - started
    print(f"export: {seconds['export']:.0f} s")
    report, evaluated = evaluate(run_dir, peaks)
    seconds.update(evaluated)
  # This process holds the exported rows; its own high-water mark.
  peaks["export"] = peak_mib(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
  header = {
      "run": run,
      "run_id": run_id,
      "engine": args.engine,
      "num_rows": args.num_rows,
      "source_dataset": args.source_dataset,
      "landing_dataset": args.landing_dataset,
      "reference_rows": args.reference_rows,
      "flags": list(passthrough),
      # Pools put back after the reset: with any, the launch may have asked
      # the model for nothing, and its seconds are not a cold launch's.
      **({} if restored is None else {
             "pools_restored": restored
         }),
      "seconds": {
          step: round(value, 1) for step, value in seconds.items()
      },
      "emulator_peak_mib": memory.peak,
      # The most memory one process of each step held on this Mac.
      "process_peak_mib": peaks,
  }
  board = scoreboard(run_dir, report, meta, header)
  (run_dir / "scoreboard.json").write_text(
      json.dumps(board, indent=1), encoding="utf-8")
  text = render(board)
  (run_dir / "scoreboard.md").write_text(text + "\n", encoding="utf-8")
  print()
  print(text)
  print(f"written to {_shown(run_dir)}")
  if not args.no_history:
    print(
        keep(run, run_dir, rows,
             facts_of(header, args, report, board, rows, sweep),
             telemetry_rows(client, run_id) if rows else None))
  if note := seed_emulators.tired(client):
    print(note, file=sys.stderr)
  return board


def readings_of(name: str) -> tuple[str, dict[str, dict[str, Any]]]:
  """(what `name` is, its readings): a sweep's statistics, or one run's
    numbers with no spread."""
  sweep = sweeps.load(RUNS, name)
  if sweep is not None:
    return f"sweep {name} ({len(sweep['runs'])} seeds)", sweep["readings"]
  return f"run {name}", sweeps.single(_flat(_board(name)))


def cmd_compare(a: str, b: str, moved_only: bool = False) -> int:
  """Two runs, two sweeps, or one of each, with the seed-to-seed spread in
    hand where a sweep gives one."""
  (label_a, left), (label_b, right) = readings_of(a), readings_of(b)
  print(
      sweeps.render_compare(
          sweeps.compare(left, right), label_a, label_b, moved_only=moved_only))
  return 0


def against(args: argparse.Namespace) -> str | None:
  """What `--against` names: a run, a sweep, or with `baseline` the
    baseline of this table and engine. None when it was not given."""
  name = getattr(args, "against", None)
  if name != "baseline":
    return name
  key = sweeps.baseline_key(args.table, args.engine)
  name = sweeps.baselines(RUNS).get(key, "")
  if not name:
    raise SystemExit(f"no baseline for {key}: `loop.py baseline set "
                     "<SWEEP>` names one")
  return name


def cmd_run(args: argparse.Namespace, passthrough: Sequence[str]) -> int:
  reference = against(args)  # before the launch: a wrong name costs nothing
  board = run_once(args, passthrough)
  if reference:
    print()
    cmd_compare(reference, board["run"], moved_only=True)
  return 0


def sweep_seeds(first: int, count: int) -> list[int]:
  """The seeds of a sweep: `count` of them, one after the other from
    `first`. Neighbouring seeds are independent launches: the pipeline
    derives a batch's seed from the pair (seed, batch id)
    (`sdfb_core.seeding.derive_seeded_batch_seed`), so no two share one."""
  return [first + index for index in range(count)]


def cmd_sweep(args: argparse.Namespace, passthrough: Sequence[str]) -> int:
  """The same launch over several seeds: one run each, then their mean and
    spread per reading."""
  if _flag(passthrough, "seed") is not None:
    raise SystemExit("a sweep sets --seed itself: drop it from the flags "
                     "after `--` (--first_seed chooses where it starts)")
  reference = against(args)
  stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
  label = f"-{args.label}" if args.label else ""
  name = f"{stamp}-{args.table}-{args.engine}{label}"
  seeds = sweep_seeds(args.first_seed, args.seeds)
  boards = []
  for seed in seeds:
    print(f"== sweep {name}: seed {seed} ({len(boards) + 1} of {len(seeds)})")
    boards.append(run_once(args, [*passthrough, f"--seed={seed}"], sweep=name))
  sweep = {
      "sweep": name,
      "table": args.table,
      "engine": args.engine,
      "num_rows": args.num_rows,
      "source_dataset": args.source_dataset,
      "config": args.config,
      "relationships": args.relationships,
      "flags": list(passthrough),
      "seeds": seeds,
      "runs": [board["run"] for board in boards],
      "readings": sweeps.summarise([_flat(board) for board in boards]),
  }
  path = sweeps.save(RUNS, sweep)
  print()
  print(f"sweep {name}: {len(seeds)} seeds")
  width = max(len(reading) for reading in sweep["readings"])
  for reading, cell in sweep["readings"].items():
    spread = "-" if cell["sd"] is None else f"{cell['sd']:.4g}"
    print(f"{reading.ljust(width)}  mean {cell['mean']:<10.4g} sd {spread}")
  print(f"written to {_shown(path)}")
  if reference:
    print()
    cmd_compare(reference, name, moved_only=True)
  return 0


def cmd_baseline(args: argparse.Namespace) -> int:
  if args.action == "set":
    sweep = sweeps.load(RUNS, args.sweep or "")
    if sweep is None:
      raise SystemExit(f"no sweep {args.sweep!r}; sweeps: "
                       f"{', '.join(sweeps.names(RUNS)) or 'none yet'}")
    print(f"baseline of {sweeps.set_baseline(RUNS, sweep)}: {sweep['sweep']}")
    return 0
  current = sweeps.baselines(RUNS)
  print("\n".join(f"{key}: {name}" for key, name in sorted(current.items())) or
        "no baseline yet: `loop.py sweep`, then `loop.py baseline set <SWEEP>`")
  return 0


def cmd_history(args: argparse.Namespace) -> int:
  found = history.matching(history.entries(), args.table, args.engine,
                           args.version)[-args.last:]
  print(history.listing(found) if found else "no runs in the ledger yet")
  return 0


def _launch_arguments(sub: argparse.ArgumentParser) -> None:
  """The arguments `run`, `eval` and `sweep` share."""
  sub.add_argument("--table", required=True)
  sub.add_argument("--source_dataset", default=seed_emulators.SOURCE_DATASET)
  sub.add_argument(
      "--landing_dataset",
      help="default: the landing dataset of --source_dataset")
  sub.add_argument(
      "--engine", default="b1_rag", choices=list(run_local.ENGINES))
  sub.add_argument(
      "--model",
      help="weights directory for the launch, relative to the repository "
      "root (default: run_local.py's). b5_nemo_safe_synthesizer fine-tunes "
      "it, so name one this machine can train")
  sub.add_argument("--num_rows", type=int, default=5_000)
  sub.add_argument(
      "--relationships",
      help="a relationship model: the whole component is generated and "
      "every table it lands is evaluated")
  sub.add_argument("--config", help="generator config file for the launch")
  sub.add_argument(
      "--reference_rows",
      type=int,
      default=DEFAULT_REFERENCE_ROWS,
      help="the launch's --reference_rows_limit, and the evaluator's "
      "reference panel (default: %(default)s)")
  sub.add_argument(
      "--eval_rows",
      type=int,
      default=DEFAULT_EVAL_ROWS,
      help="a table with more rows is evaluated on a uniform sample of this "
      "many per side, and counted whole by SQL (0: always whole; default: "
      "%(default)s). A relational launch is evaluated whole unless "
      "--eval_roots is given")
  sub.add_argument(
      "--eval_roots",
      type=int,
      default=0,
      help="evaluate a relational launch on a closed sample: this many rows "
      "of each root table a side and every row that hangs from them (0: "
      "whole). The tests that need the launch's reference sample are left "
      "out for the child tables, and for a root that kept fewer rows than "
      "twice --reference_rows")
  sub.add_argument(
      "--label", help="a word for the run's folder name, e.g. baseline")
  sub.add_argument("--run_id", help="the launch's run id (default: loop-…)")
  sub.add_argument(
      "--no_history",
      action="store_true",
      help="leave the run out of the ledger and the run history")


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
  """This tool's arguments, and the launcher flags after `--`."""
  passthrough: list[str] = []
  if "--" in argv:
    split = argv.index("--")
    argv, passthrough = argv[:split], argv[split + 1:]
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  for name, text in (("run", "generate, then evaluate"),
                     ("eval", "evaluate what is already landed"),
                     ("sweep", "the same run over several seeds")):
    sub = commands.add_parser(name, help=text)
    _launch_arguments(sub)
    if name == "eval":
      continue
    sub.add_argument(
        "--fresh",
        action="store_true",
        help="reset the emulators and reseed the source first: every "
        "landed table is discarded, and the emulator starts with no "
        "query result held (the run history is kept)")
    sub.add_argument(
        "--source_rows",
        type=int,
        help="with --fresh, seed the skew scenario at this many rows instead "
        "of its own count (up to every trip in the public files), or an "
        "open dataset at this many rows of its root table (0: every row)")
    sub.add_argument(
        "--keep_pools",
        action="store_true",
        help="with --fresh, save the free-text pools before the reset and "
        "put them back after it (`pools.py`): a launch whose source and "
        "settings match finds its pools and does not ask the model again")
    sub.add_argument(
        "--users",
        type=int,
        help="with --fresh on thelook_ecommerce, reload the public tables at "
        "this many users instead of the default subset (0: every row)")
    sub.add_argument(
        "--against",
        help="when it is done, compare it with the sweep or run of that "
        "name; `baseline` is the baseline of its table and engine")
    if name == "sweep":
      sub.add_argument(
          "--seeds",
          type=int,
          default=DEFAULT_SEEDS,
          help="how many (default: %(default)s)")
      sub.add_argument(
          "--first_seed",
          type=int,
          default=1,
          help="the first seed; the rest follow it one by one "
          "(default: %(default)s)")
  show = commands.add_parser("show", help="print a run's scoreboard again")
  show.add_argument("run", nargs="?", help="default: the latest run")
  compare = commands.add_parser(
      "compare",
      help="two runs or sweeps: what moved by more than the seed spread")
  compare.add_argument("run_a")
  compare.add_argument("run_b")
  compare.add_argument(
      "--moved", action="store_true", help="only the readings that moved")
  commands.add_parser("list", help="the runs that have a scoreboard")
  baseline = commands.add_parser(
      "baseline", help="the sweep later runs are measured against")
  baseline.add_argument("action", choices=["set", "show"])
  baseline.add_argument("sweep", nargs="?")
  past = commands.add_parser(
      "history", help="the ledger: what ran, on which code, what it scored")
  past.add_argument("--table")
  past.add_argument("--engine")
  past.add_argument(
      "--version",
      help="only the runs whose generator_version contains this: a branch "
      "name, a commit")
  past.add_argument("--last", type=int, default=30)
  args = parser.parse_args(argv)
  if args.command in ("run", "eval", "sweep") and args.landing_dataset is None:
    args.landing_dataset = seed_emulators.LANDING_FOR.get(
        args.source_dataset, seed_emulators.LANDING_DATASET)
  return args, passthrough


def cmd_list(args: argparse.Namespace) -> int:
  del args
  names = [*_runs(), *(f"{name} (sweep)" for name in sweeps.names(RUNS))]
  print("\n".join(names) or "no runs yet")
  return 0


def cmd_show(args: argparse.Namespace) -> int:
  runs = _runs()
  if not args.run and not runs:
    raise SystemExit("no runs yet")
  print(render(_board(args.run or runs[-1])))
  return 0


def cmd_compare_named(args: argparse.Namespace) -> int:
  a, b = args.run_a, args.run_b
  if sweeps.load(RUNS, a) is not None or sweeps.load(RUNS, b) is not None:
    return cmd_compare(a, b, moved_only=args.moved)
  # Two single runs: the plain table, and what it cannot say.
  print(render_compare(_board(a), _board(b)))
  print()
  print("Neither is a sweep, so no difference above is judged against the "
        "seed-to-seed spread: `loop.py sweep` gives one.")
  return 0


def main(argv: list[str] | None = None) -> int:
  """Run one command of the loop."""
  args, passthrough = parse_args(sys.argv[1:] if argv is None else argv)
  launching = {"run": cmd_run, "eval": cmd_run, "sweep": cmd_sweep}
  if args.command in launching:
    # One measurement at a time: the emulators and the model server are
    # shared by every checkout on this machine.
    with runlock.held(f"loop.py {args.command} --table {args.table} "
                      f"--engine {args.engine} in {REPO}"):
      return launching[args.command](args, passthrough)
  return {
      "baseline": cmd_baseline,
      "history": cmd_history,
      "list": cmd_list,
      "show": cmd_show,
      "compare": cmd_compare_named,
  }[args.command](
      args)


if __name__ == "__main__":
  sys.exit(main())
