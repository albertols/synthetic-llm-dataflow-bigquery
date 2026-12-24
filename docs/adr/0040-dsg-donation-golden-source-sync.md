# ADR 0040 — Donated to the Dataflow Solution Guides; this repository stays the golden source

**Status:** ACCEPTED (2026-09-14), amended 2026-09-19 (A1 to A5) and 2026-09-26 (A6).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0040-dsg-donation-golden-source-sync.md)
**How to run a sync:** [`.claude/skills/dsg-sync/SKILL.md`](../../.claude/skills/dsg-sync/SKILL.md), `/dsg-sync <tag>`

## Context

This solution is also a guide in the [Dataflow Solution Guides](https://github.com/GoogleCloudPlatform/dataflow-solution-guides) (DSG). Both repositories are public and keep changing. The DSG has its own rules: pipenv, a `setup.py`, Google Python style and Terraform for each guide. Content from a real source table had also been committed here once. A copy must never be the place where that is found.

## Decision

**We change only this repository. A script builds the DSG copy from one tag.**

1. `scripts/dsg/sync.py` exports the tag and runs the sensitive-content check.
2. It selects the files of `dsg/manifest.yaml`, adds the overlay in `dsg/` and derives the generated files.
3. It replaces the owned paths in a DSG checkout.
4. It runs the gates, commits and opens the PR.

| | Decision |
| :-- | :-- |
| **D1** | **One direction.** The pipeline folder, the Terraform folder and the use-case page are replaced whole. A change that DSG reviewers ask for is made here, released and synced. DSG commits carry only the maintainer's git identity, with no tool or co-author lines. |
| **D2** | **DSG-only files live here**, in `dsg/`. The manifest lists what ships, the owned paths, the index rows, and small `patches` to other DSG files. |
| **D3** | **Derive, do not copy.** `requirements*.txt` come from `uv.lock`. A link to a file that does not ship points to this repository at the synced commit. |
| **D4** | **This repository uses the DSG code style** (yapf and pylint with `dsg/pylintrc`). The sync stops when the DSG's `pylintrc` differs. |
| **D5** | **A sensitive-content check runs on both sides** (`scripts/dsg/precheck.py`): forbidden paths, secrets, card numbers, IBANs, e-mail addresses, and private words stored only as hashes. |
| **D6** | **The gates copy the DSG's CI** and run before a commit. One failure stops the sync. The PR says "Not yet run in Google Cloud" unless a job is named. |
| **D7** | **The demo is relational and public:** `users → orders → order_items` from `thelook_ecommerce`. Terraform copies the sources and creates the tables. The job creates no table. Weights are staged once, never at run time. An L4 runs the models as shipped. A T4 runs Qwen in `float16`, never Gemma. |

## Amendments

| | After the first review (2026-09-19) and the merge (2026-09-26) |
| :-- | :-- |
| **A1** | **A PR under review is updated in place.** `--onto-branch` adds one commit with a normal push, never a forced one. Without it, a sync opens a new branch and closes our older sync PRs. |
| **A2** | **One design document ships:** `docs/DESIGN.md`, with its glossary and figures. `docs/adr/` and `docs/designs/` stay here. Code cites an ADR by number, and its docstring names the section of DESIGN.md to read (`scripts/doc/sync_design_refs.py`). |
| **A3** | **One licence header, two holders.** The sync changes only the holder line, so both copies keep the same line numbers. |
| **A4** | **No `.sync-source.json` and no licence copy** in the DSG. The README header names the release and commit. The guide's version is fixed in `setup.py` and Terraform. |
| **A5** | **One Python version**, in `.python-version`. A gate compares every other pin with it. |
| **A6** | **Python 3.14 and Beam 2.76**, as in the other guides. This replaces the 3.11 of A5. `whylogs` left the dependencies, because no module used it. |

## Consequences

- A DSG comment costs a release here, not a direct commit there.
- CI here also runs the check, yapf, pylint and the header gate.
- A second sync of the same tag changes nothing.

## Alternatives

- **[Copybara](https://github.com/google/copybara):** the model for D1 to D3, but it needs a JVM and its own language for one destination.
- **`git subtree` or a submodule:** the two layouts differ, and it would carry our full history.
- **A copy by hand:** this is how copies drift and leaks start.
