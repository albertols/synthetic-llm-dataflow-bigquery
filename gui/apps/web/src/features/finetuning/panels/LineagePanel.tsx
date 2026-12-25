import { Link } from "@tanstack/react-router";

import type { AdapterDetail } from "@contracts/finetuning";
import { jobKeyOf, trainedBy } from "@contracts/finetuning";

import { InfoHint } from "@/components/InfoHint";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCount, formatDateTime, MISSING } from "@/lib/format";

import { fmtRate, fmtShare, shortVersion } from "../lib/format";
import { runRates } from "../lib/throughput";
import { OutcomePill } from "./OutcomePill";

/**
 * Every job that trained or served one adapter, oldest first: what it did, on which code and
 * configuration, what it landed, and how the adapter wrote for it.
 */
export function LineagePanel({ adapter }: { adapter: AdapterDetail }) {
  const servingByRun = new Map(adapter.serving.map((run) => [run.run_id, run]));
  const landedByRun = new Map(adapter.runs.map((run) => [run.run_id, run]));
  const trainedRecorded = adapter.fits.some((fit) => fit.outcome === "trained");
  const origin = adapter.fits.map(trainedBy).find((named) => named !== null) ?? null;
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-1">
          <CardTitle>Lineage</CardTitle>
          <InfoHint concept="ft:lineage" />
        </div>
        <CardDescription>
          {adapter.fits.length === 1 ? "One job has" : `${adapter.fits.length} jobs have`} trained or served this
          adapter.
          {trainedRecorded
            ? ""
            : origin
              ? ` None of them trained it: ${origin.job} did, and that launch's own row is not in this table.`
              : " None of them trained it: it was in the adapter store before fits were recorded, so the job that fitted it is not known."}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <TableContainer aria-label="Lineage">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Outcome</TableHead>
                <TableHead>Job</TableHead>
                <TableHead>Generator</TableHead>
                <TableHead>Config</TableHead>
                <TableHead className="text-right">Rows landed</TableHead>
                <TableHead className="text-right">Valid share</TableHead>
                <TableHead className="text-right">Tokens/s</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {adapter.fits.map((fit) => {
                const serving = servingByRun.get(fit.run_id);
                const rates = serving ? runRates(serving) : null;
                const landed = landedByRun.get(fit.run_id);
                return (
                  <TableRow key={`${fit.run_id}-${fit.created_at}`}>
                    <TableCell className="whitespace-nowrap">{formatDateTime(fit.created_at)}</TableCell>
                    <TableCell>
                      <OutcomePill outcome={fit.outcome} size="sm" />
                    </TableCell>
                    <TableCell>
                      <Link
                        to="/fine-tuning/jobs/$jobId"
                        params={{ jobId: jobKeyOf(fit) }}
                        className="font-mono text-xs text-link underline-offset-4 hover:underline"
                      >
                        {fit.job_name ?? jobKeyOf(fit)}
                      </Link>
                    </TableCell>
                    <TableCell className="whitespace-nowrap">{shortVersion(fit.generator_version)}</TableCell>
                    <TableCell className="font-mono text-xs">{fit.config_digest ?? MISSING}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {landed ? formatCount(landed.valid_count) : MISSING}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {rates ? fmtShare(rates.validShare) : MISSING}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {rates ? fmtRate(rates.tokensPerSecond, "") : MISSING}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
      </CardContent>
    </Card>
  );
}
