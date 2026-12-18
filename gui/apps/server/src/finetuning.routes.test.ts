/**
 * The FINE-TUNING routes (ADR 0056) in mock mode, through Fastify `inject`, validated against the
 * contract's zod: the same schemas and the same builders serve the BigQuery provider.
 */
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  adapterDetailSchema,
  adapterFitSummarySchema,
  ADAPTERS_MAX,
  apiErrorSchema,
  fineTuningEnginesSchema,
  fineTuningJobSchema,
} from "@synthetic-platform/contracts";
import { FT_ENGINE, FT_LAUNCHES, getFineTuningMock, mockAdapterKey } from "@synthetic-platform/mock";
import type { FastifyInstance } from "fastify";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { z } from "zod";

import { buildApp } from "./app";
import { loadConfig } from "./config";
import { MockProvider } from "./providers/mock";

let app: FastifyInstance;
let staticDir: string;
const mock = getFineTuningMock();

beforeAll(async () => {
  staticDir = mkdtempSync(join(tmpdir(), "spa-"));
  writeFileSync(join(staticDir, "index.html"), "<!doctype html><title>Synthetic Platform</title><div id=root></div>");
  app = await buildApp({
    config: loadConfig({ LOG_LEVEL: "silent", STATIC_DIR: staticDir }),
    provider: new MockProvider(),
  });
}, 300_000);

afterAll(async () => {
  await app.close();
  rmSync(staticDir, { recursive: true, force: true });
});

const inject = (url: string) => app.inject({ method: "GET", url, headers: { host: "127.0.0.1:8787" } });

describe("the fine-tuning routes in mock mode", { timeout: 60_000 }, () => {
  it("/api/fine-tuning/engines counts each engine's adapters, rows and outcomes", async () => {
    const response = await inject("/api/fine-tuning/engines");
    expect(response.statusCode).toBe(200);
    expect(response.headers["x-data-source"]).toBe("mock");
    const { engines } = fineTuningEnginesSchema.parse(response.json());
    expect(engines).toHaveLength(1);
    const [engine] = engines;
    expect(engine!.engine).toBe(FT_ENGINE);
    expect(engine!.fits).toBe(mock.adapterFits.length);
    expect(engine!.adapters).toBe(new Set(mock.adapterFits.map((row) => row.adapter_key).filter(Boolean)).size);
    expect(engine!.trained + engine!.reused + engine!.failed).toBeLessThanOrEqual(engine!.fits);
    expect(engine!.failed).toBe(1);
  });

  it("/api/fine-tuning/fits lists rows newest first, without their curves, and filters by any of", async () => {
    const all = z.array(adapterFitSummarySchema).parse((await inject("/api/fine-tuning/fits?limit=5000")).json());
    expect(all).toHaveLength(mock.adapterFits.length);
    expect(all.map((row) => row.created_at)).toEqual([...all.map((row) => row.created_at)].sort().reverse());
    for (const row of all) {
      expect("progress" in row || "training" in row).toBe(false);
      expect(Array.isArray(row.target_modules)).toBe(true);
    }
    const reused = z
      .array(adapterFitSummarySchema)
      .parse((await inject("/api/fine-tuning/fits?outcome=reused,failed&limit=5000")).json());
    expect(new Set(reused.map((row) => row.outcome))).toEqual(new Set(["reused", "failed"]));
    const none = await inject("/api/fine-tuning/fits?engine=not-an-engine");
    expect(none.json()).toEqual([]);
    const two = z.array(adapterFitSummarySchema).parse((await inject("/api/fine-tuning/fits?limit=2")).json());
    expect(two.map((row) => row.run_id)).toEqual(all.slice(0, 2).map((row) => row.run_id));
    const bad = await inject("/api/fine-tuning/fits?limit=0");
    expect(bad.statusCode).toBe(400);
    apiErrorSchema.parse(bad.json());
  });

  it("/api/fine-tuning/adapters returns each adapter's lineage, what it wrote and its runs", async () => {
    const key = mockAdapterKey(FT_LAUNCHES[0]!, "users");
    const other = mockAdapterKey(FT_LAUNCHES[2]!, "users");
    const response = await inject(`/api/fine-tuning/adapters?keys=${other},${key},ffffffffffffffff`);
    expect(response.statusCode).toBe(200);
    const adapters = z.array(adapterDetailSchema).parse(response.json());
    // In the order asked; the key with no row is left out.
    expect(adapters.map((adapter) => adapter.adapter_key)).toEqual([other, key]);
    const lineage = adapters[1]!;
    expect(lineage.fits.map((fit) => fit.outcome)).toEqual(["trained", "reused"]);
    expect(lineage.fits[0]!.curve.length).toBeGreaterThan(20);
    expect(lineage.fits[0]!.training_args).toHaveProperty("max_steps");
    // One serving summary and one validation_runs row a job that used it.
    expect(lineage.serving.map((run) => run.run_id)).toEqual(lineage.fits.map((fit) => fit.run_id));
    expect(lineage.runs.map((run) => run.run_id)).toEqual(lineage.fits.map((fit) => fit.run_id));
    expect(lineage.runs[0]!.config).toContain("fit_seconds_cap");
  });

  it("/api/fine-tuning/adapters refuses no key, a malformed key and more than the compare view takes", async () => {
    for (const url of [
      "/api/fine-tuning/adapters",
      "/api/fine-tuning/adapters?keys=",
      "/api/fine-tuning/adapters?keys=a%27%3B%20DROP%20TABLE",
      `/api/fine-tuning/adapters?keys=${Array.from({ length: ADAPTERS_MAX + 1 }, (_, i) => `k${i}`).join(",")}`,
    ]) {
      const response = await inject(url);
      expect(response.statusCode, url).toBe(400);
      apiErrorSchema.parse(response.json());
    }
  });

  it("/api/fine-tuning/jobs/:id reads a job by its Dataflow id or by its launch's run id", async () => {
    const row = mock.adapterFits[0]!;
    const byJob = fineTuningJobSchema.parse((await inject(`/api/fine-tuning/jobs/${row.job_id}`)).json());
    const byLaunch = fineTuningJobSchema.parse((await inject(`/api/fine-tuning/jobs/${row.launch_run_id}`)).json());
    expect(byJob.job_id).toBe(row.job_id);
    expect(byJob.launch_run_id).toBe(row.launch_run_id);
    expect({ ...byLaunch, id: byJob.id }).toEqual(byJob);
    expect(byJob.fits.map((fit) => fit.outcome)).toEqual(["no_model", "reused", "trained", "trained", "failed"]);
    expect(byJob.runs).toHaveLength(FT_LAUNCHES[0]!.tables.length);
    // The tables that generated through an adapter, and one sampling process a worker.
    expect(byJob.serving.runs).toHaveLength(3);
    expect(byJob.serving.workers).toHaveLength(FT_LAUNCHES[0]!.workers);
    expect(byJob.serving.truncated).toBe(false);
    const requests = byJob.serving.runs.reduce((total, run) => total + run.requests, 0);
    expect(byJob.serving.histograms.e2e!.count).toBe(requests);
    expect(byJob.serving.timelines.every((timeline) => timeline.points.length > 0)).toBe(true);
    expect(byJob.serving.server).toMatchObject({ dtype: "bfloat16" });
  });

  it("/api/fine-tuning/jobs/:id still answers for a job that recorded no serving row, and 404s an unknown one", async () => {
    const silent = mock.adapterFits.find((row) => row.created_at.startsWith("2026-12-16"))!;
    const job = fineTuningJobSchema.parse((await inject(`/api/fine-tuning/jobs/${silent.job_id}`)).json());
    expect(job.serving.rows).toBe(0);
    expect(job.fits).toHaveLength(2);
    const unknown = await inject("/api/fine-tuning/jobs/not-a-job");
    expect(unknown.statusCode).toBe(404);
    expect(apiErrorSchema.parse(unknown.json()).message).toContain("not-a-job");
  });
});
