/**
 * The model's pool in the column drawer (ADR 0051 D4): looked up by the table's reference digest, the record's pool
 * cache key (else the launch's model_uri) and the column, through the RAG page's `/api/rag/pools`; and what the
 * drawer says when the store cannot be read or holds no pool under the key.
 */
import type { EvaluationDetail, FreetextPool } from "@contracts/api";
import { configure, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { poolLookup } from "./lib/pools";
import { evaluation, generationRecord, metric, rollups, tableEntry } from "./test/fixtures";
import { pageOf, renderAt, stubApi } from "./test/harness";

configure({ asyncUtilTimeout: 15_000 });
vi.setConfig({ testTimeout: 60_000 });

vi.mock("@/components/EChartCanvas", () => ({
  default: ({ ariaLabel }: { ariaLabel: string }) => <div data-testid="echart" aria-label={ariaLabel} />,
}));

const MODEL = "gs://demo-bucket/synthetic/models/gemma4/gemma4-e4b/v1/";
const SALTED = `${MODEL}#pool-settings-1a2b3c`;
const DIGEST = "d".repeat(64);
const PLAN = { "demo-project.synthetic_data.users": { city: "freetext_llm_pool", age: "numeric" } };

function detail(cacheKey: string | null): EvaluationDetail {
  const snapshot = {
    config_version: 1,
    values: { serving: { model_uri: MODEL } },
    derived: { generation_plan: PLAN, cache_keys: cacheKey ? { freetext_pools: cacheKey } : {} },
  };
  return {
    evaluation: evaluation({
      tables: [tableEntry("users", { rows_synthetic: 1_000_000 })],
      llm_model_uri: MODEL,
      generation_params: snapshot as never,
    }),
    events: [],
    metrics: [
      metric("column.length_ks", { column_name: "city", column_kind: "text", value: 0.01, noise_floor: 0.02 }),
      metric("column.ks", { column_name: "age", column_kind: "numeric", value: 0.004, noise_floor: 0.005 }),
      ...rollups("users"),
    ],
    profiles: [],
    flags: [],
  };
}

const pool = (overrides: Partial<FreetextPool> = {}): FreetextPool => ({
  reference_digest: DIGEST,
  model_uri: SALTED,
  column: "city",
  target: 512,
  values: Array.from({ length: 400 }, (_, i) => `Town ${i + 1}`),
  stagnated: true,
  attempts: 9,
  distinct: 400,
  ...overrides,
});

function stubRun(d: EvaluationDetail, pools?: unknown) {
  const id = d.evaluation.evaluation_id;
  return stubApi({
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
    ...(pools === undefined ? {} : { "/api/rag/pools": pools }),
  });
}

describe("where a column's pool is stored", () => {
  it("the record's cache key, else the launch's model_uri; the table's digest and landed rows", () => {
    expect(poolLookup(detail(SALTED).evaluation, null, "users")).toEqual({
      digest: DIGEST,
      key: SALTED,
      keySource: "record",
      rows: 1_000_000,
      sourceTable: "users",
    });
    expect(poolLookup(detail(null).evaluation, null, "users")).toMatchObject({ key: MODEL, keySource: "model_uri" });
    // The registry row's params are flat (an older evaluator): the record route's snapshot holds the key.
    const flat = { ...detail(null).evaluation, generation_params: { seed: "" } as never };
    const record = { snapshot: { derived: { cache_keys: { freetext_pools: SALTED } } } };
    expect(poolLookup(flat, record, "users")).toMatchObject({ key: SALTED, keySource: "record" });
    expect(poolLookup(flat, null, "orders")).toMatchObject({ digest: null, sourceTable: "orders" });
  });
});

describe("the pool view in the drawer", () => {
  it("shows the pool against its target, stagnation, attempts, rows per value, values and a link", async () => {
    const { calls } = stubRun(detail(SALTED), [pool()]);
    renderAt("/evaluation/eval-t001?tab=columns&column=users.city");
    const drawer = await screen.findByRole("dialog", { name: /users\.city/ });
    const view = await within(drawer).findByTestId("pool-view");
    await waitFor(() => expect(within(view).getByText(/400 of 512/)).toBeInTheDocument());
    const request = calls.find((u) => u.pathname === "/api/rag/pools")!;
    expect(Object.fromEntries(request.searchParams)).toEqual({ digest: DIGEST, model_uri: SALTED, column: "city" });
    expect(within(view).getByText("stagnated")).toBeInTheDocument();
    expect(within(view).getByText(/9 \/ 8/)).toBeInTheDocument();
    // 1,000,000 landed rows over 400 values.
    expect(within(view).getByText("2.5K×")).toBeInTheDocument();
    expect(within(view).getByText("1,000,000 rows ÷ 400 values")).toBeInTheDocument();
    expect(within(view).getAllByRole("listitem")).toHaveLength(24);
    const link = within(view).getByRole("link", { name: /This pool on the RAG page/ });
    expect(link.getAttribute("href")).toMatch(/^\/rag\?/);
    expect(link.getAttribute("href")).toMatch(/#pools$/);
    expect(link.getAttribute("href")).toContain(`digest=${DIGEST}`);
    expect(within(view).getByText(/the record's pool cache key/)).toBeInTheDocument();
  });

  it("says when the store holds no pool under the launch's key", async () => {
    stubRun(detail(null), [pool({ model_uri: "gs://another/model/" })]);
    renderAt("/evaluation/eval-t001?tab=columns&column=users.city");
    const drawer = await screen.findByRole("dialog", { name: /users\.city/ });
    expect(await within(drawer).findByText("No pool stored under this launch's key")).toBeInTheDocument();
  });

  it("says when the store cannot be read (the local run history keeps no pools), and the drawer still renders", async () => {
    stubRun(detail(null));
    renderAt("/evaluation/eval-t001?tab=columns&column=users.city");
    const drawer = await screen.findByRole("dialog", { name: /users\.city/ });
    expect(await within(drawer).findByText("The pool store could not be read here")).toBeInTheDocument();
    expect(within(drawer).getByText(/the local run history keeps none/)).toBeInTheDocument();
    expect(within(drawer).getByRole("heading", { name: /All metrics/ })).toBeInTheDocument();
  });

  it("is not shown for a column the engine did not route to the model", async () => {
    const { calls } = stubRun(detail(SALTED), [pool()]);
    renderAt("/evaluation/eval-t001?tab=columns&column=users.age");
    const drawer = await screen.findByRole("dialog", { name: /users\.age/ });
    expect(await within(drawer).findByTestId("drawer-route")).toHaveTextContent("sampled from its numeric profile");
    expect(within(drawer).queryByTestId("pool-view")).toBeNull();
    expect(calls.some((u) => u.pathname === "/api/rag/pools")).toBe(false);
  });
});
