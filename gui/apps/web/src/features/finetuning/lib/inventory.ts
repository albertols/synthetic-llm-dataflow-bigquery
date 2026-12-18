/**
 * The inventory's view-model: an engine's `adapter_fits` rows filtered, grouped into adapters and
 * into jobs, and the tiles above them. Pure: the page hands it rows and renders what comes back.
 */
import {
  cutByCap,
  jobKeyOf,
  stepsShare,
  summarizeAdapters,
  type AdapterFitSummary,
  type AdapterSummary,
} from "@contracts/finetuning";

import { GB_PER_GIB } from "./format";

export interface InventoryFilter {
  table?: readonly string[] | undefined;
  model?: readonly string[] | undefined;
  version?: readonly string[] | undefined;
  outcome?: readonly string[] | undefined;
  stopped_by?: readonly string[] | undefined;
}

const distinct = (values: readonly (string | null)[]) => [...new Set(values.filter((v): v is string => !!v))].sort();

/** What each filter offers: the values the engine's rows hold. */
export function filterOptions(fits: readonly AdapterFitSummary[]) {
  return {
    table: distinct(fits.map((fit) => fit.landing_table)),
    model: distinct(fits.map((fit) => fit.model_uri)),
    version: distinct(fits.map((fit) => fit.generator_version)),
    outcome: distinct(fits.map((fit) => fit.outcome)),
    stopped_by: distinct(fits.map((fit) => fit.stopped_by)),
  };
}

const matches = (wanted: readonly string[] | undefined, value: string | null) =>
  !wanted?.length || (value !== null && wanted.includes(value));

/** The rows that match every filter that is set; a filter's values mean "any of". */
export function filterFits(fits: readonly AdapterFitSummary[], filter: InventoryFilter): AdapterFitSummary[] {
  return fits.filter(
    (fit) =>
      matches(filter.table, fit.landing_table) &&
      matches(filter.model, fit.model_uri) &&
      matches(filter.version, fit.generator_version) &&
      matches(filter.outcome, fit.outcome) &&
      matches(filter.stopped_by, fit.stopped_by),
  );
}

export const activeFilters = (filter: InventoryFilter): number =>
  [filter.table, filter.model, filter.version, filter.outcome, filter.stopped_by].filter((v) => v?.length).length;

/** The middle value of the finite ones; null when there is none. */
export function median(values: readonly (number | null)[]): number | null {
  const finite = values.filter((v): v is number => v !== null && Number.isFinite(v)).sort((a, b) => a - b);
  if (!finite.length) return null;
  const mid = Math.floor(finite.length / 2);
  return finite.length % 2 ? finite[mid]! : (finite[mid - 1]! + finite[mid]!) / 2;
}

/**
 * Peak fit memory over the GPU profile's memory, 0 to 1; null when either is unknown. The fit's is
 * in GB and the card's in GiB: the card's is converted, so 18 GB on a 22.5 GiB card is 74.5 %.
 */
export function memoryShare(peakGb: number | null, gpuGib: number | null): number | null {
  return peakGb !== null && gpuGib !== null && gpuGib > 0 ? peakGb / (gpuGib * GB_PER_GIB) : null;
}

export interface InventoryTiles {
  /** Adapters with a fit to describe (a failed fit and a table with no model have none). */
  adapters: number;
  cutByCap: number;
  medianStepsShare: number | null;
  /** Rows that found their adapter in the store. */
  reuses: number;
  failed: number;
  /** The highest share of its GPU's memory a fit held. */
  peakMemoryShare: number | null;
}

/** The tiles over the adapters shown. `cardGib` answers the memory of the card a fit ran on (`fitCardGib`). */
export function inventoryTiles(
  adapters: readonly AdapterSummary[],
  rows: readonly AdapterFitSummary[],
  cardGib: (fit: AdapterFitSummary) => number | null,
): InventoryTiles {
  const fitted = adapters.filter((adapter) => adapter.fit.fit_status === "fitted");
  const shares = fitted.map((adapter) => memoryShare(adapter.fit.peak_memory_gb, cardGib(adapter.fit)));
  const known = shares.filter((share): share is number => share !== null);
  return {
    adapters: fitted.length,
    cutByCap: fitted.filter((adapter) => cutByCap(adapter.fit)).length,
    medianStepsShare: median(fitted.map((adapter) => stepsShare(adapter.fit))),
    reuses: rows.filter((row) => row.outcome === "reused").length,
    failed: rows.filter((row) => row.outcome === "failed").length,
    peakMemoryShare: known.length ? Math.max(...known) : null,
  };
}

/** One job as the inventory lists it: what it did about each of its tables' adapters. */
export interface JobSummary {
  /** `jobKeyOf` of its rows: what its page is addressed by. */
  key: string;
  job_id: string | null;
  job_name: string | null;
  launch_run_id: string | null;
  generator_version: string | null;
  model_uri: string | null;
  /** Its newest row's time. */
  at: string;
  tables: number;
  trained: number;
  reused: number;
  failed: number;
  no_model: number;
}

/** Rows grouped by job, newest job first. */
export function summarizeJobs(fits: readonly AdapterFitSummary[]): JobSummary[] {
  const jobs = new Map<string, JobSummary>();
  for (const fit of fits) {
    const key = jobKeyOf(fit);
    let job = jobs.get(key);
    if (!job) {
      job = {
        key,
        job_id: fit.job_id,
        job_name: fit.job_name,
        launch_run_id: fit.launch_run_id,
        generator_version: fit.generator_version,
        model_uri: fit.model_uri,
        at: fit.created_at,
        tables: 0,
        trained: 0,
        reused: 0,
        failed: 0,
        no_model: 0,
      };
      jobs.set(key, job);
    }
    job.tables += 1;
    if (fit.created_at > job.at) job.at = fit.created_at;
    if (fit.outcome === "trained") job.trained += 1;
    else if (fit.outcome === "reused") job.reused += 1;
    else if (fit.outcome === "failed") job.failed += 1;
    else if (fit.outcome === "no_model") job.no_model += 1;
  }
  return [...jobs.values()].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
}

/** The adapters of the rows shown, newest first (contracts `summarizeAdapters`), without the rows that have no adapter. */
export function adaptersOf(fits: readonly AdapterFitSummary[]): AdapterSummary[] {
  return summarizeAdapters(fits.filter((fit) => fit.adapter_key !== null));
}
