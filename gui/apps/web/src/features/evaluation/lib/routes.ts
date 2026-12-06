/**
 * The engine's route beside the evaluator's kind (ADR 0051 D4). The evaluator decides a column's kind from the
 * source's statistics (`evaluation_metrics.column_kind`); the engine decided, before the job, how it would produce
 * the column (`derived.generation_plan` of the generation record). Both are shown, and where they disagree in a way
 * that changes what the scores mean, a flag says how.
 *
 * Where the routes come from, in order: the registry row's `generation_params` when it is the launch's snapshot
 * (`evaluation_data_history`, written by the evaluator from the record), else the record route's union of every
 * `validation_runs.config` of the launch (a batched launch writes one snapshot per job). A launch that recorded no
 * plan has no routes: `recorded` is false and every column shows its kind alone, as before.
 */
import type { EvaluationRecord } from "@contracts/api";
import type { GenerationRecord } from "@contracts/record";
import {
  columnRoutes,
  mergePlans,
  MODEL_POOL_ROUTE,
  parseGenerationPlan,
  routeDisagreement,
  type RouteDisagreement,
} from "@contracts/routes";

export { MODEL_POOL_ROUTE, routeDisagreement, type RouteDisagreement };

/** Every table's routes, by the evaluation's table name (`tables[].name` = `evaluation_metrics.table_name`). */
export interface EvaluationRoutes {
  /** The launch recorded a plan for at least one of the evaluation's tables. */
  recorded: boolean;
  /** Where the plan was read: the registry row's snapshot, the launch's `validation_runs` rows, or nowhere. */
  source: "registry" | "record" | null;
  byTable: ReadonlyMap<string, Readonly<Record<string, string>>>;
}

export const NO_ROUTES: EvaluationRoutes = { recorded: false, source: null, byTable: new Map() };

export function evaluationRoutes(
  evaluation: Pick<EvaluationRecord, "tables" | "generation_params"> | undefined,
  record: Pick<GenerationRecord, "generation_plan"> | null | undefined,
): EvaluationRoutes {
  if (!evaluation) return NO_ROUTES;
  const registry = parseGenerationPlan(evaluation.generation_params);
  const plan = mergePlans(registry, record?.generation_plan);
  const byTable = new Map<string, Record<string, string>>();
  let fromRegistry = false;
  for (const table of evaluation.tables) {
    if (!table.name) continue;
    const routes = columnRoutes(plan, table.landing_table);
    if (!Object.keys(routes).length) continue;
    byTable.set(table.name, routes);
    if (Object.keys(columnRoutes(registry, table.landing_table)).length) fromRegistry = true;
  }
  if (!byTable.size) return NO_ROUTES;
  return { recorded: true, source: fromRegistry ? "registry" : "record", byTable };
}

/** The route of one column, or null when the launch did not say. */
export function routeOf(routes: EvaluationRoutes, table: string, column: string | null | undefined): string | null {
  if (!column) return null;
  return routes.byTable.get(table)?.[column] ?? null;
}

const ROUTE_WORDS: Record<string, { long: string; short: string }> = {
  constant: { long: "a constant: the source's one value", short: "constant" },
  numeric: { long: "sampled from its numeric profile", short: "sampled" },
  categorical: { long: "sampled from its values", short: "sampled" },
  temporal: { long: "sampled from its time profile", short: "sampled" },
  freetext_llm_pool: { long: "written by the model (pool)", short: "model pool" },
  shaped_identifier: { long: "generated from its shape (an identifier template)", short: "from shape" },
  shape_expansion: { long: "generated from its shape (the observed shape mix, expanded)", short: "from shape" },
  constraint_pattern: { long: "from a declared pattern", short: "pattern" },
  constraint_byte_template: { long: "from a declared byte template", short: "template" },
  foreign_key: { long: "the parent's key", short: "parent key" },
};

/** The route in plain words ("written by the model (pool)"); a label newer than this GUI reads as itself. */
export function routeWords(route: string): string {
  return ROUTE_WORDS[route]?.long ?? `route ${route}`;
}

/** The route in one or two words, for the heatmap's narrow column. */
export function routeShort(route: string): string {
  return ROUTE_WORDS[route]?.short ?? route;
}

/** The flag's title. */
export const DISAGREEMENT_TITLE: Record<RouteDisagreement, string> = {
  pool_scored_categorical: "A model wrote it; scored as categorical",
  text_not_from_pool: "Scored as free text; no model wrote it",
};

/** One sentence: what the disagreement means for this column's scores. */
export function disagreementSentence(disagreement: RouteDisagreement, route: string): string {
  if (disagreement === "pool_scored_categorical")
    return (
      "A model wrote this column, but the evaluator scored it as a closed list of categories: category adherence " +
      "counts every value the model invented against it (a pool keeps the source's own values out by design, " +
      "ADR 0023), and the readings meant for model-written text (pool memorization, the distinct ceiling, shapes " +
      "and lengths, the copy-rate gate) did not run, so read its adherence as expected rather than as a defect."
    );
  return (
    `The evaluator scored this column as free text, but no model wrote it (${routeWords(route)}): the text ` +
    "readings measure that generator, so a pool reading has no pool of this launch behind it and a copy or shape " +
    "finding points at the generator, not at a model."
  );
}

/** The metric that reads a model-written column scored as categorical as a list of invented categories. */
export const ADHERENCE_METRIC = "field.category_adherence";

/** What category adherence means on a column a model wrote (the catalogue's "bad" reading assumes a closed list). */
export const POOL_ADHERENCE_SENTENCE =
  "A model wrote this column (pool), and a pool keeps the source's own values out by design (ADR 0023): its values " +
  "read here as invented categories, which on this column is expected, not a defect.";

/** The copy rate's INFO clause on a column a model wrote that the evaluator scored as a closed list. */
export const POOL_COPY_RATE_CLAUSE =
  "but a model wrote it (pool), so this is the copy rate of model-written text, which the gate did not read";

/** A model wrote the column and the evaluator read it as something other than text. */
export const poolNotText = (route: string | null | undefined, kind: string | null | undefined) =>
  route === MODEL_POOL_ROUTE && !!kind && kind !== "text";
