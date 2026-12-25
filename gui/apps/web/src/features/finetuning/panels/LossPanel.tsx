import { useMemo, useState } from "react";

import { ChartFrame } from "@/components/ChartFrame";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";

import { lossChart, type CurveAxis, type CurveSeries } from "../lib/charts";
import { fmtLoss } from "../lib/format";
import { HEADER_CONTROL } from "./States";

const COLUMNS = [
  { key: "fit", label: "Fit" },
  { key: "step", label: "Step", align: "right" as const },
  { key: "seconds", label: "Seconds", align: "right" as const },
  { key: "loss", label: "Loss", align: "right" as const, format: (v: unknown) => fmtLoss(v as number | null) },
  { key: "learning_rate", label: "Learning rate", align: "right" as const },
  { key: "memory_gb", label: "Memory (GB)", align: "right" as const },
];

/**
 * Training loss of one fit or of several, by optimizer step or by seconds. With one fit by step
 * the axis runs to the steps it planned, so a fit the time cap cut shows what it did not run.
 */
export function LossPanel({
  series,
  title = "Loss curve",
  description,
  height,
}: {
  series: readonly CurveSeries[];
  title?: string;
  description?: string;
  height?: number;
}) {
  const [axis, setAxis] = useState<CurveAxis>("step");
  const chart = useMemo(() => lossChart(series, axis), [series, axis]);
  const none = series.every((s) => s.points.length === 0);
  return (
    <ChartFrame
      title={title}
      concept="ft:loss"
      description={
        description ??
        "The loss the trainer logged, one point a step. It is the loss on the rows the model was trained on, not on held-out rows."
      }
      option={chart.option}
      data={chart.data}
      columns={COLUMNS}
      height={height ?? 320}
      empty={{
        when: none,
        message:
          "No curve was kept for this fit: the adapter was fitted before fits left their curve beside it. Its first and last loss are in the fit's facts.",
      }}
      actions={
        <ToggleGroup
          type="single"
          value={axis}
          onValueChange={(v) => v && setAxis(v as CurveAxis)}
          aria-label="Horizontal axis"
          className={HEADER_CONTROL}
        >
          <ToggleGroupItem value="step">By step</ToggleGroupItem>
          <ToggleGroupItem value="seconds">By seconds</ToggleGroupItem>
        </ToggleGroup>
      }
    />
  );
}
