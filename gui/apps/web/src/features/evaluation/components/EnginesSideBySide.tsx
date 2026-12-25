/**
 * Engines side by side (the compare view's preset): for one set of tables and one row count, the latest evaluation
 * of each engine — or its sweep, when that evaluation is a run of one — per metric family: the family score (a
 * sweep's mean ± seed-to-seed standard deviation, a single run's value) and the evaluation's metric statuses in the
 * family. Engine names come from the data (lib/engines.ts).
 */
import type { Comparison, Sweep } from "@contracts/api";

import { InfoHint } from "@/components/InfoHint";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCompact } from "@/lib/format";

import { FAMILIES, FAMILY_LABEL, isRollup } from "../lib/catalogue";
import type { EngineGroup } from "../lib/engines";
import { fmtScore } from "../lib/format";
import { fmtSpread, sweepSummary } from "../lib/sweeps";

const groupLabel = (g: EngineGroup) =>
  `${g.tables.join(", ") || "no table"} · ${formatCompact(g.numRows)} rows · ${g.engines.map((e) => e.engine).join(", ")}`;

/** The preset's picker: which tables and row count, then the latest evaluation (or sweep) of each engine. */
export function EnginesPreset({
  groups,
  value,
  onChange,
  onApply,
}: {
  groups: readonly EngineGroup[];
  value: string | null;
  onChange: (key: string) => void;
  onApply: (ids: string[]) => void;
}) {
  if (!groups.length) return null;
  const group = groups.find((g) => g.key === value) ?? groups[0]!;
  return (
    <section aria-labelledby="engines-preset-title" className="grid gap-2" data-testid="engines-preset">
      <h2
        id="engines-preset-title"
        className="flex items-center gap-0.5 text-lg font-semibold tracking-tight text-text-1"
      >
        Engines side by side
        <InfoHint concept="eval:engines" />
      </h2>
      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1 text-xs text-text-2">
          <label htmlFor="engines-group">Tables and rows</label>
          <Select value={group.key} onValueChange={onChange}>
            <SelectTrigger id="engines-group" className="w-[min(32rem,90vw)]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {groups.map((g) => (
                <SelectItem key={g.key} value={g.key}>
                  {groupLabel(g)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <Button variant="secondary" size="sm" onClick={() => onApply(group.engines.map((e) => e.latest.evaluation_id))}>
          Lay {group.engines.length} engines side by side
        </Button>
      </div>
      <p className="text-xs text-text-3">
        The latest evaluation of each engine for these tables and this row count; an evaluation that is a run of a seed
        sweep stands for its sweep, whose scores read as a mean ± the seed-to-seed spread.
      </p>
    </section>
  );
}

/** The compared evaluations as engines, per family (the preset's table). */
export function EnginesTable({ comparison, sweeps }: { comparison: Comparison; sweeps: readonly Sweep[] }) {
  const sweepOf = new Map<string, Sweep>();
  for (const sweep of sweeps) for (const run of sweep.runs) sweepOf.set(run.evaluation_id, sweep);
  const columns = comparison.evaluations.map((e, i) => {
    const sweep = sweepOf.get(e.evaluation_id) ?? null;
    return { e, i, sweep, summary: sweep ? sweepSummary(sweep) : null };
  });
  const counts = (family: string | null, i: number) => {
    const out = { fail: 0, warn: 0, pass: 0 };
    for (const m of comparison.metrics) {
      if (isRollup(m.metric_id) || (family && m.family !== family)) continue;
      const status = m.cells[i]?.status;
      if (status === "fail" || status === "warn" || status === "pass") out[status] += 1;
    }
    return out;
  };
  const families = ["overall", ...FAMILIES] as const;
  return (
    <section aria-labelledby="engines-title" className="grid gap-3" data-testid="engines-table">
      <h2 id="engines-title" className="flex items-center gap-0.5 text-lg font-semibold tracking-tight text-text-1">
        Engines per metric family
        <InfoHint concept="eval:engines" />
      </h2>
      <TableContainer aria-label="Engines per metric family">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead scope="col">Family</TableHead>
              {columns.map(({ e, sweep }) => (
                <TableHead key={e.evaluation_id} scope="col" className="text-right">
                  <span className="block text-sm text-text-1">{e.engine ?? "engine ?"}</span>
                  <span className="block text-[11px] font-normal text-text-3">
                    {sweep ? `sweep of ${sweep.runs.length} seeds` : `one run · ${e.evaluation_id}`}
                  </span>
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {families.map((family) => {
              const key = `${family}_score` as const;
              return (
                <TableRow key={family} data-family={family}>
                  <th scope="row" className="px-3 py-2 text-left text-sm font-normal">
                    {family === "overall" ? "Overall" : FAMILY_LABEL[family]}
                  </th>
                  {columns.map(({ e, i, summary }) => {
                    const reading = summary?.[key];
                    const c = counts(family === "overall" ? null : family, i);
                    return (
                      <TableCell key={e.evaluation_id} className="text-right">
                        <span className="block font-mono text-sm font-semibold text-text-1 tabular-nums">
                          {reading
                            ? `${fmtScore(reading.mean)}${reading.sd === null ? "" : ` ± ${fmtSpread(reading.sd)}`}`
                            : fmtScore(e[key])}
                        </span>
                        <span className="block text-[11px] text-text-3">
                          {c.fail} fail · {c.warn} warn · {c.pass} pass
                        </span>
                      </TableCell>
                    );
                  })}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </TableContainer>
      <p className="text-xs text-text-3">
        A sweep&apos;s score is its mean over its seeds ± their standard deviation; the statuses are those of the run
        shown (its latest). Whether a gap between two engines is more than seed noise needs a sweep on both sides:
        compare them under Two seed sweeps.
      </p>
    </section>
  );
}
