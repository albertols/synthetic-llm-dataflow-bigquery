# What a job records of its model side, what that costs, and how the GUI reads it

**Status:** EVIDENCE for [ADR 0056](../adr/0056-model-side-telemetry.md), measured on the local stack on 2026-12-18. The two tables, the sampler and the GUI section are in, with tests. **Nothing here has run on Dataflow**: §11 lists what the first launch on an L4 has to show.
**One thing differs from the plan this started from.** The plan had the end of a bundle copy memory and wait for nothing. The first real launch showed a row that missed one request in six, and the fix is a wait of a quarter of a second at most (§5).
**Companions:** [the `b5_nemo_safe_synthesizer` design](2026-12-11-b5-nemo-safe-synthesizer.md) (ADR 0054: the fit these rows describe) · [ADR 0042](../adr/0042-self-hosted-platform-gui.md) (how the GUI may read) · commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §5 and §8 · the section itself: [`gui/README.md`](../../gui/README.md#the-five-tabs).

## 1. Two tables and a tab

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  subgraph fit["🧊 once a table: the fit"]
    F["🔀 FitAdapter<br/>trains or finds"]:::beam
    S[("🪣 adapter store<br/>manifest · curve · origin")]:::store
    B["🔀 BuildAdapterFitRow<br/>off the gate"]:::beam
  end
  subgraph gen["🔥 every bundle: generation"]
    G["🔀 Generate<br/>counts its requests"]:::beam
    V["🧠 vLLM server<br/>cumulative /metrics"]:::gpu
    P["⚙️ sampler thread<br/>one process a worker"]:::cpu
  end
  L["🔀 load, best effort<br/>one job a table"]:::beam
  T1[("🗄️ adapter_fits<br/>a row per job and table")]:::store
  T2[("🗄️ serving_telemetry<br/>a row per bundle")]:::store
  W["⚙️ GUI server<br/>named SELECTs"]:::cpu
  U["⚪ FINE-TUNING<br/>adapters · fits · jobs"]:::data

  F --> S --> B --> L
  G --> V
  V -.-> P
  P --> G
  G --> L
  L --> T1 --> W
  L --> T2 --> W
  W --> U
```

*Claim: everything the section shows is a row some job wrote beside its `validation_runs` row; the GUI gains two tables to read and no new way to read.*

- **`adapter_fits`** holds one row per job and table of an engine that fine-tunes: the adapter's shape, the fit's report and its loss curve, and whether this job trained the adapter or found it. The fit stage builds it from the files beside the adapter (`b5_nemo_safe_synthesizer/telemetry.py::read_fit`, `sdfb_beam/dofns/telemetry.py::BuildAdapterFitRowDoFn`).
- **`serving_telemetry`** holds one row per generation bundle and worker process: the requests the table's model client made, what the engine did with the answers, and what the model server did meanwhile (`sdfb_beam/handlers/serving_meter.py`, `sdfb_beam/dofns/generate.py::finish_bundle`).
- **Both are optional.** A project without one is told once per launch (`telemetry_table_skipped`, with the `bq mk` line) and runs the graph it had. A load that fails costs a WARNING. The decisions and their guards are ADR 0056 D1 to D8; this document is what the rows showed when they were first written.

## 2. What was measured, and what a laptop can say

`payments.transactions` (card payments, an open dataset of the local loop) with `b5_nemo_safe_synthesizer` on TinyLlama 1.1B, served by vllm-metal (vLLM 0.34.0) on an Apple M6 with 32 GB. Three launches of 300 rows wrote the first rows; seven sweeps of three seeds, 1,500 rows a launch, compare the sampler off and on.

| | A laptop says | It does not |
|---|---|---|
| the rows | that they are written, hold what the launch's own log lines hold, and add up | |
| the fit | a curve, a cap that ends it, and the lineage of a reuse | an L4's fit seconds |
| the server's histograms | that they land whole, and what a quantile read off them means | an L4's latencies |
| what the sampler costs | whether a thread that reads the server every 15 seconds shows in rows per second | an L4's rows per second; what `nvidia-smi` costs (a Mac has none: the GPU columns are NULL here) |
| several processes on one worker | | which of them samples, on a real worker: the local runner has one process |

## 3. A fit's row: the curve, and the plan it was cut from

![The training loss of the first local fit falls from 0.86 at step 1 to 0.58 at step 30, where the time cap ends it; beside it a bar shows 30 steps run of 313 planned, 10 % of one pass](assets/fine-tuning-telemetry-fit-curve.png)

*Claim: the time cap ended the first local fit at step 30 of 313 with the loss still falling, and the row says both: the curve it ran and the plan it was cut from.*
Before this record a fit left two numbers of its loss, the first and the last, and the curve in between was one log line every thirty seconds, kept as long as the log is. The row keeps one point per optimizer step in `progress` (at most 300: a longer curve is thinned, keeping its first point and its last), and `planned_steps`, `stopped_by` and `fit_seconds_cap` as columns, so "which adapters did the cap cut, and how far in" is a `WHERE`.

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

Two things the real fit showed that the tests had not:

- **The trainer logged each step's loss twice**, so the first curve had 60 points for 30 steps. The fit now keeps one point a step (`sdfb_nemo/backend.py::FitWatch.on_log`).
- **The adapter's shape is read without reading a weight.** The tensor count and the file's size come from the weights file's header and its length (`sdfb_core/telemetry.py::safetensors_shape`), as ADR 0056 D6 requires: an adapter is as private as the rows it was trained on.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  A["🔀 launch 1<br/>fits the adapter"]:::beam
  K[("🪣 adapter 28bbc806<br/>curve · origin")]:::store
  B["🔀 launch 2<br/>finds it"]:::beam
  C["🔀 every later launch<br/>finds it"]:::beam
  R1["⚪ row: trained"]:::data
  R2["⚪ row: reused<br/>names launch 1"]:::data
  R3["⚪ row: reused<br/>names launch 1"]:::data
  A --> K
  K --> B
  K --> C
  A --> R1
  B --> R2
  C --> R3
```

*Claim: a reuse writes a row too, so an adapter's lineage is every row with its key.* The second launch found the adapter and wrote `reused` with `trained_by_launch_run_id` naming the first; so did each of the twenty-one launches of §9, which is also why none of them fitted anything: the sampling period is in no fit key.

## 4. A serving row is a difference

![A counter of the tokens a server has written rises while a bundle runs and stands still between bundles; periodic readings every 15 seconds and one closing reading at the end of each bundle mark it, and each row is the rise between two closing readings](assets/fine-tuning-telemetry-windows.png)

*Claim: a row is the difference of two readings of a counter that only rises, so the rows of a job add up to what its server did, whatever they are grouped by.*
**Intuition.** The server never says "this bundle used 44,200 tokens". It says how many tokens it has written since it started, and the sampler reads that number twice. **Formally.** For a cumulative series `C`, the row that ends at `t` holds `C(t) − C(t′)`, where `t′` is the reading that closed the process's previous row; consecutive rows telescope, so their sum is `C(last) − C(first)`. A reading lower than the one before is a server that started again, and the row takes the later reading whole. vLLM's counters and histograms are cumulative by design ([vLLM, Metrics design](https://docs.vllm.ai/en/stable/design/metrics/)); a histogram is a set of such counters, one per bucket bound, plus a sum and a count ([Prometheus, Histograms and summaries](https://prometheus.io/docs/practices/histograms/)), so the same subtraction gives the distribution of a window. Implemented in `serving_meter.py::counter_gain`, `histogram_gain` and `Sampler.drain`.

One rule follows, and every query and chart of the section uses it:

| A column is | Read it as | Examples |
|---|---|---|
| a gain | **sum** the rows | `requests`, `completion_tokens`, `rows_valid`, `server_generation_tokens`, each bucket of `histograms` |
| a peak | take the **maximum** | `kv_cache_peak`, `requests_running_peak`, `gpu_memory_used_peak_mib`, `request_seconds_max` |
| the server's | **per worker**, from the rows whose `sampler` is true | the histograms, the server's token counters, the GPU |

A ratio is computed after the sums, never averaged over rows: the share of valid records is `SUM(rows_valid) / SUM(rows_drawn)`, and a quantile is read off the summed buckets (§6).

## 5. The closing reading

![Three launches as bars of their requests: with periodic readings only, 256 of 305 requests are in the row's histograms and 49 are not; with one more reading when the process goes idle, 256 of 303; when the end of the bundle asks for a reading, 306 of 306](assets/fine-tuning-telemetry-closing-reading.png)

*Claim: a bundle's row misses what the server answered since the last periodic reading, unless the end of the bundle asks for one more.*

<!-- closing:begin -->
| launch | at commit | requests | in the row's histograms |
|---|---|---:|---:|
| periodic readings only | `39401a2` | 305 | 256 |
| one more reading when idle | `4b8b16a` | 303 | 256 |
| the bundle's end asks for one | `f4fdc88` | 306 | 306 |

A row was read 20 ms after its bundle's last answer at `4b8b16a`, and 7 ms after it at `f4fdc88`, the closing reading included. On that third launch the server's count of generated tokens and the sum of the answers' `usage` are both 41,850.
<!-- closing:end -->

The plan read "the end of a bundle copies memory; the snapshot is the sampler's last reading". With readings 15 seconds apart and a generation of 34, the last reading was four seconds old when the bundle ended, and the requests answered in those four seconds were in no row: a job of one bundle would have lost them for good.

- **A reading when the process goes idle did not help.** The sampler took one as soon as no request was in flight, but the row is read 20 ms after the last answer, before that reading is back.
- **So the end of a bundle waits for it**, a quarter of a second at most (`Sampler.settle`), and only when its process has no other request in flight: a process whose other bundles are still generating is not held. The reading is taken on the sampler's thread, so a server that does not answer costs the bundle that quarter of a second and not the reading's own timeout.
- **What it buys.** On the third launch the row was read 7 ms after the last answer, the closing reading included, and the server's count of generated tokens was the sum of the answers' own `usage`, to the token. The same held in every launch of §9 that had the sampler on.

## 6. A quantile is read off the server's buckets

![The cumulative share of 1,514 requests by time to first token, drawn through the bounds of the server's buckets; the bucket from 100 to 250 ms holds 1,379 of them, and both p50 at 175 ms and p95 at 249 ms are read on the straight line inside it](assets/fine-tuning-telemetry-quantile.png)

*Claim: a latency quantile is an interpolation inside one of the server's buckets, and nine requests in ten of this launch fall in a single bucket.* The row itself shows what that assumption costs: spread evenly inside their buckets these requests would average more than their exact mean (the numbers are under the table), so they sit low in their buckets, and nothing in the row says where.
**Intuition.** The row does not hold 1,514 latencies. It holds how many requests were at or under each of a dozen bounds, and a quantile is where a straight line between two of those bounds crosses the share asked for. **Formally.** With cumulative counts `c₀ ≤ c₁` at bounds `b₀ < b₁` and `N` observations, the `q` quantile is `b₀ + (b₁ − b₀)(qN − c₀)/(c₁ − c₀)` for the first bucket with `c₁ ≥ qN`: Prometheus' `histogram_quantile`, which "assumes a uniform distribution of observations within the bucket" ([Prometheus, Query functions](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile)). Its error "is limited by the width of the bucket the quantile is located in" ([Histograms and summaries](https://prometheus.io/docs/practices/histograms/)). Implemented in `gui/packages/stats/src/histogram.ts::bucketQuantile`, on the sum of the rows' buckets.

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

Mean 156 ms (the histogram's sum over its count: exact). p50 175 ms and p95 249 ms are both read inside the bucket from 100 to 250 ms, which holds 1,379 of the 1,514 requests (91%). Spread evenly inside their buckets, as the interpolation assumes, these requests would average 178 ms: 22 ms more than they did.
<!-- quantile:end -->

What that means for a reader, and what the section does about each:

| Pitfall | In the GUI |
|---|---|
| a quantile is no finer than its bucket | every quantile is shown with the bucket it was read in, and the buckets are drawn beside it |
| the mean is exact and the quantiles are not | the mean (`sum / count`) is shown next to them, labelled as the one exact number |
| the lowest bucket is taken to start at 0 unless its lower bound is known | a row keeps every bound of the server's buckets, the empty ones under the first observation included (`histogram_gain`) |
| a quantile past the last finite bound is that bound | it is shown as "at least" (`≥`), never as a value |
| a quantile in the lowest bucket is half that bucket's bound, whatever happened | it is shown as "at most" the bound (`≤`): on the local rows the queue's mean is under a millisecond and its interpolated median would read 150 ms |
| the histograms are the server's: per worker, never per table | the latency panel is on the job's page and on a worker's rows; an adapter's page shows the client's own request seconds |
| a quantile of quantiles is not a quantile | buckets are summed across rows first (§4) |

## 7. A row's timeline

![Over the 150 seconds of one bundle the server writes between 1,040 and 1,500 tokens a second in each 15-second period, 1,378 on average, with 59 to 64 completions in flight at every reading between the first and the last](assets/fine-tuning-telemetry-timeline.png)

*Claim: a row's timeline holds one reading a period: what the server wrote between two of them, and the gauges each one saw.*
The token counters are cumulative, so the rate of a period is again a difference (§4). The KV cache, the completions running and waiting, and the GPU's utilisation and memory are gauges: the row keeps what each reading saw and the peak. A timeline holds at most 300 points: when it is full every other point is dropped and from then on every other reading is kept (`Sampler._note`), so a long bundle keeps a coarser timeline, never a longer row. On a Mac the two GPU series are NULL.

## 8. `serving.telemetry_sample_seconds`: `0` | seconds

The one key this adds (default `15`). It is in no cache key and no fit key: the twenty-one launches of §9 used one stored adapter under both values.

**`0`: the requests are counted and nothing reads the server.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  G["🔀 Generate<br/>a bundle"]:::beam
  C["⚙️ model client<br/>requests · seconds · tokens"]:::cpu
  V["🧠 vLLM server"]:::gpu
  R[("🗄️ row<br/>client and engine columns")]:::store
  G --> C --> V
  C --> R
```

**A number of seconds: one thread a process reads the server that often, while requests are in flight.**

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599

  G["🔀 Generate<br/>a bundle"]:::beam
  C["⚙️ model client<br/>requests · seconds · tokens"]:::cpu
  V["🧠 vLLM server"]:::gpu
  P["⚙️ sampler thread<br/>every period"]:::cpu
  N["⚙️ nvidia-smi<br/>every period"]:::cpu
  R[("🗄️ row<br/>+ server and GPU columns")]:::store
  G --> C --> V
  V -.->|"GET /metrics"| P
  N -.-> P
  C --> R
  P --> R
```

| | `0` | `15` |
|---|---|---|
| `requests`, `request_seconds_*`, `prompt_tokens`, `completion_tokens` | yes | yes |
| the engine's tally (`rows_drawn`, `rows_valid`, `rejection_reasons`) | yes | yes |
| `sampler`, `samples` | false, NULL | true in one process a worker, the readings the row rests on |
| `server_*`, `histograms`, `timeline`, the peaks, the GPU | NULL | yes |
| threads added to a worker process | none | one daemon thread, which ends after three periods with no request in flight |
| a wait at the end of a bundle | none | a quarter of a second at most (§5) |

NULL, not zero: a reader can tell "not sampled" from "nothing happened". A reading that fails is counted in `sample_errors`; the server's reading and the GPU's are each switched off after three failures in a row.

## 9. What the sampler costs a generation

![Twenty-one launches as marks of their rows per second, in two rows: with no sampler the three launches that had the machine to themselves average 9.43, and with a reading every 15 seconds 9.46; the launches that shared the machine with other work are hollow and sit at or below them in both rows](assets/fine-tuning-telemetry-overhead.png)

*Claim: with the sampler reading the server every 15 seconds, a generation writes rows as fast as with it off: +0.3 % on the launches that had the machine to themselves, where nothing under 1.6 % can be told from the spread between launches.*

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

- **The machine to itself** (`off-c`, `on-d`): no sampler 9.43 ± 0.05 rows per second (n = 3), a reading every 15 seconds 9.46 ± 0.07 (n = 3); the difference is +0.03 (+0.3%) and must exceed 0.15 (1.6%) to be more than the spread between launches: **within noise**.
- **Every launch but those beside the test run**: no sampler 9.40 ± 0.06 rows per second (n = 6), a reading every 15 seconds 9.30 ± 0.16 (n = 10); the difference is -0.10 (-1.1%) and must exceed 0.12 (1.3%) to be more than the spread between launches: **within noise**.
- In 12 of the 12 launches with the sampler on, the server's own count of generated tokens is the sum of the answers' `usage`, to the token.
- What those two sweeps landed is the same too: `loop.py compare` finds 0 of the evaluator's 37 readings moved by more than the spread between seeds.
- The one wait the sampler adds is 0.25 s at most at the end of a bundle: 0.16% of these bundles' 159 seconds.
<!-- overhead:end -->

- **How it was run.** Seven sweeps of three seeds, the two values alternated, differing in one line of the launch's config file. Every launch reused the stored adapter, so a launch is a generation and nothing else.
- **What else the machine did is part of the record.** Five of the first six launches ran beside this session's own gate run (its file scan, then its test suites) and lost 4 to 10 %, with the sampler and without. The next three ran while the same session was writing files and running small commands (a query to the emulator, an analysis script), and the slowest launches among them line up with those commands. That is a reading after the fact, so a last pair was run with nothing else on the machine, same seeds, back to back: `off-c` and `on-d` are the pair the claim rests on.
- **The wider set agrees, and is the weaker evidence.** Over every launch but those beside the gate run the sampler reads 1.1 % slower, inside its margin of 1.3 %. The session's own commands fell on seven "on" launches and three "off" ones, so that difference measures the session as much as the sampler.
- **What this cannot say.** A cost under 1.6 % would not show here. What bounds it from the other side is what the sampler does: one request to the server a period and one short process, on a thread of its own, and a wait of a quarter of a second at most at the end of a bundle. Nor does a laptop give an L4's rows per second or what `nvidia-smi` costs there: both wait for a launch on Dataflow (§11).
- **What is on the request path, with or without a sampler.** Two clock reads a request and one addition under a lock a batch.

## 10. The section in the GUI

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  E["⚪ /fine-tuning<br/>engines that fine-tune"]:::data
  A["⚪ an engine<br/>its adapters"]:::data
  D["⚪ an adapter<br/>fit · shape · lineage"]:::data
  C["⚪ compare<br/>2 to 12 adapters"]:::data
  J["⚪ a job<br/>what its server did"]:::data
  Q["⚙️ named queries<br/>fits.* · serving.*"]:::cpu
  T[("🗄️ adapter_fits<br/>serving_telemetry<br/>validation_runs")]:::store

  E --> A --> D
  A --> C
  D --> J
  A --> J
  E -.-> Q
  D -.-> Q
  J -.-> Q
  Q --> T
```

*Claim: five views, six new named queries, three tables; the engine is a part of the address, so a second engine that fine-tunes is a second sub-section and no new code path.*

| View | The question it answers | Reads |
|---|---|---|
| `/fine-tuning` | which engines fine-tune here (goes straight to the engine when there is one) | `fits.engines` |
| `/fine-tuning/$engine` | which adapters exist, which the cap cut, which jobs used them | `fits.list` |
| `…/adapters/$key` | how this adapter's fit went, what it is, what it sits on, who trained and served it | `fits.forKeys`, `serving.forAdapters`, and the existing `runs.list` |
| `…/compare?keys=` | what differs between these adapters and the launches that trained them | the same three; the settings are `validation_runs.config` |
| `/fine-tuning/jobs/$id` | what this job's model server did, per table and per worker | `fits.forJob`, `serving.forJob`, `runs.list` |

![The adapters of an engine in mock mode: tiles for adapters, fits cut by the cap and the median share of steps run, the inventory with one row an adapter, and each fit's steps done against its plan](../../gui/docs/assets/finetuning-adapters-1440.png)

![One adapter in mock mode: the notice that the time cap ended its fit, the loss curve with the steps not run shaded, its shape, the base model's card and its lineage](../../gui/docs/assets/finetuning-adapter-1440.png)

![One job in mock mode: its totals, the phases of its fits and generations, what it did about each table's adapter, and the requests by table](../../gui/docs/assets/finetuning-job-1440.png)

*The three captures are the GUI's own Playwright tests in mock mode: invented launches, no BigQuery ([provenance](../../gui/docs/assets/README.md)).*

- **Every number has an (i).** The concept file (`gui/packages/contracts/src/concepts/finetuning.ts`, namespace `ft:`) is the section's catalogue: per number its formula, what a good and a bad reading look like, where it misleads, and the primary source. §4's rule and §6's pitfalls are entries of it.
- **The base model's card is the compatibility registry's** ([ADR 0055](../adr/0055-serving-compatibility-registry.md)): context, dtype, weights and what the GPU profiles allow, exported with the hub repository, pinned revision and licence each checkpoint was staged from (`scripts/gui/export_knobs.py::build_models`). The link opens the checkpoint's own card in the browser; nothing in the pipeline or the GUI server fetches it.
- **A table that is not there is an empty section that says so.** The two tables are optional, so a query of a missing one answers as empty with a note naming the table and its schema file; any other failure is the query's own.
- **What reading real rows changed.** The first look at the local launches in the section moved four things: a queue whose mean was under a millisecond read "p50 150 ms" (the lowest bucket is now "at most its bound"); a fit on the Mac read as 11.7 % of an L4's memory (a share is now shown only for a fit that ran on the card, and GB are compared with GiB in one unit); an adapter whose rows name the launch that fitted it read "older than the table" (it now says who fitted it); and five tabs did not fit the top bar beside a BigQuery badge (its breakpoints were measured again, at every width from 390 to 1920 px).
- **On the local stack** the same pages read the loop's history: `scripts/local/stack.sh gui` after any `loop.py run` with this engine ([`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8).

## 11. What a launch on Dataflow has to show

None of this is run yet: this laptop has no access to the project. Before the launch, two `bq mk` lines ([`docs/DEPLOYMENT_PREREQUISITES.md`](../DEPLOYMENT_PREREQUISITES.md), step 4e). After it:

| It holds if | Read in |
|---|---|
| the job logs `telemetry_loaded into=adapter_fits` and `into=serving_telemetry`, and no `telemetry_load_error` | the job's log |
| each fitted table has one `adapter_fits` row with `outcome = 'trained'` and the job's id in `trained_by_job_id`; the next launch on the same sample writes `reused` naming it | `adapter_fits` |
| `sample_errors` is 0 and the GPU columns are not NULL on the rows whose `sampler` is true: `/metrics` and `nvidia-smi` answered inside their timeouts on an L4 | `serving_telemetry` |
| per worker, `SUM(server_generation_tokens)` is `SUM(completion_tokens)` of that worker's rows, as on the laptop | `serving_telemetry` |
| on a worker with several SDK processes, exactly one has `sampler = true` at a time | `serving_telemetry`, by `worker` and `process` |
| the launch's `batch_msec` is what the launch before it had, within what two launches of one build differ by | the two jobs' metrics |

If the last line fails, `serving.telemetry_sample_seconds: 0` in the launch's config is the first thing to try: it removes the thread and the wait and keeps the client's columns.

## 12. Figure provenance

```bash
uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py           # the figures, with the palette check
uv run --no-sync python3 scripts/doc/make_fine_tuning_telemetry_figures.py --doc     # the tables above
```

Every measured number is in the script's `MEASURED` block, with the launch and the commit each came from. Raw evidence: `runs/local_loop/<RUN>/` and `runs/local_history/<RUN>/generation/{adapter_fits,serving_telemetry}.jsonl` (local, gitignored). Palette: blue for the reference or what is kept, aqua for the sampler on, orange for what is lost; the script prints its separation check on every run.

| Figure | File | Content |
|---|---|---|
| Fit curve | `assets/fine-tuning-telemetry-fit-curve.png` | the loss by step and the steps run of the plan, MEASURED |
| Windows | `assets/fine-tuning-telemetry-windows.png` | a cumulative counter, its readings and two rows: CONCEPT |
| Closing reading | `assets/fine-tuning-telemetry-closing-reading.png` | requests in a row's histograms, three launches, MEASURED |
| Quantile | `assets/fine-tuning-telemetry-quantile.png` | one row's time-to-first-token buckets and two quantiles, MEASURED |
| Timeline | `assets/fine-tuning-telemetry-timeline.png` | one row's readings: tokens a second and completions in flight, MEASURED |
| Overhead | `assets/fine-tuning-telemetry-overhead.png` | rows per second, launch by launch, sampler off and on, MEASURED |
| The section | `gui/docs/assets/finetuning-*.png` | Playwright captures in mock mode ([provenance](../../gui/docs/assets/README.md)) |

Sources, read 2026-12-18: vLLM, [Production metrics](https://docs.vllm.ai/en/stable/usage/metrics/) and [Metrics design](https://docs.vllm.ai/en/stable/design/metrics/) (the series, and that they are cumulative); Prometheus, [`histogram_quantile`](https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile) (the interpolation, the lowest and the highest bucket) and [Histograms and summaries](https://prometheus.io/docs/practices/histograms/) (cumulative buckets, `_sum` and `_count`, the error of a quantile). The adapter methods and the weights file's format are cited in ADR 0056.
