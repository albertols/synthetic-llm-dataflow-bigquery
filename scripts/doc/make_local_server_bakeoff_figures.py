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
"""Regenerate the local LLM server bake-off figure and tables.

    uv run --no-sync python3 scripts/doc/make_local_server_bakeoff_figures.py

Writes `docs/designs/assets/local-server-bakeoff-throughput.png` and rewrites
the generated tables of `docs/designs/2026-12-01-local-llm-server-bakeoff.md`
(the blocks between `<!-- bakeoff:NAME:start -->` and `:end -->`). `--check`
writes nothing and exits 1 when either would change.

Every measured number in that document is typed once, here, in the MEASURED
block. Each entry is one run of `scripts/local/bakeoff_servers.py` and is
copied from that run's `runs/local_bakeoff/<label>.json` (gitignored
evidence); the two `server_log` fields come from the server's own log beside
it, with the `grep` that extracts them. A new run is therefore a one-place
edit: paste its numbers, re-run this script, and the document is true again.

Palette matches the design-doc asset set (BLUE / ORANGE / AQUA) with the
OKLab separation check on every regeneration. Aqua is below 3:1 against the
surface, so every bar carries its value as a text label.
"""

# pyplot must be imported after matplotlib.use("Agg") selects the headless
# backend, and the sibling figure script after sys.path knows its directory.
# pylint: disable=wrong-import-position

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, NamedTuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_throughput_figures as tp

ASSETS = tp.ASSETS
DOC = ASSETS.parent / "2026-12-01-local-llm-server-bakeoff.md"
FIGURE = ASSETS / "local-server-bakeoff-throughput.png"
BLUE, ORANGE, AQUA = tp.BLUE, tp.ORANGE, tp.AQUA
INK, MUTED, GRID, SURFACE = tp.INK, tp.MUTED, tp.GRID, tp.SURFACE

# --- MEASURED (2026-12-01, one machine) --------------------------------------
# Apple M6, 12 cores, 32 GB unified memory, macOS 27.2.1. Model:
# Qwen/Qwen2.5-7B-Instruct, the unconverted Hugging Face checkpoint (bf16
# safetensors, 14.19 GiB), served from a local directory with
# HF_HUB_OFFLINE=1. A 2 GB Colima VM and an IDE were running, as on a
# working day. Harness defaults: 3 rounds per workload, max_tokens=2048,
# temperature 0.7, the request `VLLMModelClient.generate_json` builds.
MACHINE = "Apple M6 · 12 cores · 32 GB · macOS 27.2.1"
MODEL = "Qwen2.5-7B-Instruct, bf16 safetensors, 14.19 GiB"
RUN_DATE = "2026-12-01"


class Shape(NamedTuple):
  """One way the pipeline calls the client."""
  key: str
  label: str
  sequences: int  # sequences the server decodes at once


class Workload(NamedTuple):
  """What one workload (3 rounds of one shape, one schema) returned."""
  requests: int  # requests sent
  errors: int  # requests that raised
  choices: int  # choices returned
  valid: int  # choices that passed the strict parse and the schema
  tokens: int  # completion tokens, as the server reported them
  wall: float  # seconds, first request sent to last answered

  @property
  def rate(self) -> float:
    """Completion tokens per second."""
    return self.tokens / self.wall if self.wall else 0.0

  @property
  def clean(self) -> bool:
    """True when every request returned and every choice validated."""
    return (self.requests > 0 and self.errors == 0 and self.choices > 0 and
            self.valid == self.choices)


# Workload shapes, in the order they are drawn.
SHAPES = (Shape("single", "1 request, n=1",
                1), Shape("n4", "1 request, n=4",
                          4), Shape("threads4_n4", "4 threads x n=4", 16))
SCHEMAS = ("record", "pool")
GATES = ("ready", "model_id", "schema", "n_choices", "sampling_params",
         "concurrency", "shutdown")

RUNS: dict[str, dict[str, Any]] = {
    "vllm-metal": {
        "title": "vllm-metal 0.34.0",
        "config": "vllm serve · --max-model-len 8192 · "
                  "--gpu-memory-utilization 0.7",
        "versions": "vllm 0.34.0+cpu · mlx 0.32.4 · mlx-lm 0.32.3.dev12",
        "time_to_ready_s": 16.3,
        "idle_footprint_gib": 16.51,
        "peak_footprint_gib": 16.75,
        "shutdown_s": 0.4,
        "seed_repeatable": True,
        "distinct_choice_fraction": 1.0,
        "gates": (True, True, True, True, True, True, True),
        "workloads": {
            "record_single": Workload(3, 0, 3, 3, 205, 22.87),
            "record_n4": Workload(3, 0, 12, 12, 828, 23.21),
            "record_threads4_n4": Workload(12, 0, 48, 48, 3324, 37.72),
            "pool_single": Workload(3, 0, 3, 3, 584, 59.58),
            "pool_n4": Workload(3, 0, 12, 12, 2126, 65.06),
            "pool_threads4_n4": Workload(12, 0, 48, 48, 8907, 106.73),
        },
        # grep -E 'HTTP/1.1" [0-9]+' vllm-metal.server.log
        "server_log_http": {
            200: 40
        },
        # The API server's 10 s stats line, grouped by running requests:
        # grep -E 'Avg generation throughput' vllm-metal.server.log
        "server_log_tps": "about 10 with 1 running, 37 with 4, 90 with 16",
    },
    "vllm-mlx": {
        "title": "vllm-mlx 0.6.0, default mode",
        "config": "vllm-mlx serve · --offline",
        "versions": "vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3",
        "time_to_ready_s": 10.3,
        "idle_footprint_gib": 14.57,
        "peak_footprint_gib": 16.06,
        "shutdown_s": 0.4,
        "seed_repeatable": None,
        "distinct_choice_fraction": None,
        "gates": (True, True, False, False, False, False, True),
        "workloads": {
            "record_single": Workload(3, 3, 0, 0, 0, 17.21),
            "record_n4": Workload(3, 3, 0, 0, 0, 8.37),
            "record_threads4_n4": Workload(12, 12, 0, 0, 0, 10.91),
            "pool_single": Workload(3, 1, 2, 1, 396, 235.84),
            "pool_n4": Workload(3, 2, 1, 1, 157, 407.7),
            "pool_threads4_n4": Workload(12, 10, 2, 1, 351, 232.37),
        },
        # grep -E 'HTTP/1.1" [0-9]+' vllm-mlx.server.log (the client retries
        # a 5xx twice, so one request can appear three times)
        "server_log_http": {
            200: 6,
            422: 5,
            500: 22,
            503: 51
        },
        # grep -oE 'Chat completion: .*tok/s' vllm-mlx.server.log: 11
        # completions between 9.6 and 10.5 tok/s, 5 of them cut at the
        # 2048-token cap.
        "server_log_tps": "9.6 to 10.5 on 11 completions; 5 ran to the "
                          "2048-token cap",
    },
    "vllm-mlx-batching": {
        "title": "vllm-mlx 0.6.0, continuous batching",
        "config": "vllm-mlx serve · --offline · --continuous-batching",
        "versions": "vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3",
        "time_to_ready_s": 6.2,
        "idle_footprint_gib": 14.64,
        # Not recorded: this run's last request raised before the harness
        # read the sampler (fixed in the harness since).
        "peak_footprint_gib": None,
        "shutdown_s": 1.0,
        "seed_repeatable": None,
        "distinct_choice_fraction": None,
        "gates": (True, True, False, False, False, False, True),
        "workloads": {
            "record_single": Workload(3, 3, 0, 0, 0, 11.87),
            "record_n4": Workload(3, 3, 0, 0, 0, 10.49),
            "record_threads4_n4": Workload(12, 12, 0, 0, 0, 16.99),
            "pool_single": Workload(3, 3, 0, 0, 0, 604.64),
            "pool_n4": Workload(3, 2, 1, 1, 149, 413.77),
            "pool_threads4_n4": Workload(12, 4, 8, 8, 1217, 1293.66),
        },
        # grep -E 'HTTP/1.1" [0-9]+' vllm-mlx-batching.server.log
        "server_log_http": {
            200: 10,
            422: 10,
            500: 54,
            504: 7
        },
        # grep -oE 'Chat completion: .*tok/s' vllm-mlx-batching.server.log:
        # 20 completions; per sequence the rate falls as sequences share
        # the decode.
        "server_log_tps": "1.9 to 10.6 on 20 completions; 10 ran to the "
                          "2048-token cap",
    },
}

# Fixed colour per candidate (never by rank), in legend order.
COLOURS = {"vllm-metal": BLUE, "vllm-mlx": ORANGE, "vllm-mlx-batching": AQUA}

GATE_LABELS = {
    "ready": "Loads the unconverted checkpoint, offline",
    "model_id": "`/v1/models` lists the served name",
    "schema": "Both schemas accepted: every single request returns a valid "
              "choice, and at least 99 % of all choices validate",
    "n_choices": "`n=4` returns four choices",
    "sampling_params": "A seeded request and a `top_p=1, top_k=0` request "
                       "complete",
    "concurrency": "4 threads x `n=4` all complete",
    "shutdown": "SIGTERM stops it within 30 s",
}


def fig_throughput() -> None:
  """Claim: vllm-metal's output rate grows about ninefold from one sequence
  to sixteen, so the pipeline's 4 threads x n=4 is its fast case; vllm-mlx
  completed none of the six workloads without a failed request, with or
  without continuous batching."""
  fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.4), sharey=True)
  labels = list(RUNS)
  width = 0.8 / len(labels)
  top = max(w.rate for run in RUNS.values() for w in run["workloads"].values())
  for ax, schema in zip(axes, SCHEMAS, strict=True):
    for slot, label in enumerate(labels):
      for pos, shape in enumerate(SHAPES):
        workload = RUNS[label]["workloads"][f"{schema}_{shape.key}"]
        x = pos - 0.4 + width * (slot + 0.5)
        if workload.clean:
          ax.bar(x, workload.rate, width=width * 0.9, color=COLOURS[label])
          ax.text(
              x,
              workload.rate + top * 0.015,
              f"{workload.rate:.0f}",
              ha="center",
              va="bottom",
              color=INK,
              fontsize=9)
        else:
          # A workload with any failed request has no honest rate.
          ax.plot([x], [top * 0.02],
                  marker="x",
                  color=COLOURS[label],
                  markersize=7,
                  markeredgewidth=2,
                  linestyle="none")
          ax.text(
              x,
              top * 0.06,
              "failed",
              ha="center",
              va="bottom",
              rotation=90,
              color=MUTED,
              fontsize=8)
    tp._style(ax)  # pylint: disable=protected-access
    ax.set_xticks(range(len(SHAPES)))
    ax.set_xticklabels([_tick(shape) for shape in SHAPES],
                       color=MUTED,
                       fontsize=9)
    ax.set_ylim(0, top * 1.14)
    sub = ("row schema derived from a table's DDL"
           if schema == "record" else "pool schema with a regex `pattern`")
    tp._title(ax, f"{schema} schema", sub)  # pylint: disable=protected-access
  axes[0].set_ylabel("output tokens per second", color=MUTED, fontsize=9)
  handles = [
      plt.Rectangle((0, 0), 1, 1, color=COLOURS[label]) for label in labels
  ]
  axes[1].legend(
      handles, [RUNS[label]["title"] for label in labels],
      loc="upper left",
      frameon=False,
      fontsize=9,
      labelcolor=INK)
  fig.suptitle(
      "Guided-JSON output rate by workload shape — the production request, "
      "same weights",
      x=0.01,
      ha="left",
      color=INK,
      fontsize=13,
      fontweight="600")
  fig.text(
      0.01,
      0.005,
      f"{MACHINE} · {MODEL} · {RUN_DATE} · a cross marks a workload in which "
      "a request failed",
      color=MUTED,
      fontsize=8)
  fig.tight_layout(rect=(0, 0.03, 1, 0.95))
  fig.savefig(FIGURE, dpi=170, facecolor=SURFACE)
  plt.close(fig)


def _tick(shape: Shape) -> str:
  plural = "s" if shape.sequences > 1 else ""
  return f"{shape.label}\n{shape.sequences} sequence{plural}"


def _mark(value: bool | None) -> str:
  if value is None:
    return "n/a"
  return "✅" if value else "❌"


def _passed(run: dict[str, Any]) -> str:
  count = sum(run["gates"])
  return f"**{count} of {len(GATES)}**"


def _answered(workload: Workload) -> str:
  answered = workload.requests - workload.errors
  return f"— ({answered} of {workload.requests} answered)"


def _gib(value: float | None) -> str:
  return "not recorded" if value is None else f"{value:.2f} GiB"


def _row(cells: list[str]) -> str:
  return "| " + " | ".join(cells) + " |"


def table_gates() -> str:
  """The gate matrix: one row per gate, one column per run."""
  runs = list(RUNS.values())
  rows = [
      _row(["Gate", *(run["title"] for run in runs)]),
      "|---|" + ":-:|" * len(runs)
  ]
  for index, gate in enumerate(GATES):
    marks = (_mark(run["gates"][index]) for run in runs)
    rows.append(_row([GATE_LABELS[gate], *marks]))
  rows.append(_row(["**Gates passed**", *(_passed(run) for run in runs)]))
  return "\n".join(rows)


def table_requests() -> str:
  """What happened to the requests, summed over the six workloads."""
  rows = [
      _row([
          "Run", "Requests answered", "Choices returned", "Schema-valid",
          "HTTP status seen by the server"
      ]), "|---|--:|--:|--:|---|"
  ]
  for run in RUNS.values():
    work = list(run["workloads"].values())
    sent = sum(w.requests for w in work)
    answered = sent - sum(w.errors for w in work)
    choices = sum(w.choices for w in work)
    valid = sum(w.valid for w in work)
    http = " · ".join(f"{count} x {code}"
                      for code, count in sorted(run["server_log_http"].items()))
    rows.append(
        _row([
            run["title"], f"{answered} of {sent}",
            str(choices), f"{valid} of {choices}", http
        ]))
  return "\n".join(rows)


def table_rates() -> str:
  """Output tokens per second per workload; where a request failed, a dash
  and how many requests were answered."""
  shapes = [f"{shape.label} ({shape.sequences} seq.)" for shape in SHAPES]
  rows = [_row(["Run", "Schema", *shapes]), "|---|---|" + "--:|" * len(SHAPES)]
  for run in RUNS.values():
    for schema in SCHEMAS:
      work = [run["workloads"][f"{schema}_{shape.key}"] for shape in SHAPES]
      cells = [f"{w.rate:.1f}" if w.clean else _answered(w) for w in work]
      rows.append(_row([run["title"], schema, *cells]))
  return "\n".join(rows)


def table_startup() -> str:
  """Start-up, memory and shutdown per run."""
  rows = [
      _row([
          "Run", "Ready after", "Footprint idle", "Footprint peak",
          "SIGTERM to exit", "Decode rate in the server's own log (tokens/s)"
      ]), "|---|--:|--:|--:|--:|---|"
  ]
  for run in RUNS.values():
    ready, idle = run["time_to_ready_s"], run["idle_footprint_gib"]
    peak, stop = run["peak_footprint_gib"], run["shutdown_s"]
    log_rate = run["server_log_tps"]
    rows.append(
        _row([
            run["title"], f"{ready:.1f} s", f"{idle:.2f} GiB",
            _gib(peak), f"{stop:.1f} s", log_rate
        ]))
  return "\n".join(rows)


def table_runs() -> str:
  """The exact configuration of each run."""
  rows = [_row(["Run", "Command", "Versions"]), "|---|---|---|"]
  for label, run in RUNS.items():
    title, config = run["title"], run["config"]
    rows.append(_row([f"{title} (`{label}`)", f"`{config}`", run["versions"]]))
  return "\n".join(rows)


TABLES = {
    "gates": table_gates,
    "requests": table_requests,
    "rates": table_rates,
    "startup": table_startup,
    "runs": table_runs,
}


def render_doc(text: str) -> str:
  """`text` with every generated block rewritten from MEASURED."""
  for name, build in TABLES.items():
    start, end = f"<!-- bakeoff:{name}:start -->", f"<!-- bakeoff:{name}:end -->"
    if start not in text or end not in text:
      raise SystemExit(f"{DOC.name}: markers for `{name}` are missing")
    head, rest = text.split(start, 1)
    tail = rest.split(end, 1)[1]
    text = f"{head}{start}\n{build()}\n{end}{tail}"
  return text


def main(argv: list[str]) -> int:
  """Regenerate (or, with `--check`, verify) the figure's tables."""
  current = DOC.read_text(encoding="utf-8")
  rendered = render_doc(current)
  if "--check" in argv:
    if rendered != current:
      print(f"{DOC} is out of date: run this script without --check")
      return 1
    return 0
  ASSETS.mkdir(parents=True, exist_ok=True)
  tp.check_palette()
  fig_throughput()
  print("wrote", FIGURE)
  if rendered != current:
    DOC.write_text(rendered, encoding="utf-8")
    print("updated", DOC)
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
