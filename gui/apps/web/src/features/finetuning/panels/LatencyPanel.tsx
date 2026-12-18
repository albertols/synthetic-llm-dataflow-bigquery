import { useMemo } from "react";

import type { LatencyHistogram } from "@contracts/finetuning";

import { ChartFrame } from "@/components/ChartFrame";
import { InfoHint } from "@/components/InfoHint";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/cn";
import { formatCount } from "@/lib/format";

import { latencyChart, quantileCell, quantileIsInterpolated } from "../lib/charts";
import { fmtLatency } from "../lib/format";
import { bucketRange, LATENCIES, latencyRows, type LatencyKey } from "../lib/latency";
import { HEADER_CONTROL } from "./States";

/**
 * The server's own latency histograms, added over the job's rows: p50, p95 and p99 read from the
 * buckets, and one histogram drawn. They are the job's workers', whatever the table.
 */
export function LatencyPanel({
  histograms,
  selected,
  onSelect,
}: {
  histograms: Partial<Record<string, LatencyHistogram>>;
  selected: LatencyKey | undefined;
  onSelect: (key: LatencyKey) => void;
}) {
  const rows = useMemo(() => latencyRows(histograms), [histograms]);
  const shown = rows.find((row) => row.key === selected) ?? rows.find((row) => row.key === "ttft") ?? rows[0];
  const unit = shown?.key === "inter_token" ? "tokens" : "requests";
  const chart = useMemo(() => latencyChart(shown ? histograms[shown.key] : undefined, unit), [histograms, shown, unit]);
  if (!rows.length) return null;
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <div className="grid content-start gap-2">
        <TableContainer aria-label="Latency quantiles">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Latency</TableHead>
                <TableHead className="text-right">Observations</TableHead>
                <TableHead className="text-right">Mean</TableHead>
                <TableHead className="text-right">
                  <span className="inline-flex items-center gap-1">
                    p50 <InfoHint concept="ft:quantile" />
                  </span>
                </TableHead>
                <TableHead className="text-right">p95</TableHead>
                <TableHead className="text-right">p99</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.key} data-state={row.key === shown?.key ? "selected" : undefined}>
                  <TableCell>
                    <span className="inline-flex items-center gap-1">
                      {row.label}
                      <InfoHint concept={row.concept} />
                    </span>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{formatCount(row.count)}</TableCell>
                  <TableCell className="text-right whitespace-nowrap tabular-nums">{fmtLatency(row.mean)}</TableCell>
                  {row.quantiles.map((quantile) => (
                    <TableCell key={quantile.q} className="text-right whitespace-nowrap tabular-nums">
                      {quantileCell(quantile.seconds, quantile.floor, quantile.bucket)}
                      {/* A quantile is no finer than the bucket it was read in: the bounds it lies between. */}
                      {quantileIsInterpolated(quantile.seconds, quantile.floor, quantile.bucket) ? (
                        <span className="block text-xs text-text-3">{bucketRange(quantile.bucket)}</span>
                      ) : null}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
        <p className="text-xs text-text-3">
          Under each quantile, the bucket of the server&apos;s histogram it was read in: the value lies between those
          two bounds. A quantile in the lowest bucket is shown as at most its bound (≤), one past the last as at least
          (≥). The mean is exact.
        </p>
      </div>
      <ChartFrame
        title={`${shown?.label ?? "Latency"}: distribution`}
        concept={shown?.concept}
        description={`${unit === "tokens" ? "Tokens" : "Requests"} per bucket of the server's histogram, every worker's rows added.`}
        option={chart.option}
        data={chart.data}
        height={300}
        actions={
          <Select value={shown?.key} onValueChange={(value) => onSelect(value as LatencyKey)}>
            <SelectTrigger aria-label="Latency to draw" className={cn(HEADER_CONTROL, "sm:w-56")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {LATENCIES.filter((latency) => rows.some((row) => row.key === latency.key)).map((latency) => (
                <SelectItem key={latency.key} value={latency.key}>
                  {latency.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
      />
    </div>
  );
}
