/**
 * Seed sweeps on the server (shared.ts `buildSweeps`): runs that differ only in their seed are one sweep, keyed by
 * engine, generator version, tables, rows requested and generation_params without the seed — the same in mock mode
 * and on BigQuery (`evaluations.sweepCandidates`).
 */
import { describe, expect, it } from "vitest";

import { assertReadOnly, QUERIES } from "../queries/registry";
import { buildSweeps, isSweepCandidate, paramsWithoutSeed, sweepSeed, type SweepCandidate } from "./shared";

const snapshot = (seed: string, jobName: string, extra: Record<string, unknown> = {}) => ({
  config_version: 1,
  values: { generation: { engine: "b1_rag", seed, num_rows: 1000, ...extra }, io: { landing_table: "p.d.users" } },
  provenance: { "generation.seed": "flag" },
  beam: { job_name: jobName },
});

let n = 0;
function row(seed: string | null, params: unknown, overrides: Partial<SweepCandidate> = {}): SweepCandidate {
  n += 1;
  return {
    evaluation_id: `e-${String(n).padStart(3, "0")}`,
    evaluated_at: `2026-10-01T00:${String(n).padStart(2, "0")}:00.000000Z`,
    status: "SUCCEEDED",
    engine: "b1_rag",
    generator_version: "0.6.1-master-abcdef1",
    tables: [{ name: "users" }] as never,
    num_rows_requested: 1000,
    seed,
    generation_params: params as never,
    generator_config_digest: `digest-${seed}`,
    overall_score: 0.8,
    fidelity_score: 0.7,
    privacy_score: 0.9,
    integrity_score: 1,
    diversity_score: 0.6,
    metrics_fail: 0,
    metrics_warn: 1,
    ...overrides,
  };
}

describe("seed sweeps", () => {
  it("removes the seed from a snapshot's values (its other blocks are not configuration) and from flat params", () => {
    expect(paramsWithoutSeed(snapshot("3", "job-a"))).toEqual({
      generation: { engine: "b1_rag", num_rows: 1000 },
      io: { landing_table: "p.d.users" },
    });
    expect(paramsWithoutSeed({ seed: "3", engine: "b1_rag" })).toEqual({ engine: "b1_rag" });
    expect(paramsWithoutSeed(null)).toBeNull();
    expect([sweepSeed("derived"), sweepSeed(""), sweepSeed(null), sweepSeed(" 7 ")]).toEqual([null, null, null, "7"]);
  });

  it("groups runs that differ only in their seed, whatever their job names and config digests", () => {
    const sweeps = buildSweeps([
      row("1", snapshot("1", "job-1")),
      row("2", snapshot("2", "job-2")),
      row("10", snapshot("10", "job-3")),
      // Another similarity: another sweep, of one seed, so none.
      row("1", snapshot("1", "job-4", { similarity: 0.8 })),
      // A derived seed stays single; no parameters, no key.
      row("derived", snapshot("", "job-5")),
      row("4", null),
    ]);
    expect(sweeps).toHaveLength(1);
    expect(sweeps[0]!.runs.map((r) => r.seed)).toEqual(["1", "2", "10"]);
    expect(sweeps[0]).toMatchObject({ engine: "b1_rag", tables: ["users"], num_rows_requested: 1000 });
    expect(sweeps[0]!.sweep_id).toMatch(/^[0-9a-f]{12}$/);
  });

  it("splits on engine, generator version, tables and rows requested", () => {
    const base = [row("1", { seed: "1", a: 1 }), row("2", { seed: "2", a: 1 })];
    const other = (o: Partial<SweepCandidate>) => [row("1", { seed: "1", a: 1 }, o), row("2", { seed: "2", a: 1 }, o)];
    const sweeps = buildSweeps([
      ...base,
      ...other({ engine: "b3_diffusion" }),
      ...other({ generator_version: "0.6.1-feat-x-1234567" }),
      ...other({ tables: [{ name: "orders" }] as never }),
      ...other({ num_rows_requested: 2000 }),
    ]);
    expect(sweeps).toHaveLength(5);
    expect(new Set(sweeps.map((s) => s.sweep_id)).size).toBe(5);
  });

  it("keeps the newest evaluation of a seed: a re-evaluation of one launch is not a second seed", () => {
    const first = row("1", { seed: "1" });
    const again = row("1", { seed: "1" }, { overall_score: 0.5 });
    const [sweep] = buildSweeps([again, first, row("2", { seed: "2" })]);
    expect(sweep!.runs.map((r) => [r.seed, r.evaluation_id])).toEqual([
      ["1", again.evaluation_id],
      ["2", expect.any(String)],
    ]);
  });

  it("reads only rows with a seed of their own, with one read-only query", () => {
    expect([isSweepCandidate({ seed: "derived" }), isSweepCandidate({ seed: "5" })]).toEqual([false, true]);
    const sql = QUERIES["evaluations.sweepCandidates"].sql({ quality: "p.q", rag: "p.r" });
    expect(() => assertReadOnly(sql)).not.toThrow();
    expect(sql).toMatch(/seed NOT IN \('', 'derived'\)/);
    expect(QUERIES["evaluations.sweepCandidates"].fields.map((f) => f.name)).toContain("generation_params");
  });
});
