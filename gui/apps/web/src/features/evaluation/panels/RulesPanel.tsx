/**
 * Rules within a row (ADR 0051 D3): one line per rule the source obeys within a row — its kind, its columns, the
 * share of landed rows that break it (with its 95 % Wilson interval) and the source's own share — worst first, per
 * table, under the table's summary (`table.rule_violation_max`). An evaluation under a catalogue older than 1.1.0
 * has no such rows, and a table whose source obeys no rule writes none: the panel says which.
 */
import type { MetricRow } from "@contracts/api";

import { EmptyState } from "@/components/EmptyState";
import { InfoHint } from "@/components/InfoHint";
import { StatusPill } from "@/components/StatusPill";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCount } from "@/lib/format";

import { fmtShare } from "../lib/format";
import { ruleLines, ruleSummaries, ruleWords, RULES_CATALOGUE } from "../lib/rules";

const KIND: Record<string, string> = {
  ordered: "order",
  null_together: "NULL together",
  determines: "value fixes value",
  calendar_part: "calendar part",
};

export function RulesPanel({
  metrics,
  table,
  catalogueVersion,
}: {
  metrics: readonly MetricRow[];
  table?: string;
  catalogueVersion: string;
}) {
  const lines = ruleLines(metrics, table);
  const summaries = ruleSummaries(metrics, table);
  const tables = [...new Set([...summaries.map((s) => s.table), ...lines.map((l) => l.table)])].sort();
  const heading = (
    <h2 id="rules-title" className="flex items-center gap-0.5 text-lg font-semibold tracking-tight text-text-1">
      Rules within a row
      <InfoHint concept="eval:row-rules" />
    </h2>
  );
  if (!tables.length)
    return (
      <section aria-labelledby="rules-title" className="grid gap-3" data-testid="rules-panel">
        {heading}
        <EmptyState
          compact
          headingLevel="none"
          title="No within-row rules in this evaluation"
          description={`The rule metrics (pair.rule_violation_rate, table.rule_violation_max) come with catalogue ${RULES_CATALOGUE}: this evaluation applied ${catalogueVersion}. Under ${RULES_CATALOGUE} or later, a table whose source obeys no rule within a row writes none, which is not a failure.`}
        />
      </section>
    );
  return (
    <section aria-labelledby="rules-title" className="grid gap-4" data-testid="rules-panel">
      {heading}
      {tables.map((name) => {
        const summary = summaries.find((s) => s.table === name);
        const rows = lines.filter((l) => l.table === name);
        return (
          <div key={name} className="grid gap-2" data-rules-table={name}>
            <p className="flex flex-wrap items-center gap-2 text-sm text-text-2">
              <span className="font-mono text-text-1">{name}</span>
              {summary ? (
                <>
                  <StatusPill status={summary.row.status} size="sm" />
                  <span>
                    {formatCount(summary.rules)} rule{summary.rules === 1 ? "" : "s"} found on the source sample,{" "}
                    {formatCount(summary.counted)} counted on the landed rows, {formatCount(summary.broken)} broken
                    {summary.row.value !== null
                      ? `; the worst breaks on ${fmtShare(summary.row.value)} of its rows`
                      : ""}
                    .
                  </span>
                </>
              ) : null}
            </p>
            {rows.length ? (
              <TableContainer aria-label={`Rules within a row of ${name}`}>
                <Table>
                  <caption className="sr-only">Rules within a row of {name}, worst first</caption>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead scope="col">Rule</TableHead>
                      <TableHead scope="col">Kind</TableHead>
                      <TableHead scope="col">Columns</TableHead>
                      <TableHead scope="col" className="text-right">
                        Landed rows breaking it
                      </TableHead>
                      <TableHead scope="col" className="text-right">
                        Source&apos;s own share
                      </TableHead>
                      <TableHead scope="col">Status</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rows.map((line) => (
                      <TableRow key={line.key} data-rule={line.ruleId}>
                        <th scope="row" className="px-3 py-2 text-left font-mono text-xs font-normal text-text-1">
                          {ruleWords(line)}
                        </th>
                        <TableCell className="text-xs text-text-2">{KIND[line.kind] ?? line.kind}</TableCell>
                        <TableCell className="font-mono text-xs text-text-2">{line.columns.join(", ")}</TableCell>
                        <TableCell className="text-right font-mono text-xs text-text-1 tabular-nums">
                          {line.rate === null ? (
                            <span className="text-text-3">{line.reason ?? "not evaluated"}</span>
                          ) : (
                            <>
                              {fmtShare(line.rate)}
                              {line.ciLow !== null && line.ciHigh !== null ? (
                                <span className="block text-[10px] text-text-3">
                                  95% CI {fmtShare(line.ciLow)}–{fmtShare(line.ciHigh)} · n ={" "}
                                  {formatCount(line.applies)}
                                </span>
                              ) : null}
                            </>
                          )}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs text-text-2 tabular-nums">
                          {line.source === null ? "—" : fmtShare(line.source)}
                        </TableCell>
                        <TableCell>
                          <StatusPill status={line.status} size="sm" />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            ) : (
              <p className="text-xs text-text-3">No rule of this table has a row of its own.</p>
            )}
          </div>
        );
      })}
      <p className="text-xs text-text-3">
        Rules are discovered on the evaluator&apos;s detection sample of the source and counted on the same-sized sample
        of the landed rows; a rule is kept when it holds on at least 99 % of the source rows it applies to and columns
        paired at random would not keep it. Worst first.
      </p>
    </section>
  );
}
