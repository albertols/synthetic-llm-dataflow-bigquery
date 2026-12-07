/**
 * Two seed sweeps, reading by reading (the compare view): each side's mean, seed-to-seed standard deviation and
 * seeds, the difference, the margin it must exceed and the verdict — `moved` only beyond the seed-to-seed spread,
 * 95 % for the comparison as a whole, shared out over the readings judged (the local loop's rule,
 * `@synthetic-platform/stats/sweeps`). A side of fewer than three seeds is no spread.
 */
import type { Sweep } from "@contracts/api";
import { MIN_SEEDS, MOVED, UNKNOWN, type SweepReading } from "@synthetic-platform/stats/sweeps";

import { Callout } from "@/components/Callout";
import { InfoHint } from "@/components/InfoHint";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";

import { fmtSig } from "../lib/format";
import { compareTwoSweeps, fmtSpread, sweepLabel, sweepSummary } from "../lib/sweeps";

const NONE = "__none__";

function side(reading: SweepReading | undefined): string {
  if (!reading) return "—";
  return `${fmtSig(reading.mean)}${reading.sd === null ? "" : ` ± ${fmtSpread(reading.sd)}`} (n = ${reading.n})`;
}

export function SweepCompare({
  sweeps,
  value,
  onChange,
  onShowRuns,
}: {
  sweeps: readonly Sweep[];
  /** The sweep ids of A and B. */
  value: readonly string[];
  onChange: (ids: string[]) => void;
  /** Put every run of both sweeps side by side below (the ids of the compare view). */
  onShowRuns: (ids: string[]) => void;
}) {
  const a = sweeps.find((s) => s.sweep_id === value[0]) ?? null;
  const b = sweeps.find((s) => s.sweep_id === value[1]) ?? null;
  const pick = (index: 0 | 1, id: string) => {
    const next = [value[0] ?? "", value[1] ?? ""];
    next[index] = id === NONE ? "" : id;
    onChange(next.filter(Boolean).length ? next : []);
  };
  const rows = a && b && a !== b ? compareTwoSweeps(a, b) : [];
  const judged = rows.filter((r) => r.verdict !== UNKNOWN).length;
  const moved = rows.filter((r) => r.verdict === MOVED).length;
  const summaries = a && b ? [sweepSummary(a), sweepSummary(b)] : [];
  const sameLaunch = a && b && a.tables.join() === b.tables.join() && a.num_rows_requested === b.num_rows_requested;
  return (
    <section aria-labelledby="sweep-compare-title" className="grid gap-3" data-testid="sweep-compare">
      <h2
        id="sweep-compare-title"
        className="flex items-center gap-0.5 text-lg font-semibold tracking-tight text-text-1"
      >
        Two seed sweeps
        <InfoHint concept="eval:sweep" />
      </h2>
      {sweeps.length < 2 ? (
        <p className="text-sm text-text-2">
          Fewer than two seed sweeps are recorded: a sweep is two runs or more that differ only in their seed.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3" role="group" aria-label="Sweeps to compare">
            {([0, 1] as const).map((index) => (
              <div key={index} className="grid gap-1 text-xs text-text-2">
                <label htmlFor={`sweep-${index}`}>{index === 0 ? "Sweep A" : "Sweep B"}</label>
                <Select value={value[index] || NONE} onValueChange={(id) => pick(index, id)}>
                  <SelectTrigger id={`sweep-${index}`} className="w-[min(32rem,90vw)]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={NONE}>No sweep</SelectItem>
                    {sweeps.map((s) => (
                      <SelectItem key={s.sweep_id} value={s.sweep_id}>
                        {sweepLabel(s)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ))}
            {a && b && a !== b ? (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => onShowRuns([...a.runs, ...b.runs].map((r) => r.evaluation_id).slice(0, 12))}
              >
                Show their runs side by side
              </Button>
            ) : null}
          </div>
          {!a || !b || a === b ? (
            <p className="text-sm text-text-2">Pick two different sweeps to compare them against their own spread.</p>
          ) : (
            <>
              <p className="text-sm text-text-1" data-testid="sweep-verdict">
                {judged
                  ? `${moved} of ${judged} readings moved by more than the seed-to-seed spread (95 % for the comparison as a whole).`
                  : `Neither side has ${MIN_SEEDS} seeds or more: there is no seed-to-seed spread to judge a difference by.`}
              </p>
              {sameLaunch ? null : (
                <Callout tone="warn" title="Different tables or rows">
                  These sweeps generated different tables or row counts: their readings describe different launches.
                </Callout>
              )}
              <TableContainer aria-label="Sweep A against sweep B">
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead scope="col">Reading</TableHead>
                      <TableHead scope="col" className="text-right">
                        A: mean ± sd
                      </TableHead>
                      <TableHead scope="col" className="text-right">
                        B: mean ± sd
                      </TableHead>
                      <TableHead scope="col" className="text-right">
                        B − A
                      </TableHead>
                      <TableHead scope="col" className="text-right">
                        Margin
                      </TableHead>
                      <TableHead scope="col">Verdict</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rows.map((r) => (
                      <TableRow key={r.reading} data-verdict={r.verdict}>
                        <th scope="row" className="px-3 py-2 text-left text-sm font-normal">
                          {r.label}
                        </th>
                        <TableCell className="text-right font-mono text-xs tabular-nums">
                          {side(summaries[0]![r.reading as keyof (typeof summaries)[0]])}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs tabular-nums">
                          {side(summaries[1]![r.reading as keyof (typeof summaries)[1]])}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs tabular-nums">
                          {r.delta === null ? "—" : `${r.delta > 0 ? "+" : ""}${fmtSig(r.delta)}`}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs tabular-nums">
                          {r.margin === null ? "—" : `± ${fmtSig(r.margin)}`}
                        </TableCell>
                        <TableCell
                          className={
                            r.verdict === MOVED ? "text-sm font-semibold text-status-warn-text" : "text-sm text-text-2"
                          }
                        >
                          {r.verdict}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
              <p className="text-xs text-text-3">
                The margin is a Welch interval on the difference (a prediction interval when one side has fewer than{" "}
                {MIN_SEEDS} seeds), at 95 % for the {judged} readings together: each one is held to 1 − 0.05 ÷{" "}
                {judged || 1}. Readings are the registry&apos;s own columns of each run.
              </p>
            </>
          )}
        </>
      )}
    </section>
  );
}
