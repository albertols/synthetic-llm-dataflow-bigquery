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
"""What a model client counts about its requests and what a process samples
about its model server, for the job's `serving_telemetry` rows (ADR 0056).

Two halves, kept apart because they cost differently and belong to
different things:

    ServingMeter   one per model client, so per table. Counted on the
                   request path: how many requests, how long each took, the
                   tokens the response's own `usage` reports. An addition
                   under a lock per batch of requests.
    Sampler        one per process and server. Read on a thread of its own,
                   never the request path: the server's `/metrics` and the
                   GPU's `nvidia-smi`, once a period while requests are in
                   flight, and the server once more at the end of a bundle
                   whose process has nothing else in flight (`settle`), so
                   the bundle's row holds what the bundle did. One process
                   per machine samples (a loopback port is the lock): the
                   server's counters are the machine's, and N processes
                   scraping would report N copies.

vLLM's counters and histograms are cumulative since the server started, so
a window is the difference of two scrapes and nothing is kept per request.
`drain` returns what was gained since the previous drain and starts again:
every number in a row is a gain, so a reader sums rows and takes the
maximum of the peaks.

Nothing here raises into a caller. A probe has a timeout, a probe that keeps
failing is switched off, and a sample that fails is counted. The one wait a
caller can meet is `settle`'s: a quarter of a second at most, at the end of
a bundle, and only in a process with no request in flight.

Design: docs/DESIGN.md §3 Serving; §6 Throughput;
§7 Validation and the dead-letter queue
(ADR 0034, 0055, 0056).
"""

from __future__ import annotations

import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.request import urlopen

# name{labels} value [timestamp]; the labels may hold any character.
_SAMPLE = re.compile(r"^([A-Za-z_:][A-Za-z0-9_:]*)(?:\{(.*)\})?\s+(\S+)"
                     r"(?:\s+-?\d+)?\s*$")
_LABEL = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:[^"\\]|\\.)*)"')

# What is read from a scrape, each under every name a vLLM release has
# exposed it as: a counter with and without `_total`, the KV cache and the
# time between tokens under their older names. A series no name matches is
# absent, never an error: the image a launch runs may hold another release
# than this repository's lock (ADR 0055).
GAUGES: Mapping[str, tuple[str, ...]] = {
    "kv_cache": ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc"),
    "running": ("vllm:num_requests_running",),
    "waiting": ("vllm:num_requests_waiting",),
}
COUNTERS: Mapping[str, tuple[str, ...]] = {
    "prompt_tokens": ("vllm:prompt_tokens_total", "vllm:prompt_tokens"),
    "generation_tokens":
        ("vllm:generation_tokens_total", "vllm:generation_tokens"),
    "preemptions": ("vllm:num_preemptions_total", "vllm:num_preemptions"),
}
HISTOGRAMS: Mapping[str, tuple[str, ...]] = {
    "ttft": ("vllm:time_to_first_token_seconds",),
    "inter_token": ("vllm:inter_token_latency_seconds",
                    "vllm:time_per_output_token_seconds"),
    "per_output_token": ("vllm:request_time_per_output_token_seconds",),
    "e2e": ("vllm:e2e_request_latency_seconds",),
    "queue": ("vllm:request_queue_time_seconds",),
    "prefill": ("vllm:request_prefill_time_seconds",),
    "decode": ("vllm:request_decode_time_seconds",),
}
# What a timeline point holds, in order. The two token totals are the
# server's own cumulative counters: a rate is the difference of two points.
TIMELINE_COLUMNS: tuple[str, ...] = (
    "t",
    "generation_tokens",
    "prompt_tokens",
    "kv_cache",
    "running",
    "waiting",
    "gpu_utilisation",
    "gpu_memory_used_mib",
)

DEFAULT_PERIOD_S = 15.0
# The sampler's port is this far above the server's: +1 is the spawn lock,
# +3 the fit lock of a server on 8000.
SAMPLER_PORT_OFFSET = 4
TIMELINE_POINTS = 300
_SCRAPE_TIMEOUT_S = 2.0
_GPU_TIMEOUT_S = 3.0
# A probe that failed this many times in a row is not asked again.
_PROBE_FAILURES = 3
# The sampler ends after this many periods with no request in flight.
_IDLE_PERIODS = 3
# The longest a bundle's end waits for the server's closing reading. A local
# scrape answers in milliseconds; a server that does not is read at the next
# period instead, and its gain is in the row after.
SETTLE_S = 0.25
_GPU_QUERY = ("--query-gpu=utilization.gpu,memory.used,memory.total",
              "--format=csv,noheader,nounits")

Samples = Mapping[str, list[tuple[dict[str, str], float]]]


def parse_samples(text: str) -> dict[str, list[tuple[dict[str, str], float]]]:
  """A Prometheus exposition as {series name: [(labels, value), ...]}.
    Comment lines and lines that are not a sample are skipped."""
  samples: dict[str, list[tuple[dict[str, str], float]]] = {}
  for line in text.splitlines():
    if not line or line.startswith("#"):
      continue
    match = _SAMPLE.match(line)
    if match is None:
      continue
    name, labels, raw = match.groups()
    try:
      value = float(raw)
    except ValueError:
      continue
    samples.setdefault(name, []).append((dict(_LABEL.findall(labels or
                                                             "")), value))
  return samples


def total_of(samples: Samples, names: tuple[str, ...]) -> float | None:
  """The series under the first of ``names`` a scrape holds, summed over
    its label sets; None when it holds none of them."""
  for name in names:
    if name in samples:
      values = [value for _, value in samples[name] if math.isfinite(value)]
      return sum(values) if values else None
  return None


def histogram_of(samples: Samples, names: tuple[str,
                                                ...]) -> dict[str, Any] | None:
  """A histogram under the first of ``names`` a scrape holds: its sum, its
    count and its cumulative buckets by upper bound, summed over every
    label set. None when the scrape holds none of them."""
  for name in names:
    buckets = samples.get(f"{name}_bucket")
    if buckets is None:
      continue
    by_bound: dict[str, float] = {}
    for labels, value in buckets:
      bound = labels.get("le")
      if bound is not None and math.isfinite(value):
        by_bound[bound] = by_bound.get(bound, 0.0) + value
    return {
        "sum": total_of(samples, (f"{name}_sum",)) or 0.0,
        "count": total_of(samples, (f"{name}_count",)) or 0.0,
        "buckets": by_bound,
    }
  return None


@dataclass(frozen=True)
class Scrape:
  """One reading of the server's `/metrics`."""

  at: float
  gauges: Mapping[str, float | None]
  counters: Mapping[str, float | None]
  histograms: Mapping[str, Mapping[str, Any] | None]


def read_scrape(text: str, at: float) -> Scrape:
  """The series this module reads, from one exposition."""
  samples = parse_samples(text)
  return Scrape(
      at=at,
      gauges={
          key: total_of(samples, names) for key, names in GAUGES.items()
      },
      counters={
          key: total_of(samples, names) for key, names in COUNTERS.items()
      },
      histograms={
          key: histogram_of(samples, names) for key, names in HISTOGRAMS.items()
      })


def counter_gain(later: float | None, earlier: float | None) -> float | None:
  """What a cumulative value gained between two scrapes; None when the
    later one does not hold it. A value that went down is a server that
    started again: everything it holds is the gain."""
  if later is None:
    return None
  if earlier is None or later < earlier:
    return later
  return later - earlier


def histogram_gain(later: Mapping[str, Any] | None,
                   earlier: Mapping[str, Any] | None) -> dict[str, Any] | None:
  """The observations a histogram gained between two scrapes: sum, count
    and every cumulative bucket, the empty ones included. A reader
    interpolates a quantile between a bucket's two bounds, and the lower
    bound of the first bucket that holds anything is the bound of the empty
    one under it."""
  if later is None:
    return None
  earlier = earlier or {}
  if float(later["count"]) < float(earlier.get("count", 0.0)):
    earlier = {}  # the server started again
  before = earlier.get("buckets", {})
  return {
      "sum": float(later["sum"]) - float(earlier.get("sum", 0.0)),
      "count": float(later["count"]) - float(earlier.get("count", 0.0)),
      "buckets": {
          bound: count - float(before.get(bound, 0.0))
          for bound, count in later["buckets"].items()
      },
  }


def query_gpu(timeout: float = _GPU_TIMEOUT_S) -> dict[str, float] | None:
  """The first GPU's utilisation (percent) and memory (MiB) as `nvidia-smi`
    reports them; None on a machine without it. A query that does not
    answer in ``timeout`` is ended and raises."""
  tool = shutil.which("nvidia-smi")
  if tool is None:
    return None
  with subprocess.Popen([tool, *_GPU_QUERY],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True) as process:
    try:
      out, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
      process.kill()
      raise
  first = out.strip().splitlines()[0]
  utilisation, used, total = (float(part) for part in first.split(","))
  return {
      "utilisation": utilisation,
      "memory_used": used,
      "memory_total": total
  }


def _fetch(url: str) -> str:
  with urlopen(url, timeout=_SCRAPE_TIMEOUT_S) as response:
    return response.read().decode("utf-8", "replace")


class _Probe:
  """A reading that may fail: switched off after `_PROBE_FAILURES` in a
    row, or at once when it answers that there is nothing to read."""

  def __init__(self, read: Callable[[], Any]) -> None:
    self._read = read
    self._failures = 0
    self.off = False

  def __call__(self) -> tuple[Any, bool]:
    """(the reading or None, whether the probe failed)."""
    if self.off:
      return None, False
    try:
      reading = self._read()
    except Exception:  # pylint: disable=broad-exception-caught  # a probe never raises into the sampler
      self._failures += 1
      self.off = self._failures >= _PROBE_FAILURES
      return None, True
    self._failures = 0
    if reading is None:
      self.off = True
    return reading, False


class _PortLock:
  """One holder per machine: a loopback port bound for as long as it is
    held. The SDK processes of a worker share a loopback, not a filesystem
    (ADR 0034)."""

  def __init__(self, host: str, port: int) -> None:
    self._address = (host, port)
    self._socket: socket.socket | None = None

  def try_acquire(self) -> bool:
    if self._socket is not None:
      return True
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
      held.bind(self._address)
      held.listen(1)
    except OSError:
      held.close()
      return False
    self._socket = held
    return True

  def release(self) -> None:
    held, self._socket = self._socket, None
    if held is not None:
      held.close()


@dataclass
class _Sampled:
  """What the sampler gained since the last drain."""

  samples: int = 0
  errors: int = 0
  counters: dict[str, float] = field(default_factory=dict)
  histograms: dict[str, dict[str, Any]] = field(default_factory=dict)
  peaks: dict[str, float] = field(default_factory=dict)
  timeline: list[list[float | None]] = field(default_factory=list)
  stride: int = 1
  skipped: int = 0


class Sampler:
  """One process's readings of one model server and its GPU."""

  def __init__(
      self,
      fetch: Callable[[], str],
      *,
      period_s: float = DEFAULT_PERIOD_S,
      gpu: Callable[[], dict[str, float] | None] = query_gpu,
      lock: tuple[str, int] | None = None,
      clock: Callable[[], float] = time.time,
  ) -> None:
    """Args:
            fetch: the server's `/metrics` exposition.
            period_s: seconds between samples while requests are in flight.
            gpu: the GPU reading.
            lock: the loopback (host, port) that makes one process of a
                machine its sampler; None samples without asking.
            clock: wall time, for the timeline.
        """
    self.period_s = max(0.1, float(period_s))
    self._clock = clock
    self._scrape = _Probe(fetch)
    self._gpu = _Probe(gpu)
    self._port = _PortLock(*lock) if lock is not None else None
    self._lock = threading.Lock()
    self._sampled = _Sampled()
    self._in_flight = 0
    self._previous: Scrape | None = None
    self._gpu_total: float | None = None
    self._thread: threading.Thread | None = None
    self._stop = threading.Event()
    self._wake = threading.Event()
    # A closing reading was asked for (`settle`), and has been taken.
    self._asked = False
    self._settled = threading.Event()
    # When this process may next ask to be its machine's sampler: another
    # process holds the lock, and asking on every request would be a
    # thread a request.
    self._ask_again_at = 0.0

  # -- the request path -------------------------------------------------

  def enter(self) -> None:
    """A batch of requests is about to be sent."""
    thread = None
    with self._lock:
      self._in_flight += 1
      if self._thread is None and self._clock() >= self._ask_again_at:
        thread = self._thread = threading.Thread(
            target=self._run, name="sdfb-serving-sampler", daemon=True)
    if thread is not None:
      thread.start()

  def leave(self) -> None:
    """The batch `enter` announced is over."""
    with self._lock:
      self._in_flight = max(0, self._in_flight - 1)

  def settle(self, timeout: float = SETTLE_S) -> None:
    """Have the server read once more, now, and wait for that reading at
        most ``timeout`` seconds: the end of a bundle, so that its row holds
        what the bundle's last requests did and not only what the last
        periodic reading saw.

        Returns at once when the process still has requests in flight (its
        periodic readings go on, and a busy process is not held), when this
        process is not its machine's sampler, or when the server's probe is
        switched off. The reading itself is taken on the sampler's thread:
        a server that does not answer costs this caller ``timeout``, not
        the scrape's own."""
    with self._lock:
      if self._in_flight > 0 or self._thread is None or self._scrape.off:
        return
      self._asked = True
      self._settled.clear()
    self._wake.set()
    self._settled.wait(timeout)

  # -- the sampler's thread ---------------------------------------------

  def _run(self) -> None:
    try:
      if self._port is not None and not self._port.try_acquire():
        # Another process of this machine is its sampler. Ask again in a
        # while: that process may end before this one does.
        self._ask_again_at = self._clock() + _IDLE_PERIODS * self.period_s
        return
      # What the server counted before this thread read it is not gained
      # here: a server kept from an earlier launch starts high, and what
      # another process sampled meanwhile is in its rows.
      self._previous = None
      idle = 0
      due = time.monotonic()  # when the next periodic reading is
      while idle < _IDLE_PERIODS and not self._stop.is_set():
        with self._lock:
          asked, self._asked = self._asked, False
        periodic = time.monotonic() >= due
        if periodic or asked:
          # A closing reading is of the server alone: the GPU is read once
          # a period, however many bundles end in it.
          self.sample(with_gpu=periodic)
        if asked:
          self._settled.set()
        if periodic:
          due = time.monotonic() + self.period_s
          with self._lock:
            busy = self._in_flight > 0
          idle = 0 if busy else idle + 1
        self._wake.wait(max(0.0, due - time.monotonic()))
        self._wake.clear()
    except Exception:  # pylint: disable=broad-exception-caught  # a sampler that dies takes nothing with it
      pass
    finally:
      if self._port is not None:
        self._port.release()
      with self._lock:
        self._thread = None
      # Nobody waits on a thread that is gone.
      self._settled.set()

  def stop(self) -> None:
    """End the sampler's thread now (tests)."""
    self._stop.set()
    self._wake.set()

  def sample(self, with_gpu: bool = True) -> None:
    """Read the server, and the GPU unless ``with_gpu`` is False, and add
        what they gained."""
    text, scrape_failed = self._scrape()
    gpu, gpu_failed = self._gpu() if with_gpu else (None, False)
    now = self._clock()
    scrape = None
    if text is not None:
      try:
        scrape = read_scrape(text, now)
      except Exception:  # pylint: disable=broad-exception-caught  # an exposition this module cannot read
        scrape_failed = True
    with self._lock:
      sampled = self._sampled
      sampled.errors += int(scrape_failed) + int(gpu_failed)
      if scrape is None and gpu is None:
        return
      sampled.samples += 1
      readings: dict[str, float | None] = {}
      if scrape is not None:
        self._gain(scrape)
        readings.update(scrape.gauges)
      if gpu is not None:
        self._gpu_total = gpu.get("memory_total")
        readings["gpu_utilisation"] = gpu.get("utilisation")
        readings["gpu_memory_used_mib"] = gpu.get("memory_used")
      for key, value in readings.items():
        if value is not None:
          sampled.peaks[key] = max(sampled.peaks.get(key, value), value)
      self._note(now, scrape, readings)

  def _gain(self, scrape: Scrape) -> None:
    """Add what ``scrape`` holds beyond the one before it. The first of a
        thread's life only names the series the server has."""
    previous, self._previous = self._previous, scrape
    sampled = self._sampled
    for key, value in scrape.counters.items():
      if value is None:
        continue
      gained = counter_gain(
          value, previous.counters.get(key)) if previous is not None else 0.0
      sampled.counters[key] = sampled.counters.get(key, 0.0) + (gained or 0.0)
    for key, histogram in scrape.histograms.items():
      if histogram is None:
        continue
      total = sampled.histograms.setdefault(key, {
          "sum": 0.0,
          "count": 0.0,
          "buckets": {}
      })
      if previous is None:
        continue
      gained = histogram_gain(histogram, previous.histograms.get(key))
      if gained is None:
        continue
      total["sum"] += gained["sum"]
      total["count"] += gained["count"]
      for bound, count in gained["buckets"].items():
        total["buckets"][bound] = total["buckets"].get(bound, 0.0) + count

  def _note(self, now: float, scrape: Scrape | None,
            readings: Mapping[str, float | None]) -> None:
    """One timeline point; when the timeline is full, every other point is
        dropped and from then on every other sample is kept."""
    sampled = self._sampled
    sampled.skipped += 1
    if sampled.skipped < sampled.stride:
      return
    sampled.skipped = 0
    counters = scrape.counters if scrape is not None else {}
    sampled.timeline.append([
        round(now, 1),
        counters.get("generation_tokens"),
        counters.get("prompt_tokens"),
        readings.get("kv_cache"),
        readings.get("running"),
        readings.get("waiting"),
        readings.get("gpu_utilisation"),
        readings.get("gpu_memory_used_mib"),
    ])
    if len(sampled.timeline) > TIMELINE_POINTS:
      sampled.timeline = sampled.timeline[::2]
      sampled.stride *= 2

  # -- the row ----------------------------------------------------------

  def drain(self) -> dict[str, Any] | None:
    """What was sampled since the last drain, as the server's columns of a
        `serving_telemetry` row; None when nothing was. Memory only: the
        server is read on the sampler's thread, never here."""
    with self._lock:
      sampled, self._sampled = self._sampled, _Sampled()
      gpu_total = self._gpu_total
    if not sampled.samples:
      return {"sample_errors": sampled.errors} if sampled.errors else None
    return {
        "samples": sampled.samples,
        "sample_errors": sampled.errors,
        "server_prompt_tokens": sampled.counters.get("prompt_tokens"),
        "server_generation_tokens": sampled.counters.get("generation_tokens"),
        "server_preemptions": sampled.counters.get("preemptions"),
        "histograms": sampled.histograms or None,
        "kv_cache_peak": sampled.peaks.get("kv_cache"),
        "requests_running_peak": sampled.peaks.get("running"),
        "requests_waiting_peak": sampled.peaks.get("waiting"),
        "gpu_utilisation_peak": sampled.peaks.get("gpu_utilisation"),
        "gpu_memory_used_peak_mib": sampled.peaks.get("gpu_memory_used_mib"),
        "gpu_memory_total_mib": gpu_total,
        "timeline": {
            "columns": list(TIMELINE_COLUMNS),
            "points": sampled.timeline
        },
    }


# One sampler per server in a process: every model client of a job's tables
# asks the same server, and each of them sampling it would be N threads
# reporting the same counters.
_SAMPLERS: dict[str, Sampler] = {}
_SAMPLERS_LOCK = threading.Lock()


def sampler_for(metrics_url: str,
                *,
                period_s: float,
                lock: tuple[str, int] | None = None) -> Sampler | None:
  """This process's sampler of the server at ``metrics_url``, made on first
    use; None when ``period_s`` is 0, which samples nothing."""
  if period_s <= 0:
    return None
  with _SAMPLERS_LOCK:
    sampler = _SAMPLERS.get(metrics_url)
    if sampler is None:
      sampler = _SAMPLERS[metrics_url] = Sampler(
          lambda: _fetch(metrics_url), period_s=period_s, lock=lock)
    return sampler


def _reset_samplers() -> None:
  """Test hook: production state is deliberately process-lived."""
  with _SAMPLERS_LOCK:
    for sampler in _SAMPLERS.values():
      sampler.stop()
    _SAMPLERS.clear()


@dataclass
class _Counted:
  """What the request path added since the last drain."""

  requests: int = 0
  failures: int = 0
  seconds_sum: float = 0.0
  seconds_max: float = 0.0
  prompt_tokens: int = 0
  completion_tokens: int = 0
  usage_missing: int = 0
  started: float | None = None
  ended: float | None = None


def usage_tokens(usage: Any) -> tuple[int, int] | None:
  """(prompt tokens, completion tokens) of a response's `usage`, or None
    when the server sent none."""
  if usage is None:
    return None
  prompt = getattr(usage, "prompt_tokens", None)
  completion = getattr(usage, "completion_tokens", None)
  if prompt is None and completion is None:
    return None
  return int(prompt or 0), int(completion or 0)


class ServingMeter:
  """One model client's requests, and through the process's sampler what
    its server did meanwhile."""

  def __init__(self,
               sampler: Sampler | None = None,
               *,
               clock: Callable[[], float] = time.time) -> None:
    """Args:
            sampler: this process's sampler of the client's server; None
                counts requests and samples nothing.
            clock: wall time, for the row's window.
        """
    self._sampler = sampler
    self._clock = clock
    self._lock = threading.Lock()
    self._counted = _Counted()

  def begin(self) -> None:
    """A batch of requests is about to be sent."""
    now = self._clock()
    with self._lock:
      if self._counted.started is None:
        self._counted.started = now
    if self._sampler is not None:
      self._sampler.enter()

  def end(self, answers: list[tuple[float, Any]], failures: int = 0) -> None:
    """The batch `begin` announced is over.

        Args:
            answers: per request, the seconds it took and its response's
                `usage` (None for a request that failed or a server that
                sends none).
            failures: how many of them failed.
        """
    seconds = [taken for taken, _ in answers]
    tokens = [usage_tokens(usage) for _, usage in answers]
    counted_tokens = [pair for pair in tokens if pair is not None]
    now = self._clock()
    with self._lock:
      counted = self._counted
      counted.requests += len(answers)
      counted.failures += failures
      counted.seconds_sum += sum(seconds)
      counted.seconds_max = max([counted.seconds_max, *seconds])
      counted.prompt_tokens += sum(pair[0] for pair in counted_tokens)
      counted.completion_tokens += sum(pair[1] for pair in counted_tokens)
      counted.usage_missing += len(answers) - failures - len(counted_tokens)
      counted.ended = now
    if self._sampler is not None:
      self._sampler.leave()

  def drain(self) -> dict[str, Any] | None:
    """What was counted, and sampled, since the last drain, as columns of a
        `serving_telemetry` row; None when nothing was.

        Memory only, but for one bounded wait: when this client sent
        requests and its process has none in flight, the sampler's closing
        reading of the server is waited for (`Sampler.settle`, a quarter of
        a second at most), so the row holds what those requests did."""
    with self._lock:
      counted, self._counted = self._counted, _Counted()
    if counted.requests and self._sampler is not None:
      self._sampler.settle()
    sampled = self._sampler.drain() if self._sampler is not None else None
    if not counted.requests and sampled is None:
      return None
    return {
        "worker": socket.gethostname(),
        "process": os.getpid(),
        "window_start": counted.started,
        "window_end": counted.ended,
        "requests": counted.requests,
        "request_failures": counted.failures,
        "request_seconds_sum": round(counted.seconds_sum, 3),
        "request_seconds_max": round(counted.seconds_max, 3),
        "prompt_tokens": counted.prompt_tokens,
        "completion_tokens": counted.completion_tokens,
        "usage_missing": max(0, counted.usage_missing),
        "sampler": bool(sampled and sampled.get("samples")),
        **(sampled or {}),
    }


__all__ = [
    "COUNTERS",
    "DEFAULT_PERIOD_S",
    "GAUGES",
    "HISTOGRAMS",
    "SAMPLER_PORT_OFFSET",
    "SETTLE_S",
    "TIMELINE_COLUMNS",
    "TIMELINE_POINTS",
    "Sampler",
    "Scrape",
    "ServingMeter",
    "counter_gain",
    "histogram_gain",
    "histogram_of",
    "parse_samples",
    "query_gpu",
    "read_scrape",
    "sampler_for",
    "total_of",
    "usage_tokens",
]
