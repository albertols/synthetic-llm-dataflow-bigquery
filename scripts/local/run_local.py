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

This is a thin wrapper, not a second launcher. It installs the emulator shims
(`emulator_shims.install`), fills in the flags that name the emulator's
tables, and calls the SAME `sdfb_beam.cli.run_pipeline.main` a Flex template
launch calls. What differs from Dataflow is named here and nowhere else:

  runner       `FnApiRunner`, Beam's in-process runner. `DirectRunner` hands
               the pipeline to Prism, whose workers would not see the shims
               (and ADR 0041 records why Prism is avoided for batch runs).
  model        `client_type=vllm_local`: the production client over a local
               server, serving `--model` (a repo-relative directory).
  BigQuery     the emulator; `gs://sdfb-local/tmp` is the GCS emulator.

Any flag after `--` goes to the pipeline unchanged and after this wrapper's
own, so it wins over them. A run with no model at all:

    uv run python scripts/local/run_local.py --table customers -- \\
        --client_type=fake

The config file (`--config`) pins the emulator's tables. As on every launch a
key set in the file wins over its flag (ADR 0043), which is why the client
and the weights are flags here and not file keys.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import emulator_shims
import seed_emulators

REPO = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = "config/generator.local.example.yaml"
# Relative to the repository root, where the launch runs: the string is
# recorded with the run and must not carry a home directory.
DEFAULT_MODEL = "models/qwen-2.5-7b-instruct/v1"
LOCAL_RUNNER = "FnApiRunner"


class RunnerRefusedError(SystemExit):
  """A runner the local stack cannot serve."""


def build_argv(args: argparse.Namespace, passthrough: list[str]) -> list[str]:
  """The pipeline's argv for one table of the seeded emulator."""
  for flag in passthrough:
    if flag.startswith("--runner") and LOCAL_RUNNER not in flag:
      raise RunnerRefusedError(
          f"{flag}: the local stack runs in this process ({LOCAL_RUNNER}); "
          "the emulator shims do not reach another runner's workers")
  project = emulator_shims.DEFAULT_PROJECT
  argv = [
      f"--runner={LOCAL_RUNNER}",
      f"--project={project}",
      f"--temp_location=gs://{seed_emulators.BUCKET}/tmp",
      f"--config_uri={args.config}",
      "--client_type=vllm_local",
      f"--model_uri={args.model}",
      f"--engine={args.engine}",
      f"--reference_table={project}.{seed_emulators.SOURCE_DATASET}"
      f".{args.table}",
      f"--landing_table={project}.{seed_emulators.LANDING_DATASET}"
      f".{args.table}",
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
      help="a table of the emulator's synthetic_source dataset")
  parser.add_argument(
      "--engine", default="b1_rag", choices=["b1_rag", "b2_library"])
  parser.add_argument("--num_rows", type=int, default=50)
  parser.add_argument(
      "--pk_cols",
      help="comma-separated primary key; defaults to the fixture DDL's")
  parser.add_argument(
      "--run_id", default=time.strftime("local-%Y%m%dT%H%M%SZ", time.gmtime()))
  parser.add_argument("--config", default=DEFAULT_CONFIG)
  parser.add_argument(
      "--model",
      default=DEFAULT_MODEL,
      help="weights directory, relative to the repository root")
  args = parser.parse_args(argv)
  if args.pk_cols is None and args.table in seed_emulators.FIXTURE_TABLES:
    keys = seed_emulators.load_ddl(args.table).primary_keys or []
    args.pk_cols = ",".join(keys)
  return args, passthrough


def main(argv: list[str] | None = None) -> int:
  """Install the shims and hand over to the pipeline's own `main`."""
  args, passthrough = parse_args(sys.argv[1:] if argv is None else argv)
  pipeline_argv = build_argv(args, passthrough)
  # The config file, the weights and the relationships folder are all named
  # relative to the repository root.
  os.chdir(REPO)
  emulator_shims.install()
  # Worker-side `PipelineOptions()` re-reads the process arguments.
  sys.argv = [sys.argv[0], *pipeline_argv]
  from sdfb_beam.cli import run_pipeline  # pylint: disable=import-outside-toplevel
  return run_pipeline.main(pipeline_argv)


if __name__ == "__main__":
  sys.exit(main())
