/**
 * FINE-TUNING route module (ADR 0056). Five routes share it; src/router.tsx wires them:
 *
 *   /fine-tuning                                the engines that fine-tune
 *   /fine-tuning/$engine                        one engine's adapters and jobs
 *   /fine-tuning/$engine/adapters/$adapterKey   one adapter: shape, fit, curve, lineage
 *   /fine-tuning/$engine/compare                2 to 12 adapters side by side
 *   /fine-tuning/jobs/$jobId                    one job: its fits and what its server did
 *
 * Validators use `@/lib/search` so the shell chunk stays small; every field is catch-guarded, so a
 * stale or hand-edited link falls back to the default instead of an error page.
 */
import { lazyRouteComponent } from "@tanstack/react-router";

import { list, oneOf, searchParams, text, type SearchOf } from "@/lib/search";

const stringList = () => list(text({ max: 300 }), 50);

/** Adapters picked for compare: at most this many, as `/api/fine-tuning/adapters` takes. */
export const COMPARE_MAX = 12;
export const COMPARE_MIN = 2;

export const inventoryViews = ["adapters", "jobs"] as const;
export const latencyKinds = ["ttft", "inter_token", "per_output_token", "e2e", "queue", "prefill", "decode"] as const;

export const enginesSearchSchema = searchParams({});

/** The inventory's filters (each a list: any of), the view, and the adapters picked for compare. */
export const adaptersSearchSchema = searchParams({
  table: stringList(),
  model: stringList(),
  version: stringList(),
  outcome: stringList(),
  stopped_by: stringList(),
  view: oneOf(inventoryViews),
  pick: list(text({ max: 64 }), COMPARE_MAX),
});
export type AdaptersSearch = SearchOf<typeof adaptersSearchSchema>;

export const adapterSearchSchema = searchParams({});

export const compareSearchSchema = searchParams({
  keys: list(text({ max: 64 }), COMPARE_MAX),
});
export type CompareSearch = SearchOf<typeof compareSearchSchema>;

export const jobSearchSchema = searchParams({
  /** Which of the server's latency histograms the distribution chart shows. */
  latency: oneOf(latencyKinds),
});
export type JobSearch = SearchOf<typeof jobSearchSchema>;

export const enginesComponent = lazyRouteComponent(() => import("./EnginesPage"), "EnginesPage");
export const adaptersComponent = lazyRouteComponent(() => import("./AdaptersPage"), "AdaptersPage");
export const adapterComponent = lazyRouteComponent(() => import("./AdapterPage"), "AdapterPage");
export const compareComponent = lazyRouteComponent(() => import("./ComparePage"), "ComparePage");
export const jobComponent = lazyRouteComponent(() => import("./JobPage"), "JobPage");
