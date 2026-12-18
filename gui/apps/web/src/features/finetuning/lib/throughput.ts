/** Rates and shares of a table's serving summary: what the client counted over its own window. */
import { ratio, windowSeconds, type ServingRunSummary, type TimelinePoint } from "@contracts/finetuning";

export interface RunRates {
  seconds: number | null;
  /** Completion tokens a second, the client's count over the table's window. */
  tokensPerSecond: number | null;
  /** Valid rows a second over the same window. */
  rowsPerSecond: number | null;
  /** Rows valid over rows drawn. */
  validShare: number | null;
  /** Mean seconds from sending a request to its answer (the server's queue included). */
  meanRequestSeconds: number | null;
  /** Completion tokens a valid row cost, refused records included. */
  tokensPerRow: number | null;
  /** Requests a valid row cost: 1 when every record is accepted. */
  requestsPerRow: number | null;
}

export function runRates(run: ServingRunSummary): RunRates {
  const seconds = windowSeconds(run.window_start, run.window_end);
  return {
    seconds,
    tokensPerSecond: ratio(run.completion_tokens, seconds),
    rowsPerSecond: ratio(run.rows_valid, seconds),
    validShare: ratio(run.rows_valid, run.rows_drawn),
    meanRequestSeconds: ratio(run.request_seconds_sum, run.requests),
    tokensPerRow: ratio(run.completion_tokens, run.rows_valid),
    requestsPerRow: ratio(run.requests, run.rows_valid),
  };
}

/** Several runs as one: sums added, the window their union. For an adapter served by many jobs. */
export function addRuns(runs: readonly ServingRunSummary[]): ServingRunSummary | null {
  if (!runs.length) return null;
  const total = { ...runs[0]! };
  for (const run of runs.slice(1)) {
    total.bundles += run.bundles;
    total.requests += run.requests;
    total.request_failures += run.request_failures;
    total.request_seconds_sum += run.request_seconds_sum;
    total.request_seconds_max = Math.max(total.request_seconds_max, run.request_seconds_max);
    total.prompt_tokens += run.prompt_tokens;
    total.completion_tokens += run.completion_tokens;
    total.usage_missing += run.usage_missing;
    total.rows_requested += run.rows_requested;
    total.sequences += run.sequences;
    total.rows_drawn += run.rows_drawn;
    total.rows_valid += run.rows_valid;
    total.rows_rejected += run.rows_rejected;
    total.rows_cut += run.rows_cut;
    total.rows_short += run.rows_short;
  }
  return total;
}

/**
 * Tokens a second the server generated between consecutive readings of one worker: the timeline's
 * token total is the server's own cumulative counter, so a rate is a difference over the seconds
 * between two points. A counter that went down is a server that started again: that step is skipped.
 */
export function tokenRates(points: readonly TimelinePoint[]): { t: number; tokensPerSecond: number }[] {
  const out: { t: number; tokensPerSecond: number }[] = [];
  for (let i = 1; i < points.length; i += 1) {
    const before = points[i - 1]!;
    const after = points[i]!;
    if (before.t === null || after.t === null) continue;
    if (before.generation_tokens === null || after.generation_tokens === null) continue;
    const seconds = after.t - before.t;
    const tokens = after.generation_tokens - before.generation_tokens;
    if (seconds <= 0 || tokens < 0) continue;
    out.push({ t: after.t, tokensPerSecond: tokens / seconds });
  }
  return out;
}
