/**
 * Engines side by side (the compare view's preset): for one set of tables and one row count, the latest evaluation of
 * each engine — or, when that evaluation is a run of a seed sweep, the sweep. Engine names come from the registry
 * (`evaluation_data_history.engine`): nothing here knows which engines exist.
 */
import type { EvaluationSummary, Sweep } from "@contracts/api";

/** Statuses whose evaluation wrote metrics to read. */
const READABLE = new Set(["SUCCEEDED", "SUCCEEDED_WITH_WARNINGS", "PARTIAL"]);

export interface EngineEntry {
  engine: string;
  /** The engine's latest readable evaluation of these tables and rows: the run the metric comparison reads. */
  latest: EvaluationSummary;
  /** The sweep that evaluation is a run of, else null (one run). */
  sweep: Sweep | null;
}

export interface EngineGroup {
  key: string;
  tables: string[];
  numRows: number | null;
  /** By engine name. */
  engines: EngineEntry[];
  /** The newest evaluation of the group (groups sort newest first). */
  newest: string;
}

const tablesOf = (e: Pick<EvaluationSummary, "tables">) =>
  [
    ...new Set(
      e.tables
        .filter((t) => t.role !== "external")
        .map((t) => t.name)
        .filter((n): n is string => !!n),
    ),
  ].sort();

export const groupKey = (e: Pick<EvaluationSummary, "tables" | "num_rows_requested">) =>
  `${tablesOf(e).join(",")}|${e.num_rows_requested ?? ""}`;

/** Every (tables, rows) of the given evaluations that two engines or more evaluated, newest first. */
export function engineGroups(evaluations: readonly EvaluationSummary[], sweeps: readonly Sweep[]): EngineGroup[] {
  const sweepOf = new Map<string, Sweep>();
  for (const sweep of sweeps) for (const run of sweep.runs) sweepOf.set(run.evaluation_id, sweep);
  const groups = new Map<string, Map<string, EvaluationSummary>>();
  for (const e of evaluations) {
    if (!e.engine || !READABLE.has(e.status)) continue;
    const key = groupKey(e);
    const byEngine = groups.get(key) ?? new Map<string, EvaluationSummary>();
    groups.set(key, byEngine);
    const current = byEngine.get(e.engine);
    if (!current || e.evaluated_at > current.evaluated_at) byEngine.set(e.engine, e);
  }
  return [...groups.entries()]
    .filter(([, byEngine]) => byEngine.size >= 2)
    .map(([key, byEngine]) => {
      const engines = [...byEngine.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([engine, latest]) => ({ engine, latest, sweep: sweepOf.get(latest.evaluation_id) ?? null }));
      const first = engines[0]!.latest;
      return {
        key,
        tables: tablesOf(first),
        numRows: first.num_rows_requested,
        engines,
        newest: engines.reduce((acc, x) => (x.latest.evaluated_at > acc ? x.latest.evaluated_at : acc), ""),
      };
    })
    .sort((a, b) => b.newest.localeCompare(a.newest) || a.key.localeCompare(b.key));
}
