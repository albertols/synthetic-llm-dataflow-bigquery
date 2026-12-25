# ADR 0057 — Diagrams are draw.io or D2 with official icons, and documents are short plain English

**Status:** ACCEPTED (2026-12-24). The project owner approved three pilot diagrams the same day.
**Amends:** [ADR 0007](0007-dry-documentation-policy.md) (documentation policy) and the rule of the [ADR index](README.md) that an ADR is never rewritten.

## Context

The documents held 261 mermaid diagrams and about 450,000 words. Mermaid cannot carry product icons on GitHub, and it places boxes without control. The draw.io figures used Google Cloud icons that Google has retired. ADRs averaged 2,000 words against our own limit of half a page.

## Decision

1. **Two tools.** draw.io draws the main architecture figures. [D2](https://d2lang.com) draws modules, flows and sequences. A source and its SVG share one name in [`docs/assets/diagrams/`](../assets/diagrams/). Documents show the SVG.
2. **Colour names the technology.** Orange is Apache Beam, blue is Google Cloud, purple is vLLM, green is NVIDIA. Slate is this repository's Python, and white is plain data.
3. **Icons are official and listed.** [`icons.yaml`](../assets/icons/icons.yaml) records the source, terms and SHA-256 of each one. A green chip stands for an NVIDIA GPU, because the logo needs [written authorization](https://www.nvidia.com/en-us/about-nvidia/legal-info/logo-brand-usage/). The mascot stands for Beam, because the [ASF](https://www.apache.org/foundation/marks/) allows its logo without approval only as a link. Airflow and GitHub Actions keep their own marks: the [ASF FAQ](https://www.apache.org/foundation/marks/faq/) and [GitHub](https://brand.github.com/foundations/logo) allow a logo that shows an integration.
4. **A legend explains colour and line style.** It is one row of keys under the figure. A figure whose labels already say it needs none.
5. **Short plain English.** The rules follow [ASD-STE100](https://www.asd-ste100.org/): at most 25 words in a sentence and 20 in an instruction, active voice, one name per thing, no hyperbole. Acronyms and common GenAI, Big Data and full-stack terms stay.
6. **An ADR may be shortened** when its decision stays the same. It then links its full text at the last tag that held it. It keeps what was explored: options, measurements, dead ends and revisions. The first pass cut the long ADRs to about a quarter and lost that, so the reasoning came back.
7. **The articles stay as their author wrote them.** They are a Medium series with PNG figures, and these rules do not apply to them.

## Consequences

- CI fails on a stale SVG, an unlisted icon, a broken link or a new mermaid block. It needs neither drawing tool, because the check compares digests.
- The mermaid blocks that remain are counted per file in [`docs_checks.yaml`](../../scripts/doc/docs_checks.yaml). A count can only go down.
- [Vale](https://vale.sh) blocks on the files that the same list names. It cannot tell an instruction from a description, so the 20-word limit is for the writer and the reviewer.
- A diagram change needs D2 or draw.io on the author's machine, and the SVG in the same commit.
- `card.py --mermaid` stays. Its output goes to the ignored `runs/` folder.

## Alternatives

- **draw.io for everything:** about 250 more figures to place by hand, with XML diffs that nobody can review.
- **Mermaid with better styles:** no official icons on GitHub.
