# vllm-metal or vllm-mlx: which server stands in for vLLM on a Mac

**Status:** Measured on 2026-12-01: one machine, one model, default settings. Evidence for [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md).
**Verdict:** vllm-metal. It passed 7 of 7 gates, and vllm-mlx passed 3 of 7.

## The question

A production worker runs a vLLM server with an OpenAI-compatible API. The client sends one kind of request: a chat completion with a JSON schema, several choices (`n`) and sampling fields that only vLLM has. **Which Apple Silicon server accepts that exact request, and answers as vLLM does?**

- [**vllm-metal**](https://github.com/vllm-project/vllm-metal) is a plugin of the vLLM project: vLLM's own frontend, scheduler and guided decoding on Metal kernels.
- [**vllm-mlx**](https://github.com/waybarrios/vllm-mlx) is an independent server on MLX, with its own engine and guided decoding.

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

*The first three columns are sums over the six workloads. The HTTP column is the whole server log. It also holds the four sampling requests and the client's two retries of each 5xx.*

Both servers loaded the original Hugging Face checkpoint (bf16 safetensors) from a local directory, offline. Neither needed a conversion.

## Method

The harness [`bakeoff_servers.py`](../../scripts/local/bakeoff_servers.py) builds no request. It subclasses the production client, [`vllm_client.py`](../../packages/sdfb-beam/src/sdfb_beam/handlers/vllm_client.py), and replaces only the server's command line. So each server got the request of a production worker:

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

- **Machine:** Apple M6, 12 cores, 32 GB, macOS 27.2.1. **Model:** Qwen2.5-7B-Instruct, 14.19 GiB.
- **Two schemas.** `record` is a table's row schema. Its nullable decimal has a regex with a look-ahead, as Pydantic writes it. `pool` is a list of strings with a regex on each item (an e-mail shape).
- **Three shapes per schema, three rounds each:** one request with `n=1`, one with `n=4`, and four threads with `n=4` (16 sequences).
- **Four sampling requests:** a seeded request sent twice, one with `top_p=1.0, top_k=0`, and one with `n=4` to compare its choices.
- **One server at a time.** The client uses any healthy server that lists the model, so a second launch on the machine would send its requests there. One contaminated run was discarded and repeated. The logs of the three runs hold only the harness's requests.

### Why each gate matters

| Gate | What depends on it |
| :-- | :-- |
| Original checkpoint, offline | Production reads the same files and never contacts the Hub |
| Served name | The client reuses a running server only when the name matches |
| Schema: every single request valid, and ≥ 99 % of all choices | The client drops JSON that does not parse; nothing repairs it. Single requests come first, so a server that refuses most requests cannot pass |
| `n=4` gives four choices | A pool build plans its calls on that number |
| Seed, `top_p`, `top_k` | A retry overrides the sampling values of the model |
| Four threads | Pools are built in parallel, so the server must batch |
| SIGTERM within 30 s | The client waits that long, then kills the process |

### Runs

<!-- bakeoff:runs:start -->
| Run | Command | Versions |
|---|---|---|
| vllm-metal 0.34.0 (`vllm-metal`) | `vllm serve · --max-model-len 8192 · --gpu-memory-utilization 0.7` | vllm 0.34.0+cpu · mlx 0.32.4 · mlx-lm 0.32.3.dev12 |
| vllm-mlx 0.6.0, default mode (`vllm-mlx`) | `vllm-mlx serve · --offline` | vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3 |
| vllm-mlx 0.6.0, continuous batching (`vllm-mlx-batching`) | `vllm-mlx serve · --offline · --continuous-batching` | vllm-mlx 0.6.0 · mlx 0.32.5 · mlx-lm 0.31.3 |
<!-- bakeoff:runs:end -->

## What failed on vllm-mlx

1. **A regex with a look-ahead is rejected (HTTP 500).** Each `record` request failed with `ConstrainedDecodingError: … look-around, including look-ahead and look-behind, is not supported`. Any table with a `NUMERIC` column has that regex. vllm-metal does not enforce it either: its decoder, xgrammar, logs `Lookahead assertion is not supported and is ignored` and continues, as production does.
2. **`n` is ignored.** A request with `n=4` returned one choice.
3. **Parallel requests fail.** The default mode serves one request and answers HTTP 503 to the others. With `--continuous-batching` it accepts four threads, but some requests end in a timeout (HTTP 504) or in item 4.
4. **A regex on list items did not limit the output.** Values broke the pattern, for example `mike smith.mike@example.org`, with a space. Several requests ran to the 2,048-token cap, and the server then refused its own answer (HTTP 422).
5. **The seed could not be tested.** The request failed for reason 4 first. Support for `seed` and `top_k` is unknown.

This does not make vllm-mlx a poor server. Its guided decoding is another implementation, so its results would not transfer to production.

## Throughput

![vllm-metal's output rate grows about ninefold from one to sixteen sequences; vllm-mlx completed no workload without a failed request](assets/local-server-bakeoff-throughput.png)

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

*Output tokens per second. A dash means that a request of the workload failed, so it has no rate.*

For one sequence the two servers are level: the answers that vllm-mlx finished ran at the same rate in its own log. The difference is batching.

**These rates say nothing about a production GPU.** What transfers is the shape: `n` choices and parallel calls are the cheap way to get tokens.

## Start, memory and stop

<!-- bakeoff:startup:start -->
| Run | Ready after | Footprint idle | Footprint peak | SIGTERM to exit | Decode rate in the server's own log (tokens/s) |
|---|--:|--:|--:|--:|---|
| vllm-metal 0.34.0 | 16.3 s | 16.51 GiB | 16.75 GiB | 0.4 s | about 10 with 1 running, 37 with 4, 90 with 16 |
| vllm-mlx 0.6.0, default mode | 10.3 s | 14.57 GiB | 16.06 GiB | 0.4 s | 9.6 to 10.5 on 11 completions; 5 ran to the 2048-token cap |
| vllm-mlx 0.6.0, continuous batching | 6.2 s | 14.64 GiB | not recorded | 1.0 s | 1.9 to 10.6 on 20 completions; 10 ran to the 2048-token cap |
<!-- bakeoff:startup:end -->

*Footprint is the physical memory of the server's processes, with the Metal allocations. vllm-metal reserves its KV cache at the start. The machine was short of memory, so vllm-metal made that cache smaller.*

## Also seen on vllm-metal

- The same seeded request gave the same answer twice.
- The four choices of `n=4` were all different. vLLM on CUDA once returned identical ones, so do not study the variety of choices on a Mac.
- It applies the model's `generation_config.json` (`top_k=20`, `top_p=0.8`, `repetition_penalty=1.05`), as vLLM does.

## Limits

- **One machine, one model, one day, three rounds.** This is a compatibility check with timings, not a benchmark. Other versions could change the rates. They are less likely to change the gates, which test the meaning of a request.
- **Two configurations of vllm-mlx.** Another flag, or another way to write `response_format`, might pass.
- **Not measured:** quantized weights, long contexts, prefix caching, large batches, streaming, tools, images, embeddings.
- **vllm-metal follows a newer vLLM than the production image.** The code family is the same, the version is not. No test compared a set of production schemas on both.

## Repeat the measurement

You need an Apple Silicon Mac with memory for the checkpoint and a few GiB more, [Homebrew](https://brew.sh), [uv](https://docs.astral.sh/uv/) and this repository.

```bash
# The servers, each in its own Python (neither supported 3.14)
brew tap vllm-project/vllm-metal https://github.com/vllm-project/vllm-metal
brew install vllm-project/vllm-metal/vllm-metal
uv tool install vllm-mlx --python 3.13

# The client library and the weights (one download)
uv sync --all-packages --group dev --extra local
scripts/local/bootstrap_macos.sh --weights

# One run per configuration; each writes runs/local_bakeoff/<label>.json
uv run python scripts/local/bakeoff_servers.py --candidate vllm-metal
uv run python scripts/local/bakeoff_servers.py --candidate vllm-mlx
uv run python scripts/local/bakeoff_servers.py --candidate vllm-mlx \
    --label vllm-mlx-batching --server_arg=--continuous-batching
```

The harness prints the gates and exits non-zero when one fails. `--model <directory>` changes the model, and `--server_arg=<flag>` adds a server flag.

The tables and the figure come from the `MEASURED` block of [`make_local_server_bakeoff_figures.py`](../../scripts/doc/make_local_server_bakeoff_figures.py). Copy a new run there and start the script. Do not edit the tables by hand.

## Sources

Read on 2026-12-01: [vllm-metal documentation](https://docs.vllm.ai/projects/vllm-metal/en/latest/) and [announcement](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0), [vLLM structured outputs](https://docs.vllm.ai/en/latest/usage/structured_outputs.html), [xgrammar](https://github.com/mlc-ai/xgrammar), [Qwen2.5-7B-Instruct](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct) (Apache-2.0).
**Full text:** [this page at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-12-01-local-llm-server-bakeoff.md).
