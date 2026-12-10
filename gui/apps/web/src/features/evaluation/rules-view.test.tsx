/**
 * Rules within a row in the run view (ADR 0051 D3): one line per rule, worst first, with its kind, its columns, the
 * share of landed rows that break it and the source's own share, as `beam/privacy.py::_rule_rows` writes the rows
 * (catalogue 1.1.0, the rules branch); and an evaluation under an older catalogue saying it has none.
 */
import type { EvaluationDetail, MetricRow } from "@contracts/api";
import { configure, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { metricKey } from "./lib/model";
import { ruleLines, ruleSummaries, ruleWords } from "./lib/rules";
import { evaluation, generationRecord, metric, rollups, tableEntry } from "./test/fixtures";
import { pageOf, renderAt, stubApi } from "./test/harness";

configure({ asyncUtilTimeout: 15_000 });
vi.setConfig({ testTimeout: 60_000 });

vi.mock("@/components/EChartCanvas", () => ({
  default: ({ ariaLabel }: { ariaLabel: string }) => <div data-testid="echart" aria-label={ariaLabel} />,
}));

/** A `pair.rule_violation_rate` row as `_rule_rows` writes it (its id is not in this build's catalogue). */
function rule(
  kind: string,
  columns: string[],
  value: number | null,
  source: number,
  status: MetricRow["status"],
  part = "",
): MetricRow {
  const label = `${kind}${part ? ` (${part})` : ""}: ${columns.join(", ")}`;
  return metric("pair.rule_violation_rate", {
    table_name: "trips",
    level: "pair",
    family: "fidelity",
    value_kind: "share",
    column_name: columns[0]!,
    column_name_2: columns[1]!,
    column_kind: "temporal",
    value,
    baseline_value: source,
    source_value: source,
    synthetic_value: value,
    ci_low: value === null ? null : Math.max(0, value - 0.01),
    ci_high: value === null ? null : value + 0.01,
    threshold_warn: 0.02,
    threshold_fail: 0.05,
    noise_floor_method: "wilson",
    n_source: 4800,
    n_synthetic: 5000,
    status,
    score: status === "not_evaluated" ? null : 1 - (value ?? 0),
    detail: {
      rule: kind,
      rule_detail: part,
      columns,
      rule_id: label,
      support: 0.998,
      chance: 0.5,
      broken: value === null ? 0 : Math.round(value * 5000),
      source_rows: 5000,
      synthetic_rows: 5000,
      ...(value === null ? { reason: "no landed row holds both columns of the rule" } : {}),
    },
  });
}

const RULES = [
  rule("ordered", ["pickup_at", "dropoff_at"], 0.004, 0.001, "pass"),
  rule("calendar_part", ["pickup_at", "pickup_month"], 0.31, 0, "fail", "month"),
  rule("null_together", ["tip", "tip_type", "tip_note"], 0.03, 0.002, "warn"),
  rule("determines", ["zone_id", "zone_name"], null, 0.004, "not_evaluated"),
];
const MAX = metric("table.rule_violation_max", {
  table_name: "trips",
  level: "table",
  family: "fidelity",
  value_kind: "share",
  value: 0.31,
  baseline_value: 0,
  status: "fail",
  detail: {
    rules: 4,
    rules_counted: 3,
    rules_broken: 3,
    rule: "calendar_part",
    rule_id: "calendar_part (month): pickup_at, pickup_month",
    columns: ["pickup_at", "pickup_month"],
  },
});

function detail(withRules: boolean, catalogue = "1.1.0"): EvaluationDetail {
  return {
    evaluation: evaluation({ tables: [tableEntry("trips")], catalogue_version: catalogue }),
    events: [],
    metrics: [
      ...(withRules ? [...RULES, MAX] : []),
      metric("pair.pearson_delta", { table_name: "trips", column_name: "fare", column_name_2: "tip", value: 0.01 }),
      ...rollups("trips"),
    ],
    profiles: [],
    flags: [],
  };
}

function stubRun(d: EvaluationDetail) {
  const id = d.evaluation.evaluation_id;
  stubApi({
    [`/api/evaluations/${id}`]: d,
    "/api/evaluations": pageOf(d.evaluation),
    "/api/relationships": { models: [] },
    [`/api/evaluations/${id}/profiles`]: [],
    [`/api/evaluations/${id}/adjustments`]: {
      evaluation_id: id,
      model_adjustments: [],
      generation_job_evaluation_id: null,
    },
    [`/api/evaluations/${id}/record`]: { ...generationRecord(), evaluation_id: id },
  });
}

describe("rules, as data", () => {
  it("one line per rule, worst first, in plain words; the summary counts found, counted and broken", () => {
    const lines = ruleLines(detail(true).metrics);
    expect(lines.map((l) => [l.kind, l.status])).toEqual([
      ["calendar_part", "fail"],
      ["null_together", "warn"],
      ["determines", "not_evaluated"],
      ["ordered", "pass"],
    ]);
    expect(lines.map(ruleWords)).toEqual([
      "pickup_month is the month of pickup_at",
      "NULL on the same rows: tip, tip_type, tip_note",
      "a value of zone_id fixes zone_name",
      "pickup_at ≤ dropoff_at",
    ]);
    expect(lines[1]!.columns).toEqual(["tip", "tip_type", "tip_note"]);
    expect(lines[2]!.reason).toBe("no landed row holds both columns of the rule");
    expect(ruleSummaries(detail(true).metrics)).toMatchObject([{ table: "trips", rules: 4, counted: 3, broken: 3 }]);
  });

  it("two rules on the same two columns are two rows: keyed by their rule id", () => {
    const fixes = rule("determines", ["zone_id", "zone_name"], 0.01, 0, "pass");
    const nulls = rule("null_together", ["zone_id", "zone_name"], 0.2, 0, "fail");
    expect(metricKey(fixes)).not.toBe(metricKey(nulls));
    expect(ruleLines([fixes, nulls]).map((l) => l.key)).toEqual([
      "trips|null_together: zone_id, zone_name",
      "trips|determines: zone_id, zone_name",
    ]);
  });
});

describe("the Pairs tab", () => {
  it("lists the rules worst first with the share broken and the source's own share", async () => {
    stubRun(detail(true));
    renderAt("/evaluation/eval-t001?tab=pairs");
    const panel = await screen.findByTestId("rules-panel");
    const table = within(panel).getByRole("table", { name: "Rules within a row of trips, worst first" });
    const rows = within(table)
      .getAllByRole("rowheader")
      .map((th) => th.textContent);
    expect(rows).toEqual([
      "pickup_month is the month of pickup_at",
      "NULL on the same rows: tip, tip_type, tip_note",
      "a value of zone_id fixes zone_name",
      "pickup_at ≤ dropoff_at",
    ]);
    const worst = within(table)
      .getByRole("rowheader", { name: /month of pickup_at/ })
      .closest("tr")!;
    expect(within(worst).getByText("31%")).toBeInTheDocument();
    expect(within(worst).getByText("calendar part")).toBeInTheDocument();
    expect(
      within(panel).getByText(/4 rules found on the source sample, 3 counted on the landed rows, 3 broken/),
    ).toBeInTheDocument();
    // The rule rows stay out of the pair metrics' own table.
    expect(screen.queryAllByText("pair.rule_violation_rate")).toHaveLength(0);
  });

  it("an evaluation under an older catalogue says it has no rule rows, and why", async () => {
    stubRun(detail(false, "1.0.0"));
    renderAt("/evaluation/eval-t001?tab=pairs");
    const panel = await screen.findByTestId("rules-panel");
    expect(within(panel).getByText("No within-row rules in this evaluation")).toBeInTheDocument();
    expect(within(panel).getByText(/come with catalogue 1\.1\.0: this evaluation applied 1\.0\.0/)).toBeInTheDocument();
  });
});
