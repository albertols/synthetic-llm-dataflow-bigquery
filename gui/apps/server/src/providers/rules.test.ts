/**
 * Two within-row rules can share their first two columns (ADR 0051 D3): the compare route keys a rule's row by its
 * `detail.rule_id`, as `sdfb-eval compare` does, so one rule is never paired with the other.
 */
import type { EvaluationRecord, MetricRow } from "@synthetic-platform/contracts";
import { describe, expect, it } from "vitest";

import { buildComparison, metricKey, ruleIdOf } from "./shared";

/** As much of a registry row as the comparison reads. */
const registryRow = (evaluation_id: string) =>
  ({
    evaluation_id,
    tables: [],
    catalogue_version: "1.1.0",
    evaluator_version: "0.2.0",
    generation_params: null,
    evaluation_params: null,
  }) as unknown as EvaluationRecord;

const rule = (evaluation: string, ruleId: string, value: number): MetricRow =>
  ({
    evaluation_id: evaluation,
    metric_id: "pair.rule_violation_rate",
    table_name: "trips",
    column_name: "zone_id",
    column_name_2: "zone_name",
    edge: null,
    level: "pair",
    family: "fidelity",
    value_kind: "share",
    value,
    detail: { rule: ruleId.split(" ")[0], rule_id: ruleId, columns: ["zone_id", "zone_name"] },
  }) as unknown as MetricRow;

describe("rule rows in the compare route", () => {
  it("are keyed by their rule id; every other row as before", () => {
    const a = rule("e1", "determines: zone_id, zone_name", 0.01);
    const b = rule("e1", "null_together: zone_id, zone_name", 0.2);
    expect(metricKey(a)).not.toBe(metricKey(b));
    expect(metricKey(a)).toBe("pair.rule_violation_rate|trips|zone_id|zone_name||determines: zone_id, zone_name");
    expect(ruleIdOf({ column_name: null, detail: { rule_id: "x" } })).toBeNull();
    expect(
      metricKey({ metric_id: "column.ks", table_name: "t", column_name: "a", column_name_2: null, edge: null }),
    ).toBe("column.ks|t|a||");
  });

  it("pair each rule of one evaluation with the same rule of the other", () => {
    const [x, y] = [registryRow("e1"), registryRow("e2")];
    const metrics = [
      rule(x.evaluation_id, "determines: zone_id, zone_name", 0.01),
      rule(x.evaluation_id, "null_together: zone_id, zone_name", 0.2),
      rule(y.evaluation_id, "null_together: zone_id, zone_name", 0.3),
      rule(y.evaluation_id, "determines: zone_id, zone_name", 0.02),
    ];
    const comparison = buildComparison([x.evaluation_id, y.evaluation_id], [x, y], metrics);
    expect(comparison.metrics.map((m) => [m.key.split("|").at(-1), m.cells.map((c) => c?.value)])).toEqual([
      ["determines: zone_id, zone_name", [0.01, 0.02]],
      ["null_together: zone_id, zone_name", [0.2, 0.3]],
    ]);
  });
});
