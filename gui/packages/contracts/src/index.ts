/**
 * @synthetic-platform/contracts — the GUI's single import for shared types (server, mock, tests).
 *
 * - `concept`, `concept.schema`: the (i) concept contract (G0a).
 * - `generated/schemas`, `generated/catalogue`, `generated/knobs`, `generated/relationships`,
 *   `generated/dlqRules`: generated from the Python side by `npm run contracts:sync`
 *   (never edited by hand).
 * - `timestamps`: the canonical wire timestamp (six fraction digits, UTC).
 * - `relational`: the relationship-model / DLQ-rule types and `parseEdge` / `formatEdge` / `findEdge`.
 * - `adjustments`: ADR 0038 model adjustments — the verdict of a `validation_runs` row and its
 *   join to an evaluation's tables.
 * - `applicability`: a key check with no key declared (the evaluator's "no … declared" reasons).
 * - `record`: ADR 0044 generation record — the snapshot, `buildGenerationRecord` and `configDiff` (zod-free);
 *   ADR 0045's declared tables and batch jobs (`parseDeclaredTables`, `parseBatch`).
 * - `routes`: ADR 0051 — how the engine produced each column (`derived.generation_plan`), zod-free.
 * - `finetuning`: ADR 0056 — `adapter_fits` and `serving_telemetry` parsed and added up (adapters,
 *   lineage, a job's serving summary), zod-free; `models`: the served models and GPU profiles of the
 *   compatibility registry (ADR 0055), zod-free.
 * - `api`: the BFF's request/response contract; `payloads`: profile payload shapes;
 *   `sourceStats`: the profiler entry; `knobs`, `knobs.schema`: the knob file; `vectors`:
 *   the binary chunk envelope.
 *
 * The web app does NOT import this barrel (it would pull classic zod into the shell):
 * it imports types from `@contracts/<module>` and values only from dependency-free
 * modules (`vectors`, `concept`, `relational`, `adjustments`, `applicability`, `record`, `routes`, `finetuning`,
 * `models`, `timestamps`, `generated/catalogue`, `generated/knobs`, `generated/relationships`,
 * `generated/dlqRules`, `generated/models`).
 */
export * from "./concept";
export * from "./concept.schema";
export * from "./api";
export * from "./payloads";
export * from "./sourceStats";
export * from "./knobs";
export * from "./knobs.schema";
export * from "./vectors";
export * from "./relational";
export * from "./adjustments";
export * from "./applicability";
export * from "./timestamps";
export * from "./record";
export * from "./routes";
export * from "./finetuning";
export * from "./models";
export * from "../generated/schemas";
export { catalogue, catalogueById, catalogueFamilies, catalogueLevels, catalogueVersion } from "../generated/catalogue";
export type {
  CatalogueFamily,
  CatalogueLevel,
  CatalogueMetric,
  Direction,
  MetricId,
  ScoreFn,
} from "../generated/catalogue";
export { knobs } from "../generated/knobs";
export type { ChannelId, KnobId } from "../generated/knobs";
export { relationships } from "../generated/relationships";
export type { RelationshipModelId } from "../generated/relationships";
export { dlqRules, dlqRuleById } from "../generated/dlqRules";
export { models } from "../generated/models";
export type { DlqRuleId } from "../generated/dlqRules";
