import { describe, expect, it } from "vitest";

import type { AdapterFitsRow, ServingTelemetryRow, ValidationRunsRow } from "../generated/schemas";
import {
  buildAdapterDetails,
  buildJob,
  cutByCap,
  EMPTY_SERVING,
  fittedOnProfileCard,
  jobKeyOf,
  jobRunIds,
  parseCurve,
  parseFit,
  parseFitSummary,
  ratio,
  slimFit,
  stepsShare,
  sumHistograms,
  summarizeAdapters,
  summarizeEngines,
  summarizeServing,
  summarizeServingRuns,
  TIMELINE_MAX_POINTS,
  trainableShare,
  trainedBy,
  trainingFit,
  windowSeconds,
} from "./finetuning";

const NULL_FIT = {
  launch_run_id: null,
  job_id: null,
  job_name: null,
  generator_version: null,
  config_digest: null,
  engine: null,
  landing_table: null,
  model_uri: null,
  gpu_profile: null,
  outcome: null,
  trained_by_job_id: null,
  trained_by_launch_run_id: null,
  trained_generator_version: null,
  trained_at: null,
  adapter_key: null,
  adapter_name: null,
  adapter_location: null,
  adapter_method: null,
  adapter_rank: null,
  adapter_alpha: null,
  adapter_dropout: null,
  adapter_target_modules: null,
  adapter_tensors: null,
  trainable_parameters: null,
  model_parameters: null,
  adapter_bytes: null,
  fit_status: null,
  fit_reason: null,
  fit_seconds: null,
  fit_seconds_cap: null,
  optimizer_steps: null,
  planned_steps: null,
  stopped_by: null,
  fit_examples: null,
  fit_records: null,
  fit_rows: null,
  records_per_example: null,
  loss_first: null,
  loss_last: null,
  loss_min: null,
  tokens_per_record_mean: null,
  tokens_per_record_max: null,
  peak_memory_gb: null,
  device: null,
  precision: null,
  context_tokens: null,
  max_tokens: null,
  model_columns: null,
  progress: null,
  training: null,
  versions: null,
  extras: null,
  telemetry_error: null,
} satisfies Omit<AdapterFitsRow, "run_id" | "created_at">;

function fit(over: Partial<AdapterFitsRow> & Pick<AdapterFitsRow, "run_id" | "created_at">): AdapterFitsRow {
  return { ...NULL_FIT, engine: "b5_nemo_safe_synthesizer", landing_table: "p.d.orders", ...over };
}

const NULL_SERVING = {
  launch_run_id: null,
  job_id: null,
  job_name: null,
  generator_version: null,
  config_digest: null,
  engine: null,
  landing_table: null,
  model_uri: null,
  worker: null,
  process: null,
  attempt: null,
  window_start: null,
  window_end: null,
  adapter_key: null,
  adapter_name: null,
  requests: null,
  request_failures: null,
  request_seconds_sum: null,
  request_seconds_max: null,
  prompt_tokens: null,
  completion_tokens: null,
  usage_missing: null,
  rows_requested: null,
  sequences: null,
  rows_drawn: null,
  rows_valid: null,
  rows_rejected: null,
  rows_cut: null,
  rows_short: null,
  rejection_reasons: null,
  guide: null,
  sampler: null,
  samples: null,
  sample_errors: null,
  server_prompt_tokens: null,
  server_generation_tokens: null,
  server_preemptions: null,
  histograms: null,
  kv_cache_peak: null,
  requests_running_peak: null,
  requests_waiting_peak: null,
  gpu_utilisation_peak: null,
  gpu_memory_used_peak_mib: null,
  gpu_memory_total_mib: null,
  timeline: null,
  server: null,
  extras: null,
  telemetry_error: null,
} satisfies Omit<ServingTelemetryRow, "run_id" | "created_at">;

function serving(
  over: Partial<ServingTelemetryRow> & Pick<ServingTelemetryRow, "run_id" | "created_at">,
): ServingTelemetryRow {
  return { ...NULL_SERVING, engine: "b5_nemo_safe_synthesizer", ...over };
}

const T = (minute: number, second = 0) =>
  `2026-12-18T10:${String(minute).padStart(2, "0")}:${String(second).padStart(2, "0")}.000000Z`;

describe("a fit's JSON columns", () => {
  it("reads a curve as one point a step, in step order", () => {
    const text = JSON.stringify([
      { step: 2, seconds: 20, loss: 0.7, learning_rate: 1e-4, memory_gb: 3 },
      { step: 1, seconds: 10, loss: 0.9, learning_rate: 0, memory_gb: 3 },
      // The trainer logged step 1 twice: the first point of a step wins.
      { step: 1, seconds: 10, loss: 0.1, learning_rate: 0, memory_gb: 3 },
      { step: 3, seconds: 30, loss: null },
      { seconds: 40, loss: 0.5 },
    ]);
    expect(parseCurve(text)).toEqual([
      { step: 1, seconds: 10, loss: 0.9, learning_rate: 0, memory_gb: 3 },
      { step: 2, seconds: 20, loss: 0.7, learning_rate: 1e-4, memory_gb: 3 },
      { step: 3, seconds: 30, loss: null, learning_rate: null, memory_gb: null },
    ]);
  });

  it("gives no point for text that is not a curve: a picture never fails a page", () => {
    expect(parseCurve(null)).toEqual([]);
    expect(parseCurve("")).toEqual([]);
    expect(parseCurve("{not json")).toEqual([]);
    expect(parseCurve('{"points": []}')).toEqual([]);
  });

  it("parses every JSON column of a row, and tolerates each being absent or wrong", () => {
    const parsed = parseFit(
      fit({
        run_id: "r1",
        created_at: T(0),
        adapter_target_modules: '["q_proj","v_proj",7]',
        versions: '{"peft":"0.22.0","python":3}',
        extras: '{"base_family":"smollm3","top_p":1}',
        training: '{"max_steps":313}',
        progress: '[{"step":1,"loss":0.8}]',
      }),
    );
    expect(parsed.target_modules).toEqual(["q_proj", "v_proj"]);
    expect(parsed.library_versions).toEqual({ peft: "0.22.0" });
    expect(parsed.engine_extras).toEqual({ base_family: "smollm3", top_p: 1 });
    expect(parsed.training_args).toEqual({ max_steps: 313 });
    expect(parsed.curve).toHaveLength(1);
    const empty = parseFit(fit({ run_id: "r2", created_at: T(0), versions: "[1,2]", extras: "oops" }));
    expect(empty).toMatchObject({
      target_modules: [],
      library_versions: {},
      engine_extras: {},
      training_args: {},
      curve: [],
    });
  });

  it("leaves the two heavy columns out of a list row", () => {
    const slim = slimFit(
      fit({ run_id: "r1", created_at: T(0), progress: "[]", training: "{}", versions: '{"a":"1"}' }),
    );
    expect("progress" in slim || "training" in slim).toBe(false);
    expect(parseFitSummary(slim).library_versions).toEqual({ a: "1" });
  });
});

describe("a fit's readings", () => {
  it("reads the share of planned steps a fit ran, and what ended it", () => {
    expect(stepsShare({ optimizer_steps: 30, planned_steps: 313 })).toBeCloseTo(30 / 313, 12);
    expect(stepsShare({ optimizer_steps: 400, planned_steps: 313 })).toBe(1);
    expect(stepsShare({ optimizer_steps: null, planned_steps: 313 })).toBeNull();
    expect(stepsShare({ optimizer_steps: 3, planned_steps: 0 })).toBeNull();
    expect(cutByCap({ stopped_by: "seconds" })).toBe(true);
    expect(cutByCap({ stopped_by: "records" })).toBe(false);
  });

  it("reads the trainable share only when both counts are known", () => {
    expect(trainableShare({ trainable_parameters: 9_011_200, model_parameters: 1_109_059_584 })).toBeCloseTo(
      0.008125,
      6,
    );
    expect(trainableShare({ trainable_parameters: 9_011_200, model_parameters: null })).toBeNull();
  });
});

describe("adapters and their lineage", () => {
  const rows = [
    fit({
      run_id: "b",
      created_at: T(20),
      adapter_key: "k1",
      outcome: "reused",
      generator_version: "0.14.0-m-bbbbbbb",
    }),
    fit({
      run_id: "a",
      created_at: T(10),
      adapter_key: "k1",
      outcome: "trained",
      generator_version: "0.13.0-m-aaaaaaa",
    }),
    fit({ run_id: "c", created_at: T(30), adapter_key: "k2", outcome: "reused" }),
    fit({ run_id: "d", created_at: T(5), adapter_key: null, outcome: "no_model" }),
  ];

  it("describes an adapter by the row of the job that trained it", () => {
    expect(trainingFit(rows.filter((row) => row.adapter_key === "k1"))?.run_id).toBe("a");
    // An adapter older than the table is only ever reused: its oldest row stands for it.
    expect(trainingFit(rows.filter((row) => row.adapter_key === "k2"))?.run_id).toBe("c");
    expect(trainingFit([])).toBeNull();
  });

  it("groups rows into adapters, newest first, and says whether the training job is recorded", () => {
    const adapters = summarizeAdapters(rows.map((row) => parseFitSummary(slimFit(row))));
    expect(adapters.map((adapter) => adapter.adapter_key)).toEqual(["k2", "k1", "run:d"]);
    const k1 = adapters[1]!;
    expect(k1).toMatchObject({ jobs: 2, reuses: 1, trained_recorded: true, first_seen: T(10), last_seen: T(20) });
    expect(k1.generator_versions).toEqual(["0.13.0-m-aaaaaaa", "0.14.0-m-bbbbbbb"]);
    expect(adapters[0]!.trained_recorded).toBe(false);
  });

  it("counts an engine's adapters, fits and outcomes", () => {
    expect(summarizeEngines(rows)).toEqual([
      {
        engine: "b5_nemo_safe_synthesizer",
        adapters: 2,
        fits: 4,
        trained: 1,
        reused: 2,
        failed: 0,
        tables: 1,
        latest_at: T(30),
      },
    ]);
    expect(summarizeEngines([fit({ run_id: "x", created_at: T(0), engine: null })])).toEqual([]);
  });

  it("builds each adapter asked for, with its own serving and runs only", () => {
    const slimServing = [
      serving({ run_id: "a", created_at: T(11), adapter_key: "k1", requests: 10, rows_valid: 9, rows_drawn: 10 }),
      serving({ run_id: "c", created_at: T(31), adapter_key: "k2", requests: 4 }),
    ];
    const runs = [
      { run_id: "a", created_at: T(12) },
      { run_id: "c", created_at: T(32) },
    ] as ValidationRunsRow[];
    const details = buildAdapterDetails(["k1", "missing", "k1"], rows, slimServing, runs);
    expect(details).toHaveLength(1);
    expect(details[0]!.fits.map((row) => row.run_id)).toEqual(["a", "b"]);
    expect(details[0]!.serving.map((run) => [run.run_id, run.requests])).toEqual([["a", 10]]);
    expect(details[0]!.runs.map((run) => run.run_id)).toEqual(["a"]);
  });
});

describe("serving rows add up", () => {
  const histogram = (count: number) =>
    JSON.stringify({
      ttft: { sum: count * 0.5, count, buckets: { "0.5": count / 2, "1.0": count, "+Inf": count } },
    });
  const timeline = (points: number[][]) =>
    JSON.stringify({ columns: ["t", "generation_tokens", "prompt_tokens", "kv_cache", "running", "waiting"], points });
  const rows = [
    serving({
      run_id: "orders",
      created_at: T(1),
      landing_table: "p.d.orders",
      worker: "w1",
      sampler: true,
      samples: 4,
      sample_errors: 1,
      window_start: T(0),
      window_end: T(1),
      requests: 100,
      request_failures: 1,
      request_seconds_sum: 600,
      request_seconds_max: 9,
      prompt_tokens: 8800,
      completion_tokens: 12_000,
      rows_requested: 96,
      sequences: 100,
      rows_drawn: 100,
      rows_valid: 96,
      rows_rejected: 4,
      rejection_reasons: '{"range:amount":3,"no_record":1}',
      server_generation_tokens: 20_000,
      kv_cache_peak: 0.4,
      gpu_utilisation_peak: 97,
      gpu_memory_total_mib: 23_034,
      histograms: histogram(200),
      timeline: timeline([
        [60, 1000, 500, 0.2, 60, 4],
        [30, 400, 200, 0.1, 64, 0],
      ]),
      server: '{"vllm":"0.30.0","dtype":"bfloat16"}',
      guide: "schema",
    }),
    serving({
      run_id: "orders",
      created_at: T(2),
      landing_table: "p.d.orders",
      worker: "w1",
      sampler: false,
      window_start: T(0, 30),
      window_end: T(2),
      requests: 50,
      request_seconds_sum: 300,
      request_seconds_max: 12,
      completion_tokens: 6_000,
      rows_requested: 48,
      sequences: 50,
      rows_drawn: 50,
      rows_valid: 48,
      rows_rejected: 2,
      rejection_reasons: '{"range:amount":2}',
    }),
    serving({
      run_id: "users",
      created_at: T(3),
      landing_table: "p.d.users",
      worker: "w2",
      sampler: true,
      samples: 2,
      sample_errors: 0,
      window_start: T(2),
      window_end: T(3),
      requests: 20,
      completion_tokens: 3_000,
      rows_drawn: 20,
      rows_valid: 20,
      server_generation_tokens: 3_000,
      kv_cache_peak: 0.6,
      histograms: histogram(20),
    }),
  ];

  it("sums a table's rows and takes the maximum of its peaks", () => {
    const [orders, users] = summarizeServingRuns(rows);
    expect(orders).toMatchObject({
      run_id: "orders",
      bundles: 2,
      requests: 150,
      request_failures: 1,
      request_seconds_sum: 900,
      request_seconds_max: 12,
      completion_tokens: 18_000,
      rows_valid: 144,
      rows_rejected: 6,
      window_start: T(0),
      window_end: T(2),
      guide: "schema",
    });
    expect(users).toMatchObject({ run_id: "users", bundles: 1, requests: 20 });
  });

  it("adds histograms bound by bound, with the unbounded bucket last", () => {
    const { ttft } = sumHistograms(rows.map((row) => row.histograms));
    expect(ttft).toEqual({
      sum: 110,
      count: 220,
      buckets: [
        { le: 0.5, count: 110 },
        { le: 1, count: 220 },
        { le: null, count: 220 },
      ],
    });
    expect(sumHistograms([null, "not json", "[]"])).toEqual({});
  });

  it("summarizes a job: tables from the clients, workers and histograms from the sampling rows", () => {
    const summary = summarizeServing(rows, 5000);
    expect(summary.rows).toBe(3);
    expect(summary.truncated).toBe(false);
    expect([summary.window_start, summary.window_end]).toEqual([T(0), T(3)]);
    expect(summary.runs.map((run) => run.run_id)).toEqual(["orders", "users"]);
    // Refusals keep their table: a reason is a column's.
    expect(summary.rejection_reasons).toEqual([
      { run_id: "orders", reason: "range:amount", count: 5 },
      { run_id: "orders", reason: "no_record", count: 1 },
    ]);
    expect(summary.workers.map((worker) => worker.worker)).toEqual(["w1", "w2"]);
    // The row with no reading (sampler false) adds nothing to its worker's figures.
    expect(summary.workers[0]).toMatchObject({
      rows: 1,
      samples: 4,
      sample_errors: 1,
      server_generation_tokens: 20_000,
      kv_cache_peak: 0.4,
      gpu_utilisation_peak: 97,
      gpu_memory_total_mib: 23_034,
      server_preemptions: null,
    });
    expect(summary.histograms.ttft?.count).toBe(220);
    // A worker's timeline, oldest reading first, whatever order its points arrived in.
    expect(summary.timelines).toEqual([
      {
        worker: "w1",
        points: [
          {
            t: 30,
            generation_tokens: 400,
            prompt_tokens: 200,
            kv_cache: 0.1,
            running: 64,
            waiting: 0,
            gpu_utilisation: null,
            gpu_memory_used_mib: null,
          },
          {
            t: 60,
            generation_tokens: 1000,
            prompt_tokens: 500,
            kv_cache: 0.2,
            running: 60,
            waiting: 4,
            gpu_utilisation: null,
            gpu_memory_used_mib: null,
          },
        ],
      },
    ]);
    expect(summary.server).toEqual({ vllm: "0.30.0", dtype: "bfloat16" });
  });

  it("says when the rows read reached the query's limit, and thins a long timeline", () => {
    expect(summarizeServing(rows, 3).truncated).toBe(true);
    const long = serving({
      run_id: "orders",
      created_at: T(1),
      worker: "w1",
      sampler: true,
      timeline: timeline(Array.from({ length: 2000 }, (_, i) => [i, i * 10, i, 0.1, 1, 0])),
    });
    const [only] = summarizeServing([long]).timelines;
    expect(only!.points.length).toBeLessThanOrEqual(TIMELINE_MAX_POINTS + 1);
    expect(only!.points[only!.points.length - 1]!.t).toBe(1999);
  });

  it("is the empty summary for a job that recorded no serving row", () => {
    expect(summarizeServing([])).toBe(EMPTY_SERVING);
  });
});

describe("a job", () => {
  it("is addressed by its Dataflow job id, else its launch, else its run", () => {
    expect(jobKeyOf({ job_id: "2026-12-18_01_00_00-1", launch_run_id: "sdfb-1", run_id: "sdfb-1-00-users" })).toBe(
      "2026-12-18_01_00_00-1",
    );
    expect(jobKeyOf({ job_id: null, launch_run_id: "local-1", run_id: "local-1" })).toBe("local-1");
    expect(jobKeyOf({ job_id: null, launch_run_id: null, run_id: "r" })).toBe("r");
  });

  it("is built from its rows, and is nothing without one", () => {
    expect(buildJob("j", [], [], [])).toBeNull();
    const fits = [
      slimFit(
        fit({
          run_id: "j-01-orders",
          created_at: T(9),
          job_id: "j",
          job_name: "name",
          launch_run_id: "l",
          generator_version: "v2",
          model_uri: "gs://m/",
        }),
      ),
      slimFit(
        fit({
          run_id: "j-00-users",
          created_at: T(4),
          job_id: "j",
          launch_run_id: "l",
          generator_version: "v2",
          model_uri: "gs://m/",
        }),
      ),
    ];
    const job = buildJob("j", fits, [], []);
    expect(job).toMatchObject({
      id: "j",
      job_id: "j",
      launch_run_id: "l",
      job_name: "name",
      generator_versions: ["v2"],
      engines: ["b5_nemo_safe_synthesizer"],
      model_uris: ["gs://m/"],
    });
    expect(job!.fits.map((row) => row.run_id)).toEqual(["j-00-users", "j-01-orders"]);
    expect(job!.serving.rows).toBe(0);
    expect(jobRunIds(fits, [{ run_id: "j-00-users" }, { run_id: "j-02-items" }])).toEqual([
      "j-00-users",
      "j-01-orders",
      "j-02-items",
    ]);
  });
});

describe("rates", () => {
  it("has no rate over a window that is missing or not positive", () => {
    expect(windowSeconds(T(0), T(1))).toBe(60);
    expect(windowSeconds(T(1), T(1))).toBeNull();
    expect(windowSeconds(null, T(1))).toBeNull();
    expect(ratio(10, 4)).toBe(2.5);
    expect(ratio(10, 0)).toBeNull();
    expect(ratio(10, null)).toBeNull();
  });
});

describe("who fitted an adapter, and on what", () => {
  const origin = {
    trained_by_job_id: null,
    trained_by_launch_run_id: null,
    trained_at: null,
    trained_generator_version: null,
  };

  it("names the launch a row's origin names: the job id first, else the launch's run id", () => {
    expect(trainedBy(origin)).toBeNull();
    expect(
      trainedBy({ ...origin, trained_by_launch_run_id: "local-1", trained_at: T(0), trained_generator_version: "v" }),
    ).toEqual({ job: "local-1", at: T(0), generator_version: "v" });
    expect(trainedBy({ ...origin, trained_by_job_id: "job-9", trained_by_launch_run_id: "run-9" })?.job).toBe("job-9");
  });

  it("takes a fit to have run on its profile's card unless the row names a development machine's device", () => {
    expect(fittedOnProfileCard({ device: "NVIDIA L4" })).toBe(true);
    expect(fittedOnProfileCard({ device: null })).toBe(true);
    expect(fittedOnProfileCard({ device: "Apple Metal" })).toBe(false);
    expect(fittedOnProfileCard({ device: "cpu" })).toBe(false);
  });
});
