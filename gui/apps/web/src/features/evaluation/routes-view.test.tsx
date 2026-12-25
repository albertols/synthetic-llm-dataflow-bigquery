/**
 * ADR 0051 D4 in the run view: the engine's route beside the evaluator's kind, a flag where they disagree in a way
 * that changes the scores, the sentences that no longer call a model-written column categorical, and a launch with
 * no recorded plan reading as before.
 */
import type { EvaluationDetail } from "@contracts/api";
import { configure, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { findings, interpretRow } from "./lib/interpret";
import { columnSummaries } from "./lib/model";
import { explainStatus } from "./lib/reading";
import { evaluationRoutes, NO_ROUTES } from "./lib/routes";
import { evaluation, generationRecord, metric, rollups, tableEntry } from "./test/fixtures";
import { pageOf, renderAt, stubApi } from "./test/harness";

configure({ asyncUtilTimeout: 15_000 });
vi.setConfig({ testTimeout: 60_000 });

vi.mock("@/components/EChartCanvas", () => ({
  default: ({ ariaLabel }: { ariaLabel: string }) => <div data-testid="echart" aria-label={ariaLabel} />,
}));

const LANDING = "demo-project.synthetic_data.users";
const PLAN = {
  [LANDING]: { city: "freetext_llm_pool", first_name: "shape_expansion", age: "numeric", state: "categorical" },
};
const snapshot = { config_version: 1, values: { generation: { seed: "1" } }, derived: { generation_plan: PLAN } };

function routesDetail(generationParams: unknown = null): EvaluationDetail {
  const metrics = [
    metric("field.category_adherence", {
      column_name: "city",
      column_kind: "categorical",
      value: 0.41,
      ci_low: 0.4,
      ci_high: 0.42,
      noise_floor_method: "wilson",
      score: 0,
      status: "fail",
    }),
    metric("field.substantive_copy_rate", {
      column_name: "city",
      column_kind: "categorical",
      value: 0.02,
      score: null,
      status: "info",
    }),
    metric("column.length_ks", {
      column_name: "first_name",
      column_kind: "text",
      value: 0.01,
      noise_floor: 0.02,
      noise_floor_method: "ks_two_sample",
    }),
    metric("column.ks", { column_name: "age", column_kind: "numeric", value: 0.004, noise_floor: 0.005 }),
    metric("column.tvd", { column_name: "state", column_kind: "categorical", value: 0.01, noise_floor: 0.02 }),
    ...rollups("users"),
  ];
  return {
    evaluation: evaluation({ tables: [tableEntry("users")], generation_params: generationParams as never }),
    events: [],
    metrics,
    profiles: [],
    flags: [],
  };
}

function stubRun(detail: EvaluationDetail, plan: Record<string, Record<string, string>> = {}) {
  const id = detail.evaluation.evaluation_id;
  return stubApi({
    [`/api/evaluations/${id}`]: detail,
    "/api/evaluations": pageOf(detail.evaluation),
    "/api/relationships": { models: [] },
    [`/api/evaluations/${id}/profiles`]: [],
    [`/api/evaluations/${id}/adjustments`]: {
      evaluation_id: id,
      model_adjustments: [],
      generation_job_evaluation_id: null,
    },
    [`/api/evaluations/${id}/record`]: { ...generationRecord(), evaluation_id: id, generation_plan: plan },
  });
}

describe("where the routes come from", () => {
  it("reads the registry row's snapshot first, else the record's plan, else nothing", () => {
    const fromRegistry = evaluationRoutes(routesDetail(snapshot).evaluation, null);
    expect(fromRegistry.source).toBe("registry");
    expect(fromRegistry.byTable.get("users")?.city).toBe("freetext_llm_pool");
    const fromRecord = evaluationRoutes(routesDetail().evaluation, { generation_plan: PLAN });
    expect(fromRecord.source).toBe("record");
    expect(fromRecord.byTable.get("users")?.age).toBe("numeric");
    // A flat pre-record generation_params and an empty record: an old launch, routes unknown.
    expect(evaluationRoutes(routesDetail({ seed: "1", engine: "b1_rag" }).evaluation, { generation_plan: {} })).toBe(
      NO_ROUTES,
    );
  });

  it("gives each column its route and the disagreement that matters", () => {
    const summaries = columnSummaries(
      routesDetail(snapshot).metrics,
      evaluationRoutes(routesDetail(snapshot).evaluation, null),
    );
    const by = new Map(summaries.map((s) => [s.column, s]));
    expect(by.get("city")).toMatchObject({
      kind: "categorical",
      route: "freetext_llm_pool",
      disagreement: "pool_scored_categorical",
    });
    expect(by.get("first_name")).toMatchObject({
      kind: "text",
      route: "shape_expansion",
      disagreement: "text_not_from_pool",
    });
    expect(by.get("age")).toMatchObject({ route: "numeric", disagreement: null });
    expect(by.get("state")).toMatchObject({ route: "categorical", disagreement: null });
    // Without routes: the kind alone, as before.
    expect(columnSummaries(routesDetail().metrics).every((s) => s.route === null && s.disagreement === null)).toBe(
      true,
    );
  });
});

describe("sentences about a column a model wrote", () => {
  const detail = routesDetail(snapshot);
  const adherence = detail.metrics[0]!;
  const copy = detail.metrics[1]!;

  it("category adherence on a pool column says the invented values are expected, not a hallucinated label", () => {
    const text = interpretRow(adherence, null, null, "freetext_llm_pool");
    expect(text).toMatch(/A model wrote this column \(pool\).*expected, not a defect/);
    expect(text).not.toMatch(/hallucinated label/);
    expect(explainStatus(adherence, undefined, "freetext_llm_pool")).toMatch(
      /→ FAIL\..* A model wrote this column \(pool\)/,
    );
    // Without the route the catalogue's reading stays.
    expect(interpretRow(adherence)).toMatch(/hallucinated label/);
  });

  it("the copy rate's INFO names the kind as the evaluator's, and a model-written column as such", () => {
    expect(interpretRow(copy)).toMatch(/the evaluator scored this column as categorical\.$/);
    expect(interpretRow(copy)).not.toMatch(/this column is categorical/);
    expect(interpretRow(copy, null, null, "freetext_llm_pool")).toMatch(
      /scored this column as categorical, but a model wrote it \(pool\), so this is the copy rate of model-written text/,
    );
    expect(explainStatus(copy, undefined, "freetext_llm_pool")).toMatch(
      /^INFO, whatever the rate: the evaluator scored this column as categorical — .*but a model wrote it \(pool\)/,
    );
  });

  it("findings carry the route of each row's column", () => {
    const list = findings(detail, [], undefined, evaluationRoutes(detail.evaluation, null));
    const city = list.find((f) => f.metricId === "field.category_adherence")!;
    expect(city.text).toMatch(/A model wrote this column \(pool\)/);
  });
});

describe("the heatmap and the drawer", () => {
  it("show the kind and the route side by side, with a flag and its sentence", async () => {
    stubRun(routesDetail(snapshot));
    const user = userEvent.setup();
    renderAt("/evaluation/eval-t001?tab=columns");
    const heatmap = await screen.findByRole("table", { name: /Columns by metric/ });
    const city = within(heatmap).getByRole("button", { name: /Open users\.city/ });
    expect(city).toHaveAccessibleName(
      /scored as categorical; engine model pool: written by the model \(pool\); flag: a model wrote it; scored as categorical/,
    );
    expect(city).toHaveTextContent("categorical · model pool");
    expect(city.querySelector('[data-flag="pool_scored_categorical"]')).not.toBeNull();
    const age = within(heatmap).getByRole("button", { name: /Open users\.age/ });
    expect(age).toHaveTextContent("numeric · sampled");
    expect(age.querySelector("[data-flag]")).toBeNull();
    expect(
      within(heatmap)
        .getByRole("button", { name: /Open users\.first_name/ })
        .querySelector('[data-flag="text_not_from_pool"]'),
    ).not.toBeNull();

    await user.click(city);
    const drawer = await screen.findByRole("dialog", { name: /users\.city/ });
    expect(within(drawer).getByTestId("drawer-route")).toHaveTextContent("written by the model (pool)");
    expect(within(drawer).getByText(/A model wrote it; scored as categorical/)).toBeInTheDocument();
    expect(
      within(drawer).getAllByText(/category adherence counts every value the model invented/).length,
    ).toBeGreaterThan(0);
    expect(within(drawer).getByText(/read from the registry row's snapshot/)).toBeInTheDocument();
  });

  it("read the route from the record when the registry row carries no snapshot", async () => {
    stubRun(routesDetail(), PLAN);
    const user = userEvent.setup();
    renderAt("/evaluation/eval-t001?tab=columns&column=users.first_name");
    const drawer = await screen.findByRole("dialog", { name: /users\.first_name/ });
    expect(await within(drawer).findByText(/Scored as free text; no model wrote it/)).toBeInTheDocument();
    expect(within(drawer).getByText(/read from the launch's validation_runs rows/)).toBeInTheDocument();
    void user;
  });

  it("an old launch with no plan shows the kind alone and says the route was not recorded", async () => {
    stubRun(routesDetail());
    renderAt("/evaluation/eval-t001?tab=columns&column=users.city");
    const drawer = await screen.findByRole("dialog", { name: /users\.city/ });
    expect(within(drawer).getByTestId("drawer-route")).toHaveTextContent("not recorded");
    expect(within(drawer).getByText(/The launch recorded no plan/)).toBeInTheDocument();
    expect(within(drawer).queryByText(/A model wrote it; scored as categorical/)).toBeNull();
    const heatmap = screen.getByRole("table", { name: /Columns by metric/, hidden: true });
    expect(within(heatmap).getByRole("button", { name: /Open users\.city/, hidden: true })).toHaveTextContent(
      /categorical$/,
    );
  });
});
