# vllm-metal vs vllm-mlx: which Apple Silicon server can stand in for vLLM on CUDA?

**Status:** MEASURED (2026-12-01) — one machine, one model, default settings. Decision taken from it: [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) (vllm-metal). This page is meant to be re-run and corrected; see [Iterating](#iterating-on-this-document).
**For:** anyone who serves a model with vLLM on NVIDIA GPUs in production and wants the same client code to run against a server on a Mac.
**Companions:** the harness [`scripts/local/bakeoff_servers.py`](../../scripts/local/bakeoff_servers.py) · the numbers [`scripts/doc/make_local_server_bakeoff_figures.py`](../../scripts/doc/make_local_server_bakeoff_figures.py) (`MEASURED` block) · the production client [`vllm_client.py`](../../packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py).

## The question

Our production pipeline generates synthetic table rows on GPU workers. Each worker runs a vLLM OpenAI-compatible server and a client that sends it one kind of request: a chat completion with a JSON schema in `response_format`, several choices per request (`n`), and vLLM-specific sampling fields. We wanted a development loop on a Mac that runs **that same client**, unmodified, against a local server.

Two projects serve models on Apple Silicon behind an OpenAI-compatible API:

- [**vllm-metal**](https://github.com/vllm-project/vllm-metal), a platform plugin of the vLLM project: upstream vLLM's frontend, scheduler and structured-output path, with MLX and Metal kernels underneath.
- [**vllm-mlx**](https://github.com/waybarrios/vllm-mlx), an independent server built directly on MLX, with its own CLI, engine and constrained-decoding path.

The question is not "which is faster" or "which has more features". It is narrower: **which one accepts the exact request a vLLM production deployment sends, and answers it the way vLLM does?**

## Result

<!-- bakeoff:gates:start -->
| Gate | vllm-metal 0.34.0 | vllm-mlx 0.6.0, default mode | vllm-mlx 0.6.0, continuous batching |
|---|:-:|:-:|:-:|
| Loads the unconverted checkpoint, offline | ✅ | ✅ | ✅ |
| `/v1/models` lists the served name | ✅ | ✅ | ✅ |
| Both schemas accepted: every single request returns a valid choice, and at least 99 % of all choices validate | ✅ | ❌ | ❌ |
| `n=4` returns four choices | ✅ | ❌ | ❌ |
| A seeded request and a `top_p=1, top_k=0` request complete | ✅ | ❌ | ❌ |
| 4 threads x `n=4` all complete | ✅ | ❌ | ❌ |
| SIGTERM stops it within 30 s | ✅ | ✅ | ✅ |
| **Gates passed** | **7 of 7** | **3 of 7** | **3 of 7** |
<!-- bakeoff:gates:end -->

<!-- bakeoff:requests:start -->
| Run | Requests answered | Choices returned | Schema-valid | HTTP status seen by the server |
|---|--:|--:|--:|---|
| vllm-metal 0.34.0 | 36 of 36 | 126 | 126 of 126 | 40 x 200 |
| vllm-mlx 0.6.0, default mode | 5 of 36 | 5 | 3 of 5 | 6 x 200 · 5 x 422 · 22 x 500 · 51 x 503 |
| vllm-mlx 0.6.0, continuous batching | 9 of 36 | 9 | 9 of 9 | 10 x 200 · 10 x 422 · 54 x 500 · 7 x 504 |
<!-- bakeoff:requests:end -->

Requests and choices are summed over the six workloads; the HTTP column is the server's whole log, which also holds the four sampling requests and, for a failing server, the client's two automatic retries of each 5xx.

vllm-metal passed every gate on the first run, with no configuration beyond a context cap and a memory fraction. vllm-mlx failed on properties of the request that our production client cannot give up. The failures are specific and reproducible, and they are described [below](#what-failed-on-vllm-mlx-precisely) so that they can be checked, fixed upstream, or shown to be a misconfiguration on our side.

Both servers loaded the **unconverted** Hugging Face checkpoint (bf16 safetensors) from a local directory with the Hub disabled. No MLX conversion or quantization was needed for either.

## Method

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  H["⚙️ bakeoff_servers.py<br/>one candidate per run"]:::cpu --> C["🧠 production client<br/>argv replaced, nothing else"]:::gpu
  C -->|"setup: spawn, poll /v1/models"| S["🧠 candidate server<br/>own Python, offline"]:::gpu
  S --> W[("📄 local checkpoint<br/>bf16 safetensors")]:::store
  C -->|"generate_json: 6 workloads"| S
  C -->|"teardown: SIGTERM"| S
  H --> R["📄 runs/local_bakeoff<br/>label.json + server log"]:::data
```

The harness does not build a request. It subclasses the production client, replaces the server's command line, and calls the client's own `setup()`, `generate_json()` and `teardown()`. Each candidate therefore receives, byte for byte, what a production worker sends:

```python
client.chat.completions.create(
    model=<served name>,
    messages=[{"role": "user", "content": prompt}],
    temperature=0.7, max_tokens=2048, n=n,
    response_format={"type": "json_schema",
                     "json_schema": {"name": "sdfb_record", "schema": schema}},
    extra_body={"chat_template_kwargs": {"enable_thinking": False},
                "top_k": top_k},          # top_k only when the caller sets it
    seed=seed, top_p=top_p,               # only when the caller sets them
)
```

Two schemas, both taken from the pipeline:

- **record** — the row schema Pydantic derives from a table's DDL (integers, strings, a timestamp, a nullable decimal). Pydantic expresses a `Decimal` as a string with a regex `pattern` that contains a **look-ahead**.
- **pool** — `{"values": [string, ...]}` whose items carry a regex `pattern` (here an e-mail shape). This is how the pipeline asks for a batch of free-text values.

Three shapes per schema, mirroring how the pipeline calls the client: one request with `n=1`, one request with `n=4`, and four threads each sending `n=4` (sixteen sequences at once). Three rounds each. Then a seeded request sent twice, a request with `top_p=1.0, top_k=0`, and one `n=4` request to see whether the choices differ.

### Gates

A gate is something the production client depends on. A candidate that fails one cannot stand in for production, whatever else it does well.

| Gate | Why the client depends on it |
|---|---|
| Loads the unconverted checkpoint, offline | Weights are the files production reads; nothing may reach for the Hub at runtime |
| `/v1/models` lists the served name | The client's reuse probe binds to a running server only when it serves the expected name |
| Both schemas accepted: every single request returns a valid choice, and ≥ 99 % of all choices validate | The client parses with a strict `json.loads` and drops anything else; there is no repair step. Counting only the choices that come back would pass a server that refuses most requests, so acceptance is judged on the plain single requests first |
| `n=4` returns four choices | Pool building asks for `n` choices per request and budgets its calls on getting them |
| A seeded request and a `top_p=1, top_k=0` request complete | The escalation ladder overrides the model's pinned `top_k` / `top_p` on retries |
| Four threads × `n=4` all complete | Pools are built from a thread pool; the server must batch, not refuse |
| SIGTERM stops it within 30 s | The client terminates its server and waits that long before killing it |

### Runs

<!-- bakeoff:runs:start -->
| Run | Command | Versions |
|---|---|---|
| vllm-metal 0.34.0 (`vllm-metal`) | `vllm serve · --max-model-len 8192 · --gpu-memory-utilization 0.7` | vllm 0.34.0+cpu · mlx 0.32.4 · mlx-lm 0.32.3.dev12 |
| vllm-mlx 0.6.0, default mode (`vllm-mlx`) | `vllm-mlx serve · --offline` | vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3 |
| vllm-mlx 0.6.0, continuous batching (`vllm-mlx-batching`) | `vllm-mlx serve · --offline · --continuous-batching` | vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3 |
<!-- bakeoff:runs:end -->

One run per configuration, never two servers at once: each holds the full checkpoint in unified memory. Nothing else may talk to the port during a run. The production client binds to any healthy server that lists the model name, so a launch started on the same machine will quietly send its requests to the candidate under measurement. That happened to our first continuous-batching run, which was discarded and repeated; all three runs reported here were checked against their server logs and contain only the harness's requests.

## What failed on vllm-mlx, precisely

Each item names what the server logged, so it can be reproduced or refuted.

1. **A schema with a look-ahead regex is rejected outright (HTTP 500).** Every request with the record schema failed with `ConstrainedDecodingError: strict JSON Schema matcher entered an error state: regex parse error: look-around, including look-ahead and look-behind, is not supported`. The pattern is the one Pydantic emits for a `Decimal` field, so any row schema with a `NUMERIC` column triggers it. vllm-metal does not support look-ahead either: its decoder (xgrammar, as in upstream vLLM) logs `Lookahead assertion is not supported and is ignored` and continues. Neither enforces the look-ahead; they differ in whether the request survives. Production behaves like vllm-metal, which is what a stand-in is for.
2. **`n` is not honoured.** A request with `n=4` returned one choice.
3. **Concurrency is refused in the default mode and not sustained with continuous batching.** The default engine serves one request at a time and answers the rest with HTTP 503. With `--continuous-batching` the four threads are admitted, but some of their requests end in a gateway timeout (HTTP 504) or in the validation failure of item 4, and the sequences that do finish share the decode rather than add to it (the per-completion rates in the last table fall as more run at once). The other failures on this list are unchanged by the flag.
4. **A regex `pattern` on array items did not constrain the output.** With the pool schema, returned values broke the pattern (for example `mike smith.mike@example.org`, with a space the pattern does not allow), and several requests generated until the 2,048-token cap and were then rejected by the server's own validation (HTTP 422, `invalid_response_format_output`).
5. **The seeded request could not be assessed.** It failed for reason 4 before any sampling behaviour could be observed, so whether `seed` and `top_k` are honoured is unknown, not disproved.

None of this says vllm-mlx is a poor server. It says that its constrained-decoding path is a different implementation from vLLM's and, on this request, behaves differently enough that results obtained with it would not transfer to production.

## Throughput

![Guided-JSON output rate by workload shape](assets/local-server-bakeoff-throughput.png)

*Claim: vllm-metal's output rate grows about ninefold from one sequence to sixteen, so the pipeline's four threads × `n=4` is its fast case; vllm-mlx completed none of the six workloads without a failed request, with or without continuous batching.*

<!-- bakeoff:rates:start -->
| Run | Schema | 1 request, n=1 (1 seq.) | 1 request, n=4 (4 seq.) | 4 threads x n=4 (16 seq.) |
|---|---|--:|--:|--:|
| vllm-metal 0.34.0 | record | 9.0 | 35.7 | 88.1 |
| vllm-metal 0.34.0 | pool | 9.8 | 32.7 | 83.5 |
| vllm-mlx 0.6.0, default mode | record | — (0 of 3 answered) | — (0 of 3 answered) | — (0 of 12 answered) |
| vllm-mlx 0.6.0, default mode | pool | — (2 of 3 answered) | — (1 of 3 answered) | — (2 of 12 answered) |
| vllm-mlx 0.6.0, continuous batching | record | — (0 of 3 answered) | — (0 of 3 answered) | — (0 of 12 answered) |
| vllm-mlx 0.6.0, continuous batching | pool | — (0 of 3 answered) | — (1 of 3 answered) | — (8 of 12 answered) |
<!-- bakeoff:rates:end -->

A dash means at least one request of that workload failed, so no rate is reported for it; the count beside it says how many were answered. For one sequence the two servers are level: the completions vllm-mlx did finish are timed in its own log (last column of the next table) at the same rate vllm-metal shows here, as expected of two servers running the same MLX kernels on the same weights. The difference is what happens beyond one sequence.

Read this figure for its shape, not its height. These are bf16 weights on a laptop and say nothing about a production GPU. What transfers is that batching works: requesting `n` choices and calling from several threads is the cheap way to get tokens out of this server too, as it is on CUDA.

## Start-up, memory, shutdown

<!-- bakeoff:startup:start -->
| Run | Ready after | Footprint idle | Footprint peak | SIGTERM to exit | Decode rate in the server's own log (tokens/s) |
|---|--:|--:|--:|--:|---|
| vllm-metal 0.34.0 | 16.3 s | 16.51 GiB | 16.75 GiB | 0.4 s | about 10 with 1 running, 37 with 4, 90 with 16 |
| vllm-mlx 0.6.0, default mode | 10.3 s | 14.57 GiB | 16.06 GiB | 0.4 s | 9.6 to 10.5 on 11 completions; 5 ran to the 2048-token cap |
| vllm-mlx 0.6.0, continuous batching | 6.2 s | 14.64 GiB | not recorded | 1.0 s | 1.9 to 10.6 on 20 completions; 10 ran to the 2048-token cap |
<!-- bakeoff:startup:end -->

Footprint is the physical footprint of the server's process tree (`ri_phys_footprint`, what Activity Monitor shows as Memory), which includes the Metal allocations holding the weights. Both hold the checkpoint plus a few gibibytes. vllm-metal holds more at idle because it reserves its KV cache up front; it also reported sizing that cache down because the machine was already under memory pressure when it started, so on a quieter machine it would take more.

## Observations that are not gates

- **Seeded requests repeat on vllm-metal.** The same seeded request sent twice returned identical content.
- **`n=4` choices were all different on vllm-metal.** Our production notes record vLLM on CUDA returning `n` identical choices under guided decoding in one configuration. We did not see that here, so do not use a local run to study choice diversity.
- **The model's `generation_config.json` is applied by vllm-metal** (`top_k=20`, `top_p=0.8`, `repetition_penalty=1.05` for this checkpoint), as upstream vLLM does. This is why the client sends explicit overrides on retries.

## Limits of this comparison

- **One machine, one model, one day.** An M6 with 32 GB, where a 14 GiB checkpoint leaves little headroom. More memory, a smaller or quantized model, or different releases could change the throughput picture; they are unlikely to change the gate results, which are about request semantics.
- **Default settings.** vllm-mlx has many tuning flags and we used two configurations (its default engine, and `--continuous-batching`). If a flag or a different `response_format` spelling makes it pass, that is a correction we want.
- **Small samples.** Three rounds per workload. The steady-state readings in vllm-metal's own log agree with the rates above, but this is a compatibility check with timings attached, not a benchmark.
- **Short prompts.** Prefix caching, long contexts and large batch sizes were not exercised.
- **Not measured:** quantized weights, streaming, tool calling, vision, embeddings — none of which our client uses.
- **vllm-metal is young**, and the release measured tracks a newer vLLM than our production image pins. "Same frontend" means the same code family, not the same version.

## Reproduce

Requirements: an Apple Silicon Mac with memory for the checkpoint plus a few gibibytes (see [Start-up, memory, shutdown](#start-up-memory-shutdown)), [Homebrew](https://brew.sh), [uv](https://docs.astral.sh/uv/), and this repository.

```bash
# The servers, each in its own Python (neither supports 3.14)
brew tap vllm-project/vllm-metal https://github.com/vllm-project/vllm-metal
brew install vllm-project/vllm-metal/vllm-metal
uv tool install vllm-mlx --python 3.13

# The client library and the weights (a one-off download)
uv sync --all-packages --group dev --extra local
scripts/local/bootstrap_macos.sh --weights

# One run per configuration; each writes runs/local_bakeoff/<label>.json
uv run python scripts/local/bakeoff_servers.py --candidate vllm-metal
uv run python scripts/local/bakeoff_servers.py --candidate vllm-mlx
uv run python scripts/local/bakeoff_servers.py --candidate vllm-mlx \
    --label vllm-mlx-batching --server_arg=--continuous-batching
```

The harness exits non-zero when a gate fails and prints the gate table. Another model: `--model <directory>`. Another server flag: `--server_arg=<flag>` (repeatable).

## Iterating on this document

Every number on this page is generated. To update it:

1. Run the harness; open `runs/local_bakeoff/<label>.json`.
2. Copy the run into the `MEASURED` block of `scripts/doc/make_local_server_bakeoff_figures.py` (a new label adds a column and a bar series; give it a colour in `COLOURS`).
3. `uv run --no-sync python3 scripts/doc/make_local_server_bakeoff_figures.py` regenerates the figure and rewrites the tables between the `bakeoff:` markers. `--check` verifies without writing.
4. Edit the prose only where a conclusion changed.

To add a candidate server, add its command line to `candidate_argv()` in the harness. To add a gate, add it to `gates()` there and to `GATES` in the figure script.

## Open questions

- Does vllm-mlx pass with a different structured-output setting, or is the look-ahead rejection inherent to its matcher? Would it accept the schema if look-arounds were stripped client-side (which production does not need)?
- How do both behave with a 4-bit checkpoint, where memory stops being the constraint on a 32 GB machine?
- At what concurrency does vllm-metal's rate stop growing on this hardware?
- Does a schema that xgrammar accepts under vllm-metal 0.34 always behave the same under the older vLLM our image pins? A sample of production schemas run through both would answer it.

## Figure provenance

Regenerate: `uv run --no-sync python3 scripts/doc/make_local_server_bakeoff_figures.py`. Palette: the repository's blue / orange / aqua, checked for separation on every run; aqua is below 3:1 against white, so every bar carries its value as text.

| Figure | File | Content | Source |
|---|---|---|---|
| Output rate by workload shape | `assets/local-server-bakeoff-throughput.png` | completion tokens ÷ wall seconds per workload; a cross where a request failed | `MEASURED` block, from `runs/local_bakeoff/*.json` |

| Source | Link | Retrieved |
|---|---|---|
| vllm-metal | <https://github.com/vllm-project/vllm-metal> · <https://docs.vllm.ai/projects/vllm-metal/en/latest/> | 2026-12-01 |
| vllm-metal announcement | <https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0> | 2026-12-01 |
| vllm-mlx | <https://github.com/waybarrios/vllm-mlx> | 2026-12-01 |
| vLLM structured outputs | <https://docs.vllm.ai/en/latest/usage/structured_outputs.html> | 2026-12-01 |
| xgrammar | <https://github.com/mlc-ai/xgrammar> | 2026-12-01 |
| Qwen2.5-7B-Instruct (Apache-2.0) | <https://huggingface.co/Qwen/Qwen2.5-7B-Instruct> | 2026-12-01 |
