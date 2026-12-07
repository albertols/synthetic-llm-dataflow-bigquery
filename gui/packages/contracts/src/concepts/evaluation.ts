/**
 * EVALUATION tab concepts (`eval:` namespace). Metric concepts come from the
 * generated catalogue (`metric:<id>`, catalogue.ts); these explain the views
 * built on top of them: scope, gates, intervals, privacy panels, the compare
 * rules. Owned by the EVALUATION tab (task G2).
 */
import { defineConcepts } from "../concept";

const REPO = "https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master";
const CATALOGUE = `${REPO}/packages/sdfb-evaluation/src/sdfb_evaluation/catalogue/metrics.yaml`;
const SCHEMAS = `${REPO}/packages/sdfb-evaluation/src/sdfb_evaluation/schemas`;
const RELATIONSHIPS = `${REPO}/config/relationships/README.md`;
const CONTRACTS = `${REPO}/gui/docs/DATA_CONTRACTS.md`;
const ADR_0038 = `${REPO}/docs/adr/0038-measured-conflicts-adjust-the-model.md`;
const ADR_0051 = `${REPO}/docs/adr/0051-column-routes-on-record.md`;

const catalogueLink = { label: "Metric catalogue (metrics.yaml)", url: CATALOGUE, kind: "code" } as const;

export const concepts = defineConcepts([
  {
    id: "eval:evaluation",
    title: "Evaluation run",
    purpose:
      "One pass of the evaluator over one generation launch: every table of the relationship model, every metric of the catalogue, written to four BigQuery tables. The registry row (evaluation_data_history) carries the status, the scope checks and the roll-up scores.",
    interpretation: {
      good: "SUCCEEDED: every table was in scope and every metric ran.",
      bad: "PARTIAL or FAILED: read status_reason first; some metrics are missing or not evaluated.",
      tip: "SUCCEEDED_WITH_WARNINGS is operational (sampled mode, scope notes), not a metric failure — the metric counts carry those.",
    },
    pitfalls:
      "RUNNING is the last event the registry holds, not proof that a job is running. A RUNNING event more than 24 hours old with no FINAL event is shown as Stale: the launch or the job most likely ended without recording a result. The row stays RUNNING until a FINAL row is appended.",
    links: [
      { label: "evaluation_data_history schema", url: `${SCHEMAS}/evaluation_data_history.schema.json`, kind: "code" },
      catalogueLink,
    ],
  },
  {
    id: "eval:scope",
    title: "Evaluation scope",
    purpose:
      "Which synthetic rows belong to this launch: landing rows carry no run id, so the evaluator recovers them from the write disposition and the job's own commit window — the whole landing table (table), a snapshot at the window end (as_of), the rows appended in the window (appends), the table at the window end minus a snapshot of its start when copy jobs landed the rows (as_of_diff), or the table as it is now (manual). The scope check says whether that slice is clean.",
    interpretation: {
      good: "Scope OK: the rows in scope are exactly this launch's rows.",
      bad: "Contaminated (another run's rows share the table), count mismatch (rows ≠ rows expected), expired (the snapshot aged out) or empty: the numbers describe a different slice than the launch.",
      tip: "A contaminated scope keeps only this run's rows when it can; the note on the table says what was kept.",
    },
    links: [
      {
        label: "evaluation_data_history — tables[].scope_*",
        url: `${SCHEMAS}/evaluation_data_history.schema.json`,
        kind: "code",
      },
    ],
  },
  {
    id: "eval:reference-verified",
    title: "Reference verified",
    purpose:
      "The digest of the reference sample R the generator read matched the pinned source snapshot. Only then are R and the holdout H the generator's own sets, which the privacy lifts need.",
    interpretation: {
      good: "Verified: memorization and exposure lifts compare R against a true holdout.",
      bad: "Not verified: privacy lifts and the DCR holdout test are not evaluated — never read that as a pass.",
    },
    links: [catalogueLink],
  },
  {
    id: "eval:sampled-mode",
    title: "Sampled mode",
    purpose:
      "The evaluator read a salted row sample of each table larger than --sample_rows instead of every row, at the sample rates shown per table. A metric computed from a sampled side says method = sample with its rate, never exact, and its noise floor or interval is computed at the sampled n.",
    interpretation: {
      tip: "Sampled floors are wider: a difference that is ≈ here may be real at full scale. Re-run in exact mode before a release decision.",
    },
    pitfalls:
      "A metric that needs every row of a side (duplicate keys, orphans, exact matches against the full source, the distinct and entropy ratios, type validity) is not evaluated on a row sample; its row says why and to run exact mode. Never read that as a pass.",
    links: [catalogueLink],
  },
  {
    id: "eval:status-rule",
    title: "How a status is decided",
    purpose:
      "Thresholds are effect sizes and crossing them is inclusive (lower-is-better: WARN at g ≥ warn, FAIL at g ≥ fail). A WARN or FAIL that sampling noise explains becomes PASS, marked “≈ within noise, was FAIL” and scored at the reference, so small tables raise no false alarm.",
    formula:
      "\\text{status} = \\begin{cases} \\text{FAIL} & g \\ge f \\\\ \\text{WARN} & g \\ge w \\\\ \\text{PASS} & \\text{otherwise} \\end{cases} \\quad\\text{then}\\quad \\text{WARN/FAIL} \\to \\text{PASS}\\ (\\approx) \\text{ if } |g - r| \\le \\varepsilon \\text{ or } r \\in [\\mathrm{ci}_{\\mathrm{low}}, \\mathrm{ci}_{\\mathrm{high}}]",
    interpretation: {
      tip: "Whether noise explains a crossing depends on the metric's noise method: a scalar floor (KS, TVD, JSD, Fisher z, MI bias) must cover |g − r|; an interval method (Wilson, Newcombe, DeLong) must have its 95 % CI cover r. g is the gate value (the value, or its 95 % CI bound for lifts and the DCR share — ci_low when lower is better — even when the point value is undefined), r the noise reference (the target, else 0, or 1 when higher is better), ε the noise floor, w and f the thresholds. Higher-is-better metrics mirror the inequalities; warn 0 / fail 0 means FAIL iff g > 0, with no noise check. An infinite g past the bad side is a FAIL; a missing noise floor or CI means no downgrade (“noise check unavailable”).",
    },
    pitfalls:
      "An observed copy or invented category is an event, not an estimate: its Wilson interval never reaches the edge reference (0 or 1), so adherence shares and copy rates are never downgraded, at any n.",
    diagram: "evaluation:metric-bar",
    links: [catalogueLink],
  },
  {
    id: "eval:metric-bar",
    title: "Reading a metric bar",
    purpose:
      "One axis per metric: the grey band is the scalar noise floor around the reference, the amber and red ticks are the warn and fail thresholds, the diamond is the reference baseline and the dot the value, with its 95 % CI whisker when there is one. Interval-method metrics (Wilson, Newcombe, DeLong) have no band: their whisker reaching the reference is what noise looks like.",
    interpretation: {
      good: "Dot inside the grey band, or a whisker that reaches the reference: indistinguishable from sampling noise.",
      bad: "Dot past the red tick, outside the band and with a whisker short of the reference: a real FAIL.",
      tip: "Near the diamond means generation kept what the reference sample carried; far from it means fidelity was lost in generation.",
    },
    diagram: "evaluation:metric-bar",
    links: [catalogueLink],
  },
  {
    id: "eval:gate-ci-bound",
    title: "Gate on the CI bound",
    purpose:
      "Lifts and the DCR holdout share are ratios of small counts, so their status and score read the lower bound of the 95 % interval (ci_low), not the point estimate. A lift of 3× with ci_low 0.03 is not evidence of memorization.",
    formula: "g = \\mathrm{ci}_{\\mathrm{low}} \\quad (\\text{uses\\_ci\\_bound})",
    interpretation: {
      good: "ci_low under the warn threshold: the data do not show a lift at 95 %.",
      bad: "ci_low at or above the threshold: even the most favourable reading shows the lift.",
      tip: "With no copies on either side the lift itself is undefined, but its interval is (0, ∞): the gate reads ci_low 0 and a clean run passes with score 1.",
    },
    links: [
      {
        label: "Clopper & Pearson 1934 — exact binomial interval",
        url: "https://doi.org/10.1093/biomet/26.4.404",
        kind: "paper",
      },
      catalogueLink,
    ],
  },
  {
    id: "eval:lift",
    title: "Memorization lift (rate ratio)",
    purpose:
      "How much more often synthetic rows copy the reference sample R than an equally sized holdout H the generator never saw. 1 means no memorization beyond chance agreement.",
    formula: "\\text{lift} = \\frac{m_R / n_R}{m_H / n_H}",
    interpretation: {
      good: "ci_low below 2: no evidence that the generator copies what it read.",
      bad: "ci_low at or above 5: the generator reproduces its reference rows or values.",
      tip: "When m_H = 0 the point estimate is infinite, and with m_R = m_H = 0 it is undefined; the interval (Clopper–Pearson on m_R | m_R + m_H) still bounds it, and the status reads that bound.",
    },
    pitfalls:
      "A lift is a risk indicator, not a privacy guarantee: a lift of 1 says nothing about attacks that do not need exact copies.",
    links: [
      { label: "Clopper & Pearson 1934", url: "https://doi.org/10.1093/biomet/26.4.404", kind: "paper" },
      {
        label: "Stadler et al. 2022 — Anonymisation Groundhog Day",
        url: "https://www.usenix.org/conference/usenixsecurity22/presentation/stadler",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:privacy-risk",
    title: "Risk indicators, not guarantees",
    purpose:
      "Copy rates, lifts, DCR and NNDR measure how close synthetic rows sit to real ones. They flag risk; they do not prove privacy, which only a formal mechanism such as differential privacy can.",
    interpretation: {
      good: "All clear: no evidence of copying at this n. Keep the flagged-row review.",
      bad: "A fail is actionable: memorized rows or values leak from the reference sample.",
      tip: "Read the lifts (reference vs holdout) before the raw rates: a raw copy rate also counts values that are simply common.",
    },
    pitfalls: "Similarity-based metrics can pass while a membership-inference or linkage attack still succeeds.",
    links: [
      {
        label: "Stadler et al. 2022 — Anonymisation Groundhog Day",
        url: "https://www.usenix.org/conference/usenixsecurity22/presentation/stadler",
        kind: "paper",
      },
      {
        label: "Ganev & De Cristofaro 2023 — similarity-based privacy metrics",
        url: "https://arxiv.org/abs/2312.05114",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:dcr",
    title: "Distance to closest record (DCR)",
    purpose:
      "For each synthetic row, the Gower distance (0–1) to its nearest reference row, next to the same distance for holdout rows. Synthetic rows much closer to R than holdout rows are to R suggest copying — a risk indicator, not a guarantee.",
    formula: "\\mathrm{DCR}(y) = \\min_{x \\in R} d_{\\mathrm{Gower}}(y, x)",
    interpretation: {
      good: "The syn→R and H→R histograms overlap: synthetic rows are as far from R as unseen real rows.",
      bad: "A spike near 0 on syn→R only: near-copies of reference rows.",
    },
    pitfalls: "A good DCR does not rule out attribute inference; it is a similarity measure.",
    links: [
      { label: "Park et al. 2018 — table-GAN (DCR)", url: "https://doi.org/10.14778/3231751.3231757", kind: "paper" },
      {
        label: "Platzer & Reutterer 2021 — holdout-based assessment",
        url: "https://doi.org/10.3389/fdata.2021.679939",
        kind: "paper",
      },
      {
        label: "Gower 1971 — general coefficient of similarity",
        url: "https://doi.org/10.2307/2528823",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:nndr",
    title: "Nearest-neighbour distance ratio (NNDR)",
    purpose:
      "Distance to the nearest reference row divided by the distance to the second nearest. Values near 0 mean a synthetic row sits on top of one real row, away from the rest — a risk indicator, not a guarantee.",
    formula: "\\mathrm{NNDR}(y) = \\frac{d_{(1)}(y, R)}{d_{(2)}(y, R)}",
    interpretation: {
      good: "syn→R close to H→R, both near 1: rows sit among many real neighbours.",
      bad: "A mass near 0 on syn→R only: outliers were reproduced.",
    },
    links: [
      { label: "Zhao et al. 2021 — CTAB-GAN (DCR, NNDR)", url: "https://arxiv.org/abs/2102.08369", kind: "paper" },
      {
        label: "Ganev & De Cristofaro 2023 — limits of similarity metrics",
        url: "https://arxiv.org/abs/2312.05114",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:holdout-share",
    title: "DCR holdout share",
    purpose:
      "Share of synthetic rows whose closest record is in R rather than in an equally sized holdout H. A generator that did not memorize sits at 0.5; the gate reads the Wilson lower bound — a risk indicator, not a guarantee.",
    formula:
      "s = \\frac{\\#\\{y : d(y, R) < d(y, H)\\}}{|Y|},\\qquad g = \\mathrm{ci}_{\\mathrm{low}}^{\\mathrm{Wilson}}(s)",
    interpretation: {
      good: "ci_low ≤ 0.55: consistent with no preference for the reference rows.",
      bad: "ci_low ≥ 0.6: synthetic rows prefer the rows the generator read.",
    },
    diagram: "evaluation:holdout-share",
    links: [
      {
        label: "Platzer & Reutterer 2021 — holdout DCR share",
        url: "https://doi.org/10.3389/fdata.2021.679939",
        kind: "paper",
      },
      { label: "Wilson 1927 — score interval", url: "https://doi.org/10.1080/01621459.1927.10502953", kind: "paper" },
    ],
  },
  {
    id: "eval:row-flags",
    title: "Flagged rows",
    purpose:
      "The most extreme synthetic rows per check (exact copy, near copy, nearest record, detectable), identified by their synthetic keys. The matched source record is a keyed hash (h: and eight hex digits); raw source keys are never written.",
    interpretation: {
      tip: "Look up a flagged synthetic key in the landing table. The hash names one source record within an evaluation; two evaluations agree on it only when both ran with the operator's label key (--label_key_uri), because the default key is ephemeral.",
    },
    links: [{ label: "evaluation_row_flags schema", url: `${SCHEMAS}/evaluation_row_flags.schema.json`, kind: "code" }],
  },
  {
    id: "eval:wilson",
    title: "Wilson interval",
    purpose:
      "A 95 % interval for a proportion k/n that stays inside [0, 1] and behaves at k = 0. Two proportions whose intervals overlap widely are not told apart at this n.",
    formula:
      "\\frac{\\hat p + \\frac{z^2}{2n} \\pm z\\sqrt{\\frac{\\hat p(1-\\hat p)}{n} + \\frac{z^2}{4n^2}}}{1 + \\frac{z^2}{n}}",
    links: [
      { label: "Wilson 1927", url: "https://doi.org/10.1080/01621459.1927.10502953", kind: "paper" },
      {
        label: "Newcombe 1998 — difference of proportions",
        url: "https://doi.org/10.1002/(SICI)1097-0258(19980430)17:8%3C873::AID-SIM779%3E3.0.CO;2-I",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:ks-bracket",
    title: "KS bracket (binned)",
    purpose:
      "From bin counts alone the true KS distance is only known within a bracket: the largest CDF gap at the bin edges is a lower bound, and the gap the mass inside one bin could hide is an upper bound. The catalogue value is the lower bound.",
    formula: "d_{\\mathrm{lo}} = \\max_{e} |F_s(e) - F_y(e)| \\;\\le\\; D_{\\mathrm{KS}} \\;\\le\\; d_{\\mathrm{hi}}",
    interpretation: {
      tip: "A wide bracket means the bins are coarse where the CDFs differ; the ECDF marker sits at the edge of the largest gap.",
    },
    diagram: "evaluation:ks-bracket",
    links: [
      { label: "Smirnov 1948 — two-sample KS", url: "https://doi.org/10.1214/aoms/1177730256", kind: "paper" },
      { label: "Massart 1990 — DKW constant", url: "https://doi.org/10.1214/aop/1176990746", kind: "paper" },
    ],
  },
  {
    id: "eval:ecdf",
    title: "Empirical CDF with a noise band",
    purpose:
      "The share of values at or below each bin edge, source against synthetic. The grey band is the source CDF ± the KS noise floor: a synthetic curve inside it is indistinguishable at this n.",
    formula: "F_n(t) = \\frac{1}{n} \\sum_i \\mathbf{1}[x_i \\le t]",
    links: [{ label: "Massart 1990 — DKW inequality", url: "https://doi.org/10.1214/aop/1176990746", kind: "paper" }],
  },
  {
    id: "eval:qq-plot",
    title: "Q–Q plot",
    purpose:
      "Synthetic quantiles against source quantiles at the same probabilities. Points on the diagonal mean the two distributions agree; a bend shows where they part.",
    interpretation: {
      tip: "Points above the diagonal in the right tail: the synthetic tail is heavier. A flat run of points: a value repeated where the source spreads.",
    },
    links: [
      {
        label: "Wilk & Gnanadesikan 1968 — probability plots",
        url: "https://doi.org/10.1093/biomet/55.1.1",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:matched-n",
    title: "Why matched n",
    purpose:
      "Entropy and distinct counts grow with the number of rows read, so a 90-million-row synthetic table always looks more diverse than a 100,000-row source. The evaluator compares both sides at the same n, the smaller side's row count.",
    formula: "\\hat H_{\\mathrm{plug\\text{-}in}}(n) \\approx H - \\frac{K - 1}{2n}",
    interpretation: {
      good: "Ratio near 1 at matched n: the generator reproduces the source's diversity.",
      bad: "Below 1: mode collapse or a capped pool; above 1: invented values.",
    },
    diagram: "evaluation:matched-n",
    links: [
      {
        label: "Paninski 2003 — entropy estimation bias",
        url: "https://doi.org/10.1162/089976603321780272",
        kind: "paper",
      },
      catalogueLink,
    ],
  },
  {
    id: "eval:hashed-labels",
    title: "Hashed labels (literal policy D6)",
    purpose:
      "A category is shown literally only when its column has at most 50 source-distinct values and the value occurs at least 10 times in the source. Everything else is a keyed hash h:xxxxxxxx, so rare values never leave the evaluator.",
    interpretation: { tip: "Hashes are stable within an evaluation, so source and synthetic bars still line up." },
    links: [{ label: "GUI data contracts — payload shapes", url: CONTRACTS, kind: "docs" }],
  },
  {
    id: "eval:detection",
    title: "Detection ROC",
    purpose:
      "A classifier tries to tell synthetic rows from source rows; its ROC curve and AUC measure how detectable the synthetic data is. AUC 0.5 is indistinguishable, 1.0 trivially separable.",
    formula: "\\mathrm{AUC} = P(\\hat p(y) > \\hat p(x)),\\ y \\in \\text{syn},\\ x \\in \\text{src}",
    interpretation: {
      good: "Curve on the diagonal, AUC band touching 0.5.",
      bad: "AUC ≥ 0.85: the classifier separates the sets easily — some column or joint pattern gives the data away.",
      tip: "The band is the binormal ROC at the AUC interval's bounds (DeLong, or Hanley–McNeil when per-row scores are not stored).",
    },
    links: [
      { label: "DeLong et al. 1988 — comparing AUCs", url: "https://doi.org/10.2307/2531595", kind: "paper" },
      {
        label: "Hanley & McNeil 1982 — AUC standard error",
        url: "https://doi.org/10.1148/radiology.143.1.7063747",
        kind: "paper",
      },
      { label: "Snoke et al. 2018 — pMSE utility", url: "https://doi.org/10.1111/rssa.12358", kind: "paper" },
    ],
  },
  {
    id: "eval:model-graph",
    title: "Model graph",
    purpose:
      "The relationship model of the launch: one node per table, coloured by its overall score, one arrow per foreign key from child to parent, marked by its orphan and fan-out status. Click a table to scope the views below to it.",
    interpretation: {
      tip: "Dashed nodes are external parents the launch did not generate; dashed arrows are documented edges (enforced: false).",
    },
    links: [{ label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" }],
  },
  {
    id: "eval:isolated-tables",
    title: "Isolated tables",
    purpose:
      "Tables with no foreign key to or from any other table of the launch: there is no relationship to draw, so the model graph packs them into a grid of tiles instead of one tall column. Each tile shows the table's overall score and, when the launch adjusted its declared primary key, the PK adj. chip.",
    interpretation: {
      tip: "Click a tile to scope every section to that table.",
    },
    links: [
      { label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" },
      { label: "GUI UX rules", url: `${REPO}/gui/docs/UX.md`, kind: "docs" },
    ],
  },
  {
    id: "eval:not-applicable",
    title: "Not applicable (no key declared)",
    purpose:
      "The relationship model declares no primary key (or no identity columns) for this table, so there is no key whose duplicates could be counted: the evaluator writes the check as not evaluated with that reason, and the GUI shows it as not applicable — not a gap, never a FAIL. The table's integrity score is then the mean over the units it has: its columns and its row count.",
    pitfalls:
      "Any other reason (sampled mode, no synthetic rows) stays Not evaluated: that one is a gap in the evaluation, and not a pass.",
    links: [
      { label: "Metric catalogue — table.pk_duplicate_rate", url: CATALOGUE, kind: "code" },
      { label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" },
    ],
  },
  {
    id: "eval:model-summary",
    title: "Model summary",
    purpose:
      "What the launch declared, in counts: its tables, how many declare a primary key, the foreign keys between them, the isolated ones, the tables read from another source table and the batch jobs a whole-model launch was split into. The counts come from the launch's generation record when it has one, else from the registry and the metric rows.",
    interpretation: {
      tip: "Disabled tables are counted only when the GUI can read the whole model: a launch records only the tables it generated.",
    },
    links: [
      { label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" },
      { label: "GUI data contracts", url: CONTRACTS, kind: "docs" },
    ],
  },
  {
    id: "eval:integrity-units",
    title: "Integrity units",
    purpose:
      "A table's integrity score is the mean over units: each column once, each table-level check once (row count, key duplicates) and each foreign key where the table is the child once. A unit with nothing scored — a key check with no key declared, an INFO row — is left out, so it neither raises nor lowers the score.",
    links: [catalogueLink],
  },
  {
    id: "eval:documented-edge",
    title: "Documented edge",
    purpose:
      "A foreign key declared with enforced: false: the launch does not generate children from it, so its orphan rate is reported as INFO next to the source's own orphan rate — never as a FAIL.",
    interpretation: {
      tip: "Compare the synthetic orphan rate with orphan_rate_source: a source with deleted parents has orphans too.",
    },
    links: [{ label: "Relationship models — enforced and enabled", url: RELATIONSHIPS, kind: "docs" }],
  },
  {
    id: "eval:model-adjusted",
    title: "Adjusted model (ADR 0038)",
    purpose:
      "The relationship model declared this key as unique, but a full scan of the source proved it repeats. The launch trusted the data: it dropped the key from the effective model, kept generating the source's children-per-parent distribution, still counted pk.duplicate without removing rows, excluded only that rule from this table's gate, and then compared the synthetic repeat share with the source's.",
    interpretation: {
      good: "Faithful: the synthetic key repeats as often as the source's (within ±5 points). A non-zero PK duplicate rate is then the intended copy, not a defect.",
      bad: "Under / over: the copy missed — the synthetic key is more unique (under) or more repeated (over) than the source. Fix the fan-out or the declared key, not the duplicates.",
      tip: "If joins on this key must be unique downstream, the declared pk: is wrong for this source — declare the real key (add the completing columns) in config/relationships/*.yaml.",
    },
    pitfalls:
      "The evaluator's table.pk_duplicate_rate counts every row on a repeated key (first rows included) and has no source baseline, so it reads ≈ 2× the generator's repeat share on a 2-children-per-key table and always FAILs. “Adjusted?” means the generator row could not be joined to this evaluation, or that the launch measured no source share — read the launch log's model_adjustment milestones.",
    links: [
      { label: "ADR 0038 — measured conflicts adjust the model", url: ADR_0038, kind: "adr" },
      {
        label: "ADR 0036 — parent-driven fan-out generation (D6)",
        url: `${REPO}/docs/adr/0036-parent-driven-fanout-generation.md`,
        kind: "adr",
      },
      { label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" },
      { label: "config/thresholds.yml — pk.duplicate", url: `${REPO}/config/thresholds.yml`, kind: "code" },
      { label: "Metric catalogue — table.pk_duplicate_rate", url: CATALOGUE, kind: "code" },
    ],
    level: "table",
  },
  {
    id: "eval:repeat-share",
    title: "Key-repeat share and duplicate rate",
    purpose:
      "Two measures over the same declared key. The generator's repeat share is the share of rows beyond the first per key; the evaluator's duplicate rate is the share of rows whose key occurs at least twice, first rows included.",
    formula:
      "\\begin{aligned} \\text{repeat share} &= 1 - \\frac{\\text{distinct keys}}{\\text{rows}} \\\\ \\text{duplicate rate} &= \\frac{\\text{rows whose key occurs} \\ge 2 \\text{ times}}{\\text{rows}} \\end{aligned}",
    interpretation: {
      good: "They describe one fact: 1 − distinct keys ÷ rows, from the evaluator's own counts, equals the generator's landing repeat share. The run view checks that (to 1e-6) before it shows a verdict.",
      tip: "E_TABLE: 1,000,000 distinct keys over 2,010,415 rows give a repeat share of 0.5026, while 2,010,391 of those rows sit on a repeated key: a duplicate rate of 0.99999. Only 24 rows have a key to themselves.",
    },
    pitfalls:
      "Where every key holds exactly two rows the duplicate rate is 1 and the repeat share 0.5: the rate reads about twice the share, and neither is a defect by itself. A row whose key has a NULL part is left out of the evaluator's keys, while the generator groups NULL as a value, so on NULL keys the two can differ: the run view then says the measures disagree instead of giving a verdict.",
    links: [
      { label: "ADR 0038 — measured conflicts adjust the model (D4)", url: ADR_0038, kind: "adr" },
      {
        label: "model_adjustment.py — repeat shares and the ±0.05 tolerance",
        url: `${REPO}/packages/sdfb-core/src/sdfb_core/contracts/model_adjustment.py`,
        kind: "code",
      },
      { label: "Metric catalogue — table.pk_duplicate_rate", url: CATALOGUE, kind: "code" },
    ],
    level: "table",
  },
  {
    id: "eval:fanout",
    title: "Fan-out",
    purpose:
      "Children per parent along a foreign key: how many orders each user has. The evaluator compares the source and synthetic distributions and stores the distances (fan-out TVD and W1, the mean ratio, the childless-parent share, the parent coverage), not the histograms.",
    interpretation: {
      good: "Fan-out TVD within its noise floor, mean ratio near 1, childless-parent share unchanged.",
      bad: "A childless-parent share that drops to 0: every synthetic parent got a child the source's parents often lack.",
    },
    links: [{ label: "Relationship models — README", url: RELATIONSHIPS, kind: "docs" }],
  },
  {
    id: "eval:info-status",
    title: "INFO and other statuses",
    purpose:
      "An INFO row is measured but not graded: the metric has no thresholds (Wasserstein in column units, fan-out W1, the source's own orphan rate), it is the orphan rate of a documented foreign key (enforced: false), or it is the copy rate of a column that is not free text (numeric and temporal values collide with a dense source by domain size, and reusing a rare real category or identifier is not evidence of memorization). INFO rows count in every total, never pass or fail, and carry no score.",
    interpretation: {
      tip: "“Other status” counts rows whose status is newer than this GUI's vocabulary; they are shown as plain text wherever they appear. Every breakdown here adds up to its total.",
    },
    links: [catalogueLink],
  },
  {
    id: "eval:engine-route",
    title: "Engine route and evaluator kind",
    purpose:
      "The engine's route is how the generation produced a column, written into its record before the job (derived.generation_plan); the evaluator's kind is how it scored the column, decided from the source's statistics. A flag marks the two disagreements that change what the scores mean: a column a model wrote, scored as categorical, and a column scored as free text that no model wrote.",
    interpretation: {
      tip: "A launch from before ADR 0051, or an engine that does not say, recorded no route: only the kind is shown.",
    },
    links: [{ label: "ADR 0051 — column routes on the record", url: ADR_0051, kind: "adr" }],
  },
  {
    id: "eval:sweep",
    title: "Seed sweep",
    purpose:
      "Runs that differ only in their seed: the same engine, generator version, tables, rows requested and generation parameters with the seed removed, read from the registry. Its readings are means with a seed-to-seed standard deviation, and two sweeps differ on a reading only beyond that spread: a Welch interval at 95 % for the comparison as a whole, shared out over the readings judged, with three seeds a side at least.",
    pitfalls:
      "A run whose seed is derived stays single, and each run keeps its own config digest (it includes the seed). Two runs that agree by chance are no spread: below three seeds nothing is judged.",
    links: [
      {
        label: "scripts/local/sweeps.py — the rule the GUI ports",
        url: `${REPO}/scripts/local/sweeps.py`,
        kind: "code",
      },
      {
        label: "Welch 1947 — the generalization of Student's problem",
        url: "https://doi.org/10.1093/biomet/34.1-2.28",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:engines",
    title: "Engines side by side",
    purpose:
      "The latest evaluation of each engine for one set of tables and one row count, per metric family; an evaluation that is a run of a seed sweep stands for its sweep. Engine names come from the registry.",
    links: [catalogueLink],
  },
  {
    id: "eval:row-rules",
    title: "Rules within a row",
    purpose:
      "Rules the source obeys inside each row — an order between two columns, columns NULL on the same rows, a value that fixes another, a calendar part of a timestamp — discovered on a source sample and counted on the landed rows. A correlation near the source's can hide many rows that break such a rule, which the share broken shows next to the source's own share.",
    pitfalls:
      "Catalogue 1.1.0 and later only; a table whose source obeys no rule writes no row, which is not a failure.",
    links: [{ label: "ADR 0051 — rules within a row as metrics (D3)", url: ADR_0051, kind: "adr" }],
    level: "pair",
  },
  {
    id: "eval:heatmap",
    title: "Column × metric heatmap",
    purpose:
      "One row per column and one cell per field- or column-level metric, worst rows first. Each cell shows the status icon and the raw value; open a row for its drawer.",
    interpretation: {
      tip: "An empty cell means the metric does not apply to that column kind; “n/e” means it applied but was not evaluated (the drawer gives the reason).",
    },
    links: [catalogueLink],
  },
  {
    id: "eval:interpretation",
    title: "Automatic interpretation",
    purpose:
      "Sentences built from each metric's catalogue interpretation, its status, its noise floor and its reference baseline. They rank what to look at first; the numbers next to them are the evidence.",
    interpretation: {
      tip: "“Indistinguishable at this n” means below the noise floor, not zero; a larger n could still find a difference.",
    },
    links: [catalogueLink],
  },
  {
    id: "eval:correlation-delta",
    title: "Correlation matrices",
    purpose:
      "Pearson (numeric) correlations of the source and of the synthetic table on a paired sample, and their difference. Joint structure lives here: marginals can all pass while every correlation is lost.",
    formula: "\\Delta_{ij} = r^{\\mathrm{syn}}_{ij} - r^{\\mathrm{src}}_{ij}",
    interpretation: {
      good: "Δ near 0 everywhere (within the Fisher-z noise floor).",
      bad: "|Δ| ≥ 0.2 on a pair: the generator broke that dependence.",
    },
    links: [{ label: "Fisher 1915 — z-transform of r", url: "https://doi.org/10.2307/2331838", kind: "paper" }],
  },
  {
    id: "eval:contingency",
    title: "Contingency tables",
    purpose:
      "Joint category shares of two columns, source against synthetic. The pairs with the largest total variation are shown; the Δ map says which combinations were over- or under-produced.",
    formula: "\\mathrm{TV} = \\tfrac12 \\sum_{i,j} |p_{ij} - q_{ij}|",
    links: [catalogueLink],
  },
  {
    id: "eval:comparable",
    title: "Comparable runs",
    purpose:
      "Two evaluations are directly comparable only with the same catalogue version, the same evaluator version and, per table, the same encoding plan (bins, dictionaries, pairs). Otherwise a delta may measure the ruler, not the data.",
    interpretation: {
      tip: "Not comparable does not mean useless: statuses are still each run's own verdict. Deltas between them are what you cannot trust.",
    },
    links: [catalogueLink],
  },
  {
    id: "eval:approx",
    title: "≈ (within noise)",
    purpose:
      "A difference between two runs that their own sampling noise explains: within the two rows' noise floors combined or, for a metric that carries confidence intervals instead, between two intervals that overlap. It is shown as ≈, never as better or worse, by the rule sdfb-eval compare applies.",
    formula: "|v_B - v_A| \\le \\sqrt{\\varepsilon_A^2 + \\varepsilon_B^2} \\Rightarrow \\approx",
    interpretation: {
      tip: "Both rows must carry a floor (the two estimates' noise is independent, so the floors add in quadrature); then the floors decide alone. Without two floors, all four interval bounds must be stored and finite. With neither, the row reads “no noise floor” and its delta is judged by the metric's direction.",
    },
    diagram: "core:noise-floor",
    links: [
      { label: "Massart 1990 — DKW", url: "https://doi.org/10.1214/aop/1176990746", kind: "paper" },
      catalogueLink,
    ],
  },
  {
    id: "eval:encoding-plan",
    title: "Encoding plan digest",
    purpose:
      "A digest of how the evaluator encoded a table: bin edges, category dictionaries, the column pairs it profiled. Two runs with different digests measured with different rulers.",
    links: [{ label: "evaluation_metrics schema", url: `${SCHEMAS}/evaluation_metrics.schema.json`, kind: "code" }],
  },
  {
    id: "eval:pareto",
    title: "Fidelity–privacy frontier",
    purpose:
      "Each run as a point (fidelity score, privacy score). A run is on the frontier when no other run is at least as good on both and better on one.",
    interpretation: {
      tip: "Moving along the frontier trades fidelity for privacy; a run inside it is beaten on both by a frontier run.",
    },
    links: [
      {
        label: "Goncalves et al. 2020 — utility vs privacy of synthetic data",
        url: "https://doi.org/10.1186/s12874-020-00977-1",
        kind: "paper",
      },
    ],
  },
  {
    id: "eval:parallel",
    title: "Parameters → scores",
    purpose:
      "One polyline per run across its generation parameters and its family scores. Lines that bundle on a parameter value and end high on a score suggest the setting that helps.",
    interpretation: {
      tip: "Brush an axis to keep only the runs in a range; correlation is not causation with a handful of runs.",
    },
    links: [
      { label: "Inselberg 1985 — parallel coordinates", url: "https://doi.org/10.1007/BF01898350", kind: "paper" },
    ],
  },
  {
    id: "eval:saved-views",
    title: "Saved views",
    purpose:
      "Every filter lives in the page URL, so a view is saved by bookmarking or sharing the link. Named views are kept in this browser only.",
    links: [{ label: "GUI UX rules — filters in the URL", url: `${REPO}/gui/docs/UX.md`, kind: "docs" }],
  },
  {
    id: "eval:catalogue-version",
    title: "Catalogue version",
    purpose:
      "The metric catalogue the evaluation applied. The (i) hints here come from the catalogue this GUI was built with; when the evaluation used another version, its stored statuses and thresholds win.",
    links: [catalogueLink],
  },
]);
