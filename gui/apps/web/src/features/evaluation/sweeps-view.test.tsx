/**
 * Seed sweeps and engines side by side in the EVALUATION views: a sweep is one list row that expands to its runs,
 * with each headline reading's mean and seed-to-seed spread; two sweeps compare reading by reading against that
 * spread; the engines preset lays the latest evaluation (or sweep) of each engine side by side per family, with
 * engine names from the data. Without /api/sweeps every run reads as its own row, as before.
 */
import type { Comparison, EvaluationSummary, Facets, Sweep } from "@contracts/api";
import { configure, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { engineGroups } from "./lib/engines";
import { compareTwoSweeps, foldSweeps, seedRange, sweepSummary } from "./lib/sweeps";
import { comparison, evaluation, T0 } from "./test/fixtures";
import { pageOf, renderAt, stubApi } from "./test/harness";

configure({ asyncUtilTimeout: 15_000 });
vi.setConfig({ testTimeout: 60_000 });

vi.mock("@/components/EChartCanvas", () => ({
  default: ({ ariaLabel }: { ariaLabel: string }) => <div data-testid="echart" aria-label={ariaLabel} />,
}));

const strip = (e: ReturnType<typeof evaluation>): EvaluationSummary => {
  const { generation_params: _g, evaluation_params: _e, ...rest } = e;
  return rest;
};

const run = (id: string, seed: string, overall: number, privacy: number, engine = "b1_rag", at = T0) =>
  strip(
    evaluation({
      evaluation_id: id,
      evaluated_at: at,
      seed,
      engine,
      overall_score: overall,
      privacy_score: privacy,
      fidelity_score: 0.7,
      integrity_score: 1,
      diversity_score: 0.6,
      metrics_fail: 0,
      metrics_warn: 1,
      num_rows_requested: 1_000_000,
    }),
  );

function sweepOf(id: string, engine: string, version: string, runs: EvaluationSummary[]): Sweep {
  return {
    sweep_id: id,
    engine,
    generator_version: version,
    tables: ["users"],
    num_rows_requested: 1_000_000,
    params_digest: "p".repeat(12),
    runs: runs.map((e) => ({
      evaluation_id: e.evaluation_id,
      evaluated_at: e.evaluated_at,
      status: e.status,
      seed: e.seed!,
      overall_score: e.overall_score,
      fidelity_score: e.fidelity_score,
      privacy_score: e.privacy_score,
      integrity_score: e.integrity_score,
      diversity_score: e.diversity_score,
      metrics_fail: e.metrics_fail,
      metrics_warn: e.metrics_warn,
      generator_config_digest: `cfg-${e.seed}`,
    })),
  };
}

const A_RUNS = [run("eval-a1", "1", 0.81, 0.91), run("eval-a2", "2", 0.83, 0.9), run("eval-a3", "3", 0.82, 0.92)];
const B_RUNS = [
  run("eval-b1", "1", 0.82, 0.71, "b1_rag", "2026-09-21T10:00:00.000000Z"),
  run("eval-b2", "2", 0.8, 0.73, "b1_rag", "2026-09-21T10:00:00.000000Z"),
  run("eval-b3", "3", 0.83, 0.7, "b1_rag", "2026-09-21T10:00:00.000000Z"),
];
const SWEEP_A = sweepOf("aaaaaaaaaaaa", "b1_rag", "0.6.1-master-4c1d2e7", A_RUNS);
const SWEEP_B = sweepOf("bbbbbbbbbbbb", "b1_rag", "0.6.1-feat-pool-reuse-9a8b7c6", B_RUNS);
const SINGLE = run("eval-x", "derived", 0.77, 0.88);

describe("sweeps, as data", () => {
  it("fold a page's runs into one entry per sweep, where its first run sits", () => {
    const entries = foldSweeps([SINGLE, A_RUNS[1]!, A_RUNS[0]!, B_RUNS[0]!], [SWEEP_A, SWEEP_B]);
    expect(entries.map((x) => (x.kind === "run" ? x.e.evaluation_id : `sweep:${x.sweep.sweep_id}`))).toEqual([
      "eval-x",
      "sweep:aaaaaaaaaaaa",
      "sweep:bbbbbbbbbbbb",
    ]);
    const a = entries[1]!;
    expect(a.kind === "sweep" ? a.members.map((m) => m.evaluation_id) : []).toEqual(["eval-a2", "eval-a1"]);
    expect(foldSweeps([SINGLE, A_RUNS[0]!], [])).toHaveLength(2);
  });

  it("summarise each headline reading over every run, and judge two sweeps against their spread", () => {
    const summary = sweepSummary(SWEEP_A);
    expect(summary.overall_score!.n).toBe(3);
    expect(summary.overall_score!.mean).toBeCloseTo(0.82, 12);
    expect(summary.overall_score!.sd).toBeCloseTo(0.01, 12);
    expect(seedRange(SWEEP_A)).toBe("1–3");
    const rows = compareTwoSweeps(SWEEP_A, SWEEP_B);
    expect(rows.find((r) => r.reading === "privacy_score")!.verdict).toBe("moved");
    expect(rows.find((r) => r.reading === "overall_score")!.verdict).toBe("within noise");
    // No variance and no difference: within noise, never moved.
    expect(rows.find((r) => r.reading === "integrity_score")!.verdict).toBe("within noise");
  });

  it("group the latest evaluation of each engine per tables and rows, with its sweep when it is a run of one", () => {
    const b3 = run("eval-b3d", "1", 0.7, 0.8, "b3_diffusion", "2026-09-22T10:00:00.000000Z");
    const b4 = run("eval-b4g", "1", 0.72, 0.6, "b4_great", "2026-09-22T11:00:00.000000Z");
    const other = { ...run("eval-o", "1", 0.7, 0.8, "b2_library"), num_rows_requested: 10 };
    const groups = engineGroups([...A_RUNS, ...B_RUNS, b3, b4, other], [SWEEP_A, SWEEP_B]);
    expect(groups).toHaveLength(1);
    expect(groups[0]!.engines.map((e) => [e.engine, e.latest.evaluation_id, e.sweep?.sweep_id ?? null])).toEqual([
      ["b1_rag", "eval-b1", "bbbbbbbbbbbb"],
      ["b3_diffusion", "eval-b3d", null],
      ["b4_great", "eval-b4g", null],
    ]);
  });
});

function facets(): Facets {
  return {
    counts: { evaluations: 7, runs: 7, tables: 1, relationship_models: 0, metrics: 0 },
    latest: null,
    date_range: { min: T0, max: T0 },
    tables: ["users"],
    engines: ["b1_rag"],
    llm_models: [],
    embedders: [],
    retrieval_methods: [],
    seeds: [],
    similarities: [],
    reference_rows_limits: [],
    num_rows: [],
    source_stats_tiers: [],
    profiler_versions: [],
    envs: ["dev"],
    statuses: ["SUCCEEDED"],
    triggers: [],
    runners: [],
    modes: [],
    evaluator_versions: [],
    catalogue_versions: [],
    generator_versions: [],
    generator_branches: [],
    config_digests: [],
    relationship_models: [],
    metric_ids: [],
    source_tables: [],
    rag: [],
    pools: [],
  };
}

function setWide(wide: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation(
    (query: string): MediaQueryList =>
      ({
        matches: wide,
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }) as MediaQueryList,
  );
}

beforeEach(() => setWide(true));
afterEach(() => vi.restoreAllMocks());

describe("the list page", () => {
  it("shows a sweep as one row with means ± spread, which opens to its runs", async () => {
    stubApi({
      "/api/facets": facets(),
      "/api/evaluations": pageOf(SINGLE, A_RUNS[0]!, A_RUNS[1]!, B_RUNS[0]!),
      "/api/sweeps": { sweeps: [SWEEP_B, SWEEP_A] },
    });
    const user = userEvent.setup();
    renderAt("/evaluation");
    const toggle = await screen.findByRole("button", { name: /Sweep of 3 seeds: b1_rag · master@4c1d2e7/ });
    const row = toggle.closest("tr")!;
    expect(within(row).getByText("2 of 3 runs on this page")).toBeInTheDocument();
    expect(within(row).getByText("1–3")).toBeInTheDocument();
    expect(within(row).getAllByText("± 0.01").length).toBeGreaterThan(0);
    expect(screen.queryByRole("link", { name: "eval-a1" })).toBeNull();
    expect(screen.getByText(/2 seed sweeps on this page/)).toBeInTheDocument();

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "eval-a1" }).closest("tr")).toHaveAttribute("data-sweep-member");
    // The run on another page is named, with its seed.
    expect(screen.getByRole("link", { name: "eval-a3" }).closest("tr")).toHaveAttribute("data-sweep-elsewhere");
  });

  it("picks two sweeps for compare, with every run of both side by side", async () => {
    stubApi({
      "/api/facets": facets(),
      "/api/evaluations": pageOf(A_RUNS[0]!, B_RUNS[0]!),
      "/api/sweeps": { sweeps: [SWEEP_B, SWEEP_A] },
    });
    const user = userEvent.setup();
    renderAt("/evaluation");
    await user.click(await screen.findByRole("checkbox", { name: /Pick the sweep b1_rag · master@4c1d2e7/ }));
    await user.click(screen.getByRole("checkbox", { name: /Pick the sweep b1_rag · feat-pool-reuse@9a8b7c6/ }));
    const link = await screen.findByRole("link", { name: /Compare 2 sweeps/ });
    const href = decodeURIComponent(link.getAttribute("href")!);
    expect(href).toContain('sweeps=["aaaaaaaaaaaa","bbbbbbbbbbbb"]');
    expect(href).toContain('"eval-a1","eval-a2","eval-a3","eval-b1","eval-b2","eval-b3"');
  });

  it("without /api/sweeps every run is its own row", async () => {
    stubApi({ "/api/facets": facets(), "/api/evaluations": pageOf(A_RUNS[0]!, A_RUNS[1]!) });
    renderAt("/evaluation");
    expect(await screen.findByRole("link", { name: "eval-a1" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "eval-a2" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Sweep of/ })).toBeNull();
  });
});

describe("the compare page", () => {
  it("compares two sweeps reading by reading against the seed-to-seed spread", async () => {
    stubApi({
      "/api/compare": comparison(),
      "/api/evaluations": pageOf(),
      "/api/sweeps": { sweeps: [SWEEP_A, SWEEP_B] },
    });
    renderAt(
      `/evaluation/compare?sweeps=${encodeURIComponent(JSON.stringify([SWEEP_A.sweep_id, SWEEP_B.sweep_id]))}&ids=${encodeURIComponent(JSON.stringify(["eval-a", "eval-b"]))}`,
    );
    const section = await screen.findByTestId("sweep-compare");
    await waitFor(() => expect(within(section).getByTestId("sweep-verdict")).toBeInTheDocument());
    expect(within(section).getByTestId("sweep-verdict")).toHaveTextContent(
      /^1 of 7 readings moved by more than the seed-to-seed spread \(95 % for the comparison as a whole\)\.$/,
    );
    const privacy = within(section).getByRole("rowheader", { name: "Privacy" }).closest("tr")!;
    expect(privacy).toHaveAttribute("data-verdict", "moved");
    expect(within(privacy).getByText("0.91 ± 0.01 (n = 3)")).toBeInTheDocument();
    const overall = within(section).getByRole("rowheader", { name: "Overall" }).closest("tr")!;
    expect(overall).toHaveAttribute("data-verdict", "within noise");
  });

  it("lays the latest evaluation (or sweep) of each engine side by side per family, names from the data", async () => {
    const b3 = run("eval-b3d", "1", 0.7, 0.8, "b3_diffusion", "2026-09-22T10:00:00.000000Z");
    const base = comparison({ sameVersions: true });
    const engines: Comparison = {
      ...base,
      evaluations: [
        { ...base.evaluations[0]!, ...B_RUNS[0]! },
        { ...base.evaluations[1]!, ...b3 },
      ],
    };
    const { calls } = stubApi({
      "/api/compare": engines,
      "/api/evaluations": pageOf(...A_RUNS, ...B_RUNS, b3),
      "/api/sweeps": { sweeps: [SWEEP_A, SWEEP_B] },
    });
    const user = userEvent.setup();
    renderAt("/evaluation/compare");
    const preset = await screen.findByTestId("engines-preset");
    await user.click(within(preset).getByRole("button", { name: "Lay 2 engines side by side" }));
    await waitFor(() =>
      expect(calls.some((u) => u.pathname === "/api/compare" && u.searchParams.get("ids") === "eval-b1,eval-b3d")).toBe(
        true,
      ),
    );
    const table = await screen.findByTestId("engines-table");
    expect(within(table).getByText("b3_diffusion")).toBeInTheDocument();
    expect(within(table).getByText("sweep of 3 seeds")).toBeInTheDocument();
    expect(within(table).getByText("one run · eval-b3d")).toBeInTheDocument();
    const privacy = within(table).getByRole("rowheader", { name: "Privacy" }).closest("tr")!;
    expect(within(privacy).getByText("0.71 ± 0.0153")).toBeInTheDocument();
  });
});
