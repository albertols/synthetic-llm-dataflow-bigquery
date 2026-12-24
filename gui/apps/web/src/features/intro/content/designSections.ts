/**
 * "How it works": one card per docs/DESIGN.md section, §1–§12.
 *
 * Every quote is copied, not written: a section's bold **Claim** sentence, or,
 * where a section has none (§8, §9, §10), its lead sentence labelled "Lead".
 * Captions are the italic figure captions of DESIGN.md. `content.test.ts`
 * checks each quote and caption against its source file, and that every
 * DESIGN.md section has its card.
 */
import { repoBlobUrl } from "@/lib/links";

import type { IntroTarget } from "./targets";

export type QuoteSource = "DESIGN.md" | "packages/sdfb-evaluation/README.md";

export type Quote = {
  /** "claim": the section's bold Claim sentence; "lead": its first sentence when it has no claim. */
  kind: "claim" | "lead";
  /** Verbatim (links stripped; backticks mark code). */
  text: string;
  source: QuoteSource;
};

export type ImageVisual = {
  kind: "image";
  /** File name under /assets (synced by `npm run assets:sync`, listed in provenance.json). */
  file: string;
  /** The figure's own alt text in its document, or its printed title. */
  alt: string;
  /** DESIGN.md's italic caption under the figure, verbatim. */
  caption?: string;
};

export type SectionVisual =
  | ImageVisual
  | { kind: "mermaid"; chart: string; ariaLabel: string; caption?: string }
  | { kind: "adr-map" }
  | { kind: "figure-mosaic" };

export type DesignSection = {
  number: number;
  /** The heading text after "## N. ", verbatim. */
  title: string;
  /** GitHub's anchor for the heading. */
  anchor: string;
  quote: Quote;
  /** Further claims of the same section (shown in the detail view). */
  more?: Quote[];
  visual: SectionVisual;
  /** Where to explore it in this app. */
  explore?: { label: string; target: IntroTarget };
};

export const DESIGN_PATH = "docs/DESIGN.md";

export function designUrl(anchor?: string): string {
  return `${repoBlobUrl(DESIGN_PATH)}${anchor ? `#${anchor}` : ""}`;
}

export const DESIGN_SECTIONS: readonly DesignSection[] = [
  {
    number: 1,
    title: "Architecture and the CPU/GPU split",
    anchor: "1-architecture-and-the-cpugpu-split",
    quote: {
      kind: "claim",
      text: "one Dataflow job reads a bounded sample, calls the GPU a bounded number of times and writes validated rows. Nothing leaves the project.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "architecture-overview.svg",
      alt: "One Dataflow job between BigQuery tables, with a vLLM server on the GPU",
    },
  },
  {
    number: 2,
    title: "Engines and the LLM as a distribution estimator",
    anchor: "2-engines-and-the-llm-as-a-distribution-estimator",
    quote: {
      kind: "claim",
      text: "the engine asks the LLM once which values a column can take, and then samples rows without it.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "generation-plan-routing.png",
      alt: "generation_plan — how every column gets its synthesis strategy",
    },
    explore: { label: "Explore the RAG layer", target: { tab: "rag" } },
  },
  {
    number: 3,
    title: "Serving: a vLLM server owned by the engine",
    anchor: "3-serving-a-vllm-server-owned-by-the-engine",
    quote: {
      kind: "claim",
      text: "each worker runs one vLLM server, which the first model call starts and sizes to the GPU it finds.",
      source: "DESIGN.md",
    },
    more: [
      {
        kind: "claim",
        text: "Beam's handlers need every prompt before inference starts. Here, each answer decides the next prompt, and a Beam graph has no loop.",
        source: "DESIGN.md",
      },
    ],
    visual: {
      kind: "image",
      file: "runtime-fleet-topology.png",
      alt: "One worker pool, every stage — what Dataflow starts for a run, and what each GPU worker pulls",
    },
    explore: {
      label: "Serving knobs",
      target: { tab: "config", knob: "client_type" },
    },
  },
  {
    number: 4,
    title: "Relational generation",
    anchor: "4-relational-generation",
    quote: {
      kind: "claim",
      text: "the job generates a child table from the landed keys of its parent. The ratio, the key uniqueness and the referential integrity hold by construction.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "fanout-generation.png",
      alt: "Parent-driven fan-out",
      caption:
        "Left: the parent keys and the source's children-per-parent histogram give the size of a child table. Right: random draws inside one parent key collide, and draws without replacement never do.",
    },
    explore: {
      label: "Relational knobs",
      target: { tab: "config", knob: "generate_fk_relationships" },
    },
  },
  {
    number: 5,
    title: "Fidelity, value pools and constraints",
    anchor: "5-fidelity-value-pools-and-constraints",
    quote: {
      kind: "claim",
      text: "numeric and temporal values are drawn where the source is dense, not uniformly across its range.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "stats-inverse-cdf.png",
      alt: "Inverse transform sampling through the 11-point decile vector",
      caption: "Uniform sampling flattens a skewed column; sampling through its quantiles keeps the shape.",
    },
    explore: {
      label: "Source-stats knobs",
      target: { tab: "config", knob: "source_stats" },
    },
  },
  {
    number: 6,
    title: "Throughput",
    anchor: "6-throughput",
    quote: {
      kind: "claim",
      text: "the time of a job goes to CPU generation and shuffle, not to the GPU.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "throughput-where-time-went.png",
      alt: "Where time went",
      caption:
        "Stored pools remove only the pool branch. CPU generation and the uniqueness shuffle dominate both jobs.",
    },
    explore: {
      label: "Fleet knobs",
      target: { tab: "config", knob: "autoscaling" },
    },
  },
  {
    number: 7,
    title: "Validation and the dead-letter queue",
    anchor: "7-validation-and-the-dead-letter-queue",
    quote: {
      kind: "claim",
      text: "no row is dropped silently. Every rejection has a reason you can query, and the summary row lands even when the run fails.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "validation-guardrails.png",
      alt: "Three lines of defense — the guardrail between the LLM and the lakehouse",
    },
    explore: {
      label: "Guardrail knobs",
      target: { tab: "config", knob: "env" },
    },
  },
  {
    number: 8,
    title: "Configuration",
    anchor: "8-configuration",
    quote: {
      kind: "lead",
      text: "Relational structure is configuration, in `config/relationships/*.yaml` (ADR 0032).",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "relationships-scenarios.png",
      alt: "What each scenario generates",
      caption:
        "One model, four launches: the landing table and one flag decide which tables a launch generates and which edges draw keys.",
    },
    explore: {
      label: "All knobs",
      target: { tab: "config", knob: "relationships_uri" },
    },
  },
  {
    number: 9,
    title: "ADR reference map",
    anchor: "9-adr-reference-map",
    quote: { kind: "lead", text: "Decision records live in the source repository.", source: "DESIGN.md" },
    visual: { kind: "adr-map" },
  },
  {
    number: 10,
    title: "Figure provenance",
    anchor: "10-figure-provenance",
    quote: {
      kind: "lead",
      text: "Every figure has a source in the repository, and this page types no measured number of its own.",
      source: "DESIGN.md",
    },
    visual: { kind: "figure-mosaic" },
  },
  {
    number: 11,
    title: "Evaluation (sdfb-evaluation)",
    anchor: "11-evaluation-sdfb-evaluation",
    quote: {
      kind: "claim",
      text: "a separate CPU job scores the landed tables against the full source. It never fails the generation run.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "eval-noise-floor.png",
      alt: "The same KS value is noise at 1,000 rows and an effect at a million",
      caption: "Concept figure, a seeded simulation, not a measurement of a run.",
    },
    explore: { label: "Open the evaluations", target: { tab: "evaluation" } },
  },
  {
    number: 12,
    title: "Platform GUI",
    anchor: "12-platform-gui",
    quote: {
      kind: "claim",
      text: "a self-hosted app reads the project's BigQuery tables through named, read-only queries with a bytes cap. It writes nothing, and the pipeline does not depend on it.",
      source: "DESIGN.md",
    },
    visual: {
      kind: "image",
      file: "gui-read-path.svg",
      alt: "The browser sends a query name to a local backend, which reads BigQuery or serves mock data",
    },
  },
];

/** Where a quote's source file lives in the repository. */
export function quoteSourceUrl(quote: Quote, section: DesignSection): string {
  return quote.source === "DESIGN.md" ? designUrl(section.anchor) : repoBlobUrl(quote.source);
}
