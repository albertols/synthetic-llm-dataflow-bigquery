import { useMemo } from "react";

import type { ServingSummary } from "@contracts/finetuning";

import { ChartFrame } from "@/components/ChartFrame";

import { funnelChart, reasonsChart } from "../lib/charts";
import { fmtShare } from "../lib/format";

const FUNNEL_COLUMNS = [
  { key: "table", label: "Table" },
  { key: "rows_requested", label: "Rows asked for", align: "right" as const },
  { key: "rows_valid", label: "Valid", align: "right" as const },
  { key: "rows_rejected", label: "Refused", align: "right" as const },
  { key: "rows_short", label: "Short", align: "right" as const },
  {
    key: "valid_share",
    label: "Valid share",
    align: "right" as const,
    format: (v: unknown) => fmtShare(v as number | null),
  },
];

/** What the engine drew from the model, table by table, and why records were refused. */
export function SamplingPanel({ serving }: { serving: ServingSummary }) {
  const funnel = useMemo(() => funnelChart(serving.runs), [serving.runs]);
  const reasons = useMemo(() => reasonsChart(serving.rejection_reasons), [serving.rejection_reasons]);
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <ChartFrame
        title="Records drawn: valid and refused"
        concept="ft:valid-share"
        description="Every record the completions held, by table: accepted, or refused by a check."
        option={funnel.option}
        data={funnel.data}
        columns={FUNNEL_COLUMNS}
        height={Math.max(180, 70 + serving.runs.length * 44)}
      />
      <ChartFrame
        title="Why records were refused"
        concept="ft:rejection-reasons"
        description="The most frequent reasons, added over the job's tables."
        option={reasons.option}
        data={reasons.data}
        height={Math.max(180, 70 + Math.min(12, reasons.data.length) * 28)}
        empty={{ when: reasons.data.length === 0, message: "No record was refused." }}
      />
    </div>
  );
}
