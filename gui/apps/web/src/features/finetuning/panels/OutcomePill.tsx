import { StatusPill, type StatusTone } from "@/components/StatusPill";

import { OUTCOME_LABEL, stoppedByLabel } from "../lib/format";

const OUTCOME_TONE: Record<string, StatusTone> = {
  trained: "good",
  reused: "info",
  failed: "critical",
  no_model: "neutral",
};

const OUTCOME_TITLE: Record<string, string> = {
  trained: "This job fitted the adapter.",
  reused: "This job found the adapter in the adapter store and trained nothing.",
  failed: "The fit failed: the table landed no row from the model.",
  no_model: "The table has no column for a model to write, or too few rows to fit one.",
};

/** What a job did about a table's adapter (`adapter_fits.outcome`); an unknown value is shown as text. */
export function OutcomePill({ outcome, size }: { outcome: string | null; size?: "sm" | "md" }) {
  if (!outcome) return <span className="text-text-3">—</span>;
  return (
    <StatusPill
      status={outcome}
      label={OUTCOME_LABEL[outcome] ?? outcome}
      tone={OUTCOME_TONE[outcome] ?? "neutral"}
      title={OUTCOME_TITLE[outcome]}
      size={size}
    />
  );
}

/** What ended a fit: the time cap is the reading that matters, so it is the one with a tone. */
export function StoppedByPill({ stoppedBy, size }: { stoppedBy: string | null; size?: "sm" | "md" }) {
  if (!stoppedBy) return <span className="text-text-3">—</span>;
  const cut = stoppedBy === "seconds";
  return (
    <StatusPill
      status={cut ? "cut" : "complete"}
      label={stoppedByLabel(stoppedBy)}
      tone={cut ? "warn" : "good"}
      title={
        cut
          ? "nemo.fit_seconds_cap ended the fit before it had run its planned steps."
          : "The fit ran every step it planned."
      }
      size={size}
    />
  );
}
