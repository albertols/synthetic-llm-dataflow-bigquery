/** How the FINE-TUNING tab writes its values: short names, parameter counts, latencies, shares. */
import { formatFixed, formatNumber, formatPercent, isFiniteNumber, MISSING } from "@/lib/format";

/** `gs://bucket/…/models/smollm3/smollm3-3b/v1/` → `smollm3-3b`; a local `models/tinyllama/v1` → `tinyllama`. */
export function shortModel(uri: string | null | undefined): string {
  if (!uri) return MISSING;
  const parts = uri.replace(/\/+$/, "").split("/").filter(Boolean);
  const last = parts[parts.length - 1] ?? uri;
  // A trailing version directory (v1, v2 …) names the release, not the model.
  return /^v\d+$/i.test(last) && parts.length > 1 ? parts[parts.length - 2]! : last;
}

/** `project.dataset.table` → `table`. */
export function shortTable(fqn: string | null | undefined): string {
  if (!fqn) return MISSING;
  return fqn.slice(fqn.lastIndexOf(".") + 1);
}

/** The first eight characters of an adapter key, as the adapter's own name carries them. */
export const shortKey = (key: string | null | undefined): string => (key ? key.slice(0, 8) : MISSING);

/** `0.14.0-master-0f9e8d7` → `0.14.0 · 0f9e8d7`; anything else as it is. */
export function shortVersion(version: string | null | undefined): string {
  if (!version) return MISSING;
  const match = /^([^-]+)-.+-([0-9a-f]{7})(-dirty)?$/.exec(version);
  return match ? `${match[1]} · ${match[2]}${match[3] ? " (dirty)" : ""}` : version;
}

/** A parameter count: 3,075,098,624 → `3.08 B`, 9,011,200 → `9.01 M`. */
export function fmtParameters(count: number | null | undefined): string {
  if (!isFiniteNumber(count)) return MISSING;
  if (count >= 1e9) return `${formatFixed(count / 1e9, 2)} B`;
  if (count >= 1e6) return `${formatFixed(count / 1e6, 2)} M`;
  if (count >= 1e3) return `${formatFixed(count / 1e3, 1)} K`;
  return formatNumber(count, 0);
}

/** A latency in seconds: under a second in milliseconds, else in seconds. */
export function fmtLatency(seconds: number | null | undefined): string {
  if (!isFiniteNumber(seconds)) return MISSING;
  if (seconds < 0.001) return `${formatFixed(seconds * 1e6, 0)} µs`;
  if (seconds < 1) return `${formatFixed(seconds * 1000, seconds < 0.01 ? 1 : 0)} ms`;
  return `${formatFixed(seconds, seconds < 10 ? 2 : 1)} s`;
}

/** A share of 0 to 1 as a percentage; shares under 1 % keep two decimals so they do not read as 0. */
export function fmtShare(share: number | null | undefined): string {
  if (!isFiniteNumber(share)) return MISSING;
  return formatPercent(share, share > 0 && share < 0.01 ? 2 : 1);
}

/** A loss: three decimals. */
export const fmtLoss = (loss: number | null | undefined): string =>
  isFiniteNumber(loss) ? formatFixed(loss, 3) : MISSING;

/** A rate (tokens a second, rows a second): whole numbers from 100, one decimal below. */
export function fmtRate(rate: number | null | undefined, unit: string): string {
  if (!isFiniteNumber(rate)) return MISSING;
  return `${rate >= 100 ? formatNumber(Math.round(rate), 0) : formatFixed(rate, 1)} ${unit}`;
}

/**
 * A fit reports its peak memory in GB (10⁹ bytes, as the trainer divides); a GPU profile's memory
 * is in GiB (2³⁰ bytes, as the registry and nvidia-smi give it). One GiB in GB, to compare the two.
 */
export const GB_PER_GIB = 2 ** 30 / 1e9;

/** Memory in MiB as GiB with one decimal. */
export function fmtGib(mib: number | null | undefined): string {
  return isFiniteNumber(mib) ? `${formatFixed(mib / 1024, 1)} GiB` : MISSING;
}

/** The label of an outcome, as a sentence fragment. */
export const OUTCOME_LABEL: Record<string, string> = {
  trained: "Trained",
  reused: "Reused",
  failed: "Failed",
  no_model: "No model",
};

/** What ended a fit, in words. */
export function stoppedByLabel(stoppedBy: string | null | undefined): string {
  if (stoppedBy === "seconds") return "Time cap";
  if (stoppedBy === "records") return "Ran to its end";
  return stoppedBy ?? MISSING;
}
