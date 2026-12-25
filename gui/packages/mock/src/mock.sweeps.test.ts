/**
 * The sweeps launches (sweeps.ts) and the engine's routes in the mock (ADR 0051): which launches record a plan,
 * where it is read, and the one evaluation whose evaluator scored model-written columns as categorical.
 */
import {
  buildGenerationRecord,
  columnRoutes,
  parseGenerationPlan,
  routeDisagreement,
  type EvaluationDataHistoryRow,
} from "@synthetic-platform/contracts";
import { beforeAll, describe, expect, it } from "vitest";

import { getMockDataset, ROUTES_EVALUATION, RULES_EVALUATION, SWEEP_SPECS, type MockDataset } from "./index";

let data: MockDataset;
let latest: Map<string, EvaluationDataHistoryRow>;

beforeAll(() => {
  data = getMockDataset();
  latest = new Map();
  for (const row of data.registry) {
    const current = latest.get(row.evaluation_id);
    if (!current || row.recorded_at > current.recorded_at) latest.set(row.evaluation_id, row);
  }
}, 120_000);

const recordOf = (id: string) => buildGenerationRecord(latest.get(id)!, data.validationRuns);

describe("the engine's routes in the mock (ADR 0051)", { timeout: 60_000 }, () => {
  it("the first twenty launches recorded no plan; the storyline's later ones did, in validation_runs", () => {
    expect(recordOf("eval-0005").generation_plan).toEqual({});
    const plan = recordOf("eval-0021").generation_plan;
    const users = columnRoutes(plan, latest.get("eval-0021")!.tables.find((t) => t.name === "users")!.landing_table);
    expect(users).toMatchObject({
      id: "numeric",
      city: "freetext_llm_pool",
      email: "shaped_identifier",
      gender: "categorical",
      created_at: "temporal",
    });
    const orders = latest.get("eval-0021")!.tables.find((t) => t.name === "orders")!;
    expect(columnRoutes(plan, orders.landing_table).user_id).toBe("foreign_key");
    // The storyline's registry rows keep their flat generation_params: no plan there.
    expect(parseGenerationPlan(latest.get("eval-0021")!.generation_params)).toEqual({});
  });

  it("freetext_expansion: all expands every free-text column (eval-0028): scored as text, no model wrote it", () => {
    const row = latest.get("eval-0028")!;
    const users = row.tables.find((t) => t.name === "users")!;
    const routes = columnRoutes(recordOf("eval-0028").generation_plan, users.landing_table);
    expect(routes.city).toBe("shape_expansion");
    const kind = data.metrics.find(
      (m) => m.evaluation_id === "eval-0028" && m.table_name === "users" && m.column_name === "city",
    )?.column_kind;
    expect(routeDisagreement(routes.city, kind)).toBe("text_not_from_pool");
  });

  it("the sweeps launches carry the snapshot, plan included, in their registry rows", () => {
    for (const spec of SWEEP_SPECS.filter((s) => s.tables.includes("users"))) {
      const row = latest.get(spec.id)!;
      expect(row.params_source, spec.id).toBe("validation_runs");
      const plan = parseGenerationPlan(row.generation_params);
      expect(columnRoutes(plan, row.tables[0]!.landing_table).city, spec.id).toBe("freetext_llm_pool");
    }
  });

  it(`${ROUTES_EVALUATION}: a model wrote city, the evaluator scored it as categorical, and adherence fails`, () => {
    const metrics = data.metrics.filter((m) => m.evaluation_id === ROUTES_EVALUATION && m.column_name === "city");
    expect(new Set(metrics.map((m) => m.column_kind))).toEqual(new Set(["categorical"]));
    const adherence = metrics.find((m) => m.metric_id === "field.category_adherence")!;
    expect(adherence.status).toBe("fail");
    // The text readings did not run on it.
    expect(metrics.some((m) => m.metric_id === "column.distinct_ceiling_hit")).toBe(false);
    const row = latest.get(ROUTES_EVALUATION)!;
    expect(row.evaluator_version).toBe("0.1.0");
    const routes = columnRoutes(parseGenerationPlan(row.generation_params), row.tables[0]!.landing_table);
    expect(routeDisagreement(routes.city, adherence.column_kind)).toBe("pool_scored_categorical");
  });

  it("a model-written column's pool is in the store under the table's digest and the launch's model_uri", () => {
    // The mock records no pool cache key (cache_keys is empty): the key is the model weights URI.
    const row = latest.get(ROUTES_EVALUATION)!;
    const users = row.tables[0]!;
    const pool = data.pools.find(
      (p) => p.reference_digest === users.reference_digest && p.model_uri === row.llm_model_uri && p.column === "city",
    );
    expect(pool?.values.length).toBeGreaterThan(0);
    expect(pool!.target).toBeGreaterThanOrEqual(pool!.values.length);
  });
});

describe("rules within a row in the mock (ADR 0051 D3)", { timeout: 60_000 }, () => {
  it(`${RULES_EVALUATION}: orders' three order rules, broken by b1's independent marginals, kept by the source`, () => {
    const rows = data.metrics.filter((m) => m.evaluation_id === RULES_EVALUATION);
    expect(latest.get(RULES_EVALUATION)!.catalogue_version).toBe("1.1.0");
    expect(rows.every((m) => m.table_name === "orders")).toBe(true);
    const rules = rows.filter((m) => m.metric_id === "pair.rule_violation_rate");
    expect(rules.map((m) => (m.detail as { rule_id: string }).rule_id).sort()).toEqual([
      "ordered: created_at, delivered_at",
      "ordered: created_at, shipped_at",
      "ordered: shipped_at, delivered_at",
    ]);
    for (const m of rules) {
      expect(m.baseline_value, m.column_name!).toBe(0);
      expect(m.value!, m.column_name!).toBeGreaterThan(0.05);
      expect(m.status).toBe("fail");
      expect(m.level).toBe("pair");
    }
    const max = rows.find((m) => m.metric_id === "table.rule_violation_max")!;
    expect(max.value).toBe(Math.max(...rules.map((m) => m.value!)));
    expect(max.detail).toMatchObject({ rules: 3, rules_counted: 3, rules_broken: 3 });
    // Only orders' source obeys a rule; an evaluation under catalogue 0.9.0 (eval-0001 … 0010) has none.
    const ruled = data.metrics.filter((m) => m.metric_id.includes("rule_violation"));
    expect(new Set(ruled.map((m) => m.table_name))).toEqual(new Set(["orders"]));
    expect(ruled.every((m) => latest.get(m.evaluation_id)!.catalogue_version === "1.1.0")).toBe(true);
  });
});
