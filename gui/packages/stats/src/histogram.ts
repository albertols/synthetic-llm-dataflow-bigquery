/**
 * Reading a cumulative histogram: a Prometheus histogram (a model server's latency series) keeps,
 * per upper bound `le`, how many observations were at or below it. A quantile is read back by
 * finding the bucket it falls in and interpolating linearly inside it, which is what Prometheus'
 * own `histogram_quantile` does
 * (https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile).
 *
 * The answer is only as fine as the buckets: a quantile inside a bucket from 0.5 s to 1 s is some
 * value between the two, and the figure shown is the straight line between them.
 */

/** One bucket: the observations at or below `le`; `le: null` is +Inf (every observation). */
export interface CumulativeBucket {
  le: number | null;
  count: number;
}

/** The buckets in ascending bound order, +Inf last, with counts that never go down. */
function ordered(buckets: readonly CumulativeBucket[]): CumulativeBucket[] {
  const sorted = [...buckets].sort((a, b) => (a.le ?? Infinity) - (b.le ?? Infinity));
  let floor = 0;
  return sorted.map((bucket) => {
    floor = Math.max(floor, bucket.count);
    return { le: bucket.le, count: floor };
  });
}

/**
 * The value at or below which a share `q` (0 to 1) of the observations fall.
 *
 * Linear inside the bucket the quantile falls in, from that bucket's lower bound (0 for the
 * first). A quantile that falls in the +Inf bucket has no upper bound to interpolate to: the
 * highest finite bound is returned, a floor and not an estimate. Null with no observation.
 */
export function bucketQuantile(buckets: readonly CumulativeBucket[], q: number): number | null {
  const found = locate(buckets, q);
  if (!found) return null;
  const { lower, upper, below, upto, rank } = found;
  if (upper === null) return lower;
  const share = (rank - below) / (upto - below);
  return lower + (upper - lower) * Math.max(0, Math.min(1, share));
}

/** The bucket a quantile falls in: its bounds, the observations under it and up to it, and the rank asked for. */
function locate(
  buckets: readonly CumulativeBucket[],
  q: number,
): { lower: number; upper: number | null; below: number; upto: number; rank: number } | null {
  const sorted = ordered(buckets);
  const total = sorted.length ? sorted[sorted.length - 1]!.count : 0;
  if (!(total > 0) || !(q >= 0 && q <= 1)) return null;
  const rank = q * total;
  let lower = 0;
  let below = 0;
  for (const bucket of sorted) {
    if (bucket.count >= rank && bucket.count > below)
      return { lower, upper: bucket.le, below, upto: bucket.count, rank };
    if (bucket.le !== null) lower = bucket.le;
    below = bucket.count;
  }
  return null;
}

/**
 * The two bounds `bucketQuantile` interpolates between for `q`: how fine that quantile can be.
 * The true value lies between them, wherever the interpolation puts it. `upper: null` is the
 * unbounded last bucket. Null with no observation.
 */
export function quantileBucket(
  buckets: readonly CumulativeBucket[],
  q: number,
): { lower: number; upper: number | null } | null {
  const found = locate(buckets, q);
  return found ? { lower: found.lower, upper: found.upper } : null;
}

/** Whether the quantile falls beyond the highest finite bound, where `bucketQuantile` is a floor. */
export function quantileIsFloor(buckets: readonly CumulativeBucket[], q: number): boolean {
  const sorted = ordered(buckets);
  const total = sorted.length ? sorted[sorted.length - 1]!.count : 0;
  if (!(total > 0)) return false;
  const finite = sorted.filter((bucket) => bucket.le !== null);
  const within = finite.length ? finite[finite.length - 1]!.count : 0;
  return q * total > within;
}

/** One bar of a histogram: the observations above `lower` and at or below `upper` (null: no bound). */
export interface BucketBar {
  lower: number;
  upper: number | null;
  count: number;
}

/** The buckets as bars: each bucket's own observations, not the running total. Empty bars are kept. */
export function bucketBars(buckets: readonly CumulativeBucket[]): BucketBar[] {
  const sorted = ordered(buckets);
  const bars: BucketBar[] = [];
  let lower = 0;
  let below = 0;
  for (const bucket of sorted) {
    bars.push({ lower, upper: bucket.le, count: bucket.count - below });
    if (bucket.le !== null) lower = bucket.le;
    below = bucket.count;
  }
  return bars;
}

/** The mean observation: the histogram's own sum over its count; null with no observation. */
export function histogramMean(histogram: { sum: number; count: number }): number | null {
  return histogram.count > 0 ? histogram.sum / histogram.count : null;
}
