/**
 * Fine-tuning telemetry (ADR 0056): what the FINE-TUNING section builds from the two tables a job
 * of an engine that fine-tunes writes beside `validation_runs`.
 *
 *   adapter_fits        one row per table and job: the adapter's shape, its fit, its loss curve,
 *                       and whether the job trained the adapter or found it in the store
 *   serving_telemetry   one row per generation bundle and process: the model client's requests
 *                       and tokens, what the engine drew, and (from the one process per worker
 *                       that samples it) the server's latency histograms and the GPU
 *
 * Every number of a `serving_telemetry` row is what was gained since the process's previous row,
 * so everything here SUMS rows and takes the MAXIMUM of the peaks. The server's series are a
 * worker's, never a table's: vLLM labels them by the served base model, not by adapter.
 *
 * Zod-free, like `record.ts`: the server, the mock and the web app all import values from here.
 */
import type { AdapterFitsRow, ServingTelemetryRow, ValidationRunsRow } from "../generated/schemas";

export const FIT_OUTCOMES = ["trained", "reused", "failed", "no_model"] as const;
export type FitOutcome = (typeof FIT_OUTCOMES)[number];

/** `adapter_fits.stopped_by`: what ended a fit. */
export const STOPPED_BY = ["records", "seconds"] as const;

/** The two JSON columns a list leaves out: a curve is up to 300 points a row. */
export const FIT_HEAVY_COLUMNS = ["progress", "training"] as const;
export type AdapterFitSummaryRow = Omit<AdapterFitsRow, (typeof FIT_HEAVY_COLUMNS)[number]>;

/** The four JSON columns the per-adapter serving query leaves out. */
export const SERVING_HEAVY_COLUMNS = ["histograms", "timeline", "server", "extras"] as const;
export type ServingSlimRow = Omit<ServingTelemetryRow, (typeof SERVING_HEAVY_COLUMNS)[number]>;

/** One point of a fit's loss curve (`adapter_fits.progress`). */
export interface FitPoint {
  step: number;
  seconds: number | null;
  loss: number | null;
  learning_rate: number | null;
  memory_gb: number | null;
}

/** The parsed JSON columns every fit row carries, list or detail. */
export interface FitParsed {
  /** `adapter_target_modules`, the modules the adapter was attached to. */
  target_modules: string[];
  /** `versions`: library → release, of the environment that fitted the adapter. */
  library_versions: Record<string, string>;
  /** `extras`: what only this engine reports about its fit. */
  engine_extras: Record<string, unknown>;
}

export type AdapterFitSummary = AdapterFitSummaryRow & FitParsed;

/** An `adapter_fits` row with every JSON column parsed. */
export type AdapterFit = AdapterFitsRow &
  FitParsed & {
    /** `progress`: one point a step, in step order; empty for a fit of before the curve was kept. */
    curve: FitPoint[];
    /** `training`: the trainer's own arguments. */
    training_args: Record<string, unknown>;
  };

const finite = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);

function parseJson(text: string | null | undefined): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

const asRecord = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};

/**
 * `adapter_fits.progress` as points: one a step (a trainer can log a step twice; the first wins), in
 * step order, with anything that is not a finite number read as null. Text that is not a JSON array
 * gives no point: a curve is a picture of a fit, never a reason to fail a page.
 */
export function parseCurve(text: string | null | undefined): FitPoint[] {
  const raw = parseJson(text);
  if (!Array.isArray(raw)) return [];
  const byStep = new Map<number, FitPoint>();
  for (const item of raw) {
    const point = asRecord(item);
    const step = finite(point.step);
    if (step === null || byStep.has(step)) continue;
    byStep.set(step, {
      step,
      seconds: finite(point.seconds),
      loss: finite(point.loss),
      learning_rate: finite(point.learning_rate),
      memory_gb: finite(point.memory_gb),
    });
  }
  return [...byStep.values()].sort((a, b) => a.step - b.step);
}

function parseFitJson(row: Pick<AdapterFitsRow, "adapter_target_modules" | "versions" | "extras">): FitParsed {
  const modules = parseJson(row.adapter_target_modules);
  const versions = asRecord(parseJson(row.versions));
  return {
    target_modules: Array.isArray(modules) ? modules.filter((m): m is string => typeof m === "string") : [],
    library_versions: Object.fromEntries(
      Object.entries(versions).filter((entry): entry is [string, string] => typeof entry[1] === "string"),
    ),
    engine_extras: asRecord(parseJson(row.extras)),
  };
}

export function parseFitSummary(row: AdapterFitSummaryRow): AdapterFitSummary {
  return { ...row, ...parseFitJson(row) };
}

export function parseFit(row: AdapterFitsRow): AdapterFit {
  return {
    ...row,
    ...parseFitJson(row),
    curve: parseCurve(row.progress),
    training_args: asRecord(parseJson(row.training)),
  };
}

/** A fit row without its two heavy columns, as a list carries it. */
export function slimFit(row: AdapterFitsRow): AdapterFitSummaryRow {
  const { progress: _progress, training: _training, ...rest } = row;
  return rest;
}

// ---------------------------------------------------------------- engines --

/** One fine-tuning engine as `adapter_fits` knows it (`GET /api/fine-tuning/engines`). */
export interface FineTuningEngine {
  engine: string;
  /** Distinct adapters (`adapter_key`). */
  adapters: number;
  /** Rows: one per table and job. */
  fits: number;
  trained: number;
  reused: number;
  failed: number;
  /** Distinct landing tables. */
  tables: number;
  latest_at: string | null;
}

/** `FineTuningEngine` per engine of the rows, most adapters first (the mock's `fits.engines`). */
export function summarizeEngines(
  fits: readonly Pick<AdapterFitsRow, "engine" | "adapter_key" | "outcome" | "landing_table" | "created_at">[],
): FineTuningEngine[] {
  const groups = new Map<string, (typeof fits)[number][]>();
  for (const fit of fits) {
    if (!fit.engine) continue;
    const group = groups.get(fit.engine);
    if (group) group.push(fit);
    else groups.set(fit.engine, [fit]);
  }
  const count = (group: readonly { outcome: string | null }[], outcome: FitOutcome) =>
    group.filter((fit) => fit.outcome === outcome).length;
  return [...groups]
    .map(([engine, group]) => ({
      engine,
      adapters: new Set(group.map((fit) => fit.adapter_key).filter(Boolean)).size,
      fits: group.length,
      trained: count(group, "trained"),
      reused: count(group, "reused"),
      failed: count(group, "failed"),
      tables: new Set(group.map((fit) => fit.landing_table).filter(Boolean)).size,
      latest_at:
        group
          .map((fit) => fit.created_at)
          .sort()
          .pop() ?? null,
    }))
    .sort((a, b) => b.adapters - a.adapters || (a.engine < b.engine ? -1 : 1));
}

// ---------------------------------------------------------------- adapters --

/** Share of the planned optimizer steps a fit ran, 0 to 1; null when either is unknown. */
export function stepsShare(fit: Pick<AdapterFitsRow, "optimizer_steps" | "planned_steps">): number | null {
  const { optimizer_steps: done, planned_steps: planned } = fit;
  if (done === null || planned === null || planned <= 0) return null;
  return Math.min(1, done / planned);
}

/** Whether the time cap, not the data, ended the fit. */
export const cutByCap = (fit: Pick<AdapterFitsRow, "stopped_by">): boolean => fit.stopped_by === "seconds";

/** The devices a fit reports when it did not run on a GPU profile's card: a development machine's. */
const OFF_PROFILE_DEVICES: ReadonlySet<string> = new Set(["Apple Metal", "cpu"]);

/**
 * Whether a fit ran on the card its GPU profile names. On a development machine the profile is the
 * card a job would use, not the device that fitted (the row says which in `device`), so the fit's
 * memory is not a share of that card's. A row that names no device is taken to have.
 */
export const fittedOnProfileCard = (fit: Pick<AdapterFitsRow, "device">): boolean =>
  !fit.device || !OFF_PROFILE_DEVICES.has(fit.device);

/** Trainable parameters over the base model's, 0 to 1; null when either is unknown. */
export function trainableShare(fit: Pick<AdapterFitsRow, "trainable_parameters" | "model_parameters">): number | null {
  const { trainable_parameters: trained, model_parameters: total } = fit;
  if (trained === null || total === null || total <= 0) return null;
  return trained / total;
}

/**
 * The row that describes how an adapter was fitted: the one of the job that trained it when the
 * table holds it, else the oldest row (an adapter fitted before the table existed is only ever
 * `reused`, and every row of an adapter reads the same store).
 */
export function trainingFit<T extends Pick<AdapterFitsRow, "outcome" | "created_at">>(fits: readonly T[]): T | null {
  if (!fits.length) return null;
  const oldestFirst = [...fits].sort((a, b) =>
    a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0,
  );
  return oldestFirst.find((fit) => fit.outcome === "trained") ?? oldestFirst[0]!;
}

/**
 * The launch that fitted an adapter, as its rows name it from the origin file beside the adapter:
 * its Dataflow job id, else its launch's base run id. Null for an adapter fitted before fits left
 * that file. A row can name a launch whose own row the table does not hold (the table was created
 * later, or the launch wrote elsewhere): the adapter is then known by who fitted it, not "older".
 */
export function trainedBy(
  fit: Pick<
    AdapterFitsRow,
    "trained_by_job_id" | "trained_by_launch_run_id" | "trained_at" | "trained_generator_version"
  >,
): { job: string; at: string | null; generator_version: string | null } | null {
  const job = fit.trained_by_job_id ?? fit.trained_by_launch_run_id;
  return job ? { job, at: fit.trained_at, generator_version: fit.trained_generator_version } : null;
}

/** One adapter (an `adapter_key`) as a list shows it: its fit and how often jobs used it. */
export interface AdapterSummary {
  adapter_key: string;
  /** `trainingFit` of its rows. */
  fit: AdapterFitSummary;
  /** Whether the job that trained it wrote a row: false for an adapter older than the table. */
  trained_recorded: boolean;
  /** Rows of the adapter: the jobs that trained or served it. */
  jobs: number;
  reuses: number;
  first_seen: string;
  last_seen: string;
  generator_versions: string[];
}

/** Rows grouped by `adapter_key`, newest adapter first. A row with no key (a store that could not be read) is its own group. */
export function summarizeAdapters(fits: readonly AdapterFitSummary[]): AdapterSummary[] {
  const groups = new Map<string, AdapterFitSummary[]>();
  for (const fit of fits) {
    const key = fit.adapter_key ?? `run:${fit.run_id}`;
    const group = groups.get(key);
    if (group) group.push(fit);
    else groups.set(key, [fit]);
  }
  const out: AdapterSummary[] = [];
  for (const [key, group] of groups) {
    const times = group.map((fit) => fit.created_at).sort();
    out.push({
      adapter_key: key,
      fit: trainingFit(group)!,
      trained_recorded: group.some((fit) => fit.outcome === "trained"),
      jobs: group.length,
      reuses: group.filter((fit) => fit.outcome === "reused").length,
      first_seen: times[0]!,
      last_seen: times[times.length - 1]!,
      generator_versions: [
        ...new Set(group.map((fit) => fit.generator_version).filter((v): v is string => !!v)),
      ].sort(),
    });
  }
  return out.sort((a, b) => (a.last_seen < b.last_seen ? 1 : a.last_seen > b.last_seen ? -1 : 0));
}

// ----------------------------------------------------------------- serving --

/** The requests and the sampling tally of one table's run, summed over its rows. */
export interface ServingRunSummary {
  run_id: string;
  landing_table: string | null;
  adapter_key: string | null;
  adapter_name: string | null;
  job_id: string | null;
  launch_run_id: string | null;
  generator_version: string | null;
  guide: string | null;
  /** Rows summed: one per bundle and process. */
  bundles: number;
  window_start: string | null;
  window_end: string | null;
  requests: number;
  request_failures: number;
  request_seconds_sum: number;
  request_seconds_max: number;
  prompt_tokens: number;
  completion_tokens: number;
  usage_missing: number;
  rows_requested: number;
  sequences: number;
  rows_drawn: number;
  rows_valid: number;
  rows_rejected: number;
  rows_cut: number;
  rows_short: number;
}

const SUMMED = [
  "requests",
  "request_failures",
  "request_seconds_sum",
  "prompt_tokens",
  "completion_tokens",
  "usage_missing",
  "rows_requested",
  "sequences",
  "rows_drawn",
  "rows_valid",
  "rows_rejected",
  "rows_cut",
  "rows_short",
] as const satisfies readonly (keyof ServingSlimRow & keyof ServingRunSummary)[];

const earlier = (a: string | null, b: string | null) => (a === null ? b : b === null ? a : a < b ? a : b);
const later = (a: string | null, b: string | null) => (a === null ? b : b === null ? a : a > b ? a : b);

/** Rows summed per `run_id` (a table of a launch), in the order the runs first appear. */
export function summarizeServingRuns(rows: readonly ServingSlimRow[]): ServingRunSummary[] {
  const runs = new Map<string, ServingRunSummary>();
  for (const row of rows) {
    let run = runs.get(row.run_id);
    if (!run) {
      run = {
        run_id: row.run_id,
        landing_table: row.landing_table,
        adapter_key: row.adapter_key,
        adapter_name: row.adapter_name,
        job_id: row.job_id,
        launch_run_id: row.launch_run_id,
        generator_version: row.generator_version,
        guide: row.guide,
        bundles: 0,
        window_start: null,
        window_end: null,
        requests: 0,
        request_failures: 0,
        request_seconds_sum: 0,
        request_seconds_max: 0,
        prompt_tokens: 0,
        completion_tokens: 0,
        usage_missing: 0,
        rows_requested: 0,
        sequences: 0,
        rows_drawn: 0,
        rows_valid: 0,
        rows_rejected: 0,
        rows_cut: 0,
        rows_short: 0,
      };
      runs.set(row.run_id, run);
    }
    run.bundles += 1;
    run.adapter_key ??= row.adapter_key;
    run.adapter_name ??= row.adapter_name;
    run.guide ??= row.guide;
    run.window_start = earlier(run.window_start, row.window_start);
    run.window_end = later(run.window_end, row.window_end);
    run.request_seconds_max = Math.max(run.request_seconds_max, row.request_seconds_max ?? 0);
    for (const column of SUMMED) run[column] += row[column] ?? 0;
  }
  return [...runs.values()];
}

/** Seconds between a window's two ends; null when either is missing or they are out of order. */
export function windowSeconds(start: string | null, end: string | null): number | null {
  if (!start || !end) return null;
  const seconds = (Date.parse(end) - Date.parse(start)) / 1000;
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

/** `numerator / denominator`, or null when the denominator is not positive. */
export const ratio = (numerator: number, denominator: number | null): number | null =>
  denominator !== null && denominator > 0 ? numerator / denominator : null;

/** One of the server's latency histograms, summed over rows: cumulative counts by upper bound. */
export interface LatencyHistogram {
  /** Seconds observed, added over the observations. */
  sum: number;
  count: number;
  /** Ascending by `le`; the last bucket's bound is null (+Inf) when the server exposed one. */
  buckets: { le: number | null; count: number }[];
}

/** The histograms a row can hold, in the order a request meets them. */
export const HISTOGRAM_KEYS = ["queue", "prefill", "ttft", "inter_token", "decode", "per_output_token", "e2e"] as const;
export type HistogramKey = (typeof HISTOGRAM_KEYS)[number];

/**
 * `serving_telemetry.histograms` of several rows, added: `{name: {sum, count, buckets: {le: n}}}`
 * per row, `buckets` cumulative. A row names every bound of the server's buckets; one written
 * before that named only the bounds that had gained something, and a bound a row does not name
 * gained nothing there, so adding per bound is right for both.
 */
export function sumHistograms(texts: readonly (string | null)[]): Partial<Record<string, LatencyHistogram>> {
  const totals = new Map<string, { sum: number; count: number; buckets: Map<string, number> }>();
  for (const text of texts) {
    for (const [name, value] of Object.entries(asRecord(parseJson(text)))) {
      const histogram = asRecord(value);
      let total = totals.get(name);
      if (!total) totals.set(name, (total = { sum: 0, count: 0, buckets: new Map() }));
      total.sum += finite(histogram.sum) ?? 0;
      total.count += finite(histogram.count) ?? 0;
      for (const [bound, count] of Object.entries(asRecord(histogram.buckets)))
        total.buckets.set(bound, (total.buckets.get(bound) ?? 0) + (finite(count) ?? 0));
    }
  }
  const out: Partial<Record<string, LatencyHistogram>> = {};
  for (const [name, total] of totals) {
    const buckets = [...total.buckets]
      .map(([bound, count]) => ({ le: bound === "+Inf" ? null : Number(bound), count }))
      .filter((bucket) => bucket.le === null || Number.isFinite(bucket.le))
      .sort((a, b) => (a.le ?? Infinity) - (b.le ?? Infinity));
    out[name] = { sum: total.sum, count: total.count, buckets };
  }
  return out;
}

/** What one worker's sampling process read of its server and its GPU, over the job. */
export interface ServingWorkerSummary {
  worker: string;
  /** Rows of this worker that hold readings. */
  rows: number;
  samples: number;
  sample_errors: number;
  server_prompt_tokens: number | null;
  server_generation_tokens: number | null;
  server_preemptions: number | null;
  kv_cache_peak: number | null;
  requests_running_peak: number | null;
  requests_waiting_peak: number | null;
  gpu_utilisation_peak: number | null;
  gpu_memory_used_peak_mib: number | null;
  gpu_memory_total_mib: number | null;
  window_start: string | null;
  window_end: string | null;
}

const addNullable = (total: number | null, value: number | null) => (value === null ? total : (total ?? 0) + value);
const maxNullable = (peak: number | null, value: number | null) =>
  value === null ? peak : peak === null ? value : Math.max(peak, value);

/** The columns of a timeline point, as the worker writes them. */
export const TIMELINE_COLUMNS = [
  "t",
  "generation_tokens",
  "prompt_tokens",
  "kv_cache",
  "running",
  "waiting",
  "gpu_utilisation",
  "gpu_memory_used_mib",
] as const;
export type TimelineColumn = (typeof TIMELINE_COLUMNS)[number];
export type TimelinePoint = Record<TimelineColumn, number | null>;

/** A worker's readings over time, oldest first. */
export interface WorkerTimeline {
  worker: string;
  points: TimelinePoint[];
}

/** Points a job page draws per worker: more than a chart shows, few enough to send. */
export const TIMELINE_MAX_POINTS = 600;

function parseTimeline(text: string | null): TimelinePoint[] {
  const raw = asRecord(parseJson(text));
  const columns = Array.isArray(raw.columns) ? raw.columns : [];
  const points = Array.isArray(raw.points) ? raw.points : [];
  const index = new Map(columns.map((name, i) => [String(name), i] as const));
  const out: TimelinePoint[] = [];
  for (const point of points) {
    if (!Array.isArray(point)) continue;
    const read = (column: TimelineColumn) => {
      const at = index.get(column);
      return at === undefined ? null : finite(point[at]);
    };
    if (read("t") === null) continue;
    out.push(Object.fromEntries(TIMELINE_COLUMNS.map((column) => [column, read(column)])) as TimelinePoint);
  }
  return out;
}

/** Every `step`-th point, keeping the last: a long timeline thinned to at most `limit` points. */
function thin<T>(points: T[], limit: number): T[] {
  if (points.length <= limit) return points;
  const step = Math.ceil(points.length / limit);
  const out = points.filter((_, i) => i % step === 0);
  if (out[out.length - 1] !== points[points.length - 1]) out.push(points[points.length - 1]!);
  return out;
}

/** What a job's `serving_telemetry` rows add up to (`GET /api/fine-tuning/jobs/:id`). */
export interface ServingSummary {
  /** Rows read; 0 for a job that recorded none. */
  rows: number;
  /** Whether more rows exist than were read (the query's limit was reached). */
  truncated: boolean;
  window_start: string | null;
  window_end: string | null;
  /** Per table of the job: its client's requests and its engine's tally. */
  runs: ServingRunSummary[];
  /** The refusals of every table, reason → count, most frequent first. */
  rejection_reasons: { run_id: string; reason: string; count: number }[];
  /** Per worker: what its sampling process read. Empty when no process sampled. */
  workers: ServingWorkerSummary[];
  /** The server's latency histograms, added over every worker's rows. */
  histograms: Partial<Record<string, LatencyHistogram>>;
  timelines: WorkerTimeline[];
  /** What the model client knew of its server, from the first row that says. */
  server: Record<string, unknown> | null;
}

export const EMPTY_SERVING: ServingSummary = {
  rows: 0,
  truncated: false,
  window_start: null,
  window_end: null,
  runs: [],
  rejection_reasons: [],
  workers: [],
  histograms: {},
  timelines: [],
  server: null,
};

/** `ServingSummary` of a job's rows; `limit` is the query's, to say when it cut them. */
export function summarizeServing(rows: readonly ServingTelemetryRow[], limit?: number): ServingSummary {
  if (!rows.length) return EMPTY_SERVING;
  const reasons = new Map<string, number>();
  const workers = new Map<string, ServingWorkerSummary>();
  const timelines = new Map<string, TimelinePoint[]>();
  let server: Record<string, unknown> | null = null;
  let start: string | null = null;
  let end: string | null = null;
  for (const row of rows) {
    start = earlier(start, row.window_start);
    end = later(end, row.window_end);
    for (const [reason, count] of Object.entries(asRecord(parseJson(row.rejection_reasons)))) {
      const key = `${row.run_id}\n${reason}`;
      reasons.set(key, (reasons.get(key) ?? 0) + (finite(count) ?? 0));
    }
    if (server === null && row.server) {
      const facts = asRecord(parseJson(row.server));
      if (Object.keys(facts).length) server = facts;
    }
    if (!row.sampler) continue;
    const name = row.worker ?? "unknown";
    let worker = workers.get(name);
    if (!worker) {
      worker = {
        worker: name,
        rows: 0,
        samples: 0,
        sample_errors: 0,
        server_prompt_tokens: null,
        server_generation_tokens: null,
        server_preemptions: null,
        kv_cache_peak: null,
        requests_running_peak: null,
        requests_waiting_peak: null,
        gpu_utilisation_peak: null,
        gpu_memory_used_peak_mib: null,
        gpu_memory_total_mib: null,
        window_start: null,
        window_end: null,
      };
      workers.set(name, worker);
    }
    worker.rows += 1;
    worker.samples += row.samples ?? 0;
    worker.sample_errors += row.sample_errors ?? 0;
    worker.server_prompt_tokens = addNullable(worker.server_prompt_tokens, row.server_prompt_tokens);
    worker.server_generation_tokens = addNullable(worker.server_generation_tokens, row.server_generation_tokens);
    worker.server_preemptions = addNullable(worker.server_preemptions, row.server_preemptions);
    worker.kv_cache_peak = maxNullable(worker.kv_cache_peak, row.kv_cache_peak);
    worker.requests_running_peak = maxNullable(worker.requests_running_peak, row.requests_running_peak);
    worker.requests_waiting_peak = maxNullable(worker.requests_waiting_peak, row.requests_waiting_peak);
    worker.gpu_utilisation_peak = maxNullable(worker.gpu_utilisation_peak, row.gpu_utilisation_peak);
    worker.gpu_memory_used_peak_mib = maxNullable(worker.gpu_memory_used_peak_mib, row.gpu_memory_used_peak_mib);
    worker.gpu_memory_total_mib = maxNullable(worker.gpu_memory_total_mib, row.gpu_memory_total_mib);
    worker.window_start = earlier(worker.window_start, row.window_start);
    worker.window_end = later(worker.window_end, row.window_end);
    const points = parseTimeline(row.timeline);
    if (points.length) timelines.set(name, [...(timelines.get(name) ?? []), ...points]);
  }
  return {
    rows: rows.length,
    truncated: limit !== undefined && rows.length >= limit,
    window_start: start,
    window_end: end,
    runs: summarizeServingRuns(rows),
    rejection_reasons: [...reasons]
      .map(([key, count]) => {
        const [run_id, reason] = key.split("\n") as [string, string];
        return { run_id, reason, count };
      })
      .sort((a, b) => b.count - a.count || (a.reason < b.reason ? -1 : 1)),
    workers: [...workers.values()].sort((a, b) => (a.worker < b.worker ? -1 : 1)),
    histograms: sumHistograms(rows.filter((row) => row.sampler).map((row) => row.histograms)),
    timelines: [...timelines]
      .map(([worker, points]) => ({
        worker,
        points: thin(
          points.sort((a, b) => (a.t ?? 0) - (b.t ?? 0)),
          TIMELINE_MAX_POINTS,
        ),
      }))
      .sort((a, b) => (a.worker < b.worker ? -1 : 1)),
    server,
  };
}

// -------------------------------------------------------------------- jobs --

/**
 * What identifies the job a row belongs to, for a link: its Dataflow job id, else the launch's
 * base run id (a launch outside Dataflow has no job id), else the table's own run id.
 */
export function jobKeyOf(row: { job_id: string | null; launch_run_id: string | null; run_id: string }): string {
  return row.job_id ?? row.launch_run_id ?? row.run_id;
}

const oldestFirst = <T extends { created_at: string; run_id: string }>(rows: readonly T[]): T[] =>
  [...rows].sort((a, b) =>
    a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : a.run_id < b.run_id ? -1 : 1,
  );

/** One adapter in full (`GET /api/fine-tuning/adapters?keys=`): its lineage, what it served, and the runs it was part of. */
export interface AdapterDetail {
  adapter_key: string;
  /** Every row of the adapter, oldest first: the job that trained it and each job that served it. */
  fits: AdapterFit[];
  /** Per run that generated through the adapter: its requests and its sampling tally. */
  serving: ServingRunSummary[];
  /** The `validation_runs` rows of those runs: what landed, and the launch's config snapshot. */
  runs: ValidationRunsRow[];
}

/** `AdapterDetail` for each of `keys` that has a row, in the order asked. */
export function buildAdapterDetails(
  keys: readonly string[],
  fits: readonly AdapterFitsRow[],
  serving: readonly ServingSlimRow[],
  runs: readonly ValidationRunsRow[],
): AdapterDetail[] {
  const out: AdapterDetail[] = [];
  for (const key of new Set(keys)) {
    const own = oldestFirst(fits.filter((fit) => fit.adapter_key === key));
    if (!own.length) continue;
    const runIds = new Set(own.map((fit) => fit.run_id));
    out.push({
      adapter_key: key,
      fits: own.map(parseFit),
      serving: summarizeServingRuns(oldestFirst(serving.filter((row) => row.adapter_key === key))),
      runs: oldestFirst(runs.filter((run) => runIds.has(run.run_id))),
    });
  }
  return out;
}

/** One job's fine-tuning record (`GET /api/fine-tuning/jobs/:id`). */
export interface FineTuningJob {
  /** What was asked for: a Dataflow job id, a launch's base run id, or a table's run id. */
  id: string;
  job_id: string | null;
  launch_run_id: string | null;
  job_name: string | null;
  generator_versions: string[];
  engines: string[];
  model_uris: string[];
  /** The job's `adapter_fits` rows, oldest first, without their curves. */
  fits: AdapterFitSummary[];
  runs: ValidationRunsRow[];
  serving: ServingSummary;
}

const distinct = (values: readonly (string | null)[]) => [...new Set(values.filter((v): v is string => !!v))].sort();

/** A job's record from its rows; null when neither telemetry table holds one (not a job this section knows). */
export function buildJob(
  id: string,
  fits: readonly AdapterFitSummaryRow[],
  serving: readonly ServingTelemetryRow[],
  runs: readonly ValidationRunsRow[],
  servingLimit?: number,
): FineTuningJob | null {
  if (!fits.length && !serving.length) return null;
  const rows = [...fits, ...serving];
  const first = <K extends "job_id" | "launch_run_id" | "job_name">(column: K) =>
    rows.find((row) => row[column])?.[column] ?? null;
  return {
    id,
    job_id: first("job_id"),
    launch_run_id: first("launch_run_id"),
    job_name: first("job_name"),
    generator_versions: distinct(rows.map((row) => row.generator_version)),
    engines: distinct(rows.map((row) => row.engine)),
    model_uris: distinct(rows.map((row) => row.model_uri)),
    fits: oldestFirst(fits).map(parseFitSummary),
    runs: oldestFirst(runs),
    serving: summarizeServing(oldestFirst(serving), servingLimit),
  };
}

/** The run ids a job's telemetry rows name: the `validation_runs` rows to read with them. */
export function jobRunIds(fits: readonly { run_id: string }[], serving: readonly { run_id: string }[]): string[] {
  return [...new Set([...fits, ...serving].map((row) => row.run_id))].sort();
}
