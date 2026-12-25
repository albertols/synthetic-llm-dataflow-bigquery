/**
 * How the engine produced each column (ADR 0051 D1, D2): the generation record's snapshot carries
 * `derived.generation_plan = {"<project.dataset.table>": {"<column>": "<route>"}}`, written by the launcher
 * before the job (`run_pipeline.launch_plans`). It reaches the GUI twice: as the registry row's
 * `generation_params` (the snapshot, when the launch recorded one: `plan.py::registry_seed`) and as
 * `validation_runs.config` (the record route). A launch from before the plan was recorded, or an engine that
 * does not say, has none: its routes are unknown, and only the evaluator's kind is shown.
 *
 * Zod-free (the web app imports it as a value). Tolerant: a plan that is not an object of objects of strings
 * reads as no plan; an entry of another shape is skipped.
 */

/** The generator's route labels (`engines/generation_plan.py`); live data may carry one newer than this list. */
export const COLUMN_ROUTES = [
  "constant",
  "numeric",
  "categorical",
  "temporal",
  "freetext_llm_pool",
  "shaped_identifier",
  "shape_expansion",
  "constraint_pattern",
  "constraint_byte_template",
  "foreign_key",
] as const;
export type ColumnRoute = (typeof COLUMN_ROUTES)[number];

/** The route of a column a model wrote: a pool (`sdfb_evaluation/context/plan.py::MODEL_POOL_ROUTE`). */
export const MODEL_POOL_ROUTE = "freetext_llm_pool";

/** Landing table (dotted `project.dataset.table`) → column → route. */
export type GenerationPlan = Record<string, Record<string, string>>;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** `project:dataset.table` and `project.dataset.table` are one landing table (Python `column_routes`). */
const dotted = (table: string) => table.trim().replace(":", ".");

/**
 * `derived.generation_plan` of a snapshot (a parsed `validation_runs.config`, or the registry's
 * `generation_params` when it is one), keyed by the dotted landing table. Empty when there is none.
 */
export function parseGenerationPlan(snapshot: unknown): GenerationPlan {
  const derived = isObject(snapshot) ? snapshot.derived : undefined;
  const plans = isObject(derived) ? derived.generation_plan : undefined;
  if (!isObject(plans)) return {};
  const out: GenerationPlan = {};
  for (const [table, plan] of Object.entries(plans)) {
    if (!isObject(plan)) continue;
    const routes: Record<string, string> = {};
    for (const [column, route] of Object.entries(plan)) if (typeof route === "string" && route) routes[column] = route;
    out[dotted(table)] ??= routes;
  }
  return out;
}

/** Several plans as one: the first that names a landing table wins it (a batched launch writes one per job). */
export function mergePlans(...plans: readonly (GenerationPlan | null | undefined)[]): GenerationPlan {
  const out: GenerationPlan = {};
  for (const plan of plans) for (const [table, routes] of Object.entries(plan ?? {})) out[dotted(table)] ??= routes;
  return out;
}

/** How the generation said it would produce each column of `landingTable` (Python `column_routes`); {} without. */
export function columnRoutes(plan: GenerationPlan, landingTable: string | null | undefined): Record<string, string> {
  if (!landingTable) return {};
  return plan[dotted(landingTable)] ?? {};
}

/**
 * The two disagreements between the engine's route and the evaluator's kind that change what the scores mean
 * (ADR 0051 D4): a column a model wrote, scored as a closed list; a column scored as free text that no model wrote.
 * Any other pair, or either side unknown, is null.
 */
export type RouteDisagreement = "pool_scored_categorical" | "text_not_from_pool";

export function routeDisagreement(
  route: string | null | undefined,
  kind: string | null | undefined,
): RouteDisagreement | null {
  if (!route || !kind) return null;
  if (route === MODEL_POOL_ROUTE && kind === "categorical") return "pool_scored_categorical";
  if (kind === "text" && route !== MODEL_POOL_ROUTE) return "text_not_from_pool";
  return null;
}
