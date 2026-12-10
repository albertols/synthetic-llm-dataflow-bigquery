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
"""Run the local model server in the foreground, to watch it work.

    scripts/local/stack.sh llm
    uv run python scripts/local/serve_llm.py --model models/<family>/<v>

A launch starts this server by itself and stops it at the end, as a Dataflow
worker does. Started here instead, in a terminal of its own, it stays up:

  - its log is on screen: every request, the tokens per second, the errors
  - the next `run_local.py` (or `local_llm` test) finds it on the port,
    logs `vllm_reuse` and uses it, so the model is loaded once and not once
    per run
  - Ctrl-C stops it; no launch does

The command and the environment are the client's own
(`VLLMLocalModelClient`), not a copy: what runs here is what a launch would
have started. The one thing to keep in mind is the other side of that
convenience: ANY server on this port that lists this model name is used, so
stop this one before measuring a different server.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sdfb_beam.handlers.vllm_local_client import (
    VLLMLocalModelClient,
    server_environment,
)
from sdfb_core.config.model import DEFAULT_CONFIG, server_flags

REPO = Path(__file__).resolve().parents[2]
# Relative to the repository root: the served name is this string, and it is
# what a launch asks the server for.
DEFAULT_MODEL = "models/qwen-2.5-7b-instruct/v1"


def server_command(model: str,
                   max_model_len: str,
                   server_args: str = "") -> list[str]:
  """The argv a launch with these settings starts the server with."""
  client = VLLMLocalModelClient(
      model_uri=model,
      max_model_len=max_model_len,
      server_flags=server_flags(server_args))
  # The inherited hook that builds the argv; a public name would have to be
  # added to the production client too.
  return client._server_command()  # pylint: disable=protected-access


def main(argv: list[str] | None = None) -> int:
  """Replace this process with the server."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  parser.add_argument(
      "--model",
      default=DEFAULT_MODEL,
      help="weights directory, relative to the repository root "
      "(default: %(default)s)")
  parser.add_argument(
      "--max_model_len",
      default=str(DEFAULT_CONFIG.serving.vllm_max_model_len),
      help="context cap, the launch's serving.vllm_max_model_len "
      "(default: %(default)s)")
  parser.add_argument(
      "--server_args",
      default=DEFAULT_CONFIG.serving.vllm_server_args,
      help="more server flags, the launch's serving.vllm_server_args: "
      "`flag` or `flag=value` without the dashes, separated by spaces "
      "(e.g. language-model-only)")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  os.chdir(REPO)
  if not (REPO / args.model / "config.json").is_file():
    print(
        f"no weights at {args.model}: run "
        "scripts/local/bootstrap_macos.sh --weights",
        file=sys.stderr)
    return 1
  command = server_command(args.model, args.max_model_len, args.server_args)
  print(" ".join(command), flush=True)
  os.execve(command[0], command, server_environment())
  return 0  # pragma: no cover - execve does not return


if __name__ == "__main__":
  sys.exit(main())
