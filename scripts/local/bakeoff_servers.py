#!/usr/bin/env python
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
"""Bake-off harness: one local OpenAI-compatible server, the production request.

Measures a candidate Apple Silicon server (vllm-metal or vllm-mlx) against
the request this project's production client sends. Nothing here builds a
request by hand: the harness subclasses `VLLMModelClient`, replaces only the
server's argv, and calls the inherited `setup()` / `generate_json()` /
`teardown()`. What a candidate is asked is therefore byte-for-byte what a
Dataflow worker asks its vLLM server.

    uv run python scripts/local/bakeoff_servers.py --candidate vllm-metal
    uv run python scripts/local/bakeoff_servers.py --candidate vllm-mlx

One run per candidate, never two servers at once: both would hold the same
weights in unified memory. Raw results go to `runs/local_bakeoff/<label>.json`
(gitignored evidence) with the server's log beside them; the write-up
`docs/designs/2026-12-01-local-llm-server-bakeoff.md` takes its tables and
figures from the numbers copied into
`scripts/doc/make_local_server_bakeoff_figures.py`.

Gates (a candidate that fails one cannot stand in for production):

  ready            the unconverted local weights load, offline, and
                   `/v1/models` answers before the startup budget
  model_id         `/v1/models` lists the name the client will send
  schema           both schemas are accepted: every single request (`n=1`,
                   one thread) returns a choice that parses with a strict
                   `json.loads` and satisfies the schema that was sent
  n_choices        every `n=4` request returns four choices
  sampling_params  a seeded request and a `top_p=1.0, top_k=0` request
                   both complete
  concurrency      four threads, each sending `n=4`, all complete
  shutdown         SIGTERM ends the server within 30 s

Design: docs/DESIGN.md §3 Serving (ADR 0014, 0047).
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from sdfb_beam.handlers.vllm_client import VLLMModelClient
from sdfb_core.codegen import derive_record_model
from sdfb_core.contracts import TableSchema

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "packages" / "sdfb-tests" / "fixtures"
DEFAULT_MODEL = "models/qwen-2.5-7b-instruct/v1"
DEFAULT_OUT_DIR = "runs/local_bakeoff"

# The production defaults this harness mirrors: `vllm_max_model_len`,
# `pool_parallel_choices` and `pool_build_max_workers` in
# `sdfb_core/config/generator.yaml`, and the 2048-token cap both engines
# pass to `generate_json`.
MAX_MODEL_LEN = 8192
N_CHOICES = 4
THREADS = 4
MAX_TOKENS = 2048

SCHEMA_PASS_RATE = 0.99
SHUTDOWN_BUDGET_S = 30.0

# A pattern in the shape `B1RagEngine._pool_json_schema` sends for a column
# with a declared format: it constrains decoding itself, so a server whose
# structured output ignores `pattern` fails the schema gate here.
EMAIL_PATTERN = r"[a-z]{3,12}\.[a-z]{3,12}@example\.(com|org|net)"

_RUSAGE_INFO_V2 = 2


def candidate_argv(args: argparse.Namespace) -> list[str]:
  """The server command for `args.candidate`, binary resolved from PATH."""
  if args.candidate == "vllm-metal":
    argv = [
        _binary("vllm"),
        "serve",
        args.model,
        "--served-model-name",
        args.model,
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--max-model-len",
        str(MAX_MODEL_LEN),
        "--gpu-memory-utilization",
        str(args.gpu_memory_utilization),
    ]
  else:
    argv = [
        _binary("vllm-mlx"),
        "serve",
        args.model,
        "--served-model-name",
        args.model,
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--offline",
    ]
  return argv + list(args.server_arg)


def _binary(name: str) -> str:
  path = shutil.which(name)
  if path is None:
    raise SystemExit(f"`{name}` is not on PATH; see MAC_SETUP_FROM_SCRATCH.md")
  return path


class BakeoffClient(VLLMModelClient):
  """The production client with the candidate's argv in place of vLLM's.

    Only the two launch hooks differ; readiness polling, the reuse probe, the
    request, the strict parse and the ref-counted teardown are inherited.
    """

  def __init__(self, argv: list[str], log_path: Path, **kwargs: Any) -> None:
    super().__init__(**kwargs)
    self._argv = argv
    self._log_path = log_path

  def _server_command(self) -> list[str]:
    return list(self._argv)

  def _spawn_server(self) -> None:
    env = os.environ.copy()
    # Hard constraint 2: no HuggingFace Hub at runtime. A candidate that
    # reaches for the Hub fails to start instead of downloading.
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    # The handle stays open for the server's lifetime; the process owns it.
    log = self._log_path.open("wb")  # pylint: disable=consider-using-with
    self._server = subprocess.Popen(  # pylint: disable=consider-using-with
        self._server_command(),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT)


class Recorder:
  """Wraps `chat.completions.create`: timing, token usage, raw choices."""

  def __init__(self, create: Any) -> None:
    self._create = create
    self._lock = threading.Lock()
    self.calls: list[dict[str, Any]] = []

  def create(self, **request: Any) -> Any:
    """Forward one request unchanged and record what came back."""
    t0 = time.monotonic()
    entry: dict[str, Any] = {"n": request.get("n", 1)}
    try:
      response = self._create(**request)
    except Exception as exc:  # recorded, then re-raised to the workload
      entry.update(error=f"{type(exc).__name__}: {exc}"[:400])
      entry["seconds"] = round(time.monotonic() - t0, 3)
      with self._lock:
        self.calls.append(entry)
      raise
    usage = getattr(response, "usage", None)
    entry.update(
        seconds=round(time.monotonic() - t0, 3),
        completion_tokens=getattr(usage, "completion_tokens", None),
        prompt_tokens=getattr(usage, "prompt_tokens", None),
        contents=[c.message.content for c in response.choices],
        finish_reasons=[c.finish_reason for c in response.choices],
    )
    with self._lock:
      self.calls.append(entry)
    return response

  def take(self) -> list[dict[str, Any]]:
    """Return the calls recorded so far and start a fresh list."""
    with self._lock:
      calls, self.calls = self.calls, []
    return calls


class MemorySampler:
  """Peak physical footprint of the server's process tree, sampled at 1 Hz.

    `ri_phys_footprint` is what Activity Monitor shows as "Memory"; unlike
    RSS it includes the Metal allocations that hold MLX weights.
    """

  def __init__(self, root_pid: int) -> None:
    self._root = root_pid
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._run, daemon=True)
    self.peak_bytes = 0

  def __enter__(self) -> MemorySampler:
    self._thread.start()
    return self

  def __exit__(self, *_exc: object) -> None:
    self._stop.set()
    self._thread.join(timeout=5)

  def _run(self) -> None:
    while not self._stop.is_set():
      total = sum(_footprint(pid) for pid in _process_tree(self._root))
      self.peak_bytes = max(self.peak_bytes, total)
      self._stop.wait(1.0)


class _RUsageInfoV2(ctypes.Structure):
  _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
      (name, ctypes.c_uint64)
      for name in ("ri_user_time", "ri_system_time", "ri_pkg_idle_wkups",
                   "ri_interrupt_wkups", "ri_pageins", "ri_wired_size",
                   "ri_resident_size", "ri_phys_footprint",
                   "ri_proc_start_abstime", "ri_proc_exit_abstime",
                   "ri_child_user_time", "ri_child_system_time",
                   "ri_child_pkg_idle_wkups", "ri_child_interrupt_wkups",
                   "ri_child_pageins", "ri_child_elapsed_abstime",
                   "ri_diskio_bytesread", "ri_diskio_byteswritten")
  ]


def _footprint(pid: int) -> int:
  """`ri_phys_footprint` of one process in bytes; 0 when it is gone."""
  libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
  info = _RUsageInfoV2()
  rc = libproc.proc_pid_rusage(pid, _RUSAGE_INFO_V2, ctypes.byref(info))
  return int(info.ri_phys_footprint) if rc == 0 else 0


def _process_tree(root: int) -> list[int]:
  pids, frontier = [root], [root]
  while frontier:
    out = subprocess.run(["pgrep", "-P", str(frontier.pop())],
                         capture_output=True,
                         text=True,
                         check=False).stdout
    children = [int(p) for p in out.split()]
    pids.extend(children)
    frontier.extend(children)
  return pids


def build_workloads() -> dict[str, dict[str, Any]]:
  """The two schema shapes the engines send, with their prompts.

    `record` is the row schema derived from the `customers` fixture DDL;
    `pool` is the free-text pool schema of `B1RagEngine._pool_json_schema`
    carrying an `items.pattern`.
    """
  ddl = json.loads((FIXTURES / "ddl" / "customers_ddl.json").read_text())
  rows = json.loads(
      (FIXTURES / "reference" / "customers_reference.json").read_text())
  schema = TableSchema.model_validate(ddl)
  record_model = derive_record_model(schema)
  anchors = "\n".join(json.dumps(r) for r in rows[:3])
  return {
      "record": {
          "schema": record_model.model_json_schema(),
          "prompt": ("Generate one fictitious, realistic row for the table "
                     "`customers`. It must not copy any example. Examples:\n"
                     f"{anchors}\nReturn only the JSON object."),
          "validate": record_model.model_validate,
      },
      "pool": {
          "schema": {
              "type": "object",
              "properties": {
                  "values": {
                      "type": "array",
                      "items": {
                          "type": "string",
                          "pattern": EMAIL_PATTERN
                      }
                  }
              },
              "required": ["values"],
          },
          "prompt": ("Generate 16 distinct fictitious e-mail addresses for the "
                     "column `email`. Return a JSON object with one key, "
                     "`values`, holding the list."),
          "validate": _validate_pool,
      },
  }


def _validate_pool(obj: dict) -> None:
  values = obj.get("values")
  if not isinstance(values, list) or not values:
    raise ValueError("`values` is not a non-empty list")
  for value in values:
    if not isinstance(value, str) or not re.fullmatch(EMAIL_PATTERN, value):
      raise ValueError(f"value does not match the pattern: {value!r}")


def score_choices(calls: list[dict[str, Any]], validate: Any) -> dict[str, Any]:
  """Strict-parse and schema-check every choice of every recorded call."""
  total = valid = 0
  first_failure = None
  for call in calls:
    for content in call.get("contents", []):
      total += 1
      try:
        obj = json.loads(content)
        if not isinstance(obj, dict):
          raise ValueError("not a JSON object")
        validate(obj)
        valid += 1
      except Exception as exc:  # every failure counts as one violation  # pylint: disable=broad-exception-caught
        if first_failure is None:
          first_failure = f"{type(exc).__name__}: {exc}"[:300]
  return {"choices": total, "valid": valid, "first_failure": first_failure}


def throughput(calls: list[dict[str, Any]], wall_s: float) -> dict[str, Any]:
  """Completion tokens per second over a workload's wall time."""
  tokens = sum(c.get("completion_tokens") or 0 for c in calls)
  latencies = [c["seconds"] for c in calls if "error" not in c]
  return {
      "requests":
          len(calls),
      "errors":
          sum(1 for c in calls if "error" in c),
      "completion_tokens":
          tokens,
      "wall_s":
          round(wall_s, 2),
      "tokens_per_s":
          round(tokens / wall_s, 1) if wall_s else 0.0,
      "median_latency_s":
          round(statistics.median(latencies), 2) if latencies else None,
      "choices_per_request":
          sorted({len(c.get("contents", [])) for c in calls}),
  }


def run_workload(
    client: BakeoffClient,
    recorder: Recorder,
    work: dict[str, Any],
    *,
    threads: int,
    n: int,
    rounds: int,
) -> dict[str, Any]:
  """`rounds` rounds of `threads` concurrent `generate_json(n=n)` calls."""
  recorder.take()

  def one(_: int) -> None:
    # A failed request is already in the Recorder; the workload goes on.
    with contextlib.suppress(Exception):
      client.generate_json(
          work["prompt"], work["schema"], n=n, max_tokens=MAX_TOKENS)

  t0 = time.monotonic()
  with ThreadPoolExecutor(max_workers=threads) as pool:
    for _ in range(rounds):
      list(pool.map(one, range(threads)))
  wall = time.monotonic() - t0
  calls = recorder.take()
  result = throughput(calls, wall)
  result.update(score_choices(calls, work["validate"]))
  result.update(threads=threads, n=n, rounds=rounds)
  return result


def check_sampling_params(client: BakeoffClient, recorder: Recorder,
                          work: dict[str, Any]) -> dict[str, Any]:
  """Seeded twice, then the escalation ladder's `top_p=1.0, top_k=0`."""
  recorder.take()
  outcome: dict[str, Any] = {"accepted": True, "error": None}
  try:
    for _ in range(2):
      client.generate_json(
          work["prompt"],
          work["schema"],
          n=1,
          seed=1234,
          max_tokens=MAX_TOKENS,
          temperature=0.7)
    seeded = [c["contents"][0] for c in recorder.take()]
    outcome["seed_repeatable"] = seeded[0] == seeded[1]
    client.generate_json(
        work["prompt"],
        work["schema"],
        n=1,
        max_tokens=MAX_TOKENS,
        temperature=1.0,
        top_p=1.0,
        top_k=0)
    recorder.take()
  except Exception as exc:  # the gate reports it  # pylint: disable=broad-exception-caught
    outcome.update(accepted=False, error=f"{type(exc).__name__}: {exc}"[:400])
  return outcome


def distinct_choice_fraction(client: BakeoffClient, recorder: Recorder,
                             work: dict[str, Any]) -> float | None:
  """Share of distinct contents among the `n=4` choices of one request;
    None when the request failed.

    Production note (`VLLMModelClient.generate_json`): under structured
    outputs vLLM returned n identical choices; whether a local server
    behaves the same decides how far a local run mirrors pool building.
    """
  recorder.take()
  # An observation, not a gate: a failed request must not end the run.
  with contextlib.suppress(Exception):
    client.generate_json(
        work["prompt"], work["schema"], n=N_CHOICES, max_tokens=MAX_TOKENS)
  contents = [c for call in recorder.take() for c in call.get("contents", [])]
  return round(len(set(contents)) / len(contents), 2) if contents else None


def served_model_ids(base_url: str) -> list[str]:
  """The model ids `/v1/models` lists."""
  with urlopen(f"{base_url}/models", timeout=10) as resp:
    payload = json.loads(resp.read().decode("utf-8"))
  return [m.get("id") for m in payload.get("data", [])]


def versions(binary: str) -> dict[str, str]:
  """Distribution versions inside the candidate's own Python environment."""
  python = Path(binary).resolve().parent / "python"
  code = ("import importlib.metadata as m, json\n"
          "out = {}\n"
          "for d in ('vllm', 'vllm-metal', 'vllm-mlx', 'mlx', 'mlx-lm'):\n"
          "  try:\n"
          "    out[d] = m.version(d)\n"
          "  except m.PackageNotFoundError:\n"
          "    pass\n"
          "print(json.dumps(out))\n")
  try:
    out = subprocess.run([str(python), "-c", code],
                         capture_output=True,
                         text=True,
                         check=True,
                         timeout=60).stdout
    return json.loads(out.strip().splitlines()[-1])
  except Exception as exc:  # version capture is best-effort  # pylint: disable=broad-exception-caught
    return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def machine() -> dict[str, Any]:
  """Chip, memory and OS of the machine the run happened on."""

  def sysctl(key: str) -> str:
    return subprocess.run(["sysctl", "-n", key],
                          capture_output=True,
                          text=True,
                          check=False).stdout.strip()

  return {
      "chip": sysctl("machdep.cpu.brand_string"),
      "memory_gb": round(int(sysctl("hw.memsize") or 0) / 2**30, 1),
      "cores": int(sysctl("hw.ncpu") or 0),
      "macos": platform.mac_ver()[0],
  }


def weights_bytes(model: str) -> int:
  """Bytes of `*.safetensors` under the model directory."""
  return sum(p.stat().st_size for p in Path(model).glob("*.safetensors"))


def gates(result: dict[str, Any]) -> dict[str, bool]:
  """Pass/fail per gate from a finished run's measurements."""
  work = result["workloads"]
  choices = sum(w["choices"] for w in work.values())
  valid = sum(w["valid"] for w in work.values())
  # One request, one choice, no concurrency: the plainest test of whether a
  # schema is accepted at all. Counting only the choices that came back
  # would pass a server that refused most requests outright.
  singles = [w for w in work.values() if w["n"] == 1 and w["threads"] == 1]
  n4 = [w for w in work.values() if w["n"] == N_CHOICES]
  concurrent = [w for w in work.values() if w["threads"] == THREADS]
  return {
      "ready":
          result["ready"],
      "model_id":
          result["model"] in result["served_model_ids"],
      "schema":
          bool(singles) and all(w["valid"] == w["requests"] for w in singles)
          and valid / choices >= SCHEMA_PASS_RATE,
      "n_choices":
          bool(n4) and all(w["choices_per_request"] == [N_CHOICES] for w in n4),
      "sampling_params":
          result["sampling"]["accepted"],
      "concurrency":
          bool(concurrent) and all(w["errors"] == 0 for w in concurrent),
      "shutdown":
          result["shutdown_s"] is not None
          and result["shutdown_s"] <= SHUTDOWN_BUDGET_S,
  }


def run(args: argparse.Namespace) -> dict[str, Any]:
  """Start the candidate, run every workload, stop it, return the record."""
  out_dir = Path(args.out_dir)
  out_dir.mkdir(parents=True, exist_ok=True)
  argv = candidate_argv(args)
  result: dict[str, Any] = {
      "label": args.label,
      "candidate": args.candidate,
      "model": args.model,
      "weights_gib": round(weights_bytes(args.model) / 2**30, 2),
      "argv": [Path(argv[0]).name, *argv[1:]],
      "versions": versions(argv[0]),
      "machine": machine(),
      "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
      "ready": False,
      "served_model_ids": [],
      "workloads": {},
      "sampling": {
          "accepted": False
      },
      "shutdown_s": None,
  }
  client = BakeoffClient(
      argv,
      out_dir / f"{args.label}.server.log",
      model_uri=args.model,
      host=args.host,
      port=args.port,
      startup_timeout_s=args.startup_timeout_s)
  t0 = time.monotonic()
  try:
    client.setup()
    result["ready"] = True
    result["time_to_ready_s"] = round(time.monotonic() - t0, 1)
    result["served_model_ids"] = served_model_ids(client.base_url)
    server = client._server  # pylint: disable=protected-access
    assert server is not None
    completions = client._client.chat.completions  # pylint: disable=protected-access
    recorder = Recorder(completions.create)
    completions.create = recorder.create
    works = build_workloads()
    with MemorySampler(server.pid) as memory:
      result["idle_footprint_gib"] = round(
          sum(_footprint(p) for p in _process_tree(server.pid)) / 2**30, 2)
      shapes = (("single", 1, 1), ("n4", 1, N_CHOICES), ("threads4_n4", THREADS,
                                                         N_CHOICES))
      for kind, work in works.items():
        for name, threads, n in shapes:
          measured = run_workload(
              client, recorder, work, threads=threads, n=n, rounds=args.rounds)
          result["workloads"][f"{kind}_{name}"] = measured
          print(f"{kind}_{name}: {measured}")
      result["sampling"] = check_sampling_params(client, recorder,
                                                 works["pool"])
      result["distinct_choice_fraction"] = distinct_choice_fraction(
          client, recorder, works["pool"])
      # Read inside the block: the peak must survive whatever follows.
      result["peak_footprint_gib"] = round(memory.peak_bytes / 2**30, 2)
  except Exception as exc:  # a failed start is itself a result  # pylint: disable=broad-exception-caught
    result["error"] = f"{type(exc).__name__}: {exc}"[:600]
  finally:
    server = client._server  # pylint: disable=protected-access
    t_stop = time.monotonic()
    client.teardown()
    if server is not None and server.poll() is not None:
      result["shutdown_s"] = round(time.monotonic() - t_stop, 1)
  result["gates"] = gates(result)
  return result


def parse_args(argv: list[str]) -> argparse.Namespace:
  """Command-line arguments of one bake-off run."""
  p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  p.add_argument(
      "--candidate", required=True, choices=["vllm-metal", "vllm-mlx"])
  p.add_argument(
      "--label", help="names the result files; defaults to the candidate")
  p.add_argument(
      "--model",
      default=DEFAULT_MODEL,
      help="repo-relative weights directory, also the served model name")
  p.add_argument("--host", default="127.0.0.1")
  p.add_argument("--port", type=int, default=8000)
  p.add_argument(
      "--gpu_memory_utilization",
      type=float,
      default=0.7,
      help="vllm-metal only: fraction of unified memory the server may hold")
  p.add_argument(
      "--server_arg",
      action="append",
      default=[],
      help="extra server flag, repeatable (e.g. --continuous-batching)")
  p.add_argument("--rounds", type=int, default=3)
  p.add_argument("--startup_timeout_s", type=float, default=600.0)
  p.add_argument("--out_dir", default=DEFAULT_OUT_DIR)
  args = p.parse_args(argv)
  args.label = args.label or args.candidate
  return args


def main(argv: list[str] | None = None) -> int:
  """Run one candidate and write `<out_dir>/<label>.json`."""
  args = parse_args(sys.argv[1:] if argv is None else argv)
  if not (REPO / args.model / "config.json").is_file():
    raise SystemExit(f"no weights at {args.model}; see the setup guide")
  os.chdir(REPO)  # the model path, and so the served name, is repo-relative
  result = run(args)
  out = Path(args.out_dir) / f"{args.label}.json"
  out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
  print(json.dumps(result["gates"], indent=2))
  print(f"wrote {out}")
  return 0 if all(result["gates"].values()) else 1


if __name__ == "__main__":
  sys.exit(main())
