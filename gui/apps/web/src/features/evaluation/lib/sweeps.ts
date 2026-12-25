/**
 * Seed sweeps in the EVALUATION views: a sweep (`/api/sweeps`, grouped by the BFF) is one row of the list that
 * expands to its runs, with each headline reading's mean and seed-to-seed standard deviation; two sweeps compare
 * per reading by the local loop's rule (`@synthetic-platform/stats/sweeps`, golden-pinned to
 * `scripts/local/sweeps.py`): moved only beyond the seed-to-seed spread, 95 % for the comparison as a whole.
 */
import type { EvaluationSummary, Sweep, SweepRun } from "@contracts/api";
import { compareSweeps, summarise, type SweepComparisonRow, type SweepReading } from "@synthetic-platform/stats/sweeps";

import { formatCompact } from "@/lib/format";

import { fmtSig } from "./format";

import { parseGeneratorVersion } from "@contracts/record";

/** The headline readings of a run: the registry's own columns. */
export const SWEEP_READINGS = [
  { key: "overall_score", label: "Overall", kind: "score" },
  { key: "fidelity_score", label: "Fidelity", kind: "score" },
  { key: "privacy_score", label: "Privacy", kind: "score" },
  { key: "integrity_score", label: "Integrity", kind: "score" },
  { key: "diversity_score", label: "Diversity", kind: "score" },
  { key: "metrics_fail", label: "Failing metrics", kind: "count" },
  { key: "metrics_warn", label: "Warning metrics", kind: "count" },
] as const satisfies readonly { key: keyof SweepRun; label: string; kind: "score" | "count" }[];
export type SweepReadingKey = (typeof SWEEP_READINGS)[number]["key"];

/** Per headline reading, its statistics over the sweep's runs that have a number for it. */
export function sweepSummary(sweep: Pick<Sweep, "runs">): Partial<Record<SweepReadingKey, SweepReading>> {
  const summary: Partial<Record<SweepReadingKey, SweepReading>> = summarise(
    sweep.runs.map((run) => Object.fromEntries(SWEEP_READINGS.map((r) => [r.key, run[r.key]]))),
  );
  return summary;
}

/** Two sweeps, reading by reading, in the headline order. */
export function compareTwoSweeps(a: Sweep, b: Sweep): (SweepComparisonRow & { label: string; kind: string })[] {
  const rows = new Map(compareSweeps(sweepSummary(a), sweepSummary(b)).map((r) => [r.reading, r]));
  return SWEEP_READINGS.filter((r) => rows.has(r.key)).map((r) => ({
    ...rows.get(r.key)!,
    label: r.label,
    kind: r.kind,
  }));
}

/** A seed-to-seed standard deviation as text: the rounding residue of equal values (≤ 1e-12) reads as 0. */
export function fmtSpread(sd: number | null): string {
  if (sd === null) return "";
  return Math.abs(sd) <= 1e-12 ? "0" : fmtSig(sd);
}

/** "master@4c1d2e7" (a trailing * when dirty): the branch tells two sweeps of one base version apart. */
export function versionLabel(version: string | null): string {
  const parsed = parseGeneratorVersion(version);
  if (!parsed) return version ?? "version ?";
  return `${parsed.branch}@${parsed.sha}${parsed.dirty ? "*" : ""}`;
}

/** "b1_rag · master@4c1d2e7 · users · 1M rows · 5 seeds". */
export function sweepLabel(sweep: Sweep): string {
  return [
    sweep.engine ?? "engine ?",
    versionLabel(sweep.generator_version),
    sweep.tables.join(", ") || "no table",
    `${formatCompact(sweep.num_rows_requested)} rows`,
    `${sweep.runs.length} seeds`,
  ].join(" · ");
}

/** The seeds as a short list: "1–5" when consecutive integers, else "1, 3, 9". */
export function seedRange(sweep: Pick<Sweep, "runs">): string {
  const seeds = sweep.runs.map((r) => r.seed);
  const numbers = seeds.map(Number);
  const consecutive =
    seeds.length > 2 && numbers.every((n, i) => Number.isInteger(n) && (i === 0 || n === numbers[i - 1]! + 1));
  return consecutive ? `${seeds[0]}–${seeds.at(-1)}` : seeds.join(", ");
}

export type ListEntry =
  { kind: "run"; e: EvaluationSummary } | { kind: "sweep"; sweep: Sweep; members: EvaluationSummary[] };

/**
 * A page of evaluations with each sweep's runs folded into one entry, placed where its first run on the page sits.
 * Only the runs on the page are members; the sweep's statistics read all of its runs (`Sweep.runs`).
 */
export function foldSweeps(items: readonly EvaluationSummary[], sweeps: readonly Sweep[]): ListEntry[] {
  const sweepOf = new Map<string, Sweep>();
  for (const sweep of sweeps) for (const run of sweep.runs) sweepOf.set(run.evaluation_id, sweep);
  const out: ListEntry[] = [];
  const placed = new Map<string, Extract<ListEntry, { kind: "sweep" }>>();
  for (const e of items) {
    const sweep = sweepOf.get(e.evaluation_id);
    if (!sweep) {
      out.push({ kind: "run", e });
      continue;
    }
    const entry = placed.get(sweep.sweep_id);
    if (entry) entry.members.push(e);
    else {
      const fresh = { kind: "sweep" as const, sweep, members: [e] };
      placed.set(sweep.sweep_id, fresh);
      out.push(fresh);
    }
  }
  return out;
}
