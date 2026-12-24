# Medium article series — index

These are the sources of the Medium series on this project
([medium.com/@serna.alberto.eng](https://medium.com/@serna.alberto.eng)). They live here so
that they stay **aligned with the code**. No article is published yet.

- **Front-matter.** Each draft carries `sources`, `figures`, `medium_url` and `synced_at_commit`.
  Do not paste the front-matter or the provenance footer to Medium.
- **Figures are PNG only,** with animated GIFs in Part 4. Medium renders neither mermaid nor SVG. The draw.io
  sources are next to their PNGs in [`assets/`](assets/), and the generated charts are in
  [`docs/designs/assets/`](../designs/assets/).
- **Length.** At most 5,000 words, in the plain English of
  [ADR 0057](../adr/0057-diagrams-and-plain-english.md).

**Status:** `Draft` (the text is here, not published) · `Published` (`medium_url` is set) ·
`Needs-sync` (the code moved since `synced_at_commit`) · `Stub` (scope only, no text).

| # | Title and file | Scope | Status |
|---|---|---|---|
| 1 | [Why, what, and the shape of the machine](01-building-banking-synthetic-data-intro.md) | The problem and its constraints; the architecture and its checks; the engines; the `generation_plan`; 0 orphans in 10M child rows; 12 terms | Draft |
| 2 | [Type system and free text](02-type-system-freetext-resolution.md) | The profiler's order and thresholds; the 10k sample; the five exits; `llm_prompt_constraint`; the pool ladder and its failovers; the pool store | Draft |
| 3 | [Common runtime](03-common-runtime-cpu-gpu-vllm.md) | One worker pool, split by stage. The vLLM server that a client owns. Processes, the GIL and fleet size. Uniqueness and the DLQ | Draft |
| 4 | [`b1_rag` deep dive](04-b1-rag-deep-dive.md) | Chunks and their identity; the embedder; exact FAISS; the three seed strategies; fidelity against originality; a column of names; why not `apache_beam.ml.rag`. Its data examples are the output of [`b1_rag_walkthrough.py`](../../scripts/doc/b1_rag_walkthrough.py) | Draft |
| 5 | `b2_library` deep dive | A NumPy sampler behind the interface built for `sdgx` (CTGAN); free text patched by the LLM; what it shares with `b1_rag` | Stub |
| 6 | Relational generation by construction | Relationships as config; children from the landed keys of their parents; edge roles; 0 orphans in 10M rows | Stub |
| 7 | Integration testing with GitHub agents | The report prompts as agents; metrics contracts; redacted bundles (`real/` and `oss/`) | Stub |
| 8 | Stats, stress and scale | Entropy, deciles, inverse CDF, DKW, HLL++; the 1M/10M performance anatomy; the economics of stored pools | Stub |
| 9 | CI/CD and infrastructure | Flex Templates, one image, Artifact Registry, precision and GPU machines, driver pins, the release Action | Stub |
| 10 | Evaluation framework | Baselines and noise floors instead of p-values; copies against a holdout; distance to the closest record. The evaluator is built | Stub |

Where a stub starts from:

| # | Sources | Figures that exist |
|---|---|---|
| 5 | ADR [0013](../adr/0013-distribution-estimator-spine.md), [0022](../adr/0022-stats-driven-generation.md), [0025](../adr/0025-marginal-fidelity-by-construction.md); the [engine's README](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/README.md) | `marginal-wave3-*.png` |
| 6 | ADR 0028 to 0038; [`config/relationships/README.md`](../../config/relationships/README.md) | `fk-*.png`, `relationships-*.png`, `fanout-generation.png` |
| 7 | [`.github/prompts/`](../../.github/prompts/); [`RUN_PLAYBOOK.md`](../RUN_PLAYBOOK.md) §5 and §8; [`E2E_TEST_MATRIX.md`](../E2E_TEST_MATRIX.md) | `wave4-verified.png` |
| 8 | ADR [0022](../adr/0022-stats-driven-generation.md), [0042](../adr/0042-self-hosted-platform-gui.md); [source statistics design](../designs/2026-08-05-source-table-stats.md); the GUI's CONFIG tab, below | `stats-*.png`, `sampling-error-dkw.png`, `ws5-cost-anatomy.png` |
| 9 | ADR [0008](../adr/0008-ci-driven-builds.md), 0009, 0015, 0016, [0055](../adr/0055-serving-compatibility-registry.md); [`public_cloud/deploy/gcp/`](../../public_cloud/deploy/gcp/README.md) | none |
| 10 | [ADR 0041](../adr/0041-evaluation-standalone-package.md); [evaluation design](../designs/2026-07-07-evaluation-framework-design.md). Take numbers from a real run only | `eval-*.png` |

### Part 8 groundwork — the CONFIG tab

The CONFIG tab of the [GUI](../../gui/README.md) already shows what Part 8 will explain. The
**Pipeline amp** shows every setting with its value from the code. The **scenario calculator** turns row
counts into the DKW band, the rows per pool value and an estimate of wall time. The **source-stats
explorer** shows what the profiler measured per column. The screenshots are in
[`gui/docs/assets/`](../../gui/docs/assets/README.md).

## Workflow

1. Write or update the article here. Set `synced_at_commit` to the commit that you checked the
   claims against.
2. Paste the text to Medium without the front-matter and the footer. Upload the figures.
3. Set `medium_url` and the status `Published`, in the front-matter and in this table.
4. When the code moves under an article, set its status to `Needs-sync`. A release is the
   moment to check this table.
