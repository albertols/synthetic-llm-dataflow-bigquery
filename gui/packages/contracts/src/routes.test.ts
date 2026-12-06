import { describe, expect, it } from "vitest";

import { EMPTY_RECORD_COLUMNS, buildGenerationRecord } from "./record";
import { columnRoutes, mergePlans, parseGenerationPlan, routeDisagreement } from "./routes";
import type { ValidationRunsRow } from "../generated/schemas";

const snapshot = (plan: unknown) => ({ config_version: 1, values: {}, derived: { generation_plan: plan } });

describe("the engine's routes (ADR 0051)", () => {
  it("reads derived.generation_plan by the dotted landing table, as Python's column_routes", () => {
    const plan = parseGenerationPlan(
      snapshot({
        "p:ds.users": { city: "freetext_llm_pool", age: "numeric" },
        "p.ds.orders": { user_id: "foreign_key" },
      }),
    );
    expect(columnRoutes(plan, "p.ds.users")).toEqual({ city: "freetext_llm_pool", age: "numeric" });
    expect(columnRoutes(plan, "p:ds.orders")).toEqual({ user_id: "foreign_key" });
    expect(columnRoutes(plan, "p.ds.other")).toEqual({});
    expect(columnRoutes(plan, null)).toEqual({});
  });

  it("is tolerant: no plan, a plan of the wrong shape and entries that are not strings read as nothing", () => {
    expect(parseGenerationPlan(null)).toEqual({});
    expect(parseGenerationPlan({ derived: null })).toEqual({});
    expect(parseGenerationPlan(snapshot(["p.ds.users"]))).toEqual({});
    expect(parseGenerationPlan(snapshot({ "p.ds.users": "freetext_llm_pool" }))).toEqual({});
    expect(parseGenerationPlan(snapshot({ "p.ds.users": { city: 3, age: "", state: "categorical" } }))).toEqual({
      "p.ds.users": { state: "categorical" },
    });
  });

  it("merges plans with the first one naming a table winning it", () => {
    expect(
      mergePlans({ "p.ds.a": { x: "numeric" } }, { "p:ds.a": { x: "categorical" }, "p.ds.b": { y: "temporal" } }, null),
    ).toEqual({ "p.ds.a": { x: "numeric" }, "p.ds.b": { y: "temporal" } });
  });

  it("flags only the two disagreements that change what the scores mean", () => {
    expect(routeDisagreement("freetext_llm_pool", "categorical")).toBe("pool_scored_categorical");
    expect(routeDisagreement("shape_expansion", "text")).toBe("text_not_from_pool");
    expect(routeDisagreement("categorical", "text")).toBe("text_not_from_pool");
    expect(routeDisagreement("freetext_llm_pool", "text")).toBeNull();
    expect(routeDisagreement("freetext_llm_pool", "identifier")).toBeNull();
    expect(routeDisagreement("numeric", "numeric")).toBeNull();
    expect(routeDisagreement(null, "categorical")).toBeNull();
    expect(routeDisagreement("freetext_llm_pool", null)).toBeNull();
  });

  it("the record unions every batch job's plan (one snapshot per job)", () => {
    const row = (run_id: string, plan: unknown): ValidationRunsRow =>
      ({ ...EMPTY_RECORD_COLUMNS, run_id, landing_table: null, config: JSON.stringify(snapshot(plan)) }) as never;
    const record = buildGenerationRecord(
      { evaluation_id: "e", run_ids: ["B-b00-00-a", "B-b01-00-b"], base_run_id: "B", generation_job_id: null },
      [row("B-b01-00-b", { "p.ds.b": { y: "freetext_llm_pool" } }), row("B-b00-00-a", { "p.ds.a": { x: "numeric" } })],
    );
    expect(record.generation_plan).toEqual({ "p.ds.a": { x: "numeric" }, "p.ds.b": { y: "freetext_llm_pool" } });
    expect(
      buildGenerationRecord({ evaluation_id: "e", run_ids: [], base_run_id: null, generation_job_id: null }, [])
        .generation_plan,
    ).toEqual({});
  });
});
