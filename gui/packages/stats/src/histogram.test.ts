import { describe, expect, it } from "vitest";

import {
  bucketBars,
  bucketQuantile,
  histogramMean,
  quantileBucket,
  quantileIsFloor,
  type CumulativeBucket,
} from "./histogram";

/** 100 requests: 10 within 0.1 s, 60 within 0.5 s, 90 within 1 s, all within 5 s. */
const BUCKETS: CumulativeBucket[] = [
  { le: 0.1, count: 10 },
  { le: 0.5, count: 60 },
  { le: 1, count: 90 },
  { le: 5, count: 100 },
  { le: null, count: 100 },
];

describe("reading a cumulative histogram", () => {
  it("interpolates a quantile linearly inside the bucket it falls in", () => {
    // The median is the 50th request: 40 into the 50 that fell between 0.1 s and 0.5 s.
    expect(bucketQuantile(BUCKETS, 0.5)).toBeCloseTo(0.1 + 0.4 * (40 / 50), 12);
    // p90 is the last request of the bucket that ends at 1 s.
    expect(bucketQuantile(BUCKETS, 0.9)).toBeCloseTo(1, 12);
    expect(bucketQuantile(BUCKETS, 0.95)).toBeCloseTo(1 + 4 * 0.5, 12);
  });

  it("names the bucket a quantile was read in", () => {
    expect(quantileBucket(BUCKETS, 0.5)).toEqual({ lower: 0.1, upper: 0.5 });
    expect(quantileBucket(BUCKETS, 0.95)).toEqual({ lower: 1, upper: 5 });
    expect(quantileBucket(BUCKETS, 0.05)).toEqual({ lower: 0, upper: 0.1 });
    // Beyond the highest finite bound there is no upper bound to name.
    expect(
      quantileBucket(
        [
          { le: 1, count: 90 },
          { le: null, count: 100 },
        ],
        0.99,
      ),
    ).toEqual({ lower: 1, upper: null });
    expect(quantileBucket([], 0.5)).toBeNull();
  });

  it("takes the bound of an empty bucket as the lower edge of the one above it", () => {
    // Nothing at or under 0.02 s, everything within 0.04 s: the median is between the two bounds,
    // not between zero and 0.04 s.
    const edged: CumulativeBucket[] = [
      { le: 0.02, count: 0 },
      { le: 0.04, count: 10 },
      { le: null, count: 10 },
    ];
    expect(bucketQuantile(edged, 0.5)).toBeCloseTo(0.03, 12);
    expect(quantileBucket(edged, 0.5)).toEqual({ lower: 0.02, upper: 0.04 });
  });

  it("reads the first bucket from zero", () => {
    expect(bucketQuantile(BUCKETS, 0.05)).toBeCloseTo(0.05, 12);
    expect(bucketQuantile(BUCKETS, 0)).toBe(0);
  });

  it("answers the highest finite bound, and says it is a floor, beyond it", () => {
    const tail: CumulativeBucket[] = [
      { le: 1, count: 90 },
      { le: null, count: 100 },
    ];
    expect(bucketQuantile(tail, 0.99)).toBe(1);
    expect(quantileIsFloor(tail, 0.99)).toBe(true);
    expect(quantileIsFloor(tail, 0.5)).toBe(false);
    expect(quantileIsFloor(BUCKETS, 0.99)).toBe(false);
  });

  it("has no quantile without an observation, or outside 0 to 1", () => {
    expect(bucketQuantile([], 0.5)).toBeNull();
    expect(bucketQuantile([{ le: 1, count: 0 }], 0.5)).toBeNull();
    expect(bucketQuantile(BUCKETS, 1.5)).toBeNull();
    expect(quantileIsFloor([], 0.5)).toBe(false);
  });

  it("takes buckets in any order and never lets a count go down", () => {
    const shuffled = [BUCKETS[3]!, BUCKETS[0]!, BUCKETS[4]!, BUCKETS[2]!, BUCKETS[1]!];
    expect(bucketQuantile(shuffled, 0.5)).toBeCloseTo(bucketQuantile(BUCKETS, 0.5)!, 12);
    // A bound that a row did not name reads lower than its neighbour: it is lifted to it.
    const gap: CumulativeBucket[] = [
      { le: 0.1, count: 10 },
      { le: 0.5, count: 0 },
      { le: 1, count: 20 },
    ];
    expect(bucketBars(gap).map((bar) => bar.count)).toEqual([10, 0, 10]);
  });

  it("gives each bucket's own observations as bars", () => {
    expect(bucketBars(BUCKETS)).toEqual([
      { lower: 0, upper: 0.1, count: 10 },
      { lower: 0.1, upper: 0.5, count: 50 },
      { lower: 0.5, upper: 1, count: 30 },
      { lower: 1, upper: 5, count: 10 },
      { lower: 5, upper: null, count: 0 },
    ]);
  });

  it("reads the mean from the histogram's own sum", () => {
    expect(histogramMean({ sum: 42, count: 100 })).toBeCloseTo(0.42, 12);
    expect(histogramMean({ sum: 0, count: 0 })).toBeNull();
  });
});
