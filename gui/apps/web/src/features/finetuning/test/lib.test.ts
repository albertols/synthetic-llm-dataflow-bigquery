import { describe, expect, it } from "vitest";

import type { FineTuningJob, LatencyHistogram, ServingSummary } from "@contracts/finetuning";
import { EMPTY_SERVING, trainingFit } from "@contracts/finetuning";
import { knobs } from "@contracts/generated/knobs";

import { comparability, comparedAdapters, comparedRows, deltaOf } from "../lib/compare";
import {
  fmtGib,
  fmtLatency,
  fmtParameters,
  fmtRate,
  fmtShare,
  shortKey,
  shortModel,
  shortTable,
  shortVersion,
  stoppedByLabel,
} from "../lib/format";
import {
  activeFilters,
  adaptersOf,
  filterFits,
  filterOptions,
  inventoryTiles,
  median,
  memoryShare,
  summarizeJobs,
} from "../lib/inventory";
import { jobPhases, jobTotals } from "../lib/job";
import { FIT_KNOBS, SERVING_KNOBS } from "../lib/knobs";
import { boundLabel, bucketRange, latencyBars, latencyRows } from "../lib/latency";
import { fitCardGib, gpuMemoryGib, modelCard } from "../lib/models";
import { addRuns, runRates, tokenRates } from "../lib/throughput";
import { trainingTokensPerSecond } from "../panels/FitFacts";
import { fit, fitRow, fitSummary, servingRun } from "./fixtures";

describe("how the tab writes its values", () => {
  it("names a model, a table, a key and a version shortly", () => {
    expect(shortModel("gs://bucket/synthetic/models/smollm3/smollm3-3b/v1/")).toBe("smollm3-3b");
    expect(shortModel("models/tinyllama-1.1b-chat/v1")).toBe("tinyllama-1.1b-chat");
    expect(shortModel("just-a-name")).toBe("just-a-name");
    expect(shortModel(null)).toBe("—");
    expect(shortTable("p.d.order_items")).toBe("order_items");
    expect(shortKey("28bbc8064194e321")).toBe("28bbc806");
    expect(shortVersion("0.14.0-master-0f9e8d7")).toBe("0.14.0 · 0f9e8d7");
    expect(shortVersion("0.13.0-feat-x-y-4b8b16a-dirty")).toBe("0.13.0 · 4b8b16a (dirty)");
    expect(shortVersion("custom")).toBe("custom");
  });

  it("writes parameters, latencies, shares and rates in their own units", () => {
    expect(fmtParameters(3_075_098_624)).toBe("3.08 B");
    expect(fmtParameters(9_011_200)).toBe("9.01 M");
    expect(fmtParameters(null)).toBe("—");
    expect(fmtLatency(0.93)).toBe("930 ms");
    expect(fmtLatency(0.0045)).toBe("4.5 ms");
    expect(fmtLatency(6.5)).toBe("6.50 s");
    expect(fmtLatency(42)).toBe("42.0 s");
    // A share under 1 % keeps two decimals, so a trainable share never reads as 0.
    expect(fmtShare(0.0061)).toBe("0.61%");
    expect(fmtShare(0.4)).toBe("40%");
    expect(fmtRate(2350.4, "tokens/s")).toBe("2,350 tokens/s");
    expect(fmtRate(8.26, "rows/s")).toBe("8.3 rows/s");
    expect(fmtGib(23_034)).toBe("22.5 GiB");
    expect(stoppedByLabel("seconds")).toBe("Time cap");
    expect(stoppedByLabel("records")).toBe("Ran to its end");
  });
});

describe("the inventory", () => {
  const rows = [
    fitSummary(),
    fitSummary({
      run_id: "sdfb-2-00-orders",
      created_at: "2026-12-12T10:00:00.000000Z",
      outcome: "reused",
      job_id: "job-2",
      launch_run_id: "sdfb-2",
      generator_version: "0.14.0-master-0f9e8d7",
    }),
    fitSummary({
      run_id: "sdfb-1-01-users",
      adapter_key: "bbbbbbbbbbbbbbbb",
      landing_table: "demo-project.synthetic_data.users",
      stopped_by: "records",
      optimizer_steps: 1000,
      peak_memory_gb: 21,
    }),
    fitSummary({
      run_id: "sdfb-1-02-items",
      adapter_key: "cccccccccccccccc",
      landing_table: "demo-project.synthetic_data.items",
      outcome: "failed",
      fit_status: "failed",
      stopped_by: null,
    }),
    fitSummary({
      run_id: "sdfb-1-03-dc",
      adapter_key: null,
      landing_table: "demo-project.synthetic_data.dc",
      outcome: "no_model",
      fit_status: null,
      stopped_by: null,
    }),
  ];

  it("offers what the rows hold, and filters by any of a filter's values", () => {
    const options = filterOptions(rows);
    expect(options.outcome).toEqual(["failed", "no_model", "reused", "trained"]);
    expect(options.stopped_by).toEqual(["records", "seconds"]);
    expect(options.version).toEqual(["0.13.0-master-a1b2c3d", "0.14.0-master-0f9e8d7"]);
    expect(filterFits(rows, {}).length).toBe(5);
    expect(filterFits(rows, { outcome: ["reused", "failed"] }).map((row) => row.run_id)).toEqual([
      "sdfb-2-00-orders",
      "sdfb-1-02-items",
    ]);
    expect(filterFits(rows, { outcome: ["trained"], stopped_by: ["records"] }).map((row) => row.run_id)).toEqual([
      "sdfb-1-01-users",
    ]);
    expect(activeFilters({ outcome: ["trained"], table: [] })).toBe(1);
  });

  it("groups rows into adapters and reads the tiles off them", () => {
    const adapters = adaptersOf(rows);
    // The table with no model has no adapter; the failed fit has a key and no fit to describe.
    expect(adapters.map((adapter) => adapter.adapter_key).sort()).toEqual([
      "aaaaaaaaaaaaaaaa",
      "bbbbbbbbbbbbbbbb",
      "cccccccccccccccc",
    ]);
    const tiles = inventoryTiles(adapters, rows, fitCardGib);
    expect(tiles).toMatchObject({ adapters: 2, cutByCap: 1, reuses: 1, failed: 1 });
    expect(tiles.medianStepsShare).toBeCloseTo(0.7, 12);
    // 21 GB (10⁹ bytes) of the L4's 22.5 GiB (2³⁰ bytes).
    expect(tiles.peakMemoryShare).toBeCloseTo(21e9 / (22.5 * 2 ** 30), 12);
  });

  it("groups rows into jobs, newest first", () => {
    const jobs = summarizeJobs(rows);
    expect(jobs.map((job) => job.key)).toEqual(["job-2", "2026-12-10_01_05_00-1000000000000000001"]);
    expect(jobs[1]).toMatchObject({ tables: 4, trained: 2, reused: 0, failed: 1, no_model: 1 });
    expect(jobs[0]).toMatchObject({ tables: 1, reused: 1 });
  });

  it("has a median and a memory share only of what is known", () => {
    expect(median([0.2, null, 0.6, 0.4])).toBe(0.4);
    expect(median([0.2, 0.6])).toBeCloseTo(0.4, 12);
    expect(median([null])).toBeNull();
    // 18 GB (10⁹ bytes) of a 22.5 GiB (2³⁰ bytes) card.
    expect(memoryShare(18, 22.5)).toBeCloseTo(18e9 / (22.5 * 2 ** 30), 12);
    expect(memoryShare(18, null)).toBeNull();
  });
});

describe("the base model", () => {
  it("reads a staged checkpoint's card from the exported registry", () => {
    const card = modelCard("gs://bucket/synthetic/models/smollm3/3b/v1/");
    expect(card.model?.id).toBe("smollm3_3b");
    expect(card.family).toBe("smollm3");
    expect(card.nemo).toBe(true);
    expect(card.model?.card_url).toMatch(/^https:\/\/huggingface\.co\//);
    // 6.15 GB of two-byte weights.
    expect(card.approxParameters).toBe(3_075_000_000);
    expect(gpuMemoryGib("l4")).toBe(22.5);
    expect(gpuMemoryGib("unknown")).toBeNull();
    // A fit on a development machine did not run on its profile's card: there is no card to compare with.
    expect(fitCardGib({ gpu_profile: "l4", device: "NVIDIA L4" })).toBe(22.5);
    expect(fitCardGib({ gpu_profile: "l4", device: null })).toBe(22.5);
    expect(fitCardGib({ gpu_profile: "l4", device: "Apple Metal" })).toBeNull();
    expect(fitCardGib({ gpu_profile: "l4", device: "cpu" })).toBeNull();
  });

  it("says so for a model the registry does not hold", () => {
    const card = modelCard("gs://bucket/models/mystery/9b/v1/");
    expect(card.model).toBeUndefined();
    expect(card.approxParameters).toBeNull();
  });
});

describe("a table's rates", () => {
  it("reads rates over the table's own window", () => {
    const rates = runRates(servingRun());
    expect(rates.seconds).toBe(600);
    expect(rates.tokensPerSecond).toBe(200);
    expect(rates.rowsPerSecond).toBeCloseTo(1.6, 12);
    expect(rates.validShare).toBeCloseTo(0.96, 12);
    expect(rates.meanRequestSeconds).toBe(6);
    expect(rates.tokensPerRow).toBe(125);
    expect(rates.requestsPerRow).toBeCloseTo(1000 / 960, 12);
    expect(runRates(servingRun({ window_end: null })).tokensPerSecond).toBeNull();
  });

  it("adds runs: sums added, the longest request kept", () => {
    const total = addRuns([
      servingRun(),
      servingRun({ requests: 10, request_seconds_max: 40, rows_valid: 10, rows_drawn: 10 }),
    ])!;
    expect(total).toMatchObject({ requests: 1010, request_seconds_max: 40, rows_valid: 970, bundles: 8 });
    expect(addRuns([])).toBeNull();
  });

  it("reads tokens a second between readings, and skips a server that started again", () => {
    const point = (t: number, tokens: number | null) => ({
      t,
      generation_tokens: tokens,
      prompt_tokens: null,
      kv_cache: null,
      running: null,
      waiting: null,
      gpu_utilisation: null,
      gpu_memory_used_mib: null,
    });
    expect(tokenRates([point(0, 0), point(15, 30_000), point(30, 75_000), point(45, 100), point(60, 15_100)])).toEqual([
      { t: 15, tokensPerSecond: 2000 },
      { t: 30, tokensPerSecond: 3000 },
      { t: 60, tokensPerSecond: 1000 },
    ]);
  });

  it("reads a fit's training throughput from the records it saw", () => {
    // 40 % of 25,000 records of 100 tokens, in 1,800 s.
    expect(trainingTokensPerSecond(fit())).toBeCloseTo((0.4 * 25_000 * 100) / 1800, 9);
    expect(trainingTokensPerSecond(fit({ tokens_per_record_mean: null }))).toBeNull();
  });
});

describe("the server's latencies", () => {
  const histogram: LatencyHistogram = {
    sum: 130,
    count: 100,
    buckets: [
      { le: 0.5, count: 0 },
      { le: 1, count: 40 },
      { le: 2.5, count: 90 },
      { le: 5, count: 100 },
      { le: 10, count: 100 },
      { le: null, count: 100 },
    ],
  };

  it("reads p50, p95 and p99 and the mean of each histogram it has, in request order", () => {
    const rows = latencyRows({ e2e: histogram, ttft: histogram, queue: { sum: 0, count: 0, buckets: [] } });
    expect(rows.map((row) => row.key)).toEqual(["ttft", "e2e"]);
    expect(rows[0]!.mean).toBeCloseTo(1.3, 12);
    expect(rows[0]!.quantiles.map((quantile) => quantile.seconds)).toEqual([
      expect.closeTo(1 + 1.5 * (10 / 50), 9),
      expect.closeTo(2.5 + 2.5 * 0.5, 9),
      expect.closeTo(2.5 + 2.5 * 0.9, 9),
    ]);
    expect(rows[0]!.quantiles.every((quantile) => !quantile.floor)).toBe(true);
    // Each quantile comes with the two bounds it was read between.
    expect(rows[0]!.quantiles.map((quantile) => quantile.bucket)).toEqual([
      { lower: 1, upper: 2.5 },
      { lower: 2.5, upper: 5 },
      { lower: 2.5, upper: 5 },
    ]);
    expect(bucketRange({ lower: 0.1, upper: 0.25 })).toBe("100 ms to 250 ms");
    expect(bucketRange({ lower: 10, upper: null })).toBe("over 10 s");
    expect(bucketRange(null)).toBeNull();
  });

  it("draws the buckets that hold observations, each named by its bound", () => {
    expect(latencyBars(histogram)).toEqual([
      { bucket: "≤ 1 s", requests: 40 },
      { bucket: "≤ 2.5 s", requests: 50 },
      { bucket: "≤ 5 s", requests: 10 },
    ]);
    expect(latencyBars(undefined)).toEqual([]);
    expect(boundLabel(0.25, 0.5)).toBe("≤ 500 ms");
    expect(boundLabel(10, null)).toBe("> 10 s");
  });
});

describe("comparing adapters", () => {
  const detail = (over: Parameters<typeof fitRow>[0], served = true) => {
    const row = fitRow(over);
    return {
      adapter_key: row.adapter_key!,
      fits: [fit(over)],
      serving: served ? [servingRun({ run_id: row.run_id, adapter_key: row.adapter_key })] : [],
      runs: [],
    };
  };
  const adapters = comparedAdapters([
    detail({}),
    detail(
      {
        adapter_key: "bbbbbbbbbbbbbbbb",
        optimizer_steps: 1000,
        stopped_by: "records",
        loss_last: 0.41,
        gpu_profile: "a100",
        model_uri: "gs://b/models/tinyllama/1.1b-chat/v1/",
      },
      false,
    ),
  ]);

  it("describes each adapter by its training fit and what it wrote", () => {
    expect(adapters.map((adapter) => adapter.label)).toEqual(["orders · aaaaaaaa", "orders · bbbbbbbb"]);
    expect(adapters[0]!.rates?.validShare).toBeCloseTo(0.96, 12);
    expect(adapters[1]!.served).toBeNull();
    expect(trainingFit(adapters[0]!.fit ? [adapters[0]!.fit] : [])).not.toBeNull();
  });

  it("says what makes a difference not the settings' alone", () => {
    const notes = comparability(adapters);
    expect(notes).toHaveLength(2);
    expect(notes[0]).toContain("Different base models");
    expect(notes[1]).toContain("Different GPU profiles (l4, a100)");
    expect(comparability(adapters.slice(0, 1))).toEqual([]);
  });

  it("lines the readings up and reads each against the first adapter's", () => {
    const text = (v: number | null) => (v === null ? "—" : String(v));
    const rows = comparedRows(adapters, {
      count: text,
      share: text,
      loss: text,
      seconds: text,
      parameters: text,
      rate: text,
      fixed: text,
    });
    const steps = rows.find((row) => row.label === "Steps share")!;
    expect(steps.values).toEqual([0.4, 1]);
    expect(deltaOf(steps.values[1]!, steps.values[0]!, steps.better)).toEqual({ sign: "up", good: true });
    const loss = rows.find((row) => row.label === "Last loss")!;
    expect(deltaOf(loss.values[1]!, loss.values[0]!, loss.better)).toEqual({ sign: "down", good: true });
    const valid = rows.find((row) => row.label === "Valid share when served")!;
    expect(valid.values[1]).toBeNull();
    expect(deltaOf(null, 0.9, "higher")).toBeNull();
    expect(deltaOf(3, 3, "higher")).toEqual({ sign: "same", good: null });
    expect(deltaOf(4, 3, null)).toEqual({ sign: "up", good: null });
  });
});

describe("a job", () => {
  const serving: ServingSummary = {
    ...EMPTY_SERVING,
    rows: 8,
    window_start: "2026-12-10T09:40:00.000000Z",
    window_end: "2026-12-10T09:50:00.000000Z",
    runs: [servingRun()],
  };
  const job: FineTuningJob = {
    id: "j",
    job_id: "j",
    launch_run_id: "sdfb-1",
    job_name: "synthetic-sdfb-b5",
    generator_versions: ["0.13.0-master-a1b2c3d"],
    engines: ["b5_nemo_safe_synthesizer"],
    model_uris: ["gs://bucket/synthetic/models/smollm3/3b/v1/"],
    fits: [fitSummary(), fitSummary({ run_id: "sdfb-1-01-users", outcome: "reused", fit_seconds: 900 })],
    runs: [],
    serving,
  };

  it("lays its fits and its generation on one time axis", () => {
    const phases = jobPhases(job);
    // The reused adapter has no fit phase: this job trained nothing for it.
    expect(phases.map((phase) => phase.label)).toEqual(["fit · orders", "generate · orders"]);
    expect(phases[0]!.end - phases[0]!.start).toBe(1_800_000);
    expect(phases[1]!.end - phases[1]!.start).toBe(600_000);
  });

  it("adds its tables up", () => {
    const totals = jobTotals(job);
    expect(totals).toMatchObject({ tables: 2, trained: 1, reused: 1, failed: 0, requests: 1000, fitSeconds: 1800 });
    expect(totals.rowsLanded).toBeNull();
    expect(totals.tokensPerSecond).toBe(200);
    expect(totals.validShare).toBeCloseTo(0.96, 12);
    expect(jobTotals({ ...job, serving: EMPTY_SERVING }).tokensPerSecond).toBeNull();
  });
});

describe("the settings a view links to", () => {
  it("are knobs the catalogue has, under the keys the links show", () => {
    const byId = new Map<string, (typeof knobs.knobs)[number]>(knobs.knobs.map((knob) => [knob.id, knob]));
    for (const knob of [...FIT_KNOBS, ...SERVING_KNOBS]) {
      const known = byId.get(knob.id);
      expect(known, knob.id).toBeDefined();
      expect((known as { config_key?: string }).config_key, knob.id).toBe(knob.key);
    }
  });
});
