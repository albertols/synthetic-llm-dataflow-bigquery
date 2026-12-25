/** Every chart is its rows: what a chart draws is what its "View data" table lists. */
import { describe, expect, it } from "vitest";

import type { FitPoint, LatencyHistogram, WorkerTimeline } from "@contracts/finetuning";

import {
  funnelChart,
  latencyChart,
  lossChart,
  lossVsValidChart,
  memoryChart,
  phasesChart,
  quantileCell,
  quantileIsInterpolated,
  reasonsChart,
  stepsChart,
  timelineChart,
} from "../lib/charts";
import { servingRun } from "./fixtures";

const point = (step: number, loss: number | null, seconds: number | null = step * 4): FitPoint => ({
  step,
  seconds,
  loss,
  learning_rate: 1e-4,
  memory_gb: 17,
});

type Series = { data?: unknown[]; markArea?: unknown; markLine?: unknown; name?: string }[];
const seriesOf = (option: { series?: unknown }) => option.series as Series;
const axis = (option: { xAxis?: unknown }) => option.xAxis as { max?: number; name?: string };

describe("the loss curve", () => {
  const curve = [point(1, 1.9), point(200, 0.8), point(400, 0.62)];

  it("runs to the planned steps and shades what a cut fit did not run", () => {
    const { option, data } = lossChart([{ name: "orders", points: curve, planned: 1000, cap: 1800 }], "step");
    expect(axis(option).max).toBe(1000);
    expect(seriesOf(option)[0]!.data).toEqual([
      [1, 1.9],
      [200, 0.8],
      [400, 0.62],
    ]);
    expect(seriesOf(option)[0]!.markArea).toBeDefined();
    expect(data).toHaveLength(3);
    expect(data[0]).toMatchObject({ fit: "orders", step: 1, loss: 1.9 });
  });

  it("shades nothing for a fit that ran its planned steps, and marks the cap by time", () => {
    const done = lossChart([{ name: "orders", points: curve, planned: 400, cap: 1800 }], "step");
    expect(axis(done.option).max).toBeUndefined();
    expect(seriesOf(done.option)[0]!.markArea).toBeUndefined();
    const byTime = lossChart([{ name: "orders", points: curve, planned: 1000, cap: 1800 }], "seconds");
    expect(axis(byTime.option).name).toBe("seconds");
    expect(seriesOf(byTime.option)[0]!.markLine).toBeDefined();
    expect(seriesOf(byTime.option)[0]!.data![2]).toEqual([1600, 0.62]);
  });

  it("draws one line a fit and leaves out a point with no loss", () => {
    const { option, data } = lossChart(
      [
        { name: "a", points: curve },
        { name: "b", points: [point(1, 2.1), point(50, null), point(100, 1.2)] },
      ],
      "step",
    );
    expect(seriesOf(option).map((s) => s.name)).toEqual(["a", "b"]);
    expect(seriesOf(option)[1]!.data).toHaveLength(2);
    // The table keeps every point logged, the one with no loss included.
    expect(data).toHaveLength(6);
    expect(seriesOf(option)[0]!.markArea).toBeUndefined();
  });
});

describe("the other charts", () => {
  it("draws steps as a share of the plan", () => {
    const { data } = stepsChart([
      { label: "orders · aaaaaaaa", done: 400, planned: 1000 },
      { label: "users · bbbbbbbb", done: 1200, planned: 1000 },
      { label: "items · cccccccc", done: null, planned: 1000 },
    ]);
    expect(data.map((row) => row.share)).toEqual([40, 100, null]);
  });

  it("draws memory against the card's", () => {
    const { option, data } = memoryChart([point(1, 1), point(2, 1)], 22.5);
    expect(data).toEqual([
      { step: 1, memory_gb: 17 },
      { step: 2, memory_gb: 17 },
    ]);
    // The card's 22.5 GiB on the fit's GB axis.
    expect((option.yAxis as { max?: number }).max).toBe(24.16);
  });

  it("draws a latency histogram's own buckets", () => {
    const histogram: LatencyHistogram = {
      sum: 10,
      count: 10,
      buckets: [
        { le: 0.5, count: 4 },
        { le: 1, count: 10 },
        { le: null, count: 10 },
      ],
    };
    expect(latencyChart(histogram, "requests").data).toEqual([
      { bucket: "≤ 500 ms", requests: 4 },
      { bucket: "≤ 1 s", requests: 6 },
    ]);
    expect(latencyChart(undefined, "requests").data).toEqual([]);
  });

  it("draws a worker's readings over time, and tokens as a rate", () => {
    const timelines: WorkerTimeline[] = [
      {
        worker: "w1",
        points: [0, 15, 30].map((t, i) => ({
          t,
          generation_tokens: i * 30_000,
          prompt_tokens: i * 1000,
          kv_cache: 0.2 + i * 0.1,
          running: 64,
          waiting: i,
          gpu_utilisation: 98,
          gpu_memory_used_mib: 20_000,
        })),
      },
    ];
    const tokens = timelineChart(timelines, "tokens");
    expect(tokens.data.map((row) => row.tokens)).toEqual([2000, 2000]);
    const cache = timelineChart(timelines, "kv_cache");
    expect(cache.data).toHaveLength(3);
    expect((cache.option.yAxis as { max?: number }).max).toBe(1);
    expect(timelineChart([], "tokens").data).toEqual([]);
  });

  it("draws what each table's records became, and why records were refused", () => {
    const funnel = funnelChart([
      servingRun(),
      servingRun({ landing_table: "p.d.users", rows_valid: 50, rows_rejected: 50, rows_drawn: 100 }),
    ]);
    expect(funnel.data.map((row) => [row.table, row.rows_valid, row.rows_rejected])).toEqual([
      ["orders", 960, 40],
      ["users", 50, 50],
    ]);
    const reasons = reasonsChart([
      { reason: "range:amount", count: 3 },
      { reason: "no_record", count: 5 },
      { reason: "range:amount", count: 4 },
    ]);
    // Added over the tables, most frequent first.
    expect(reasons.data).toEqual([
      { reason: "range:amount", records: 7 },
      { reason: "no_record", records: 5 },
    ]);
  });

  it("lays phases on minutes from the first", () => {
    const { data } = phasesChart([
      { label: "fit · orders", kind: "fit", start: 600_000, end: 2_400_000 },
      { label: "generate · orders", kind: "generation", start: 2_520_000, end: 3_120_000 },
    ]);
    expect(data).toEqual([
      { phase: "fit · orders", kind: "fit", starts_at_min: 0, minutes: 30 },
      { phase: "generate · orders", kind: "generation", starts_at_min: 32, minutes: 10 },
    ]);
    expect(phasesChart([]).data).toEqual([]);
  });

  it("plots only the adapters that have both a loss and a valid share", () => {
    const { data } = lossVsValidChart([
      { name: "a", loss: 0.6, validShare: 0.96 },
      { name: "b", loss: 0.4, validShare: null },
    ]);
    expect(data).toEqual([{ adapter: "a", loss_last: 0.6, valid_share: 0.96 }]);
  });

  it("marks a quantile that is only a floor", () => {
    expect(quantileCell(1.25, false)).toBe("1.25 s");
    expect(quantileCell(10, true)).toBe("≥ 10.0 s");
    expect(quantileCell(null, false)).toBe("—");
    // In the lowest bucket all the histogram says is "at most its bound": 150 ms would be made up.
    expect(quantileCell(0.15, false, { lower: 0, upper: 0.3 })).toBe("≤ 300 ms");
    expect(quantileCell(0.175, false, { lower: 0.1, upper: 0.25 })).toBe("175 ms");
    expect(quantileIsInterpolated(0.175, false, { lower: 0.1, upper: 0.25 })).toBe(true);
    expect(quantileIsInterpolated(0.15, false, { lower: 0, upper: 0.3 })).toBe(false);
    expect(quantileIsInterpolated(10, true, { lower: 10, upper: null })).toBe(false);
  });
});
