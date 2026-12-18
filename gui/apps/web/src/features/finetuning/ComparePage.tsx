/**
 * /fine-tuning/$engine/compare?keys=: two to twelve adapters side by side. Their loss curves on
 * one chart, their fits and what they wrote in one table (each value against the first
 * adapter's), the settings that differ between the launches that trained them, and each
 * adapter's last loss against the share of its records that were accepted.
 */
import { getRouteApi, Link } from "@tanstack/react-router";
import { ArrowDown, ArrowLeft, ArrowUp } from "lucide-react";
import { useMemo } from "react";

import { Callout } from "@/components/Callout";
import { ChartFrame } from "@/components/ChartFrame";
import { EmptyState } from "@/components/EmptyState";
import { InfoHint } from "@/components/InfoHint";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAdapters } from "@/lib/api";
import { cn } from "@/lib/cn";
import { formatCount, formatDuration, formatFixed, MISSING } from "@/lib/format";

import { lossVsValidChart, stepsChart } from "./lib/charts";
import { comparability, comparedAdapters, comparedRows, deltaOf, type ComparedAdapter } from "./lib/compare";
import { fmtLoss, fmtParameters, fmtRate, fmtShare, shortModel, shortVersion, stoppedByLabel } from "./lib/format";
import { LossPanel } from "./panels/LossPanel";
import { SettingsDiff } from "./panels/SettingsDiff";
import { BytesNote, EYEBROW, Loading, Unavailable } from "./panels/States";
import { COMPARE_MIN } from "./route";

const route = getRouteApi("/fine-tuning/$engine/compare");

const FORMATS = {
  count: (v: number | null) => (v === null ? MISSING : formatCount(v)),
  share: fmtShare,
  loss: fmtLoss,
  seconds: (v: number | null) => formatDuration(v),
  parameters: fmtParameters,
  rate: (v: number | null) => fmtRate(v, ""),
  fixed: (v: number | null) => (v === null ? MISSING : formatFixed(v, 2)),
};

/** The facts with no "better": what each adapter is, as text. */
const TEXT_ROWS: { label: string; concept?: string; read: (adapter: ComparedAdapter) => string }[] = [
  { label: "Base model", concept: "ft:model-card", read: (a) => shortModel(a.fit.model_uri) },
  { label: "GPU profile", read: (a) => a.fit.gpu_profile ?? MISSING },
  { label: "Method", concept: "ft:method", read: (a) => a.fit.adapter_method ?? MISSING },
  { label: "Stopped by", concept: "ft:stopped-by", read: (a) => stoppedByLabel(a.fit.stopped_by) },
  { label: "Precision", read: (a) => a.fit.precision ?? MISSING },
  {
    label: "Trained on generator",
    read: (a) => shortVersion(a.fit.trained_generator_version ?? a.fit.generator_version),
  },
];

function Delta({
  value,
  base,
  better,
}: {
  value: number | null;
  base: number | null;
  better: "higher" | "lower" | null;
}) {
  const delta = deltaOf(value, base, better);
  if (!delta || delta.sign === "same") return null;
  const Icon = delta.sign === "up" ? ArrowUp : ArrowDown;
  return (
    <span
      className={cn(
        "ml-1 inline-flex items-center text-xs",
        delta.good === null ? "text-text-3" : delta.good ? "text-status-good-text" : "text-status-critical-text",
      )}
    >
      <Icon aria-hidden="true" className="size-3" />
      <span className="sr-only">
        {delta.sign === "up" ? "higher" : "lower"} than the first
        {delta.good === null ? "" : delta.good ? ", which is better" : ", which is worse"}
      </span>
    </span>
  );
}

export function ComparePage() {
  const { engine } = route.useParams();
  const { keys = [] } = route.useSearch();
  const query = useAdapters(keys);
  const adapters = useMemo(() => comparedAdapters(query.data?.data ?? []), [query.data]);
  const rows = useMemo(() => comparedRows(adapters, FORMATS), [adapters]);
  const notes = useMemo(() => comparability(adapters), [adapters]);
  const series = useMemo(
    () => adapters.map((adapter) => ({ name: adapter.label, points: adapter.fit.curve })),
    [adapters],
  );
  const steps = useMemo(
    () =>
      stepsChart(
        adapters.map((adapter) => ({
          label: adapter.label,
          done: adapter.fit.optimizer_steps,
          planned: adapter.fit.planned_steps,
        })),
      ),
    [adapters],
  );
  const scatter = useMemo(
    () =>
      lossVsValidChart(
        adapters.map((adapter) => ({
          name: adapter.label,
          loss: adapter.fit.loss_last,
          validShare: adapter.rates?.validShare ?? null,
        })),
      ),
    [adapters],
  );

  const back = (
    <Button asChild variant="secondary">
      <Link to="/fine-tuning/$engine" params={{ engine }} search={{ pick: keys.length ? [...keys] : undefined }}>
        <ArrowLeft aria-hidden="true" />
        Change the selection
      </Link>
    </Button>
  );
  if (keys.length < COMPARE_MIN)
    return (
      <div className="flex flex-col gap-6">
        <PageHeader eyebrow={`${EYEBROW} · ${engine}`} title="Compare adapters" />
        <EmptyState
          title="Pick at least two adapters"
          description="Tick two to twelve adapters in the list, then choose Compare."
          action={back}
        />
      </div>
    );
  if (query.isPending) return <Loading title="Compare adapters" description="Loading the adapters' rows…" />;
  if (query.error || !query.data)
    return (
      <Unavailable
        title="Compare adapters"
        heading="The adapters could not be loaded"
        description={String(query.error?.message ?? "Unknown error")}
        back={{ engine }}
      />
    );
  const withoutRows = keys.filter((key) => !adapters.some((adapter) => adapter.key === key));
  const first = adapters[0];
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        eyebrow={`${EYEBROW} · ${engine}`}
        title={`Compare ${adapters.length} adapters`}
        concept="ft:overview"
        description="Each adapter is described by the fit that trained it and by what it wrote when served. Values are read against the first adapter's."
        actions={back}
      />
      {withoutRows.length ? (
        <Callout tone="warn" title="Some keys have no row">
          No row of adapter_fits names {withoutRows.join(", ")}: {withoutRows.length === 1 ? "it is" : "they are"} left
          out.
        </Callout>
      ) : null}
      {notes.length ? (
        <Callout tone="info" title="Read these differences with care">
          <ul className="grid gap-1">
            {notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </Callout>
      ) : null}
      {adapters.length < COMPARE_MIN || !first ? (
        <EmptyState
          title="Fewer than two of these adapters exist"
          description="Pick others from the list."
          action={back}
        />
      ) : (
        <>
          <LossPanel
            series={series}
            title="Loss curves"
            description="One line a fit. By step, curves of fits that planned different numbers of steps end at different places."
            height={360}
          />
          <TableContainer aria-label="Fits compared">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Reading</TableHead>
                  {adapters.map((adapter) => (
                    <TableHead key={adapter.key} className="text-right">
                      <Link
                        to="/fine-tuning/$engine/adapters/$adapterKey"
                        params={{ engine, adapterKey: adapter.key }}
                        className="text-link underline-offset-4 hover:underline"
                      >
                        {adapter.label}
                      </Link>
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {TEXT_ROWS.map((row) => (
                  <TableRow key={row.label}>
                    <TableCell>
                      <span className="inline-flex items-center gap-1">
                        {row.label}
                        {row.concept ? <InfoHint concept={row.concept} /> : null}
                      </span>
                    </TableCell>
                    {adapters.map((adapter) => (
                      <TableCell key={adapter.key} className="text-right">
                        {row.read(adapter)}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
                {rows.map((row) => (
                  <TableRow key={row.label}>
                    <TableCell>
                      <span className="inline-flex items-center gap-1">
                        {row.label}
                        {row.concept ? <InfoHint concept={row.concept} /> : null}
                      </span>
                    </TableCell>
                    {row.values.map((value, i) => (
                      <TableCell key={adapters[i]!.key} className="text-right tabular-nums">
                        {row.format(value)}
                        {i > 0 ? <Delta value={value} base={row.values[0] ?? null} better={row.better} /> : null}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
          <SettingsDiff
            labels={adapters.map((adapter) => adapter.label)}
            configs={adapters.map((adapter) => adapter.config)}
          />
          <div className="grid gap-4 xl:grid-cols-2">
            <ChartFrame
              title="Steps done against steps planned"
              concept="ft:steps-share"
              description="A bar short of 100 % is a fit the time cap ended."
              option={steps.option}
              data={steps.data}
              height={Math.max(200, 70 + steps.data.length * 30)}
            />
            <ChartFrame
              title="Last loss against valid share"
              concept="ft:valid-share"
              description="Each adapter's last training loss and the share of its records the engine accepted when it was served."
              option={scatter.option}
              data={scatter.data}
              height={Math.max(260, 70 + steps.data.length * 30)}
              empty={{
                when: scatter.data.length === 0,
                message: "None of these adapters has a serving row yet, so there is no valid share to plot.",
              }}
            />
          </div>
        </>
      )}
      <BytesNote bytes={[query.data.bytesEstimate]} />
    </div>
  );
}
