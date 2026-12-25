import type { ServingRunSummary } from "@contracts/finetuning";

import { InfoHint } from "@/components/InfoHint";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCount, formatDuration, MISSING } from "@/lib/format";

import { fmtLatency, fmtRate, fmtShare, shortTable } from "../lib/format";
import { runRates } from "../lib/throughput";

function Head({ label, concept, right = true }: { label: string; concept?: string; right?: boolean }) {
  return (
    <TableHead className={right ? "text-right" : undefined}>
      <span className="inline-flex items-center gap-1">
        {label}
        {concept ? <InfoHint concept={concept} /> : null}
      </span>
    </TableHead>
  );
}

/**
 * Each table's requests as its model client counted them, over the table's own window: the
 * per-table figures of a job. The server's own histograms are the worker's and are elsewhere.
 */
export function ServingRunsTable({
  runs,
  label = "Serving by table",
}: {
  runs: readonly ServingRunSummary[];
  label?: string;
}) {
  return (
    <TableContainer aria-label={label}>
      <Table>
        <TableHeader>
          <TableRow>
            <Head label="Table" right={false} />
            <Head label="Requests" concept="ft:requests" />
            <Head label="Failed" />
            <Head label="Valid share" concept="ft:valid-share" />
            <Head label="Rows valid" />
            <Head label="Tokens/s" concept="ft:tokens-per-second" />
            <Head label="Rows/s" />
            <Head label="Tokens a row" />
            <Head label="Mean request" concept="ft:request-seconds" />
            <Head label="Longest" />
            <Head label="Window" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {runs.map((run) => {
            const rates = runRates(run);
            return (
              <TableRow key={run.run_id}>
                <TableCell>
                  <span className="font-medium text-text-1">{shortTable(run.landing_table)}</span>
                  {run.guide ? <span className="ml-2 text-xs text-text-3">guide: {run.guide}</span> : null}
                </TableCell>
                <TableCell className="text-right tabular-nums">{formatCount(run.requests)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatCount(run.request_failures)}</TableCell>
                <TableCell className="text-right tabular-nums">{fmtShare(rates.validShare)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatCount(run.rows_valid)}</TableCell>
                <TableCell className="text-right tabular-nums">{fmtRate(rates.tokensPerSecond, "")}</TableCell>
                <TableCell className="text-right tabular-nums">{fmtRate(rates.rowsPerSecond, "")}</TableCell>
                <TableCell className="text-right tabular-nums">
                  {rates.tokensPerRow !== null ? formatCount(Math.round(rates.tokensPerRow)) : MISSING}
                </TableCell>
                <TableCell className="text-right tabular-nums">{fmtLatency(rates.meanRequestSeconds)}</TableCell>
                <TableCell className="text-right tabular-nums">{fmtLatency(run.request_seconds_max)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatDuration(rates.seconds)}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </TableContainer>
  );
}
