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
"""ADR 0056: what a model client counts and what a process samples of its
server, and that neither can hold a request up or raise into one.

Design: docs/DESIGN.md §7 Validation and the dead-letter queue
(ADR 0056).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import socket
import stat
import subprocess
import threading
import time
import types

import pytest
from sdfb_beam.handlers import serving_meter as meter_mod
from sdfb_beam.handlers.serving_meter import (
    TIMELINE_POINTS,
    Sampler,
    ServingMeter,
    counter_gain,
    histogram_gain,
    parse_samples,
    query_gpu,
    read_scrape,
    sampler_for,
    total_of,
)

GPU = {"utilisation": 91.0, "memory_used": 20_000.0, "memory_total": 23_034.0}


def _exposition(step: int, *, total: str = "_total") -> str:
  """A server's `/metrics` after ``step`` rounds of the same work."""
  return f"""# HELP vllm:prompt_tokens_total Number of prefill tokens processed.
# TYPE vllm:prompt_tokens_total counter
vllm:prompt_tokens{total}{{engine="0",model_name="/m"}} {100 * step}
vllm:generation_tokens{total}{{engine="0",model_name="/m"}} {40 * step}
vllm:generation_tokens{total}{{engine="1",model_name="/m"}} {10 * step}
vllm:kv_cache_usage_perc{{engine="0",model_name="/m"}} {0.1 * step}
vllm:num_requests_running{{engine="0",model_name="/m"}} {step}
vllm:num_requests_waiting{{engine="0",model_name="/m"}} 0
vllm:time_to_first_token_seconds_bucket{{le="0.1",model_name="/m"}} {step}
vllm:time_to_first_token_seconds_bucket{{le="1.0",model_name="/m"}} {2 * step}
vllm:time_to_first_token_seconds_bucket{{le="+Inf",model_name="/m"}} {2 * step}
vllm:time_to_first_token_seconds_sum{{model_name="/m"}} {0.5 * step}
vllm:time_to_first_token_seconds_count{{model_name="/m"}} {2 * step}
not a sample line
vllm:broken{{model_name="/m"}} not-a-number
"""


class _Server:
  """A fake `/metrics`: each read is one more round of work."""

  def __init__(self, **shape) -> None:
    self.step = 0
    self.shape = shape

  def __call__(self) -> str:
    self.step += 1
    return _exposition(self.step, **self.shape)


def _sampler(fetch=None, **kwargs) -> Sampler:
  kwargs.setdefault("gpu", lambda: dict(GPU))
  return Sampler(fetch or _Server(), **kwargs)


def _usage(prompt: int, completion: int):
  return types.SimpleNamespace(
      prompt_tokens=prompt, completion_tokens=completion)


def _free_port() -> int:
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
    probe.bind(("127.0.0.1", 0))
    return probe.getsockname()[1]


def _until(done, seconds: float = 5.0) -> bool:
  deadline = time.monotonic() + seconds
  while time.monotonic() < deadline:
    if done():
      return True
    time.sleep(0.01)
  return done()


# -- the exposition ---------------------------------------------------------


def test_a_series_is_summed_over_its_label_sets():
  samples = parse_samples(_exposition(2))

  assert total_of(samples, ("vllm:generation_tokens_total",)) == 100.0
  assert total_of(samples, ("vllm:prompt_tokens_total",)) == 200.0
  # A line that is not a sample, and a value that is not a number, are
  # skipped: the rest of the scrape is still read.
  assert "vllm:broken" not in samples


@pytest.mark.parametrize("total", ["_total", ""])
def test_a_counter_is_read_with_or_without_its_total_suffix(total):
  scrape = read_scrape(_exposition(3, total=total), at=0.0)

  assert scrape.counters["prompt_tokens"] == 300.0
  assert scrape.counters["generation_tokens"] == 150.0


def test_a_series_the_server_does_not_expose_is_absent_not_zero():
  scrape = read_scrape(_exposition(1), at=0.0)

  assert scrape.counters["preemptions"] is None
  assert scrape.histograms["queue"] is None
  assert scrape.histograms["ttft"] == {
      "sum": 0.5,
      "count": 2.0,
      "buckets": {
          "0.1": 1.0,
          "1.0": 2.0,
          "+Inf": 2.0
      },
  }


def test_a_window_is_the_difference_of_two_scrapes():
  first = read_scrape(_exposition(1), at=0.0)
  later = read_scrape(_exposition(4), at=1.0)

  assert histogram_gain(later.histograms["ttft"], first.histograms["ttft"]) == {
      "sum": 1.5,
      "count": 6.0,
      "buckets": {
          "0.1": 3.0,
          "1.0": 6.0,
          "+Inf": 6.0
      },
  }
  assert counter_gain(400.0, 100.0) == 300.0
  assert counter_gain(None, 100.0) is None


def test_a_bucket_under_the_first_observation_keeps_its_bound():
  # A quantile is interpolated between a bucket's two bounds: for the first
  # bucket that holds anything, the lower one is the bound of the empty
  # bucket under it. A row that dropped it would read that quantile from 0.
  earlier = {
      "sum": 0.0,
      "count": 0.0,
      "buckets": {
          "0.02": 0.0,
          "0.04": 0.0,
          "+Inf": 0.0
      }
  }
  later = {
      "sum": 0.12,
      "count": 4.0,
      "buckets": {
          "0.02": 0.0,
          "0.04": 4.0,
          "+Inf": 4.0
      }
  }

  gained = histogram_gain(later, earlier)

  assert gained is not None
  assert gained["buckets"] == {"0.02": 0.0, "0.04": 4.0, "+Inf": 4.0}


def test_a_server_that_started_again_gains_all_it_holds():
  before = read_scrape(_exposition(5), at=0.0)
  after = read_scrape(_exposition(1), at=1.0)

  assert counter_gain(100.0, 500.0) == 100.0
  gained = histogram_gain(after.histograms["ttft"], before.histograms["ttft"])
  assert gained is not None and gained["count"] == 2.0


# -- the sampler ------------------------------------------------------------


def test_the_first_reading_gains_nothing_and_the_next_gain_their_difference():
  sampler = _sampler(clock=lambda: 1_000.0)

  sampler.sample()
  # What the server had counted before it was first read is not this job's.
  first = sampler.drain()
  assert first is not None and first["samples"] == 1
  assert first["server_generation_tokens"] == 0.0
  assert first["histograms"]["ttft"]["count"] == 0.0

  sampler.sample()
  sampler.sample()
  row = sampler.drain()

  assert row is not None
  assert row["samples"] == 2 and row["sample_errors"] == 0
  assert row["server_prompt_tokens"] == 200.0
  assert row["server_generation_tokens"] == 100.0
  # The server exposes no preemption counter here: absent, not zero.
  assert row["server_preemptions"] is None
  assert row["histograms"]["ttft"] == {
      "sum": 1.0,
      "count": 4.0,
      "buckets": {
          "0.1": 2.0,
          "1.0": 4.0,
          "+Inf": 4.0
      },
  }
  assert row["kv_cache_peak"] == pytest.approx(0.3)
  assert row["requests_running_peak"] == 3.0
  assert row["gpu_utilisation_peak"] == 91.0
  assert row["gpu_memory_used_peak_mib"] == 20_000.0
  assert row["gpu_memory_total_mib"] == 23_034.0
  assert row["timeline"]["columns"][0] == "t"
  assert [point[1] for point in row["timeline"]["points"]] == [100.0, 150.0]
  # Drained: the next row starts from nothing.
  assert sampler.drain() is None


def test_a_timeline_that_is_full_is_halved_and_then_keeps_every_other_reading():
  sampler = _sampler()

  for _ in range(TIMELINE_POINTS + 50):
    sampler.sample()
  row = sampler.drain()

  assert row is not None
  assert row["samples"] == TIMELINE_POINTS + 50
  assert len(row["timeline"]["points"]) <= TIMELINE_POINTS
  # Every reading still counted in the gains, whatever the timeline kept.
  assert row["server_prompt_tokens"] == 100.0 * (TIMELINE_POINTS + 49)


def test_a_probe_that_keeps_failing_is_switched_off():
  calls = []

  def fetch():
    calls.append(1)
    raise TimeoutError("the server did not answer")

  sampler = _sampler(fetch)

  for _ in range(6):
    sampler.sample()
  row = sampler.drain()

  # Asked three times, then left alone; the GPU is still read.
  assert len(calls) == 3
  assert row is not None
  assert row["sample_errors"] == 3 and row["samples"] == 6
  assert row["server_generation_tokens"] is None
  assert row["histograms"] is None
  assert row["gpu_utilisation_peak"] == 91.0


def test_a_machine_without_a_gpu_tool_is_asked_once():
  asked = []

  def gpu():
    asked.append(1)

  sampler = _sampler(gpu=gpu)

  sampler.sample()
  sampler.sample()
  row = sampler.drain()

  assert len(asked) == 1
  assert row is not None and row["sample_errors"] == 0
  assert row["gpu_utilisation_peak"] is None
  assert row["gpu_memory_total_mib"] is None


def test_nothing_readable_is_no_row_but_its_errors_are_kept():

  def fail():
    raise OSError("refused")

  sampler = Sampler(fail, gpu=fail)

  sampler.sample()

  assert sampler.drain() == {"sample_errors": 2}
  assert sampler.drain() is None


def test_a_scrape_that_does_not_answer_times_out(monkeypatch):
  monkeypatch.setattr(meter_mod, "_SCRAPE_TIMEOUT_S", 0.2)
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as silent:
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    url = f"http://127.0.0.1:{silent.getsockname()[1]}/metrics"
    sampler = Sampler(lambda: meter_mod._fetch(url), gpu=lambda: None)

    started = time.monotonic()
    sampler.sample()

  assert time.monotonic() - started < 3.0
  assert sampler.drain() == {"sample_errors": 1}


def _tool(tmp_path, body: str) -> str:
  path = tmp_path / "nvidia-smi"
  path.write_text(f"#!/bin/sh\n{body}\n")
  path.chmod(path.stat().st_mode | stat.S_IEXEC)
  return str(path)


def test_the_gpu_is_read_from_its_own_tool(tmp_path, monkeypatch):
  tool = _tool(tmp_path, "echo '87, 20123, 23034'\necho '0, 0, 23034'")
  monkeypatch.setattr(meter_mod.shutil, "which", lambda name: tool)

  assert query_gpu() == {
      "utilisation": 87.0,
      "memory_used": 20_123.0,
      "memory_total": 23_034.0,
  }

  monkeypatch.setattr(meter_mod.shutil, "which", lambda name: None)
  assert query_gpu() is None


def test_a_gpu_tool_that_hangs_is_ended(tmp_path, monkeypatch):
  tool = _tool(tmp_path, "exec sleep 30")
  monkeypatch.setattr(meter_mod.shutil, "which", lambda name: tool)

  started = time.monotonic()
  with pytest.raises(subprocess.TimeoutExpired):
    query_gpu(timeout=0.2)

  assert time.monotonic() - started < 5.0


def test_the_sampler_runs_while_requests_are_in_flight_and_then_ends():
  sampler = _sampler(period_s=0.1)

  sampler.enter()
  assert _until(lambda: sampler._sampled.samples >= 2)
  thread = sampler._thread
  assert thread is not None and thread.daemon
  # A second batch starts no second thread.
  sampler.enter()
  assert sampler._thread is thread
  sampler.leave()
  sampler.leave()

  # No request in flight for three periods: the thread ends by itself.
  assert _until(lambda: sampler._thread is None)
  assert not thread.is_alive()
  # And the next batch starts one again.
  sampler.enter()
  assert _until(lambda: sampler._thread is not None)
  sampler.leave()
  sampler.stop()


def test_the_end_of_a_bundle_waits_for_one_closing_reading():
  server = _Server()
  asked_gpu = []

  def gpu():
    asked_gpu.append(1)
    return dict(GPU)

  # A period no test waits for: every reading but the first is asked for.
  sampler = Sampler(server, period_s=600.0, gpu=gpu)
  meter = ServingMeter(sampler)

  meter.begin()
  assert _until(lambda: server.step == 1)
  meter.end([(0.5, _usage(10, 5))])
  row = meter.drain()

  # The server was read again before the row was: what the bundle's last
  # requests did is in its own row, not in the one after.
  assert server.step == 2
  assert row is not None and row["samples"] == 2
  assert row["server_generation_tokens"] == 50.0
  # The GPU is read once a period, however many bundles end in it.
  assert len(asked_gpu) == 1
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_a_busy_process_is_not_held_at_the_end_of_a_bundle():
  server = _Server()
  sampler = Sampler(server, period_s=600.0, gpu=lambda: None)
  ending, other = ServingMeter(sampler), ServingMeter(sampler)

  ending.begin()
  other.begin()
  assert _until(lambda: server.step == 1)
  ending.end([(0.5, None)])
  started = time.monotonic()
  row = ending.drain()

  # Another thread's requests are in flight: the periodic readings go on,
  # and this bundle's end asks for none and waits for none.
  assert time.monotonic() - started < 0.1
  assert server.step == 1
  assert row is not None and row["requests"] == 1
  other.end([(0.5, None)])
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_a_server_that_does_not_answer_holds_a_bundles_end_a_moment_only():
  release = threading.Event()
  calls = []

  def fetch():
    calls.append(1)
    if len(calls) > 1:
      release.wait(10)  # the closing reading hangs
    return _exposition(len(calls))

  sampler = Sampler(fetch, period_s=600.0, gpu=lambda: None)
  meter = ServingMeter(sampler)

  meter.begin()
  assert _until(lambda: len(calls) == 1)
  meter.end([(0.5, None)])
  started = time.monotonic()
  row = meter.drain()
  waited = time.monotonic() - started

  # A quarter of a second, not the scrape's own timeout; the row is the
  # client's counts and the one reading there was.
  assert meter_mod.SETTLE_S <= waited < meter_mod.SETTLE_S + 0.5
  assert row is not None and row["requests"] == 1 and row["samples"] == 1
  release.set()
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_a_bundle_that_asked_nothing_asks_for_no_reading():
  server = _Server()
  sampler = Sampler(server, period_s=600.0, gpu=lambda: None)
  meter = ServingMeter(sampler)

  sampler.enter()
  assert _until(lambda: server.step == 1)
  sampler.leave()
  meter.drain()

  assert server.step == 1
  # Nor does a process that is not its machine's sampler, or whose server
  # is no longer read: there is nothing to wait for.
  idle = Sampler(server, period_s=600.0, gpu=lambda: None)
  started = time.monotonic()
  idle.settle()
  assert time.monotonic() - started < 0.1
  sampler._scrape.off = True
  started = time.monotonic()
  sampler.settle()
  assert time.monotonic() - started < 0.1
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_one_process_of_a_machine_samples_its_server():
  port = _free_port()
  holder = _sampler(period_s=0.1, lock=("127.0.0.1", port))
  other = _sampler(period_s=0.1, lock=("127.0.0.1", port))

  holder.enter()
  assert _until(lambda: holder._sampled.samples >= 1)
  other.enter()
  assert _until(lambda: other._thread is None and other._ask_again_at > 0)

  # The other process counted its requests and sampled nothing, and does
  # not ask again on its next batch.
  assert other.drain() is None
  other.enter()
  assert other._thread is None
  other.leave()
  other.leave()
  holder.leave()
  holder.stop()
  other.stop()
  assert _until(lambda: holder._thread is None)

  # Released with its thread: the port is free for the next sampler.
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
    probe.bind(("127.0.0.1", port))


def test_a_sampler_that_raises_ends_quietly_and_frees_its_port(monkeypatch):
  port = _free_port()
  sampler = _sampler(period_s=0.1, lock=("127.0.0.1", port))
  monkeypatch.setattr(sampler, "sample", lambda:
                      (_ for _ in ()).throw(RuntimeError("no")))

  sampler.enter()

  assert _until(lambda: sampler._thread is None)
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
    probe.bind(("127.0.0.1", port))
  sampler.leave()


def test_a_process_has_one_sampler_per_server():
  meter_mod._reset_samplers()
  try:
    first = sampler_for("http://127.0.0.1:8000/metrics", period_s=15.0)

    assert first is not None and first.period_s == 15.0
    assert sampler_for("http://127.0.0.1:8000/metrics", period_s=15.0) is first
    assert sampler_for(
        "http://127.0.0.1:8001/metrics", period_s=15.0) is not first
    # 0 samples nothing: no sampler, so no thread.
    assert sampler_for("http://127.0.0.1:8002/metrics", period_s=0) is None
  finally:
    meter_mod._reset_samplers()


# -- the meter --------------------------------------------------------------


def test_a_meter_counts_its_requests_and_what_their_answers_report():
  now = iter([10.0, 12.5, 20.0, 21.0])
  meter = ServingMeter(clock=lambda: next(now))

  meter.begin()
  meter.end([(0.4, _usage(100, 30)), (1.1, _usage(100, 50)), (0.2, None)],
            failures=1)
  meter.begin()
  meter.end([(0.3, None)])
  row = meter.drain()

  assert row is not None
  assert row["requests"] == 4 and row["request_failures"] == 1
  assert row["request_seconds_sum"] == 2.0
  assert row["request_seconds_max"] == 1.1
  assert row["prompt_tokens"] == 200 and row["completion_tokens"] == 80
  # One request failed; one was answered with no `usage`.
  assert row["usage_missing"] == 1
  assert row["window_start"] == 10.0 and row["window_end"] == 21.0
  assert row["sampler"] is False and "samples" not in row
  assert isinstance(row["worker"], str) and isinstance(row["process"], int)


def test_a_meter_with_nothing_to_say_gives_no_row():
  meter = ServingMeter()

  assert meter.drain() is None
  meter.begin()
  meter.end([(0.1, None)])
  assert meter.drain() is not None
  assert meter.drain() is None


def test_the_clients_of_a_process_share_its_servers_readings():
  sampler = _sampler(period_s=600.0)
  orders = ServingMeter(sampler)
  users = ServingMeter(sampler)

  for meter in (orders, users):
    meter.begin()
  assert _until(lambda: sampler._sampled.samples >= 1)
  for meter in (orders, users):
    meter.end([(0.5, _usage(10, 5))])
  first = orders.drain()
  second = users.drain()

  # The server's counters are the machine's: whichever client is drained
  # first reports them, and summing the rows counts them once.
  assert first is not None and first["sampler"] is True
  assert first["server_generation_tokens"] == 50.0
  assert second is not None and second["sampler"] is True
  # What the second client's closing reading added, and no more.
  assert second["server_generation_tokens"] == 50.0
  assert first["completion_tokens"] == second["completion_tokens"] == 5
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_a_meter_tells_its_sampler_when_requests_are_in_flight():
  sampler = _sampler(period_s=0.1)
  meter = ServingMeter(sampler)

  meter.begin()
  assert sampler._in_flight == 1
  assert _until(lambda: sampler._sampled.samples >= 1)
  meter.end([(0.1, None)])

  assert sampler._in_flight == 0
  sampler.stop()
  assert _until(lambda: sampler._thread is None)


def test_counting_holds_under_many_threads():
  meter = ServingMeter()

  def batch():
    for _ in range(200):
      meter.begin()
      meter.end([(0.001, _usage(1, 2))])

  threads = [threading.Thread(target=batch) for _ in range(8)]
  for thread in threads:
    thread.start()
  for thread in threads:
    thread.join()
  row = meter.drain()

  assert row is not None
  assert row["requests"] == 1_600
  assert row["prompt_tokens"] == 1_600 and row["completion_tokens"] == 3_200
