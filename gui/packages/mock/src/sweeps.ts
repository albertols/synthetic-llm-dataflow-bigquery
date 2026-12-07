/**
 * The sweeps launches: `users` alone at 1,000,000 rows, launched as a Dataflow deployment records a seed sweep —
 * the same configuration over several seeds — with engines side by side on the same table and row count, and one
 * evaluation whose evaluator scored model-written columns as categorical (ADR 0051).
 *
 *   eval-0044 … 0048   b1_rag on master, seeds 1–5                                 one sweep
 *   eval-0049 … 0053   b1_rag on a branch whose pools copy the reference, seeds 1–5   another sweep, privacy worse
 *   eval-0054 … 0056   b2_library on master, seeds 1–3                             a sweep of three
 *   eval-0057          b3_diffusion (another branch's engine), seed 1              one run
 *   eval-0058          b4_great (another branch's engine), seed 1                  one run
 *   eval-0059          b1_rag, seed derived, evaluated by an evaluator that scored the model-written city and
 *                      first_name as categorical (they hold ≤ 1,000 source values): the disagreement flag's case
 *   eval-0060          b1_rag on `orders` alone, evaluated under catalogue 1.1.0: the rules its source obeys within
 *                      a row (created ≤ shipped ≤ delivered), which b1's independent marginals break (rules.ts)
 *
 * Every launch records its snapshot (ADR 0044) and its plan (ADR 0051), and its registry row carries the snapshot as
 * `generation_params` (`params_source = validation_runs`, as the evaluator writes it from the record): a sweep is
 * read from the registry alone. Names are the mock's thelook names; the branches and versions are invented. Dated
 * inside the storyline's last week and before its newest FINAL evaluation (eval-0039), so the storyline's "latest"
 * stays what it was.
 */
import type { EvaluationDataHistoryRow } from "@synthetic-platform/contracts";

import { mockSnapshot, mockValues } from "./record";
import type { EvalSpec, Quality } from "./storyline";

const MASTER = "0.6.1-master-4c1d2e7";
const POOL_BRANCH = "0.6.1-feat-pool-reuse-9a8b7c6";
const B3_BRANCH = "0.6.1-feat-b3-diffusion-1f2e3d4";
const B4_BRANCH = "0.6.1-feat-b4-great-5a6b7c8";

const CLEAN: Quality = {
  valueLeak: 0,
  rowLeak: 0,
  exposureLeak: 0,
  nearLeak: 0,
  poolCollapse: false,
  corrKeep: 0,
  drift: 0,
  orphanShare: 0,
  invalidShare: 0,
  temporalBlend: false,
};

interface Launch {
  at: string;
  seed: string;
  engine: string;
  generatorVersion: string;
  quality?: Partial<Quality>;
  scoredAs?: EvalSpec["scoredAs"];
  evaluatorVersion?: string;
  catalogueVersion?: string;
  /** The tables launched (default: users alone). */
  tables?: string[];
}

const seeds = (n: number) => Array.from({ length: n }, (_, i) => String(i + 1));
const at = (day: string, hour: number, i: number) =>
  `${day}T${String(hour + Math.floor((i * 25) / 60)).padStart(2, "0")}:${String((i * 25) % 60).padStart(2, "0")}:00`;

const LAUNCHES: Launch[] = [
  ...seeds(5).map((seed, i) => ({ at: at("2026-09-19", 6, i), seed, engine: "b1_rag", generatorVersion: MASTER })),
  ...seeds(5).map((seed, i) => ({
    at: at("2026-09-22", 6, i),
    seed,
    engine: "b1_rag",
    generatorVersion: POOL_BRANCH,
    // The branch lets the pools keep values of the reference sample: the copies show in the privacy readings.
    quality: { valueLeak: 0.04, rowLeak: 0.003, exposureLeak: 0.002, nearLeak: 0.002 },
  })),
  ...seeds(3).map((seed, i) => ({
    at: at("2026-09-22", 14, i),
    seed,
    engine: "b2_library",
    generatorVersion: MASTER,
    quality: { corrKeep: 0.78 },
  })),
  {
    at: "2026-09-23T08:10:00",
    seed: "1",
    engine: "b3_diffusion",
    generatorVersion: B3_BRANCH,
    quality: { corrKeep: 0.6, drift: 0.03 },
  },
  {
    at: "2026-09-23T10:40:00",
    seed: "1",
    engine: "b4_great",
    generatorVersion: B4_BRANCH,
    quality: { corrKeep: 0.5, rowLeak: 0.003, exposureLeak: 0.002, nearLeak: 0.002 },
  },
  {
    at: "2026-09-21T07:05:00",
    seed: "derived",
    engine: "b1_rag",
    generatorVersion: MASTER,
    scoredAs: { "users.city": "categorical", "users.first_name": "categorical" },
    evaluatorVersion: "0.1.0",
  },
  {
    at: "2026-09-21T09:30:00",
    seed: "derived",
    engine: "b1_rag",
    generatorVersion: MASTER,
    tables: ["orders"],
    catalogueVersion: "1.1.0",
  },
];

/** The first evaluation index of the sweeps launches (after the forest's eval-0043). */
export const SWEEPS_FIRST_INDEX = 44;

export const SWEEP_SPECS: readonly EvalSpec[] = LAUNCHES.map((launch, k): EvalSpec => {
  const index = SWEEPS_FIRST_INDEX + k;
  return {
    index,
    id: `eval-${String(index).padStart(4, "0")}`,
    // Microseconds, as BigQuery stores them.
    evaluatedAt: `${launch.at}.${String((index * 104_729) % 1_000_000).padStart(6, "0")}Z`,
    durationMinutes: 21 + (index % 7),
    trigger: "chained",
    runner: "DataflowRunner",
    mode: "exact",
    engine: launch.engine,
    llm: "gemma4-e4b",
    embedder: "hashing-384",
    retrieval: "kcenter",
    seed: launch.seed,
    similarity: 0.5,
    referenceRowsLimit: 10_000,
    numRows: 1_000_000,
    sourceStatsTier: "exact",
    env: "dev",
    uniquenessMode: "exact",
    freetextExpansion: "identifiers",
    vllmDtype: "bfloat16",
    tables: launch.tables ?? ["users"],
    relational: false,
    quality: { ...CLEAN, ...launch.quality },
    generatorVersion: launch.generatorVersion,
    ...(launch.scoredAs ? { scoredAs: launch.scoredAs } : {}),
    ...(launch.evaluatorVersion ? { evaluatorVersion: launch.evaluatorVersion } : {}),
    ...(launch.catalogueVersion ? { catalogueVersion: launch.catalogueVersion } : {}),
  };
});

/** The evaluation whose evaluator scored model-written columns as categorical (ADR 0051 D4's flag). */
export const ROUTES_EVALUATION = SWEEP_SPECS.find((s) => s.scoredAs)!.id;

/** The evaluation under catalogue 1.1.0, with the rules within a row (ADR 0051 D3). */
export const RULES_EVALUATION = SWEEP_SPECS.find((s) => s.catalogueVersion)!.id;

/**
 * The registry row of a record-backed launch: the evaluator writes the record's snapshot as `generation_params`
 * and says the parameters came from `validation_runs` (ADR 0044 D5).
 */
export function recordBackedRegistry(spec: EvalSpec) {
  return (running: EvaluationDataHistoryRow) => {
    running.generation_params = mockSnapshot(spec, mockValues(spec, spec.tables)) as never;
    running.params_source = "validation_runs";
  };
}
