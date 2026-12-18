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
"""A generation bundle ends with its `serving_telemetry` row (ADR 0056):
what the engine's model client counted and what the engine drew, read from
memory, on an output of its own, and never at the bundle's expense.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=missing-class-docstring,protected-access,redefined-outer-name,unused-argument

from __future__ import annotations

import logging
from typing import ClassVar

import apache_beam as beam
import pytest
from apache_beam.utils.windowed_value import WindowedValue
from sdfb_beam.dofns import generate as generate_mod
from sdfb_beam.dofns.generate import GenerateRecordsDoFn
from sdfb_beam.dofns.telemetry import SERVING_TAG
from sdfb_core.config.model import DEFAULT_CONFIG
from sdfb_core.engines import GenerationContext
from sdfb_core.telemetry import SERVING_TELEMETRY_COLUMNS, TelemetryIdentity

_IDENTITY = TelemetryIdentity(
    run_id="run-1",
    engine="b5_nemo_safe_synthesizer",
    landing_table="p.land.t",
    model_uri="gs://b/models/m/v1/",
    launch_run_id="launch-1",
    job_name="job-name",
    config_digest="digest")


class _Record:

  def model_dump(self, mode: str = "python") -> dict:
    return {"i": 1}


class _Client:
  """A model client that counts, as the vLLM client does."""

  def __init__(self, name: str = "client") -> None:
    self.name = name
    self.metered: list[float] = []
    self.requests = 0
    self.fail_meter = False
    self.fail_drain = False

  def meter_requests(self, sample_seconds: float) -> None:
    if self.fail_meter:
      raise OSError("no port")
    self.metered.append(sample_seconds)

  def drain_telemetry(self) -> dict | None:
    if self.fail_drain:
      raise RuntimeError("no")
    if not self.requests:
      return None
    counted, self.requests = self.requests, 0
    return {
        "requests": counted,
        "completion_tokens": 10 * counted,
        "window_start": 1_797_552_000.0,
        "window_end": 1_797_552_030.0,
        "sampler": False,
        "server": {
            "client": self.name
        },
    }

  def teardown(self) -> None:
    pass


class _Engine:
  """An engine that asks its client once a batch, and says what it drew."""

  metered_at_setup: ClassVar[list[bool]] = []

  def __init__(self) -> None:
    self.client = None
    self.drawn = 0

  def setup(self, model_client, ctx) -> None:
    self.client = model_client
    # The client counts before the engine asks its first request.
    type(self).metered_at_setup.append(
        bool(getattr(model_client, "metered", ())))

  def generate_batch(self, n, cfg):
    self.client.requests += 1
    self.drawn += n
    return [_Record() for _ in range(n)]

  def drain_sampling(self) -> dict | None:
    if not self.drawn:
      return None
    drawn, self.drawn = self.drawn, 0
    return {
        "rows_requested": drawn,
        "rows_valid": drawn,
        "adapter_key": "key-1",
        "rejection_reasons": {}
    }

  def teardown(self) -> None:
    pass


class _Silent(_Engine):
  """An engine that has nothing to say about its sampling, like b1_rag."""

  drain_sampling = None


@pytest.fixture
def engine(monkeypatch):
  _Engine.metered_at_setup = []
  monkeypatch.setattr(generate_mod, "get_engine", lambda _name: _Engine)
  monkeypatch.setattr(
      generate_mod, "worker_columns", lambda identity: {
          "job_id": "job-1",
          "generator_version": "0.0.0-test"
      })
  generate_mod._reset_engine_registry()
  yield _Engine
  generate_mod._reset_engine_registry()


def _dofn(schema, client=None, telemetry=_IDENTITY) -> GenerateRecordsDoFn:
  return GenerateRecordsDoFn(
      engine_name="b5_nemo_safe_synthesizer",
      model_client=client or _Client(),
      ctx=GenerationContext(
          table_schema=schema,
          embedder_uri="",
          pipeline_run_id="run-1",
          landing_table="p.land.t",
          reference_digest="d1"),
      telemetry=telemetry,
  )


def _bundle(dofn, *sizes) -> list:
  dofn.start_bundle()
  for batch_id, n in enumerate(sizes):
    assert len(list(dofn.process({"n": n, "batch_id": batch_id}))) == n
  return list(dofn.finish_bundle() or ())


def test_a_bundle_ends_with_one_row_on_its_own_output(engine, customers_schema):
  dofn = _dofn(customers_schema)
  dofn.setup()

  (out,) = _bundle(dofn, 3, 2)

  assert isinstance(out, beam.pvalue.TaggedOutput) and out.tag == SERVING_TAG
  assert isinstance(out.value, WindowedValue)
  row = out.value.value
  assert list(row) == list(SERVING_TELEMETRY_COLUMNS)
  assert (row["run_id"], row["launch_run_id"]) == ("run-1", "launch-1")
  assert (row["job_id"], row["job_name"]) == ("job-1", "job-name")
  assert row["engine"] == "b5_nemo_safe_synthesizer"
  assert row["landing_table"] == "p.land.t"
  assert row["generator_version"] == "0.0.0-test"
  # Two batches, one request each; five rows asked of the model.
  assert (row["requests"], row["completion_tokens"]) == (2, 20)
  assert (row["rows_requested"], row["rows_valid"]) == (5, 5)
  assert row["adapter_key"] == "key-1"
  assert row["window_end"] == "2026-12-18T00:00:30+00:00"
  assert row["server"] == '{"client":"client"}'
  # The bundle as its batch milestones name it.
  assert row["attempt"] == dofn._attempt()


def test_each_bundle_reports_what_it_gained_and_no_more(engine,
                                                        customers_schema):
  dofn = _dofn(customers_schema)
  dofn.setup()

  first = _bundle(dofn, 4)[0].value.value
  second = _bundle(dofn, 1, 1, 1)[0].value.value

  assert (first["requests"], first["rows_requested"]) == (1, 4)
  assert (second["requests"], second["rows_requested"]) == (3, 3)
  assert first["attempt"] != second["attempt"]
  # A bundle that asked the model nothing has no row.
  assert not _bundle(dofn)


def test_a_job_that_records_nothing_counts_nothing_and_emits_nothing(
    engine, customers_schema):
  client = _Client()
  dofn = _dofn(customers_schema, client, telemetry=None)
  dofn.setup()

  assert not _bundle(dofn, 3)
  assert not client.metered
  assert engine.metered_at_setup == [False]


def test_the_client_counts_before_the_engine_asks_its_first_request(
    engine, customers_schema):
  client = _Client()
  dofn = _dofn(customers_schema, client)

  dofn.setup()

  assert engine.metered_at_setup == [True]
  # serving.telemetry_sample_seconds, as the launch's config holds it.
  assert client.metered == [DEFAULT_CONFIG.serving.telemetry_sample_seconds]


def test_a_row_holds_the_shared_engines_requests_not_an_idle_copys(
    engine, customers_schema):
  builder, sibling = _Client("builder"), _Client("sibling")
  first = _dofn(customers_schema, builder)
  second = _dofn(customers_schema, sibling)
  first.setup()
  second.setup()
  assert first._engine is second._engine

  # The sibling's bundle generates through the engine the first one built:
  # its requests are the builder's client's.
  (out,) = _bundle(second, 2)

  row = out.value.value
  assert row["requests"] == 1 and row["server"] == '{"client":"builder"}'
  assert not _bundle(first)


def test_a_row_that_cannot_be_read_costs_a_warning_and_not_the_bundle(
    engine, customers_schema, caplog):
  client = _Client()
  client.fail_drain = True
  dofn = _dofn(customers_schema, client)
  dofn.setup()

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    out = _bundle(dofn, 3)

  assert not out
  assert "telemetry_error" in caplog.text and "serving_row" in caplog.text


def test_a_client_that_cannot_count_stops_nothing(engine, customers_schema,
                                                  caplog):
  client = _Client()
  client.fail_meter = True
  dofn = _dofn(customers_schema, client)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    dofn.setup()
    (out,) = _bundle(dofn, 2)

  assert "telemetry_error" in caplog.text and "serving_meter" in caplog.text
  # The engine was built and generated; the row holds what it drew.
  assert out.value.value["rows_requested"] == 2


def test_a_client_and_an_engine_with_nothing_to_say_give_no_row(
    monkeypatch, engine, customers_schema):
  monkeypatch.setattr(generate_mod, "get_engine", lambda _name: _Silent)

  class _Plain:
    """A client that counts nothing, like one of before ADR 0056."""
    requests = 0

    def teardown(self) -> None:
      pass

  dofn = _dofn(customers_schema, _Plain())
  dofn.setup()

  assert not _bundle(dofn, 2)
