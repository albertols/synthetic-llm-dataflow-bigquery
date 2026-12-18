/**
 * The compare view's model: two to twelve adapters side by side, each described by the fit that
 * trained it and by what it wrote when served, and what makes two of them not comparable.
 */
import {
  ratio,
  stepsShare,
  trainableShare,
  trainingFit,
  type AdapterDetail,
  type AdapterFit,
  type ServingRunSummary,
} from "@contracts/finetuning";

import { shortKey, shortModel, shortTable } from "./format";
import { addRuns, runRates, type RunRates } from "./throughput";

export interface ComparedAdapter {
  key: string;
  /** `<table> · <short key>`: what a column, a legend entry and a point are named. */
  label: string;
  fit: AdapterFit;
  /** Every run it served, added; null when no serving row names it. */
  served: ServingRunSummary | null;
  rates: RunRates | null;
  /** `validation_runs.config` of the run whose row describes the fit; null without a snapshot. */
  config: string | null;
  jobs: number;
}

export function comparedAdapters(adapters: readonly AdapterDetail[]): ComparedAdapter[] {
  const out: ComparedAdapter[] = [];
  for (const adapter of adapters) {
    const fit = trainingFit(adapter.fits);
    if (!fit) continue;
    const served = addRuns(adapter.serving);
    out.push({
      key: adapter.adapter_key,
      label: `${shortTable(fit.landing_table)} · ${shortKey(adapter.adapter_key)}`,
      fit,
      served,
      rates: served ? runRates(served) : null,
      config: adapter.runs.find((run) => run.run_id === fit.run_id)?.config ?? null,
      jobs: adapter.fits.length,
    });
  }
  return out;
}

/**
 * Why a difference between the compared adapters may not be the settings': they sit on different
 * base models, were fitted on different GPU profiles, or write different tables. Each is a
 * sentence for a note above the comparison; none stops it.
 */
export function comparability(adapters: readonly ComparedAdapter[]): string[] {
  const distinct = (values: readonly (string | null)[]) => [...new Set(values.map((v) => v ?? "unknown"))];
  const notes: string[] = [];
  const models = distinct(adapters.map((a) => a.fit.model_uri)).map(shortModel);
  if (models.length > 1)
    notes.push(
      `Different base models (${models.join(", ")}): a loss is the model's own, so compare curves' shapes, not their levels.`,
    );
  const gpus = distinct(adapters.map((a) => a.fit.gpu_profile));
  if (gpus.length > 1)
    notes.push(
      `Different GPU profiles (${gpus.join(", ")}): fit time and seconds a step are the card's as much as the fit's.`,
    );
  const tables = distinct(adapters.map((a) => a.fit.landing_table)).map(shortTable);
  if (tables.length > 1)
    notes.push(
      `Different tables (${tables.join(", ")}): a wider table has longer records, so a step costs more and a loss is not on the same text.`,
    );
  return notes;
}

export type Better = "higher" | "lower" | null;

export interface ComparedRow {
  label: string;
  concept?: string;
  /** One value per adapter; null where the row has none. */
  values: (number | null)[];
  format: (value: number | null) => string;
  /** Which direction reads as better, for the delta's arrow; null for a fact with no better side. */
  better: Better;
}

/** The numeric readings of the compared adapters, one row each, in reading order. */
export function comparedRows(
  adapters: readonly ComparedAdapter[],
  fmt: {
    count: (v: number | null) => string;
    share: (v: number | null) => string;
    loss: (v: number | null) => string;
    seconds: (v: number | null) => string;
    parameters: (v: number | null) => string;
    rate: (v: number | null) => string;
    fixed: (v: number | null) => string;
  },
): ComparedRow[] {
  const of = (read: (adapter: ComparedAdapter) => number | null) => adapters.map(read);
  return [
    {
      label: "Steps share",
      concept: "ft:steps-share",
      values: of((a) => stepsShare(a.fit)),
      format: fmt.share,
      better: "higher",
    },
    { label: "Optimizer steps", values: of((a) => a.fit.optimizer_steps), format: fmt.count, better: null },
    { label: "Planned steps", values: of((a) => a.fit.planned_steps), format: fmt.count, better: null },
    {
      label: "Fit time",
      concept: "ft:fit-seconds",
      values: of((a) => a.fit.fit_seconds),
      format: fmt.seconds,
      better: null,
    },
    { label: "Time cap", values: of((a) => a.fit.fit_seconds_cap), format: fmt.seconds, better: null },
    {
      label: "Seconds a step",
      values: of((a) => ratio(a.fit.fit_seconds ?? 0, a.fit.optimizer_steps)),
      format: fmt.fixed,
      better: "lower",
    },
    { label: "First loss", concept: "ft:loss", values: of((a) => a.fit.loss_first), format: fmt.loss, better: null },
    { label: "Last loss", concept: "ft:loss", values: of((a) => a.fit.loss_last), format: fmt.loss, better: "lower" },
    { label: "Lowest loss", values: of((a) => a.fit.loss_min), format: fmt.loss, better: "lower" },
    {
      label: "Peak memory (GB)",
      concept: "ft:peak-memory",
      values: of((a) => a.fit.peak_memory_gb),
      format: fmt.fixed,
      better: "lower",
    },
    { label: "Rank", concept: "ft:rank", values: of((a) => a.fit.adapter_rank), format: fmt.count, better: null },
    {
      label: "Trainable parameters",
      values: of((a) => a.fit.trainable_parameters),
      format: fmt.parameters,
      better: null,
    },
    {
      label: "Trainable share",
      concept: "ft:trainable-share",
      values: of((a) => trainableShare(a.fit)),
      format: fmt.share,
      better: null,
    },
    {
      label: "Records per example",
      concept: "ft:records-per-example",
      values: of((a) => a.fit.records_per_example),
      format: fmt.count,
      better: null,
    },
    { label: "Tokens a record", values: of((a) => a.fit.tokens_per_record_mean), format: fmt.fixed, better: null },
    {
      label: "Valid share when served",
      concept: "ft:valid-share",
      values: of((a) => a.rates?.validShare ?? null),
      format: fmt.share,
      better: "higher",
    },
    {
      label: "Tokens per second",
      concept: "ft:tokens-per-second",
      values: of((a) => a.rates?.tokensPerSecond ?? null),
      format: fmt.rate,
      better: "higher",
    },
    { label: "Rows per second", values: of((a) => a.rates?.rowsPerSecond ?? null), format: fmt.rate, better: "higher" },
    {
      label: "Tokens a valid row",
      values: of((a) => a.rates?.tokensPerRow ?? null),
      format: fmt.fixed,
      better: "lower",
    },
    { label: "Jobs that used it", concept: "ft:lineage", values: of((a) => a.jobs), format: fmt.count, better: null },
  ];
}

/** How a value reads against the first adapter's: its sign, and whether that way is the better one. */
export function deltaOf(
  value: number | null,
  base: number | null,
  better: Better,
): { sign: "up" | "down" | "same"; good: boolean | null } | null {
  if (value === null || base === null) return null;
  if (value === base) return { sign: "same", good: null };
  const sign = value > base ? "up" : "down";
  return { sign, good: better === null ? null : (better === "higher") === (sign === "up") };
}
