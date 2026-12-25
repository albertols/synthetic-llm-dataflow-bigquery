/**
 * Rules within a row (ADR 0051 D3): the evaluator's `pair.rule_violation_rate` (one row per rule the source sample
 * obeys within a row: its kind, its columns, the share of landed rows that break it, the source's own share as the
 * baseline) and `table.rule_violation_max` (the table's worst, with how many rules were found, counted and broken).
 * The row shape is the one `beam/privacy.py::_rule_rows` writes (catalogue 1.1.0); nothing here reads the catalogue,
 * so an evaluation under a newer one still lists its rules. Two rules can share their first two columns: a line is
 * keyed by `detail.rule_id`, never by its columns.
 */
import type { MetricRow } from "@contracts/api";

import { statusRank } from "./model";
import { detailOf, reasonOf } from "./reading";

export const RULE_RATE_ID = "pair.rule_violation_rate";
export const RULE_MAX_ID = "table.rule_violation_max";
export const RULE_IDS: ReadonlySet<string> = new Set([RULE_RATE_ID, RULE_MAX_ID]);

/** The catalogue that introduced the rule metrics. */
export const RULES_CATALOGUE = "1.1.0";

export interface RuleLine {
  key: string;
  table: string;
  /** ordered | null_together | determines | calendar_part (or a kind newer than this GUI). */
  kind: string;
  /** The calendar part of a calendar_part rule; "" otherwise. */
  part: string;
  columns: string[];
  ruleId: string;
  /** Share of landed rows the rule applies to that break it; null when not evaluated. */
  rate: number | null;
  /** The source sample's own share (the baseline). */
  source: number | null;
  ciLow: number | null;
  ciHigh: number | null;
  /** Landed rows the rule applies to. */
  applies: number | null;
  status: string;
  reason: string | null;
}

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
const text = (value: unknown, fallback: string) => (typeof value === "string" ? value : fallback);

/** The rule in plain words: "a ≤ b", "NULL on the same rows", "a fixes b", "b is the month of a". */
export function ruleWords(line: Pick<RuleLine, "kind" | "part" | "columns">): string {
  const [a = "?", b = "?"] = line.columns;
  switch (line.kind) {
    case "ordered":
      return `${a} ≤ ${b}`;
    case "null_together":
      return `NULL on the same rows: ${line.columns.join(", ")}`;
    case "determines":
      return `a value of ${a} fixes ${b}`;
    case "calendar_part":
      return `${b} is the ${line.part || "calendar part"} of ${a}`;
    default:
      return `${line.kind}: ${line.columns.join(", ")}`;
  }
}

/** One line per rule, worst first (fail, warn, not evaluated, pass; then the larger share broken). */
export function ruleLines(metrics: readonly MetricRow[], table?: string): RuleLine[] {
  return metrics
    .filter((m) => m.metric_id === RULE_RATE_ID && (!table || m.table_name === table))
    .map((m) => {
      const detail = detailOf(m);
      const columns = strings(detail.columns);
      return {
        key: `${m.table_name}|${text(detail.rule_id, `${m.column_name}|${m.column_name_2}`)}`,
        table: m.table_name,
        kind: text(detail.rule, "rule"),
        part: text(detail.rule_detail, ""),
        columns: columns.length ? columns : [m.column_name, m.column_name_2].filter((c): c is string => !!c),
        ruleId: text(detail.rule_id, ""),
        rate: m.value,
        source: m.baseline_value ?? m.source_value,
        ciLow: m.ci_low,
        ciHigh: m.ci_high,
        applies: m.n_synthetic,
        status: m.status,
        reason: reasonOf(m),
      };
    })
    .sort(
      (a, b) =>
        statusRank(a.status) - statusRank(b.status) ||
        (b.rate ?? -1) - (a.rate ?? -1) ||
        a.table.localeCompare(b.table) ||
        a.key.localeCompare(b.key),
    );
}

export interface RuleSummary {
  table: string;
  rules: number | null;
  counted: number | null;
  broken: number | null;
  row: MetricRow;
}

/** `table.rule_violation_max` per table: how many rules were found, counted and broken, and the worst. */
export function ruleSummaries(metrics: readonly MetricRow[], table?: string): RuleSummary[] {
  const count = (value: unknown) => (typeof value === "number" && Number.isInteger(value) ? value : null);
  return metrics
    .filter((m) => m.metric_id === RULE_MAX_ID && (!table || m.table_name === table))
    .map((m) => {
      const d = detailOf(m);
      return {
        table: m.table_name,
        rules: count(d.rules),
        counted: count(d.rules_counted),
        broken: count(d.rules_broken),
        row: m,
      };
    })
    .sort((a, b) => a.table.localeCompare(b.table));
}
