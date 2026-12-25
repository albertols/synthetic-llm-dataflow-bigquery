/**
 * Seed sweeps: what a reading is, and what is noise — the port of `scripts/local/sweeps.py`, pinned to it by
 * `golden/sweeps.json` (written by `scripts/gui/export_golden_fixtures.py` from the Python functions).
 *
 * One run is one seed. Two runs that differ only in their seed do not score the same, so a difference between two
 * single runs says nothing until it is larger than that spread. A sweep is the same launch over several seeds:
 *
 *   sweepStats(values)     n, mean, sample standard deviation (null for one value), min, max
 *   summarise(flats)       per reading, its statistics over the runs that have a number for it
 *   margin(a, b, alpha)    what |mean(b) − mean(a)| must exceed to be more than seed noise
 *   compareSweeps(a, b)    per reading: the difference, its margin and a verdict
 *
 * The margin is a two-sided interval on the difference: Welch's standard error and Welch–Satterthwaite degrees of
 * freedom for two sweeps, a prediction interval when one side is a single run. Its level is 95 % for the comparison
 * as a whole, shared out over the readings judged (Bonferroni), so `moved` means: if nothing changed, the chance
 * that any reading at all is called moved is at most 5 %. A side of fewer than three seeds counts as no spread, and
 * with no spread on either side nothing is judged.
 */

export const MOVED = "moved";
export const WITHIN = "within noise";
export const UNKNOWN = "spread unknown";
export type SweepVerdict = typeof MOVED | typeof WITHIN | typeof UNKNOWN;

/** The level of a comparison as a whole. */
export const SWEEP_LEVEL = 0.95;
/** The fewest seeds whose spread is taken as one. */
export const MIN_SEEDS = 3;
/** Differences below this are the same number written twice. */
const EQUAL = 1e-12;
// Numerics of the t distribution: continued-fraction terms and precision, the halvings of the search for a critical
// value, and where it gives up (the Python module's constants).
const BETA_TERMS = 300;
const BETA_EXACT = 1e-14;
const BISECTIONS = 80;
const T_CEILING = 1e12;

/** ln Γ(x) for x > 0 (Lanczos, g = 7, n = 9): what Python's `math.lgamma` gives, to ~1e-15 relative. */
function lgamma(x: number): number {
  if (x < 0.5) return Math.log(Math.PI / Math.abs(Math.sin(Math.PI * x))) - lgamma(1 - x);
  const c = [
    0.99999999999980993, 676.5203681218851, -1259.1392167224028, 771.32342877765313, -176.61502916214059,
    12.507343278686905, -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7,
  ];
  const z = x - 1;
  let a = c[0]!;
  const t = z + 7.5;
  for (let i = 1; i < 9; i += 1) a += c[i]! / (z + i);
  return 0.5 * Math.log(2 * Math.PI) + (z + 0.5) * Math.log(t) - t + Math.log(a);
}

/** The continued fraction of the incomplete beta function (modified Lentz), for x below its turning point. */
function betaFraction(a: number, b: number, x: number): number {
  const tiny = 1e-300;
  let c = 1;
  let d = 1 - ((a + b) * x) / (a + 1);
  d = 1 / (Math.abs(d) > tiny ? d : tiny);
  let value = d;
  for (let m = 1; m < BETA_TERMS; m += 1) {
    let step = 1;
    for (const numerator of [
      (m * (b - m) * x) / ((a + 2 * m - 1) * (a + 2 * m)),
      (-(a + m) * (a + b + m) * x) / ((a + 2 * m) * (a + 2 * m + 1)),
    ]) {
      d = 1 + numerator * d;
      d = 1 / (Math.abs(d) > tiny ? d : tiny);
      c = 1 + numerator / c;
      c = Math.abs(c) > tiny ? c : tiny;
      step = d * c;
      value *= step;
    }
    if (Math.abs(step - 1) < BETA_EXACT) break;
  }
  return value;
}

/** The regularised incomplete beta function I_x(a, b). */
function incompleteBeta(a: number, b: number, x: number): number {
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const front = Math.exp(lgamma(a + b) - lgamma(a) - lgamma(b) + a * Math.log(x) + b * Math.log1p(-x));
  if (x < (a + 1) / (a + b + 2)) return (front * betaFraction(a, b, x)) / a;
  return 1 - (front * betaFraction(b, a, 1 - x)) / b;
}

/** P(|T| > t) for Student's t with `df` degrees of freedom. */
export function tTail(t: number, df: number): number {
  return incompleteBeta(df / 2, 0.5, df / (df + t * t));
}

/** The two-sided critical value of Student's t: the `c` with P(|T| > c) = alpha. Infinite below one degree of freedom. */
export function tCritical(df: number, alpha = 1 - SWEEP_LEVEL): number {
  if (df < 1 || alpha <= 0) return Infinity;
  let low = 0;
  let high = 1;
  while (tTail(high, df) > alpha) {
    low = high;
    high *= 2;
    if (high > T_CEILING) return Infinity;
  }
  for (let i = 0; i < BISECTIONS; i += 1) {
    const middle = (low + high) / 2;
    if (tTail(middle, df) > alpha) low = middle;
    else high = middle;
  }
  return high;
}

export interface SweepReading {
  n: number;
  mean: number;
  /** The sample standard deviation; null for one value. */
  sd: number | null;
  min: number;
  max: number;
}

/** n, mean, sample standard deviation (null for one value), min, max (Python `stats`). */
export function sweepStats(values: readonly number[]): SweepReading {
  const n = values.length;
  const mean = values.reduce((a, b) => a + b, 0) / n;
  const sd = n > 1 ? Math.sqrt(values.reduce((acc, v) => acc + (v - mean) ** 2, 0) / (n - 1)) : null;
  return { n, mean, sd, min: Math.min(...values), max: Math.max(...values) };
}

/** Per reading, its statistics over the runs that have a finite number for it, by name. */
export function summarise(flats: readonly Readonly<Record<string, unknown>>[]): Record<string, SweepReading> {
  const readings = new Map<string, number[]>();
  for (const flat of flats)
    for (const [name, value] of Object.entries(flat))
      if (typeof value === "number" && Number.isFinite(value))
        readings.set(name, [...(readings.get(name) ?? []), value]);
  return Object.fromEntries(
    [...readings.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([name, v]) => [name, sweepStats(v)]),
  );
}

/** A side's variance, when it has enough seeds for one. */
function variance(side: SweepReading): number | null {
  if (side.sd === null || side.n < MIN_SEEDS) return null;
  return side.sd ** 2;
}

/** What |mean(b) − mean(a)| must exceed to be more than seed noise at level alpha; null when neither side has a spread. */
export function margin(a: SweepReading, b: SweepReading, alpha = 1 - SWEEP_LEVEL): number | null {
  const varA = variance(a);
  const varB = variance(b);
  if (varA === null && varB === null) return null;
  if (varA !== null && varB !== null) {
    const se2 = varA / a.n + varB / b.n;
    if (se2 <= 0) return 0;
    const df = se2 ** 2 / ((varA / a.n) ** 2 / (a.n - 1) + (varB / b.n) ** 2 / (b.n - 1));
    return tCritical(df, alpha) * Math.sqrt(se2);
  }
  // One side is a single run (or too few seeds): where one more run of the other would land.
  const many = varA !== null ? a : b;
  const v = (varA ?? varB)!;
  return tCritical(many.n - 1, alpha) * Math.sqrt(v * (1 + 1 / many.n));
}

export interface SweepComparisonRow {
  reading: string;
  a: number | null;
  b: number | null;
  delta: number | null;
  margin: number | null;
  verdict: SweepVerdict;
}

/**
 * Every reading either side has, with its verdict. `level` is for the comparison as a whole: it is shared out over
 * the readings that can be judged, so each is held to a stricter margin the more of them there are.
 */
export function compareSweeps(
  a: Readonly<Record<string, SweepReading>>,
  b: Readonly<Record<string, SweepReading>>,
  level = SWEEP_LEVEL,
): SweepComparisonRow[] {
  const names = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort((x, y) => (x < y ? -1 : x > y ? 1 : 0));
  const judged = names.filter((name) => a[name] && b[name] && margin(a[name], b[name]) !== null);
  const alpha = (1 - level) / Math.max(judged.length, 1);
  return names.map((name) => {
    const left = a[name];
    const right = b[name];
    const row: SweepComparisonRow = {
      reading: name,
      a: left ? left.mean : null,
      b: right ? right.mean : null,
      delta: null,
      margin: null,
      verdict: UNKNOWN,
    };
    if (left && right) {
      row.delta = right.mean - left.mean;
      row.margin = margin(left, right, alpha);
      if (row.margin !== null) row.verdict = Math.abs(row.delta) > Math.max(row.margin, EQUAL) ? MOVED : WITHIN;
    }
    return row;
  });
}
