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
"""Run the generation pipeline on this Mac, against the local stack.

    scripts/local/stack.sh up
    uv run python scripts/local/run_local.py --table customers
    uv run python scripts/local/run_local.py --table customers \\
        --engine b2_library --num_rows 200

A relational launch names a relationship model and the table to generate;
the launcher generates that table's whole connected component in one job
(the public tables are seeded by `seed_emulators.py --public`):

    uv run python scripts/local/run_local.py --table order_items \\
        --source_dataset thelook_ecommerce \\
        --relationships config/relationships/gcp_public_fk_example.yaml

This is a thin wrapper, not a second launcher. It installs the emulator shims
(`emulator_shims.install`), fills in the flags that name the emulator's
tables, and calls the SAME `sdfb_beam.cli.run_pipeline.main` a Flex template
launch calls. What differs from Dataflow is named here and nowhere else:

  runner       `FnApiRunner`, Beam's in-process runner, with one worker.
               `DirectRunner` hands the pipeline to Prism, whose workers
               would not see the shims (and ADR 0041 records why Prism is
               avoided for batch runs); `--direct_num_workers` above 1 and
               the other `--direct_running_mode`s are refused for the same
               reason, or because the runner fails with them.
  model        `client_type=vllm_local`: the production client over a local
               server, serving `--model` (a repo-relative directory).
  BigQuery     the emulator; `gs://sdfb-local/tmp` is the GCS emulator.

Any flag after `--` goes to the pipeline unchanged and after this wrapper's
own, so it wins over them. A run with no model at all:

    uv run python scripts/local/run_local.py --table customers -- \\
        --client_type=fake

The config file (`--config`) pins the emulator's tables; the fixture tables
get a second one, with the free-text keys their ten rows need. As on every
launch a key set in the file wins over its flag (ADR 0043), which is why the
client, the weights and the relationship model are flags here and not keys.

Every run OVERWRITES the tables it lands (`--write_disposition=overwrite`),
so a second run starts from the same state as the first; pass
`-- --write_disposition=append` to keep the rows of earlier runs.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
from pathlib import Path

import emulator_shims
import runlock
import seed_emulators
import serve_llm

REPO = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = "config/generator.local.example.yaml"
# The fixtures' ten rows need two free-text keys for a run to reach the model.
FIXTURE_CONFIG = "config/generator.local.fixtures.example.yaml"
# Relative to the repository root, where the launch runs: the string is
# recorded with the run and must not carry a home directory.
DEFAULT_MODEL = serve_llm.DEFAULT_MODEL
LOCAL_RUNNER = "FnApiRunner"
CLIENT = "--client_type="
# The in-process runner as it runs this pipeline: one worker. More processes
# would not see the emulator shims, and more threads fail inside Beam
# (`Invalid PaneInfoEncoding`, measured with four, on both engines).
ONE_WORKER = {"--direct_running_mode": "in_memory", "--direct_num_workers": "1"}
# The engines a local launch can name. `b4_great` is offered here and in
# `loop.py` only (ADR 0053): it needs a base model directory in the config,
# as config/generator.local.great.example.yaml has it, and the `embedding`
# extra (bootstrap_macos.sh --great_weights). `b5_nemo_safe_synthesizer`
# fine-tunes the launch's model first (ADR 0054): it needs
# `packages/sdfb-nemo`'s environment, a --model small enough for this
# machine, and config/generator.local.nemo.example.yaml
# (docs/LOCAL_STACK.md).
ENGINES = ("b1_rag", "b2_library", "b4_great", "b5_nemo_safe_synthesizer")


class RunnerRefusedError(SystemExit):
  """A runner the local stack cannot serve."""


def build_argv(args: argparse.Namespace, passthrough: list[str]) -> list[str]:
  """The pipeline's argv for one table of the seeded emulator."""
  for flag in passthrough:
    if flag.startswith("--runner") and LOCAL_RUNNER not in flag:
      raise RunnerRefusedError(
          f"{flag}: the local stack runs in this process ({LOCAL_RUNNER}); "
          "the emulator shims do not reach another runner's workers")
    name, _, value = flag.partition("=")
    if name in ONE_WORKER and value != ONE_WORKER[name]:
      raise RunnerRefusedError(
          f"{flag}: a local launch is one worker in this process. Other "
          "processes would not see the emulator shims, and Beam's in-process "
          "runner fails on this pipeline with more than one thread "
          "(`Invalid PaneInfoEncoding`; docs/LOCAL_STACK.md §10)")
  project = emulator_shims.DEFAULT_PROJECT
  relationships = args.relationships or ""
  argv = [
      f"--runner={LOCAL_RUNNER}",
      f"--project={project}",
      f"--temp_location=gs://{seed_emulators.BUCKET}/tmp",
      f"--config_uri={args.config}",
      "--client_type=vllm_local",
      f"--model_uri={args.model}",
      f"--engine={args.engine}",
      f"--reference_table={project}.{args.source_dataset}.{args.table}",
      f"--landing_table={project}.{args.landing_dataset}.{args.table}",
      # Empty turns relationships off: the default is a scan of
      # config/relationships, which may hold a developer's own models.
      f"--relationships_uri={relationships}",
      "--write_disposition=overwrite",
      f"--run_id={args.run_id}",
      f"--num_rows={args.num_rows}",
  ]
  if args.pk_cols:
    # The emulator keeps no table constraints, so the key is declared here.
    argv += [f"--pk_cols={args.pk_cols}", f"--identity_cols={args.pk_cols}"]
  return argv + passthrough


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
  """This wrapper's own arguments, and the flags after `--`."""
  passthrough: list[str] = []
  if "--" in argv:
    split = argv.index("--")
    argv, passthrough = argv[:split], argv[split + 1:]
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument(
      "--table",
      required=True,
      help="the table to generate, a table of --source_dataset")
  parser.add_argument(
      "--source_dataset",
      default=seed_emulators.SOURCE_DATASET,
      help="where the source tables are (default: %(default)s, the test "
      f"fixtures; {seed_emulators.PUBLIC_SOURCE_DATASET} is the public data)")
  parser.add_argument(
      "--landing_dataset",
      help="where the run lands; created if missing (default: "
      f"{seed_emulators.LANDING_DATASET}, or "
      f"{seed_emulators.PUBLIC_LANDING_DATASET} for the public data)")
  parser.add_argument(
      "--relationships",
      help="a relationship model file: generates --table's whole connected "
      "component in one job, keys and foreign keys from the model")
  parser.add_argument("--engine", default="b1_rag", choices=list(ENGINES))
  parser.add_argument("--num_rows", type=int, default=50)
  parser.add_argument(
      "--pk_cols",
      help="comma-separated primary key, for a run without --relationships; "
      "defaults to the fixture DDL's")
  parser.add_argument(
      "--run_id", default=time.strftime("local-%Y%m%dT%H%M%SZ", time.gmtime()))
  parser.add_argument(
      "--config",
      help=f"generator config file (default: {DEFAULT_CONFIG}, or "
      f"{FIXTURE_CONFIG} for a fixture table)")
  parser.add_argument(
      "--model",
      default=DEFAULT_MODEL,
      help="weights directory, relative to the repository root")
  args = parser.parse_args(argv)
  if args.landing_dataset is None:
    args.landing_dataset = seed_emulators.LANDING_FOR.get(
        args.source_dataset, seed_emulators.LANDING_DATASET)
  if args.relationships and args.pk_cols:
    parser.error("--pk_cols and --relationships: with a relationship model "
                 "the keys come from the model")
  fixture = (
      args.source_dataset == seed_emulators.SOURCE_DATASET and
      args.table in seed_emulators.FIXTURE_TABLES)
  if args.pk_cols is None and not args.relationships and fixture:
    keys = seed_emulators.load_ddl(args.table).primary_keys or []
    args.pk_cols = ",".join(keys)
  if args.config is None:
    args.config = FIXTURE_CONFIG if fixture else DEFAULT_CONFIG
  return args, passthrough


def client_note(pipeline_argv: list[str], installed: bool | None = None) -> str:
  """What to say before a launch whose model client cannot be built: the
    local client talks to the server through the `openai` package of the
    `local` extra, and a launch only finds out when it first asks the model,
    minutes in. Empty when there is nothing to say."""
  chosen = [a.split("=", 1)[1] for a in pipeline_argv if a.startswith(CLIENT)]
  if not chosen or chosen[-1] != "vllm_local":
    return ""
  if installed is None:
    installed = importlib.util.find_spec("openai") is not None
  if installed:
    return ""
  return ("the `local` extra is not installed in this environment: a launch "
          "that asks the model will fail when it first does (uv sync "
          "--all-packages --group dev --extra local)")


def allow_two_openmp_runtimes(platform: str = sys.platform) -> None:
  """Let torch and faiss load in one process on macOS.

    The real embedder (`--embedder_uri`, the `embedding` extra) loads torch
    beside faiss, and on macOS each wheel brings its own OpenMP runtime: the
    second to initialise aborts the process ("OMP: Error #15"). The variable
    lets it in, unless the caller already set it. Local development only: a
    Linux worker's wheels do not clash, and the index is searched on one
    thread either way (`rag/index.py`).
    """
  if platform == "darwin":
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")


def main(argv: list[str] | None = None) -> int:
  """Install the shims and hand over to the pipeline's own `main`."""
  args, passthrough = parse_args(sys.argv[1:] if argv is None else argv)
  pipeline_argv = build_argv(args, passthrough)
  if note := client_note(pipeline_argv):
    print(note, file=sys.stderr)
  with runlock.held(f"run_local.py --table {args.table} in {REPO}"):
    return launch(args, pipeline_argv)


def launch(args: argparse.Namespace, pipeline_argv: list[str]) -> int:
  """The launch itself, with the local stack to itself."""
  # The config file, the weights and the relationships folder are all named
  # relative to the repository root.
  os.chdir(REPO)
  allow_two_openmp_runtimes()
  emulator_shims.install()
  emulator_shims.require_running()
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel
  client = bigquery.Client()
  seed_emulators.ensure_dataset(client, args.landing_dataset)
  if note := seed_emulators.tired(client):
    print(note, file=sys.stderr)
  # Worker-side `PipelineOptions()` re-reads the process arguments.
  sys.argv = [sys.argv[0], *pipeline_argv]
  from sdfb_beam.cli import run_pipeline  # pylint: disable=import-outside-toplevel
  return run_pipeline.main(pipeline_argv)


if __name__ == "__main__":
  sys.exit(main())
