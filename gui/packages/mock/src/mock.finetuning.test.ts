/**
 * The mock's fine-tuning rows (ADR 0056): every row is one the generated schemas allow, the five
 * launches hold the cases the FINE-TUNING section has a view for, and the numbers obey the rules
 * the section reads them by (rows sum; the server's figures ride on the sampling rows only).
 */
import { describe, expect, it } from "vitest";

import {
  adapterFitsRowSchema,
  buildAdapterDetails,
  buildJob,
  parseCurve,
  servingTelemetryRowSchema,
  summarizeAdapters,
  summarizeServing,
  parseFitSummary,
  slimFit,
  validationRunsRowSchema,
} from "@synthetic-platform/contracts";

import { createFineTuningMock, FT_ENGINE, FT_LAUNCHES, getFineTuningMock, mockAdapterKey } from "./finetuning";

const data = createFineTuningMock();
const table = (fqn: string | null) => (fqn ?? "").split(".").pop()!;
const outcomesOf = (launch: number) => {
  const base = data.adapterFits.filter((row) => row.created_at.startsWith(FT_LAUNCHES[launch]!.at.slice(0, 10)));
  return Object.fromEntries(base.map((row) => [table(row.landing_table), row.outcome]));
};

/** A 15–16 digit INTEGER run (the precheck's card rule). */
const CARD_LIKE = /(?<![\w.-])\d{15,16}(?![\w.-])/;

describe("the fine-tuning mock", () => {
  it("holds rows the generated schemas allow", () => {
    expect(data.adapterFits.length).toBeGreaterThan(10);
    expect(data.servingTelemetry.length).toBeGreaterThan(50);
    for (const row of data.adapterFits) expect(adapterFitsRowSchema.safeParse(row).error).toBeUndefined();
    for (const row of data.servingTelemetry) expect(servingTelemetryRowSchema.safeParse(row).error).toBeUndefined();
    for (const row of data.validationRuns) expect(validationRunsRowSchema.safeParse(row).error).toBeUndefined();
  });

  it("is the same on every build, and built once a process", () => {
    expect(createFineTuningMock()).toEqual(data);
    expect(getFineTuningMock()).toBe(getFineTuningMock());
  });

  it("carries nothing shaped like a card number", () => {
    const text = JSON.stringify(data);
    expect(CARD_LIKE.exec(text)?.[0]).toBeUndefined();
  });

  it("first launch: a fit that ran to its end, one the cap cut, one that failed, one older than the table, one with no model", () => {
    expect(outcomesOf(0)).toEqual({
      distribution_centers: "no_model",
      products: "reused",
      users: "trained",
      orders: "trained",
      order_items: "failed",
    });
    const fits = data.adapterFits.filter((row) => row.launch_run_id === data.adapterFits[0]!.launch_run_id);
    const of = (name: string) => fits.find((row) => table(row.landing_table) === name)!;
    // A wide table's step costs more: the cap ends it; a narrow one runs its planned steps.
    expect(of("users").stopped_by).toBe("seconds");
    expect(of("users").optimizer_steps!).toBeLessThan(of("users").planned_steps!);
    expect(of("orders").stopped_by).toBe("records");
    expect(of("orders").optimizer_steps).toBe(of("orders").planned_steps);
    expect(of("order_items")).toMatchObject({ fit_status: "failed", adapter_method: null });
    expect(of("order_items").fit_reason).toContain("out of memory");
    // Found in the store, never seen trained: no curve, no parameter count, nobody to name.
    expect(of("products")).toMatchObject({ progress: null, model_parameters: null, trained_by_job_id: null });
    expect(of("products").loss_first).not.toBeNull();
    expect(of("distribution_centers")).toMatchObject({ adapter_key: null, model_columns: 0 });
  });

  it("second launch: every adapter is reused, and the fit that failed is tried again", () => {
    expect(outcomesOf(1)).toEqual({
      distribution_centers: "no_model",
      products: "reused",
      users: "reused",
      orders: "reused",
      order_items: "trained",
    });
    const reused = data.adapterFits.find(
      (row) => row.outcome === "reused" && table(row.landing_table) === "users" && row.trained_by_job_id,
    )!;
    const trained = data.adapterFits.find(
      (row) => row.outcome === "trained" && row.adapter_key === reused.adapter_key,
    )!;
    // A reuse names the job that trained what it found.
    expect(reused.trained_by_job_id).toBe(trained.job_id);
    expect(reused.job_id).not.toBe(trained.job_id);
    expect(reused.progress).toBe(trained.progress);
  });

  it("third launch: other settings, so other keys and new fits; the cut fit now runs to its end", () => {
    expect(outcomesOf(2)).toEqual({ users: "trained", orders: "trained", order_items: "trained" });
    expect(mockAdapterKey(FT_LAUNCHES[2]!, "users")).not.toBe(mockAdapterKey(FT_LAUNCHES[0]!, "users"));
    const users = data.adapterFits.find(
      (row) => row.adapter_key === mockAdapterKey(FT_LAUNCHES[2]!, "users") && row.outcome === "trained",
    )!;
    expect(users).toMatchObject({ stopped_by: "records", adapter_rank: 16, fit_seconds_cap: 7200 });
  });

  it("fourth launch: fits and no serving row; fifth: another base model on another GPU", () => {
    const fourth = data.adapterFits.filter((row) => row.created_at.startsWith("2026-12-16"));
    expect(fourth.map((row) => row.outcome)).toEqual(["reused", "reused"]);
    expect(data.servingTelemetry.filter((row) => row.launch_run_id === fourth[0]!.launch_run_id)).toEqual([]);
    const fifth = data.adapterFits.filter((row) => row.created_at.startsWith("2026-12-17"));
    expect(new Set(fifth.map((row) => row.gpu_profile))).toEqual(new Set(["a100"]));
    expect(fifth[0]!.model_uri).toContain("tinyllama");
    expect(new Set(data.adapterFits.map((row) => row.engine))).toEqual(new Set([FT_ENGINE]));
  });

  it("writes a curve of one point a step whose two ends are the fit's first and last loss", () => {
    const row = data.adapterFits.find((r) => r.outcome === "trained" && r.progress)!;
    const curve = parseCurve(row.progress);
    expect(curve.length).toBeGreaterThan(20);
    expect(curve.length).toBeLessThanOrEqual(300);
    expect(curve[0]!.loss).toBe(row.loss_first);
    expect(curve[curve.length - 1]!.loss).toBe(row.loss_last);
    expect(curve[curve.length - 1]!.step).toBeLessThanOrEqual(row.optimizer_steps!);
    expect(Math.min(...curve.map((point) => point.loss!))).toBe(row.loss_min);
  });

  it("writes serving rows that add up, with the server's figures on the sampling rows only", () => {
    for (const row of data.servingTelemetry) {
      expect(row.rows_drawn).toBe(row.rows_valid! + row.rows_rejected!);
      expect(row.requests).toBe(row.sequences);
      if (row.sampler) {
        expect(row.histograms).not.toBeNull();
        expect(row.samples).toBeGreaterThan(0);
      } else {
        expect([row.histograms, row.timeline, row.samples, row.gpu_utilisation_peak]).toEqual([null, null, null, null]);
      }
    }
    const job = data.servingTelemetry[0]!.job_id!;
    const rows = data.servingTelemetry.filter((row) => row.job_id === job);
    const summary = summarizeServing(rows);
    // One sampling process a worker, and its server's histograms count every request of the worker.
    expect(summary.workers).toHaveLength(FT_LAUNCHES[0]!.workers);
    expect(summary.histograms.e2e!.count).toBe(summary.runs.reduce((total, run) => total + run.requests, 0));
    // The unguided launch refuses a larger share than the guided ones.
    const share = (launchRunId: string | null) => {
      const runs = summarizeServing(data.servingTelemetry.filter((row) => row.launch_run_id === launchRunId)).runs;
      return runs.reduce((t, run) => t + run.rows_valid, 0) / runs.reduce((t, run) => t + run.rows_drawn, 0);
    };
    const guided = data.servingTelemetry[0]!.launch_run_id;
    const unguided = data.servingTelemetry.find((row) => row.guide === "off")!.launch_run_id;
    expect(share(unguided)).toBeLessThan(share(guided));
  });

  it("gives every fine-tuning view something to show", () => {
    const adapters = summarizeAdapters(
      data.adapterFits.filter((row) => row.adapter_key).map((row) => parseFitSummary(slimFit(row))),
    );
    // products (older than the table), users, orders, order_items under two settings, two tables on another model.
    expect(adapters.length).toBeGreaterThanOrEqual(8);
    expect(adapters.filter((adapter) => !adapter.trained_recorded)).toHaveLength(1);
    const reusedOften = adapters.find((adapter) => adapter.reuses >= 1 && adapter.trained_recorded)!;
    const [detail] = buildAdapterDetails(
      [reusedOften.adapter_key],
      data.adapterFits,
      data.servingTelemetry,
      data.validationRuns,
    );
    expect(detail!.fits.length).toBeGreaterThanOrEqual(2);
    expect(detail!.serving.length).toBeGreaterThanOrEqual(1);
    expect(detail!.runs.length).toBe(detail!.fits.length);
    const silent = data.adapterFits.find((row) => row.created_at.startsWith("2026-12-16"))!;
    const job = buildJob(
      silent.job_id!,
      data.adapterFits.filter((row) => row.job_id === silent.job_id).map(slimFit),
      data.servingTelemetry.filter((row) => row.job_id === silent.job_id),
      data.validationRuns.filter((row) => row.job_id === silent.job_id),
    );
    expect(job!.serving.rows).toBe(0);
    expect(job!.fits).toHaveLength(2);
    expect(job!.runs).toHaveLength(2);
  });
});
