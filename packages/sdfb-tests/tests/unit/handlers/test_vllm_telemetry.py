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
"""ADR 0056: the model clients count their requests when a job records
them, and only then; what they count never changes what a request returns.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import pickle
import types
from unittest import mock

import pytest
from sdfb_beam.handlers import serving_meter as meter_mod
from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_beam.handlers.serving_meter import SAMPLER_PORT_OFFSET
from sdfb_beam.handlers.vllm_client import VLLMModelClient
from sdfb_beam.handlers.vllm_local_client import VLLMLocalModelClient
from sdfb_core.engines.base import FINISH_ERROR, Completion

MODEL = "gs://bucket/synthetic/models/smollm3/3b/v1/"


@pytest.fixture(autouse=True)
def _own_samplers():
  """A process keeps one sampler per server: each test starts with none."""
  meter_mod._reset_samplers()
  yield
  meter_mod._reset_samplers()


def _usage(prompt: int, completion: int):
  return types.SimpleNamespace(
      prompt_tokens=prompt, completion_tokens=completion)


def _response(text: str = "{}", usage=None):
  choice = types.SimpleNamespace(
      text=text,
      finish_reason="stop",
      message=types.SimpleNamespace(content=text))
  response = types.SimpleNamespace(choices=[choice])
  if usage is not None:
    response.usage = usage
  return response


def _client(reply, **kwargs) -> VLLMModelClient:
  client = VLLMModelClient(model_uri=MODEL, **kwargs)
  openai = mock.MagicMock()
  openai.with_options.return_value = openai
  openai.completions.create.side_effect = reply
  openai.chat.completions.create.side_effect = reply
  client._client = openai
  return client


def _complete(client, seeds):
  return client.complete_text(
      "[INST] rows [/INST]",
      model="b5-orders-aaaa",
      seeds=seeds,
      max_tokens=64,
      temperature=0.9)


def test_a_client_counts_nothing_until_it_is_asked_to():
  client = _client(lambda **request: _response("row", _usage(40, 12)))

  out = _complete(client, [1, 2])

  assert out == [Completion("row", "stop"), Completion("row", "stop")]
  assert client._meter is None
  assert client.drain_telemetry() is None


def test_the_client_a_launcher_sends_to_a_worker_holds_no_meter():
  client = VLLMModelClient(model_uri=MODEL, cross_process=True)

  # A meter holds a lock: it is made on the worker (`meter_requests`),
  # after the client has travelled.
  copy = pickle.loads(pickle.dumps(client))

  assert copy._meter is None and copy.cross_process


def test_completions_are_counted_with_what_their_answers_report():
  client = _client(lambda **request: _response("row", _usage(40, 12)))
  client.meter_requests(0)

  out = _complete(client, [1, 2, 3])
  row = client.drain_telemetry()

  # What a request returns is what it returned before it was counted.
  assert out == [Completion("row", "stop")] * 3
  assert row is not None
  assert (row["requests"], row["request_failures"]) == (3, 0)
  assert (row["prompt_tokens"], row["completion_tokens"]) == (120, 36)
  assert row["usage_missing"] == 0
  assert row["request_seconds_max"] <= row["request_seconds_sum"]
  assert row["window_start"] <= row["window_end"]
  # 0 seconds: nothing reads the server, so the row holds no reading.
  assert row["sampler"] is False and "histograms" not in row
  assert client.drain_telemetry() is None


def test_an_answer_with_no_usage_is_said_and_not_guessed():
  client = _client(lambda **request: _response("row"))
  client.meter_requests(0)

  _complete(client, [1, 2])
  row = client.drain_telemetry()

  assert row is not None
  assert (row["requests"], row["usage_missing"]) == (2, 2)
  assert (row["prompt_tokens"], row["completion_tokens"]) == (0, 0)


def test_a_lost_request_is_counted_as_lost():

  def reply(**request):
    if request["seed"] == 2:
      raise ConnectionError("reset")
    return _response("row", _usage(40, 12))

  client = _client(reply)
  client.meter_requests(0)

  out = _complete(client, [1, 2, 3])
  row = client.drain_telemetry()

  assert out[1] == Completion("", FINISH_ERROR)
  assert row is not None
  assert (row["requests"], row["request_failures"]) == (3, 1)
  # The lost one has no usage to miss.
  assert row["usage_missing"] == 0
  assert row["completion_tokens"] == 24


def test_a_server_that_is_not_there_raises_as_before_and_is_counted():

  def reply(**request):
    raise ConnectionError("refused")

  client = _client(reply)
  client.meter_requests(0)

  with pytest.raises(ConnectionError):
    _complete(client, [1, 2])
  row = client.drain_telemetry()

  assert row is not None
  assert (row["requests"], row["request_failures"]) == (2, 2)


def test_a_json_request_is_counted_too():
  client = _client(lambda **request: _response('{"a": 1}', _usage(300, 20)))
  client.meter_requests(0)

  out = client.generate_json("prompt", {"type": "object"})
  row = client.drain_telemetry()

  assert out == [{"a": 1}]
  assert row is not None
  assert (row["requests"], row["prompt_tokens"]) == (1, 300)
  assert row["completion_tokens"] == 20


def test_a_json_request_that_fails_raises_as_before_and_is_counted():

  def reply(**request):
    raise TimeoutError("no answer")

  client = _client(reply)
  client.meter_requests(0)

  with pytest.raises(TimeoutError):
    client.generate_json("prompt", {"type": "object"})
  row = client.drain_telemetry()

  assert row is not None
  assert (row["requests"], row["request_failures"]) == (1, 1)


def test_a_row_says_what_the_client_knows_of_its_server():
  client = _client(
      lambda **request: _response("row"),
      vllm_server_kwargs={
          "dtype": "bfloat16",
          "max-model-len": "8192"
      },
      server_flags={"language-model-only": True})
  client.served_context = 8192
  client._ready_seconds = 71.5
  client.meter_requests(0)

  _complete(client, [1])
  row = client.drain_telemetry()

  assert row is not None
  assert row["server"] == {
      "vllm": row["server"]["vllm"],
      "dtype": "bfloat16",
      "max_model_len": 8192,
      "gpu_memory_utilization": None,
      "flags": ["language-model-only"],
      "adapters": 0,
      "cross_process": False,
      "ready_seconds": 71.5,
  }


def test_the_clients_of_a_process_share_one_sampler_of_their_server():
  orders = VLLMModelClient(model_uri=MODEL)
  users = VLLMModelClient(model_uri=MODEL)
  elsewhere = VLLMModelClient(model_uri=MODEL, port=8100)

  for client in (orders, users, elsewhere):
    client.meter_requests(15)
    # Idempotent: every DoFn of a table asks.
    meter = client._meter
    client.meter_requests(15)
    assert client._meter is meter

  assert orders._meter is not users._meter
  assert orders._meter._sampler is users._meter._sampler
  assert elsewhere._meter._sampler is not orders._meter._sampler
  # One SDK process on the machine: nothing to share the server with, so
  # no port is taken.
  assert orders._meter._sampler._port is None
  assert orders._meter._sampler.period_s == 15


def test_processes_that_share_a_worker_take_a_port_to_choose_their_sampler():
  client = VLLMModelClient(model_uri=MODEL, cross_process=True, port=8200)

  client.meter_requests(15)

  port = client._meter._sampler._port
  assert port is not None
  assert port._address == ("127.0.0.1", 8200 + SAMPLER_PORT_OFFSET)
  # Not the spawn lock's port: a sampler must never hold a server's start.
  assert port._address[1] != client.spawn_lock_port


def test_no_period_reads_no_server_and_starts_no_thread():
  client = _client(lambda **request: _response("row", _usage(4, 2)))

  client.meter_requests(0)
  _complete(client, [1])

  assert client._meter._sampler is None
  assert not meter_mod._SAMPLERS


def test_the_local_client_counts_as_the_production_one():
  client = VLLMLocalModelClient(model_uri="models/m/v1")
  openai = mock.MagicMock()
  openai.with_options.return_value = openai
  openai.completions.create.side_effect = lambda **request: _response(
      "row", _usage(7, 3))
  client._client = openai
  client.meter_requests(0)

  _complete(client, [1, 2])
  row = client.drain_telemetry()

  assert row is not None
  assert (row["requests"], row["completion_tokens"]) == (2, 6)
  assert row["server"]["gpu_memory_utilization"] == "0.7"


def test_the_fake_counts_the_same_calls_the_same_way():
  first = FakeModelClient(reference_pool=[{"status": "open"}])
  second = FakeModelClient(reference_pool=[{"status": "open"}])
  rows = []
  for fake in (first, second):
    assert fake.drain_telemetry() is None
    fake.meter_requests(15)
    fake.complete_text(
        '"status":<unk> rows',
        model="m",
        seeds=[1, 2],
        max_tokens=8,
        temperature=1.0)
    rows.append(fake.drain_telemetry())

  assert rows[0] is not None and rows[1] is not None
  for key in ("requests", "prompt_tokens", "completion_tokens", "sampler",
              "server"):
    assert rows[0][key] == rows[1][key], key
  assert rows[0]["requests"] == 2 and rows[0]["completion_tokens"] > 0
  assert rows[0]["server"] == {"fake": True}
  # A fake that was never asked to count travels as it always did.
  pickle.loads(pickle.dumps(FakeModelClient(reference_pool=[{}])))
