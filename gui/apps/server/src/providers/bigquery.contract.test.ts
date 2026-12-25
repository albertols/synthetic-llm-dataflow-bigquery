/**
 * The BigQuery provider against a stubbed client that returns rows in the
 * shapes `@google-cloud/bigquery` produces (BigQueryTimestamp objects, INT64
 * as strings, JSON as text). Asserts the safety contract — parameters only,
 * a dry run before every job, maximumBytesBilled on both, the cap enforced,
 * read-only SQL — and that normalized live rows validate against the same zod
 * as the mock (or fail loudly as a ContractError).
 */
import {
  bqTables,
  evaluationAdjustmentsSchema,
  evaluationDetailSchema,
  facetsSchema,
  type BqField,
  type BqTableName,
} from "@synthetic-platform/contracts";
import { getMockDataset } from "@synthetic-platform/mock";
import { describe, expect, it } from "vitest";

import { buildApp } from "../app";
import { loadConfig } from "../config";
import { assertReadOnly, QUERIES } from "../queries/registry";
import { BigQueryProvider, type BigQueryClient } from "./bigquery";
import { belongsToLaunch, MockProvider } from "./mock";
import { BytesCapError, ContractError, newContext } from "./types";

const config = loadConfig({
  DATA_SOURCE: "bigquery",
  GCP_PROJECT: "demo-project",
  MAX_BYTES_BILLED: "1000000000",
  LOG_LEVEL: "silent",
});

/**
 * `BigQueryTimestamp.value` as @google-cloud/bigquery builds it: `Date#toJSON` (three
 * digits) when the microseconds are whole milliseconds, else PreciseDate's nine digits.
 */
function clientTimestamp(canonical: string): string {
  const [, head, frac] = /^(.*)\.(\d{6})Z$/.exec(canonical)!;
  return frac!.endsWith("000") ? `${head}.${frac!.slice(0, 3)}Z` : `${head}.${frac}000Z`;
}

/** A value as the Node client returns it: TIMESTAMP objects, INT64 text, JSON text. */
function recorded(value: unknown, field: BqField): unknown {
  if (value === null || value === undefined) return null;
  if (field.mode === "REPEATED" && Array.isArray(value))
    return value.map((v) => recorded(v, { ...field, mode: "NULLABLE" }));
  switch (field.type) {
    case "TIMESTAMP":
      return { value: clientTimestamp(value as string) };
    case "INT64":
    case "INTEGER":
      return typeof value === "number" ? value.toFixed(0) : value;
    case "JSON":
      return JSON.stringify(value);
    case "RECORD":
      return recordedRow(value as Record<string, unknown>, field.fields ?? []);
    default:
      return value;
  }
}
function recordedRow(row: Record<string, unknown>, fields: readonly BqField[]) {
  return Object.fromEntries(fields.map((f) => [f.name, recorded(row[f.name], f)]));
}
const tableRows = (table: BqTableName, rows: readonly object[]) =>
  rows.map((r) => recordedRow(r as Record<string, unknown>, bqTables[table].fields as readonly BqField[]));

interface Call {
  options: Record<string, unknown>;
}

/** Answers each named query (identified by its label) with recorded-shape rows. */
function stubClient(answers: Record<string, () => unknown[]>, bytes = 12_345_678) {
  const calls: Call[] = [];
  const client: BigQueryClient = {
    createQueryJob(options) {
      calls.push({ options });
      const label = (options.labels as { query: string }).query;
      const answer = Object.entries(answers).find(
        ([name]) => name.replace(/[^a-z0-9_-]/gi, "_").toLowerCase() === label,
      )?.[1];
      return Promise.resolve([
        {
          metadata: { statistics: { totalBytesProcessed: String(bytes) } },
          getQueryResults: () => Promise.resolve([answer ? answer() : []]),
        },
      ]);
    },
  };
  return { client, calls };
}

const data = getMockDataset();
const latest = new Map(data.registry.map((r) => [r.evaluation_id, r]));
const evalRow = latest.get("eval-0021")!;

describe("the BigQuery provider", { timeout: 60_000 }, () => {
  it("parameterizes every filter, dry-runs first and caps bytes on both jobs", async () => {
    const summaries = [...latest.values()]
      .slice(0, 3)
      .map(({ generation_params: _g, evaluation_params: _e, ...r }) => ({ ...r, total_rows: 40 }));
    const { client, calls } = stubClient({
      "evaluations.list": () =>
        summaries.map((r) =>
          recordedRow(r, [
            ...(bqTables.evaluation_data_history.fields as readonly BqField[]),
            { name: "total_rows", type: "INT64", mode: "NULLABLE" },
          ]),
        ),
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const ctx = newContext();
    const injection = "x'; DROP TABLE t; --";
    const page = await provider.listEvaluations(
      {
        engine: ["b2_library"],
        q: injection,
        similarity_min: 0.3,
        sort: "overall_score",
        order: "asc",
        offset: 0,
        limit: 25,
      },
      ctx,
    );
    expect(page.total).toBe(40);
    expect(page.items).toHaveLength(3);
    // The registry's metrics_info (Ruling R37) reaches the list: the identity the list cell reads.
    for (const item of page.items) {
      expect(item.metrics_info, item.evaluation_id).not.toBeUndefined();
      if (item.metrics_total !== null)
        expect(
          (item.metrics_pass ?? 0) +
            (item.metrics_warn ?? 0) +
            (item.metrics_fail ?? 0) +
            (item.metrics_info ?? 0) +
            (item.metrics_not_evaluated ?? 0),
          item.evaluation_id,
        ).toBe(item.metrics_total);
    }
    expect(calls).toHaveLength(2);
    const [dry, run] = calls.map((c) => c.options);
    expect(dry!.dryRun).toBe(true);
    expect(run!.dryRun).toBeUndefined();
    for (const options of [dry!, run!]) {
      expect(options.maximumBytesBilled).toBe("1000000000");
      expect(options.useLegacySql).toBe(false);
      expect(options.location).toBe(config.BQ_LOCATION);
      const params = options.params as Record<string, unknown>;
      expect(params.engine).toEqual(["b2_library"]);
      expect(params.q).toBe(injection);
      expect(params.similarity_min).toBe(0.3);
      expect(params.tables).toEqual([]);
      expect(params.from).toBeNull();
      expect(Object.keys(options.types as object).sort()).toEqual(Object.keys(params).sort());
      const sql = options.query as string;
      expect(sql).not.toContain("b2_library");
      expect(sql).not.toContain("DROP");
      expect(sql).toContain("@engine");
      expect(sql).toContain("`demo-project.synthetic_data_quality.evaluation_latest`");
      expect(sql).toContain("ORDER BY overall_score ASC NULLS LAST");
    }
    expect(ctx.bytesEstimate).toBe(12_345_678);
    // The same query again is an LRU hit: no new job, no new bytes.
    const again = newContext();
    await provider.listEvaluations(
      {
        engine: ["b2_library"],
        q: injection,
        similarity_min: 0.3,
        sort: "overall_score",
        order: "asc",
        offset: 0,
        limit: 25,
      },
      again,
    );
    expect(calls).toHaveLength(2);
    expect(again).toEqual({ bytesEstimate: 0, queries: 1, cacheHits: 1, warnings: [] });
  });

  it("filters runs by launch with the mock's grammar, three-digit positions included (ADR 0045)", () => {
    const sql = QUERIES["runs.list"].sql({ quality: "p.q", rag: "p.r" });
    const pattern = /r'(\^[^']+\$)'/.exec(sql)?.[1];
    expect(pattern).toBeDefined();
    const bigquery = new RegExp(pattern!);
    const cases: [string, boolean][] = [
      ["B", true],
      ["B-07-T_A", true],
      ["B-100-T_A", true],
      ["B-b00-07-T_A", true],
      ["B-b03-100-T_A", true],
      ["B-7-T_A", false],
      ["B-bX-07-T_A", false],
      ["Bx-07-T_A", false],
    ];
    for (const [runId, belongs] of cases) {
      expect(belongsToLaunch(runId, "B"), runId).toBe(belongs);
      const rest = runId.startsWith("B-") ? runId.slice(2) : null;
      expect(runId === "B" || (rest !== null && bigquery.test(rest)), runId).toBe(belongs);
    }
  });

  it("selects metrics_info in every registry query (Ruling R37)", () => {
    for (const name of [
      "evaluations.list",
      "evaluations.events",
      "evaluations.latestByIds",
      "evaluations.slim",
    ] as const) {
      const query = QUERIES[name];
      expect(
        query.fields.map((f) => f.name),
        name,
      ).toContain("metrics_info");
      expect(query.sql({ quality: "p.q", rag: "p.r" })).not.toMatch(/EXCEPT \([^)]*metrics_info/);
    }
  });

  it("refuses a query the dry run prices above MAX_BYTES_BILLED, before running it", async () => {
    const { client, calls } = stubClient({}, 5_000_000_000);
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    await expect(provider.runs({ limit: 10 })).rejects.toBeInstanceOf(BytesCapError);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.options.dryRun).toBe(true);
  });

  it("normalizes recorded rows and validates them (detail, runs, rag chunks)", async () => {
    const id = evalRow.evaluation_id;
    const { client } = stubClient({
      "evaluations.events": () =>
        tableRows(
          "evaluation_data_history",
          data.registry.filter((r) => r.evaluation_id === id),
        ),
      "metrics.byEvaluation": () =>
        tableRows(
          "evaluation_metrics",
          data.metrics.filter((m) => m.evaluation_id === id),
        ),
      "profiles.byEvaluation": () =>
        tableRows(
          "evaluation_profiles",
          data.profiles.filter((p) => p.evaluation_id === id),
        ),
      "flags.byEvaluation": () =>
        tableRows(
          "evaluation_row_flags",
          data.flags.filter((f) => f.evaluation_id === id),
        ),
      "runs.list": () => tableRows("validation_runs", data.validationRuns.slice(0, 5)),
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const detail = await provider.getEvaluation(id);
    expect(evaluationDetailSchema.safeParse(detail).success).toBe(true);
    expect(detail!.evaluation.tables[0]!.rows_source).toBeTypeOf("number");
    expect(detail!.metrics.length).toBe(data.metrics.filter((m) => m.evaluation_id === id).length);
    expect(typeof detail!.profiles[0]!.payload).toBe("object");
    const runs = await provider.runs({ limit: 5 });
    expect(runs[0]!.dlq_by_rule_map).toEqual(JSON.parse(data.validationRuns[0]!.dlq_by_rule!));
  });

  it("adjustments: asks validation_runs with parameters only, and joins as the mock does (ADR 0038)", async () => {
    const id = "eval-0041";
    const events = data.registry.filter((r) => r.evaluation_id === id);
    const base = events[0]!.base_run_id!;
    const launchRuns = data.validationRuns.filter((r) => r.run_id.startsWith(`${base}-`));
    expect(launchRuns).toHaveLength(7);
    const { client, calls } = stubClient({
      "evaluations.events": () => tableRows("evaluation_data_history", events),
      "runs.forEvaluation": () => tableRows("validation_runs", launchRuns),
      "evaluations.byJobId": () => [{ evaluation_id: "eval-0042" }],
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const ctx = newContext();
    const live = (await provider.evaluationAdjustments(id, ctx))!;
    expect(evaluationAdjustmentsSchema.safeParse(live).success).toBe(true);
    // The recorded rows (INT64 text, BigQueryTimestamp objects) join to the same answer as the mock's.
    const mock = (await new MockProvider().evaluationAdjustments(id))!;
    expect(live.model_adjustments).toEqual(mock.model_adjustments);
    expect(live.generation_job_evaluation_id).toBe("eval-0042");
    expect(ctx).toMatchObject({ queries: 3, cacheHits: 0, bytesEstimate: 3 * 12_345_678 });

    const label = (c: Call) => (c.options.labels as { query: string }).query;
    const runsCalls = calls.filter((c) => label(c) === "runs_forevaluation");
    expect(runsCalls.map((c) => c.options.dryRun ?? false)).toEqual([true, false]);
    const final = events.at(-1)!;
    for (const { options } of runsCalls) {
      const params = options.params as Record<string, unknown>;
      expect(params.run_ids).toEqual([...final.run_ids].sort());
      expect(params.base_run_id).toBe(base);
      // Each landing table under both spellings a row may carry: dotted, and the Beam table spec.
      expect(params.landing_tables).toEqual(
        expect.arrayContaining(["demo-project.synthetic_data.E_TABLE", "demo-project:synthetic_data.E_TABLE"]),
      );
      expect(params.landing_tables).toHaveLength(14);
      // [generation_started_at, generation_finished_at + 1 h], microseconds kept.
      expect(params.from).toBe(final.generation_started_at);
      expect(Date.parse(params.to as string) - Date.parse(final.generation_finished_at!)).toBe(3_600_000);
      expect((params.to as string).slice(19)).toBe(final.generation_finished_at!.slice(19));
      expect(options.maximumBytesBilled).toBe("1000000000");
      const sql = options.query as string;
      expect(() => assertReadOnly(sql)).not.toThrow();
      expect(sql).not.toContain(base);
      expect(sql).not.toContain("E_TABLE");
      expect(sql).toContain("`demo-project.synthetic_data_quality.validation_runs`");
    }
    const jobCall = calls.find((c) => label(c) === "evaluations_byjobid" && !c.options.dryRun)!;
    expect(jobCall.options.params).toEqual({ job_id: final.generation_job_id, id });

    // No registry row: null (the route's 404), and validation_runs is never asked.
    const { client: empty, calls: none } = stubClient({});
    expect(await new BigQueryProvider(config, () => Promise.resolve(empty)).evaluationAdjustments("nope")).toBeNull();
    expect(none.map(label)).toEqual(["evaluations_events", "evaluations_events"]);
  });

  it("adjustments: a registry row with no id and no window asks validation_runs nothing", async () => {
    const final = data.registry.find((r) => r.evaluation_id === "eval-0041" && r.event === "FINAL")!;
    const bare = {
      ...final,
      base_run_id: null,
      generation_job_id: null,
      generation_started_at: null,
      generation_finished_at: null,
      run_ids: [],
      tables: final.tables.map((t) => ({ ...t, run_id: null })),
    };
    const { client, calls } = stubClient({ "evaluations.events": () => tableRows("evaluation_data_history", [bare]) });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const live = (await provider.evaluationAdjustments("eval-0041"))!;
    expect(new Set(live.model_adjustments.map((t) => t.verdict))).toEqual(new Set(["unknown"]));
    expect(live.generation_job_evaluation_id).toBeNull();
    expect(calls.map((c) => (c.options.labels as { query: string }).query)).toEqual([
      "evaluations_events",
      "evaluations_events",
    ]);
  });

  it("turns chunk rows into metadata plus Float32 vectors", async () => {
    const set = data.rag[0]!;
    const rows = set.chunks
      .slice(0, 20)
      .map((c, i) => ({ ...c, embedding: Array.from(set.vectors.subarray(i * set.dim, (i + 1) * set.dim)) }));
    const { client, calls } = stubClient({ "rag.chunks": () => tableRows("rag_chunks", rows) });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const chunks = await provider.ragChunks({
      digest: set.reference_digest,
      kind: "row_doc",
      embedder: "hashing-384/v1",
      limit: 20,
    });
    expect(chunks.dim).toBe(384);
    expect(chunks.meta).toHaveLength(20);
    expect(Array.from(chunks.vectors.subarray(0, 4))).toEqual(Array.from(set.vectors.subarray(0, 4)));
    const params = calls[1]!.options.params as Record<string, unknown>;
    expect(params).toMatchObject({ embedder: "hashing-384", version: "v1", kind: "row_doc", limit: 20 });
  });

  it("fails loudly when live rows drift from the generated contract", async () => {
    const drifted = data.validationRuns.slice(0, 2).map((r) => ({ ...r, valid_count: "many" }));
    const { client } = stubClient({ "runs.list": () => tableRows("validation_runs", drifted) });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const error = await provider.runs({ limit: 5 }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ContractError);
    expect((error as ContractError).details.join(" ")).toContain("valid_count");
  });

  it("passes a vocabulary value newer than the contract through, with a warning", async () => {
    const drifted = data.validationRuns
      .slice(0, 3)
      .map((r, i) => ({ ...r, status: i < 2 ? "PASSED_WITH_NOTES" : r.status }));
    const { client } = stubClient({ "runs.list": () => tableRows("validation_runs", drifted) });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const ctx = newContext();
    const runs = await provider.runs({ limit: 5 }, ctx);
    expect(runs.map((r) => r.status)).toEqual(["PASSED_WITH_NOTES", "PASSED_WITH_NOTES", drifted[2]!.status]);
    expect(ctx.warnings).toEqual(['runs.list: status="PASSED_WITH_NOTES" not in the contract vocabulary (2 rows)']);
    // A new value next to a real type error is still a 502.
    const broken = drifted.map((r) => ({ ...r, valid_count: "many" }));
    const { client: bad } = stubClient({ "runs.list": () => tableRows("validation_runs", broken) });
    const strict = new BigQueryProvider(config, () => Promise.resolve(bad));
    expect(await strict.runs({ limit: 5 }).catch((e: unknown) => e)).toBeInstanceOf(ContractError);
    // Through a route: the list answers, and says what it did not recognize.
    const app = await buildApp({ config, provider, serveStatic: false });
    const res = await app.inject({ url: "/api/runs?limit=5", headers: { host: "127.0.0.1:8787" } });
    expect(res.statusCode).toBe(200);
    expect(JSON.parse(res.headers["x-contract-warnings"] as string)).toEqual([
      'runs.list: status="PASSED_WITH_NOTES" not in the contract vocabulary (2 rows)',
    ]);
    await app.close();
  });

  it("round-trips evaluated_at with microseconds into the metric/profile/flag filters", async () => {
    const id = evalRow.evaluation_id;
    const events = data.registry.filter((r) => r.evaluation_id === id);
    const at = events.at(-1)!.evaluated_at;
    expect(at).toMatch(/\.\d{6}Z$/);
    expect(at.endsWith("000Z")).toBe(false);
    const { client, calls } = stubClient({
      "evaluations.events": () => tableRows("evaluation_data_history", events),
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const detail = await provider.getEvaluation(id, { profiles: "all" });
    // The client handed back nine digits (PreciseDate); the wire has six, all kept.
    expect(detail!.evaluation.evaluated_at).toBe(at);
    const scoped = calls.filter((c) => /metrics|profiles|flags/.test((c.options.labels as { query: string }).query));
    expect(scoped.length).toBe(6);
    for (const call of scoped) expect((call.options.params as { evaluated_at: string }).evaluated_at).toBe(at);
  });

  it("sends from/to with six fraction digits, however many the client typed (never a 500)", async () => {
    const { client, calls } = stubClient({ "evaluations.list": () => [] });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const app = await buildApp({ config, provider, serveStatic: false });
    const res = await app.inject({
      url: "/api/evaluations?from=2026-09-01T10:00:00.123456789Z&to=2026-09-02",
      headers: { host: "127.0.0.1:8787" },
    });
    expect(res.statusCode, res.body.slice(0, 200)).toBe(200);
    const params = calls.find((c) => !c.options.dryRun)!.options.params as { from: string; to: string };
    expect(params.from).toBe("2026-09-01T10:00:00.123457Z");
    expect(params.to).toBe("2026-09-02T00:00:00.000000Z");
    await app.close();
  });

  it("caches by the full SQL: two sorts with equally long column names never share an entry", async () => {
    expect("overall_score".length).toBe("privacy_score".length);
    const { client, calls } = stubClient({ "evaluations.list": () => [] });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const q = { sort: "overall_score", order: "desc", offset: 0, limit: 10 } as const;
    await provider.listEvaluations(q);
    await provider.listEvaluations({ ...q, sort: "privacy_score" });
    await provider.listEvaluations({ ...q, sort: "privacy_score" });
    const sqls = calls.filter((c) => !c.options.dryRun).map((c) => c.options.query as string);
    expect(sqls).toHaveLength(2);
    expect(sqls[0]).toContain("ORDER BY overall_score DESC");
    expect(sqls[1]).toContain("ORDER BY privacy_score DESC");
  });

  it("counts the total separately for a page past the end", async () => {
    const { client, calls } = stubClient({
      "evaluations.list": () => [],
      "evaluations.count": () => [{ total_rows: "40" }],
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const page = await provider.listEvaluations({
      engine: ["b1_rag"],
      sort: "evaluated_at",
      order: "desc",
      offset: 100,
      limit: 10,
    });
    expect(page).toMatchObject({ items: [], total: 40, offset: 100 });
    const count = calls.find((c) => (c.options.labels as { query: string }).query === "evaluations_count")!;
    expect((count.options.params as { engine: string[] }).engine).toEqual(["b1_rag"]);
  });

  it("trend: the query keeps the newest points, the provider returns them oldest first", async () => {
    const points = [3, 2, 1].map((i) => ({
      ...Object.fromEntries(QUERIES.trend.fields.map((f) => [f.name, null])),
      evaluation_id: `eval-000${i}`,
      evaluated_at: { value: `2026-09-0${i}T10:00:00.123456000Z` },
      evaluation_status: "SUCCEEDED",
      catalogue_version: "1.0.0",
      metric_id: "column.ks",
      table_name: "orders",
      status: "pass",
    }));
    const { client, calls } = stubClient({ trend: () => points });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const trend = await provider.metricTrend({ metric_id: "column.ks", limit: 3 });
    expect(trend.map((p) => p.evaluation_id)).toEqual(["eval-0001", "eval-0002", "eval-0003"]);
    expect(trend[0]!.evaluated_at).toBe("2026-09-01T10:00:00.123456Z");
    const sql = calls[1]!.options.query as string;
    expect(sql).toContain("ORDER BY e.evaluated_at DESC");
    expect(sql).toMatch(/ON e\.evaluation_id = m\.evaluation_id AND m\.evaluated_at = e\.evaluated_at/);
  });

  it("groups seed sweeps from the recorded rows of evaluations.sweepCandidates, as the mock does", async () => {
    const fields = QUERIES["evaluations.sweepCandidates"].fields;
    const candidates = [...latest.values()].filter((r) => r.seed !== null && !["", "derived"].includes(r.seed));
    const { client, calls } = stubClient({
      "evaluations.sweepCandidates": () =>
        candidates.map((r) => recordedRow(r as unknown as Record<string, unknown>, fields)),
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const sweeps = await provider.sweeps();
    expect(sweeps).toEqual(await new MockProvider().sweeps());
    expect(sweeps.map((s) => s.runs.length)).toEqual([3, 5, 5]);
    expect(calls.map((c) => c.options.dryRun ?? false)).toEqual([true, false]);
  });

  it("builds facets from aggregate queries and stamps x-bq-bytes-estimate on routes", async () => {
    const { client } = stubClient({
      "evaluations.slim": () =>
        tableRows(
          "evaluation_data_history",
          [...latest.values()].map(({ generation_params: _g, evaluation_params: _e, ...r }) => r),
        ),
      "runs.count": () => [{ runs: "215" }],
      "metrics.ids": () => [{ metric_id: "column.ks", rows: "900" }],
      "sourceStats.tables": () => [
        {
          table_fqn: "demo-project.synthetic_source.users",
          tiers: ["sample", "exact"],
          latest_computed_at: { value: "2026-09-27T10:00:00.000Z" },
          columns: "12",
        },
      ],
      "rag.sets": () => [],
      "rag.poolSets": () => [],
    });
    const provider = new BigQueryProvider(config, () => Promise.resolve(client));
    const app = await buildApp({ config, provider, serveStatic: false });
    const res = await app.inject({ url: "/api/facets", headers: { host: "127.0.0.1:8787" } });
    expect(res.statusCode).toBe(200);
    expect(res.headers["x-data-source"]).toBe("bigquery");
    expect(Number(res.headers["x-bq-bytes-estimate"])).toBe(6 * 12_345_678);
    const facets = facetsSchema.parse(res.json());
    // The stub's registry is the mock's: the storyline's 40, the adjusted-keys launch's two, the
    // isolated-forest launch's one and the sweeps launches' seventeen.
    expect(facets.counts).toMatchObject({ evaluations: latest.size, runs: 215, metrics: 900 });
    expect(latest.size).toBe(60);
    const health = await app.inject({ url: "/api/health", headers: { host: "127.0.0.1:8787" } });
    expect(health.json()).toMatchObject({ mode: "bigquery", project: "demo-project" });
    await app.close();
  });
});

describe("the named-query registry", { timeout: 60_000 }, () => {
  const datasets = { quality: "demo-project.synthetic_data_quality", rag: "demo-project.synthetic_rag" };

  it("every query is one read-only SELECT whose @params are exactly its declared types", () => {
    for (const query of Object.values(QUERIES)) {
      const sql = query.sql(datasets, { sort: "evaluated_at", order: "desc" });
      expect(() => assertReadOnly(sql), query.name).not.toThrow();
      const used = new Set([...sql.matchAll(/@([a-z_0-9]+)/g)].map((m) => m[1]));
      expect([...used].sort(), query.name).toEqual(Object.keys(query.types).sort());
    }
  });

  it("guards every ARRAY parameter NULL-safely (BigQuery binds an empty array as NULL)", () => {
    for (const query of Object.values(QUERIES)) {
      const sql = query.sql(datasets, { sort: "evaluated_at", order: "desc" });
      expect(sql.match(/(?<!IFNULL\()ARRAY_LENGTH\(@/g), query.name).toBeNull();
    }
  });

  it("assertReadOnly rejects anything that writes", () => {
    for (const sql of [
      "DELETE FROM t WHERE true",
      "SELECT 1; DROP TABLE t",
      "INSERT INTO t VALUES (1)",
      "CREATE TABLE x AS SELECT 1",
    ])
      expect(() => assertReadOnly(sql)).toThrow();
  });

  it("rejects a bigquery config without a project", () => {
    expect(() => loadConfig({ DATA_SOURCE: "bigquery" })).toThrow(/GCP_PROJECT/);
    expect(loadConfig({ GUI_SERVER_PORT: "8790" }).PORT).toBe(8790);
    expect(loadConfig({ PORT: "9000", GUI_SERVER_PORT: "8790" }).PORT).toBe(9000);
    expect(loadConfig({}).HOST).toBe("127.0.0.1");
  });
});
