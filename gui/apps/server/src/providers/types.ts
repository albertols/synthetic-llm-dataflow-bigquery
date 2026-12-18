/**
 * The one data interface behind every route. `MockProvider` and
 * `BigQueryProvider` implement it identically; routes never know which one
 * runs. Inputs are the parsed (zod) query shapes from the contracts package.
 */
import type {
  AdapterDetail,
  AdapterFitSummary,
  ChunkMeta,
  Comparison,
  DlqSummary,
  EvaluationAdjustments,
  EvaluationDetail,
  EvaluationFilterParsed,
  EvaluationSummary,
  Facets,
  FineTuningEngine,
  FineTuningJob,
  FitsFilterParsed,
  FreetextPool,
  GenerationRecord,
  Page,
  ProfileRow,
  RelationshipModel,
  RunFilterParsed,
  SourceStats,
  Sweep,
  TrendPoint,
  TrendQueryParsed,
  ValidationRun,
} from "@synthetic-platform/contracts";

/**
 * Per-request accounting: the BigQuery bytes the route's queries would scan (dry run),
 * cache use, and contract warnings (vocabulary values newer than the contract, which
 * pass through as strings; routes send them as `x-contract-warnings`).
 */
export interface QueryContext {
  bytesEstimate: number;
  queries: number;
  cacheHits: number;
  warnings: string[];
}

export const newContext = (): QueryContext => ({ bytesEstimate: 0, queries: 0, cacheHits: 0, warnings: [] });

export interface SourceStatsFilter {
  table: string;
  tier?: "sample" | "exact" | undefined;
  digest?: string | undefined;
  /** Snapshot keys; win over tier / digest. */
  snapshot?: string[] | undefined;
}

export interface ProfileFilter {
  table?: string | undefined;
  column?: string | undefined;
  kind?: string[] | undefined;
  side?: string[] | undefined;
}

export interface RagChunksFilter {
  digest: string;
  kind: "row_doc" | "free_text_col";
  /** embedder_id, or "<id>/<version>". */
  embedder: string;
  limit: number;
  source_fqn?: string | undefined;
  column?: string | undefined;
}

export interface RagChunks {
  meta: ChunkMeta[];
  dim: number;
  /** meta.length × dim, row-major Float32. */
  vectors: Float32Array;
}

export interface DataProvider {
  readonly mode: "mock" | "bigquery";
  /** GCP project (bigquery mode) or null. */
  readonly project: string | null;
  readonly location: string | null;
  /** Resolves when the provider can answer quickly (the mock builds its dataset). */
  ready(): Promise<void>;
  listEvaluations(q: EvaluationFilterParsed, ctx?: QueryContext): Promise<Page<EvaluationSummary>>;
  /** Registry (latest + every event) + metrics + profiles + flags; null when the id does not exist. */
  getEvaluation(
    id: string,
    options?: { profiles?: "all" | "none" },
    ctx?: QueryContext,
  ): Promise<EvaluationDetail | null>;
  profiles(id: string, q: ProfileFilter, ctx?: QueryContext): Promise<ProfileRow[] | null>;
  /**
   * ADR 0038: each generated table of the evaluation joined to its `validation_runs` row, with the
   * generator's verdict on the declared key; null when the id does not exist.
   */
  evaluationAdjustments(id: string, ctx?: QueryContext): Promise<EvaluationAdjustments | null>;
  /**
   * ADR 0044: the generation record of the evaluation's launch, read from `validation_runs` through
   * `runs.forEvaluation` (the adjustments join's query); null when the id does not exist.
   */
  evaluationRecord(id: string, ctx?: QueryContext): Promise<GenerationRecord | null>;
  metricTrend(q: TrendQueryParsed, ctx?: QueryContext): Promise<TrendPoint[]>;
  compare(ids: string[], ctx?: QueryContext): Promise<Comparison>;
  /** Seed sweeps: registry rows that differ only in their seed, grouped (shared.ts `buildSweeps`). */
  sweeps(ctx?: QueryContext): Promise<Sweep[]>;
  runs(q: RunFilterParsed, ctx?: QueryContext): Promise<ValidationRun[]>;
  dlqSummary(runIds: string[], ctx?: QueryContext): Promise<DlqSummary[]>;
  /** null when no stats exist for the table. */
  sourceStats(q: SourceStatsFilter, ctx?: QueryContext): Promise<SourceStats | null>;
  ragChunks(q: RagChunksFilter, ctx?: QueryContext): Promise<RagChunks>;
  freetextPools(
    q: { digest: string; modelUri?: string | undefined; column?: string | undefined },
    ctx?: QueryContext,
  ): Promise<FreetextPool[]>;
  facets(ctx?: QueryContext): Promise<Facets>;
  /** Relationship models beyond the committed examples: the mock's own; none live (never read from GCS). */
  relationshipModels(): Promise<RelationshipModel[]>;
  /**
   * ADR 0056: the engines `adapter_fits` knows. Like the three below, it reads the optional telemetry
   * tables: a project that has not created one answers as an empty table, with a warning that names it.
   */
  fineTuningEngines(ctx?: QueryContext): Promise<FineTuningEngine[]>;
  /** `adapter_fits` rows without their curves, newest first. */
  adapterFits(q: FitsFilterParsed, ctx?: QueryContext): Promise<AdapterFitSummary[]>;
  /** Each of `keys` that has a row, in full: its lineage, what it wrote, the runs it was part of. */
  adapters(keys: string[], ctx?: QueryContext): Promise<AdapterDetail[]>;
  /** One job's fits, serving rows added up, and runs; null when neither telemetry table holds a row of it. */
  fineTuningJob(id: string, ctx?: QueryContext): Promise<FineTuningJob | null>;
}

/** A named query failed its row contract: the live table no longer matches the generated zod. */
export class ContractError extends Error {
  constructor(
    readonly query: string,
    readonly details: string[],
  ) {
    super(`BigQuery rows from "${query}" do not match the generated contract`);
    this.name = "ContractError";
  }
}

/** A dry run estimated more bytes than MAX_BYTES_BILLED allows. */
export class BytesCapError extends Error {
  constructor(
    readonly query: string,
    readonly estimate: number,
    readonly cap: number,
  ) {
    super(`query "${query}" would process ${estimate} bytes, above MAX_BYTES_BILLED (${cap})`);
    this.name = "BytesCapError";
  }
}
