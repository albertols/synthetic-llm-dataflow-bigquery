# What a job records of its model side, what that costs, and how the GUI reads it

**Status:** Evidence for [ADR 0056](../adr/0056-model-side-telemetry.md), measured on the local stack on 2026-12-18. **Nothing here ran on Dataflow**: §11 lists what the first launch on an L4 has to show.
**Related:** [the fit that these rows describe](2026-12-11-b5-nemo-safe-synthesizer.md) (ADR 0054). [The GUI section](../../gui/README.md#the-five-tabs). **Commands:** [`LOCAL_STACK.md`](../LOCAL_STACK.md) §5 and §8.

## 1. Two tables and a tab

| Table | One row per | Built by |
|---|---|---|
| `adapter_fits` | table and job of an engine that fine-tunes | the fit stage, from the files beside the adapter (`read_fit`, `BuildAdapterFitRowDoFn`) |
| `serving_telemetry` | generation bundle and worker process | the end of the bundle (`serving_meter.py`, `generate.py::finish_bundle`) |

![A fit's row is built from its status and its files after a shuffle, then loaded best effort; generation waits for the fits and never for a row](../assets/diagrams/telemetry-fit-rows.svg)

Everything that the FINE-TUNING section shows is a row that a job wrote beside its `validation_runs` row. Both tables are optional. The decisions and their guards are in ADR 0056. This document has what the first rows showed.

**One thing differs from the plan.** In the plan, the end of a bundle waited for nothing. The first real launch then wrote a row that missed one request in six. The fix is a wait of a quarter of a second at most (§5).

## 2. What was measured, and what a laptop can say

`payments.transactions`, an open dataset of card payments, with `b5_nemo_safe_synthesizer` on TinyLlama 1.1B. The server is vllm-metal (vLLM 0.34.0) on an Apple M6 with 32 GB. Three launches of 300 rows wrote the first rows. Seven sweeps of three seeds, with 1,500 rows per launch, compare the sampler off and on.

| | A laptop says | It does not say |
|---|---|---|
| the rows | that they are written, match the launch's own log lines and add up | |
| the fit | a curve, a cap that ends it, and the lineage of a reuse | an L4's fit seconds |
| the server's histograms | that they land whole, and what a quantile from them means | an L4's latencies |
| the sampler's cost | whether a reading every 15 seconds shows in rows per second | an L4's rows per second, or the cost of `nvidia-smi`: a Mac has none, so the GPU columns are NULL |
| several processes on one worker | | which one samples on a real worker: the local runner has one process |

## 3. A fit's row: the curve, and the plan it was cut from

![The training loss of the first local fit falls from 0.86 at step 1 to 0.58 at step 30, where the time cap ends it; beside it a bar shows 30 steps run of 313 planned, 10 % of one pass](assets/fine-tuning-telemetry-fit-curve.png)

*The time cap ended the first local fit at step 30 of 313, with the loss still falling. The row has both: the curve that ran and the plan it was cut from.*

Before this record, a fit left its first and its last loss. The curve between them was one log line every thirty seconds. The row keeps one point per optimizer step in `progress`, at most 300: a longer curve is thinned and keeps its first and last point. `planned_steps`, `stopped_by` and `fit_seconds_cap` are columns. So "which adapters did the cap cut, and how early" is a `WHERE`.

<!-- fit:begin -->
| | the first local fit |
|---|---|
| base model | TinyLlama 1.1B, 1,109,059,584 parameters |
| adapter | rsLoRA, rank 32: 9,011,200 trainable (0.81%) |
| steps | 30 of 313 planned (10%) |
| ended by | the time cap: 922.5 s against `nemo.fit_seconds_cap: 900` |
| loss | 0.859 at step 1, 0.580 at step 30, lowest 0.569 |
| peak memory | 2.82 GB |
| weights file | 176 tensors, 36.1 MB, read from its header and its length |
<!-- fit:end -->

The real fit showed two things that the tests had not:

- **The trainer logged the loss of each step twice.** The first curve had 60 points for 30 steps. The fit now keeps one point per step (`sdfb_nemo/backend.py::FitWatch.on_log`).
- **The shape can be read without a weight.** The tensor count and the file size come from the header and the length of the weights file (`safetensors_shape`). ADR 0056 D6 requires this, because an adapter is as private as its training rows.

![Launch 1 fits the adapter and writes a row that says trained; launch 2 finds it in the store and writes a row that says reused and names launch 1](../assets/diagrams/adapter-lineage.svg)

*A reuse writes a row too, so an adapter's lineage is every row with its key.* The second launch wrote `reused`, and `trained_by_launch_run_id` named the first. So did each of the twenty-one launches of §9. None of them fitted anything, because the sampling period is not part of the fit key.

## 4. A serving row is a difference

![A counter of the tokens a server has written rises while a bundle runs and stands still between bundles; periodic readings every 15 seconds and one closing reading at the end of each bundle mark it, and each row is the rise between two closing readings](assets/fine-tuning-telemetry-windows.png)

*A row is the difference of two readings of a counter that only rises. So the rows of a job add up to what its server did, however they are grouped.*

**Intuition.** The server never says "this bundle used 44,200 tokens". It says how many tokens it wrote since it started, and the sampler reads that number twice.

**Formally.** For a cumulative series `C`, the row that ends at `t` holds `C(t) − C(t′)`. Here `t′` is the reading that closed the process's previous row. The sum of consecutive rows is then `C(last) − C(first)`. A reading lower than the one before means that the server started again, and the row takes the later reading whole.

vLLM's counters and histograms are cumulative ([metrics design](https://docs.vllm.ai/en/stable/design/metrics/)). A histogram is one counter per bucket bound, plus a sum and a count ([Prometheus](https://prometheus.io/docs/practices/histograms/)), so the same subtraction gives the distribution of a window. Code: `serving_meter.py::counter_gain`, `histogram_gain` and `Sampler.drain`.

| A column is | Read it as | Examples |
|---|---|---|
| a gain | **the sum** of the rows | `requests`, `completion_tokens`, `rows_valid`, `server_generation_tokens`, each bucket of `histograms` |
| a peak | **the maximum** | `kv_cache_peak`, `requests_running_peak`, `gpu_memory_used_peak_mib`, `request_seconds_max` |
| the server's | **per worker**, from the rows whose `sampler` is true | the histograms, the server's token counters, the GPU |

Compute a ratio after the sums, never as a mean over rows. The share of valid records is `SUM(rows_valid) / SUM(rows_drawn)`.

## 5. The closing reading

![Three launches as bars of their requests: with periodic readings only, 256 of 305 requests are in the row's histograms and 49 are not; with one more reading when the process goes idle, 256 of 303; when the end of the bundle asks for a reading, 306 of 306](assets/fine-tuning-telemetry-closing-reading.png)

*A row misses what the server answered since the last periodic reading, unless the end of the bundle asks for one more.*

<!-- closing:begin -->
| launch | at commit | requests | in the row's histograms |
|---|---|---:|---:|
| periodic readings only | `39401a2` | 305 | 256 |
| one more reading when idle | `4b8b16a` | 303 | 256 |
| the bundle's end asks for one | `f4fdc88` | 306 | 306 |

A row was read 20 ms after its bundle's last answer at `4b8b16a`, and 7 ms after it at `f4fdc88`, the closing reading included. On that third launch the server's count of generated tokens and the sum of the answers' `usage` are both 41,850.
<!-- closing:end -->

With readings 15 seconds apart and a generation of 34, the last reading was four seconds old when the bundle ended. The requests of those four seconds were in no row, and a job of one bundle would lose them for good.

1. **First try: a reading when the process goes idle.** It did not help. The row is read 20 ms after the last answer, before that reading is back.
2. **What works: the end of the bundle waits for one** (`Sampler.settle`), a quarter of a second at most. It waits only when its process has no other request in flight. The sampler's thread takes the reading, so a server that does not answer costs the bundle no more than that.

Each launch of §9 with the sampler on then matched the answers' own `usage`, to the token.

## 6. A quantile is read off the server's buckets

![The cumulative share of 1,514 requests by time to first token, drawn through the bounds of the server's buckets; the bucket from 100 to 250 ms holds 1,379 of them, and both p50 at 175 ms and p95 at 249 ms are read on the straight line inside it](assets/fine-tuning-telemetry-quantile.png)

*A latency quantile is an interpolation inside one bucket, and nine requests in ten of this launch fall in a single one.*

**Intuition.** The row does not hold 1,514 latencies. It holds how many requests were at or under each of a dozen bounds. A quantile is where a straight line between two of those bounds crosses the share you ask for.

**Formally.** Take cumulative counts `c₀ ≤ c₁` at bounds `b₀ < b₁`, and `N` observations. The `q` quantile is `b₀ + (b₁ − b₀)(qN − c₀)/(c₁ − c₀)`, for the first bucket with `c₁ ≥ qN`. This is Prometheus' [`histogram_quantile`](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile), which assumes that observations are spread evenly inside a bucket. Its error is [at most the width of that bucket](https://prometheus.io/docs/practices/histograms/). Code: `gui/packages/stats/src/histogram.ts::bucketQuantile`.

<!-- quantile:begin -->
| time to first token, at or under | requests | share |
|---|---:|---:|
| 20 ms | 0 | 0.0% |
| 40 ms | 2 | 0.1% |
| 60 ms | 26 | 1.7% |
| 80 ms | 53 | 3.5% |
| 100 ms | 71 | 4.7% |
| 250 ms | 1,450 | 95.8% |
| 500 ms | 1,514 | 100.0% |

The mean is 156 ms, the histogram's sum over its count, and it is exact. p50 is 175 ms and p95 249 ms, both read inside the bucket from 100 to 250 ms. It holds 1,379 of the 1,514 requests (91%). If they were spread evenly inside their buckets, their mean would be 178 ms, 22 ms more than it was.
<!-- quantile:end -->

So these requests sit low in their buckets, and nothing in the row says where.

| Pitfall | What the GUI does |
|---|---|
| A quantile is no finer than its bucket | Shows the bucket with each quantile, and draws the buckets beside it |
| The mean is exact and the quantiles are not | Shows the mean (`sum / count`) beside them, labelled as exact |
| Without its lower bound, the lowest bucket is taken to start at 0 | A row keeps every bound, the empty ones under the first observation too (`histogram_gain`) |
| A quantile past the last finite bound is that bound | Shows "at least" (`≥`), never a value |
| A quantile in the lowest bucket is half of its bound, whatever happened | Shows "at most" (`≤`). On the local rows the queue's mean is under a millisecond, and its interpolated median would read 150 ms |
| The histograms belong to a worker, never to a table | Shows latency on the job's page. An adapter's page has the client's request seconds |
| A quantile of quantiles is not a quantile | Adds the buckets of the rows first (§4) |

## 7. A row's timeline

![Over the 150 seconds of one bundle the server writes between 1,040 and 1,500 tokens a second in each 15-second period, 1,378 on average, with 59 to 64 completions in flight at every reading between the first and the last](assets/fine-tuning-telemetry-timeline.png)

*A row's timeline has one point per period: what the server wrote since the last one, and what each gauge showed.*

- **The rate of a period is again a difference** of two token counts (§4).
- **The gauges** are the KV cache, the completions that run and wait, and the GPU's use and memory. The row keeps each reading and the peak.
- **A timeline holds at most 300 points.** When it is full, every other point is dropped, and from then on every other reading is kept (`Sampler._note`). A long bundle gets a coarser timeline, never a longer row.

## 8. `serving.telemetry_sample_seconds`: `0` or seconds

![With 0, the model client counts its requests and the server and GPU columns are NULL; with 15 seconds, a sampler thread also reads the vLLM server and the GPU, and every column is filled](../assets/diagrams/telemetry-sample-seconds.svg)

This is the only new key, with a default of `15`. It is part of no cache key and no fit key: the launches of §9 used one stored adapter with both values.

| | `0` | `15` |
|---|---|---|
| `requests`, `request_seconds_*`, `prompt_tokens`, `completion_tokens` | yes | yes |
| the engine's tally (`rows_drawn`, `rows_valid`, `rejection_reasons`) | yes | yes |
| `sampler`, `samples` | false, NULL | true in one process per worker, and the number of readings |
| `server_*`, `histograms`, `timeline`, the peaks, the GPU | NULL | yes |
| threads added to a worker process | none | one daemon thread, which ends after three periods without a request |
| a wait at the end of a bundle | none | a quarter of a second at most (§5) |

NULL is not zero: a reader can tell "not sampled" from "nothing happened". A reading that fails is counted in `sample_errors`. Three failures in a row switch off the server's reading or the GPU's, each on its own.

## 9. What the sampler costs a generation

![Twenty-one launches as marks of their rows per second, in two rows: with no sampler the three launches that had the machine to themselves average 9.43, and with a reading every 15 seconds 9.46; the launches that shared the machine with other work are hollow and sit at or below them in both rows](assets/fine-tuning-telemetry-overhead.png)

*With a reading every 15 seconds, a generation writes rows as fast as with none: +0.3 % on the launches that had the machine to themselves. A cost under 1.6 % would not show.*

<!-- overhead:begin -->
| sweep | `telemetry_sample_seconds` | rows per second, launch by launch | tokens per second | the machine |
|---|---:|---|---|---|
| `off-a` | 0 | 8.99 · 9.03 · 8.92 | 1,239 · 1,253 · 1,229 | shared with a test run |
| `on-a` | 15 | 8.77 · 8.47 · 9.36 | 1,211 · 1,174 · 1,291 | 2 shared with a test run; 1 shared with the session's own commands |
| `off-b` | 0 | 9.33 · 9.34 · 9.43 | 1,288 · 1,282 · 1,305 | shared with the session's own commands |
| `on-b` | 15 | 9.31 · 9.33 · 9.17 | 1,284 · 1,281 · 1,268 | shared with the session's own commands |
| `on-c` | 15 | 9.05 · 9.06 · 9.34 | 1,248 · 1,254 · 1,285 | shared with the session's own commands |
| `off-c` | 0 | 9.38 · 9.48 · 9.42 | 1,295 · 1,315 · 1,296 | to itself |
| `on-d` | 15 | 9.44 · 9.39 · 9.54 | 1,303 · 1,303 · 1,312 | to itself |

- **The machine to itself** (`off-c`, `on-d`): 9.43 ± 0.05 rows per second with no sampler (n = 3). With a reading every 15 seconds: 9.46 ± 0.07 (n = 3). The difference is +0.03 (+0.3%). To be more than the spread between launches, it must exceed 0.15 (1.6%): **within noise**.
- **Every launch but those beside the test run**: 9.40 ± 0.06 rows per second with no sampler (n = 6). With a reading every 15 seconds: 9.30 ± 0.16 (n = 10). The difference is -0.10 (-1.1%). To be more than the spread between launches, it must exceed 0.12 (1.3%): **within noise**.
- **The counts agree** in 12 of the 12 launches with the sampler on: the server's generated tokens are the sum of the answers' `usage`.
- **The rows are as good.** Between `off-c` and `on-d`, `loop.py compare` finds that 0 of the evaluator's 37 readings moved by more than the spread between seeds.
- **The closing wait** is 0.25 s at most per bundle: 0.16% of these bundles' 159 seconds.
<!-- overhead:end -->

- **How it ran.** Seven sweeps of three seeds, with the two values in turn and one line of the config file between them. Every launch reused the stored adapter, so a launch is a generation and nothing else.
- **What else the machine did.** Five of the first six launches ran beside a run of the test suites and lost 4 to 10 %, with the sampler and without it. The next three sweeps ran beside small commands, and their slowest launches line up with those commands. That is a reading after the fact. So a last pair, `off-c` and `on-d`, ran back to back with the same seeds and nothing else on the machine. The claim rests on that pair.
- **The wider set agrees, and is weaker evidence.** There the sampler reads 1.1 % slower, inside its margin of 1.3 %. The other commands fell on seven "on" launches and three "off" ones, so that difference measures them as much as the sampler.
- **What bounds the cost from the other side:** one request to the server and one short process per period, on a separate thread. Then there is the closing wait.
- **What is on the request path, with or without a sampler:** two clock reads per request, and one addition under a lock per batch.
- **What this cannot say:** an L4's rows per second, and the cost of `nvidia-smi` there (§11).

## 10. The section in the GUI

Five views, six new named queries and three tables. The engine is part of the address, so a second engine that fine-tunes is a second sub-section.

| View | The question it answers | Reads |
|---|---|---|
| `/fine-tuning` | which engines fine-tune here (it opens the engine when there is one) | `fits.engines` |
| `/fine-tuning/$engine` | which adapters exist, which the cap cut, which jobs used them | `fits.list` |
| `…/adapters/$key` | how this fit went, what the adapter is, who trained and served it | `fits.forKeys`, `serving.forAdapters`, `runs.list` |
| `…/compare?keys=` | what differs between these adapters and the launches that trained them | the same three |
| `/fine-tuning/jobs/$id` | what this job's model server did, per table and per worker | `fits.forJob`, `serving.forJob`, `runs.list` |

![The adapters of an engine in mock mode: tiles for adapters, fits cut by the cap and the median share of steps run, the inventory with one row an adapter, and each fit's steps done against its plan](../../gui/docs/assets/finetuning-adapters-1440.png)

![One adapter in mock mode: the notice that the time cap ended its fit, the loss curve with the steps not run shaded, its shape, the base model's card and its lineage](../../gui/docs/assets/finetuning-adapter-1440.png)

![One job in mock mode: its totals, the phases of its fits and generations, what it did about each table's adapter, and the requests by table](../../gui/docs/assets/finetuning-job-1440.png)

*Mock mode: invented launches, no BigQuery ([how the screenshots were made](../../gui/docs/assets/README.md)).*

- **Every number has an (i)** with its formula, a good and a bad reading, where it misleads, and its source. The texts are in `gui/packages/contracts/src/concepts/finetuning.ts`.
- **The base model's card** comes from the compatibility registry ([ADR 0055](../adr/0055-serving-compatibility-registry.md)), exported with the repository, revision and licence of each checkpoint (`export_knobs.py::build_models`).

**The first look at real rows changed four things:**

| What it showed | What it shows now |
|---|---|
| "p50 150 ms" for a queue whose mean was under a millisecond | "at most" the bound, in the lowest bucket |
| a fit on the Mac as 11.7 % of an L4's memory | a share only for a fit that ran on that GPU, with GB and GiB in one unit |
| "older than the table" for an adapter whose rows name the launch that fitted it | who fitted it |
| five tabs that did not fit the top bar beside a BigQuery badge | new breakpoints, measured at every width from 390 to 1920 px |

## 11. What a launch on Dataflow has to show

Create the two tables first ([prerequisites](../DEPLOYMENT_PREREQUISITES.md#bigquery--datasets--tables)). Then check:

| It holds if | Read in |
|---|---|
| the job logs `telemetry_loaded` for both tables and no `telemetry_load_error` | the job's log |
| each fitted table has one row with `outcome = 'trained'` and the job's id in `trained_by_job_id`, and the next launch on the same sample writes `reused` and names it | `adapter_fits` |
| `sample_errors` is 0 and the GPU columns are not NULL where `sampler` is true | `serving_telemetry` |
| per worker, `SUM(server_generation_tokens)` equals `SUM(completion_tokens)` | `serving_telemetry` |
| on a worker with several SDK processes, only one has `sampler = true` at a time | `serving_telemetry`, by `worker` and `process` |
| `batch_msec` is what the launch before had, within the spread of two launches of one build | the metrics of the two jobs |

If the last line fails, set `serving.telemetry_sample_seconds: 0` first. It removes the thread and the wait, and keeps the client's columns.

## 12. Figure provenance

```bash
uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py         # the charts, with the palette check
uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py --doc   # the tables between the markers
```

The script's `MEASURED` block has every measured number, with its launch and commit. The raw rows are in `runs/local_loop/` and `runs/local_history/` (local, gitignored). `fine-tuning-telemetry-windows.png` is a concept figure without a measured number.

Sources, read 2026-12-18: vLLM, [production metrics](https://docs.vllm.ai/en/stable/usage/metrics/) and [metrics design](https://docs.vllm.ai/en/stable/design/metrics/). Prometheus, [`histogram_quantile`](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile) and [histograms and summaries](https://prometheus.io/docs/practices/histograms/). ADR 0056 cites the adapter methods and the format of the weights file.
