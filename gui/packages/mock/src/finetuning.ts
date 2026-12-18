/**
 * The mock's fine-tuning world (ADR 0056): five launches of `b5_nemo_safe_synthesizer` on the
 * invented thelook-shaped model, with the `adapter_fits`, `serving_telemetry` and
 * `validation_runs` rows a job writes. Invented, seeded, and shaped to hold every case the
 * FINE-TUNING section has a view for:
 *
 *   ft-1  the first launch: a fit that ran to its end (orders), one the time cap cut (users, whose
 *         wider records make a step cost more), one that failed (order_items), an adapter older
 *         than the table (products: found in the store, never seen trained) and a table too small
 *         for a model (distribution_centers)
 *   ft-2  the same settings two days later: every adapter is found and reused, and the fit that
 *         had failed is tried again and trains
 *   ft-3  a longer cap and a smaller rank: new keys, so every table is fitted again; the fit the
 *         cap had cut now runs to its end
 *   ft-4  the launch of a project that had not created `serving_telemetry` yet: fits, no serving
 *         rows (the job view's empty state)
 *   ft-5  another base model on another GPU (the inventory's model filter, a compare across models)
 *
 * The numbers follow the mechanisms, not a measurement: steps done = min(planned, cap / seconds a
 * step); a curve that decays toward a floor; requests = rows / the share of records accepted.
 */
import {
  EMPTY_RECORD_COLUMNS,
  TIMELINE_COLUMNS,
  type AdapterFitsRow,
  type ServingTelemetryRow,
  type ValidationRunsRow,
} from "@synthetic-platform/contracts";
import { normalCdf, Random, seedFrom, sha256Hex } from "@synthetic-platform/stats";

import { dataflowJobId, isoMicros } from "./ids";

export const FT_ENGINE = "b5_nemo_safe_synthesizer";
const PROJECT = "demo-project";
const ADAPTERS_ROOT = "gs://synthetic-platform-demo/synthetic/adapters";

const MODELS = {
  "smollm3-3b": {
    uri: "gs://synthetic-platform-demo/synthetic/models/smollm3/smollm3-3b/v1/",
    family: "smollm3",
    parameters: 3_075_098_624,
    hidden: 2048,
    layers: 36,
    context: 8192,
    /** Seconds one optimizer step takes on each GPU profile. */
    stepSeconds: { l4: 3.4, a100: 1.2, t4: 6.1 },
    memoryGb: 17.9,
  },
  "tinyllama-1.1b-chat": {
    uri: "gs://synthetic-platform-demo/synthetic/models/tinyllama/tinyllama-1.1b-chat/v1/",
    family: "tinyllama",
    parameters: 1_100_048_384,
    hidden: 2048,
    layers: 22,
    context: 2048,
    stepSeconds: { l4: 1.1, a100: 0.5, t4: 2.3 },
    memoryGb: 7.4,
  },
} as const;
type ModelId = keyof typeof MODELS;
type Gpu = "l4" | "a100" | "t4";

const GPU_MEMORY_MIB: Record<Gpu, number> = { l4: 23_034, a100: 40_960, t4: 15_360 };
/** What a fit reports as its device on each card: the card's own name, as torch reads it. */
const GPU_DEVICE: Record<Gpu, string> = { l4: "NVIDIA L4", a100: "NVIDIA A100-SXM4-40GB", t4: "Tesla T4" };

/** Model columns (those the adapter writes) and source rows of each table. */
const TABLES: Record<string, { columns: number; sourceRows: number; tokensPerRecord: number }> = {
  users: { columns: 11, sourceRows: 100_000, tokensPerRecord: 148 },
  orders: { columns: 6, sourceRows: 125_000, tokensPerRecord: 96 },
  order_items: { columns: 8, sourceRows: 181_000, tokensPerRecord: 121 },
  products: { columns: 7, sourceRows: 29_120, tokensPerRecord: 134 },
  distribution_centers: { columns: 0, sourceRows: 10, tokensPerRecord: 0 },
};

interface NemoSettings {
  fit_records: number;
  fit_seconds_cap: number;
  records_per_example: number;
  lora_rank: number;
  record_guide: "schema" | "off";
  row_temperature: number;
}

interface Launch {
  id: string;
  at: string;
  generatorVersion: string;
  model: ModelId;
  gpu: Gpu;
  nemo: NemoSettings;
  numRows: number;
  tables: string[];
  /** A fit that fails in this launch: table → the trainer's reason. */
  fails?: Record<string, string>;
  /** False for a project that had not created `serving_telemetry` yet. */
  serving: boolean;
  workers: number;
}

const BASE_NEMO: NemoSettings = {
  fit_records: 25_000,
  fit_seconds_cap: 3600,
  records_per_example: 10,
  lora_rank: 32,
  record_guide: "schema",
  row_temperature: 0.9,
};

export const FT_LAUNCHES: readonly Launch[] = [
  {
    id: "ft-1",
    at: "2026-12-10T09:05:00Z",
    generatorVersion: "0.13.0-master-a1b2c3d",
    model: "smollm3-3b",
    gpu: "l4",
    nemo: BASE_NEMO,
    numRows: 200_000,
    tables: ["distribution_centers", "products", "users", "orders", "order_items"],
    fails: { order_items: "OutOfMemoryError: CUDA out of memory at step 12 (a sibling process held the card)" },
    serving: true,
    workers: 2,
  },
  {
    id: "ft-2",
    at: "2026-12-12T14:30:00Z",
    generatorVersion: "0.13.0-master-d4e5f6a",
    model: "smollm3-3b",
    gpu: "l4",
    nemo: BASE_NEMO,
    numRows: 200_000,
    tables: ["distribution_centers", "products", "users", "orders", "order_items"],
    serving: true,
    workers: 2,
  },
  {
    id: "ft-3",
    at: "2026-12-15T08:10:00Z",
    generatorVersion: "0.14.0-master-0f9e8d7",
    model: "smollm3-3b",
    gpu: "l4",
    nemo: { ...BASE_NEMO, fit_seconds_cap: 7200, lora_rank: 16 },
    numRows: 200_000,
    tables: ["users", "orders", "order_items"],
    serving: true,
    workers: 3,
  },
  {
    id: "ft-4",
    at: "2026-12-16T11:45:00Z",
    generatorVersion: "0.14.0-master-0f9e8d7",
    model: "smollm3-3b",
    gpu: "l4",
    nemo: { ...BASE_NEMO, fit_seconds_cap: 7200, lora_rank: 16 },
    numRows: 50_000,
    tables: ["users", "orders"],
    serving: false,
    workers: 1,
  },
  {
    id: "ft-5",
    at: "2026-12-17T16:20:00Z",
    generatorVersion: "0.14.0-master-0f9e8d7",
    model: "tinyllama-1.1b-chat",
    gpu: "a100",
    nemo: { ...BASE_NEMO, record_guide: "off" },
    numRows: 100_000,
    tables: ["users", "orders"],
    serving: true,
    workers: 1,
  },
];

/** An adapter the store held before `adapter_fits` existed: its key is what ft-1 plans for products. */
const PREDATES_TABLE = new Set(["products"]);
/** The table too small for a model (fewer rows than NeMo's minimum). */
const NO_MODEL = new Set(["distribution_centers"]);

const landingFqn = (table: string) => `${PROJECT}.synthetic_data.${table}`;
const sourceFqn = (table: string) => `${PROJECT}.synthetic_source.${table}`;

function launchRunId(launch: Launch): string {
  const stamp = launch.at.slice(0, 16).replace(/[-:]/g, "").replace("T", "-");
  return `sdfb-${stamp}-${sha256Hex(launch.id).slice(0, 4)}`;
}

const tableRunId = (launch: Launch, table: string) =>
  `${launchRunId(launch)}-${String(launch.tables.indexOf(table)).padStart(2, "0")}-${table}`;

/** The fit key: everything that shapes the fit, as the engine hashes its `FitSpec`. */
export function mockAdapterKey(launch: Pick<Launch, "model" | "gpu" | "nemo">, table: string): string {
  const { fit_records, fit_seconds_cap, records_per_example, lora_rank } = launch.nemo;
  return sha256Hex(
    JSON.stringify([table, launch.model, launch.gpu, fit_records, fit_seconds_cap, records_per_example, lora_rank]),
  ).slice(0, 16);
}

const adapterName = (table: string, key: string) => `b5-${table.replace(/_/g, "-")}-${key.slice(0, 8)}`;

interface Fit {
  key: string;
  table: string;
  launch: Launch;
  planned: number;
  done: number;
  seconds: number;
  stoppedBy: "records" | "seconds";
  curve: { step: number; seconds: number; loss: number; learning_rate: number; memory_gb: number }[];
  peakMemoryGb: number;
  trainable: number;
  tensors: number;
  bytes: number;
  examples: number;
  maxTokens: number;
  trainedAt: string;
  /** Null for the adapter that predates the table: nobody recorded who fitted it. */
  trainedBy: { jobId: string; launchRunId: string; generatorVersion: string } | null;
}

const TARGET_MODULES = ["k_proj", "o_proj", "q_proj", "v_proj"];
/** Examples one optimizer step sees. */
const ACCUMULATION = 2;
const CURVE_POINTS = 120;

/** How a fit of `table` under `launch`'s settings goes. */
function simulateFit(launch: Launch, table: string, jobId: string, startMs: number): Fit {
  const model = MODELS[launch.model];
  const facts = TABLES[table]!;
  const rng = new Random(seedFrom("ft-fit", launch.model, launch.gpu, table, JSON.stringify(launch.nemo)));
  const examples = Math.ceil(launch.nemo.fit_records / launch.nemo.records_per_example);
  const planned = Math.ceil(examples / ACCUMULATION);
  // A wider record is a longer sequence: a step costs in proportion to its tokens.
  const stepSeconds = model.stepSeconds[launch.gpu] * (facts.tokensPerRecord / 120);
  const done = Math.min(planned, Math.floor(launch.nemo.fit_seconds_cap / stepSeconds));
  const seconds = Math.round(done * stepSeconds * 10) / 10;
  const start = rng.between(1.6, 2.1);
  const floor = rng.between(0.34, 0.46);
  const peakMemoryGb = Math.round((model.memoryGb + facts.tokensPerRecord / 90) * 100) / 100;
  const every = Math.max(1, Math.floor(done / CURVE_POINTS));
  const curve: Fit["curve"] = [];
  for (let step = 1; step <= done; step += every) {
    const progress = step / planned;
    const warmup = Math.min(1, step / Math.max(1, planned * 0.05));
    curve.push({
      step,
      seconds: Math.round(step * stepSeconds * 10) / 10,
      loss: Math.max(0.05, floor + (start - floor) * Math.exp(-4.2 * progress) + rng.normal(0, 0.012)),
      learning_rate: 5e-4 * warmup * 0.5 * (1 + Math.cos(Math.PI * progress)),
      memory_gb: Math.round(Math.min(peakMemoryGb, peakMemoryGb * (0.86 + 0.14 * Math.min(1, step / 40))) * 100) / 100,
    });
  }
  // Rank r on four projections of every layer: two matrices of r × hidden each.
  const trainable = launch.nemo.lora_rank * model.hidden * 2 * TARGET_MODULES.length * model.layers;
  const predates = PREDATES_TABLE.has(table) && launch.id === "ft-1";
  return {
    key: mockAdapterKey(launch, table),
    table,
    launch,
    planned,
    done,
    seconds,
    stoppedBy: done < planned ? "seconds" : "records",
    // The adapter that predates the table left no curve: its fit kept only the two ends of its loss.
    curve: predates ? [] : curve,
    peakMemoryGb,
    trainable,
    tensors: 2 * TARGET_MODULES.length * model.layers,
    bytes: trainable * 4 + 1_840,
    examples,
    maxTokens: Math.min(model.context - 256, facts.tokensPerRecord * launch.nemo.records_per_example + 64),
    trainedAt: isoMicros(startMs + seconds * 1000, 412),
    trainedBy: predates ? null : { jobId, launchRunId: launchRunId(launch), generatorVersion: launch.generatorVersion },
  };
}

const VERSIONS = {
  "nemo-safe-synthesizer": "0.2.1",
  peft: "0.22.0",
  python: "3.14.2",
  torch: "2.10.0",
  transformers: "4.61.1",
};

/** The `validation_runs.config` of a launch: the sections a fine-tuning compare reads. */
function snapshotOf(launch: Launch): string {
  const model = MODELS[launch.model];
  const values = {
    io: { landing_table: launch.tables.map(landingFqn).join(","), env: "dev" },
    generation: { engine: FT_ENGINE, num_rows: launch.numRows, batch_size: 512 },
    nemo: {
      adapters_uri: ADAPTERS_ROOT,
      text_columns: "model",
      fit_records: launch.nemo.fit_records,
      fit_seconds_cap: launch.nemo.fit_seconds_cap,
      records_per_example: launch.nemo.records_per_example,
      lora_rank: launch.nemo.lora_rank,
      row_temperature: launch.nemo.row_temperature,
      sequences_per_request: 64,
      record_guide: launch.nemo.record_guide,
    },
    serving: {
      client_type: "vllm",
      model_uri: model.uri,
      vllm_dtype: launch.gpu === "t4" ? "float16" : "bfloat16",
      vllm_max_model_len: String(model.context),
      vllm_server_args: "language-model-only",
      telemetry_sample_seconds: 15,
      gpu: launch.gpu,
      sdk_containers: "multi",
    },
  };
  const provenance: Record<string, string> = {};
  for (const [section, block] of Object.entries(values))
    for (const key of Object.keys(block)) provenance[`${section}.${key}`] = section === "nemo" ? "file" : "flag";
  return JSON.stringify({ config_version: 1, values, provenance, overridden: [], derived: {} });
}

const configDigest = (launch: Launch) => sha256Hex(snapshotOf(launch)).slice(0, 12);

/** vLLM's bucket bounds, in seconds: request-level series, first token, and between tokens. */
const REQUEST_BOUNDS = [0.3, 0.5, 0.8, 1, 1.5, 2, 2.5, 5, 10, 15, 20, 30, 40, 50, 60, 120, 240, 480, 960, 1920, 7680];
const FIRST_TOKEN_BOUNDS = [
  0.001, 0.005, 0.01, 0.02, 0.04, 0.06, 0.08, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10, 20, 40, 80, 160, 640, 2560,
];
const TOKEN_BOUNDS = [0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.75, 1, 2.5, 5, 7.5, 10, 20, 40, 80];

/** A log-normal's cumulative counts at vLLM's bounds: `count` observations of median `median` seconds. */
function histogram(count: number, median: number, sigma: number, bounds: readonly number[]) {
  const buckets: Record<string, number> = {};
  for (const bound of bounds)
    buckets[String(bound)] = Math.round(count * normalCdf((Math.log(bound) - Math.log(median)) / sigma));
  buckets["+Inf"] = count;
  // The mean of a log-normal: exp(mu + sigma² / 2).
  return { sum: Math.round(count * median * Math.exp((sigma * sigma) / 2) * 1000) / 1000, count, buckets };
}

export interface FineTuningMock {
  adapterFits: AdapterFitsRow[];
  servingTelemetry: ServingTelemetryRow[];
  validationRuns: ValidationRunsRow[];
}

/** Every fine-tuning row of the mock, oldest launch first. Deterministic: no clock, one seed a launch. */
export function createFineTuningMock(): FineTuningMock {
  const adapterFits: AdapterFitsRow[] = [];
  const servingTelemetry: ServingTelemetryRow[] = [];
  const validationRuns: ValidationRunsRow[] = [];
  /** The store: every adapter fitted so far, by key. */
  const store = new Map<string, Fit>();

  for (const launch of FT_LAUNCHES) {
    const model = MODELS[launch.model];
    const rng = new Random(seedFrom("ft-launch", launch.id));
    const startMs = Date.parse(launch.at);
    const jobId = dataflowJobId(startMs, (lo, hi) => rng.int(lo, hi));
    const jobName = `synthetic-sdfb-b5-${launch.model.replace(/[^a-z0-9]+/g, "-")}`;
    const identity = {
      launch_run_id: launchRunId(launch),
      job_id: jobId,
      job_name: jobName,
      generator_version: launch.generatorVersion,
      config_digest: configDigest(launch),
      engine: FT_ENGINE,
      model_uri: model.uri,
    };
    // Fits run one at a time on a worker, each after the one before.
    let fitClockMs = startMs + 6 * 60_000;
    let fitsEndMs = fitClockMs;
    const outcomes = new Map<string, string>();

    for (const table of launch.tables) {
      const runId = tableRunId(launch, table);
      const key = mockAdapterKey(launch, table);
      const facts = TABLES[table]!;
      const base: AdapterFitsRow = {
        run_id: runId,
        created_at: isoMicros(fitClockMs, 77),
        ...identity,
        landing_table: landingFqn(table),
        gpu_profile: launch.gpu,
        outcome: null,
        trained_by_job_id: null,
        trained_by_launch_run_id: null,
        trained_generator_version: null,
        trained_at: null,
        adapter_key: key,
        adapter_name: adapterName(table, key),
        adapter_location: `${ADAPTERS_ROOT}/${table}/${key}`,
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
        fit_seconds_cap: launch.nemo.fit_seconds_cap,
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
        context_tokens: model.context,
        max_tokens: null,
        model_columns: facts.columns,
        progress: null,
        training: null,
        versions: null,
        extras: null,
        telemetry_error: null,
      };

      if (NO_MODEL.has(table)) {
        outcomes.set(table, "no_model");
        adapterFits.push({
          ...base,
          outcome: "no_model",
          adapter_key: null,
          adapter_name: null,
          adapter_location: null,
        });
        continue;
      }
      const failure = launch.fails?.[table];
      if (failure) {
        outcomes.set(table, "failed");
        fitClockMs += 4 * 60_000;
        adapterFits.push({
          ...base,
          created_at: isoMicros(fitClockMs, 77),
          outcome: "failed",
          fit_status: "failed",
          fit_reason: failure,
          fit_seconds: 212.4,
          optimizer_steps: 12,
          planned_steps: Math.ceil(launch.nemo.fit_records / launch.nemo.records_per_example / ACCUMULATION),
          device: GPU_DEVICE[launch.gpu],
          precision: "bf16",
          versions: JSON.stringify(VERSIONS),
        });
        continue;
      }
      let fit = store.get(key);
      const found = fit !== undefined || PREDATES_TABLE.has(table);
      if (!fit) {
        // Fitted here, or (the adapter that predates the table) at some time nobody recorded.
        fit = simulateFit(launch, table, jobId, fitClockMs);
        store.set(key, fit);
        if (!found) fitClockMs += fit.seconds * 1000 + 45_000;
      }
      const outcome = found ? "reused" : "trained";
      outcomes.set(table, outcome);
      fitsEndMs = Math.max(fitsEndMs, fitClockMs);
      const losses = fit.curve.map((point) => point.loss);
      const first = losses[0] ?? 1.87;
      const last = losses[losses.length - 1] ?? 0.52;
      adapterFits.push({
        ...base,
        created_at: isoMicros(fitClockMs, 77),
        outcome,
        trained_by_job_id: fit.trainedBy?.jobId ?? null,
        trained_by_launch_run_id: fit.trainedBy?.launchRunId ?? null,
        trained_generator_version: fit.trainedBy?.generatorVersion ?? null,
        trained_at: fit.trainedBy ? fit.trainedAt : null,
        adapter_method: "rslora",
        adapter_rank: fit.launch.nemo.lora_rank,
        adapter_alpha: fit.launch.nemo.lora_rank,
        adapter_dropout: 0.05,
        adapter_target_modules: JSON.stringify(TARGET_MODULES),
        adapter_tensors: fit.tensors,
        trainable_parameters: fit.trainable,
        // The parameter count rides with the curve: an adapter of before it has neither.
        model_parameters: fit.curve.length ? model.parameters : null,
        adapter_bytes: fit.bytes,
        fit_status: "fitted",
        fit_seconds: fit.seconds,
        optimizer_steps: fit.done,
        planned_steps: fit.planned,
        stopped_by: fit.stoppedBy,
        fit_examples: fit.examples,
        fit_records: fit.launch.nemo.fit_records,
        fit_rows: Math.min(facts.sourceRows, 10_000),
        records_per_example: fit.launch.nemo.records_per_example,
        loss_first: first,
        loss_last: last,
        loss_min: losses.length ? Math.min(...losses) : null,
        tokens_per_record_mean: facts.tokensPerRecord,
        tokens_per_record_max: Math.round(facts.tokensPerRecord * 1.18),
        peak_memory_gb: fit.peakMemoryGb,
        device: GPU_DEVICE[launch.gpu],
        precision: "bf16",
        max_tokens: fit.maxTokens,
        progress: fit.curve.length ? JSON.stringify(fit.curve) : null,
        training: fit.curve.length
          ? JSON.stringify({
              gradient_accumulation_steps: ACCUMULATION,
              learning_rate: 5e-4,
              logging_steps: 1,
              lr_scheduler_type: "cosine",
              max_steps: fit.planned,
              optim: "adamw_torch",
              per_device_train_batch_size: 1,
            })
          : null,
        versions: JSON.stringify(VERSIONS),
        extras: JSON.stringify({
          base_family: model.family,
          temperature: launch.nemo.row_temperature,
          top_p: 1.0,
          repetition_penalty: 1.0,
        }),
      });
    }

    // Generation: every fitted table, one after another, each on every worker.
    let genClockMs = fitsEndMs + 95_000;
    for (const table of launch.tables) {
      const outcome = outcomes.get(table)!;
      const runId = tableRunId(launch, table);
      const facts = TABLES[table]!;
      const modelled = outcome === "trained" || outcome === "reused";
      const rows = table === "distribution_centers" ? 10 : Math.round(launch.numRows * (table === "users" ? 1 : 1.25));
      const key = mockAdapterKey(launch, table);
      const tableRng = new Random(seedFrom("ft-serve", launch.id, table));
      // A guided record is one record of the table's schema; unguided, a share is refused.
      const validShare =
        launch.nemo.record_guide === "schema" ? tableRng.between(0.965, 0.995) : tableRng.between(0.78, 0.9);
      const tokensPerRow = facts.tokensPerRecord * 0.92;
      // Tokens a second the server writes for this model on this GPU, all workers together.
      const tokensPerSecond = (launch.model === "smollm3-3b" ? 2_350 : 5_900) * launch.workers;
      const sequences = modelled ? Math.ceil(rows / validShare) : 0;
      const seconds = modelled ? Math.max(40, (sequences * tokensPerRow) / tokensPerSecond) : 20;
      const startedMs = genClockMs;
      const endedMs = startedMs + seconds * 1000;
      genClockMs = endedMs + 30_000;

      validationRuns.push({
        run_id: runId,
        reference_digest: sha256Hex(`${sourceFqn(table)}|10000|2026-12-snapshot`),
        reference_table: sourceFqn(table),
        landing_table: landingFqn(table),
        engine: FT_ENGINE,
        model_uri: model.uri,
        env: "dev",
        num_rows_requested: rows,
        valid_count: outcome === "failed" ? 0 : rows,
        dlq_count: 0,
        blocker_count: 0,
        dlq_by_rule: "{}",
        blocker_failure_ratio: 0.2,
        observed_blocker_ratio: 0,
        status: outcome === "failed" ? "FAILED_NO_ROWS" : "PASSED",
        status_reason: outcome === "failed" ? "the table's adapter could not be fitted: no row was generated" : null,
        excluded_blocker_rules: null,
        source_repeat_share: null,
        landing_repeat_share: null,
        repeat_share_delta: null,
        repeat_share_within_tolerance: null,
        created_at: isoMicros(endedMs + 20_000, 19),
        ...EMPTY_RECORD_COLUMNS,
        job_id: jobId,
        job_name: jobName,
        launch_run_id: launchRunId(launch),
        generator_version: launch.generatorVersion,
        launched_at: isoMicros(startMs),
        embedder_uri: "",
        seed: "derived",
        config_digest: configDigest(launch),
        config: snapshotOf(launch),
      });
      if (!modelled || !launch.serving) continue;

      const rejected = sequences - rows;
      const reasons: Record<string, number> =
        launch.nemo.record_guide === "schema"
          ? { "range:amount": Math.ceil(rejected * 0.7), "type:created_at": Math.floor(rejected * 0.3) }
          : {
              "category:status": Math.ceil(rejected * 0.45),
              no_record: Math.ceil(rejected * 0.3),
              whitespace_run: Math.floor(rejected * 0.25),
            };
      const bundles = 4;
      const processes = 2;
      const slices = launch.workers * processes * bundles;
      const share = (total: number, index: number) => Math.floor(total / slices) + (index < total % slices ? 1 : 0);
      let slice = 0;
      for (let worker = 0; worker < launch.workers; worker += 1) {
        const workerName = `${jobName}-${jobId.slice(-8)}-harness-${String.fromCharCode(97 + worker)}${worker}k${worker + 3}`;
        for (let bundle = 0; bundle < bundles; bundle += 1) {
          const windowStart = startedMs + (bundle / bundles) * seconds * 1000;
          const windowEnd = startedMs + ((bundle + 1) / bundles) * seconds * 1000;
          for (let process = 0; process < processes; process += 1) {
            const requests = share(sequences, slice);
            const valid = share(rows, slice);
            const completionTokens = Math.round(requests * tokensPerRow);
            const promptTokens = requests * 88;
            const sampler = process === 0;
            // The sampling process reads its worker's server: both processes' requests.
            const workerRequests = requests + share(sequences, slice + 1 - 2 * process);
            const samples = Math.max(2, Math.round((windowEnd - windowStart) / 15_000));
            const points = Math.min(samples, 40);
            const timeline = Array.from({ length: points }, (_, i) => {
              const at = windowStart + ((i + 1) / points) * (windowEnd - windowStart);
              const done = (bundle + (i + 1) / points) / bundles;
              return [
                Math.round(at / 100) / 10,
                Math.round(done * (sequences / launch.workers) * tokensPerRow),
                Math.round(done * (sequences / launch.workers) * 88),
                Math.round((0.18 + 0.3 * Math.sin(Math.PI * done) + tableRng.between(-0.02, 0.02)) * 1000) / 1000,
                Math.round(56 + tableRng.between(0, 8)),
                Math.round(tableRng.between(0, 24)),
                Math.round(tableRng.between(88, 99)),
                Math.round(GPU_MEMORY_MIB[launch.gpu] * tableRng.between(0.86, 0.9)),
              ];
            });
            const slow = launch.model === "smollm3-3b" ? 1 : 0.42;
            servingTelemetry.push({
              run_id: runId,
              created_at: isoMicros(windowEnd + 40, 3 + process),
              ...identity,
              landing_table: landingFqn(table),
              worker: workerName,
              process: 100 + process * 37 + worker,
              attempt: `${sha256Hex(`${runId}|${worker}|${process}`).slice(0, 12)}.${bundle + 1}`,
              window_start: isoMicros(windowStart),
              window_end: isoMicros(windowEnd),
              adapter_key: key,
              adapter_name: adapterName(table, key),
              requests,
              request_failures: bundle === 2 && process === 1 && worker === 0 ? 1 : 0,
              request_seconds_sum: Math.round(requests * 6.9 * slow * 1000) / 1000,
              request_seconds_max: Math.round((14 + tableRng.between(0, 9)) * slow * 1000) / 1000,
              prompt_tokens: promptTokens,
              completion_tokens: completionTokens,
              usage_missing: 0,
              rows_requested: valid,
              sequences: requests,
              rows_drawn: requests,
              rows_valid: valid,
              rows_rejected: requests - valid,
              rows_cut: 0,
              rows_short: 0,
              rejection_reasons: JSON.stringify(
                Object.fromEntries(
                  Object.entries(reasons)
                    .map(([reason, total]) => [reason, share(total, slice)] as const)
                    .filter(([, count]) => count > 0),
                ),
              ),
              guide: launch.nemo.record_guide,
              sampler,
              samples: sampler ? samples : null,
              sample_errors: sampler ? 0 : null,
              server_prompt_tokens: sampler ? workerRequests * 88 : null,
              server_generation_tokens: sampler ? Math.round(workerRequests * tokensPerRow) : null,
              server_preemptions: sampler ? 0 : null,
              histograms: sampler
                ? JSON.stringify({
                    queue: histogram(workerRequests, 0.62 * slow, 0.9, REQUEST_BOUNDS),
                    prefill: histogram(workerRequests, 0.31 * slow, 0.5, REQUEST_BOUNDS),
                    ttft: histogram(workerRequests, 0.93 * slow, 0.7, FIRST_TOKEN_BOUNDS),
                    inter_token: histogram(Math.round(workerRequests * tokensPerRow), 0.046 * slow, 0.35, TOKEN_BOUNDS),
                    decode: histogram(workerRequests, 5.6 * slow, 0.4, REQUEST_BOUNDS),
                    per_output_token: histogram(workerRequests, 0.048 * slow, 0.3, TOKEN_BOUNDS),
                    e2e: histogram(workerRequests, 6.5 * slow, 0.42, REQUEST_BOUNDS),
                  })
                : null,
              kv_cache_peak: sampler ? Math.round(tableRng.between(0.41, 0.52) * 1000) / 1000 : null,
              requests_running_peak: sampler ? 64 : null,
              requests_waiting_peak: sampler ? Math.round(tableRng.between(18, 40)) : null,
              gpu_utilisation_peak: sampler ? Math.round(tableRng.between(96, 100)) : null,
              gpu_memory_used_peak_mib: sampler ? Math.round(GPU_MEMORY_MIB[launch.gpu] * 0.91) : null,
              gpu_memory_total_mib: sampler ? GPU_MEMORY_MIB[launch.gpu] : null,
              timeline: sampler ? JSON.stringify({ columns: [...TIMELINE_COLUMNS], points: timeline }) : null,
              server: JSON.stringify({
                vllm: launch.generatorVersion.startsWith("0.13") ? "0.26.0" : "0.30.0",
                dtype: "bfloat16",
                max_model_len: model.context,
                gpu_memory_utilization: null,
                flags: ["language-model-only", "structured-outputs-config"],
                adapters: launch.tables.filter((t) => !NO_MODEL.has(t) && !launch.fails?.[t]).length,
                cross_process: true,
                ready_seconds: sampler && bundle === 0 ? 71.5 + worker * 3.2 : null,
              }),
              extras: null,
              telemetry_error: null,
            });
            slice += 1;
          }
        }
      }
    }
  }
  return { adapterFits, servingTelemetry, validationRuns };
}

let cached: FineTuningMock | null = null;

/** The fine-tuning mock, built once a process. */
export function getFineTuningMock(): FineTuningMock {
  cached ??= createFineTuningMock();
  return cached;
}
