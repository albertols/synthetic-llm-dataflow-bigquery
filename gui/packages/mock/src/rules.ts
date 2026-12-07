/**
 * Rules within a row (ADR 0051 D3) in the mock: `pair.rule_violation_rate` (one row per rule the source sample
 * obeys) and `table.rule_violation_max`, as the evaluator writes them from catalogue 1.1.0 (`stats/rules.py` and
 * `beam/privacy.py::_rule_rows` on the rules branch). This build's catalogue predates them, so the two entries are
 * restated here from the rules branch's catalogue (direction, thresholds, Wilson noise) and scored by the same
 * scorer as every other row; when the catalogue is regenerated with them, `catalogueById` holds the same numbers.
 *
 * Only the `ordered` kind is staged (a ≤ b between two time or number columns): kept when it holds on at least
 * 99 % of the source rows both columns fill and columns paired at random would not keep it (support − chance ≥
 * 0.05), counted on the landed rows, the source sample's own rate as the baseline. thelook's `orders` obeys three
 * (created ≤ shipped ≤ delivered); its other tables none. Every rate is computed from the generated rows.
 */
import type { CatalogueMetric, EvaluationMetricsRow } from "@synthetic-platform/contracts";

import { wilsonCi, type TableEvaluator } from "./evaluate";
import { epoch } from "./synth";
import type { ColumnDef, Value } from "./thelook";

/** The catalogue that introduced the two metrics. */
export const RULES_CATALOGUE = "1.1.0";

const parts = (v: string) => v.split(".").map(Number);
/** Whether an evaluation's catalogue holds the rule metrics (1.1.0 or later). */
export function hasRuleMetrics(catalogueVersion: string): boolean {
  const [a = 0, b = 0] = parts(catalogueVersion);
  const [x = 0, y = 0] = parts(RULES_CATALOGUE);
  return a > x || (a === x && b >= y);
}

const shared = {
  version: "1",
  family: "fidelity",
  value_kind: "share",
  estimator: "sample",
  direction: "lower_better",
  target: 0,
  range: [0, 1],
  thresholds: { warn: 0.02, fail: 0.05, source: "heuristic" },
  score: "linear",
  noise_floor: "wilson",
  n_dependent: false,
  baseline: true,
  uses_ci_bound: false,
  formula: "",
  interpretation: { good: "", bad: "" },
  pitfalls: "",
  references: [],
} as const;

/** The two entries of catalogue 1.1.0, as far as the scorer and the row read them. */
export const RULE_RATE = {
  ...shared,
  id: "pair.rule_violation_rate",
  title: "Within-row rule violation rate",
  level: "pair",
  kinds: ["numeric", "temporal", "categorical", "boolean", "text"],
  purpose: "Share of landed rows, among those a rule of the source applies to, that break it.",
} as unknown as CatalogueMetric;
/** By id: the entries a test or a scorer looks up where `catalogueById` has none yet. */
export const RULE_ENTRIES: Readonly<Record<string, CatalogueMetric>> = {};

export const RULE_MAX = {
  ...shared,
  id: "table.rule_violation_max",
  title: "Worst within-row rule violation",
  level: "table",
  kinds: [],
  purpose: "The largest pair.rule_violation_rate of the table.",
} as unknown as CatalogueMetric;
Object.assign(RULE_ENTRIES, { [RULE_RATE.id]: RULE_RATE, [RULE_MAX.id]: RULE_MAX });

const MIN_SUPPORT = 0.99;
const MIN_LIFT = 0.05;

interface Tally {
  applies: number;
  broken: number;
}

const toNumber = (v: Value, column: ColumnDef): number | null => {
  if (v === null || v === "" || typeof v === "boolean") return null;
  const n = column.kind === "temporal" ? epoch(v) : Number(v);
  return Number.isFinite(n) ? n : null;
};

function tally(rows: readonly Record<string, Value>[], a: ColumnDef, b: ColumnDef, shift = 0): Tally {
  let applies = 0;
  let broken = 0;
  rows.forEach((row, i) => {
    const x = toNumber(row[a.name] ?? null, a);
    const y = toNumber(rows[(i + shift) % rows.length]![b.name] ?? null, b);
    if (x === null || y === null) return;
    applies += 1;
    if (x > y) broken += 1;
  });
  return { applies, broken };
}

const rate = (t: Tally) => (t.applies ? t.broken / t.applies : null);

/** Every metric row of the table's within-row rules (nothing when its source obeys none). */
export function ruleMetrics(ev: TableEvaluator): EvaluationMetricsRow[] {
  const { source, synthetic, table } = ev.ctx;
  const orderable = table.columns.filter((c) => !c.role && (c.kind === "temporal" || c.kind === "numeric"));
  const found: { a: ColumnDef; b: ColumnDef; support: number; chance: number }[] = [];
  for (const a of orderable)
    for (const b of orderable) {
      if (a === b) continue;
      const own = tally(source, a, b);
      if (!own.applies) continue;
      const support = 1 - own.broken / own.applies;
      const random = tally(source, a, b, 1);
      const chance = random.applies ? 1 - random.broken / random.applies : 1;
      if (support >= MIN_SUPPORT && support - chance >= MIN_LIFT) found.push({ a, b, support, chance });
    }
  if (!found.length) return [];
  const sizes = { source_rows: source.length, synthetic_rows: synthetic.length };
  const rows: EvaluationMetricsRow[] = [];
  const counted: { rule: (typeof found)[number]; label: string; landed: Tally; own: Tally }[] = [];
  for (const rule of found) {
    const label = `ordered: ${rule.a.name}, ${rule.b.name}`;
    const landed = tally(synthetic, rule.a, rule.b);
    const own = tally(source, rule.a, rule.b);
    const detail = {
      rule: "ordered",
      rule_detail: "",
      columns: [rule.a.name, rule.b.name],
      rule_id: label,
      support: rule.support,
      chance: rule.chance,
      broken: landed.broken,
      ...sizes,
    };
    rows.push(
      ev.metricOf(RULE_RATE, {
        column: rule.a,
        column2: rule.b.name,
        value: rate(landed),
        baseline: rate(own),
        sourceValue: rate(own),
        syntheticValue: rate(landed),
        ...(landed.applies ? wilsonCi(landed.broken, landed.applies) : {}),
        nSource: own.applies,
        nSynthetic: landed.applies,
        detail: landed.applies ? detail : { ...detail, reason: "no landed row holds both columns of the rule" },
      }),
    );
    if (landed.applies) counted.push({ rule, label, landed, own });
  }
  const summary = {
    rules: found.length,
    rules_counted: counted.length,
    rules_broken: counted.filter((c) => c.landed.broken > 0).length,
    ...sizes,
  };
  const worst = counted.reduce<(typeof counted)[number] | null>(
    (acc, c) => (acc === null || (rate(c.landed) ?? 0) > (rate(acc.landed) ?? 0) ? c : acc),
    null,
  );
  rows.push(
    ev.metricOf(
      RULE_MAX,
      worst
        ? {
            value: rate(worst.landed),
            baseline: rate(worst.own),
            sourceValue: rate(worst.own),
            syntheticValue: rate(worst.landed),
            ...wilsonCi(worst.landed.broken, worst.landed.applies),
            nSource: worst.own.applies,
            nSynthetic: worst.landed.applies,
            detail: {
              ...summary,
              rule: "ordered",
              rule_id: worst.label,
              columns: [worst.rule.a.name, worst.rule.b.name],
            },
          }
        : { value: null, detail: { ...summary, reason: "no rule of the source applies to any landed row" } },
    ),
  );
  return rows;
}
