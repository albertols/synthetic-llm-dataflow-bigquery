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
"""The local stack's run history (ADR 0047 D13).

A loop run's emulator is disposable: `--fresh` resets it, and with it the
`validation_runs` row the launch wrote. This module keeps what a run
produced, and serves it.

  ledger   `runs/local_history/<RUN>/` on disk, the source of truth:
             run.json                          what BigQuery does not record
             generation/validation_runs.jsonl  the launch's own rows
             generation/adapter_fits.jsonl     its telemetry rows (ADR 0056),
             generation/serving_telemetry.jsonl  when the launch wrote any
             evaluation/<table>/*.jsonl        the evaluator's rows, as written
  history  a second BigQuery emulator that `stack.sh reset` never touches,
           holding `synthetic_data_quality.{validation_runs, adapter_fits,
           serving_telemetry, evaluation_*}` for the GUI (`stack.sh gui`). It
           is a serving copy: `rebuild` recreates it from the ledger, so
           restarting it loses nothing.

    uv run python scripts/local/history.py list
    uv run python scripts/local/history.py check <RUN>
    uv run python scripts/local/history.py publish <RUN>
    uv run python scripts/local/history.py rebuild [--last N]
    uv run python scripts/local/history.py fill      (what `stack.sh up` runs)

**An evaluation is published only with the generation it scored.** `check`
lists what is missing when an entry's evaluation does not name its launch's
runs (no `validation_runs` rows, no `base_run_id`, a table whose `run_id` no
row has), and `publish` refuses such an entry: a history where a score cannot
be traced to the version and configuration that produced it would be worse
than a shorter one.

Rows go in by `insert_rows_json`, not by a load job: this emulator misreads a
nested record loaded from a file (it fills the fields by position, and gets
the positions wrong for ordinary strings), and reads the same record
correctly when it was inserted. That is local tooling for a few thousand
rows; the pipeline's own sinks stay load jobs.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import emulator_shims
import seed_emulators
from google.api_core.client_options import ClientOptions
from google.auth.credentials import AnonymousCredentials
from google.cloud import bigquery
from sdfb_core.telemetry import TABLE_COLUMNS, schema_path

REPO = Path(__file__).resolve().parents[2]
LEDGER = REPO / "runs" / "local_history"
HOST = "http://127.0.0.1:9051"
QUALITY_DATASET = "synthetic_data_quality"
# The evaluator owns these four schemas and the two views over the first;
# they are read as files because its package is not installed here (ADR 0041).
EVALUATION_SCHEMAS = (
    REPO / "packages" / "sdfb-evaluation" / "src" / "sdfb_evaluation" /
    "schemas")
REGISTRY = "evaluation_data_history"
EVALUATION_TABLES = (REGISTRY, "evaluation_metrics", "evaluation_profiles",
                     "evaluation_row_flags")
VALIDATION_RUNS = "validation_runs"
# What a job records about its adapters and its model server (ADR 0056):
# written beside `validation_runs`, and lost with it at a reset.
TELEMETRY_TABLES: tuple[str, ...] = tuple(TABLE_COLUMNS)
FACTS = "run.json"
FINAL = "FINAL"
# A table of the evaluation that the launch did not generate.
EXTERNAL = "external"
# Rows per insert request.
INSERT_ROWS = 500
# How many ledger entries the history serves unless told otherwise, newest
# first. An entry is about 1,500 rows in an emulator that keeps its tables
# in memory, and measured it costs about 12 MiB there (53 entries held
# 613 MiB with the collector pushed as hard as it goes). A hundred fit the
# share of an 8 GiB VM the stack gives the history; the ledger keeps all of
# them, and `rebuild --last N` serves more on a larger VM.
DEFAULT_SERVED = 100


class UnlinkedError(ValueError):
  """An evaluation that cannot be traced to the generation it scored."""


@dataclass(frozen=True)
class Entry:
  """One loop run in the ledger."""
  run: str
  directory: Path

  def facts(self) -> dict[str, Any]:
    path = self.directory / FACTS
    return json.loads(path.read_text(
        encoding="utf-8")) if path.is_file() else {}

  def generation(self) -> list[dict[str, Any]]:
    """The launch's `validation_runs` rows."""
    return _lines(self.directory / "generation" / f"{VALIDATION_RUNS}.jsonl")

  def telemetry(self, table: str) -> list[dict[str, Any]]:
    """The launch's rows of one telemetry table; none for a launch that
        wrote none, or an entry kept before the table existed."""
    return _lines(self.directory / "generation" / f"{table}.jsonl")

  def evaluation(self, table: str) -> list[dict[str, Any]]:
    """One evaluation table's rows, in the order their files were written."""
    rows: list[dict[str, Any]] = []
    for path in sorted((self.directory / "evaluation" / table).glob("*.jsonl")):
      rows.extend(_lines(path))
    return rows

  def final(self) -> dict[str, Any] | None:
    """The evaluation's closing registry row, if it has one."""
    closing = [r for r in self.evaluation(REGISTRY) if r.get("event") == FINAL]
    return closing[-1] if closing else None


def _lines(path: Path) -> list[dict[str, Any]]:
  if not path.is_file():
    return []
  with path.open(encoding="utf-8") as handle:
    return [json.loads(line) for line in handle if line.strip()]


def entries(ledger: Path | None = None) -> list[Entry]:
  """Every ledger entry, oldest first (a run's name starts with its time)."""
  ledger = ledger or LEDGER
  if not ledger.is_dir():
    return []
  return [
      Entry(path.name, path)
      for path in sorted(ledger.iterdir())
      if (path / FACTS).is_file()
  ]


def entry(run: str, ledger: Path | None = None) -> Entry:
  ledger = ledger or LEDGER
  found = Entry(run, ledger / run)
  if not (found.directory / FACTS).is_file():
    raise SystemExit(f"no ledger entry {run} under {ledger}")
  return found


def record(run: str,
           *,
           validation_runs: list[dict[str, Any]],
           evaluation: Path,
           facts: dict[str, Any],
           telemetry: Mapping[str, list[dict[str, Any]]] | None = None,
           ledger: Path | None = None) -> Entry:
  """Write a run's ledger entry: its launch's rows, the evaluator's files
    and the facts only the loop knows. ``telemetry`` holds the launch's rows
    of the telemetry tables, by table; a table with none gets no file.
    Replaces an entry of the same run."""
  directory = (ledger or LEDGER) / run
  if directory.exists():
    shutil.rmtree(directory)
  (directory / "generation").mkdir(parents=True)
  written = {VALIDATION_RUNS: validation_runs}
  for table in TELEMETRY_TABLES:
    if rows := (telemetry or {}).get(table):
      written[table] = rows
  for table, rows in written.items():
    with (directory / "generation" / f"{table}.jsonl").open(
        "w", encoding="utf-8") as handle:
      for row in rows:
        handle.write(json.dumps(row, sort_keys=True, default=str) + "\n")
  for table in EVALUATION_TABLES:
    source = evaluation / table
    if source.is_dir():
      shutil.copytree(source, directory / "evaluation" / table)
  (directory / FACTS).write_text(
      json.dumps(facts, indent=2, sort_keys=True, default=str) + "\n",
      encoding="utf-8")
  return Entry(run, directory)


def unlinked(found: Entry) -> list[str]:
  """Why this entry's evaluation cannot be traced to its generation; empty
    when it can."""
  runs = {str(row.get("run_id")) for row in found.generation()}
  final = found.final()
  if final is None:
    return ["the evaluation has no FINAL registry row"]
  reasons = []
  if not runs:
    reasons.append("the entry holds no validation_runs row of the launch")
  if not final.get("base_run_id"):
    reasons.append("the evaluation names no base_run_id")
  if not final.get("generator_version"):
    reasons.append("the evaluation names no generator_version")
  for table in final.get("tables") or ():
    if table.get("role") == EXTERNAL:
      continue
    name, run_id = table.get("name"), table.get("run_id")
    if run_id not in runs:
      reasons.append(
          f"table {name}: run_id {run_id} is not a run of the launch")
  return reasons


def client(host: str | None = None,
           project: str = emulator_shims.DEFAULT_PROJECT) -> bigquery.Client:
  """A BigQuery client on the history instance, whatever emulator this
    process's environment names for the pipeline."""
  return bigquery.Client(
      project=project,
      credentials=AnonymousCredentials(),
      client_options=ClientOptions(
          api_endpoint=emulator_shims.require_loopback(host or HOST)))


def _evaluation_schema(table: str) -> list[bigquery.SchemaField]:
  path = EVALUATION_SCHEMAS / f"{table}.schema.json"
  return seed_emulators.load_safe_schema(
      json.loads(path.read_text(encoding="utf-8")))


def view_statements(project: str, dataset: str = QUALITY_DATASET) -> list[str]:
  """The evaluator's views over its registry, as it defines them."""
  text = (EVALUATION_SCHEMAS / "views.sql").read_text(encoding="utf-8")
  sql = "\n".join(
      line for line in text.splitlines() if not line.lstrip().startswith("--"))
  return [
      statement.strip().format(project=project, dataset=dataset)
      for statement in sql.split(";")
      if statement.strip()
  ]


def ensure_tables(bq: bigquery.Client) -> None:
  """Every table the GUI reads: the ones a deployment provisions from
    `config/bq_schema/`, the evaluator's four, and its views. The RAG and
    statistics tables stay empty: the GUI queries them, the history is of
    runs and evaluations."""
  for dataset, name, path in seed_emulators.provisioned_tables():
    seed_emulators.seed_provisioned(bq, dataset, name, path)
  for table in EVALUATION_TABLES:
    seed_emulators.ensure_table(
        bq, QUALITY_DATASET, table, _evaluation_schema(table),
        f"Local history copy of {QUALITY_DATASET}.{table}.")
  for statement in view_statements(bq.project):
    bq.query(statement).result()


def _insert(bq: bigquery.Client, table: str, rows: list[dict[str, Any]]) -> int:
  fqn = f"{bq.project}.{QUALITY_DATASET}.{table}"
  for start in range(0, len(rows), INSERT_ROWS):
    errors = bq.insert_rows_json(fqn, rows[start:start + INSERT_ROWS])
    if errors:
      raise SystemExit(f"publishing to {fqn} failed: {errors[:3]}")
  return len(rows)


def _present(bq: bigquery.Client, table: str, column: str,
             values: list[str]) -> set[str]:
  """Which of `values` the history already holds in `table.column`."""
  if not values:
    return set()
  job = bq.query(
      f"SELECT DISTINCT {column} AS v FROM "
      f"`{bq.project}.{QUALITY_DATASET}.{table}` WHERE {column} IN UNNEST(@v)",
      job_config=bigquery.QueryJobConfig(query_parameters=[
          bigquery.ArrayQueryParameter("v", "STRING", values)
      ]))
  return {row["v"] for row in job.result()}


def _ensure_telemetry_tables(bq: bigquery.Client) -> None:
  """The telemetry tables, in a history that was started before they
    existed: `ensure_tables` runs only on an empty one."""
  for table in TELEMETRY_TABLES:
    fields = json.loads((REPO / schema_path(table)).read_text(encoding="utf-8"))
    seed_emulators.ensure_table(
        bq, QUALITY_DATASET, table, seed_emulators.load_safe_schema(fields),
        f"Local history copy of {QUALITY_DATASET}.{table}.")


def _publish_telemetry(found: Entry, bq: bigquery.Client) -> dict[str, int]:
  """Load an entry's telemetry rows; a run's rows go in once."""
  rows_of = {table: found.telemetry(table) for table in TELEMETRY_TABLES}
  if any(rows_of.values()):
    _ensure_telemetry_tables(bq)
  loaded = {}
  for table, rows in rows_of.items():
    held = _present(bq, table, "run_id",
                    sorted({str(row["run_id"]) for row in rows}))
    loaded[table] = _insert(
        bq, table, [row for row in rows if str(row["run_id"]) not in held])
  return loaded


def publish(found: Entry, bq: bigquery.Client) -> dict[str, int]:
  """Load one entry into the history. Rows per table; nothing twice.

    Raises:
      UnlinkedError: the evaluation does not name its launch's runs.
    """
  reasons = unlinked(found)
  if reasons:
    raise UnlinkedError(f"{found.run} is not published: " + "; ".join(reasons))
  final = found.final()
  assert final is not None
  loaded = dict.fromkeys(
      (VALIDATION_RUNS, *TELEMETRY_TABLES, *EVALUATION_TABLES), 0)
  generation = found.generation()
  held = _present(bq, VALIDATION_RUNS, "run_id",
                  [str(row["run_id"]) for row in generation])
  loaded[VALIDATION_RUNS] = _insert(
      bq, VALIDATION_RUNS,
      [row for row in generation if str(row["run_id"]) not in held])
  loaded.update(_publish_telemetry(found, bq))
  evaluation_id = str(final["evaluation_id"])
  if _present(bq, REGISTRY, "evaluation_id", [evaluation_id]):
    return loaded
  # The registry last: a reader that sees an evaluation finds its metrics.
  for table in (*EVALUATION_TABLES[1:], REGISTRY):
    loaded[table] = _insert(bq, table, found.evaluation(table))
  return loaded


def rebuild(bq: bigquery.Client,
            ledger: Path | None = None,
            last: int | None = None) -> tuple[int, list[str]]:
  """Recreate the history from the ledger: (entries published, the ones
    left out with why). `last` keeps the newest N entries."""
  for name in (VALIDATION_RUNS, *TELEMETRY_TABLES, *EVALUATION_TABLES):
    bq.delete_table(f"{bq.project}.{QUALITY_DATASET}.{name}", not_found_ok=True)
  ensure_tables(bq)
  kept = entries(ledger)
  if last is not None:
    kept = kept[-last:] if last > 0 else []
  skipped = []
  published = 0
  for found in kept:
    try:
      publish(found, bq)
    except UnlinkedError as error:
      skipped.append(str(error))
    else:
      published += 1
  return published, skipped


def is_empty(bq: bigquery.Client) -> bool:
  """Whether the history instance has no registry yet (it was just
    started)."""
  datasets = {d.dataset_id for d in bq.list_datasets()}
  if QUALITY_DATASET not in datasets:
    return True
  return REGISTRY not in {t.table_id for t in bq.list_tables(QUALITY_DATASET)}


def _short(version: str | None) -> str:
  """`0.8.0-<branch>-<sha>[-dirty]` without its base version."""
  if not version:
    return "-"
  return version.split("-", 1)[1] if "-" in version else version


def matching(found: list[Entry],
             table: str | None = None,
             engine: str | None = None,
             version: str | None = None) -> list[Entry]:
  """The entries of one table, one engine, or whose `generator_version`
    contains `version` (a branch name, a commit); None leaves a filter
    out."""

  def kept(item: Entry) -> bool:
    facts = item.facts()
    return ((table is None or facts.get("table") == table) and
            (engine is None or facts.get("engine") == engine) and
            (version is None or
             version in str(facts.get("generator_version") or "")))

  return [item for item in found if kept(item)]


def listing(found: list[Entry]) -> str:
  """One line per entry: what ran, on which code and configuration, and
    what it scored and cost."""
  header = ("run", "engine", "version", "config", "seed", "rows", "status",
            "score", "pairs lost", "rows/s", "launch s", "mem MiB")
  lines = [header]
  for item in found:
    facts = item.facts()
    headline = facts.get("headline") or {}
    lost = headline.get("rank_pairs")
    seconds = (facts.get("seconds") or {}).get("launch")

    def cell(value: Any, digits: int = 0) -> str:
      if value is None:
        return "-"
      return f"{value:.{digits}f}" if isinstance(value, float) else str(value)

    lines.append((
        item.run,
        cell(facts.get("engine")),
        _short(facts.get("generator_version")),
        cell(facts.get("config_digest")),
        cell(facts.get("seed")),
        cell(facts.get("rows_landed")),
        cell(headline.get("status")),
        cell(headline.get("overall_score"), 3),
        f"{lost[0]} of {lost[1]}" if lost else "-",
        cell(facts.get("rows_per_second"), 0),
        cell(seconds, 0),
        cell(facts.get("emulator_peak_mib")),
    ))
  widths = [max(len(line[i]) for line in lines) for i in range(len(header))]
  return "\n".join("  ".join(
      text.ljust(width)
      for text, width in zip(line, widths, strict=True)).rstrip()
                   for line in lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  parser = argparse.ArgumentParser(
      description="The local stack's run history: ledger and serving copy.")
  parser.add_argument(
      "--ledger", type=Path, default=None, help=f"default: {LEDGER}")
  parser.add_argument(
      "--host", default=None, help=f"the history emulator (default: {HOST})")
  sub = parser.add_subparsers(dest="command", required=True)
  shown = sub.add_parser("list", help="the ledger's entries")
  shown.add_argument("--last", type=int, default=30)
  for name, text in (("check", "why an entry would not be published"),
                     ("publish", "load one entry into the history")):
    one = sub.add_parser(name, help=text)
    one.add_argument("run")
  for name, text in (("rebuild", "recreate the history from the ledger"), (
      "fill", "the same, only when the history is empty (just started)")):
    again = sub.add_parser(name, help=text)
    again.add_argument(
        "--last",
        type=int,
        default=DEFAULT_SERVED,
        help="the newest N entries (default: %(default)s)")
  return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
  args = parse_args(argv)
  if args.command == "list":
    found = entries(args.ledger)[-args.last:]
    print(
        listing(found) if found else f"no entries under {args.ledger or LEDGER}"
    )
    return 0
  if args.command == "check":
    reasons = unlinked(entry(args.run, args.ledger))
    print("\n".join(reasons) if reasons else f"{args.run}: linked")
    return 1 if reasons else 0
  # The retry cap and anonymous credentials of the shims; the client itself
  # is aimed at the history instance.
  emulator_shims.install()
  bq = client(args.host)
  if args.command == "publish":
    ensure_tables(bq)
    try:
      loaded = publish(entry(args.run, args.ledger), bq)
    except UnlinkedError as error:
      print(error, file=sys.stderr)
      return 1
    print(f"published {args.run}: " +
          ", ".join(f"{table} {count}" for table, count in loaded.items()))
    return 0
  if args.command == "fill" and not is_empty(bq):
    return 0
  published, skipped = rebuild(bq, args.ledger, args.last)
  print(f"run history: {published} entries served from "
        f"{args.ledger or LEDGER}")
  for reason in skipped:
    print(f"left out: {reason}")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
