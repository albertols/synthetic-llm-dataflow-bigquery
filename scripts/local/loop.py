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
    uv run python scripts/local/loop.py compare <RUN_A> <RUN_B>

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

The BigQuery emulator keeps the result of every query it ever ran, and a
whole table read back is its largest. So the source side of an export is
read once per source table and kept in `runs/local_loop/_sources/`, keyed
by the table's row count and a checksum of its rows; and `--fresh` resets
the stack (`stack.sh reset`) and reseeds the source before the run, which
is the way to a long series of runs without the emulator running out of
memory.

The scoreboard reads the evaluator's metrics as they are and adds two things
the catalogue does not hold: how rows spread over the day partitions, and
the within-row rules of `row_checks.py`. It grades nothing: a pass or a
fail is the evaluator's.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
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
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import emulator_shims
import row_checks
import seed_emulators

REPO = Path(__file__).resolve().parents[2]
RUNS = REPO / "runs" / "local_loop"
SOURCES = RUNS / "_sources"
STACK = REPO / "scripts" / "local" / "stack.sh"
EVALUATOR = REPO / "packages" / "sdfb-evaluation"
DIGEST = REPO / "scripts" / "e2e" / "evaluation_digest.py"
DIGEST_DIR = "digest"
DEFAULT_REFERENCE_ROWS = 10_000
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
  """Every source row, in the order a launch ranks them for its sample."""
  from sdfb_beam.io.bq_sources import load_reference_rows  # pylint: disable=import-outside-toplevel
  return load_reference_rows(table=fqn, limit=rows, client=client)


def export_source(client: Any, fqn: str, names: Sequence[str],
                  path: Path) -> int:
  """Write `fqn`'s rows to `path` in reference order; returns how many.

    Read from the emulator once per table content (module docstring), then
    linked from `SOURCES`.
    """
  rows, checksum = content_key(client, fqn)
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
  return rows


def read_landed(client: Any, fqn: str) -> list[dict[str, Any]]:
  """Every landed row. A query, not `list_rows`: the emulator's row listing
    answers with the rows of another dataset's table of the same name."""
  return [dict(row.items()) for row in client.query(f"SELECT * FROM `{fqn}`")]


def _write_rows(path: Path, names: Sequence[str],
                rows: Sequence[Mapping[str, Any]]) -> None:
  path.write_text(
      json.dumps([{
          name: json_cell(row.get(name)) for name in names
      } for row in rows],
                 separators=(",", ":")),
      encoding="utf-8")


def landed_tables(client: Any, landing_dataset: str, run_id: str) -> list[str]:
  """The tables run `run_id` landed in `landing_dataset`, oldest first.

    A relational launch records one `validation_runs` row per table, under
    run ids that extend the launch's.
    """
  project = emulator_shims.DEFAULT_PROJECT
  rows = client.query(
      "SELECT landing_table, MIN(created_at) AS first_at FROM "
      f"`{project}.{seed_emulators.QUALITY_DATASET}.validation_runs` "
      f"WHERE STARTS_WITH(run_id, '{run_id}') GROUP BY landing_table "
      "ORDER BY first_at")
  prefix = f"{project}.{landing_dataset}."
  return [
      str(row["landing_table"])[len(prefix):]
      for row in rows
      if str(row["landing_table"]).startswith(prefix)
  ]


def _model_tables(path: str | None) -> dict[str, Any]:
  if not path:
    return {}
  from sdfb_core.contracts.relationships import parse_relationship_model  # pylint: disable=import-outside-toplevel
  text = (REPO / path).read_text(encoding="utf-8")
  return dict(parse_relationship_model(text, source=path).tables)


def export(client: Any, out: Path, *, tables: Sequence[str],
           source_dataset: str, landing_dataset: str, engine: str,
           reference_rows: int, relationships: str | None) -> dict[str, Any]:
  """Write the evaluator fixture for `tables` under `out`.

    Returns what the scoreboard needs besides the evaluation: per table, its
    schema, its partition column and where its rows are.
    """
  out.mkdir(parents=True, exist_ok=True)
  project = emulator_shims.DEFAULT_PROJECT
  model = _model_tables(relationships)
  specs, meta = [], {}
  for name in tables:
    source_fqn = f"{project}.{source_dataset}.{name}"
    landing_fqn = f"{project}.{landing_dataset}.{name}"
    source_table = client.get_table(source_fqn)
    fields = _fields(source_table)
    names = [field["name"] for field in fields]
    source_rows = export_source(client, source_fqn, names,
                                out / f"{name}.source.json")
    landed = read_landed(client, landing_fqn)
    _write_rows(out / f"{name}.synthetic.json", names, landed)
    relations = model.get(name)
    specs.append({
        "name": name,
        "schema": fields,
        "pk": list(relations.pk) if relations else [],
        "identity": list(relations.identity) if relations else [],
        "edges": [{
            "cols": list(edge.cols),
            "ref": edge.ref,
            "ref_cols": list(edge.ref_cols),
            "enforced": edge.enforced
        }
                  for edge in (relations.fk if relations else ())
                  if edge.ref in tables],
        "panel_rows": min(reference_rows, source_rows),
        "landing_table": landing_fqn,
        "source_table": source_fqn,
    })
    meta[name] = {
        "fields": fields,
        "partition_column": _partition_column(source_table),
        "rows_source": source_rows,
        "rows_synthetic": len(landed),
    }
    print(f"exported {name}: {source_rows:,} source rows, "
          f"{len(landed):,} landed rows")
  # Parents first, as the evaluator's manifest asks.
  order = {name: index for index, name in enumerate(tables)}
  specs.sort(key=lambda spec: (len(spec["edges"]), order[spec["name"]]))
  manifest = {"project": project, "params": {"engine": engine}, "tables": specs}
  (out / "fixture.json").write_text(
      json.dumps(manifest, indent=1), encoding="utf-8")
  return meta


def typed_rows(path: Path, fields: Sequence[Mapping[str, str]]) -> list[dict]:
  """A fixture rows file with temporal cells back as Python values (what
    `row_checks` compares)."""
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
def _step(name: str, argv: Sequence[str], log: Path) -> None:
  """Run one step with its output in `log`; stop the loop if it fails."""
  started = time.monotonic()
  with log.open("w", encoding="utf-8") as handle:
    done = subprocess.run(
        argv, cwd=REPO, stdout=handle, stderr=subprocess.STDOUT, check=False)
  seconds = time.monotonic() - started
  if done.returncode:
    tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
    print("\n".join(tail), file=sys.stderr)
    raise StepFailedError(f"{name} failed (exit {done.returncode}): "
                          f"{_shown(log)}")
  print(f"{name}: {seconds:.0f} s")


def fresh_stack(source_dataset: str, table: str, log: Path) -> None:
  """Reset the emulators and seed them again, with `table` when it is a
    skew scenario (the fixtures and the public tables come back on their
    own)."""
  _step("reset", [str(STACK), "reset"], log)
  if source_dataset == seed_emulators.skew_scenarios.SOURCE_DATASET:
    _step("seed", [
        sys.executable,
        str(REPO / "scripts" / "local" / "seed_emulators.py"), "--scenario",
        table
    ], log.with_name("seed.log"))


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
  return [
      *argv, "--", f"--reference_rows_limit={args.reference_rows}", *passthrough
  ]


def evaluate(run_dir: Path) -> dict[str, Any]:
  """Steps 3 and 4: the evaluator on the fixture, its report, the digest."""
  evaluation = run_dir / "evaluation"
  tool = ["uv", "run", "--project", str(EVALUATOR), "sdfb-eval"]
  _step("evaluate", [
      *tool, "run", "--fixture_dir",
      str(run_dir / "fixture"), "--sink", "local_json", "--output_local",
      str(evaluation)
  ], run_dir / "evaluate.log")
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
  _step("digest", [
      sys.executable,
      str(DIGEST), "digest", "--report-json",
      str(report), "--out-root",
      str(run_dir), "--report-id", DIGEST_DIR
  ], run_dir / "digest.log")
  return json.loads(report.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# the scoreboard
# --------------------------------------------------------------------------
def _reading(row: Mapping[str, Any]) -> dict[str, Any]:
  return {
      "value": row.get("value"),
      "status": row.get("status"),
      "baseline": row.get("baseline_value"),
  }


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
  fields = meta["fields"]
  source = typed_rows(fixture / f"{name}.source.json", fields)
  landed = typed_rows(fixture / f"{name}.synthetic.json", fields)
  board: dict[str, Any] = {
      "rows_source": meta["rows_source"],
      "rows_synthetic": meta["rows_synthetic"],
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
      "rules": row_checks.check(source, landed, fields),
  }
  if meta.get("partition_column"):
    board["partition"] = row_checks.partition_skew(source, landed,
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


def render(board: Mapping[str, Any]) -> str:
  """The scoreboard as markdown."""
  lines = [
      f"# {board['run']}", "",
      f"engine `{board['engine']}` · {board['num_rows']:,} rows asked · "
      f"evaluation `{board['evaluation_id']}` ({board['status']})", ""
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
        f"{table['rows_synthetic']:,} landed.", "",
        "| reading | value | baseline | status |", "|---|---:|---:|---|"
    ]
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
  for name, table in board["tables"].items():
    for group in ("structure", "privacy"):
      for metric, reading in table[group].items():
        flat[f"{name} · {metric}"] = reading["value"]
    if "partition" in table:
      flat[f"{name} · partition share distance"] = table["partition"][
          "share_tvd"]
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


def cmd_run(args: argparse.Namespace, passthrough: Sequence[str]) -> int:
  """`run` and `eval`: steps 1 to 5 (or 2 to 5)."""
  stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
  label = f"-{args.label}" if args.label else ""
  run = f"{stamp}-{args.table}-{args.engine}{label}"
  run_dir = RUNS / run
  run_dir.mkdir(parents=True)
  run_id = args.run_id or f"loop-{stamp}"
  if args.command == "run":
    if args.fresh:
      fresh_stack(args.source_dataset, args.table, run_dir / "reset.log")
    _step("launch", launch_argv(args, run_id, passthrough),
          run_dir / "launch.log")
  emulator_shims.install()
  emulator_shims.require_running()
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
  client = bigquery.Client()
  tables = [args.table]
  if args.relationships and args.command == "run":
    tables = landed_tables(client, args.landing_dataset, run_id) or tables
  started = time.monotonic()
  meta = export(
      client,
      run_dir / "fixture",
      tables=tables,
      source_dataset=args.source_dataset,
      landing_dataset=args.landing_dataset,
      engine=args.engine,
      reference_rows=args.reference_rows,
      relationships=args.relationships)
  print(f"export: {time.monotonic() - started:.0f} s")
  report = evaluate(run_dir)
  header = {
      "run": run,
      "run_id": run_id,
      "engine": args.engine,
      "num_rows": args.num_rows,
      "source_dataset": args.source_dataset,
      "landing_dataset": args.landing_dataset,
      "reference_rows": args.reference_rows,
      "flags": list(passthrough),
  }
  board = scoreboard(run_dir, report, meta, header)
  (run_dir / "scoreboard.json").write_text(
      json.dumps(board, indent=1), encoding="utf-8")
  text = render(board)
  (run_dir / "scoreboard.md").write_text(text + "\n", encoding="utf-8")
  print()
  print(text)
  print(f"written to {_shown(run_dir)}")
  if note := seed_emulators.tired(client):
    print(note, file=sys.stderr)
  return 0


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
  """This tool's arguments, and the launcher flags after `--`."""
  passthrough: list[str] = []
  if "--" in argv:
    split = argv.index("--")
    argv, passthrough = argv[:split], argv[split + 1:]
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  for name, text in (("run", "generate, then evaluate"),
                     ("eval", "evaluate what is already landed")):
    sub = commands.add_parser(name, help=text)
    sub.add_argument("--table", required=True)
    sub.add_argument("--source_dataset", default=seed_emulators.SOURCE_DATASET)
    sub.add_argument(
        "--landing_dataset",
        help="default: the landing dataset of --source_dataset")
    sub.add_argument(
        "--engine", default="b1_rag", choices=["b1_rag", "b2_library"])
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
        "--label", help="a word for the run's folder name, e.g. baseline")
    sub.add_argument("--run_id", help="the launch's run id (default: loop-…)")
    if name == "run":
      sub.add_argument(
          "--fresh",
          action="store_true",
          help="reset the emulators and reseed the source first: every "
          "landed table is discarded, and the emulator starts with no "
          "query result held")
  show = commands.add_parser("show", help="print a run's scoreboard again")
  show.add_argument("run", nargs="?", help="default: the latest run")
  compare = commands.add_parser("compare", help="two scoreboards, with deltas")
  compare.add_argument("run_a")
  compare.add_argument("run_b")
  commands.add_parser("list", help="the runs that have a scoreboard")
  args = parser.parse_args(argv)
  if args.command in ("run", "eval") and args.landing_dataset is None:
    args.landing_dataset = seed_emulators.LANDING_FOR.get(
        args.source_dataset, seed_emulators.LANDING_DATASET)
  return args, passthrough


def main(argv: list[str] | None = None) -> int:
  """Run one command of the loop."""
  args, passthrough = parse_args(sys.argv[1:] if argv is None else argv)
  if args.command in ("run", "eval"):
    return cmd_run(args, passthrough)
  if args.command == "list":
    print("\n".join(_runs()) or "no runs yet")
    return 0
  if args.command == "show":
    runs = _runs()
    if not args.run and not runs:
      raise SystemExit("no runs yet")
    print(render(_board(args.run or runs[-1])))
    return 0
  print(render_compare(_board(args.run_a), _board(args.run_b)))
  return 0


if __name__ == "__main__":
  sys.exit(main())
