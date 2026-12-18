import type { AdapterFit } from "@contracts/finetuning";
import { fittedOnProfileCard, ratio, stepsShare } from "@contracts/finetuning";

import { Callout } from "@/components/Callout";
import { formatCount, formatDuration, formatFixed, MISSING } from "@/lib/format";

import { fmtLoss, fmtRate, fmtShare } from "../lib/format";
import { memoryShare } from "../lib/inventory";
import { fitCardGib } from "../lib/models";
import { Facts, type Fact } from "./Facts";
import { StoppedByPill } from "./OutcomePill";

/**
 * Tokens the fit trained on a second: the records it saw (its share of the planned steps of
 * `fit_records`) times the mean tokens of a record, over its seconds. Null when a factor is unknown.
 */
export function trainingTokensPerSecond(fit: AdapterFit): number | null {
  const share = stepsShare(fit);
  if (share === null || fit.fit_records === null || fit.tokens_per_record_mean === null) return null;
  return ratio(share * fit.fit_records * fit.tokens_per_record_mean, fit.fit_seconds);
}

/** How one fit went: what ended it, how far it got, what it cost, where its loss went. */
export function FitFacts({ fit }: { fit: AdapterFit }) {
  const share = stepsShare(fit);
  const memory = memoryShare(fit.peak_memory_gb, fitCardGib(fit));
  // A fit on a development machine did not run on the profile's card: its memory is no share of it.
  const offCard = fit.device !== null && !fittedOnProfileCard(fit);
  const stepSeconds = ratio(fit.fit_seconds ?? 0, fit.optimizer_steps);
  const facts: Fact[] = [
    { label: "Stopped by", value: <StoppedByPill stoppedBy={fit.stopped_by} size="sm" />, concept: "ft:stopped-by" },
    {
      label: "Steps",
      concept: "ft:steps-share",
      value:
        fit.optimizer_steps !== null
          ? `${formatCount(fit.optimizer_steps)} of ${fit.planned_steps !== null ? formatCount(fit.planned_steps) : MISSING} planned (${fmtShare(share)})`
          : MISSING,
    },
    {
      label: "Fit time",
      concept: "ft:fit-seconds",
      value:
        fit.fit_seconds !== null
          ? `${formatDuration(fit.fit_seconds)}${fit.fit_seconds_cap !== null ? ` of a ${formatDuration(fit.fit_seconds_cap)} cap` : ""}`
          : MISSING,
    },
    { label: "Seconds a step", value: stepSeconds !== null ? `${formatFixed(stepSeconds, 2)} s` : MISSING },
    { label: "Training throughput", value: fmtRate(trainingTokensPerSecond(fit), "tokens/s") },
    {
      label: "Loss: first → last",
      concept: "ft:loss",
      value: `${fmtLoss(fit.loss_first)} → ${fmtLoss(fit.loss_last)}${fit.loss_min !== null ? ` (lowest ${fmtLoss(fit.loss_min)})` : ""}`,
    },
    {
      label: "Peak memory",
      concept: "ft:peak-memory",
      value:
        fit.peak_memory_gb !== null
          ? `${formatFixed(fit.peak_memory_gb, 2)} GB${memory !== null ? ` · ${fmtShare(memory)} of the ${fit.gpu_profile} card` : offCard ? ` on ${fit.device}, not on a ${fit.gpu_profile ?? "GPU"} card` : ""}`
          : MISSING,
    },
    {
      label: "Records",
      value:
        fit.fit_records !== null
          ? `${formatCount(fit.fit_records)} in ${fit.fit_examples !== null ? formatCount(fit.fit_examples) : MISSING} examples, from ${fit.fit_rows !== null ? formatCount(fit.fit_rows) : MISSING} reference rows`
          : MISSING,
    },
    { label: "Records per example", value: fit.records_per_example ?? MISSING, concept: "ft:records-per-example" },
    {
      label: "Tokens a record",
      value:
        fit.tokens_per_record_mean !== null
          ? `${formatFixed(fit.tokens_per_record_mean, 0)} mean · ${fit.tokens_per_record_max ?? MISSING} longest`
          : MISSING,
    },
    {
      label: "Completion budget",
      value: fit.max_tokens !== null ? `${formatCount(fit.max_tokens)} tokens a completion` : MISSING,
    },
    { label: "Precision", value: fit.precision ?? MISSING },
  ];
  return (
    <Facts title="Fit" description="The fit's own report, from the manifest it left beside the adapter." facts={facts}>
      {fit.fit_status === "failed" ? (
        <Callout tone="danger" title="The fit failed">
          {fit.fit_reason ?? "The trainer gave no reason."}
        </Callout>
      ) : null}
      {fit.telemetry_error ? (
        <Callout tone="warn" title="Part of this row could not be read">
          The job could not read every file of the adapter: <span className="font-mono">{fit.telemetry_error}</span>.
          The columns those files answer are empty.
        </Callout>
      ) : null}
    </Facts>
  );
}
