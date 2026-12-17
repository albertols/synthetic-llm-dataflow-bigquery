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
"""The model clients under `b5_nemo_safe_synthesizer`: a server started
with the launch's LoRA adapters, and prompts continued as written.
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel,protected-access,redefined-outer-name,use-implicit-booleaness-not-comparison

from __future__ import annotations

import contextlib
import json
import logging
import threading
import urllib.request
from pathlib import Path
from unittest import mock

import pytest
from sdfb_beam.handlers import vllm_client as vllm_client_mod
from sdfb_beam.handlers import vllm_local_client as local
from sdfb_beam.handlers.vllm_client import VLLMModelClient
from sdfb_beam.handlers.vllm_local_client import VLLMLocalModelClient
from sdfb_beam.nemo.store import AdapterStore, ServedAdapter, ServedAdapters
from sdfb_core.config.model import OWNED_SERVER_FLAGS, server_flags
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    AdapterManifest,
    FitReport,
    failed_manifest,
)
from sdfb_core.engines.base import (
    FINISH_ERROR,
    Completion,
    TextCompletionClient,
)

MODEL = "gs://bucket/synthetic/models/smollm3/3b/v1/"


def _manifest(key: str) -> str:
  return AdapterManifest(
      key=key, fit=FitReport(status="fitted"),
      columns=("status",)).model_dump_json()


@pytest.fixture
def adapters(tmp_path) -> ServedAdapters:
  """Two fitted adapters, one failed and one never fitted, in a local
    store."""
  store = AdapterStore(str(tmp_path / "adapters"))
  for name in ("orders/aaaa", "people/bbbb"):
    store.publish_manifest(name, _manifest(name.rsplit("/", 1)[-1]))
  store.publish_manifest(
      "claims/cccc",
      failed_manifest("cccc", "a record is too long").model_dump_json())
  return ServedAdapters(
      store, [
          ServedAdapter("b5-orders-aaaa", "orders/aaaa"),
          ServedAdapter("b5-people-bbbb", "people/bbbb"),
          ServedAdapter("b5-claims-cccc", "claims/cccc"),
          ServedAdapter("b5-items-dddd", "items/dddd"),
      ],
      max_rank=32)


class _Models:
  """`/v1/models` answering with ``ids``."""
  status = 200

  def __init__(self, ids):
    self._body = json.dumps({"data": [{"id": i} for i in ids]}).encode()

  def read(self):
    return self._body

  def __enter__(self):
    return self

  def __exit__(self, *_):
    return False


def test_both_clients_can_continue_a_prompt():
  assert isinstance(VLLMModelClient(model_uri=MODEL), TextCompletionClient)
  assert isinstance(
      VLLMLocalModelClient("models/smollm3-3b/v1"), TextCompletionClient)


def test_a_client_without_adapters_starts_the_server_it_always_did():
  client = VLLMModelClient(model_uri="/local/model")
  client._served_model_name = "/local/model"
  client._localize_adapters()

  assert client._lora_flags() == []
  assert not [arg for arg in client._server_command() if "lora" in arg]


def test_the_server_is_started_with_the_fitted_adapters(adapters, caplog):
  client = VLLMModelClient(model_uri="/local/model")
  client._served_model_name = "/local/model"
  client.adapters = adapters

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    client._localize_adapters()
  with mock.patch.object(
      client, "_dynamic_gpu_memory_utilization", return_value=None):
    cmd = client._server_command()

  root = adapters.store.root
  flags = cmd[cmd.index("--enable-lora"):]
  assert flags == [
      "--enable-lora", "--max-lora-rank", "32", "--max-loras", "2",
      "--lora-modules", f"b5-orders-aaaa={root}/orders/aaaa",
      f"b5-people-bbbb={root}/people/bbbb"
  ]
  assert "name=vllm_adapters" in caplog.text
  assert "count=2" in caplog.text and "declared=4" in caplog.text


def test_the_guides_setting_is_one_flag_of_the_server_and_can_be_dropped(
    adapters):
  """It rides with the flags of `serving.vllm_server_args`: a server that
    will not start with them is started once more without."""
  setting = '{"backend":"guidance","disable_any_whitespace":true}'
  client = VLLMModelClient(
      model_uri="/local/model",
      server_flags={"structured-outputs-config": setting})
  client._served_model_name = "/local/model"
  client.adapters = adapters
  client._localize_adapters()
  with mock.patch.object(
      client, "_dynamic_gpu_memory_utilization", return_value=None):
    cmd = client._server_command()
    assert cmd[cmd.index("--structured-outputs-config") + 1] == setting
    # Refused at start: the next command goes without it.
    reason = "error: unrecognized arguments: --structured-outputs-config"
    assert client._drop_server_flags(2, 1.0, reason)
    try:
      assert "--structured-outputs-config" not in client._server_command()
    finally:
      vllm_client_mod._DROPPED_SERVER_FLAGS.pop(client.base_url, None)


def test_the_local_server_takes_the_same_flags(adapters, tmp_path, monkeypatch):
  binary = tmp_path / "vllm"
  binary.write_text("#!/bin/sh\n")
  monkeypatch.setenv(local.SERVER_BIN_ENV, str(binary))
  client = VLLMLocalModelClient("models/smollm3-3b/v1")
  client.adapters = adapters
  client._localize_adapters()

  cmd = client._server_command()

  assert cmd[:3] == [str(binary), "serve", "models/smollm3-3b/v1"]
  assert cmd[cmd.index("--lora-modules") + 1].startswith("b5-orders-aaaa=")
  assert cmd[cmd.index("--max-loras") + 1] == "2"


def test_a_remote_adapter_is_pulled_beside_the_model(tmp_path):
  store = AdapterStore("gs://bucket/adapters")
  served = ServedAdapters(
      store, [ServedAdapter("b5-orders-aaaa", "orders/aaaa")], max_rank=16)
  client = VLLMModelClient(
      model_uri=MODEL, local_model_dir=str(tmp_path / "model"))
  client.adapters = served
  pulled = []

  def pull(uri, local_dir):
    pulled.append((uri, local_dir))
    return local_dir

  with (
      mock.patch.object(store, "read_manifest", return_value=_manifest("aaaa")),
      mock.patch("sdfb_beam.nemo.store.localize_gcs_prefix", side_effect=pull),
  ):
    client._localize_adapters()

  target = str(tmp_path / "model-lora" / "b5-orders-aaaa")
  assert pulled == [("gs://bucket/adapters/orders/aaaa/", target)]
  assert client._lora_flags()[-1] == f"b5-orders-aaaa={target}"
  assert client._lora_flags()[2] == "16"


@pytest.mark.parametrize(("served", "reusable"), [
    (["/local-ssd/model", "b5-orders-aaaa", "b5-people-bbbb"], True),
    (["/local-ssd/model", "b5-orders-aaaa", "b5-people-bbbb", "other"], True),
    (["/local-ssd/model", "b5-orders-aaaa"], False),
    (["/local-ssd/model"], False),
    (["b5-orders-aaaa", "b5-people-bbbb"], False),
])
def test_a_server_without_this_launchs_adapters_is_not_reused(
    adapters, monkeypatch, served, reusable):
  monkeypatch.setattr(urllib.request, "urlopen",
                      lambda *a, **k: _Models(served))
  client = VLLMModelClient(model_uri=MODEL)
  client.adapters = adapters

  assert client._probe_reusable_server("/local-ssd/model") is reusable


def test_the_store_is_asked_once_per_client(adapters, monkeypatch):
  monkeypatch.setattr(
      urllib.request, "urlopen",
      lambda *a, **k: _Models(["/local-ssd/model", "b5-orders-aaaa"]))
  client = VLLMModelClient(model_uri=MODEL)
  client.adapters = adapters

  with mock.patch.object(adapters, "fitted", wraps=adapters.fitted) as fitted:
    for _ in range(3):
      client._probe_reusable_server("/local-ssd/model")

  assert fitted.call_count == 1


class _Choice:

  def __init__(self, text, finish_reason):
    self.text = text
    self.finish_reason = finish_reason


class _Response:

  def __init__(self, text, finish_reason="stop"):
    self.choices = [_Choice(text, finish_reason)]


def _completing(reply):
  client = VLLMModelClient(model_uri=MODEL)
  openai = mock.MagicMock()
  # `with_options` gives a client with the request's own timeout and no
  # retry: the same fake stands for it.
  openai.with_options.return_value = openai
  openai.completions.create.side_effect = reply
  client._client = openai
  return client, openai


def test_a_prompt_is_continued_as_written_once_per_seed():
  client, openai = _completing(
      lambda **request: _Response("text of " + str(request["seed"])))

  out = client.complete_text(
      "[INST] rows [/INST]",
      model="b5-orders-aaaa",
      seeds=[11, 22, 33],
      max_tokens=512,
      temperature=0.9,
      repetition_penalty=1.1)

  # In the order of the seeds, whatever order the requests finished in.
  assert out == [
      Completion("text of 11", "stop"),
      Completion("text of 22", "stop"),
      Completion("text of 33", "stop"),
  ]
  requests = [call.kwargs for call in openai.completions.create.call_args_list]
  assert sorted(request["seed"] for request in requests) == [11, 22, 33]
  for request in requests:
    # The completions endpoint: no chat template, no response format.
    assert request["prompt"] == "[INST] rows [/INST]"
    assert request["model"] == "b5-orders-aaaa"
    assert request["n"] == 1
    assert request["max_tokens"] == 512
    assert request["temperature"] == 0.9 and request["top_p"] == 1.0
    assert request["extra_body"] == {"repetition_penalty": 1.1}
  openai.chat.completions.create.assert_not_called()


def test_a_schema_travels_as_the_servers_structured_output():
  client, openai = _completing(lambda **request: _Response('{"a":1}'))
  schema = {"type": "object", "properties": {"a": {"type": "integer"}}}

  client.complete_text(
      "[INST] rows [/INST]",
      model="b5-orders-aaaa",
      seeds=[11],
      max_tokens=64,
      temperature=0.9,
      json_schema=schema)

  (request,) = [
      call.kwargs for call in openai.completions.create.call_args_list
  ]
  # Held to the schema. Whether the value may hold whitespace is the
  # server's own setting: vLLM ignores `disable_any_whitespace` on a
  # request, so none is sent to suggest otherwise.
  assert request["extra_body"] == {
      "repetition_penalty": 1.0,
      "structured_outputs": {
          "json": schema
      },
  }
  # Still the completions endpoint: the prompt as written.
  assert request["prompt"] == "[INST] rows [/INST]"
  openai.chat.completions.create.assert_not_called()


def test_a_completion_waits_long_and_is_never_sent_twice():
  client, openai = _completing(lambda **_: _Response("x"))

  client.complete_text("p", model="m", seeds=[1], max_tokens=8, temperature=1)

  (options,) = [call.kwargs for call in openai.with_options.call_args_list]
  assert options["max_retries"] == 0
  assert options["timeout"] >= 600


def test_one_lost_request_is_one_seed_without_a_text(caplog):

  def reply(**request):
    if request["seed"] == 22:
      raise TimeoutError("the server did not answer")
    return _Response("text of " + str(request["seed"]))

  client, _ = _completing(reply)

  with caplog.at_level(logging.WARNING, logger="sdfb.milestone"):
    out = client.complete_text(
        "p", model="m", seeds=[11, 22, 33], max_tokens=8, temperature=0.9)

  assert out == [
      Completion("text of 11", "stop"),
      Completion("", FINISH_ERROR),
      Completion("text of 33", "stop"),
  ]
  assert "completion_requests_failed" in caplog.text
  assert "failed=1" in caplog.text and "of=3" in caplog.text


def test_every_request_lost_is_a_server_that_is_not_there():

  def reply(**_):
    raise ConnectionError("refused")

  client, _ = _completing(reply)

  with pytest.raises(ConnectionError):
    client.complete_text(
        "p", model="m", seeds=[1, 2], max_tokens=8, temperature=0.9)


def test_a_store_that_does_not_answer_is_not_a_reusable_server(
    adapters, monkeypatch):
  monkeypatch.setattr(
      urllib.request, "urlopen",
      lambda *a, **k: _Models(["/local-ssd/model", "b5-orders-aaaa"]))
  client = VLLMModelClient(model_uri=MODEL)
  client.adapters = adapters

  with mock.patch.object(adapters, "fitted", side_effect=OSError("503")):
    # Does not raise: the callers poll, and ask again.
    assert client._probe_reusable_server("/local-ssd/model") is False


def test_a_cut_completion_says_so():
  client, _ = _completing(lambda **_: _Response('{"a":1}\n{"a"', "length"))

  (completion,) = client.complete_text(
      "p", model="m", seeds=[1], max_tokens=8, temperature=0.9)

  assert completion.finish_reason == "length"


def test_no_seed_no_request():
  client, openai = _completing(lambda **_: _Response(""))

  assert client.complete_text(
      "p", model="m", seeds=[], max_tokens=8, temperature=0.9) == []
  openai.completions.create.assert_not_called()


def test_at_most_max_in_flight_requests_are_open():
  lock = threading.Lock()
  state = {"open": 0, "most": 0}
  gate = threading.Barrier(4, timeout=5)

  def reply(**_request):
    with lock:
      state["open"] += 1
      state["most"] = max(state["most"], state["open"])
    with contextlib.suppress(threading.BrokenBarrierError):
      gate.wait()
    with lock:
      state["open"] -= 1
    return _Response("x")

  client, _ = _completing(reply)

  out = client.complete_text(
      "p",
      model="m",
      seeds=list(range(12)),
      max_tokens=8,
      temperature=0.9,
      max_in_flight=4)

  assert len(out) == 12 and state["most"] == 4


def test_the_first_completion_starts_the_server():
  client = VLLMModelClient(model_uri=MODEL)
  openai = mock.MagicMock()
  openai.with_options.return_value = openai
  openai.completions.create.return_value = _Response("x")

  def ignite():
    client._client = openai

  with mock.patch.object(client, "setup", side_effect=ignite) as setup:
    client.complete_text("p", model="m", seeds=[1], max_tokens=8, temperature=1)

  setup.assert_called_once()


@pytest.mark.parametrize(
    "flag", ["enable-lora", "lora-modules", "max-loras", "max-lora-rank"])
def test_the_adapter_flags_are_the_clients_own(flag):
  assert flag in OWNED_SERVER_FLAGS
  with pytest.raises(ValueError):
    server_flags(f"{flag}=1")


def test_a_fit_in_progress_is_not_served(tmp_path):
  store = AdapterStore(str(tmp_path))
  half = Path(store.location("orders/aaaa"))
  half.mkdir(parents=True)
  (half / "adapter_model.safetensors").write_bytes(b"half")
  served = ServedAdapters(
      store, [ServedAdapter("b5-orders-aaaa", "orders/aaaa")], max_rank=32)

  assert not (half / MANIFEST_NAME).exists()
  assert served.fitted() == []
