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
"""`ModelClient` for the Apple Silicon local stack (ADR 0047).

`VLLMLocalModelClient` IS the production `VLLMModelClient` with one thing
replaced: the command that starts the server. On a Dataflow worker that
command is `python -m vllm.entrypoints.openai.api_server` on CUDA; here it is
`vllm serve` from vllm-metal, the vLLM project's Metal backend, which keeps
upstream vLLM's OpenAI frontend, scheduler and structured-output decoder.

Everything a generation depends on is inherited, not copied: the readiness
poll, the reuse probe, the process-wide spawn lock and reference count, the
chat request with `response_format=json_schema`, the strict JSON parse, and
teardown. A change to the production client therefore reaches local runs on
the next test, which is the point of this class.

Two facts shape it:

  - vllm-metal does not support this project's Python. It is installed in
    its own environment (Homebrew) and runs as a separate process, which is
    also how production runs its server (ADR 0014).
  - It serves a LOCAL directory. Weights are never pulled here and the Hub
    is never contacted: the server starts with `HF_HUB_OFFLINE=1`.

Development only. The Flex template's parameter check does not accept
`client_type=vllm_local`, so it cannot be launched on Dataflow.

Design: docs/DESIGN.md §3 Serving
(ADR 0014, 0047).
"""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping

from sdfb_beam.handlers.vllm_client import (DEFAULT_PORT,
                                            DEFAULT_STARTUP_TIMEOUT_S,
                                            VLLMModelClient)

logger = logging.getLogger(__name__)

# Overrides where the `vllm` executable is looked up (default: PATH).
SERVER_BIN_ENV = "SDFB_VLLM_LOCAL_BIN"
# The share of unified memory the server may hold. vllm-metal's own default
# (0.92) assumes a machine that does nothing else; a development Mac also
# runs an IDE and the emulators' VM. The server sizes its KV cache down by
# itself when even this much is not free.
DEFAULT_GPU_MEMORY_UTILIZATION = "0.7"


class LocalServerNotInstalledError(RuntimeError):
  """The local server's executable was not found."""


class VLLMLocalModelClient(VLLMModelClient):
  """The production client over a local vllm-metal server."""

  def __init__(
      self,
      model_uri: str,
      *,
      max_model_len: str = "8192",
      gpu_memory_utilization: str = DEFAULT_GPU_MEMORY_UTILIZATION,
      port: int = DEFAULT_PORT,
      host: str = "127.0.0.1",
      startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
      server_flags: Mapping[str, str | bool] | None = None,
  ) -> None:
    """Configure the client; nothing starts until the first generation.

        Args:
            model_uri: a local directory holding the checkpoint, served in
                place and under this exact name. Keep it relative to the
                directory the launch runs from: the string is recorded with
                the run and keys the free-text pool cache.
            max_model_len: the context cap (`serving.vllm_max_model_len`);
                empty leaves the checkpoint's own.
            gpu_memory_utilization: share of unified memory for the server.
            port / host: where the server listens.
            startup_timeout_s: readiness-poll budget.
            server_flags: more flags for the server's command line
                (`serving.vllm_server_args`), which win over the two above.
        """
    if model_uri.startswith("gs://"):
      raise ValueError(
          "client_type=vllm_local serves a local directory and never pulls "
          f"weights; got {model_uri!r}. Download the checkpoint once and "
          "pass its path (MAC_SETUP_FROM_SCRATCH.md).")
    server_kwargs = {"gpu-memory-utilization": gpu_memory_utilization}
    if max_model_len:
      if not max_model_len.isdigit() or int(max_model_len) <= 0:
        raise ValueError("vllm_max_model_len must be a positive integer or "
                         f"empty, got {max_model_len!r}")
      server_kwargs["max-model-len"] = max_model_len
    super().__init__(
        model_uri=model_uri,
        vllm_server_kwargs=server_kwargs,
        port=port,
        host=host,
        startup_timeout_s=startup_timeout_s,
        server_flags=server_flags)
    # Always a directory served in place, so the name is known now and not
    # only once setup has run: the foreground runner (scripts/local/
    # serve_llm.py) builds the command without starting anything.
    self._served_model_name = model_uri

  def _server_command(self) -> list[str]:
    """Build the `vllm serve <dir> ...` argv.

        The served name is pinned to the path the client sends as `model`,
        which is also what the reuse probe looks for in `/v1/models`.
        """
    cmd = [
        _server_binary(),
        "serve",
        self._served_model_name,
        "--served-model-name",
        self._served_model_name,
        "--host",
        self.host,
        "--port",
        str(self.port),
    ]
    # The context is capped at the checkpoint's own, as in production: a
    # model shorter than serving.vllm_max_model_len needs no flag of its own.
    for key, value in self._capped_server_kwargs().items():
      # True is a flag that takes no value, as in the production client.
      cmd.extend([f"--{key}"] if value is True else [f"--{key}", str(value)])
    self._note_served_context(cmd)
    cmd.extend(self._lora_flags())
    return cmd

  def _spawn_server(self) -> None:
    if sys.platform != "darwin":
      raise RuntimeError(
          "client_type=vllm_local runs a Metal server and exists for Apple "
          "Silicon development only; on Dataflow use client_type=vllm.")
    cmd = self._server_command()
    logger.info("Spawning local vLLM server: %s", " ".join(cmd))
    # The executable is run directly, not through a wrapper, so the
    # inherited teardown's SIGTERM reaches the server itself.
    self._server = self._start_server(cmd, server_environment())
    # An in-process runner does not promise a DoFn teardown; a server that
    # outlives the launch would keep the checkpoint in memory.
    atexit.register(_terminate, self._server)


def server_environment() -> dict[str, str]:
  """This process's environment, with the server's offline switches set.

    Hard constraint 2: weights come from the local directory, never the Hub.
    Offline mode also skips the server's revision lookups at startup.
    """
  env = os.environ.copy()
  env["HF_HUB_OFFLINE"] = "1"
  env["TRANSFORMERS_OFFLINE"] = "1"
  return env


def _server_binary() -> str:
  override = os.environ.get(SERVER_BIN_ENV)
  path = override or shutil.which("vllm")
  if not path or not os.path.exists(path):
    raise LocalServerNotInstalledError(
        "the local vLLM server is not installed: no `vllm` executable on "
        f"PATH (or at ${SERVER_BIN_ENV}). Install vllm-metal as described "
        "in MAC_SETUP_FROM_SCRATCH.md.")
  return path


def _terminate(server: subprocess.Popen[bytes]) -> None:
  if server.poll() is None:
    server.terminate()
