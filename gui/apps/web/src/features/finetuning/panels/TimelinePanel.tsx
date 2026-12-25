import { useMemo, useState } from "react";

import type { WorkerTimeline } from "@contracts/finetuning";

import { ChartFrame } from "@/components/ChartFrame";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/cn";

import { TIMELINE_METRICS, timelineChart, type TimelineMetric } from "../lib/charts";
import { HEADER_CONTROL } from "./States";

const CONCEPT: Partial<Record<TimelineMetric, string>> = {
  tokens: "ft:tokens-per-second",
  kv_cache: "ft:kv-cache",
  gpu_utilisation: "ft:gpu",
  gpu_memory_used_mib: "ft:gpu",
};

/** What each worker's sampling process read over time: one reading a line, chosen from a list. */
export function TimelinePanel({ timelines }: { timelines: readonly WorkerTimeline[] }) {
  const available = useMemo(
    () =>
      TIMELINE_METRICS.filter(({ key }) =>
        timelines.some((timeline) =>
          timeline.points.some((point) => (key === "tokens" ? point.generation_tokens : point[key]) !== null),
        ),
      ),
    [timelines],
  );
  const [metric, setMetric] = useState<TimelineMetric>("tokens");
  const shown = available.find((m) => m.key === metric) ?? available[0];
  const chart = useMemo(() => timelineChart(timelines, shown?.key ?? "tokens"), [timelines, shown]);
  return (
    <ChartFrame
      title={`${shown?.label ?? "Readings"} over time`}
      concept={shown ? CONCEPT[shown.key] : undefined}
      description={
        shown?.key === "tokens"
          ? "Tokens the server generated between two consecutive readings, a line a worker."
          : `${shown?.unit ?? ""} at each reading, a line a worker.`
      }
      option={chart.option}
      data={chart.data}
      height={300}
      empty={{
        when: !available.length,
        message:
          "No process sampled the server in this job: serving.telemetry_sample_seconds was 0, or no reading answered.",
      }}
      actions={
        available.length > 1 ? (
          <Select value={shown?.key} onValueChange={(value) => setMetric(value as TimelineMetric)}>
            <SelectTrigger aria-label="Reading to draw" className={cn(HEADER_CONTROL, "sm:w-56")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {available.map((option) => (
                <SelectItem key={option.key} value={option.key}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : undefined
      }
    />
  );
}
