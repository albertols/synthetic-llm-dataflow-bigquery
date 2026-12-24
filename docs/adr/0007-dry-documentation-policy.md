# ADR 0007 — DRY across documentation and code

**Status:** ACCEPTED (2026-05-19).
**Amended by:** [ADR 0057](0057-diagrams-and-plain-english.md), which sets the rules for diagrams and English.

## Context

The same fact can appear in `CLAUDE.md`, `docs/`, the skills and the docstrings. Each copy can become wrong when the others change. The layout of the GPU image, for example, was written in two documents and one skill.

## Decision

Each fact has **one home**. Other places link to it.

- **Documents:** the tables of the [`README.md`](../../README.md#find-your-way) and "When in doubt" in [`CLAUDE.md`](../../CLAUDE.md) name the home of each concern.
- **Skills:** a recipe links to the production code, which stays the source of truth.
- **Code:** one type map (`sdfb_core/codegen/types.py`), one place for each pinned version, one engine registry and one file for default values ([ADR 0043](0043-generator-config.md)).

If a value must appear twice, put a comment in both places that names the source.

## Consequences

- An edit has one place to change.
- A reader follows more links, because one document alone gives less of the picture. The tables that name each home reduce that cost.
- A reviewer can see a repeated fact and refuse it.
- Do not build a document by copying another one. When two documents overlap, one wins and the other links to it.
