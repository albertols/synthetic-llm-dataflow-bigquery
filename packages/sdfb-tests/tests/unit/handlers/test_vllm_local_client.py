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
"""`VLLMLocalModelClient`: the production client with one command replaced.

These run on any machine: no server is started and no weights are read. They
pin what the subclass is allowed to differ in (the argv, the spawn
environment) and that nothing else does: the request a local run sends is the
production client's own `generate_json`. The real server is exercised by the
`local_llm` tests.
"""

# Test module: white-box access and fixtures-as-arguments are intentional.
# pylint: disable=protected-access,redefined-outer-name,unused-argument

from __future__ import annotations

import typing
from unittest import mock

import pytest
from sdfb_beam.cli.run_pipeline import (build_model_client,
                                        resolve_engine_strictness)
from sdfb_beam.handlers import vllm_local_client as local
from sdfb_beam.handlers.vllm_client import VLLMModelClient
from sdfb_beam.handlers.vllm_local_client import (LocalServerNotInstalledError,
                                                  VLLMLocalModelClient)
from sdfb_core.config.model import ServingSettings
from sdfb_core.engines import ModelClient

MODEL = "models/qwen-2.5-7b-instruct/v1"


@pytest.fixture
def server_bin(tmp_path, monkeypatch):
  """A stand-in `vllm` executable the client resolves through the env."""
  path = tmp_path / "vllm"
  path.write_text("#!/bin/sh\n")
  monkeypatch.setenv(local.SERVER_BIN_ENV, str(path))
  return str(path)


def test_is_the_production_client():
  client = VLLMLocalModelClient(MODEL)
  assert isinstance(client, VLLMModelClient)
  assert isinstance(client, ModelClient)


def test_only_the_launch_hooks_are_overridden():
  """A local run must send production's request and parse it the same way:
    every method but the two that start the server is inherited."""
  overridden = {
      name for name, value in vars(VLLMLocalModelClient).items()
      if callable(value) and not name.startswith("__")
  }
  assert overridden == {"_server_command", "_spawn_server"}
  for inherited in ("setup", "teardown", "generate_json", "_parse_json",
                    "_probe_reusable_server", "_wait_until_ready",
                    "_build_openai_client"):
    assert getattr(VLLMLocalModelClient,
                   inherited) is getattr(VLLMModelClient, inherited)


def test_server_command_serves_the_directory_under_its_own_name(server_bin):
  client = VLLMLocalModelClient(MODEL, port=9001)
  cmd = client._server_command()
  assert cmd[:3] == [server_bin, "serve", MODEL]
  assert cmd[cmd.index("--served-model-name") + 1] == MODEL
  assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
  assert cmd[cmd.index("--port") + 1] == "9001"
  assert cmd[cmd.index("--max-model-len") + 1] == "8192"
  assert cmd[cmd.index("--gpu-memory-utilization") +
             1] == local.DEFAULT_GPU_MEMORY_UTILIZATION
  # No CUDA-only flag reaches the Metal server.
  assert "--dtype" not in cmd
  assert "vllm.entrypoints.openai.api_server" not in cmd


def test_the_served_name_is_known_before_setup():
  """Production learns it in `setup()`, after a possible pull; a local
    directory is served in place, and the foreground runner
    (`scripts/local/serve_llm.py`) builds the command without a setup."""
  assert VLLMLocalModelClient(MODEL)._served_model_name == MODEL


def test_the_server_environment_is_offline_and_otherwise_this_process_s(
    monkeypatch):
  monkeypatch.setenv("HF_HUB_OFFLINE", "0")
  monkeypatch.setenv("SDFB_MARKER", "kept")
  env = local.server_environment()
  assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"
  assert env["SDFB_MARKER"] == "kept"


def test_empty_max_model_len_sends_no_cap(server_bin):
  client = VLLMLocalModelClient(MODEL, max_model_len="")
  assert "--max-model-len" not in client._server_command()


@pytest.mark.parametrize("bad", ["0", "-1", "8k"])
def test_max_model_len_must_be_a_positive_integer(bad):
  with pytest.raises(ValueError, match="vllm_max_model_len"):
    VLLMLocalModelClient(MODEL, max_model_len=bad)


def test_a_gcs_uri_is_refused():
  """The local client never pulls weights."""
  with pytest.raises(ValueError, match="serves a local directory"):
    VLLMLocalModelClient("gs://bucket/synthetic/models/m/v1/")


def test_missing_server_names_the_setup_guide(monkeypatch):
  monkeypatch.delenv(local.SERVER_BIN_ENV, raising=False)
  monkeypatch.setattr(local.shutil, "which", lambda _name: None)
  client = VLLMLocalModelClient(MODEL)
  with pytest.raises(LocalServerNotInstalledError, match="MAC_SETUP"):
    client._server_command()


def test_spawn_runs_offline_and_registers_cleanup(server_bin, monkeypatch):
  monkeypatch.setattr(local.sys, "platform", "darwin")
  monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
  client = VLLMLocalModelClient(MODEL)
  with mock.patch.object(local.subprocess, "Popen") as popen, \
      mock.patch.object(local.atexit, "register") as register:
    client._spawn_server()
  (cmd,), kwargs = popen.call_args
  assert cmd[0] == server_bin
  assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
  assert kwargs["env"]["TRANSFORMERS_OFFLINE"] == "1"
  assert client._server is popen.return_value
  register.assert_called_once_with(local._terminate, popen.return_value)


def test_spawn_is_refused_off_macos(server_bin, monkeypatch):
  monkeypatch.setattr(local.sys, "platform", "linux")
  client = VLLMLocalModelClient(MODEL)
  with mock.patch.object(local.subprocess, "Popen") as popen, \
      pytest.raises(RuntimeError, match="Apple Silicon"):
    client._spawn_server()
  popen.assert_not_called()


def test_terminate_leaves_an_exited_server_alone():
  running, exited = mock.MagicMock(), mock.MagicMock()
  running.poll.return_value = None
  exited.poll.return_value = 0
  local._terminate(running)
  local._terminate(exited)
  running.terminate.assert_called_once_with()
  exited.terminate.assert_not_called()


def test_request_is_the_production_request():
  """`generate_json` is inherited, so the chat request carries the schema in
    `response_format` and the sampling overrides exactly as on Dataflow."""
  client = VLLMLocalModelClient(MODEL)
  client._client = mock.MagicMock()
  choice = mock.MagicMock()
  choice.message.content = '{"values": ["a"]}'
  client._client.chat.completions.create.return_value.choices = [choice]
  schema = {"type": "object"}

  assert client.generate_json(
      "p", schema, n=4, seed=7, top_p=1.0, top_k=0) == [{
          "values": ["a"]
      }]

  request = client._client.chat.completions.create.call_args.kwargs
  assert request["model"] == MODEL
  assert request["n"] == 4
  assert request["seed"] == 7
  assert request["top_p"] == 1.0
  assert request["response_format"] == {
      "type": "json_schema",
      "json_schema": {
          "name": "sdfb_record",
          "schema": schema
      },
  }
  assert request["extra_body"] == {
      "chat_template_kwargs": {
          "enable_thinking": False
      },
      "top_k": 0,
  }


def test_factory_builds_the_local_client():
  client = build_model_client("vllm_local", MODEL, vllm_max_model_len="4096")
  assert isinstance(client, VLLMLocalModelClient)
  assert client.model_uri == MODEL
  assert client.vllm_server_kwargs["max-model-len"] == "4096"
  # A T4/L4 dtype has no meaning on Metal and is never forwarded.
  assert "dtype" not in build_model_client(
      "vllm_local", MODEL, vllm_dtype="float16").vllm_server_kwargs


def test_local_runs_are_strict():
  """A real LLM: a failed generation is loud, as on Dataflow."""
  assert resolve_engine_strictness("vllm_local") is True


def test_the_config_model_accepts_the_value():
  hints = typing.get_type_hints(ServingSettings)
  assert "vllm_local" in typing.get_args(hints["client_type"])
