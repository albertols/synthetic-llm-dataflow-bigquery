/**
 * Where a model-written column's pool is stored (ADR 0051 D4: "a model-written column links to its pool").
 * `synthetic_rag.freetext_pools` keys a pool by (reference digest, model_uri, column), where its `model_uri` column
 * holds the launch's pool store key: the record's `derived.cache_keys.freetext_pools` when the launch recorded one
 * (ADR 0044; a salted key once a pool setting moved off master's), else the launch's model weights URI (a launch from
 * before the record, whose key was the URI). The digest is the evaluated table's `tables[].reference_digest`.
 *
 * The store keeps one pool per key: the one found is what a launch under this key reads, which may have been built
 * by an earlier launch of the same sample and key.
 */
import type { EvaluationRecord } from "@contracts/api";
import type { GenerationRecord } from "@contracts/record";

export interface PoolLookup {
  /** The evaluated table's reference digest; null when the registry entry carries none. */
  digest: string | null;
  /** The pool store key (`freetext_pools.model_uri`); null when neither the record nor the registry names one. */
  key: string | null;
  /** Where the key came from. */
  keySource: "record" | "model_uri" | null;
  /** Rows this launch landed in the table (in scope), else the rows it expected, else the rows requested. */
  rows: number | null;
  /** The source table's short name (the RAG page's `table` parameter). */
  sourceTable: string | null;
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** `derived.cache_keys.freetext_pools` of a snapshot, when it is a non-empty string. */
function cacheKey(snapshot: unknown): string | null {
  const derived = isObject(snapshot) ? snapshot.derived : undefined;
  const keys = isObject(derived) ? derived.cache_keys : undefined;
  const key = isObject(keys) ? keys.freetext_pools : undefined;
  return typeof key === "string" && key ? key : null;
}

/** `values.serving.model_uri` of a snapshot, when it is a non-empty string. */
function snapshotModel(snapshot: unknown): string | null {
  const values = isObject(snapshot) ? snapshot.values : undefined;
  const serving = isObject(values) ? values.serving : undefined;
  const uri = isObject(serving) ? serving.model_uri : undefined;
  return typeof uri === "string" && uri ? uri : null;
}

export function poolLookup(
  evaluation: Pick<EvaluationRecord, "tables" | "generation_params" | "llm_model_uri" | "num_rows_requested">,
  record: Pick<GenerationRecord, "snapshot"> | null | undefined,
  table: string,
): PoolLookup {
  const entry = evaluation.tables.find((t) => t.name === table);
  const recorded = cacheKey(evaluation.generation_params) ?? cacheKey(record?.snapshot);
  const model =
    evaluation.llm_model_uri ?? snapshotModel(evaluation.generation_params) ?? snapshotModel(record?.snapshot);
  const key = recorded ?? model;
  const source = entry?.source_table ?? null;
  return {
    digest: entry?.reference_digest ?? null,
    key,
    keySource: recorded ? "record" : model ? "model_uri" : null,
    rows: entry?.rows_synthetic ?? entry?.rows_expected ?? evaluation.num_rows_requested ?? null,
    sourceTable: source ? (source.replace(":", ".").split(".").at(-1) ?? null) : table,
  };
}
