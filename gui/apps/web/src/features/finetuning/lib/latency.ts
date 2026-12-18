/**
 * The server's latency histograms as the job page reads them: quantiles from the buckets
 * (`@synthetic-platform/stats`, Prometheus' own rule) and the mean from the histogram's sum.
 */
import type { LatencyHistogram } from "@contracts/finetuning";
import { bucketBars, bucketQuantile, histogramMean, quantileBucket, quantileIsFloor } from "@synthetic-platform/stats";

/** The histograms in the order a request meets them, with the name the page shows and their concept. */
export const LATENCIES = [
  { key: "queue", label: "Queue", concept: "ft:queue" },
  { key: "prefill", label: "Prefill", concept: "ft:e2e" },
  { key: "ttft", label: "Time to first token", concept: "ft:ttft" },
  { key: "inter_token", label: "Inter-token latency", concept: "ft:inter-token" },
  { key: "per_output_token", label: "Time per output token", concept: "ft:per-output-token" },
  { key: "decode", label: "Decode", concept: "ft:e2e" },
  { key: "e2e", label: "End to end", concept: "ft:e2e" },
] as const;
export type LatencyKey = (typeof LATENCIES)[number]["key"];

export const QUANTILES = [0.5, 0.95, 0.99] as const;

export interface LatencyRow {
  key: LatencyKey;
  label: string;
  concept: string;
  /** Observations: requests, or tokens for the inter-token latency. */
  count: number;
  mean: number | null;
  /**
   * p50, p95, p99 in seconds; `floor` marks one that fell in the unbounded last bucket, and
   * `bucket` is the pair of bounds the value was interpolated between (its resolution).
   */
  quantiles: {
    q: number;
    seconds: number | null;
    floor: boolean;
    bucket: { lower: number; upper: number | null } | null;
  }[];
}

/** One row per histogram the job's rows hold, in request order; a histogram with no observation is left out. */
export function latencyRows(histograms: Partial<Record<string, LatencyHistogram>>): LatencyRow[] {
  const rows: LatencyRow[] = [];
  for (const { key, label, concept } of LATENCIES) {
    const histogram = histograms[key];
    if (!histogram || !(histogram.count > 0)) continue;
    rows.push({
      key,
      label,
      concept,
      count: histogram.count,
      mean: histogramMean(histogram),
      quantiles: QUANTILES.map((q) => ({
        q,
        seconds: bucketQuantile(histogram.buckets, q),
        floor: quantileIsFloor(histogram.buckets, q),
        bucket: quantileBucket(histogram.buckets, q),
      })),
    });
  }
  return rows;
}

/** The bucket a quantile was read in, as the two bounds it lies between: `100 ms to 250 ms`, `over 10 s`. */
export function bucketRange(bucket: { lower: number; upper: number | null } | null): string | null {
  if (!bucket) return null;
  const text = (seconds: number) => (seconds < 1 ? `${+(seconds * 1000).toPrecision(3)} ms` : `${seconds} s`);
  return bucket.upper === null ? `over ${text(bucket.lower)}` : `${text(bucket.lower)} to ${text(bucket.upper)}`;
}

/** A bucket's upper bound as an axis label: `≤ 0.5 s`, or `> 10 s` for the unbounded last one. */
export function boundLabel(lower: number, upper: number | null): string {
  const text = (seconds: number) => (seconds < 1 ? `${Math.round(seconds * 1000)} ms` : `${seconds} s`);
  return upper === null ? `> ${text(lower)}` : `≤ ${text(upper)}`;
}

/** The bars of one histogram, without the empty buckets below its first and above its last observation. */
export function latencyBars(histogram: LatencyHistogram | undefined): { bucket: string; requests: number }[] {
  if (!histogram) return [];
  const bars = bucketBars(histogram.buckets);
  const first = bars.findIndex((bar) => bar.count > 0);
  if (first < 0) return [];
  let last = bars.length - 1;
  while (last > first && bars[last]!.count <= 0) last -= 1;
  return bars.slice(first, last + 1).map((bar) => ({ bucket: boundLabel(bar.lower, bar.upper), requests: bar.count }));
}
