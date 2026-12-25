/**
 * The typed client for the BFF (`/api/*`, apps/server) and its TanStack Query hooks.
 *
 * Types come from `@contracts/api` as `import type` only: the server validates
 * every response against the generated zod, so the browser ships no zod here
 * (this module sits in the shell chunk through `useDataSource`).
 *
 * Every hook's `data` is an `ApiResult<T>`: the payload plus the BigQuery
 * bytes the route's queries would scan (`bytesEstimate`, from the dry run;
 * null in mock mode) — show it next to the data it cost — and `warnings`:
 * vocabulary values newer than the contract that live rows carried through
 * as plain strings (render unknown values as text; see `@contracts/api`).
 * Lists in query params are sent comma-separated; `undefined`, `null` and
 * `""` are dropped. Timestamps are ISO strings with six fraction digits.
 *
 *   const { data, isPending, error } = useEvaluations({ engine: ["b1_rag"], limit: 50 });
 *   data?.data.items; data?.bytesEstimate;
 */
import { keepPreviousData, queryOptions, useQueries, useQuery } from "@tanstack/react-query";

import type {
  ChunkMeta,
  Comparison,
  DlqSummary,
  EvaluationAdjustments,
  EvaluationDetail,
  EvaluationFilter,
  EvaluationSummary,
  Facets,
  FineTuningEngines,
  FitsFilter,
  FreetextPool,
  FreetextPoolsQuery,
  Health,
  Page,
  ProfileQuery,
  ProfileRow,
  RagChunksQuery,
  RelationshipsResponse,
  RunFilter,
  SourceStats,
  SourceStatsQuery,
  SweepsResponse,
  TrendPoint,
  TrendQuery,
  ValidationRun,
} from "@contracts/api";
import type { AdapterDetail, AdapterFitSummary, FineTuningJob } from "@contracts/finetuning";
import type { CatalogueMetric } from "@contracts/generated/catalogue";
import type { KnobsFile } from "@contracts/knobs";
import type { GenerationRecord } from "@contracts/record";
import { decodeVectorEnvelope, type VectorEnvelope } from "@contracts/vectors";

export interface ApiResult<T> {
  data: T;
  /** Bytes the route's BigQuery queries would scan (dry run); null in mock mode. */
  bytesEstimate: number | null;
  dataSource: "mock" | "bigquery" | null;
  /** `x-contract-warnings`: the findings (a JSON array on the wire; empty when the rows matched the contract). */
  warnings: string[];
}

/** A non-2xx answer; `details` carries validation issues or a contract mismatch. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly details: string[] = [],
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[];

/** `{ engine: ["a", "b"], limit: 10, q: undefined }` → `engine=a%2Cb&limit=10`. */
export function toQuery(params: object = {}): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params as Record<string, QueryValue>)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) {
      if (value.length) search.set(key, value.join(","));
    } else search.set(key, String(value));
  }
  return search.toString();
}

const BASE = "/api";

async function send(path: string, params?: object, signal?: AbortSignal): Promise<Response> {
  const query = toQuery(params);
  const response = await fetch(`${BASE}${path}${query ? `?${query}` : ""}`, { signal, headers: { accept: "*/*" } });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let details: string[] = [];
    try {
      const body = (await response.json()) as { message?: string; details?: string[] };
      message = body.message ?? message;
      details = body.details ?? [];
    } catch {
      /* a non-JSON error body keeps the status text */
    }
    throw new ApiError(response.status, message, details);
  }
  return response;
}

/** `x-contract-warnings` → findings. A header that is not a JSON string array is shown as one finding. */
export function parseContractWarnings(header: string | null): string[] {
  if (!header) return [];
  try {
    const parsed: unknown = JSON.parse(header);
    if (Array.isArray(parsed) && parsed.every((item) => typeof item === "string")) return parsed;
  } catch {
    /* not JSON: fall through */
  }
  return [header];
}

function meta(response: Response): Omit<ApiResult<unknown>, "data"> {
  const bytes = response.headers.get("x-bq-bytes-estimate");
  const source = response.headers.get("x-data-source");
  const warnings = response.headers.get("x-contract-warnings");
  return {
    bytesEstimate: bytes === null ? null : Number(bytes),
    dataSource: source === "mock" || source === "bigquery" ? source : null,
    warnings: parseContractWarnings(warnings),
  };
}

async function getJson<T>(path: string, params?: object, signal?: AbortSignal): Promise<ApiResult<T>> {
  const response = await send(path, params, signal);
  return { data: (await response.json()) as T, ...meta(response) };
}

export type RagChunks = VectorEnvelope<ChunkMeta>;

/** Plain functions (usable outside React); every hook below wraps one. */
export const api = {
  health: (signal?: AbortSignal) => getJson<Health>("/health", undefined, signal),
  facets: (signal?: AbortSignal) => getJson<Facets>("/facets", undefined, signal),
  evaluations: (filter: EvaluationFilter = {}, signal?: AbortSignal) =>
    getJson<Page<EvaluationSummary>>("/evaluations", filter, signal),
  /** Profiles are not embedded unless `profiles: "all"`; load them per drawer with `profiles()`. */
  evaluation: (id: string, options: { profiles?: "all" | "none" } = {}, signal?: AbortSignal) =>
    getJson<EvaluationDetail>(`/evaluations/${encodeURIComponent(id)}`, options, signal),
  profiles: (id: string, query: ProfileQuery = {}, signal?: AbortSignal) =>
    getJson<ProfileRow[]>(`/evaluations/${encodeURIComponent(id)}/profiles`, query, signal),
  /** ADR 0038: each generated table joined to its `validation_runs` row, with the generator's verdict on its key. */
  adjustments: (id: string, signal?: AbortSignal) =>
    getJson<EvaluationAdjustments>(`/evaluations/${encodeURIComponent(id)}/adjustments`, undefined, signal),
  /** ADR 0044: the generation record of the evaluation's launch, read from `validation_runs`. */
  record: (id: string, signal?: AbortSignal) =>
    getJson<GenerationRecord>(`/evaluations/${encodeURIComponent(id)}/record`, undefined, signal),
  compare: (ids: readonly string[], signal?: AbortSignal) => getJson<Comparison>("/compare", { ids }, signal),
  /** Runs that differ only in their seed, grouped by the BFF (read from the registry alone). */
  sweeps: (signal?: AbortSignal) => getJson<SweepsResponse>("/sweeps", undefined, signal),
  trend: (query: TrendQuery, signal?: AbortSignal) => getJson<TrendPoint[]>("/trend", query, signal),
  runs: (filter: RunFilter = {}, signal?: AbortSignal) => getJson<ValidationRun[]>("/runs", filter, signal),
  dlq: (runIds: readonly string[], signal?: AbortSignal) => getJson<DlqSummary[]>("/dlq", { run_ids: runIds }, signal),
  sourceStats: (query: SourceStatsQuery, signal?: AbortSignal) => getJson<SourceStats>("/source-stats", query, signal),
  /** Binary: chunk metadata + Float32 vectors (≤ 3,000 chunks = RAG_CHUNKS_MAX: 4.6 MB of vectors at 384-d). */
  ragChunks: async (query: RagChunksQuery, signal?: AbortSignal): Promise<ApiResult<RagChunks>> => {
    const response = await send("/rag/chunks", query, signal);
    return { data: decodeVectorEnvelope<ChunkMeta>(await response.arrayBuffer()), ...meta(response) };
  },
  pools: (query: FreetextPoolsQuery, signal?: AbortSignal) => getJson<FreetextPool[]>("/rag/pools", query, signal),
  /** Committed sample models + (mock mode) the mock's model; resolve a registry row's `relationship_model` here. */
  relationships: (signal?: AbortSignal) => getJson<RelationshipsResponse>("/relationships", undefined, signal),
  knobs: (signal?: AbortSignal) => getJson<KnobsFile>("/knobs", undefined, signal),
  catalogue: (signal?: AbortSignal) => getJson<CatalogueResponse>("/catalogue", undefined, signal),
  /** ADR 0056: the engines that have fitted an adapter (`adapter_fits`). */
  fineTuningEngines: (signal?: AbortSignal) => getJson<FineTuningEngines>("/fine-tuning/engines", undefined, signal),
  /** `adapter_fits` rows without their curves, newest first. */
  adapterFits: (filter: FitsFilter = {}, signal?: AbortSignal) =>
    getJson<AdapterFitSummary[]>("/fine-tuning/fits", filter, signal),
  /** One to twelve adapters in full: lineage, curve, what each wrote. Keys with no row are left out. */
  adapters: (keys: readonly string[], signal?: AbortSignal) =>
    getJson<AdapterDetail[]>("/fine-tuning/adapters", { keys }, signal),
  /** One job (a Dataflow job id, or a launch's base run id): its fits and its serving rows added up. 404 when unknown. */
  fineTuningJob: (id: string, signal?: AbortSignal) =>
    getJson<FineTuningJob>(`/fine-tuning/jobs/${encodeURIComponent(id)}`, undefined, signal),
};

export interface CatalogueResponse {
  version: string;
  levels: string[];
  families: string[];
  metrics: CatalogueMetric[];
}

/** Query keys, for invalidation and `queryClient.prefetchQuery`. */
export const queryKeys = {
  health: ["api", "health"] as const,
  facets: ["api", "facets"] as const,
  evaluations: (filter: EvaluationFilter) => ["api", "evaluations", filter] as const,
  evaluation: (id: string, profiles: "all" | "none") => ["api", "evaluation", id, profiles] as const,
  profiles: (id: string, query: ProfileQuery) => ["api", "profiles", id, query] as const,
  adjustments: (id: string) => ["api", "adjustments", id] as const,
  record: (id: string) => ["api", "record", id] as const,
  compare: (ids: readonly string[]) => ["api", "compare", [...ids]] as const,
  sweeps: ["api", "sweeps"] as const,
  trend: (query: TrendQuery) => ["api", "trend", query] as const,
  runs: (filter: RunFilter) => ["api", "runs", filter] as const,
  dlq: (runIds: readonly string[]) => ["api", "dlq", [...runIds]] as const,
  sourceStats: (query: SourceStatsQuery) => ["api", "source-stats", query] as const,
  ragChunks: (query: RagChunksQuery) => ["api", "rag-chunks", query] as const,
  pools: (query: FreetextPoolsQuery) => ["api", "pools", query] as const,
  relationships: ["api", "relationships"] as const,
  knobs: ["api", "knobs"] as const,
  catalogue: ["api", "catalogue"] as const,
  fineTuningEngines: ["api", "fine-tuning", "engines"] as const,
  adapterFits: (filter: FitsFilter) => ["api", "fine-tuning", "fits", filter] as const,
  adapters: (keys: readonly string[]) => ["api", "fine-tuning", "adapters", [...keys]] as const,
  fineTuningJob: (id: string) => ["api", "fine-tuning", "job", id] as const,
};

/** Health is cheap and never touches BigQuery; the badge polls it rarely. */
export const healthQuery = queryOptions({
  queryKey: queryKeys.health,
  queryFn: ({ signal }) => api.health(signal),
  staleTime: 5 * 60_000,
  retry: 2,
});

export function useHealth() {
  return useQuery(healthQuery);
}

export function useFacets() {
  return useQuery({ queryKey: queryKeys.facets, queryFn: ({ signal }) => api.facets(signal), staleTime: 5 * 60_000 });
}

/** Keeps the previous page on screen while a new filter loads (UX: refetch at reduced opacity). */
export function useEvaluations(filter: EvaluationFilter = {}) {
  return useQuery({
    queryKey: queryKeys.evaluations(filter),
    queryFn: ({ signal }) => api.evaluations(filter, signal),
    placeholderData: keepPreviousData,
  });
}

/** Registry events, metrics and flags; profiles only with `{ profiles: "all" }` (default "none": use `useProfiles`). */
export function useEvaluation(id: string | undefined, options: { profiles?: "all" | "none" } = {}) {
  const profiles = options.profiles ?? "none";
  return useQuery({
    queryKey: queryKeys.evaluation(id ?? "", profiles),
    queryFn: ({ signal }) => api.evaluation(id!, { profiles }, signal),
    enabled: !!id,
  });
}

export function useProfiles(id: string | undefined, query: ProfileQuery = {}, enabled = true) {
  return useQuery({
    queryKey: queryKeys.profiles(id ?? "", query),
    queryFn: ({ signal }) => api.profiles(id!, query, signal),
    enabled: !!id && enabled,
  });
}

/**
 * The launch's model adjustments (ADR 0038), read from `validation_runs`. Its own request: when it
 * fails, the evaluation still renders and the adjusted reading is simply absent (the caller says
 * so). Not retried: a 4xx / 5xx here is an answer, and the page waits for it before its first paint.
 */
export function useEvaluationAdjustments(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.adjustments(id ?? ""),
    queryFn: ({ signal }) => api.adjustments(id!, signal),
    enabled: !!id,
    retry: false,
  });
}

/** The generation record (ADR 0044). Its own request, not retried: a failure leaves the panel saying so. */
export function useEvaluationRecord(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.record(id ?? ""),
    queryFn: ({ signal }) => api.record(id!, signal),
    enabled: !!id,
    retry: false,
  });
}

/** One record per compared evaluation, in the order given. */
export function useEvaluationRecords(ids: readonly string[]) {
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: queryKeys.record(id),
      queryFn: ({ signal }: { signal: AbortSignal }) => api.record(id, signal),
      retry: false,
    })),
  });
}

export function useCompare(ids: readonly string[]) {
  return useQuery({
    queryKey: queryKeys.compare(ids),
    queryFn: ({ signal }) => api.compare(ids, signal),
    enabled: ids.length > 0,
    placeholderData: keepPreviousData,
  });
}

/** Seed sweeps (`/api/sweeps`): every group of runs that differ only in their seed. */
export function useSweeps() {
  return useQuery({ queryKey: queryKeys.sweeps, queryFn: ({ signal }) => api.sweeps(signal), staleTime: 60_000 });
}

export function useTrend(query: TrendQuery | undefined) {
  return useQuery({
    queryKey: queryKeys.trend(query ?? { metric_id: "" }),
    queryFn: ({ signal }) => api.trend(query!, signal),
    enabled: !!query?.metric_id,
    placeholderData: keepPreviousData,
  });
}

export function useRuns(filter: RunFilter = {}) {
  return useQuery({ queryKey: queryKeys.runs(filter), queryFn: ({ signal }) => api.runs(filter, signal) });
}

export function useDlq(runIds: readonly string[]) {
  return useQuery({
    queryKey: queryKeys.dlq(runIds),
    queryFn: ({ signal }) => api.dlq(runIds, signal),
    enabled: runIds.length > 0,
  });
}

export function useSourceStats(query: SourceStatsQuery | undefined) {
  return useQuery({
    queryKey: queryKeys.sourceStats(query ?? { table: "" }),
    queryFn: ({ signal }) => api.sourceStats(query!, signal),
    enabled: !!query?.table,
  });
}

export function useRagChunks(query: RagChunksQuery | undefined) {
  return useQuery({
    queryKey: queryKeys.ragChunks(query ?? { digest: "", kind: "row_doc", embedder: "" }),
    queryFn: ({ signal }) => api.ragChunks(query!, signal),
    enabled: !!query?.digest && !!query.embedder,
    staleTime: 30 * 60_000,
  });
}

export function usePools(query: FreetextPoolsQuery | undefined) {
  return useQuery({
    queryKey: queryKeys.pools(query ?? { digest: "" }),
    queryFn: ({ signal }) => api.pools(query!, signal),
    enabled: !!query?.digest,
  });
}

export function useRelationships() {
  return useQuery({
    queryKey: queryKeys.relationships,
    queryFn: ({ signal }) => api.relationships(signal),
    staleTime: Infinity,
  });
}

/** The same data as `@contracts/generated/knobs` (import that for static use; this is the served copy). */
export function useKnobs() {
  return useQuery({ queryKey: queryKeys.knobs, queryFn: ({ signal }) => api.knobs(signal), staleTime: Infinity });
}

export function useCatalogue() {
  return useQuery({
    queryKey: queryKeys.catalogue,
    queryFn: ({ signal }) => api.catalogue(signal),
    staleTime: Infinity,
  });
}

/** ADR 0056: the engines that have fitted an adapter. */
export function useFineTuningEngines() {
  return useQuery({
    queryKey: queryKeys.fineTuningEngines,
    queryFn: ({ signal }) => api.fineTuningEngines(signal),
    staleTime: 60_000,
  });
}

/** An engine's `adapter_fits` rows, without their curves; the inventory filters them in the page. */
export function useAdapterFits(filter: FitsFilter = {}) {
  return useQuery({
    queryKey: queryKeys.adapterFits(filter),
    queryFn: ({ signal }) => api.adapterFits(filter, signal),
    placeholderData: keepPreviousData,
  });
}

/** Adapters in full, in the order of `keys`; a key with no row is absent from the answer. */
export function useAdapters(keys: readonly string[]) {
  return useQuery({
    queryKey: queryKeys.adapters(keys),
    queryFn: ({ signal }) => api.adapters(keys, signal),
    enabled: keys.length > 0,
    placeholderData: keepPreviousData,
  });
}

/** One job's fine-tuning record. Not retried: a 404 is an answer (a job this section does not know). */
export function useFineTuningJob(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.fineTuningJob(id ?? ""),
    queryFn: ({ signal }) => api.fineTuningJob(id!, signal),
    enabled: !!id,
    retry: false,
  });
}
