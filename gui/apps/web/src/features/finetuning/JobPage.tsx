/**
 * /fine-tuning/jobs/$jobId: one job read top-down. What it did about each table's adapter, its
 * phases on one time axis, then what its model server did: each table's requests and sampling
 * tally (the client's counts), and the server's own latency histograms, queue, KV cache and GPU
 * (each worker's sampling process).
 *
 * `$jobId` is a Dataflow job id, or a launch's base run id where there is no job id (a run
 * outside Dataflow). A job that recorded no serving row says why that can be, and still shows
 * its fits.
 */
import { getRouteApi, Link } from "@tanstack/react-router";
import { Activity } from "lucide-react";
import { useCallback, useMemo } from "react";

import { stepsShare } from "@contracts/finetuning";

import { Callout } from "@/components/Callout";
import { ChartFrame } from "@/components/ChartFrame";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { StatTile } from "@/components/StatTile";
import { StatusPill } from "@/components/StatusPill";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ApiError, useFineTuningJob } from "@/lib/api";
import { formatCompact, formatCount, formatDuration, MISSING } from "@/lib/format";

import { phasesChart } from "./lib/charts";
import { fmtLoss, fmtRate, fmtShare, shortKey, shortModel, shortTable, shortVersion } from "./lib/format";
import { jobPhases, jobTotals } from "./lib/job";
import { SERVING_KNOBS } from "./lib/knobs";
import type { LatencyKey } from "./lib/latency";
import { Facts } from "./panels/Facts";
import { KeyValues } from "./panels/KeyValues";
import { LatencyPanel } from "./panels/LatencyPanel";
import { OutcomePill, StoppedByPill } from "./panels/OutcomePill";
import { RelatedKnobs } from "./panels/RelatedKnobs";
import { SamplingPanel } from "./panels/SamplingPanel";
import { ServingRunsTable } from "./panels/ServingRunsTable";
import { BytesNote, EYEBROW, Loading, TableNotes, Unavailable } from "./panels/States";
import { TimelinePanel } from "./panels/TimelinePanel";
import { WorkersTable } from "./panels/WorkersTable";

const route = getRouteApi("/fine-tuning/jobs/$jobId");

export function JobPage() {
  const { jobId } = route.useParams();
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const query = useFineTuningJob(jobId);
  const job = query.data?.data;
  const totals = useMemo(() => (job ? jobTotals(job) : null), [job]);
  const phases = useMemo(() => phasesChart(job ? jobPhases(job) : []), [job]);
  const onLatency = useCallback(
    (latency: LatencyKey) =>
      void navigate({ search: (prev) => ({ ...prev, latency }), replace: true, resetScroll: false }),
    [navigate],
  );

  const title = `Job ${jobId}`;
  if (query.isPending) return <Loading title={title} description="Loading the job's fits and serving rows…" />;
  if (query.error || !job || !totals) {
    const notFound = query.error instanceof ApiError && query.error.status === 404;
    return (
      <Unavailable
        title={title}
        heading={notFound ? "No fine-tuning record of this job" : "The job could not be loaded"}
        description={
          notFound
            ? "Neither adapter_fits nor serving_telemetry holds a row of this job. It may be a job of an engine that does not fine-tune, or one that ran before the tables existed."
            : String(query.error?.message ?? "Unknown error")
        }
      />
    );
  }

  const { serving } = job;
  const engine = job.engines[0];
  const runByRunId = new Map(job.runs.map((run) => [run.run_id, run]));
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        eyebrow={`${EYEBROW} · job`}
        title={job.job_name ?? jobId}
        concept="ft:job"
        description={
          <span>
            {totals.tables} {totals.tables === 1 ? "table" : "tables"} on{" "}
            <strong className="text-text-1">{job.model_uris.map(shortModel).join(", ") || MISSING}</strong>:{" "}
            {totals.trained} trained, {totals.reused} reused, {totals.failed} failed.
          </span>
        }
      />
      <TableNotes warnings={query.data?.warnings ?? []} />
      <section aria-label="Summary" className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-6">
        <StatTile
          label="Rows landed"
          value={totals.rowsLanded}
          format={(v) => formatCompact(v)}
          footnote={totals.rowsLanded === null ? "no validation_runs row" : `${formatCount(totals.rowsLanded)} rows`}
        />
        <StatTile
          label="Fit time"
          value={formatDuration(totals.fitSeconds)}
          concept="ft:fit-seconds"
          footnote={`${totals.trained + totals.failed} fits this job ran`}
        />
        <StatTile label="Requests" value={totals.requests} concept="ft:requests" />
        <StatTile label="Valid share" value={totals.validShare} format={fmtShare} concept="ft:valid-share" />
        <StatTile
          label="Tokens per second"
          value={totals.tokensPerSecond}
          format={(v) => fmtRate(v, "")}
          concept="ft:tokens-per-second"
          footnote={`${formatCompact(totals.completionTokens)} completion tokens`}
        />
        <StatTile
          label="Serving rows"
          value={serving.rows}
          concept="ft:serving-rows"
          footnote={serving.truncated ? "more exist than were read" : `${serving.workers.length} sampling workers`}
        />
      </section>
      <div className="grid gap-4 xl:grid-cols-3">
        <Facts
          title="Job"
          className="xl:col-span-1"
          facts={[
            { label: "Dataflow job id", value: job.job_id ?? "none (not a Dataflow run)", mono: true },
            { label: "Launch run id", value: job.launch_run_id ?? MISSING, mono: true },
            { label: "Generator", value: job.generator_versions.map(shortVersion).join(", ") || MISSING },
            { label: "Engine", value: job.engines.join(", ") || MISSING, mono: true },
          ]}
        />
        <div className="min-w-0 xl:col-span-2">
          <ChartFrame
            title="Phases"
            description="Each fit this job ran and each table's generation, in minutes from the job's first."
            option={phases.option}
            data={phases.data}
            height={Math.max(200, 80 + phases.data.length * 28)}
            empty={{
              when: phases.data.length === 0,
              message: "This job fitted nothing and recorded no serving window.",
            }}
          />
        </div>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>Adapters</CardTitle>
          <CardDescription>What this job did about each table's adapter, and what the table landed.</CardDescription>
        </CardHeader>
        <CardContent>
          <TableContainer aria-label="Adapters of the job">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Table</TableHead>
                  <TableHead>Outcome</TableHead>
                  <TableHead>Adapter</TableHead>
                  <TableHead>Fit</TableHead>
                  <TableHead className="text-right">Steps</TableHead>
                  <TableHead className="text-right">Loss</TableHead>
                  <TableHead className="text-right">Fit time</TableHead>
                  <TableHead>Run</TableHead>
                  <TableHead className="text-right">Rows landed</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {job.fits.map((fit) => {
                  const run = runByRunId.get(fit.run_id);
                  return (
                    <TableRow key={fit.run_id} data-run={fit.run_id}>
                      <TableCell className="font-medium text-text-1">{shortTable(fit.landing_table)}</TableCell>
                      <TableCell>
                        <OutcomePill outcome={fit.outcome} size="sm" />
                      </TableCell>
                      <TableCell>
                        {fit.adapter_key && fit.engine ? (
                          <Link
                            to="/fine-tuning/$engine/adapters/$adapterKey"
                            params={{ engine: fit.engine, adapterKey: fit.adapter_key }}
                            className="font-mono text-xs text-link underline-offset-4 hover:underline"
                          >
                            {shortKey(fit.adapter_key)}
                          </Link>
                        ) : (
                          MISSING
                        )}
                      </TableCell>
                      <TableCell>
                        {fit.fit_status === "fitted" ? (
                          <StoppedByPill stoppedBy={fit.stopped_by} size="sm" />
                        ) : fit.fit_reason ? (
                          <span className="text-xs text-text-2">{fit.fit_reason}</span>
                        ) : (
                          MISSING
                        )}
                      </TableCell>
                      <TableCell className="text-right whitespace-nowrap tabular-nums">
                        {fit.optimizer_steps !== null
                          ? `${formatCount(fit.optimizer_steps)} / ${fit.planned_steps !== null ? formatCount(fit.planned_steps) : MISSING} (${fmtShare(stepsShare(fit))})`
                          : MISSING}
                      </TableCell>
                      <TableCell className="text-right whitespace-nowrap tabular-nums">
                        {fit.loss_first !== null ? `${fmtLoss(fit.loss_first)} → ${fmtLoss(fit.loss_last)}` : MISSING}
                      </TableCell>
                      <TableCell className="text-right whitespace-nowrap tabular-nums">
                        {fit.outcome === "reused" ? "reused" : formatDuration(fit.fit_seconds)}
                      </TableCell>
                      <TableCell>
                        {run?.status ? (
                          <StatusPill status={run.status} size="sm" />
                        ) : (
                          <span className="text-text-3">{MISSING}</span>
                        )}
                      </TableCell>
                      <TableCell className="text-right whitespace-nowrap tabular-nums">
                        {run ? formatCount(run.valid_count) : MISSING}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        </CardContent>
      </Card>
      {serving.rows === 0 ? (
        <EmptyState
          icon={Activity}
          title="This job recorded no serving telemetry"
          description={
            <span>
              Its fits are above. No row of <span className="font-mono">serving_telemetry</span> names it: the table did
              not exist in the project when the job launched (it says so once, as{" "}
              <span className="font-mono">telemetry_table_skipped</span>), the job was cancelled before generation
              ended, or none of its tables had an adapter to generate through.
            </span>
          }
        />
      ) : (
        <>
          {serving.truncated ? (
            <Callout tone="warn" title="Not every serving row was read">
              This job wrote more rows than one request reads; the sums below are of the first{" "}
              {formatCount(serving.rows)}.
            </Callout>
          ) : null}
          <Card>
            <CardHeader>
              <CardTitle>Requests by table</CardTitle>
              <CardDescription>
                What each table's model client counted, over the table's own window: the per-table figures of the job.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <ServingRunsTable runs={serving.runs} />
            </CardContent>
          </Card>
          <SamplingPanel serving={serving} />
          <section aria-label="The model server" className="flex flex-col gap-4">
            <div>
              <h2 className="text-lg font-semibold text-text-1">The model server</h2>
              <p className="max-w-3xl text-sm text-text-2">
                Read by one process per worker, from the server's own metrics and the GPU. These are the job's workers',
                whatever the table: the server labels its series by the base model, not by adapter.
              </p>
            </div>
            {serving.workers.length ? (
              <>
                <LatencyPanel histograms={serving.histograms} selected={search.latency} onSelect={onLatency} />
                <TimelinePanel timelines={serving.timelines} />
                <WorkersTable workers={serving.workers} />
              </>
            ) : (
              <Callout tone="info" title="No process sampled the server in this job">
                The requests above were counted, but nothing read the server or the GPU:{" "}
                <span className="font-mono">serving.telemetry_sample_seconds</span> was 0, or no reading answered.
              </Callout>
            )}
          </section>
          <div className="grid gap-4 xl:grid-cols-2">
            <KeyValues
              title="The server, as its client knew it"
              description="From the first row that says: release, precision, context, extra flags, adapters listed, seconds to be ready."
              values={serving.server ?? {}}
              empty="No row described the server."
            />
            <RelatedKnobs
              title="Settings that shape sampling and serving"
              description="None of them moves an adapter's key: changing one fits nothing again."
              knobs={SERVING_KNOBS}
            />
          </div>
        </>
      )}
      {engine ? (
        <p className="text-sm">
          <Link to="/fine-tuning/$engine" params={{ engine }} className="text-link underline-offset-4 hover:underline">
            Every adapter of {engine}
          </Link>
        </p>
      ) : null}
      <BytesNote bytes={[query.data?.bytesEstimate]} />
    </div>
  );
}
