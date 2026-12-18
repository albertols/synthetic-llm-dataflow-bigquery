/** The job page's model: a job's phases on one time axis, and its totals. */
import { ratio, windowSeconds, type FineTuningJob } from "@contracts/finetuning";

import type { Phase } from "./charts";
import { shortTable } from "./format";

/**
 * A job's phases, in time order: each fit this job ran (its row's time, less the fit's seconds)
 * and each table's generation (its serving rows' window). A reused adapter has no fit phase here:
 * this job trained nothing for it.
 */
export function jobPhases(job: FineTuningJob): Phase[] {
  const phases: Phase[] = [];
  for (const fit of job.fits) {
    if (fit.outcome !== "trained" && fit.outcome !== "failed") continue;
    if (fit.fit_seconds === null) continue;
    const end = Date.parse(fit.created_at);
    if (!Number.isFinite(end)) continue;
    phases.push({
      label: `fit · ${shortTable(fit.landing_table)}`,
      kind: "fit",
      start: end - fit.fit_seconds * 1000,
      end,
    });
  }
  for (const run of job.serving.runs) {
    if (!run.window_start || !run.window_end) continue;
    const start = Date.parse(run.window_start);
    const end = Date.parse(run.window_end);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    phases.push({ label: `generate · ${shortTable(run.landing_table)}`, kind: "generation", start, end });
  }
  return phases.sort((a, b) => a.start - b.start);
}

export interface JobTotals {
  tables: number;
  trained: number;
  reused: number;
  failed: number;
  /** Rows the job's tables landed, from `validation_runs`; null when none of its runs is there. */
  rowsLanded: number | null;
  requests: number;
  completionTokens: number;
  /** Rows valid over rows drawn, every table together. */
  validShare: number | null;
  /** Completion tokens over the seconds from the job's first request to its last answer. */
  tokensPerSecond: number | null;
  /** Seconds its fits took, added. */
  fitSeconds: number;
}

export function jobTotals(job: FineTuningJob): JobTotals {
  const count = (outcome: string) => job.fits.filter((fit) => fit.outcome === outcome).length;
  const sum = (read: (run: (typeof job.serving.runs)[number]) => number) =>
    job.serving.runs.reduce((total, run) => total + read(run), 0);
  const completionTokens = sum((run) => run.completion_tokens);
  return {
    tables: new Set([...job.fits.map((fit) => fit.run_id), ...job.runs.map((run) => run.run_id)]).size,
    trained: count("trained"),
    reused: count("reused"),
    failed: count("failed"),
    rowsLanded: job.runs.length ? job.runs.reduce((total, run) => total + (run.valid_count ?? 0), 0) : null,
    requests: sum((run) => run.requests),
    completionTokens,
    validShare: ratio(
      sum((run) => run.rows_valid),
      sum((run) => run.rows_drawn),
    ),
    tokensPerSecond: ratio(completionTokens, windowSeconds(job.serving.window_start, job.serving.window_end)),
    fitSeconds: job.fits
      .filter((fit) => fit.outcome === "trained" || fit.outcome === "failed")
      .reduce((total, fit) => total + (fit.fit_seconds ?? 0), 0),
  };
}
