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
"""ADR 0050: `serving.vllm_server_args`, flags for the server's command line.

A flag belongs to one model on one GPU (a multimodal checkpoint served for
text, a share of the card), so it is a file key and not one flag of the
launcher per flag of the server. What is pinned: how the text is read, what
it refuses at launch time and not on a worker, and that both clients put the
flags on the command they build.

Design: docs/DESIGN.md §5 Fidelity
(ADR 0050).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

from unittest import mock

import pytest
from sdfb_beam.cli.run_pipeline import build_model_client
from sdfb_beam.handlers import vllm_client, vllm_local_client
from sdfb_core.config.model import (
    DEFAULT_CONFIG,
    OWNED_SERVER_FLAGS,
    GeneratorConfig,
    server_flags,
)

_BOTH = "language-model-only gpu-memory-utilization=0.92"


def test_the_default_serves_the_language_model_only():
  """A multimodal checkpoint is served for text alone; a text-only one
    ignores the flag. An empty value adds none."""
  assert DEFAULT_CONFIG.serving.vllm_server_args == "language-model-only"
  assert server_flags(DEFAULT_CONFIG.serving.vllm_server_args) == {
      "language-model-only": True
  }
  assert not server_flags("")
  # The factory adds what it is given: the launcher passes the config's.
  client = build_model_client("vllm", "gs://b/m/v1/")
  assert not client.server_flags
  assert "language-model-only" not in client.vllm_server_kwargs


def test_flags_are_read_with_or_without_a_value():
  assert server_flags(_BOTH) == {
      "language-model-only": True,
      "gpu-memory-utilization": "0.92"
  }
  # An underscore is a dash, and spacing is free.
  assert server_flags("  max_num_seqs=64   enforce-eager ") == {
      "max-num-seqs": "64",
      "enforce-eager": True
  }


@pytest.mark.parametrize("text", [
    "--language-model-only", "Language-Model-Only", "gpu-memory-utilization=",
    "=0.9", "a;b"
])
def test_a_token_that_is_not_a_flag_is_refused(text):
  with pytest.raises(ValueError, match="is not `flag` or `flag=value`"):
    server_flags(text)


@pytest.mark.parametrize("flag", sorted(OWNED_SERVER_FLAGS))
def test_a_flag_the_client_or_a_key_owns_is_refused(flag):
  with pytest.raises(ValueError, match="set by the client or by a key"):
    server_flags(f"{flag}=x")
  with pytest.raises(ValueError, match="set by the client or by a key"):
    server_flags(flag.replace("-", "_") + "=x")


def test_a_flag_given_twice_is_refused():
  with pytest.raises(ValueError, match="given twice"):
    server_flags("enforce-eager enforce_eager")


def test_the_key_is_checked_when_the_config_is_read():
  config = GeneratorConfig.model_validate(
      {"serving": {
          "vllm_server_args": f"  {_BOTH}  "
      }})
  assert config.serving.vllm_server_args == _BOTH
  with pytest.raises(ValueError, match="vllm_server_args"):
    GeneratorConfig.model_validate({"serving": {"vllm_server_args": "port=1"}})


def test_the_production_client_puts_the_flags_on_its_command():
  client = build_model_client(
      "vllm", "/models/m/v1", vllm_dtype="bfloat16", vllm_server_args=_BOTH)
  # Kept apart from the client's own flags: they are the ones a failed
  # start is retried without (ADR 0050 D4, revised).
  assert client.vllm_server_kwargs == {
      "dtype": "bfloat16",
      "max-model-len": "8192",
  }
  assert client.server_flags == {
      "language-model-only": True,
      "gpu-memory-utilization": "0.92",
  }
  # The share is pinned, so the client derives none: the flag is there once.
  client._served_model_name = "/models/m/v1"
  cmd = client._server_command()
  assert cmd.count("--gpu-memory-utilization") == 1
  assert cmd[cmd.index("--gpu-memory-utilization") + 1] == "0.92"
  flag = cmd.index("--language-model-only")
  assert flag == len(cmd) - 1 or cmd[flag + 1].startswith("--")


def test_the_local_client_puts_the_flags_on_its_command(tmp_path, monkeypatch):
  binary = tmp_path / "vllm"
  binary.write_text("#!/bin/sh\n")
  monkeypatch.setenv(vllm_local_client.SERVER_BIN_ENV, str(binary))
  client = build_model_client(
      "vllm_local", "models/m/v1", vllm_server_args=_BOTH)
  cmd = client._server_command()
  # A flag given here wins over the client's own default share.
  assert cmd.count("--gpu-memory-utilization") == 1
  assert cmd[cmd.index("--gpu-memory-utilization") + 1] == "0.92"
  flag = cmd.index("--language-model-only")
  assert flag == len(cmd) - 1 or cmd[flag + 1].startswith("--")
  plain = build_model_client("vllm_local", "models/m/v1")._server_command()
  assert "--language-model-only" not in plain
  assert plain[plain.index("--gpu-memory-utilization") +
               1] == vllm_local_client.DEFAULT_GPU_MEMORY_UTILIZATION


@pytest.fixture(autouse=True)
def _no_flags_dropped(monkeypatch):
  monkeypatch.setattr(vllm_client, "_DROPPED_SERVER_FLAGS", {})
  monkeypatch.setattr(vllm_client, "_SPAWN_FAILURES", {})


def _starting(client, outcomes):
  """`client` with its start mocked: each spawn records the command it
    would run, and each wait for readiness takes the next of `outcomes`."""
  commands = []
  client._served_model_name = "/models/m/v1"
  return commands, (
      mock.patch.object(
          client, "_dynamic_gpu_memory_utilization", return_value=None),
      mock.patch.object(
          client,
          "_spawn_server",
          side_effect=lambda: commands.append(client._server_command())),
      mock.patch.object(client, "_wait_until_ready", side_effect=outcomes),
  )


def _exit(code=2):
  return vllm_client.ServerExitedError(
      f"vLLM server subprocess exited during startup with code {code}", code)


def test_a_server_that_exits_is_started_once_more_without_the_flags(caplog):
  client = build_model_client(
      "vllm", "/models/m/v1", vllm_server_args="language-model-only")
  commands, patches = _starting(client, [_exit(), None])
  with patches[0], patches[1], patches[2], caplog.at_level(
      "WARNING", logger="sdfb.milestone"):
    client._spawn_until_ready(0)
  assert len(commands) == 2
  assert "--language-model-only" in commands[0]
  assert "--language-model-only" not in commands[1]
  assert "--max-model-len" in commands[1]  # the client's own flags stay
  text = "\n".join(r.getMessage() for r in caplog.records)
  assert "name=vllm_server_args_dropped" in text
  assert "flags=language-model-only" in text and "returncode=2" in text
  # A start that then succeeds is no strike.
  assert not vllm_client._SPAWN_FAILURES


def test_a_second_exit_is_one_ordinary_failure():
  client = build_model_client(
      "vllm", "/models/m/v1", vllm_server_args="language-model-only")
  commands, patches = _starting(client, [_exit(), _exit(1)])
  with patches[0], patches[1], patches[2], pytest.raises(
      vllm_client.ServerExitedError):
    client._spawn_until_ready(0)
  assert len(commands) == 2
  assert {client.base_url: 1} == vllm_client._SPAWN_FAILURES


def test_an_exit_without_flags_fails_as_it_always_did():
  client = build_model_client("vllm", "/models/m/v1")
  commands, patches = _starting(client, [_exit(1)])
  with patches[0], patches[1], patches[2], pytest.raises(RuntimeError):
    client._spawn_until_ready(0)
  assert len(commands) == 1
  assert {client.base_url: 1} == vllm_client._SPAWN_FAILURES
  assert not vllm_client._DROPPED_SERVER_FLAGS


def test_a_timeout_drops_nothing():
  """A server that has not answered yet is still running: a second start
    would fight it for the card."""
  client = build_model_client(
      "vllm", "/models/m/v1", vllm_server_args="language-model-only")
  commands, patches = _starting(client, [TimeoutError("not ready")])
  with patches[0], patches[1], patches[2], pytest.raises(TimeoutError):
    client._spawn_until_ready(0)
  assert len(commands) == 1
  assert not vllm_client._DROPPED_SERVER_FLAGS


def test_the_address_remembers_the_drop():
  """Every later start at that address, by this or another client, goes
    without them: a start that is known to fail is not tried again."""
  first = build_model_client(
      "vllm", "/models/m/v1", vllm_server_args="language-model-only")
  _, patches = _starting(first, [_exit(), None])
  with patches[0], patches[1], patches[2]:
    first._spawn_until_ready(0)
  second = build_model_client(
      "vllm", "/models/m/v1", vllm_server_args="language-model-only")
  second._served_model_name = "/models/m/v1"
  with mock.patch.object(
      second, "_dynamic_gpu_memory_utilization", return_value=None):
    assert "--language-model-only" not in second._server_command()


def test_the_local_client_gets_its_own_share_back(tmp_path, monkeypatch):
  binary = tmp_path / "vllm"
  binary.write_text("#!/bin/sh\n")
  monkeypatch.setenv(vllm_local_client.SERVER_BIN_ENV, str(binary))
  client = build_model_client(
      "vllm_local", "models/m/v1", vllm_server_args=_BOTH)
  assert client._drop_server_flags(1, 0.4) is True
  cmd = client._server_command()
  assert "--language-model-only" not in cmd
  assert cmd[cmd.index("--gpu-memory-utilization") +
             1] == vllm_local_client.DEFAULT_GPU_MEMORY_UTILIZATION
