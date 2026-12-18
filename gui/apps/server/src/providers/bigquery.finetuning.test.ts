/**
 * The BigQuery provider's fine-tuning methods (ADR 0056) against a stubbed client: the same
 * answers as the mock from the same rows, parameters only, and the two telemetry tables treated
 * as what they are in a deployment, optional.
 */
import { bqTables, type BqField, type BqTableName } from "@synthetic-platform/contracts";
import { FT_LAUNCHES, getFineTuningMock, mockAdapterKey } from "@synthetic-platform/mock";
import { describe, expect, it } from "vitest";

import { loadConfig } from "../config";
import { BigQueryProvider, isMissingTable, missingTableWarning, type BigQueryClient } from "./bigquery";
import { MockProvider } from "./mock";
import { newContext } from "./types";

const config = loadConfig({
  DATA_SOURCE: "bigquery",
  GCP_PROJECT: "demo-project",
  MAX_BYTES_BILLED: "1000000000",
  LOG_LEVEL: "silent",
});
const mock = getFineTuningMock();

/** `BigQueryTimestamp.value` as the Node client builds it (see bigquery.contract.test.ts). */
function clientTimestamp(canonical: string): string {
  const [, head, frac] = /^(.*)\.(\d{6})Z$/.exec(canonical)!;
  return frac!.endsWith("000") ? `${head}.${frac!.slice(0, 3)}Z` : `${head}.${frac}000Z`;
}
function recorded(value: unknown, field: BqField): unknown {
  if (value === null || value === undefined) return null;
  if (field.type === "TIMESTAMP") return { value: clientTimestamp(value as string) };
  if (field.type === "INT64") return typeof value === "number" ? value.toFixed(0) : value;
  return value;
}
const tableRows = (table: BqTableName, rows: readonly object[], leaveOut: readonly string[] = []) =>
  rows.map((row) =>
    Object.fromEntries(
      (bqTables[table].fields as readonly BqField[])
        .filter((field) => !leaveOut.includes(field.name))
        .map((field) => [field.name, recorded((row as Record<string, unknown>)[field.name], field)]),
    ),
  );

interface Call {
  options: { query: string; params?: Record<string, unknown>; dryRun?: boolean; labels: { query: string } };
}

/** Answers each named query, given its bound parameters; an answer may throw, as a missing table does. */
function stubClient(answers: Record<string, (params: Record<string, unknown>) => unknown[]>) {
  const calls: Call[] = [];
  const client: BigQueryClient = {
    createQueryJob(options) {
      const call = { options } as unknown as Call;
      calls.push(call);
      const label = call.options.labels.query;
      const answer = Object.entries(answers).find(
        ([name]) => name.replace(/[^a-z0-9_-]/gi, "_").toLowerCase() === label,
      )?.[1];
      const rows = answer ? answer(call.options.params ?? {}) : [];
      return Promise.resolve([
        { metadata: { statistics: { totalBytesProcessed: "1000" } }, getQueryResults: () => Promise.resolve([rows]) },
      ]);
    },
  };
  return { client, calls };
}

const ofJob = (id: unknown) => (row: { job_id: string | null; launch_run_id: string | null; run_id: string }) =>
  row.job_id === id || row.launch_run_id === id || row.run_id === id;
const HEAVY_FIT = ["progress", "training"];
const HEAVY_SERVING = ["histograms", "timeline", "server", "extras"];

/** The live tables, holding the mock's rows. */
const LIVE = {
  "fits.forKeys": (p: Record<string, unknown>) =>
    tableRows(
      "adapter_fits",
      mock.adapterFits.filter((row) => (p.keys as string[]).includes(row.adapter_key ?? "")),
    ),
  "fits.forJob": (p: Record<string, unknown>) =>
    tableRows("adapter_fits", mock.adapterFits.filter(ofJob(p.id)), HEAVY_FIT),
  "serving.forAdapters": (p: Record<string, unknown>) =>
    tableRows(
      "serving_telemetry",
      mock.servingTelemetry.filter((row) => (p.keys as string[]).includes(row.adapter_key ?? "")),
      HEAVY_SERVING,
    ),
  "serving.forJob": (p: Record<string, unknown>) =>
    tableRows("serving_telemetry", mock.servingTelemetry.filter(ofJob(p.id))),
  "runs.list": (p: Record<string, unknown>) =>
    tableRows(
      "validation_runs",
      mock.validationRuns.filter((row) => (p.run_ids as string[]).includes(row.run_id)),
    ),
};

describe("the BigQuery provider's fine-tuning methods", { timeout: 60_000 }, () => {
  it("answers an adapter as the mock does, from recorded rows", async () => {
    const keys = [mockAdapterKey(FT_LAUNCHES[0]!, "users"), mockAdapterKey(FT_LAUNCHES[2]!, "orders")];
    const { client, calls } = stubClient(LIVE);
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const ctx = newContext();
    const live = await provider.adapters(keys, ctx);
    expect(live).toEqual(await new MockProvider().adapters(keys));
    expect(ctx.warnings).toEqual([]);
    // Three queries, each dry-run first; the keys travel as a parameter, never in the SQL.
    expect(calls.map((call) => [call.options.labels.query, !!call.options.dryRun])).toEqual([
      ["fits_forkeys", true],
      ["fits_forkeys", false],
      ["serving_foradapters", true],
      ["serving_foradapters", false],
      ["runs_list", true],
      ["runs_list", false],
    ]);
    for (const call of calls) for (const key of keys) expect(call.options.query).not.toContain(key);
    expect(calls[0]!.options.query).toContain("adapter_key IN UNNEST(@keys)");
    expect(calls[0]!.options.params!.keys).toEqual(keys);
  });

  it("answers a job as the mock does, by its job id or by its launch's run id", async () => {
    const row = mock.adapterFits[0]!;
    for (const id of [row.job_id!, row.launch_run_id!]) {
      const { client } = stubClient(LIVE);
      const provider = new BigQueryProvider(config, () => Promise.resolve(client));
      expect(await provider.fineTuningJob(id)).toEqual(await new MockProvider().fineTuningJob(id));
    }
  });

  it("is no job when neither table holds a row of it, and asks validation_runs nothing", async () => {
    const { client, calls } = stubClient(LIVE);
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    expect(await provider.fineTuningJob("not-a-job")).toBeNull();
    expect(calls.map((call) => call.options.labels.query)).not.toContain("runs_list");
    expect(await provider.adapters(["ffffffffffffffff"])).toEqual([]);
  });

  it("reads a project without serving_telemetry as one whose table is empty, and says which", async () => {
    const missing = () => {
      throw new Error(
        "Not found: Table demo-project:synthetic_data_quality.serving_telemetry was not found in location US",
      );
    };
    const { client } = stubClient({ ...LIVE, "serving.forAdapters": missing, "serving.forJob": missing });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const key = mockAdapterKey(FT_LAUNCHES[0]!, "users");
    const ctx = newContext();
    const [adapter] = await provider.adapters([key], ctx);
    // The fits and their runs are there; only what the missing table would have added is not.
    expect(adapter!.fits).toHaveLength(2);
    expect(adapter!.serving).toEqual([]);
    expect(ctx.warnings).toEqual([missingTableWarning("demo-project.synthetic_data_quality", "serving_telemetry")]);
    const job = await provider.fineTuningJob(mock.adapterFits[0]!.job_id!, ctx);
    expect(job!.serving.rows).toBe(0);
    expect(job!.fits).toHaveLength(5);
    // Said once a request, however many queries met it.
    expect(ctx.warnings).toHaveLength(1);
  });

  it("reads a project with neither table as one with no adapter yet", async () => {
    const missing = (table: string) => () => {
      throw new Error(`failed to analyze: Table not found: \`demo-project.synthetic_data_quality.${table}\``);
    };
    const { client } = stubClient({
      "fits.engines": missing("adapter_fits"),
      "fits.list": missing("adapter_fits"),
      "fits.forJob": missing("adapter_fits"),
      "serving.forJob": missing("serving_telemetry"),
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const ctx = newContext();
    expect(await provider.fineTuningEngines(ctx)).toEqual([]);
    expect(await provider.adapterFits({ limit: 1000 }, ctx)).toEqual([]);
    expect(await provider.fineTuningJob("any", ctx)).toBeNull();
    expect(ctx.warnings.map((warning) => warning.split(" (")[0])).toEqual([
      "table not found: demo-project.synthetic_data_quality.adapter_fits",
      "table not found: demo-project.synthetic_data_quality.serving_telemetry",
    ]);
  });

  it("lets every other failure be the query's own", async () => {
    const { client } = stubClient({
      "fits.engines": () => {
        throw new Error(
          "Access Denied: Table demo-project:synthetic_data_quality.adapter_fits: User does not have permission",
        );
      },
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    await expect(provider.fineTuningEngines()).rejects.toThrow("Access Denied");
  });

  it("knows a missing table by either wording, and only the table it asked about", () => {
    expect(
      isMissingTable(new Error("Not found: Table p:d.adapter_fits was not found in location EU"), "adapter_fits"),
    ).toBe(true);
    expect(isMissingTable(new Error("failed to analyze: Table not found: `p.d.adapter_fits`"), "adapter_fits")).toBe(
      true,
    );
    expect(isMissingTable(new Error("Not found: Table p:d.validation_runs"), "adapter_fits")).toBe(false);
    expect(isMissingTable(new Error("Not found: Dataset p:d"), "adapter_fits")).toBe(false);
    expect(isMissingTable("Table not found: adapter_fits", "adapter_fits")).toBe(true);
    // Short enough for a response header, which clips a finding at 200 characters.
    expect(missingTableWarning("demo-project.synthetic_data_quality", "serving_telemetry").length).toBeLessThan(200);
  });

  it("counts engines from the aggregate query's rows", async () => {
    const { client, calls } = stubClient({
      "fits.engines": () => [
        {
          engine: "b5_nemo_safe_synthesizer",
          adapters: "9",
          fits: "17",
          trained: "9",
          reused: "6",
          failed: "1",
          tables: "5",
          latest_at: { value: "2026-12-17T16:40:00.000Z" },
        },
      ],
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    expect(await provider.fineTuningEngines()).toEqual([
      {
        engine: "b5_nemo_safe_synthesizer",
        adapters: 9,
        fits: 17,
        trained: 9,
        reused: 6,
        failed: 1,
        tables: 5,
        latest_at: "2026-12-17T16:40:00.000000Z",
      },
    ]);
    expect(calls[0]!.options.query).toContain("GROUP BY engine");
  });
});
