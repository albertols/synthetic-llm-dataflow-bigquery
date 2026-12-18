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
"""How large should a pool request be? One cold pool build per setting.

    uv run python scripts/local/pool_ladder.py --table catalog --lists 4,12,18
    uv run python scripts/local/pool_ladder.py --table people --lists 4,18 \\
        --model models/gemma-4-e4b-it/v1

A free-text pool is filled by a ladder of round trips to the model. Each
round asks for `free_text.pool_parallel_choices` completions ("lists") of
`free_text.pool_values_per_call` values, and the ladder goes round until the
pool holds its target. Few lists a round is many rounds; many lists a round
is more sequences in flight on the GPU at once. This script measures that
trade on one table: for each `--lists` value it empties the pool store,
launches the table once (`run_local.py`, the unchanged launcher) and reads

  from the launch log    `freetext_pool_built` per column: rounds, values
                         asked for, values kept, the yield, seconds
  from the model server  `/metrics`, sampled once a second while the launch
                         runs: peak KV-cache usage, peak requests waiting,
                         preemptions, tokens generated. The names are
                         vLLM's own, so the same reading holds against a
                         CUDA server
  from the pool store    the values themselves: how varied they are
                         (`distinct_n`) and how close to one another
                         (`mean_similarity`)

What a laptop can say: rounds, yield and variety, which belong to the model
and the prompt. What it cannot: seconds and KV-cache pressure on an L4.
Those columns are printed for a run of this script next to such a server,
not as its numbers.

`--fresh` resets the emulators and seeds the table first. The BigQuery
emulator keeps every query result it ever computed: after a few dozen
launches it stops answering, and a measurement should not start in one that
is about to.

`--seeds` asks an earlier question and launches nothing: which examples
would seed each column's prompt? Retrieval's one job in `b1_rag` is to pick
them (`rag.rag_top_k`, 8) among the column's values, by embedder and by
`--pool_seed_strategy`. For each text column of the table it prints, per
strategy, how many seeds the hashing embedder and the one at
`--embedder_uri` have in common, how many groups of `--group_by` each set
spans, and how close the seeds of each set are to one another:

    uv run python scripts/local/pool_ladder.py --table catalog --seeds \
        --embedder_uri models/bge-small-en-v1.5/v1 --group_by category

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import emulator_shims
import numpy as np
import public_data
import run_local
import seed_emulators
import text_scenarios
import yaml
from google.cloud import bigquery
from sdfb_beam.handlers.serving_meter import read_scrape
from sdfb_core.observability import parse_milestone
from sdfb_core.rag.embedding import BgeEmbedder, Embedder, HashingEmbedder
from sdfb_core.rag.retrieval import select_seed_examples

REPO = Path(__file__).resolve().parents[2]
RUNS = REPO / "runs" / "local_pool_ladder"
STACK = REPO / "scripts" / "local" / "stack.sh"
DEFAULT_CONFIG = "config/generator.local.example.yaml"
DEFAULT_MODEL = "models/qwen-2.5-7b-instruct/v1"
METRICS_URL = "http://127.0.0.1:8000/metrics"
POOLS_TABLE = "synthetic_rag.freetext_pools"
MARKER = "SDFB_MILESTONE"
# The gauges whose peak is kept, and the counters whose growth is, by the
# names the job's own telemetry reads them under (`serving_meter`, ADR
# 0056): a release that names a counter without `_total` reads the same.
_GAUGES = {
    "kv_cache": "kv_peak",
    "waiting": "waiting_peak",
    "running": "running_peak",
}
_COUNTERS = {
    "preemptions": "preemptions",
    "generation_tokens": "generation_tokens",
    "prompt_tokens": "prompt_tokens",
}
# Pairs compared for `mean_similarity`: every pair of a pool of 512 is
# 130,816 dot products, more than the reading needs.
_MAX_PAIRS = 20_000
# `--seeds`: the strategies of `--pool_seed_strategy`, the seeds a prompt
# takes (`rag.rag_top_k`), and the rows whose values are embedded
# (`rag.rag_row_docs_limit`).
SEED_STRATEGIES = ("centroid", "kcenter", "kcenter_rotate")
SEEDS = 8
SEED_ROWS = 1_024


def milestones(log: str, name: str) -> list[dict[str, str]]:
  """The fields of every `name` milestone in a launch log."""
  found = (parse_milestone(line) for line in log.splitlines() if MARKER in line)
  return [fields for fields in found if fields and fields["name"] == name]


def pool_builds(log: str) -> dict[str, dict[str, float]]:
  """Per column, the numbers of its `freetext_pool_built` milestone, with
    the values a shape top-up added when the model fell short."""
  built: dict[str, dict[str, float]] = {}
  for fields in milestones(log, "freetext_pool_built"):
    built[fields["column"]] = {
        key: float(value)
        for key, value in fields.items()
        if key not in ("name", "column", "pattern_guided")
    }
  for fields in milestones(log, "freetext_pool_shape_topup"):
    if fields["column"] in built:
      built[fields["column"]]["shape_topup"] = float(fields["added"])
  return built


def parse_metrics(text: str) -> dict[str, float]:
  """A Prometheus exposition's samples, summed over their labels, for the
    metrics this script reads. The reading is the one a job's telemetry
    takes; a metric the server does not expose is left out."""
  scrape = read_scrape(text, at=0.0)
  seen = {
      **{
          _GAUGES[key]: value for key, value in scrape.gauges.items()
      },
      **{
          _COUNTERS[key]: value for key, value in scrape.counters.items()
      },
  }
  return {key: value for key, value in seen.items() if value is not None}


class MetricsWatch:
  """The model server's metrics while a block runs: the peak of each gauge
    and the growth of each counter. `readings` is empty when the server
    never answered."""

  def __init__(self, url: str = METRICS_URL, period_s: float = 1.0) -> None:
    self._url = url
    self._period = period_s
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._watch, daemon=True)
    self._first: dict[str, float] = {}
    self._last: dict[str, float] = {}
    self._peaks: dict[str, float] = {}

  def _sample(self) -> None:
    try:
      with urlopen(self._url, timeout=2) as response:
        seen = parse_metrics(response.read().decode("utf-8", "replace"))
    except (URLError, OSError, TimeoutError):
      return
    self.note(seen)

  def note(self, seen: Mapping[str, float]) -> None:
    """Fold one sample in."""
    if not self._first:
      self._first = dict(seen)
    self._last = dict(seen)
    for key in _GAUGES.values():
      if key in seen:
        self._peaks[key] = max(self._peaks.get(key, 0.0), seen[key])

  def _watch(self) -> None:
    while not self._stop.is_set():
      self._sample()
      self._stop.wait(self._period)

  def __enter__(self) -> MetricsWatch:
    self._sample()
    self._thread.start()
    return self

  def __exit__(self, *_: object) -> None:
    self._stop.set()
    self._thread.join(timeout=5)
    self._sample()

  @property
  def readings(self) -> dict[str, float]:
    """Peaks of the gauges, growth of the counters."""
    out = dict(self._peaks)
    for key in _COUNTERS.values():
      if key in self._last:
        out[key] = self._last[key] - self._first.get(key, 0.0)
    return out


def distinct_n(values: Sequence[str], n: int = 2) -> float:
  """Distinct word n-grams over all word n-grams of `values`: 1 when no
    n-gram repeats, toward 0 when the values share their wording."""
  grams = [
      tuple(words[i:i + n])
      for words in (value.lower().split()
                    for value in values)
      for i in range(len(words) - n + 1)
  ]
  return len(set(grams)) / len(grams) if grams else 0.0


def mean_similarity(values: Sequence[str],
                    seed: int = 0,
                    embedder: Embedder | None = None) -> float:
  """Mean cosine between pairs of `values`, on `embedder`'s vectors (the
    hashing embedder's character n-grams unless one is given): toward 1
    when the values are near copies of one another."""
  if len(values) < 2:  # noqa: PLR2004 - a pair is two
    return 0.0
  vectors = np.asarray(
      (embedder or HashingEmbedder()).embed(list(values)), dtype=float)
  norms = np.linalg.norm(vectors, axis=1, keepdims=True)
  vectors = vectors / np.where(norms == 0, 1.0, norms)
  pairs = list(itertools.combinations(range(len(values)), 2))
  if len(pairs) > _MAX_PAIRS:
    picked = np.random.default_rng(seed).choice(
        len(pairs), size=_MAX_PAIRS, replace=False)
    pairs = [pairs[i] for i in picked]
  left, right = (np.asarray(side) for side in zip(*pairs, strict=True))
  return float(np.mean(np.sum(vectors[left] * vectors[right], axis=1)))


def column_values(rows: Sequence[Mapping[str, Any]],
                  column: str,
                  limit: int = SEED_ROWS) -> list[str]:
  """The distinct values of `column` in the first `limit` rows, in order:
    what `B1RagEngine._column_seed_examples` embeds to pick a column's
    seeds when no chunk is stored."""
  seen: dict[Any, None] = {}
  for row in rows[:limit]:
    value = row.get(column)
    if value not in (None, ""):
      seen.setdefault(value)
  return [str(value) for value in seen]


def shuffled(rows: Sequence[Mapping[str, Any]],
             key: str = "id") -> list[Mapping[str, Any]]:
  """`rows` in an order that does not follow `key`, the same every time: a
    launch's reference sample is ordered by a fingerprint of the row, while
    a public table read in key order is one category after another."""
  return sorted(
      rows,
      key=lambda row: hashlib.blake2b(
          str(row[key]).encode("utf-8"), digest_size=8).digest())


def seed_picks(values: Sequence[str],
               embedders: Mapping[str, Embedder],
               k: int = SEEDS) -> dict[str, dict[str, list[str]]]:
  """embedder name -> strategy -> the `k` values a pool prompt would be
    seeded with on its first attempt (`retrieval.select_seed_examples`).

    Every embedder embeds before any index is built, as the engine does: on
    macOS, torch loading after faiss has started its threads takes the
    process down."""
  vectors = {
      name: embedder.embed(list(values)) for name, embedder in embedders.items()
  }
  return {
      name: {
          strategy:
              select_seed_examples(vectors[name], values, k, strategy=strategy)
          for strategy in SEED_STRATEGIES
      } for name in embedders
  }


def seed_readings(
    picks: Mapping[str, Mapping[str, Sequence[str]]],
    judge: Embedder,
    groups: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
  """One line per strategy: the seeds the embedders have in common, and
    per embedder how close its seeds are in `judge`'s space (`closeness`,
    a mean cosine: lower is a wider spread) and how many of `groups` (value
    -> group) they span."""
  lines = []
  for strategy in SEED_STRATEGIES:
    sets = {name: list(by[strategy]) for name, by in picks.items()}
    line: dict[str, Any] = {
        "strategy": strategy,
        "common": len(set.intersection(*(set(s) for s in sets.values())))
    }
    for name, chosen in sets.items():
      line[f"{name}_closeness"] = round(
          mean_similarity(chosen, embedder=judge), 3)
      if groups is not None:
        line[f"{name}_groups"] = len({groups[seed] for seed in chosen})
      line[f"{name}_seeds"] = chosen
    lines.append(line)
  return lines


def seed_table(column: str, lines: Sequence[Mapping[str, Any]]) -> str:
  """`seed_readings` as text: a line per strategy, a block per embedder."""
  names = [key[:-6] for key in lines[0] if key.endswith("_seeds")]
  out = [f"{column}: of {SEEDS} seeds"]
  for line in lines:
    strategy, common = line["strategy"], line["common"]
    parts = [f"{strategy:<15}", f"common {common}"]
    for name in names:
      closeness = line[f"{name}_closeness"]
      parts.append(f"{name}: closeness {closeness:.3f}")
      spanned = line.get(f"{name}_groups")
      if spanned is not None:
        parts.append(f"groups {spanned}")
    out.append("  " + "  ".join(parts))
  return "\n".join(out)


def compare_seeds(args: argparse.Namespace) -> int:
  """`--seeds`: the seeds of every text column of the table, per embedder
    and strategy. No launch, no emulator, no model server."""
  run_local.allow_two_openmp_runtimes()
  source = text_scenarios.build(args.table, public_data.read())
  rows = shuffled(source.to_pylist())[:SEED_ROWS]
  real = BgeEmbedder(args.embedder_uri)
  # The fallback embedder of the engine, at the size it builds it with
  # (`engine.py::setup`).
  embedders = {"hashing": HashingEmbedder(dim=384), "bge": real}
  stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
  out = RUNS / f"{stamp}-{args.table}-seeds"
  out.mkdir(parents=True, exist_ok=True)
  results = {}
  for column, constraint in text_scenarios.constrained(args.table).items():
    if constraint.get("route") != "llm":
      continue
    values = column_values(rows, column)
    groups = None
    if args.group_by:
      groups = {
          str(row[column]): row[args.group_by]
          for row in rows
          if row.get(column) not in (None, "")
      }
    lines = seed_readings(seed_picks(values, embedders), real, groups)
    results[column] = {"values": len(values), "strategies": lines}
    if groups is not None:
      spanned = len(set(groups.values()))
      results[column]["groups"] = spanned
      print(f"{len(values)} values in {spanned} groups")
    print(seed_table(column, lines), flush=True)
  (out / "seeds.json").write_text(json.dumps(results, indent=1), "utf-8")
  print(f"written to {out.relative_to(REPO)}")
  return 0


def with_lists(config: Mapping[str, Any],
               lists: int,
               overrides: Sequence[str] = ()) -> dict[str, Any]:
  """`config` with rounds of exactly `lists` lists, and each
    `section.key=value` of `overrides` (YAML values).

    `free_text.pool_parallel_choices` is set to `lists` and
    `free_text.pool_max_sequences` to none: sized rounds are the default
    (ADR 0050, revised), and a cell that asks for `lists` must ask for no
    more. An override puts an allowance back."""
  out = {
      key: dict(value) if isinstance(value, dict) else value
      for key, value in config.items()
  }
  out.setdefault("free_text", {}).update({
      "pool_parallel_choices": lists,
      "pool_max_sequences": None
  })
  for override in overrides:
    dotted, _, value = override.partition("=")
    section, _, key = dotted.partition(".")
    if not (section and key and value):
      raise SystemExit(f"--set takes section.key=value, got {override!r}")
    out.setdefault(section, {})[key] = yaml.safe_load(value)
  return out


def _quoted(text: str) -> str:
  """`text` as a SQL string literal (the emulator has no typed parameter)."""
  return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _built_by(model: str) -> str:
  """The SQL condition for the pools `model` built, under any ladder: a
    pool built with a setting off its default is stored under the model's
    name and a suffix for that setting (`sdfb_core.config.salt`)."""
  return f"STARTS_WITH(model_uri, {_quoted(model)})"


def clear_pools(client: bigquery.Client, model: str) -> None:
  """Forget every pool `model` built: the next launch builds cold."""
  client.query(f"DELETE FROM `{client.project}.{POOLS_TABLE}` "
               f"WHERE {_built_by(model)}").result()


def stored_pools(client: bigquery.Client, model: str) -> dict[str, list[str]]:
  """Per column, the pool `model` left in the store."""
  rows = client.query(
      f"SELECT `column`, `values` FROM `{client.project}.{POOLS_TABLE}` "
      f"WHERE {_built_by(model)}").result()
  return {row["column"]: list(row["values"]) for row in rows}


def seed_argv(source_dataset: str, name: str) -> list[str]:
  """The seed step that loads table `name` again after a reset: a text
    scenario, a skew scenario or the open dataset it belongs to; any other
    dataset comes back with the reset."""
  argv = [sys.executable, str(REPO / "scripts" / "local" / "seed_emulators.py")]
  if source_dataset == seed_emulators.text_scenarios.SOURCE_DATASET:
    argv += ["--text", name]
  elif source_dataset == seed_emulators.skew_scenarios.SOURCE_DATASET:
    argv += ["--scenario", name]
  elif source_dataset in seed_emulators.open_data.DATASETS:
    argv += ["--open", source_dataset]
  return argv


def measure(args: argparse.Namespace, lists: int, out: Path) -> dict[str, Any]:
  """One cold launch at `lists` lists a round: what the log, the server
    and the store say."""
  config = with_lists(
      yaml.safe_load((REPO / args.config).read_text(encoding="utf-8")), lists,
      args.set or ())
  config_path = out / f"config-{lists}.yaml"
  config_path.write_text(yaml.safe_dump(config, sort_keys=False), "utf-8")
  client = bigquery.Client()
  clear_pools(client, args.model)
  log_path = out / f"launch-{lists}.log"
  argv = [
      sys.executable,
      str(REPO / "scripts" / "local" / "run_local.py"), "--table", args.table,
      "--source_dataset", args.source_dataset, "--config",
      str(config_path.relative_to(REPO)), "--model", args.model, "--",
      f"--num_rows={args.num_rows}", f"--seed={args.seed}", *args.passthrough
  ]
  started = time.monotonic()
  with MetricsWatch(args.metrics_url) as watch, log_path.open("w") as log:
    done = subprocess.run(
        argv, cwd=REPO, stdout=log, stderr=subprocess.STDOUT, check=False)
  seconds = time.monotonic() - started
  if done.returncode:
    raise SystemExit(f"the launch at {lists} lists failed: {log_path}")
  pools = stored_pools(client, args.model)
  columns = {}
  for column, built in pool_builds(log_path.read_text("utf-8")).items():
    values = pools.get(column, [])
    columns[column] = {
        **built,
        "distinct_2": round(distinct_n(values, 2), 4),
        "mean_similarity": round(mean_similarity(values), 4),
    }
  (out / f"pools-{lists}.json").write_text(json.dumps(pools), "utf-8")
  return {
      "lists": lists,
      "launch_seconds": round(seconds, 1),
      "server": {
          key: round(value, 4) for key, value in watch.readings.items()
      },
      "columns": columns,
  }


# The table: a title and a width per cell, then where each number comes
# from (a column's reading, or the server's) and how it is printed.
_COLUMNS = (("lists", 6), ("column", 16), ("rounds", 7), ("seconds", 8),
            ("asked", 7), ("kept", 6), ("yield", 6), ("topup", 6),
            ("kv peak", 8), ("waiting", 8), ("preempt", 8), ("distinct-2", 11),
            ("similarity", 11))
_COLUMN_CELLS = (("rounds", ".0f"), ("seconds", ".0f"), ("asked", ".0f"),
                 ("llm_values", ".0f"), ("yield", ".2f"), ("shape_topup",
                                                           ".0f"))
_SERVER_CELLS = (("kv_peak", ".0%"), ("waiting_peak", ".0f"), ("preemptions",
                                                               ".0f"))
_VARIETY_CELLS = (("distinct_2", ".3f"), ("mean_similarity", ".3f"))


def table(results: Sequence[Mapping[str, Any]]) -> str:
  """One line per setting and column."""
  lines = ["".join(title.rjust(width) for title, width in _COLUMNS)]
  for result in results:
    for column, reading in result["columns"].items():
      cells = [str(result["lists"]), column[:15]]
      for source, wanted in ((reading, _COLUMN_CELLS), (result["server"],
                                                        _SERVER_CELLS),
                             (reading, _VARIETY_CELLS)):
        cells += [format(source.get(key, 0), spec) for key, spec in wanted]
      lines.append("".join(
          cell.rjust(width)
          for cell, (_, width) in zip(cells, _COLUMNS, strict=True)))
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  """One cold pool build per `--lists` value, then the table."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument("--table", required=True)
  parser.add_argument(
      "--source_dataset", default=seed_emulators.text_scenarios.SOURCE_DATASET)
  parser.add_argument(
      "--lists",
      default="4,12,18",
      help="comma-separated values of free_text.pool_parallel_choices "
      "(default: %(default)s)")
  parser.add_argument("--model", default=DEFAULT_MODEL)
  parser.add_argument("--config", default=DEFAULT_CONFIG)
  parser.add_argument(
      "--set",
      action="append",
      help="another config key for every launch, as section.key=value "
      "(repeatable)")
  parser.add_argument("--num_rows", type=int, default=1_000)
  parser.add_argument("--seed", type=int, default=1)
  parser.add_argument("--metrics_url", default=METRICS_URL)
  parser.add_argument("--label", default="")
  parser.add_argument(
      "--fresh",
      action="store_true",
      help="reset the emulators and seed the table before the first launch")
  parser.add_argument(
      "--seeds",
      action="store_true",
      help="launch nothing: print which examples would seed each text "
      "column's prompt, per embedder and seed strategy")
  parser.add_argument(
      "--embedder_uri",
      default="models/bge-small-en-v1.5/v1",
      help="--seeds: the embedder compared with the hashing one "
      "(default: %(default)s)")
  parser.add_argument(
      "--group_by",
      help="--seeds: a column of the table; how many of its values the "
      "seeds' rows span")
  parser.add_argument(
      "passthrough", nargs="*", help="flags for the launcher, after `--`")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  if args.seeds:
    return compare_seeds(args)
  emulator_shims.install()
  if args.fresh:
    for step in ([str(STACK),
                  "reset"], seed_argv(args.source_dataset, args.table)):
      subprocess.run(step, cwd=REPO, check=True, stdout=subprocess.DEVNULL)
  emulator_shims.require_running()
  stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
  out = RUNS / "-".join(
      part for part in (stamp, args.table, args.label) if part)
  out.mkdir(parents=True, exist_ok=True)
  results = []
  for lists in (int(value) for value in args.lists.split(",")):
    results.append(measure(args, lists, out))
    print(table(results[-1:]), flush=True)
  (out / "results.json").write_text(
      json.dumps(
          {
              "table": args.table,
              "model": args.model,
              "num_rows": args.num_rows,
              "results": results
          },
          indent=1), "utf-8")
  print()
  print(table(results))
  print(f"written to {out.relative_to(REPO)}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
