# The local loop at a million rows: what the BigQuery emulator carries

**Status:** ACCEPTED, measured on an Apple M6 / 32 GB (2026-12-03). It records the scale ladder of the local inner loop, where the emulator broke and what fixed it, and the answer to one question: does the loop need another store than the BigQuery emulator to work at a million rows?
Decision of record: [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D13 to D15. Commands: [`docs/LOCAL_STACK.md`](../LOCAL_STACK.md) §8 and §10. Companion: [the engines' baseline on the local loop](2026-12-03-local-inner-loop-baseline.md), the readings this loop produces at its default size.

## 1. The question

The loop was built at 24,000 source rows and 5,000 generated. An engine change has to be judged on more than that: a rule that holds on 5,000 rows can break on the tail of a million, and a launch that is quick at 5,000 says nothing about one that is not. Three stores were on the table for the rows, in this order:

```mermaid
flowchart LR
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  Q{{"🛡️ the gate:<br/>a million rows"}}:::cpu
  B[("🗄️ BigQuery emulator<br/>source and landed")]:::store
  F[("📄 files<br/>landed rows only")]:::data
  P[("🗄️ PostgreSQL<br/>a second source IO")]:::data
  Q -- "neither side blocks" --> B
  Q -. "the sink blocks" .-> F
  Q -. "the source blocks" .-> P
```

The BigQuery emulator is the first choice because it is the only one of the three that runs the production path unchanged: the reference `SELECT`, the live DDL, `WriteToBigQuery` with load jobs, `validation_runs`. Files for landed rows would replace the sink; PostgreSQL would add a source and a sink the deployment does not have, and with them a seam across six read paths. Each is worth building only if the emulator cannot carry the rows.

**The answer is the first branch.** With three changes outside `packages/` the emulator carries a million source rows and a million generated ones, well inside the VM, and neither fallback was built. §2 has the numbers, §3 what broke on the way.

## 2. Evidence: the ladder

Each rung is one `loop.py run --fresh`: reset the emulators, seed the source at that size, launch, read back, evaluate, score.

```bash
uv run python scripts/local/loop.py run --table trips --source_dataset nyc_taxi \
    --fresh --source_rows 1200000 --num_rows 1000000 --label ladder -- --client_type=fake --seed=7
```

The source is the `trips` skew scenario at each size, real NYC taxi trips (`--source_rows` above what the two public files hold gives every trip in them). The fake client stands in for the model without changing what is measured: at the product's defaults no column of this table needs an LLM call, so the rows are the engine's own. One rung runs with the model server up, for the memory it takes beside everything else.

![Seconds per stage, by rung](assets/local-scale-ladder-seconds.png)

*Claim: a million generated rows go through the whole loop on the emulators in minutes, and no one stage is most of it.*

![Peak memory, by rung](assets/local-scale-ladder-memory.png)

*Claim: at a million rows the BigQuery emulator stays well inside the VM; the largest holder of memory is the pipeline's own process, which runs on the Mac and not in the VM.*

LADDER_TABLE

How to read it:

- **Seeding and landing grow with the rows; evaluating does not.** Above `--eval_rows` the evaluator sees 100,000 rows per side whatever the table holds (§4), so its time is flat from the second rung on.
- **Export is the stage that grows fastest.** It is two queries that sort a whole table by a hash of each row, one per side, on an engine with no indexes.
- **The emulator's memory is no longer the limit.** What it holds at rest is small; what used to kill it was one load job (§3).
- **The pipeline's process is.** `FnApiRunner` runs the pipeline in one process and holds a bundle's rows in it. This is the local runner's cost, not the engine's: on Dataflow the same rows are spread over workers.

## 3. Where it broke, and why

The first attempt at the top rung ended with the emulator killed for memory while the generated rows were landing. The source had loaded without trouble.

```mermaid
flowchart TB
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  subgraph BEFORE["❌ as staged: one job"]
    direction LR
    W1["🔀 WriteToBigQuery<br/>FILE_LOADS"]:::beam --> O1[("🪣 one object<br/>every landed row")]:::store
    O1 -- "one load job" --> E1[("🗄️ emulator<br/>reads it whole")]:::store
  end
  subgraph AFTER["✅ through the shim: parts"]
    direction LR
    W2["🔀 WriteToBigQuery<br/>FILE_LOADS"]:::beam --> O2[("🪣 one object<br/>every landed row")]:::store
    O2 --> S["⚙️ shim<br/>splits on line ends"]:::cpu
    S -- "part 1: caller's disposition" --> E2[("🗄️ emulator")]:::store
    S -- "parts 2…: append" --> E2
    S -- "last part: caller's job id" --> E2
  end
```

- **The emulator reads a load job's whole input into memory before it writes a row.** `WriteToBigQuery` stages a table as newline-delimited JSON and loads it with one job; a million landed rows are a single object of half a gigabyte, and decoding it took more heap than the VM has. The stored table is a fraction of that.
- **So a large load is handed over in parts.** `emulator_shims._split_large_beam_loads` wraps the one Beam function that submits a load job. A job whose input is larger than 64 MiB is split on line ends into parts of about 48 MiB and run one after another: the first with the caller's write disposition, the rest appending, the last under the caller's job id, which is the job Beam then waits for. Smaller jobs, and jobs in another format, go through untouched. The sink is still `WriteToBigQuery` with load jobs and nothing in `packages/` changes, which is the reason [ADR 0047](../adr/0047-local-macos-inference-and-emulators.md) D10 gave for a shim over a local sink.
- **The seed loads the same way.** `seed_emulators.load_table` stages and loads 100,000 rows at a time instead of one object per table.
- **The VM was a quarter of the size it could be.** Colima's default is 2 GiB; `stack.sh` now starts it at 8 and sets the emulator's Go heap limit from the VM it finds (ADR 0047 D14). The same change is what lets the RAG chunk store stay on.

One more consumer showed up and needed no fix: while Beam uploads that one staged object, the GCS emulator holds several copies of it in memory, then writes it to the VM's disk and lets go. At the sizes here that is inside the VM; it is the next thing to look at if a staged object ever grows past a gigabyte.

## 4. The knobs

### `--eval_rows`: evaluate on a sample, count the whole

The evaluator's offline mode holds both sides of a table in memory, and every row the loop reads back is a query result the emulator keeps. Both grow with the table; neither needs to.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  subgraph WHOLE["table ≤ --eval_rows, or --eval_rows 0, or a relational launch"]
    direction LR
    T1[("🗄️ both tables")]:::store -- "every row" --> E1["🔀 sdfb-eval<br/>rate 1.0"]:::beam
  end
  subgraph SAMPLED["table > --eval_rows"]
    direction LR
    T2[("🗄️ both tables")]:::store -- "first rows by<br/>row hash" --> E2["🔀 sdfb-eval<br/>true counts, rate"]:::beam
    T2 -- "GROUP BY day" --> C["⚙️ whole-table<br/>counts"]:::cpu
  end
```

| Mode | When | What the evaluator sees | What the scoreboard adds |
|---|---|---|---|
| whole | the table has at most `--eval_rows` rows (100,000 by default), or `--eval_rows 0`, or the launch is relational | every row of both sides | nothing |
| sampled | the table has more | a uniform sample of `--eval_rows` rows per side, with the tables' true row counts and the rate read | the row counts and the partition spread of both whole tables, by SQL |

- **The sample is the launch's own order.** A launch ranks the source by a hash of each row and takes the first rows as its reference sample (`load_reference_rows`). Any prefix of that order is a uniform sample of the table, so the first `--eval_rows` rows are one, and its first rows are still the reference sample and its holdout: the copying tests keep comparing against the rows the generator saw. The landed side is sampled by the same rule.
- **The evaluation says it was sampled.** The fixture carries each table's true counts (`rows_source`, `rows_synthetic`); the plan then carries the counts and the rate, as a sampled plan made on BigQuery does, and the row-count test compares the true landed count with what the launch recorded.
- **A relational launch is never sampled.** Rows sampled table by table lose the parents their children point at, and every foreign key would look broken. Its tables are evaluated whole, which bounds the size of a relational run by the evaluator's memory (§5).
- **What a sample of 100,000 can say.** For a distribution compared on `n` rows per side the worst-case error of an empirical CDF is bounded by the Dvoretzky–Kiefer–Wolfowitz inequality, `sup|F_n − F| ≤ sqrt(ln(2/α) / 2n)` with probability `1 − α` ([Massart, *Annals of Probability* 1990](https://doi.org/10.1214/aop/1176990746)): under half a percentage point per side at this size and 95 %. The evaluator sizes each reading's sampling noise from the rows it actually read (its `noise_floor`, ADR 0041), so a sampled evaluation is graded with the sample's own margin and not the table's. The curve is [the DKW sampling error figure](assets/sampling-error-dkw.png) of [the reference-sample scaling write-up](2026-07-24-reference-sample-scaling.md). What a sample cannot say is anything about a rare row: a partition day with a handful of rows, a duplicate key. Those are counted over the whole tables.

### `--source_rows` and `--users`: the size of the source

| Flag | Applies to | Does |
|---|---|---|
| `--source_rows N` | a skew scenario (`--source_dataset nyc_taxi`), with `--fresh` | rebuilds the scenario at `N` rows, up to every trip in the two public files |
| `--users N` | the public tables (`--source_dataset thelook_ecommerce`), with `--fresh` | reloads the referentially closed subset at `N` users; 0 is every row of the six tables |

### `SDFB_LOCAL_VM_MEMORY_GB`: the emulators' ceiling

Everything the emulators hold is in the VM's memory. The default is sized for a 32 GB Mac that also runs the model server; a fake-client run has room for more.

| Value | Leaves on a 32 GB Mac | For |
|---|---|---|
| 8 (default) | the model server's 16 GiB and the pipeline's process | every rung of §2 |
| 12 | no room for the model server at the top rungs | a large relational source evaluated whole, fake client |

## 5. A relational launch at volume

RELATIONAL_SECTION

## 6. Throughput on the local runner

THROUGHPUT_SECTION

## 7. The gate

| Question | Answer | Evidence |
|---|---|---|
| Does the **source** side block on the BigQuery emulator? | No. | Every trip in the public files is seeded, ranked for the reference sample and profiled; see the top rungs of §2. |
| Does the **sink** side block? | Not any more. | The same rungs land a million rows through `WriteToBigQuery`; before the load was split the emulator was killed (§3). |
| Are files for landed rows needed? | No. Not built. | |
| Is PostgreSQL as a second source and sink needed? | No. Not built. | |

What would reopen the question, so that it is a measurement and not a mood: a rung that ends with the emulator killed at the VM size the Mac can afford, or one stage of a rung over thirty minutes. The order of the fallbacks stays as decided: files for landed rows first (the pipeline already takes any sink; only the launcher names `WriteToBigQuery`), PostgreSQL only if the source side is what blocks, behind one seam and one contract test suite shared with BigQuery, in its own ADR and pull request.

What this does not measure: Dataflow. Rows per second here are one process on a laptop with a stand-in for the model; they compare one local run with another and nothing else ([`docs/RUN_PLAYBOOK.md`](../RUN_PLAYBOOK.md) owns capacity).

## 8. Acceptance

Falsifiable, on a set-up Mac with the stack up:

1. `loop.py run --table trips --source_dataset nyc_taxi --fresh --source_rows 1200000 --num_rows 1000000 -- --client_type=fake` ends with a scoreboard that reports every trip in the source and 1,000,000 landed, "Evaluated on a uniform sample: 100,000 source rows and 100,000 landed rows", and a published history entry; `stack.sh status` reports no container killed for memory.
2. The same run's launch log shows the landing as several load jobs (`…_part0000`, …) followed by the job Beam named.
3. `uv run pytest -m "not gpu and not gcp" -q` covers the split without an emulator: a small job untouched, a large one in parts with every row once and in order, another format passed on.
4. The evaluation of a sampled run carries `sampled = true`, the tables' true row counts and the rates read (`packages/sdfb-evaluation/tests/cli/test_fixture.py`).
5. `loop.py history` lists each rung with its rows per second, launch seconds and the emulator's peak memory.

## 9. Figure and evidence provenance

```bash
uv run --no-sync python3 scripts/doc/make_local_scale_figures.py           # the two figures, palette check
uv run --no-sync python3 scripts/doc/make_local_scale_figures.py --table   # the tables of §2
```

Every number in §2 is typed once, in the `MEASURED` block of [`scripts/doc/make_local_scale_figures.py`](../../scripts/doc/make_local_scale_figures.py), read off the scoreboards of the runs it names (`runs/local_loop/<RUN>/scoreboard.json`, local and gitignored). The palette is the asset set's four hues in their fixed order, validated with the dataviz skill's validator (adjacent-pair separation under colour-vision deficiency, lightness band, chroma floor); the script re-checks the separation on every run. Each mark is labelled with its value, so no reading depends on colour alone.

| Figure | File | Content |
|---|---|---|
| seconds | `assets/local-scale-ladder-seconds.png` | seconds per stage for each rung, total at the bar's end |
| memory | `assets/local-scale-ladder-memory.png` | peak memory of the emulator, the pipeline's process and the evaluator's process for each rung, against the VM's size |
| reused | `assets/sampling-error-dkw.png` | the DKW bound on a sample's error (owned by [`2026-07-24-reference-sample-scaling.md`](2026-07-24-reference-sample-scaling.md)) |

The diagrams are inline mermaid in the house classes (orange: Beam code; blue: stores; green: CPU tooling; grey: not built).

| Source | Used for | Retrieved |
|---|---|---|
| [`goccy/bigquery-emulator`](https://github.com/goccy/bigquery-emulator) 0.8.1 | the BigQuery emulator whose load path §3 describes | 2026-12-03 |
| [`fsouza/fake-gcs-server`](https://github.com/fsouza/fake-gcs-server) 1.56.1 | the GCS emulator | 2026-12-03 |
| [Apache Beam `WriteToBigQuery`, file loads](https://beam.apache.org/releases/pydoc/current/apache_beam.io.gcp.bigquery.html#apache_beam.io.gcp.bigquery.WriteToBigQuery) | how a table is staged and loaded | 2026-12-03 |
| [P. Massart, "The tight constant in the Dvoretzky–Kiefer–Wolfowitz inequality", *Annals of Probability* 18(3), 1990](https://doi.org/10.1214/aop/1176990746) | the bound on a sample's error | 2026-12-03 |
