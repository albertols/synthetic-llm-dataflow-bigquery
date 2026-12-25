# Synthetic Platform: UX rules

**Claim: every view reads the same way, at 1440 px and 390 px, in dark and light.** It has one `h1`, an explanation one (i) away and a table behind each chart. A status is never only a colour. The `/kit` page shows each piece live.

## Layout

- **One `h1` per page,** through `PageHeader`. Sections use `h2` and cards use `h3`.
- **1440 px at most,** with a gutter of 16 px on phones and 24 px from `md`. The page never scrolls sideways at 390 px. Wide tables scroll inside `TableContainer`, which takes focus.
- **Filters are one row above what they filter.** They live in the URL, so a link carries them. Never put a filter in a chart card.
- **Loading again keeps the old content,** at reduced opacity. Skeletons are for the first load only.

## Explanations — InfoHint

- Put an (i) next to each metric, knob, level, formula term and unusual word. The text comes from the concept registry, never from the page.
- It opens on hover after 150 ms, and on click, tap, Enter or Space. A click keeps it open. Esc closes it and returns the focus.
- Its content is a purpose of two sentences at most, a formula, and how to read a good or bad value. Then come pitfalls and links to primary sources, which open in a new tab.
- It is 24 × 24 px (WCAG 2.5.8).

## Charts — ChartFrame

Choose the form first and the colour last.

- **Categorical colours have a fixed order** (`--chart-1` to `--chart-8`). Never cycle them or sort them by rank. A filter must not change the colour of what stays. Past 8 series, use "Other" or small multiples. Where two marks can touch, use the first 3 only.
- **Sequential** is one hue (`--seq-1` to `--seq-7`, near zero first). **Diverging** is `--div-neg`, `--div-mid` and `--div-pos`.
- **Status colours are only for status,** with an icon and a label. One chart never has both status and categorical colours.
- **One y-axis.** Two scales need two charts.
- **Marks:** bars are 24 px at most, with a 4 px rounded end. Lines are 2 px. Markers are 8 px or more, with a 2 px ring. Text uses text colours, never the colour of a series.
- **Two series or more need a legend.** Tooltips help, but the table has every value.
- **Every chart has "View data".** With `null`, one run or 200 columns, it shows a labelled empty state or a scrolling table, never a `NaN` axis.
- **Show the noise floor** where a metric has one, and write "≈" for a difference it explains. Between two runs, use the [rule of `sdfb-eval compare`](ARCHITECTURE.md#compare-parity-python--typescript).

## 3-D — DeckFrame

- One canvas per view, released when the reader leaves the page.
- Keyboard: arrows pan, Shift and arrows orbit, + and − zoom. The line under the canvas says so.
- Without WebGL2, or when the browser loses it, the frame shows a 2-D view and a banner with the reason.
- Keep a 2-D view or a table of the same data on the page.

## Status, levels, data source

- **`StatusPill`** shows metric, scope and run statuses. `not_evaluated` and `SKIPPED` are neutral, not green.
- **`LevelChip`** shows FIELD, COLUMN, PAIR, ROW, TABLE, RELATIONSHIP and MODEL.
- **The top bar always shows the data source:** MOCK, or BIGQUERY and the project.
- **A key check with no declared key** reads [Not applicable](#isolated-tables-whole-model-launches). **A key that the launch adjusted** has [its own pill](#adjusted-keys-adr-0038).

### A stale evaluation

**An evaluation's status goes through `RunStatusPill`.** In the registry, `RUNNING` is only the last event, not proof that a job runs.

| Last registry event | Age                | The pill                                |
| :------------------ | :----------------- | :-------------------------------------- |
| `FINAL`             | any                | the status of the row                   |
| `RUNNING`           | 24 hours or less   | **Running**, blue, with a spinner       |
| `RUNNING`           | more than 24 hours | **Stale**, amber, with a slashed circle |

- **Why 24 hours:** the tables that an evaluation prepares for itself expire then (`_EXPIRY` in `sdfb_evaluation/context/scope.py`). So the launch or the job most likely ended without a result.
- **It is an inference, so write "most likely".** Never write that the evaluation is over or that its tables have expired.
- **Stale exists only in the browser** (`src/lib/runState.ts`). The registry still says `RUNNING`, and so do the filter and the sort.
- **The run view gives the next step** in a callout: check that no Dataflow job still runs, then [close the row](../../docs/RUN_PLAYBOOK.md#a-running-row-that-never-closes). A test keeps that heading and the link in step.

## Adjusted keys (ADR 0038)

**Claim: the view shows the generator's verdict and the evaluator's status together, and never changes the evaluator's row.**

When a declared key repeats in the source, the launch drops the key and copies the repetition ([ADR 0038](../../docs/adr/0038-measured-conflicts-adjust-the-model.md)). The evaluator still expects a unique key, so any repeat fails. A red FAIL alone would show a faithful copy as a defect.

| Who           | Measure                                                                         | Compared with                                           |
| :------------ | :------------------------------------------------------------------------------ | :------------------------------------------------------ |
| the generator | **repeat share:** the rows beyond the first per key, `1 − distinct keys ÷ rows` | the source's own share, within `repeat_share_tolerance` |
| the evaluator | **duplicate rate:** all rows whose key occurs twice or more                     | zero                                                    |

| Verdict               | Pill                                          | Severity of the finding |
| :-------------------- | :-------------------------------------------- | :---------------------- |
| faithful              | `Adjusted · faithful`, info                   | info                    |
| under or over         | `Adjusted · under` or `Adjusted · over`, warn | warn                    |
| unmeasured or unknown | the evaluator's pill, and `Adjusted?`         | the evaluator's         |
| not adjusted          | the evaluator's pill                          | the evaluator's         |
| the measures disagree | the evaluator's pill, and `Measures disagree` | the evaluator's         |

- **Unmeasured** means that the launch adjusted the key but stored no source share. **Unknown** means that [no `validation_runs` row was found](DATA_CONTRACTS.md#model-adjustments-adr-0038).
- **The evaluator's status stays in words** beside a pill that takes its place: `evaluator: FAIL (threshold 0)`. Counts and headlines stay the evaluator's too.
- **The view checks first.** The share from the evaluator's own counts must equal the generator's to 1e-6. Otherwise it says **Measures disagree** and gives no verdict.
- **Orphan rates do not change.** They answer another question.

![The adjusted-keys strip of eval-0041 in mock mode: five tables, each with its source key-repeat share as a tick, the tolerance as a band and the synthetic share as a dot; one dot sits on its tick, three are left of their band and one is right of it](assets/evaluation-adjusted-keys-1440.png)

_One row per adjusted table. The tick is the source's share, the band is the tolerance and the dot is the synthetic share. A dot in its band is a faithful copy (`E_TABLE`). `A_TABLE` sits at zero: the evaluator passes it, but it does not repeat its key as the source does. Mock mode, 1440 px ([how it was made](assets/README.md))._

Where it shows on the run view:

1. **Interpretation:** a copy that missed ranks after the real FAILs. A faithful one ranks just before the documented INFO. One line says how many FAILs are on adjusted keys. A table that the evaluator passed, but whose copy missed, gets a WARN finding.
2. **Scorecards:** the key row has the pill, both shares, the difference and the tolerance.
3. **Relational:** the section "Model adjustments (ADR 0038)" has one row per table, then the strip.
4. **Model graph:** a "PK adj." chip with a sign: ≈ faithful, ↓ under, ↑ over, ? not readable, ≠ the measures disagree.
5. **Parameters:** a NULL `model_adjusted` says what `validation_runs` knows.
6. **CONFIG, guardrails:** the runs whose gate left out a rule.

**An evaluation of the wrong job** gets a danger callout. Its registry row names an evaluator job as the generation job, so scope and adjustments cannot be joined.

## Isolated tables (whole-model launches)

**Claim: a launch of 100+ unrelated tables fits on one screen. Search and filters reach every table, and a check without a declared key reads "Not applicable".** Such a launch comes from `tables: all` ([DESIGN §4.5](../../docs/DESIGN.md#45-whole-model-launches)).

| The table                                                         | Is drawn as                                                         |
| :---------------------------------------------------------------- | :------------------------------------------------------------------ |
| has a foreign key, or an edge to itself; or is an external parent | a node in the graph, parents on the left                            |
| has none                                                          | a tile in a grid: about ten per row, 12 rows, then the grid scrolls |
| has none, and the evaluation does not cover it                    | nothing; the summary card counts it when it knows the whole model   |

- **A tile is a button** that limits the view to its table. It has the name, `PK`, `no PK` or `PK ?`, the status and the score. It can also have `⇄` for another source table, the batch job (`b03`) and the `PK adj.` chip. A failed key check makes the tile FAIL.
- **Its accessible name says everything** that the colour of its edge says.

**Not applicable.** The evaluator writes a check without a declared key as not evaluated, with a fixed reason. Only for [those two reasons](DATA_CONTRACTS.md#key-checks-with-nothing-to-check) the view says "Not applicable — no primary key declared" or "… no identity columns declared". It ranks them last, in one finding per kind, and the headline counts them apart. Any other reason stays "Not evaluated".

**The model summary card** shows from two tables. It counts tables, primary keys, edges, isolated tables, other sources and batch jobs, and says where the numbers come from. A batch job links to the Dataflow console only when [its region is known](DATA_CONTRACTS.md#the-generation-record-adr-0044). "11 recorded" under 12 batch jobs means that one job wrote no row or was not evaluated.

**Filters** show from ten tables:

| Filter       | URL     | Values                               |
| :----------- | :------ | :----------------------------------- |
| Find a table | `tq`    | part of a name                       |
| Primary key  | `pk`    | any, PK, no PK                       |
| Table status | `ts`    | all, pass, warn, fail, not evaluated |
| Batch job    | `batch` | shown when the tables have one       |
| Order        | `tsort` | worst first, by name                 |

- They narrow the tiles and the scorecard rows only. Findings, totals and the layered graph stay those of the whole run, and the bar says so: "N of M tables".
- The selected table stays visible, even when a filter would hide it.
- **Clear filters** keeps the order. The page ignores a value it does not know in a shared link.

**Long lists** of more than 12 tables scroll in a frame that takes focus, and render only the visible rows. A row that has the focus stays rendered. Each integrity score opens the units behind it: counted, not applicable and not scored.

**The Relational tab** of such a launch says "Isolated tables — no relationships declared".

## Fine-tuning (ADR 0056)

**Claim: every number is a sum of rows, a maximum of peaks, or a ratio of two sums. A quantile shows the bucket it was read in. A fit that the time cap ended never reads as a finished one.**

| A column is                        | Read it as                                                                                                                                 |
| :--------------------------------- | :----------------------------------------------------------------------------------------------------------------------------------------- |
| a gain, such as requests or tokens | the sum of the rows                                                                                                                        |
| a peak, such as the KV cache       | the maximum                                                                                                                                |
| a share or a rate                  | a ratio, computed after the sums                                                                                                           |
| a histogram                        | the buckets added first, then the quantile ([why](../../docs/designs/2026-12-17-fine-tuning-telemetry.md#4-a-serving-row-is-a-difference)) |

- **A fit that the cap ended reads as cut, everywhere.** The list says "Time cap" beside the share of steps run. The adapter's page opens with a notice. Its loss curve runs to the planned steps, and the part not run is shaded. "Ran to its end" is a label of its own.
- **An outcome is a word with an icon:** trained, reused, failed or no model.
- **Keep a table's numbers apart from a worker's.** Requests, tokens and refused records belong to a table. Latency, KV cache, queue and GPU belong to the model server, so to a worker, and the job page says so. An adapter's page shows the client's request seconds instead.
- **A quantile comes with its bucket.** Under each p50, p95 and p99 are the two bounds it was read between. Past the last finite bound it shows `≥`, and in the lowest bucket `≤`, never an invented value. The mean beside them is exact.
- **NULL is "not recorded", never zero.** This happens when the sampler was off, on a Mac without a GPU probe, or for an adapter older than the curve. The panel says what is missing and why.
- **Show a fit's memory as a share of a GPU only when it ran on that GPU.** The trainer reports GB and a GPU profile GiB, so convert one of them.
- **An adapter is "older than the table" only when no row names the launch that fitted it.**
- **A table that does not exist gives an empty section** that names it and its schema file.
- **Compare is not a verdict.** The settings that differ between the launches come first. A difference between two base models or samples is shown, not judged.

## Data on screen

- **Source text is real data.** RAG text (`chunk_text`) and pool values are the operator's own reference data, on a server that only that operator can reach. Show them where they explain a view.
- **Source keys never reach the browser.** A flagged row names its source record by a keyed hash (`h:` and eight hex digits).
- **Fine-tuning rows hold counts and shapes,** never a column name or a value of the table (ADR 0056 D6). The base model's card is a link that the reader's browser opens; the GUI's server fetches nothing.
- **A value newer than the contract** shows as neutral text, never blank and never an error.
- **Timestamps** show seconds or minutes. When one identifies a row, send the exact string back.

## Motion

- Respect `prefers-reduced-motion` in CSS, ECharts, deck.gl and Motion code (`<MotionConfig reducedMotion="user">` or `useReducedMotion()`).
- Motion explains a change. It never decorates.

## Theme

The palette menu in the top bar has two choices, and the browser stores them. They are the [**brand**](../BRANDING.md#brands-and-modes) and the **mode** (dark by default, light, or the system's). Below 1360 px the menu is under "More".

- Colours live only in `src/styles/tokens.css` and the brand packs. Components use the Tailwind names, such as `bg-surface-1` and `text-text-2`.
- Canvas code reads colours with `readToken()`, and again when `useTheme().resolved` changes. A new brand draws the page again from zero.

## Writing

- Short sentences, active voice, sentence case, and numbers with units (`10,000 rows`, `1.5 MB`).
- Each empty or error state says what the reader can do next.
- Where the docs and the code disagree, show what the code does, with `<Callout tone="docs-differ">` beside it.
- One number goes in a `StatTile`, not in a chart with one bar.

## Accessibility checklist (WCAG 2.2 AA)

- A skip link, landmarks (`header`, `nav "Tabs"`, `main`) and `aria-current` on the active tab. After navigation, the page announces the route and moves the focus to `main`.
- Text contrast of 4.5 : 1 or more, and 3 : 1 for borders of controls ([measured](../BRANDING.md#dark-default)). The focus ring is 2 px with an offset of 2 px.
- Each button with only an icon has an `aria-label`. A tooltip repeats it and never replaces it.
- Run the page-level axe test with dialogs closed, because an open Radix dialog hides the page behind it. Test an open one with `new AxeBuilder({ page }).include('[role="dialog"]')`.
- `npm run e2e` runs axe on each tab and on `/kit`, in both themes. A serious or critical finding fails it.
