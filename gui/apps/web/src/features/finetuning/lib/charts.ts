/**
 * Chart builders for the FINE-TUNING tab. Each returns the ECharts option and the rows behind it
 * (ChartFrame's "View data" table): a chart never shows a number its table does not.
 *
 * Colours are left to ChartFrame's theme (`--chart-1..8` in series order); a series is named for
 * what it is, so the legend and the table agree.
 */
import type { EChartsOption } from "echarts";

import type { FitPoint, LatencyHistogram, ServingRunSummary, WorkerTimeline } from "@contracts/finetuning";

import { formatCount, formatFixed } from "@/lib/format";

import { fmtLatency, fmtLoss, fmtShare, GB_PER_GIB, shortTable } from "./format";
import { latencyBars } from "./latency";
import { runRates, tokenRates } from "./throughput";

export interface Chart {
  option: EChartsOption;
  data: Array<Record<string, unknown>>;
}

const GRID = { left: 8, right: 16, top: 28, bottom: 8, containLabel: true };
/** The same, with room under the plot for the horizontal axis's name (it is drawn outside the grid). */
const GRID_NAMED = { ...GRID, bottom: 28 };

export type CurveAxis = "step" | "seconds";

export interface CurveSeries {
  name: string;
  points: readonly FitPoint[];
  /** Steps the fit planned; with one curve by step, the axis runs to it, so a cut fit shows what it did not run. */
  planned?: number | null;
  /** The cap in seconds; with one curve by time, a line marks it. */
  cap?: number | null;
}

/** Loss by step or by seconds, one line a fit. */
export function lossChart(series: readonly CurveSeries[], axis: CurveAxis): Chart {
  const single = series.length === 1 ? series[0]! : null;
  const last = single?.points[single.points.length - 1];
  const planned = single?.planned ?? null;
  // The steps a cut fit planned and did not run, by step: where the axis ends and the shading starts.
  const unrun =
    axis === "step" && planned !== null && last !== undefined && last.step < planned
      ? { from: last.step, to: planned }
      : null;
  const data = series.flatMap((s) =>
    s.points.map((point) => ({
      fit: s.name,
      step: point.step,
      seconds: point.seconds,
      loss: point.loss,
      learning_rate: point.learning_rate,
      memory_gb: point.memory_gb,
    })),
  );
  const option: EChartsOption = {
    grid: GRID_NAMED,
    legend: series.length > 1 ? { type: "scroll", top: 0 } : undefined,
    tooltip: {
      trigger: "axis",
      valueFormatter: (value) => fmtLoss(typeof value === "number" ? value : null),
    },
    xAxis: {
      type: "value",
      name: axis === "step" ? "optimizer step" : "seconds",
      nameLocation: "middle",
      nameGap: 26,
      min: 0,
      max: unrun?.to,
      // The planned step is the axis's last label: the tick beside it gives way.
      axisLabel: { hideOverlap: true },
    },
    yAxis: { type: "value", name: "training loss", scale: true },
    series: series.map((s, index) => ({
      type: "line" as const,
      name: s.name,
      showSymbol: false,
      connectNulls: false,
      data: s.points
        .filter((point) => point.loss !== null && (axis === "step" || point.seconds !== null))
        .map((point) => [axis === "step" ? point.step : point.seconds, point.loss]),
      ...(index === 0 && single
        ? {
            markLine:
              axis === "seconds" && single.cap
                ? {
                    symbol: "none",
                    label: { formatter: "time cap", position: "insideEndTop" as const },
                    data: [{ xAxis: single.cap }],
                  }
                : undefined,
            markArea: unrun
              ? {
                  silent: true,
                  itemStyle: { opacity: 0.12 },
                  label: { show: true, formatter: "not run: the time cap ended the fit", position: "inside" as const },
                  data: [[{ xAxis: unrun.from }, { xAxis: unrun.to }]],
                }
              : undefined,
          }
        : {}),
    })),
  };
  return { option, data };
}

/** Peak memory the trainer measured at each point of one fit, in GB, against the card's (given in GiB). */
export function memoryChart(points: readonly FitPoint[], gpuGib: number | null): Chart {
  const gpuGb = gpuGib !== null ? Math.round(gpuGib * GB_PER_GIB * 100) / 100 : null;
  const data = points
    .filter((point) => point.memory_gb !== null)
    .map((point) => ({ step: point.step, memory_gb: point.memory_gb }));
  return {
    data,
    option: {
      grid: GRID_NAMED,
      tooltip: { trigger: "axis", valueFormatter: (value) => `${formatFixed(Number(value), 2)} GB` },
      xAxis: { type: "value", name: "optimizer step", nameLocation: "middle", nameGap: 26, min: 0 },
      yAxis: { type: "value", name: "GB", min: 0, max: gpuGb ?? undefined },
      series: [
        {
          type: "line",
          name: "peak memory",
          showSymbol: false,
          step: "end",
          encode: { x: "step", y: "memory_gb" },
          markLine: gpuGb
            ? {
                symbol: "none",
                label: { formatter: "the GPU's memory", position: "insideEndTop" },
                data: [{ yAxis: gpuGb }],
              }
            : undefined,
        },
      ],
    },
  };
}

export interface StepsRow {
  /** What the bar is: an adapter's table and short key. */
  label: string;
  done: number | null;
  planned: number | null;
}

/** Steps done as a share of the steps planned, one bar a fit, the plan at 100 %. */
export function stepsChart(rows: readonly StepsRow[]): Chart {
  const data = rows.map((row) => ({
    fit: row.label,
    steps_done: row.done,
    steps_planned: row.planned,
    share:
      row.done !== null && row.planned !== null && row.planned > 0
        ? Math.round(Math.min(1, row.done / row.planned) * 1000) / 10
        : null,
  }));
  return {
    data,
    option: {
      grid: { ...GRID_NAMED, right: 48 },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        valueFormatter: (value) => (typeof value === "number" ? `${formatFixed(value, 1)} %` : "—"),
      },
      xAxis: { type: "value", min: 0, max: 100, name: "% of planned steps", nameLocation: "middle", nameGap: 26 },
      yAxis: { type: "category", inverse: true, axisLabel: { width: 180, overflow: "truncate" } },
      series: [
        {
          type: "bar",
          name: "steps done",
          encode: { x: "share", y: "fit" },
          barMaxWidth: 18,
          label: {
            show: true,
            position: "right",
            formatter: (p) => {
              const { share } = p.value as { share?: number | null };
              return typeof share === "number" ? `${share} %` : "—";
            },
          },
          markLine: {
            symbol: "none",
            // The category axis is inverted, so the line's start is its top.
            label: { formatter: "planned", position: "start", distance: 6 },
            data: [{ xAxis: 100 }],
          },
        },
      ],
    },
  };
}

/** One latency histogram as bars: requests (or tokens) per bucket. */
export function latencyChart(histogram: LatencyHistogram | undefined, unit: string): Chart {
  const data = latencyBars(histogram).map((bar) => ({ bucket: bar.bucket, [unit]: bar.requests }));
  return {
    data,
    option: {
      grid: GRID,
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, valueFormatter: (v) => formatCount(Number(v)) },
      xAxis: { type: "category", axisLabel: { interval: 0, rotate: 40 } },
      yAxis: { type: "value", name: unit, minInterval: 1 },
      series: [{ type: "bar", name: unit, encode: { x: "bucket", y: unit }, barCategoryGap: "12%" }],
    },
  };
}

export const TIMELINE_METRICS = [
  { key: "tokens", label: "Tokens per second", unit: "tokens/s" },
  { key: "kv_cache", label: "KV cache in use", unit: "share" },
  { key: "running", label: "Requests decoding", unit: "requests" },
  { key: "waiting", label: "Requests waiting", unit: "requests" },
  { key: "gpu_utilisation", label: "GPU utilisation", unit: "%" },
  { key: "gpu_memory_used_mib", label: "GPU memory in use", unit: "MiB" },
] as const;
export type TimelineMetric = (typeof TIMELINE_METRICS)[number]["key"];

/** One reading over time, a line a worker. `tokens` is the rate between consecutive readings. */
export function timelineChart(timelines: readonly WorkerTimeline[], metric: TimelineMetric): Chart {
  const perWorker = timelines.map((timeline) => {
    const points =
      metric === "tokens"
        ? tokenRates(timeline.points).map((p) => [p.t * 1000, Math.round(p.tokensPerSecond)] as const)
        : timeline.points
            .filter((p) => p.t !== null && p[metric] !== null)
            .map((p) => [p.t! * 1000, p[metric]!] as const);
    return { worker: timeline.worker, points };
  });
  const data = perWorker.flatMap(({ worker, points }) =>
    points.map(([at, value]) => ({ worker, time: new Date(at).toISOString(), [metric]: value })),
  );
  const share = metric === "kv_cache";
  return {
    data,
    option: {
      grid: GRID,
      legend: perWorker.length > 1 ? { type: "scroll", top: 0 } : undefined,
      tooltip: {
        trigger: "axis",
        valueFormatter: (value) =>
          typeof value !== "number" ? "—" : share ? fmtShare(value) : formatCount(Math.round(value)),
      },
      xAxis: { type: "time" },
      yAxis: {
        type: "value",
        min: 0,
        max: share ? 1 : metric === "gpu_utilisation" ? 100 : undefined,
        // An `axisLabel: undefined` here would replace the theme's labels with none.
        ...(share ? { axisLabel: { formatter: (value: number) => `${Math.round(value * 100)} %` } } : {}),
      },
      series: perWorker.map(({ worker, points }) => ({
        type: "line" as const,
        name: worker,
        showSymbol: points.length < 3,
        data: points.map(([at, value]) => [at, value]),
      })),
    },
  };
}

/** What each table's requests became: rows accepted and records refused, beside the rows asked for. */
export function funnelChart(runs: readonly ServingRunSummary[]): Chart {
  const data = runs.map((run) => ({
    table: shortTable(run.landing_table),
    rows_requested: run.rows_requested,
    rows_valid: run.rows_valid,
    rows_rejected: run.rows_rejected,
    rows_short: run.rows_short,
    valid_share: runRates(run).validShare,
  }));
  return {
    data,
    option: {
      grid: GRID_NAMED,
      legend: { top: 0 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, valueFormatter: (v) => formatCount(Number(v)) },
      xAxis: { type: "value", name: "records", nameLocation: "middle", nameGap: 26 },
      yAxis: { type: "category", inverse: true },
      series: [
        { type: "bar", name: "valid", stack: "drawn", encode: { x: "rows_valid", y: "table" }, barMaxWidth: 22 },
        { type: "bar", name: "refused", stack: "drawn", encode: { x: "rows_rejected", y: "table" }, barMaxWidth: 22 },
      ],
    },
  };
}

/** The most frequent refusal reasons, added over the tables shown. */
export function reasonsChart(reasons: readonly { reason: string; count: number }[], top = 12): Chart {
  const totals = new Map<string, number>();
  for (const { reason, count } of reasons) totals.set(reason, (totals.get(reason) ?? 0) + count);
  const data = [...totals]
    .map(([reason, records]) => ({ reason, records }))
    .sort((a, b) => b.records - a.records || (a.reason < b.reason ? -1 : 1))
    .slice(0, top);
  return {
    data,
    option: {
      grid: GRID_NAMED,
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, valueFormatter: (v) => formatCount(Number(v)) },
      xAxis: { type: "value", name: "records refused", nameLocation: "middle", nameGap: 26, minInterval: 1 },
      yAxis: { type: "category", inverse: true, axisLabel: { width: 200, overflow: "truncate" } },
      series: [{ type: "bar", name: "records refused", encode: { x: "records", y: "reason" }, barMaxWidth: 18 }],
    },
  };
}

export interface Phase {
  label: string;
  kind: "fit" | "generation";
  /** Epoch milliseconds. */
  start: number;
  end: number;
}

/** A job's phases on one time axis, minutes from its first: each table's fit, then its generation. */
export function phasesChart(phases: readonly Phase[]): Chart {
  const origin = phases.length ? Math.min(...phases.map((phase) => phase.start)) : 0;
  const minutes = (ms: number) => Math.round(((ms - origin) / 60_000) * 10) / 10;
  const data = phases.map((phase) => ({
    phase: phase.label,
    kind: phase.kind,
    starts_at_min: minutes(phase.start),
    minutes: Math.max(0.1, Math.round(((phase.end - phase.start) / 60_000) * 10) / 10),
  }));
  const bar = (kind: Phase["kind"], name: string) => ({
    type: "bar" as const,
    name,
    stack: "phase",
    barMaxWidth: 16,
    data: data.map((row) => (row.kind === kind ? row.minutes : 0)),
  });
  return {
    data,
    option: {
      grid: GRID_NAMED,
      legend: { top: 0, data: ["fit", "generation"] },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params) => {
          const index = (Array.isArray(params) ? params[0]?.dataIndex : undefined) ?? 0;
          const row = data[index];
          return row ? `${row.phase}<br/>starts at ${row.starts_at_min} min · ${row.minutes} min` : "";
        },
      },
      xAxis: { type: "value", name: "minutes from the job's first row", nameLocation: "middle", nameGap: 26, min: 0 },
      yAxis: {
        type: "category",
        inverse: true,
        data: data.map((row) => row.phase),
        axisLabel: { width: 200, overflow: "truncate" },
      },
      series: [
        {
          // The gap before a phase starts: drawn, never seen.
          type: "bar",
          name: "starts at",
          stack: "phase",
          silent: true,
          itemStyle: { color: "transparent" },
          emphasis: { disabled: true },
          data: data.map((row) => row.starts_at_min),
        },
        bar("fit", "fit"),
        bar("generation", "generation"),
      ],
    },
  };
}

export interface ScatterPoint {
  name: string;
  loss: number | null;
  validShare: number | null;
}

/** Each adapter's last training loss against the share of its records the engine accepted. */
export function lossVsValidChart(points: readonly ScatterPoint[]): Chart {
  const data = points
    .filter((point) => point.loss !== null && point.validShare !== null)
    .map((point) => ({ adapter: point.name, loss_last: point.loss, valid_share: point.validShare }));
  return {
    data,
    option: {
      grid: GRID_NAMED,
      tooltip: {
        trigger: "item",
        formatter: (param) => {
          const row = (Array.isArray(param) ? param[0] : param)?.data as Record<string, unknown> | undefined;
          return row
            ? `${String(row.adapter)}<br/>loss ${fmtLoss(row.loss_last as number)} · valid ${fmtShare(row.valid_share as number)}`
            : "";
        },
      },
      xAxis: { type: "value", name: "last training loss", nameLocation: "middle", nameGap: 26, scale: true },
      yAxis: {
        type: "value",
        name: "valid share",
        max: 1,
        scale: true,
        axisLabel: { formatter: (value: number) => `${Math.round(value * 100)} %` },
      },
      series: [
        {
          type: "scatter",
          name: "adapter",
          symbolSize: 12,
          encode: { x: "loss_last", y: "valid_share", itemName: "adapter" },
          label: {
            show: true,
            position: "top",
            formatter: (p) => String((p.data as Record<string, unknown>).adapter),
          },
        },
      ],
    },
  };
}

/**
 * A latency quantile as a cell. Inside a bucket with two bounds it is the interpolated value. In
 * the two buckets with one bound it is that bound and a sign, never a made-up value: `≥` for the
 * unbounded last bucket, `≤` for the lowest one, where all the histogram says is "at most this"
 * (a queue whose requests all waited under a millisecond would otherwise read as half its first
 * bound).
 */
export function quantileCell(
  seconds: number | null,
  floor: boolean,
  bucket?: { lower: number; upper: number | null } | null,
): string {
  if (seconds === null) return "—";
  if (floor) return `≥ ${fmtLatency(seconds)}`;
  if (bucket && bucket.lower === 0 && bucket.upper !== null) return `≤ ${fmtLatency(bucket.upper)}`;
  return fmtLatency(seconds);
}

/** Whether a quantile's cell is an interpolation between two bounds, so its bucket is worth showing under it. */
export const quantileIsInterpolated = (
  seconds: number | null,
  floor: boolean,
  bucket: { lower: number; upper: number | null } | null,
): boolean => seconds !== null && !floor && bucket !== null && bucket.lower > 0 && bucket.upper !== null;
