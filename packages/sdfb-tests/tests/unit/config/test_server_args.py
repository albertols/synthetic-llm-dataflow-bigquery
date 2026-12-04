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

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0050).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import pytest
from sdfb_beam.cli.run_pipeline import build_model_client
from sdfb_beam.handlers import vllm_local_client
from sdfb_core.config.model import (
    DEFAULT_CONFIG,
    OWNED_SERVER_FLAGS,
    GeneratorConfig,
    server_flags,
)

_BOTH = "language-model-only gpu-memory-utilization=0.92"


def test_the_default_adds_no_flag():
  assert DEFAULT_CONFIG.serving.vllm_server_args == ""
  assert not server_flags("")
  assert "language-model-only" not in build_model_client(
      "vllm", "gs://b/m/v1/").vllm_server_kwargs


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
  assert client.vllm_server_kwargs == {
      "dtype": "bfloat16",
      "max-model-len": "8192",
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
