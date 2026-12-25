# ADR 0040 — Donated to the Dataflow Solution Guides; this repository stays the golden source

**Status:** ACCEPTED (2026-09-14), amended 2026-09-19 (A1 to A5) and 2026-09-26 (A6).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0040-dsg-donation-golden-source-sync.md)
**How to run a sync:** [`.claude/skills/dsg-sync/SKILL.md`](../../.claude/skills/dsg-sync/SKILL.md), `/dsg-sync <tag>`

## Context

This solution is also a guide in the [Dataflow Solution Guides](https://github.com/GoogleCloudPlatform/dataflow-solution-guides) (DSG): a pipeline folder, a Terraform module and a use-case page. Both repositories are public and keep changing. Without a rule the copy drifts. Reviewers edit it, the source moves on, and each later donation becomes a merge.

The DSG also has its own contract:

| Concern | This repository | DSG CI |
| :-- | :-- | :-- |
| Dependencies | uv workspace, `uv.lock` | pipenv, `requirements*.txt` and a `setup.py` |
| Style | ruff and mypy | yapf and pylint, Google style |
| Tests | `pytest` over `packages/sdfb-tests/tests` | `pytest tests/` in the pipeline folder |
| Infrastructure | described in documents, brought by the user | Terraform for each guide, with Fabric modules |

The donation showed one more hazard. Content from a real source table had been committed here once, in public. A copy must never be the place where that is found.

## Decision

**We change only this repository. A script builds the DSG copy from one tag.**

1. `scripts/dsg/sync.py` exports the tag and runs the sensitive-content check.
2. It selects the files of `dsg/manifest.yaml`, adds the overlay in `dsg/` and derives the generated files.
3. It replaces the owned paths in a DSG checkout.
4. It runs the gates, commits and opens the PR.

| | Decision |
| :-- | :-- |
| **D1** | **One direction.** The pipeline folder, the Terraform folder and the use-case page are replaced whole. A change that DSG reviewers ask for is made here, released and synced. DSG commits carry only the maintainer's git identity, with no tool or co-author lines, because Google owns that repository. Each tag has its own fork branch, so the head of the PR names the version under review. |
| **D2** | **DSG-only files live here**, in `dsg/`. The manifest lists what ships, the owned paths, the index rows, and small `patches` to other DSG files. An old tag syncs with the manifest it shipped with. |
| **D3** | **Derive, do not copy.** `requirements*.txt` come from `uv.lock`, so the pins cannot differ. A link to a file that does not ship points to this repository at the synced commit. The copy stays small and has no dead link. |
| **D4** | **This repository uses the DSG code style** (yapf and pylint with `dsg/pylintrc`). The sync therefore copies code without a reformat on the way out. It stops when the DSG's `pylintrc` differs. |
| **D5** | **A sensitive-content check runs on both sides** (`scripts/dsg/precheck.py`): forbidden paths, secrets, card numbers, IBANs, e-mail addresses, and private words stored only as hashes. The blocklist therefore never holds the words it blocks. The check gates each PR here, and each staged tree before the sync touches the DSG checkout. |
| **D6** | **The gates copy the DSG's CI** and run before a commit. One failure stops the sync. The PR says "Not yet run in Google Cloud" unless a job is named. |
| **D7** | **The demo is relational and public:** `users → orders → order_items` from `thelook_ecommerce`. Terraform copies the sources and creates the tables. The job creates no table. Weights are staged once, never at run time. An L4 runs the models as shipped. A T4 runs Qwen in `float16`, never Gemma. |

**Why `patches` exist (D2).** The guide sometimes needs a fix in the DSG itself, such as in its CI, before that fix is reviewed there. A patch replaces exact lines and carries a reason. It does nothing once the fix is upstream. It stops the sync when it finds neither the old lines nor the new ones.

**How the demo stays correct (D7):**

- `orders` is driven by `users`, and `order_items` by `orders`. That edge is widened with `user_id`, so the edge to `users` is implied ([ADR 0036](0036-parent-driven-fanout-generation.md) D4). `product_id` comes from an external parent.
- Terraform filters each source copy by its parents, so the source has referential integrity.
- Terraform creates the landing tables `LIKE` the public ones, so they keep the public names and schemas.
- The source copy sets GEOGRAPHY values to NULL. The generator would invent WKT that BigQuery refuses at load, and a column of NULLs generates NULLs.
- The `gpu` variable ties the GPU, its machine family and the vLLM dtype together. Gemma does not work in `float16` ([ADR 0055](0055-serving-compatibility-registry.md)).

## Amendments

The first sync PR ([#289](https://github.com/GoogleCloudPlatform/dataflow-solution-guides/pull/289)) got a review from a DSG maintainer, who also pushed two commits to its branch. A1 to A5 answer that review. D1's direction did not change: each fix was made here first.

| | After the first review (2026-09-19) and the merge (2026-09-26) |
| :-- | :-- |
| **A1** | **A PR under review is updated in place.** `--onto-branch` adds one commit with a normal push, never a forced one. Without it, a sync opens a new branch and closes our older sync PRs. |
| **A2** | **One design document ships:** `docs/DESIGN.md`, with its glossary and figures. `docs/adr/` and `docs/designs/` stay here. Code cites an ADR by number, and its docstring names the section of DESIGN.md to read (`scripts/doc/sync_design_refs.py`). |
| **A3** | **One licence header, two holders.** The sync changes only the holder line, so both copies keep the same line numbers. |
| **A4** | **No `.sync-source.json` and no licence copy** in the DSG. The README header names the release and commit. The guide's version is fixed in `setup.py` and Terraform. |
| **A5** | **One Python version**, in `.python-version`. A gate compares every other pin with it. |
| **A6** | **Python 3.14 and Beam 2.76**, as in the other guides. This replaces the 3.11 of A5. `whylogs` left the dependencies, because no module used it. |

The reasons behind them:

- **A1.** The first design rebuilt the branch from the DSG's `main` and forced the push. That would have erased the reviewer's commits and detached each review thread. A new tag would have opened a second PR and closed the first.
- **A2.** To someone who adopts the guide, the decision records read as a development log. The first design shipped the ADRs and designs that the code cites.
- **A3.** The DSG requires `Google LLC` as the holder on each source file. D4 first promised a copy that is equal byte for byte. It is now equal line for line, so a traceback names the same line in both trees.
- **A4.** The first design took the guide's version and image tag from the synced tag, through `.sync-source.json`. When that file was removed, Terraform silently tagged images `dev`. The version is therefore fixed, as in the other guides. The guide also stopped claiming an automated synchronization.
- **A5.** The review found the container on Python 3.11 and the shipped `.python-version` on 3.12. A second `.python-version` in the overlay had replaced ours. The guide stayed on 3.11, because each Dataflow run until then had used it. `whylogs-sketching` also had no wheel above CPython 3.12 ([PyPI](https://pypi.org/project/whylogs-sketching/#files), checked 2026-09-19).
- **A6.** PR #289 merged on 2026-09-25, marked beta. The maintainer's [comment](https://github.com/GoogleCloudPlatform/dataflow-solution-guides/pull/289#issuecomment-5837875462) named the baseline of the other guides: Python 3.14, Beam 2.76 and Fabric v58. The blocker of A5 was not a real dependency: the DoFn that `whylogs` was declared for was never built. Every other locked package had a CPython 3.14 wheel for linux x86_64. Another guide, `ml_ai_python`, already ran vLLM on that baseline with L4 workers.

Two side effects of A6:

- Beam 2.76 dropped `envoy-data-plane`, so the pre-release pin `betterproto==2.0.0b6` could go.
- F-string fields keep their single quotes. Python 3.14 accepts reused quotes ([PEP 701](https://peps.python.org/pep-0701/)), but yapf 0.43, the DSG's version, cannot parse them.

## Consequences

- A DSG comment costs a release here, not a direct commit there. The PR body says so.
- CI here also runs the check, yapf, pylint and the header gate.
- One reformat commit touched every Python file. `.git-blame-ignore-revs` lists it.
- A second sync of the same tag changes nothing.

## Acceptance

1. `sync.py --ref <tag> --dsg <checkout> --gates full` passes each gate on a clean DSG checkout.
2. A second run with the same tag gives no diff.
3. The DSG's own checks are green on the PR.
4. On a live project, `04_run_dataflow.sh` and then `05_verify_run.sh RUN_ID` report zero PK duplicates and zero FK orphans.

Criterion 4 was open at the last amendment. A6 also asked for one end-to-end Dataflow run on the rebuilt image before the next sync. No document here records either run.

## Alternatives

- **[Copybara](https://github.com/google/copybara):** Google's tool to move code between repositories, and the model for D1 to D3. It needs a JVM and its own configuration language for one source and one destination. It stays an option if more destinations appear.
- **`git subtree` or a submodule:** the two layouts differ (overlays, generated files, pinned links), and it would carry our full history.
- **A copy by hand:** this is how copies drift and leaks start.
