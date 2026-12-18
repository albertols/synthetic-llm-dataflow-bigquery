/**
 * `DATA_SOURCE=bigquery`: every call runs named queries from queries/registry.ts
 * against `synthetic_data_quality.*` and `synthetic_rag.*`.
 *
 * Per query: parameters only (never client text in SQL), a dry run first (its
 * `totalBytesProcessed` is added to the request's `x-bq-bytes-estimate` and
 * refused above MAX_BYTES_BILLED), then the job with `maximumBytesBilled` set
 * as well. Rows are normalized to the wire format (TIMESTAMP → ISO string with
 * microseconds, INT64 → number, JSON → parsed) and validated against the
 * generated zod; a mismatch is a ContractError (HTTP 502), never a silent pass —
 * except a vocabulary value newer than the contract, which passes through as a
 * string with a warning (`x-contract-warnings`), so one new status never blanks a
 * whole list. Results are cached in memory (LRU keyed by the full SQL text and
 * parameters, TTL) and never persisted. The runner's ADC stays in this process.
 */
import {
  adapterFitsRowSchema,
  adapterFitSummaryRowSchema,
  buildAdapterDetails,
  buildGenerationRecord,
  buildJob,
  chunkMetaSchema,
  evaluationDataHistoryRowSchema,
  evaluationMetricsRowSchema,
  evaluationProfilesRowSchema,
  evaluationRowFlagsRowSchema,
  evaluationSummarySchema,
  fineTuningEngineSchema,
  freetextPoolsRowSchema,
  jobRunIds,
  parseFitSummary,
  ragChunksRowSchema,
  SERVING_ROWS_LIMIT,
  servingSlimRowSchema,
  servingTelemetryRowSchema,
  sourceTableStatsRowSchema,
  type EvaluationFilterParsed as Filters,
  trendPointSchema,
  validationRunsRowSchema,
  type AdapterDetail,
  type AdapterFitSummary,
  type ChunkMeta,
  type Comparison,
  type DlqSummary,
  type EvaluationAdjustments,
  type EvaluationDetail,
  type EvaluationFilterParsed,
  type EvaluationRecord,
  type EvaluationSummary,
  type Facets,
  type FineTuningEngine,
  type FineTuningJob,
  type FitsFilterParsed,
  type FreetextPool,
  type GenerationRecord,
  type MetricRow,
  type Page,
  type ProfileRow,
  type RagSet,
  type RelationshipModel,
  type RunFilterParsed,
  type SourceStats,
  type SourceTableStatsRow,
  type Sweep,
  type TrendPoint,
  type TrendQueryParsed,
  type ValidationRun,
  type ValidationRunsRow,
} from "@synthetic-platform/contracts";
import { LRUCache } from "lru-cache";
import { z } from "zod";

import type { ServerConfig } from "../config";
import { normalizeRows } from "../normalize";
import {
  assertReadOnly,
  QUERIES,
  type Datasets,
  type NamedQuery,
  type ParamType,
  type QueryName,
  type SortKey,
} from "../queries/registry";
import {
  ADJUSTMENT_RUNS_LIMIT,
  adjustmentRunsFilter,
  assembleSourceStats,
  blockerFlags,
  buildAdjustments,
  buildComparison,
  buildFacets,
  buildSweeps,
  hasAdjustmentKeys,
  parseCounts,
  parseJsonText,
  resolveTable,
  sortDlq,
  toSummary,
} from "./shared";
import {
  BytesCapError,
  ContractError,
  newContext,
  type DataProvider,
  type ProfileFilter,
  type QueryContext,
  type RagChunks,
  type RagChunksFilter,
  type SourceStatsFilter,
} from "./types";

type TelemetryTable = "adapter_fits" | "serving_telemetry";
/** `adapter_fits` rows one adapter page or job page reads: an adapter's jobs, or a job's tables. */
const FITS_FOR_KEYS_LIMIT = 5000;
/** `validation_runs` rows read with them. */
const RUNS_OF_LIMIT = 1000;

/** BigQuery's "Not found: Table p:d.t", or the emulator's "Table not found: `p.d.t`", for this table. */
export function isMissingTable(error: unknown, table: string): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return /not found: table|table not found/i.test(message) && message.includes(table);
}

/** What a response says of a telemetry table the project has not created (`x-contract-warnings`). */
export function missingTableWarning(qualityDataset: string, table: string): string {
  return `table not found: ${qualityDataset}.${table} (optional, ADR 0056; create it from config/bq_schema/synthetic_data_quality/${table}.schema.json)`;
}

/** The rows of `evaluations.sweepCandidates`: the registry's columns a sweep is keyed on and reads. */
const sweepCandidateSchema = evaluationDataHistoryRowSchema.pick({
  evaluation_id: true,
  evaluated_at: true,
  status: true,
  engine: true,
  generator_version: true,
  tables: true,
  num_rows_requested: true,
  seed: true,
  generation_params: true,
  generator_config_digest: true,
  overall_score: true,
  fidelity_score: true,
  privacy_score: true,
  integrity_score: true,
  diversity_score: true,
  metrics_fail: true,
  metrics_warn: true,
});

/** The slice of `@google-cloud/bigquery` the provider uses (a stub implements it in tests). */
export interface BigQueryJob {
  metadata?: { statistics?: { totalBytesProcessed?: string | number | null } | null } | null;
  getQueryResults(options?: Record<string, unknown>): Promise<unknown[]>;
}
export interface BigQueryClient {
  createQueryJob(options: Record<string, unknown>): Promise<unknown[]>;
}

type Params = Record<string, unknown>;

interface ZodIssueLike {
  code: string;
  path: PropertyKey[];
  values?: unknown[];
}

function getPath(root: unknown, path: readonly PropertyKey[]): unknown {
  let node = root;
  for (const key of path) {
    if (node === null || typeof node !== "object") return undefined;
    node = (node as Record<PropertyKey, unknown>)[key];
  }
  return node;
}

function setPath(root: unknown, path: readonly PropertyKey[], value: unknown) {
  const parent = getPath(root, path.slice(0, -1));
  if (parent !== null && typeof parent === "object") (parent as Record<PropertyKey, unknown>)[path.at(-1)!] = value;
}

/**
 * When every issue is a vocabulary miss (a string outside a generated z.enum), validate
 * a copy with a known member in each spot, then put the live strings back: the rows pass
 * as they are and each distinct (field, value) becomes a warning. Null otherwise.
 */
export function tolerateVocabulary<T>(
  name: string,
  schema: z.ZodType<T[]>,
  rows: readonly Record<string, unknown>[],
  issues: readonly ZodIssueLike[],
): { data: T[]; warnings: string[] } | null {
  const vocabulary = issues.filter(
    (i) =>
      i.code === "invalid_value" &&
      Array.isArray(i.values) &&
      i.values.length > 0 &&
      i.values.every((v) => typeof v === "string") &&
      typeof getPath(rows, i.path) === "string",
  );
  if (!vocabulary.length || vocabulary.length !== issues.length) return null;
  const patched = structuredClone(rows) as Record<string, unknown>[];
  for (const issue of vocabulary) setPath(patched, issue.path, issue.values![0]);
  const again = schema.safeParse(patched);
  if (!again.success) return null;
  const seen = new Map<string, number>();
  for (const issue of vocabulary) {
    const value = getPath(rows, issue.path) as string;
    setPath(again.data, issue.path, value);
    const field = issue.path.filter((k) => typeof k !== "number").join(".");
    const key = `${name}: ${field}=${JSON.stringify(value)} not in the contract vocabulary`;
    seen.set(key, (seen.get(key) ?? 0) + 1);
  }
  return { data: again.data, warnings: [...seen].map(([key, n]) => (n > 1 ? `${key} (${n} rows)` : key)) };
}

interface Cached {
  rows: Record<string, unknown>[];
  bytes: number;
}

const summaryPage = z.array(evaluationSummarySchema.extend({ total_rows: z.int().nonnegative() }));
const dlqRows = z.array(
  z.object({
    run_id: z.string(),
    rule_id: z.string().nullable(),
    error_type: z.string().nullable(),
    pipeline_step: z.string().nullable(),
    stage: z.string().nullable(),
    count: z.int().nonnegative(),
    first_seen: z.iso.datetime({ offset: true }).nullable(),
    last_seen: z.iso.datetime({ offset: true }).nullable(),
    raw_record: z.string().nullable(),
    error_detail: z.string().nullable(),
  }),
);

/**
 * The client's options. With `BQ_EMULATOR_HOST` the client talks to a BigQuery
 * emulator on this machine: its endpoint, and an auth client that adds no
 * credentials (the library fetches a token for every other endpoint, and an
 * emulator has no one to ask). Everything after the client is the same: the
 * read-only check, the dry run, the bytes cap and the contract validation.
 */
export async function bigQueryOptions(config: ServerConfig): Promise<Record<string, unknown>> {
  const options = { projectId: config.GCP_PROJECT, location: config.BQ_LOCATION };
  if (!config.BQ_EMULATOR_HOST) return options;
  const { PassThroughClient } = await import("google-auth-library");
  return { ...options, apiEndpoint: config.BQ_EMULATOR_HOST, authClient: new PassThroughClient() };
}

const SCALAR_TYPES = new Set(["STRING", "INT64", "FLOAT64", "BOOL"]);

function literal(value: unknown, type: string, name: string): string {
  if (!SCALAR_TYPES.has(type)) throw new Error(`parameter "${name}": no literal form for type ${type}`);
  if (value === null || value === undefined) return `CAST(NULL AS ${type})`;
  if (type === "STRING") {
    if (typeof value !== "string") throw new Error(`parameter "${name}" is not text`);
    // A JSON string is a GoogleSQL string literal: both quote with ", escape
    // " and \ with a backslash, and write control characters as \n or \uXXXX.
    return JSON.stringify(value);
  }
  if (type === "BOOL") {
    if (typeof value !== "boolean") throw new Error(`parameter "${name}" is not a boolean`);
    return value ? "TRUE" : "FALSE";
  }
  const number = typeof value === "string" ? Number(value) : value;
  if (typeof number !== "number" || !Number.isFinite(number) || (type === "INT64" && !Number.isInteger(number)))
    throw new Error(`parameter "${name}" is not ${type === "INT64" ? "an integer" : "a number"}`);
  return String(number);
}

/**
 * The SQL with every `@parameter` written out as a typed literal, for an
 * emulator (`BQ_EMULATOR_HOST`) only. The BigQuery emulator of the local stack
 * does not implement typed query parameters: a NULL one loses its type, an
 * array one is always read as ARRAY<STRING>, and a number must arrive as text.
 * So `CAST(NULL AS STRING)`, `ARRAY<INT64>[5000]` and a JSON-escaped string
 * take their place. A value never reaches the SQL unencoded: text goes through
 * `JSON.stringify`, a number must be a finite number, and the name must be one
 * the query declares. Against BigQuery itself parameters stay parameters.
 */
export function inlineParams(sql: string, params: Params, types: Record<string, ParamType>): string {
  return sql.replace(/@([A-Za-z_][A-Za-z0-9_]*)/g, (_match, name: string) => {
    const type = types[name];
    if (type === undefined) throw new Error(`the SQL names @${name}, which the query does not declare`);
    const value = params[name];
    if (!Array.isArray(type)) return literal(value, type, name);
    const items = Array.isArray(value) ? value : [];
    return `ARRAY<${type[0]}>[${items.map((item) => literal(item, type[0], name)).join(", ")}]`;
  });
}

export class BigQueryProvider implements DataProvider {
  readonly mode = "bigquery" as const;
  readonly project: string;
  readonly location: string;
  private readonly datasets: Datasets;
  private readonly cache: LRUCache<string, Cached>;
  private clientPromise: Promise<BigQueryClient> | null = null;

  constructor(
    private readonly config: ServerConfig,
    private readonly clientFactory: () => Promise<BigQueryClient> = async () => {
      const { BigQuery } = await import("@google-cloud/bigquery");
      const client: BigQueryClient = new BigQuery(await bigQueryOptions(config));
      return client;
    },
  ) {
    this.project = config.GCP_PROJECT!;
    this.location = config.BQ_LOCATION;
    this.datasets = {
      quality: `${this.project}.${config.QUALITY_DATASET}`,
      rag: `${this.project}.${config.RAG_DATASET}`,
    };
    this.cache = new LRUCache<string, Cached>({ max: config.CACHE_MAX_ENTRIES, ttl: config.CACHE_TTL_SECONDS * 1000 });
  }

  ready(): Promise<void> {
    return Promise.resolve();
  }

  relationshipModels(): Promise<RelationshipModel[]> {
    return Promise.resolve([]);
  }

  private client(): Promise<BigQueryClient> {
    this.clientPromise ??= this.clientFactory();
    return this.clientPromise;
  }

  /** Runs one named query: dry run → cap check → job with maximumBytesBilled → normalize → validate. */
  async run<T>(
    name: QueryName,
    params: Params,
    schema: z.ZodType<T[]>,
    ctx: QueryContext,
    options: { sort?: SortKey; order?: "asc" | "desc" } = {},
  ): Promise<T[]> {
    const query: NamedQuery = QUERIES[name];
    const sql = query.sql(this.datasets, options);
    assertReadOnly(sql);
    for (const key of Object.keys(params))
      if (!(key in query.types)) throw new Error(`query "${name}" has no parameter "${key}"`);
    const bound: Params = {};
    for (const key of Object.keys(query.types))
      bound[key] = params[key] ?? (Array.isArray(query.types[key]) ? [] : null);
    // The full SQL text, not its length: two sorts can differ only in an ORDER BY column.
    const cacheKey = `${name}\n${sql}\n${JSON.stringify(bound)}`;
    ctx.queries += 1;
    let hit = this.cache.get(cacheKey);
    if (hit) ctx.cacheHits += 1;
    else {
      const client = await this.client();
      const base = {
        ...(this.config.BQ_EMULATOR_HOST
          ? { query: inlineParams(sql, bound, query.types) }
          : { query: sql, params: bound, types: query.types }),
        location: this.location,
        useLegacySql: false,
        maximumBytesBilled: String(this.config.MAX_BYTES_BILLED),
        labels: { app: "synthetic-platform", query: name.replace(/[^a-z0-9_-]/gi, "_").toLowerCase() },
      };
      const [dryJob] = (await client.createQueryJob({ ...base, dryRun: true })) as [BigQueryJob];
      const estimate = Number(dryJob.metadata?.statistics?.totalBytesProcessed ?? 0);
      if (estimate > this.config.MAX_BYTES_BILLED)
        throw new BytesCapError(name, estimate, this.config.MAX_BYTES_BILLED);
      const [job] = (await client.createQueryJob({ ...base, jobTimeoutMs: 60_000 })) as [BigQueryJob];
      const [raw] = (await job.getQueryResults({ wrapIntegers: false, parseJSON: true })) as [
        Record<string, unknown>[],
      ];
      hit = { rows: normalizeRows(raw ?? [], query.fields), bytes: estimate };
      this.cache.set(cacheKey, hit);
      ctx.bytesEstimate += estimate;
    }
    const parsed = schema.safeParse(hit.rows);
    if (parsed.success) return parsed.data;
    const tolerated = tolerateVocabulary(name, schema, hit.rows, parsed.error.issues as ZodIssueLike[]);
    if (tolerated) {
      ctx.warnings.push(...tolerated.warnings);
      return tolerated.data;
    }
    throw new ContractError(
      name,
      parsed.error.issues.slice(0, 10).map((i) => `${i.path.join(".")}: ${i.message}`),
    );
  }

  async listEvaluations(q: EvaluationFilterParsed, ctx = newContext()): Promise<Page<EvaluationSummary>> {
    const { sort, order, offset, limit, ...filters } = q;
    const rows = await this.run("evaluations.list", { ...filters, limit, offset }, summaryPage, ctx, { sort, order });
    let total = rows[0]?.total_rows ?? 0;
    // Past the end the page has no row to carry COUNT(*) OVER (): count separately.
    if (!rows.length && offset > 0) total = await this.countEvaluations(filters, ctx);
    return {
      items: rows.map(({ total_rows: _t, ...row }) => row),
      total,
      offset,
      limit,
    };
  }

  private async countEvaluations(
    filters: Omit<Filters, "sort" | "order" | "offset" | "limit">,
    ctx: QueryContext,
  ): Promise<number> {
    const [row] = await this.run(
      "evaluations.count",
      { ...filters },
      z.array(z.object({ total_rows: z.int().nonnegative() })),
      ctx,
    );
    return row?.total_rows ?? 0;
  }

  async getEvaluation(
    id: string,
    options: { profiles?: "all" | "none" } = {},
    ctx = newContext(),
  ): Promise<EvaluationDetail | null> {
    const events = await this.run("evaluations.events", { id }, z.array(evaluationDataHistoryRowSchema), ctx);
    if (!events.length) return null;
    const evaluation = events.at(-1)!;
    const scope = { id, evaluated_at: evaluation.evaluated_at };
    const [metrics, profiles, flags] = await Promise.all([
      this.run("metrics.byEvaluation", scope, z.array(evaluationMetricsRowSchema), ctx),
      options.profiles === "none"
        ? Promise.resolve([] as ProfileRow[])
        : this.run("profiles.byEvaluation", scope, z.array(evaluationProfilesRowSchema), ctx),
      this.run("flags.byEvaluation", scope, z.array(evaluationRowFlagsRowSchema), ctx),
    ]);
    return { evaluation, events, metrics, profiles, flags };
  }

  async profiles(id: string, q: ProfileFilter, ctx = newContext()): Promise<ProfileRow[] | null> {
    const events = await this.run("evaluations.events", { id }, z.array(evaluationDataHistoryRowSchema), ctx);
    if (!events.length) return null;
    return this.run(
      "profiles.byEvaluation",
      { id, evaluated_at: events.at(-1)!.evaluated_at, table: q.table, column: q.column, kinds: q.kind, sides: q.side },
      z.array(evaluationProfilesRowSchema),
      ctx,
    );
  }

  /** The `validation_runs` rows the evaluation's launch can be joined to (newest first); none without a key. */
  private candidateRuns(evaluation: EvaluationRecord, ctx: QueryContext): Promise<ValidationRunsRow[]> {
    const filter = adjustmentRunsFilter(evaluation);
    return hasAdjustmentKeys(filter)
      ? this.run(
          "runs.forEvaluation",
          { ...filter, limit: ADJUSTMENT_RUNS_LIMIT },
          z.array(validationRunsRowSchema),
          ctx,
        )
      : Promise.resolve([]);
  }

  /**
   * ADR 0038: the registry row, then (in parallel) the `validation_runs` rows its tables can be
   * joined to and any evaluation that ran as its "generation" job. Read-only, like every query here.
   */
  async evaluationAdjustments(id: string, ctx = newContext()): Promise<EvaluationAdjustments | null> {
    const events = await this.run("evaluations.events", { id }, z.array(evaluationDataHistoryRowSchema), ctx);
    if (!events.length) return null;
    const evaluation = events.at(-1)!;
    const [runs, sameJob] = await Promise.all([
      this.candidateRuns(evaluation, ctx),
      evaluation.generation_job_id
        ? this.run(
            "evaluations.byJobId",
            { job_id: evaluation.generation_job_id, id },
            z.array(z.object({ evaluation_id: z.string() })),
            ctx,
          )
        : Promise.resolve([]),
    ]);
    return buildAdjustments(evaluation, runs, sameJob[0]?.evaluation_id ?? null);
  }

  /** ADR 0044: the registry row, then the same `validation_runs` rows; the record keeps this launch's. */
  async evaluationRecord(id: string, ctx = newContext()): Promise<GenerationRecord | null> {
    const events = await this.run("evaluations.events", { id }, z.array(evaluationDataHistoryRowSchema), ctx);
    if (!events.length) return null;
    const evaluation = events.at(-1)!;
    return buildGenerationRecord(evaluation, await this.candidateRuns(evaluation, ctx));
  }

  /** The newest `limit` points (the query orders newest first), returned oldest first. */
  async metricTrend(q: TrendQueryParsed, ctx = newContext()): Promise<TrendPoint[]> {
    const newestFirst = await this.run("trend", { ...q }, z.array(trendPointSchema), ctx);
    return newestFirst.reverse();
  }

  async compare(ids: string[], ctx = newContext()): Promise<Comparison> {
    const evaluations: EvaluationRecord[] = await this.run(
      "evaluations.latestByIds",
      { ids },
      z.array(evaluationDataHistoryRowSchema),
      ctx,
    );
    const metrics: MetricRow[] = evaluations.length
      ? await this.run(
          "metrics.byEvaluations",
          {
            ids: evaluations.map((e) => e.evaluation_id),
            evaluated_at: [...new Set(evaluations.map((e) => e.evaluated_at))],
          },
          z.array(evaluationMetricsRowSchema),
          ctx,
        )
      : [];
    return buildComparison(ids, evaluations, metrics);
  }

  async sweeps(ctx = newContext()): Promise<Sweep[]> {
    const rows = await this.run("evaluations.sweepCandidates", {}, z.array(sweepCandidateSchema), ctx);
    return buildSweeps(rows);
  }

  async runs(q: RunFilterParsed, ctx = newContext()): Promise<ValidationRun[]> {
    const rows: ValidationRunsRow[] = await this.run("runs.list", { ...q }, z.array(validationRunsRowSchema), ctx);
    return rows.map((r) => ({ ...r, dlq_by_rule_map: parseCounts(r.dlq_by_rule) }));
  }

  async dlqSummary(runIds: string[], ctx = newContext()): Promise<DlqSummary[]> {
    const rows = await this.run("dlq.summary", { run_ids: runIds }, dlqRows, ctx);
    return sortDlq(
      rows.map(({ raw_record, error_detail, ...r }) => ({
        ...r,
        sample: { raw_record: parseJsonText(raw_record) as never, error_detail: parseJsonText(error_detail) as never },
        ...blockerFlags(r.rule_id),
      })),
    );
  }

  async sourceStats(q: SourceStatsFilter, ctx = newContext()): Promise<SourceStats | null> {
    const tables = await this.run("sourceStats.tables", {}, z.array(z.object({ table_fqn: z.string() }).loose()), ctx);
    const fqn = resolveTable(
      tables.map((t) => t.table_fqn),
      q.table,
    );
    if (!fqn) return null;
    const rows: SourceTableStatsRow[] = await this.run(
      "sourceStats.byTable",
      { table_fqn: fqn },
      z.array(sourceTableStatsRowSchema),
      ctx,
    );
    return assembleSourceStats(fqn, rows, q);
  }

  async ragChunks(q: RagChunksFilter, ctx = newContext()): Promise<RagChunks> {
    const [embedder, version] = q.embedder.split("/");
    const rows = await this.run(
      "rag.chunks",
      { digest: q.digest, kind: q.kind, embedder, version, source_fqn: q.source_fqn, column: q.column, limit: q.limit },
      z.array(ragChunksRowSchema.omit({ source_pk: true })),
      ctx,
    );
    const dim = rows[0]?.embedding.length ?? 0;
    const vectors = new Float32Array(rows.length * dim);
    const meta: ChunkMeta[] = rows.map((r, i) => {
      if (r.embedding.length !== dim)
        throw new ContractError("rag.chunks", [`chunk ${r.chunk_id}: ${r.embedding.length} dims, expected ${dim}`]);
      vectors.set(r.embedding, i * dim);
      const column =
        r.metadata && typeof r.metadata === "object" && !Array.isArray(r.metadata)
          ? (r.metadata as Record<string, unknown>).column
          : null;
      return chunkMetaSchema.parse({
        chunk_id: r.chunk_id,
        source_fqn: r.source_fqn,
        chunk_kind: r.chunk_kind,
        chunk_index: r.chunk_index,
        chunk_text: r.chunk_text,
        column: typeof column === "string" ? column : null,
        row_digest: r.row_digest,
        embedder_id: r.embedder_id,
        embedder_version: r.embedder_version,
      });
    });
    return { meta, dim: dim || 384, vectors };
  }

  async freetextPools(
    q: { digest: string; modelUri?: string | undefined; column?: string | undefined },
    ctx = newContext(),
  ): Promise<FreetextPool[]> {
    const rows = await this.run(
      "rag.pools",
      { digest: q.digest, model_uri: q.modelUri, column: q.column },
      z.array(freetextPoolsRowSchema),
      ctx,
    );
    return rows.map((r) => ({ ...r, distinct: r.values.length }));
  }

  /**
   * A named query of one of the two telemetry tables (ADR 0056). Both are optional in a deployment:
   * a project that has not created one answers as an empty table, and the response carries a
   * warning that names it. Any other failure is the query's own.
   */
  private async runOptional<T>(
    name: QueryName,
    table: TelemetryTable,
    params: Params,
    schema: z.ZodType<T[]>,
    ctx: QueryContext,
  ): Promise<T[]> {
    try {
      return await this.run(name, params, schema, ctx);
    } catch (error) {
      if (!isMissingTable(error, table)) throw error;
      const warning = missingTableWarning(this.datasets.quality, table);
      if (!ctx.warnings.includes(warning)) ctx.warnings.push(warning);
      return [];
    }
  }

  fineTuningEngines(ctx = newContext()): Promise<FineTuningEngine[]> {
    return this.runOptional("fits.engines", "adapter_fits", {}, z.array(fineTuningEngineSchema), ctx);
  }

  async adapterFits(q: FitsFilterParsed, ctx = newContext()): Promise<AdapterFitSummary[]> {
    const rows = await this.runOptional(
      "fits.list",
      "adapter_fits",
      { ...q },
      z.array(adapterFitSummaryRowSchema),
      ctx,
    );
    return rows.map(parseFitSummary);
  }

  async adapters(keys: string[], ctx = newContext()): Promise<AdapterDetail[]> {
    const fits = await this.runOptional(
      "fits.forKeys",
      "adapter_fits",
      { keys, limit: FITS_FOR_KEYS_LIMIT },
      z.array(adapterFitsRowSchema),
      ctx,
    );
    if (!fits.length) return [];
    const serving = await this.runOptional(
      "serving.forAdapters",
      "serving_telemetry",
      { keys, limit: SERVING_ROWS_LIMIT },
      z.array(servingSlimRowSchema),
      ctx,
    );
    const runs = await this.runsOf([...new Set(fits.map((fit) => fit.run_id))], ctx);
    return buildAdapterDetails(keys, fits, serving, runs);
  }

  async fineTuningJob(id: string, ctx = newContext()): Promise<FineTuningJob | null> {
    const fits = await this.runOptional(
      "fits.forJob",
      "adapter_fits",
      { id, limit: FITS_FOR_KEYS_LIMIT },
      z.array(adapterFitSummaryRowSchema),
      ctx,
    );
    const serving = await this.runOptional(
      "serving.forJob",
      "serving_telemetry",
      { id, limit: SERVING_ROWS_LIMIT },
      z.array(servingTelemetryRowSchema),
      ctx,
    );
    if (!fits.length && !serving.length) return null;
    const runs = await this.runsOf(jobRunIds(fits, serving), ctx);
    return buildJob(id, fits, serving, runs, SERVING_ROWS_LIMIT);
  }

  /** The `validation_runs` rows of some runs (`runs.list` by id): what a table landed, and its launch's snapshot. */
  private runsOf(runIds: string[], ctx: QueryContext): Promise<ValidationRunsRow[]> {
    if (!runIds.length) return Promise.resolve([]);
    return this.run(
      "runs.list",
      { run_ids: runIds.slice(0, RUNS_OF_LIMIT), limit: RUNS_OF_LIMIT },
      z.array(validationRunsRowSchema),
      ctx,
    );
  }

  async facets(ctx = newContext()): Promise<Facets> {
    const [latest, runs, metricIds, sourceTables, rag, pools] = await Promise.all([
      this.run("evaluations.slim", {}, z.array(evaluationSummarySchema), ctx),
      this.run("runs.count", {}, z.array(z.object({ runs: z.int() })), ctx),
      this.run("metrics.ids", {}, z.array(z.object({ metric_id: z.string(), rows: z.int().nullable() })), ctx),
      this.run(
        "sourceStats.tables",
        {},
        z.array(
          z.object({
            table_fqn: z.string(),
            tiers: z.array(z.string()),
            latest_computed_at: z.iso.datetime({ offset: true }),
            columns: z.int(),
          }),
        ),
        ctx,
      ),
      this.run(
        "rag.sets",
        {},
        z.array(
          z.object({
            source_fqn: z.string(),
            reference_digest: z.string(),
            embedder_id: z.string(),
            embedder_version: z.string(),
            row_docs: z.int(),
            value_chunks: z.int(),
            columns: z.array(z.string()),
            created_at: z.iso.datetime({ offset: true }).nullable(),
          }),
        ),
        ctx,
      ),
      this.run(
        "rag.poolSets",
        {},
        z.array(
          z.object({
            reference_digest: z.string(),
            table_fqn: z.string().nullable(),
            model_uri: z.string(),
            columns: z.array(z.string()),
          }),
        ),
        ctx,
      ),
    ]);
    return buildFacets({
      latest: latest.map((r) => toSummary({ ...r, generation_params: null, evaluation_params: null })),
      runs: runs[0]?.runs ?? 0,
      metrics: metricIds.reduce((acc, m) => acc + (m.rows ?? 0), 0),
      metricIds: metricIds.map((m) => m.metric_id),
      sourceTables: sourceTables
        .map((t) => ({ ...t, tiers: [...t.tiers].sort() }))
        .sort((a, b) => a.table_fqn.localeCompare(b.table_fqn)),
      rag: rag.map((s): RagSet => ({ ...s, dim: null })),
      pools,
    });
  }
}
