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
"""A model client never asks its server for more than the checkpoint holds,
and says why a server that exited did (ADR 0055).

A Dataflow launch of `b5_nemo_safe_synthesizer` on TinyLlama (a context of
2,048 tokens) fitted five adapters for five hours and then failed at its
first server start: `--max-model-len 8192` is more than the model has, and
vLLM refuses that. What is pinned here:

  - the context a server is asked for is capped at the checkpoint's own, on
    the pinned-memory path and the measured one, in production and locally
  - a card that holds a short checkpoint's whole context is not "unfittable"
  - the line of a server's output that names its exit is kept and logged at
    ERROR, and the pass-through flags are dropped only for an exit they can
    be the cause of
  - an adapter fitted inside a longer context than the server has is said

Design: docs/DESIGN.md §3 Serving
(ADR 0055).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name,confusing-with-statement

from __future__ import annotations

import json
import logging
import shutil
from importlib import metadata
import sys
import types
from unittest import mock

import pytest
from sdfb_beam.handlers import vllm_client as mod
from sdfb_beam.handlers import vllm_local_client as local
from sdfb_beam.handlers.vllm_client import VLLMModelClient, exit_reason
from sdfb_beam.handlers.vllm_local_client import VLLMLocalModelClient

_GIB = 1024**3
_URI = "gs://bucket/synthetic/models/tinyllama/1.1b-chat/v1/"
# What vLLM 0.30 wrote when it refused the launch's server.
_REFUSAL = """\
(APIServer pid=4242) Traceback (most recent call last):
(APIServer pid=4242)   File "/app/.venv/bin/vllm", line 10, in <module>
(APIServer pid=4242) pydantic_core._pydantic_core.ValidationError: 1 validation error for ModelConfig
(APIServer pid=4242)   Value error, User-specified max_model_len (8192) is greater than the derived max_model_len (max_position_embeddings=2048.0 or model_max_length=None in model's config.json). [type=value_error]
(APIServer pid=4242)     For further information visit https://errors.pydantic.dev/2.11/v/value_error
"""


def _model_dir(tmp_path,
               *,
               context: int | None = 2048,
               tokenizer: int | None = None,
               weights_gib: float = 2.0) -> str:
  """A checkpoint directory with TinyLlama's geometry."""
  config = {
      "model_type": "llama",
      "torch_dtype": "bfloat16",
      "num_hidden_layers": 22,
      "num_attention_heads": 32,
      "num_key_value_heads": 4,
      "hidden_size": 2048,
  }
  if context is not None:
    config["max_position_embeddings"] = context
  (tmp_path / "config.json").write_text(json.dumps(config))
  if tokenizer is not None:
    (tmp_path / "tokenizer_config.json").write_text(
        json.dumps({"model_max_length": tokenizer}))
  with open(tmp_path / "model.safetensors", "wb") as handle:  # sparse
    handle.seek(int(weights_gib * _GIB) - 1)
    handle.write(b"\0")
  return str(tmp_path)


def _card(monkeypatch, free_gib: float, total_gib: float = 22.5) -> None:
  torch = types.ModuleType("torch")
  torch.cuda = types.SimpleNamespace(
      is_available=lambda: True,
      mem_get_info=lambda: (int(free_gib * _GIB), int(total_gib * _GIB)),
  )
  monkeypatch.setitem(sys.modules, "torch", torch)


def _client(model_dir: str, **kwargs) -> VLLMModelClient:
  client = VLLMModelClient(
      model_uri=_URI,
      vllm_server_kwargs={
          "max-model-len": "8192",
          **kwargs
      },
  )
  client._served_model_name = model_dir
  return client


def _length(cmd: list[str]) -> str:
  return cmd[cmd.index("--max-model-len") + 1]


@pytest.fixture(autouse=True)
def _own_registries(monkeypatch):
  monkeypatch.setattr(mod, "_SPAWN_FAILURES", {})
  monkeypatch.setattr(mod, "_DROPPED_SERVER_FLAGS", {})
  monkeypatch.setattr(mod, "_SERVER_REFS", {})


# -- the cap -----------------------------------------------------------------
def test_the_context_is_capped_at_the_checkpoints_own(tmp_path, monkeypatch,
                                                      caplog):
  _card(monkeypatch, free_gib=22.0)
  client = _client(_model_dir(tmp_path))
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    cmd = client._server_command()
  assert _length(cmd) == "2048"
  assert client.served_context == 2048
  assert "SDFB_MILESTONE name=vllm_max_model_len_capped" in caplog.text
  assert "native=2048" in caplog.text and "requested=8192" in caplog.text
  # A card that holds the whole of a short context is not clamped further.
  assert "vllm_max_model_len_clamped" not in caplog.text


def test_a_pinned_memory_share_does_not_lift_the_cap(tmp_path, monkeypatch):
  _card(monkeypatch, free_gib=22.0)
  client = _client(_model_dir(tmp_path), **{"gpu-memory-utilization": "0.9"})
  assert _length(client._server_command()) == "2048"


def test_the_cap_holds_without_a_card_to_measure(tmp_path, monkeypatch):
  monkeypatch.setitem(sys.modules, "torch", None)
  assert _length(_client(_model_dir(tmp_path))._server_command()) == "2048"


def test_the_tokenizers_limit_caps_it_too(tmp_path, monkeypatch):
  monkeypatch.setitem(sys.modules, "torch", None)
  client = _client(_model_dir(tmp_path, context=32768, tokenizer=4096))
  assert _length(client._server_command()) == "4096"


@pytest.mark.parametrize("context", [8192, 32768, None])
def test_a_context_the_checkpoint_holds_is_kept(tmp_path, monkeypatch, caplog,
                                                context):
  monkeypatch.setitem(sys.modules, "torch", None)
  client = _client(_model_dir(tmp_path, context=context))
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    assert _length(client._server_command()) == "8192"
  assert "vllm_max_model_len_capped" not in caplog.text


def test_no_cap_is_asked_when_the_launch_sets_none(tmp_path, monkeypatch):
  monkeypatch.setitem(sys.modules, "torch", None)
  client = VLLMModelClient(model_uri=_URI)
  client._served_model_name = _model_dir(tmp_path)
  assert "--max-model-len" not in client._server_command()
  assert client.served_context is None


def test_a_short_checkpoint_is_held_to_its_own_floor(tmp_path, monkeypatch):
  # 1.2 GiB free: nothing is left for a KV cache beside 2 GiB of weights.
  _card(monkeypatch, free_gib=1.2)
  client = _client(_model_dir(tmp_path))
  with pytest.raises(mod.ModelLenUnfittableError):
    client._server_command()
  # 5 GiB free holds the whole 2,048 tokens: under the 4,096 floor of a
  # long-context model, and all this checkpoint has.
  _card(monkeypatch, free_gib=5.0)
  assert _length(_client(_model_dir(tmp_path))._server_command()) == "2048"


def test_the_local_client_caps_it_as_production_does(tmp_path, monkeypatch):
  binary = tmp_path / "vllm"
  binary.write_text("#!/bin/sh\n")
  monkeypatch.setenv(local.SERVER_BIN_ENV, str(binary))
  model = tmp_path / "tinyllama-1.1b-chat"
  model.mkdir()
  client = VLLMLocalModelClient(_model_dir(model))
  cmd = client._server_command()
  assert _length(cmd) == "2048"
  assert client.served_context == 2048


# -- why a server exited -----------------------------------------------------
def test_the_exit_reason_is_the_servers_own_line():
  reason = exit_reason(_REFUSAL)
  assert reason.startswith("pydantic_core._pydantic_core.ValidationError")
  assert "User-specified max_model_len (8192) is greater" in reason
  assert "APIServer pid" not in reason


@pytest.mark.parametrize("text, expected", [
    ("api_server.py: error: unrecognized arguments: --no-such-flag\n",
     "unrecognized arguments: --no-such-flag"),
    ("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2 GiB\n"
     "RuntimeError: Engine core initialization failed. See root cause "
     "above.\n", "CUDA out of memory"),
    ("INFO 12-14 loading weights\nINFO 12-14 done\n", ""),
    ("", ""),
])
def test_the_exit_reason_names_the_cause_not_the_pointer_to_it(text, expected):
  assert expected in exit_reason(text)
  assert bool(exit_reason(text)) == bool(expected)


@pytest.mark.skipif(shutil.which("tee") is None, reason="no tee on PATH")
def test_a_servers_output_is_kept_and_still_reaches_ours(tmp_path, capfd):
  client = VLLMModelClient(model_uri=str(tmp_path), port=18765)
  script = ("import sys; print('starting'); "
            "print('ValueError: no such model', file=sys.stderr); sys.exit(3)")
  server = client._start_server([sys.executable, "-c", script], {})
  assert server.wait(timeout=30) == 3
  assert client._exit_reason() == "ValueError: no such model"
  out, err = capfd.readouterr()
  assert "starting" in out
  assert "ValueError: no such model" in err


def test_without_tee_the_server_inherits_the_streams(tmp_path, monkeypatch):
  monkeypatch.setattr(shutil, "which", lambda _name: None)
  client = VLLMModelClient(model_uri=str(tmp_path))
  server = client._start_server([sys.executable, "-c", "pass"], {})
  assert server.wait(timeout=30) == 0
  assert client._exit_reason() == ""


def _exits(client: VLLMModelClient, reason: str):
  """Patches under which every server start exits with ``reason``."""
  error = mod.ServerExitedError("exited", 1, reason)
  return (
      mock.patch.object(client, "_spawn_server"),
      mock.patch.object(client, "_wait_until_ready", side_effect=error),
  )


def test_an_exit_is_logged_at_error_with_its_reason(tmp_path, caplog):
  client = VLLMModelClient(model_uri=str(tmp_path))
  spawn, wait = _exits(client, exit_reason(_REFUSAL))
  with spawn, wait, caplog.at_level(
      logging.INFO,
      logger="sdfb.milestone"), pytest.raises(mod.ServerExitedError):
    client._spawn_until_ready(0)
  record = next(r for r in caplog.records if "vllm_server_exited" in r.message)
  assert record.levelno == logging.ERROR
  assert "max_model_len" in record.message


@pytest.mark.parametrize("reason, dropped", [
    (exit_reason(_REFUSAL), False),
    ("api_server.py: error: unrecognized arguments: --language-model-only",
     True),
    ("ValueError: gpu_memory_utilization must be at most 1", True),
    ("torch.OutOfMemoryError: CUDA out of memory.", True),
    ("", True),
])
def test_the_flags_are_dropped_only_for_an_exit_they_can_cause(
    tmp_path, caplog, reason, dropped):
  client = VLLMModelClient(
      model_uri=str(tmp_path),
      server_flags={
          "language-model-only": True,
          "gpu-memory-utilization": "0.92"
      })
  spawn, wait = _exits(client, reason)
  with spawn as spawned, wait, caplog.at_level(
      logging.INFO,
      logger="sdfb.milestone"), pytest.raises(mod.ServerExitedError):
    client._spawn_until_ready(0)
  assert ("vllm_server_args_dropped" in caplog.text) == dropped
  # A drop starts the server once more; otherwise the first exit is final.
  assert spawned.call_count == (2 if dropped else 1)
  assert mod._SPAWN_FAILURES[client.base_url] == 1


# -- an adapter fitted in a longer context ----------------------------------
class _Adapters:

  def __init__(self, context: int) -> None:
    self.context = context

  def context_tokens(self) -> int:
    return self.context


@pytest.mark.parametrize("fitted, said", [(4096, True), (2048, False)])
def test_an_adapter_fitted_in_a_longer_context_is_said(tmp_path, monkeypatch,
                                                       caplog, fitted, said):
  monkeypatch.setitem(sys.modules, "torch", None)
  client = _client(_model_dir(tmp_path))
  client.adapters = _Adapters(fitted)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    client._note_served_context(["--max-model-len", "2048"])
  assert ("nemo_context_short" in caplog.text) == said


# -- what the worker runs ----------------------------------------------------
@pytest.mark.parametrize("version, unverified", [("0.30.0", False),
                                                 ("0.26.3", False),
                                                 ("0.41.0", True)])
def test_a_vllm_release_the_rules_were_not_checked_on_is_said(
    monkeypatch, caplog, version, unverified):

  def installed(package: str) -> str:
    if package == "vllm":
      return version
    raise metadata.PackageNotFoundError(package)

  monkeypatch.setattr(metadata, "version", installed)
  monkeypatch.setitem(sys.modules, "torch", None)
  client = VLLMModelClient(model_uri=_URI)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    client._log_stack()
  line = next(
      r.message for r in caplog.records if "vllm_worker_stack" in r.message)
  assert f"vllm={version}" in line and "structured_outputs=default" in line
  assert ("vllm_version_unverified" in caplog.text) == unverified


def test_the_guides_libraries_and_setting_are_logged_with_the_versions(
    monkeypatch, caplog):
  """A guided completion is written by one of two libraries, as the
    server's own setting says: a run report could name neither
    (2026-12-17)."""
  installed = {"vllm": "0.30.0", "xgrammar": "0.1.25", "llguidance": "0.7.30"}

  def version(package: str) -> str:
    if package in installed:
      return installed[package]
    raise metadata.PackageNotFoundError(package)

  monkeypatch.setattr(metadata, "version", version)
  monkeypatch.setitem(sys.modules, "torch", None)
  setting = '{"backend":"guidance","disable_any_whitespace":true}'
  client = VLLMModelClient(
      model_uri=_URI, server_flags={"structured-outputs-config": setting})
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    client._log_stack()
  line = next(
      r.message for r in caplog.records if "vllm_worker_stack" in r.message)
  assert "xgrammar=0.1.25" in line and "llguidance=0.7.30" in line
  assert "structured_outputs=" in line and "guidance" in line


def test_the_card_and_its_driver_are_logged_with_the_versions(
    monkeypatch, caplog):
  torch = types.ModuleType("torch")
  torch.cuda = types.SimpleNamespace(
      is_available=lambda: True,
      get_device_capability=lambda: (8, 9),
      get_device_name=lambda _index: "NVIDIA L4",
      mem_get_info=lambda: (int(22 * _GIB), int(22.5 * _GIB)),
  )
  torch.version = types.SimpleNamespace(cuda="13.0")
  monkeypatch.setitem(sys.modules, "torch", torch)
  monkeypatch.setattr(mod, "_nvidia_driver", lambda: "580.82.07")
  client = VLLMModelClient(model_uri=_URI)
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    client._log_stack()
  line = next(
      r.message for r in caplog.records if "vllm_worker_stack" in r.message)
  for field in ("capability=8.9", "cuda=13.0", "driver=580.82.07",
                "gpu='NVIDIA L4'", "memory_mib=23040"):
    assert field in line


def test_the_driver_is_unknown_without_nvidia_smi(monkeypatch):
  monkeypatch.setattr(shutil, "which", lambda _name: None)
  assert mod._nvidia_driver() == "unknown"
