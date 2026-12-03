/**
 * The BigQuery provider pointed at an emulator on this machine
 * (`BQ_EMULATOR_HOST`, the local stack's history: ADR 0047). What changes is
 * only how a request reaches it: the endpoint, no credentials, and parameters
 * written out as typed literals, because the emulator does not implement typed
 * query parameters. The read-only check, the dry run and the bytes cap stay.
 */
import { PassThroughClient } from "google-auth-library";
import { describe, expect, it } from "vitest";
import { z } from "zod";

import { loadConfig } from "../config";
import { QUERIES } from "../queries/registry";
import { bigQueryOptions, BigQueryProvider, inlineParams, type BigQueryClient } from "./bigquery";
import { newContext } from "./types";

const HOST = "http://127.0.0.1:9051";
const emulated = loadConfig({
  DATA_SOURCE: "bigquery",
  GCP_PROJECT: "sdfb-local",
  BQ_EMULATOR_HOST: HOST,
  LOG_LEVEL: "silent",
});
const live = loadConfig({ DATA_SOURCE: "bigquery", GCP_PROJECT: "demo-project", LOG_LEVEL: "silent" });

describe("BQ_EMULATOR_HOST", () => {
  it("is a loopback http address, or the server does not start", () => {
    expect(emulated.BQ_EMULATOR_HOST).toBe(HOST);
    for (const host of ["http://localhost:9051", "http://[::1]:9051"])
      expect(loadConfig({ DATA_SOURCE: "bigquery", GCP_PROJECT: "sdfb-local", BQ_EMULATOR_HOST: host })).toBeTruthy();
    for (const host of [
      "http://10.0.0.5:9051",
      "https://127.0.0.1:9051",
      "http://127.0.0.1:9051/bigquery/v2",
      "http://bigquery.googleapis.com:80",
      "127.0.0.1:9051",
    ])
      expect(
        () => loadConfig({ DATA_SOURCE: "bigquery", GCP_PROJECT: "sdfb-local", BQ_EMULATOR_HOST: host }),
        host,
      ).toThrow(/BQ_EMULATOR_HOST/);
  });

  it("means nothing to the mock, and says so", () => {
    expect(() => loadConfig({ BQ_EMULATOR_HOST: HOST })).toThrow(/DATA_SOURCE=bigquery/);
  });

  it("gives the client that endpoint and an auth client that adds no credentials", async () => {
    const options = await bigQueryOptions(emulated);
    expect(options.apiEndpoint).toBe(HOST);
    expect(options.authClient).toBeInstanceOf(PassThroughClient);
    expect(options.projectId).toBe("sdfb-local");
  });

  it("leaves a real project's client exactly as it was", async () => {
    expect(await bigQueryOptions(live)).toEqual({ projectId: "demo-project", location: "europe-west3" });
  });
});

describe("inlineParams", () => {
  const types = {
    engine: ["STRING"] as [string],
    num_rows: ["INT64"] as [string],
    from: "STRING",
    similarity_min: "FLOAT64",
    limit: "INT64",
    q: "STRING",
  };

  it("writes a NULL with its type, so an unset filter still type-checks", () => {
    expect(inlineParams("@from IS NULL OR t >= TIMESTAMP(@from)", { from: null }, types)).toBe(
      "CAST(NULL AS STRING) IS NULL OR t >= TIMESTAMP(CAST(NULL AS STRING))",
    );
    expect(inlineParams("@similarity_min", {}, types)).toBe("CAST(NULL AS FLOAT64)");
  });

  it("writes an array with its element type, empty or not", () => {
    expect(inlineParams("UNNEST(@engine), UNNEST(@num_rows)", { engine: [], num_rows: [] }, types)).toBe(
      "UNNEST(ARRAY<STRING>[]), UNNEST(ARRAY<INT64>[])",
    );
    expect(
      inlineParams("UNNEST(@engine), UNNEST(@num_rows)", { engine: ["b1_rag", "b2"], num_rows: [5000] }, types),
    ).toBe('UNNEST(ARRAY<STRING>["b1_rag", "b2"]), UNNEST(ARRAY<INT64>[5000])');
  });

  it("never lets a value end its own literal", () => {
    const hostile = `x'; DROP TABLE t; -- "quoted" \\ back\nline @from`;
    const sql = inlineParams("STRPOS(x, @q) > 0 AND @from IS NULL", { q: hostile, from: null }, types);
    // One literal, JSON-escaped; the `@from` inside the value is text, not a parameter.
    expect(sql).toBe(`STRPOS(x, ${JSON.stringify(hostile)}) > 0 AND CAST(NULL AS STRING) IS NULL`);
    expect(sql.match(/CAST\(NULL AS STRING\)/g)).toHaveLength(1);
  });

  it("accepts a number only as a number", () => {
    expect(inlineParams("LIMIT @limit", { limit: 25 }, types)).toBe("LIMIT 25");
    expect(inlineParams("@similarity_min", { similarity_min: 0.3 }, types)).toBe("0.3");
    for (const bad of ["25; DROP TABLE t", Number.NaN, 2.5, {}])
      expect(() => inlineParams("LIMIT @limit", { limit: bad }, types), JSON.stringify(bad)).toThrow(/limit/);
    expect(() => inlineParams("UNNEST(@engine)", { engine: [7] }, types)).toThrow(/engine/);
  });

  it("refuses a name the query does not declare", () => {
    expect(() => inlineParams("WHERE a = @nope", {}, types)).toThrow(/@nope/);
  });

  it("covers every parameter of every named query", () => {
    const datasets = { quality: "sdfb-local.synthetic_data_quality", rag: "sdfb-local.synthetic_rag" };
    for (const [name, query] of Object.entries(QUERIES)) {
      const sql = inlineParams(query.sql(datasets, {}), {}, query.types);
      expect(sql, name).not.toMatch(/@[A-Za-z_]/);
    }
  });
});

describe("the provider on an emulator", () => {
  it("sends literals instead of parameters, after a dry run, under the same cap", async () => {
    const calls: Record<string, unknown>[] = [];
    const client: BigQueryClient = {
      createQueryJob(options) {
        calls.push(options);
        return Promise.resolve([
          {
            metadata: { statistics: { totalBytesProcessed: "10" } },
            getQueryResults: () => Promise.resolve([[{ runs: "3" }]]),
          },
        ]);
      },
    };
    const provider = new BigQueryProvider(emulated, () => Promise.resolve(client));
    const rows = await provider.run("runs.count", {}, z.array(z.object({ runs: z.number() })), newContext());
    expect(rows).toEqual([{ runs: 3 }]);
    expect(calls).toHaveLength(2);
    expect(calls[0]?.dryRun).toBe(true);
    for (const call of calls) {
      expect(call.params).toBeUndefined();
      expect(call.types).toBeUndefined();
      expect(String(call.query)).not.toMatch(/@[A-Za-z_]/);
      expect(call.maximumBytesBilled).toBe(String(emulated.MAX_BYTES_BILLED));
    }
  });
});
