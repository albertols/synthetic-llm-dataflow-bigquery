---
name: visual-first-documentation
description: Use when writing, updating or shortening any document of this repository (README, DESIGN.md, ADR, design doc, how-to, report, PR description with a figure), when drawing or redrawing an architecture, module, flow or sequence diagram, when replacing a mermaid block, and when adding a config flag that needs an explanation.
---

# Visual-first documentation

A reader gets the answer from the figure and the first sentence. The rest is
detail, and it is short. Decision: ADR 0057.

**Two sources of truth.** A measured number is typed once, in a figure script.
A diagram is drawn once, in a `.drawio` or `.d2` file. Everything else shows them.

## Work in this order

1. **Read the code** that the document describes, and run its examples. Old text is
   a claim, not evidence.
2. **Write the claim** of each figure in one sentence. No claim, no figure.
3. **Choose the form** (next table). Search `docs/assets/diagrams/` and
   `docs/designs/assets/` first, and reuse a figure that exists.
4. **Write the text** around the figures, with the English rules below.
5. **Look at every figure** you rendered, at the width a page gives it (900 px).
6. **Run the checks** (last section).

## Choose the form

| The reader asks | Use |
| :-- | :-- |
| What is this system and what is around it? | draw.io architecture figure |
| Which modules or stages are there, and what goes between them? | D2, top-down or left to right |
| Who calls whom, in what order? | D2 sequence |
| Which case am I in? | table, or D2 decision tree from 4 cases up |
| What does this flag change? | one D2 figure with one group per value |
| How big, how fast, how distributed? | chart from `scripts/doc/make_<topic>_figures.py` |
| What are the values, names or limits? | table |
| Is it one number? | one sentence |

**One level per figure** ([C4 model](https://c4model.com/diagrams)): context
(the system and its neighbours), container (jobs, servers, stores), component
(modules and stages in one job). Do not put a function name in a context figure.

Never add a mermaid block. CI counts the ones left, and the count only goes down.

## Draw

Read [`references/diagrams.md`](references/diagrams.md) before you draw: the D2
skeleton, the classes, the icons, how to render and what goes wrong.

- **Colour names the technology:** orange Beam, blue Google Cloud, purple vLLM,
  green NVIDIA, slate our Python, white plain data. Never use it for status.
- **At most 9 boxes, 3 lines per box, 5 words per arrow.** More means two figures.
- **Icons come from `docs/assets/icons/`** and always have a name beside them.
  Not allowed: the NVIDIA logo, the Beam logo, an icon that is not in `icons.yaml`.
- **Every box that names a technology or a kind of data has its icon.** GitHub
  Actions and Airflow have theirs; a neutral shape serves the rest.
- **Add a legend row** when a colour or a dashed line carries the meaning.
- **Alt text says what the figure says**, not what it is ("Architecture diagram").

For a chart, load the `dataviz` skill first. Then follow
[`references/charts.md`](references/charts.md) for measured and concept figures.

## Write

The rules follow [ASD-STE100](https://www.asd-ste100.org/), adapted to software.

- One idea per sentence. At most **20 words** in an instruction, **25** elsewhere.
- Active voice, present tense. Name the actor: "The launcher drops the key."
- One name per thing. Do not alternate "job", "run" and "launch" for variety.
- Acronyms and common GenAI, Big Data and full-stack terms are welcome.
- No hyperbole, no filler, no history of how the text came to be.
- State limits next to the claim: "proved on the local stack, not on a GPU".
- Instructions are numbered steps that start with a verb. Facts are not steps.
- Bold is for the words a reader scans for, not for whole paragraphs.

## Give each document one job

| Document | Its one job | Words, at most |
| :-- | :-- | --: |
| README | what it is, proof, first command, where to go next | 1,200 |
| `docs/DESIGN.md` section | the claim, one figure, what follows from it, the code | 400 |
| ADR | context, decision, what was explored, consequences, alternatives | no limit |
| Design doc | evidence and geometry behind one ADR | 1,500 |
| How-to, or a page for one flag | one task from start to a checked result | 800 |
| Reference, or a guide made of examples | every value of one thing | no limit |

The count is `wc -w` of the file, tables and links included. A document over its limit has two jobs. Split it, or link the page that owns the
other one. Another page owns the fact? Link it, do not repeat it ([ADR 0007](../../../docs/adr/0007-dry-documentation-policy.md)).

**A config flag** needs its default and a figure with one group per value. For a
number, draw the cases that behave differently: below, at and above a limit. Name
the log line or column that shows which value ran, and the code that reads it.

## Shorten a document

1. List its decisions, numbers, limits and warnings before you cut.
2. Check each against the code. Leave out what is out of date, and report it to the user.
3. Rewrite. Keep each item of the list, or link the page that now holds it.
   Compact means fewer words for the same content, not less content.
4. **An ADR keeps its explorations:** the options with their arguments, the
   measurement or failure behind a decision, dead ends, dated revisions and open items. Cut
   repetition, code narration, test lists and task history.
   [ADR 0036](../../../docs/adr/0036-parent-driven-fanout-generation.md) is the model.
   A long ADR usually keeps half of its words. At a quarter, something is missing.
5. For an ADR, the decision must not change. When a later ADR replaced part of it,
   write "Amended by" with a link in the status, and keep the original decision. Link the full text at the last tag
   that held it: `https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/<tag>/docs/adr/<file>`.
6. Find who links to or quotes the old text: headings are anchors, code cites
   `DESIGN.md` sections, and GUI tests compare quotes word for word.

**Do not rewrite `docs/articles/`.** The owner keeps the articles in their own voice, with PNG
figures for Medium. Repair a dead link there, and nothing else.

## Cite

A decision that leans on an outside method links its primary source on the spot.
That is the paper or the vendor's own page, not a blog. Code comments name the
ADR, never a URL.

## Check

```bash
uv run python scripts/doc/render_diagrams.py --fix          # render what is stale
uv run python scripts/doc/check_docs.py --fix               # links, mermaid counts, unused diagrams
uv run python scripts/doc/check_docs.py --english <file>    # Vale; fix the errors, read the warnings
uv run python scripts/doc/sync_design_refs.py               # after an edit of docs/DESIGN.md
```

- Add a new or rewritten document to `plain_english` in `scripts/doc/docs_checks.yaml`.
- A figure shown by a page that ships to the Dataflow Solution Guides must ship
  too: add its `.svg` to `include` in `dsg/manifest.yaml`.
- No private name in a figure, a caption or an example. `docs/` is public.
