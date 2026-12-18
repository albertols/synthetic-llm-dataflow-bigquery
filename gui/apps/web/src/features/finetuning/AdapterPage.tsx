/**
 * /fine-tuning/$engine/adapters/$adapterKey: one adapter read top-down. Its fit (what ended it,
 * how far it got, its loss curve), its shape, the base model it sits on, then its lineage: every
 * job that trained or served it, with what the adapter wrote for each.
 *
 * The fit described is the one of the job that trained the adapter when the table holds that
 * row, else the oldest row: every row of one adapter reads the same store.
 */
import { getRouteApi, Link } from "@tanstack/react-router";
import { ArrowLeft, Gauge } from "lucide-react";
import { useMemo } from "react";

import { cutByCap, stepsShare, trainableShare, trainedBy, trainingFit } from "@contracts/finetuning";

import { Callout } from "@/components/Callout";
import { ChartFrame } from "@/components/ChartFrame";
import { PageHeader } from "@/components/PageHeader";
import { StatTile } from "@/components/StatTile";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError, useAdapters } from "@/lib/api";
import { formatCount, formatDateTime, formatDuration } from "@/lib/format";

import { memoryChart } from "./lib/charts";
import { fmtLoss, fmtShare, shortKey, shortModel, shortTable, shortVersion } from "./lib/format";
import { FIT_KNOBS } from "./lib/knobs";
import { fitCardGib } from "./lib/models";
import { addRuns, runRates } from "./lib/throughput";
import { AdapterShape } from "./panels/AdapterShape";
import { FitFacts } from "./panels/FitFacts";
import { KeyValues } from "./panels/KeyValues";
import { LineagePanel } from "./panels/LineagePanel";
import { LossPanel } from "./panels/LossPanel";
import { ModelCard } from "./panels/ModelCard";
import { OutcomePill } from "./panels/OutcomePill";
import { RelatedKnobs } from "./panels/RelatedKnobs";
import { ServingRunsTable } from "./panels/ServingRunsTable";
import { BytesNote, EYEBROW, Loading, Unavailable } from "./panels/States";

const route = getRouteApi("/fine-tuning/$engine/adapters/$adapterKey");

export function AdapterPage() {
  const { engine, adapterKey } = route.useParams();
  const query = useAdapters([adapterKey]);
  const adapter = query.data?.data[0];
  const fit = useMemo(() => (adapter ? trainingFit(adapter.fits) : null), [adapter]);
  const series = useMemo(
    () =>
      fit
        ? [
            {
              name: shortTable(fit.landing_table),
              points: fit.curve,
              planned: fit.planned_steps,
              cap: fit.fit_seconds_cap,
            },
          ]
        : [],
    [fit],
  );
  const memory = useMemo(() => memoryChart(fit?.curve ?? [], fitCardGib(fit)), [fit]);
  const served = useMemo(() => (adapter ? addRuns(adapter.serving) : null), [adapter]);

  const title = `Adapter ${shortKey(adapterKey)}`;
  if (query.isPending) return <Loading title={title} description="Loading the adapter's rows…" />;
  if (query.error || !adapter || !fit) {
    const notFound = !query.error || (query.error instanceof ApiError && query.error.status === 404);
    return (
      <Unavailable
        title={title}
        heading={notFound ? "No adapter with this key" : "The adapter could not be loaded"}
        description={
          notFound
            ? "No row of adapter_fits names this key. Check it, or pick an adapter from the list."
            : String(query.error?.message ?? "Unknown error")
        }
        back={{ engine }}
      />
    );
  }

  const table = shortTable(fit.landing_table);
  const share = stepsShare(fit);
  const trained = adapter.fits.find((row) => row.outcome === "trained");
  const origin = trainedBy(fit);
  const reuses = adapter.fits.filter((row) => row.outcome === "reused").length;
  const rates = served ? runRates(served) : null;
  const fitted = fit.fit_status === "fitted";
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        eyebrow={`${EYEBROW} · ${engine}`}
        title={`${table} · ${shortKey(adapterKey)}`}
        concept="ft:adapter"
        description={
          <span>
            The adapter of <span className="font-mono">{fit.landing_table}</span> on{" "}
            <strong className="text-text-1">{shortModel(fit.model_uri)}</strong>.{" "}
            {trained
              ? `Trained ${formatDateTime(trained.created_at)} on generator ${shortVersion(trained.generator_version)}`
              : origin
                ? `Fitted ${origin.at ? formatDateTime(origin.at) : "earlier"} by ${origin.job} on generator ${shortVersion(origin.generator_version)}; that launch's own row is not in this table`
                : "It was in the adapter store before fits were recorded"}
            {reuses ? `, and reused by ${reuses} ${reuses === 1 ? "job" : "jobs"} since.` : "."}
          </span>
        }
        actions={
          <>
            <Button asChild variant="secondary">
              <Link to="/fine-tuning/$engine" params={{ engine }}>
                <ArrowLeft aria-hidden="true" />
                All adapters
              </Link>
            </Button>
            <Button asChild variant="secondary">
              <Link to="/evaluation" search={{ tables: [table], engine: [engine] }}>
                <Gauge aria-hidden="true" />
                Evaluations of {table}
              </Link>
            </Button>
          </>
        }
      />
      {fitted && cutByCap(fit) ? (
        <Callout tone="warn" title="The time cap ended this fit">
          It ran {formatCount(fit.optimizer_steps ?? 0)} of {formatCount(fit.planned_steps ?? 0)} planned steps (
          {fmtShare(share)}) in {formatDuration(fit.fit_seconds)}: the cap of {formatDuration(fit.fit_seconds_cap)} ran
          out before it had seen every record it was given. A longer cap, a faster GPU profile or fewer records fits it
          again under a new key.
        </Callout>
      ) : null}
      <section aria-label="Summary" className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-6">
        <StatTile
          label="Outcome of its fit"
          value={fit.fit_status ?? "—"}
          footnote={<OutcomePill outcome={fit.outcome} size="sm" />}
          concept="ft:outcome"
        />
        <StatTile label="Steps share" value={share} format={fmtShare} concept="ft:steps-share" />
        <StatTile
          label="Last loss"
          value={fit.loss_last}
          format={fmtLoss}
          concept="ft:loss"
          footnote={fit.loss_first !== null ? `from ${fmtLoss(fit.loss_first)}` : undefined}
        />
        <StatTile
          label="Trainable share"
          value={trainableShare(fit)}
          format={fmtShare}
          concept="ft:trainable-share"
          footnote={fit.adapter_rank !== null ? `${fit.adapter_method ?? "lora"}, rank ${fit.adapter_rank}` : undefined}
        />
        <StatTile label="Jobs" value={adapter.fits.length} concept="ft:lineage" footnote={`${reuses} reused it`} />
        <StatTile
          label="Valid share when served"
          value={rates?.validShare ?? null}
          format={fmtShare}
          concept="ft:valid-share"
          footnote={
            served ? `${formatCount(served.rows_valid)} rows over ${adapter.serving.length} runs` : "no serving row"
          }
        />
      </section>
      <div className="grid gap-4 xl:grid-cols-3">
        <div className="min-w-0 xl:col-span-2">
          <LossPanel series={series} />
        </div>
        <ChartFrame
          title="Memory during the fit"
          concept="ft:peak-memory"
          description="The peak GPU memory the trainer had measured at each step, against the card's."
          option={memory.option}
          data={memory.data}
          height={320}
          empty={{ when: memory.data.length === 0, message: "No memory reading was kept for this fit." }}
        />
      </div>
      <div className="grid gap-4 xl:grid-cols-3">
        <FitFacts fit={fit} />
        <AdapterShape fit={fit} />
        <ModelCard fit={fit} />
      </div>
      <LineagePanel adapter={adapter} />
      <Card>
        <CardHeader>
          <CardTitle>What it wrote</CardTitle>
          <CardDescription>
            Each run that generated through this adapter: its model client's requests and its engine's tally, added over
            the run's rows.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {adapter.serving.length ? (
            <ServingRunsTable runs={adapter.serving} label="Serving by run" />
          ) : (
            <p className="text-sm text-text-3">
              No serving row names this adapter: its jobs ran before serving_telemetry existed in the project, or landed
              no bundle.
            </p>
          )}
        </CardContent>
      </Card>
      <div className="grid gap-4 xl:grid-cols-3">
        <KeyValues
          title="Trainer arguments"
          description="What the trainer was run with, as the fit recorded it."
          values={fit.training_args}
          empty="This fit recorded no trainer arguments."
        />
        <KeyValues
          title="Fitted with"
          description="The libraries of the environment that fitted the adapter."
          values={fit.library_versions}
          empty="This fit recorded no library versions."
        />
        <KeyValues
          title="Engine extras"
          description="What only this engine reports about its fit."
          values={fit.engine_extras}
          empty="The engine reported nothing more."
        />
      </div>
      <RelatedKnobs
        title="Settings that shape a fit"
        description="Each is part of the adapter's key: another value fits the table again."
        knobs={FIT_KNOBS}
      />
      <BytesNote bytes={[query.data?.bytesEstimate]} />
    </div>
  );
}
