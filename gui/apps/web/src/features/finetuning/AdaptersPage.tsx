/**
 * /fine-tuning/$engine: one engine's adapters and the jobs that trained or reused them.
 *
 * The engine's `adapter_fits` rows are loaded once (without their curves) and filtered here, so
 * every filter offers what the engine really has and a filtered view is a shareable URL. Two
 * views of the same rows: adapters (one line per adapter key, with its fit) and jobs (one line
 * per job, with what it did). Two to twelve adapters can be picked for compare.
 */
import { getRouteApi, Link } from "@tanstack/react-router";
import { GitCompareArrows, Sparkles } from "lucide-react";
import { useCallback, useMemo } from "react";

import { cutByCap, stepsShare, trainedBy, type AdapterSummary } from "@contracts/finetuning";

import { ChartFrame } from "@/components/ChartFrame";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { StatTile } from "@/components/StatTile";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useAdapterFits } from "@/lib/api";
import { formatCount, formatDateTime, formatDuration, MISSING } from "@/lib/format";

import { stepsChart } from "./lib/charts";
import {
  fmtLoss,
  fmtParameters,
  fmtShare,
  OUTCOME_LABEL,
  shortKey,
  shortModel,
  shortTable,
  shortVersion,
  stoppedByLabel,
} from "./lib/format";
import {
  activeFilters,
  adaptersOf,
  filterFits,
  filterOptions,
  inventoryTiles,
  summarizeJobs,
  type InventoryFilter,
  type JobSummary,
} from "./lib/inventory";
import { fitCardGib } from "./lib/models";
import { OutcomePill, StoppedByPill } from "./panels/OutcomePill";
import { BytesNote, EYEBROW, Loading, TableNotes, Unavailable } from "./panels/States";
import { COMPARE_MAX, COMPARE_MIN, type AdaptersSearch } from "./route";

const route = getRouteApi("/fine-tuning/$engine");

/** Rows read for one engine: every adapter of a deployment fits well inside it. */
const FITS_LIMIT = 5000;

const FILTERS = [
  { key: "table", label: "Table", text: shortTable },
  { key: "model", label: "Base model", text: shortModel },
  { key: "version", label: "Generator version", text: shortVersion },
  { key: "outcome", label: "Outcome", text: (value: string) => OUTCOME_LABEL[value] ?? value },
  { key: "stopped_by", label: "Stopped by", text: stoppedByLabel },
] as const;

function AdapterRows({
  engine,
  adapters,
  picked,
  onPick,
}: {
  engine: string;
  adapters: readonly AdapterSummary[];
  picked: ReadonlySet<string>;
  onPick: (key: string) => void;
}) {
  return (
    <TableContainer aria-label="Adapters" className="max-h-[40rem]">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>
              <span className="sr-only">Pick for compare</span>
            </TableHead>
            <TableHead>Table</TableHead>
            <TableHead>Adapter</TableHead>
            <TableHead>Base model</TableHead>
            <TableHead>Fit</TableHead>
            <TableHead className="text-right">Steps</TableHead>
            <TableHead className="text-right">Loss</TableHead>
            <TableHead className="text-right">Fit time</TableHead>
            <TableHead className="text-right">Rank</TableHead>
            <TableHead className="text-right">Trainable</TableHead>
            <TableHead className="text-right">Jobs</TableHead>
            <TableHead>Last used</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {adapters.map(({ adapter_key: key, fit, jobs, reuses, last_seen, trained_recorded }) => {
            const full = picked.size >= COMPARE_MAX && !picked.has(key);
            return (
              <TableRow key={key} data-adapter={key} data-state={picked.has(key) ? "selected" : undefined}>
                <TableCell>
                  <input
                    type="checkbox"
                    checked={picked.has(key)}
                    disabled={full}
                    onChange={() => onPick(key)}
                    aria-label={`Pick ${shortTable(fit.landing_table)} ${shortKey(key)} for compare`}
                    className="size-5 cursor-pointer accent-accent disabled:cursor-not-allowed"
                  />
                </TableCell>
                <TableCell className="font-medium text-text-1">{shortTable(fit.landing_table)}</TableCell>
                <TableCell>
                  <Link
                    to="/fine-tuning/$engine/adapters/$adapterKey"
                    params={{ engine, adapterKey: key }}
                    className="font-mono text-xs text-link underline-offset-4 hover:underline"
                  >
                    {shortKey(key)}
                  </Link>
                  {trained_recorded ? null : trainedBy(fit) ? (
                    <span
                      className="ml-2 text-xs text-text-3"
                      title={`Fitted by ${trainedBy(fit)!.job}: that launch's own row is not in this table.`}
                    >
                      fitted by another launch
                    </span>
                  ) : (
                    <span
                      className="ml-2 text-xs text-text-3"
                      title="No job in the table trained it: it was fitted before fits were recorded."
                    >
                      older than the table
                    </span>
                  )}
                </TableCell>
                <TableCell className="whitespace-nowrap">{shortModel(fit.model_uri)}</TableCell>
                <TableCell>
                  {fit.fit_status === "fitted" ? (
                    <StoppedByPill stoppedBy={fit.stopped_by} size="sm" />
                  ) : (
                    <OutcomePill outcome={fit.outcome} size="sm" />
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
                  {formatDuration(fit.fit_seconds)}
                </TableCell>
                <TableCell className="text-right whitespace-nowrap tabular-nums">
                  {fit.adapter_rank ?? MISSING}
                </TableCell>
                <TableCell className="text-right whitespace-nowrap tabular-nums">
                  {fmtParameters(fit.trainable_parameters)}
                </TableCell>
                <TableCell className="text-right whitespace-nowrap tabular-nums" title={`${reuses} of them reused it`}>
                  {formatCount(jobs)}
                </TableCell>
                <TableCell className="whitespace-nowrap">{formatDateTime(last_seen)}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </TableContainer>
  );
}

function JobRows({ jobs }: { jobs: readonly JobSummary[] }) {
  return (
    <TableContainer aria-label="Jobs" className="max-h-[40rem]">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>When</TableHead>
            <TableHead>Job</TableHead>
            <TableHead>Base model</TableHead>
            <TableHead>Generator</TableHead>
            <TableHead className="text-right">Tables</TableHead>
            <TableHead className="text-right">Trained</TableHead>
            <TableHead className="text-right">Reused</TableHead>
            <TableHead className="text-right">Failed</TableHead>
            <TableHead className="text-right">No model</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {jobs.map((job) => (
            <TableRow key={job.key} data-job={job.key}>
              <TableCell className="whitespace-nowrap">{formatDateTime(job.at)}</TableCell>
              <TableCell>
                <Link
                  to="/fine-tuning/jobs/$jobId"
                  params={{ jobId: job.key }}
                  className="font-mono text-xs text-link underline-offset-4 hover:underline"
                >
                  {job.job_name ?? job.key}
                </Link>
                {job.job_id ? <span className="ml-2 font-mono text-xs text-text-3">{job.job_id}</span> : null}
              </TableCell>
              <TableCell>{shortModel(job.model_uri)}</TableCell>
              <TableCell className="whitespace-nowrap">{shortVersion(job.generator_version)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(job.tables)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(job.trained)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(job.reused)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(job.failed)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(job.no_model)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}

export function AdaptersPage() {
  const { engine } = route.useParams();
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const query = useAdapterFits({ engine: [engine], limit: FITS_LIMIT });
  const setSearch = useCallback(
    (patch: Partial<AdaptersSearch>) =>
      void navigate({ search: (prev) => ({ ...prev, ...patch }), replace: true, resetScroll: false }),
    [navigate],
  );
  const all = useMemo(() => query.data?.data ?? [], [query.data]);
  const filter: InventoryFilter = search;
  const options = useMemo(() => filterOptions(all), [all]);
  const rows = useMemo(() => filterFits(all, filter), [all, filter]);
  const adapters = useMemo(() => adaptersOf(rows), [rows]);
  const jobs = useMemo(() => summarizeJobs(rows), [rows]);
  const tiles = useMemo(() => inventoryTiles(adapters, rows, fitCardGib), [adapters, rows]);
  const picked = useMemo(() => new Set(search.pick ?? []), [search.pick]);
  const onPick = useCallback(
    (key: string) => {
      const next = new Set(picked);
      if (next.has(key)) next.delete(key);
      else if (next.size < COMPARE_MAX) next.add(key);
      setSearch({ pick: next.size ? [...next] : undefined });
    },
    [picked, setSearch],
  );
  const steps = useMemo(
    () =>
      stepsChart(
        adapters
          .filter((adapter) => adapter.fit.fit_status === "fitted")
          .slice(0, 30)
          .map((adapter) => ({
            label: `${shortTable(adapter.fit.landing_table)} · ${shortKey(adapter.adapter_key)}`,
            done: adapter.fit.optimizer_steps,
            planned: adapter.fit.planned_steps,
          })),
      ),
    [adapters],
  );

  if (query.isPending) return <Loading title={engine} description="Loading the engine's adapters…" />;
  if (query.error || !query.data)
    return (
      <Unavailable
        title={engine}
        heading="The adapters could not be loaded"
        description={String(query.error?.message ?? "Unknown error")}
      />
    );

  const view = search.view ?? "adapters";
  const filtered = activeFilters(filter);
  const cut = adapters.filter((adapter) => adapter.fit.fit_status === "fitted" && cutByCap(adapter.fit)).length;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        eyebrow={EYEBROW}
        title={engine}
        concept="ft:overview"
        description="Every adapter this engine has trained or found in its store, and the jobs that used them. Pick two or more adapters to compare their fits side by side."
        actions={
          picked.size >= COMPARE_MIN ? (
            <Button asChild variant="primary">
              <Link to="/fine-tuning/$engine/compare" params={{ engine }} search={{ keys: [...picked] }}>
                <GitCompareArrows aria-hidden="true" />
                Compare {picked.size}
              </Link>
            </Button>
          ) : (
            <Button variant="primary" disabled>
              <GitCompareArrows aria-hidden="true" />
              Compare (pick {COMPARE_MIN} to {COMPARE_MAX})
            </Button>
          )
        }
      />
      <TableNotes warnings={query.data.warnings} />
      {all.length === 0 ? (
        <EmptyState
          icon={Sparkles}
          title="No adapter recorded for this engine"
          description="A launch of this engine writes one row per table to adapter_fits when the table exists beside validation_runs."
        />
      ) : (
        <>
          <section aria-label="Summary" className="grid gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-6">
            <StatTile label="Adapters" value={tiles.adapters} concept="ft:adapter" footnote="with a fit to describe" />
            <StatTile
              label="Cut by the time cap"
              value={tiles.cutByCap}
              concept="ft:stopped-by"
              footnote={tiles.adapters ? `${fmtShare(tiles.cutByCap / tiles.adapters)} of them` : undefined}
            />
            <StatTile
              label="Median steps share"
              value={tiles.medianStepsShare}
              format={fmtShare}
              concept="ft:steps-share"
              footnote="steps done over steps planned"
            />
            <StatTile label="Reuses" value={tiles.reuses} concept="ft:outcome" footnote="jobs that trained nothing" />
            <StatTile label="Failed fits" value={tiles.failed} concept="ft:outcome" />
            <StatTile
              label="Highest memory share"
              value={tiles.peakMemoryShare}
              format={fmtShare}
              concept="ft:peak-memory"
              footnote="a fit's peak over its GPU's memory"
            />
          </section>
          <section aria-label="Filters" className="flex flex-wrap items-center gap-2">
            {FILTERS.map(({ key, label, text }) => (
              <Combobox
                key={key}
                label={label}
                multiple
                placeholder={label}
                options={options[key].map((value) => ({ value, label: text(value), description: value }))}
                value={search[key] ?? []}
                onValueChange={(next) => setSearch({ [key]: next.length ? next : undefined })}
                className="w-[calc(50%-0.25rem)] min-w-0 sm:w-48"
              />
            ))}
            {filtered ? (
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  setSearch({
                    table: undefined,
                    model: undefined,
                    version: undefined,
                    outcome: undefined,
                    stopped_by: undefined,
                  })
                }
              >
                Clear {filtered} {filtered === 1 ? "filter" : "filters"}
              </Button>
            ) : null}
            <ToggleGroup
              type="single"
              value={view}
              onValueChange={(v) => v && setSearch({ view: v as AdaptersSearch["view"] })}
              aria-label="View"
              className="ml-auto"
            >
              <ToggleGroupItem value="adapters">Adapters ({adapters.length})</ToggleGroupItem>
              <ToggleGroupItem value="jobs">Jobs ({jobs.length})</ToggleGroupItem>
            </ToggleGroup>
          </section>
          {rows.length === 0 ? (
            <EmptyState compact title="No row matches these filters" description="Clear a filter to see more." />
          ) : view === "jobs" ? (
            <JobRows jobs={jobs} />
          ) : (
            <>
              <AdapterRows engine={engine} adapters={adapters} picked={picked} onPick={onPick} />
              <ChartFrame
                title="Steps done against steps planned"
                concept="ft:steps-share"
                description={`${cut} of ${tiles.adapters} fits were ended by the time cap before their planned steps.${adapters.length > 30 ? " The 30 most recently used are drawn." : ""}`}
                option={steps.option}
                data={steps.data}
                height={Math.max(200, 70 + steps.data.length * 26)}
              />
            </>
          )}
        </>
      )}
      <BytesNote bytes={[query.data.bytesEstimate]} />
    </div>
  );
}
