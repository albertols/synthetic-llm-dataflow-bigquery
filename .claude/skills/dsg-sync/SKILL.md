---
name: dsg-sync
description: Use when replicating a tag or branch of this repository into GoogleCloudPlatform/dataflow-solution-guides (the DSG), refreshing or replacing the open DSG sync PR, or checking that a ref is safe and ready to sync — covers the pre-checks, scripts/dsg/sync.py, its gates, the versioned sync branch and the PR.
---

# DSG sync — golden source → Dataflow Solution Guides

This repository is the **golden source** ([ADR 0040](../../../docs/adr/0040-dsg-donation-golden-source-sync.md)).
`scripts/dsg/sync.py` generates the DSG copy under `pipelines/`, `terraform/` and
`use_cases/` from one ref. **Never edit that copy by hand.** If a DSG reviewer asks
for a change, make it here, release, and re-sync **onto the PR under review**
(`--onto-branch`, step 4). Their threads and pushed commits then survive.

```
ref ─ git archive ─▶ precheck ─▶ manifest select + dsg/ overlays + requirements from uv.lock
    ─▶ retitle the copyright line (Google LLC) ─▶ pin links to unshipped docs
    ─▶ replace owned DSG paths + index rows ─▶ gates (= DSG CI) ─▶ commit
    ─▶ push fork branch sync/<pipeline>-<ref> ─▶ open / update its PR
    ─▶ close older open sync PRs + delete their branches
    (--onto-branch: start from the PR branch's tip, one commit on top, plain push)
```

One sync PR is under review at a time, and its head branch names the
version: `albertols:sync/synthetic-llm-dataflow-bigquery-v0.5.1`.

## Inputs

- `REF`: normally the release tag the release Action just created (`vX.Y.Z`). Use a branch only for a dry run.
- DSG checkout: `~/IdeaProjects/dataflow-solution-guides`, a clone of the
  **fork** with `origin` = `<you>/dataflow-solution-guides` and `upstream` =
  `GoogleCloudPlatform/dataflow-solution-guides`. If it is missing:
  ```bash
  gh repo fork GoogleCloudPlatform/dataflow-solution-guides --clone=false
  git clone https://github.com/<you>/dataflow-solution-guides ~/IdeaProjects/dataflow-solution-guides
  git -C ~/IdeaProjects/dataflow-solution-guides remote add upstream https://github.com/GoogleCloudPlatform/dataflow-solution-guides
  ```
- Tools on `PATH`: `uv`, `gh` (authenticated), `terraform` (or `TERRAFORM_BIN`), `pipenv`, `bash`.

## Steps

1. **Pre-checks in the source** (stop on any failure):
   ```bash
   git fetch --tags && git status --porcelain            # clean tree, REF exists
   uv sync --group dev
   uv run python scripts/dsg/precheck.py                 # sensitive-content gate
   uv run python scripts/dsg/headers.py                  # licence header on every source file
   uv run python scripts/doc/sync_design_refs.py         # Design: docstring lines vs docs/DESIGN.md
   uv run pytest -m "not gpu and not gcp" -q
   uv run ruff check . && uv run mypy packages/sdfb-core/src
   uv run yapf --diff -r --style yapf packages scripts dsg composer public_cloud docker
   uv run pylint --rcfile dsg/pylintrc packages scripts dsg composer public_cloud docker
   ```
   Check the CI run for REF is green: `gh run list --branch master --limit 3`.
2. **Dry run** (stages, installs and gates, but does not commit):
   ```bash
   uv run python scripts/dsg/sync.py --ref "$REF" --dsg ~/IdeaProjects/dataflow-solution-guides --gates full
   ```
   The full gate takes ~30 min: pipenv resolves every dependency, like DSG CI.
   Use `--gates fast` while iterating on the manifest.
3. **Review the diff** in the DSG checkout (`git -C … status`, `git -C … diff --stat`). Look for:
   - files outside the owned paths and index files → a manifest bug, stop;
   - anything under `docs/` you would not publish → tighten `include`;
   - `requirements.txt` changes you cannot trace to `uv.lock` → stop;
   - a figure you did not expect, or an old one → fix the page in the source (see "Figures and pages").
4. **Commit, push and open or update the PR.** The dry run left the DSG
   checkout dirty, and the sync refuses a dirty checkout, so discard it first:
   ```bash
   git -C ~/IdeaProjects/dataflow-solution-guides switch -f main
   git -C ~/IdeaProjects/dataflow-solution-guides clean -fd -- \
       pipelines/synthetic-llm-dataflow-bigquery terraform/synthetic-llm-dataflow-bigquery \
       use_cases/Synthetic_Data_Generation.md
   uv run python scripts/dsg/sync.py --ref "$REF" --dsg ~/IdeaProjects/dataflow-solution-guides \
       --gates full --open-pr [--cloud-run <dataflow job URL>]
   ```
   **Attribution:** the DSG is a Google-owned repository. Its commits and PR
   carry only the maintainer's git identity. Pass no `--trailer` (no AI
   co-author or session trailers) and never add an AI footer to the PR body.

   **Branch and PR:** the sync publishes REF on `branch_prefix` + REF from
   `dsg/manifest.yaml`, e.g. `sync/synthetic-llm-dataflow-bigquery-v0.5.1`.
   | Situation | What `--open-pr` does |
   | :-- | :-- |
   | No open PR for this branch | Opens one from `<you>:<branch>` |
   | Re-sync of the same REF | Force-pushes the branch, updates the PR title and body |
   | **A sync PR is under review** (comments, or commits a reviewer pushed to its branch) | Add `--onto-branch <that PR's head branch>`. The sync starts from the fork branch's tip, lands REF as **one commit on top** and pushes **without force**. It edits that PR's title and body. The PR keeps its number and threads, and the branch keeps its old version in its name. **Never combine this with a rebuild:** a force-push erases the reviewer's commits and detaches every thread |
   | Older sync PRs still open (earlier versions, or the unversioned `sync/synthetic-llm-dataflow-bigquery`) | Comments "Superseded by <new PR>", closes them and deletes their fork branches |

   Only PRs from your fork whose head matches the prefix are closed, never
   anyone else's. Check the output for `closed … (superseded)` lines.

   With `--onto-branch`, discard a dry run with
   `git -C … reset --hard origin/<branch> && git -C … clean -fd`, not with
   `switch -f main`. Read the diff against the PR's current tip: the reviewer
   sees exactly that as "changes since last review".
5. **Watch DSG CI**: `gh pr checks <url> --watch`. Fix any red check **in the
   source**: add a gate to `sync.py` if CI caught something the gates missed,
   then release and re-sync. Never push a fix to the DSG branch by hand.
6. Report the PR URL, the gate table, and whether a live Dataflow run backs
   this ref. If none does, the PR body already says so; don't overstate it.

## Figures and pages

**A page that ships must ship its figures.** The sync stops with `a figure that does not ship` when one is missing.

- Add each `.svg` a shipped page shows to `include` in `dsg/manifest.yaml`, next to the other `docs/assets/diagrams/*.svg` lines.
- DSG pages contain **no mermaid**. Draw with D2 or draw.io as the skill `visual-first-documentation` says, or use a table.
- `scripts/doc/check_docs.py` skips the links of the pages in `dsg/`, because their paths are those of the DSG tree. Check them by hand.

What `rewrite_links` in `scripts/dsg/sync.py` does with a relative link of a staged page:

| The target | Result |
| :-- | :-- |
| ships, or exists in the DSG checkout | the link stays |
| is an image that does not ship | `SyncError`: a figure that does not ship |
| is another file of this repository that does not ship | the link becomes `<source repo>/blob/<sha>/<path>` |
| exists nowhere | `SyncError`: broken links |

**The function does not read an HTML `<img src>`.** Use the Markdown form `![text](path)` in every page that ships.

## Stop conditions

- The precheck finds anything, in the source or in the staged tree.
- `SyncError`, for one of these reasons:
  - an inconsistent manifest: a shipped test loads an unshipped script;
  - a patch whose target and replacement are both missing: the DSG file changed, revisit `patches`;
  - a missing index anchor: the DSG index changed, update `index_rows`;
  - `a figure that does not ship`: a shipped page shows an image that `include` leaves out;
  - broken links, or a dirty DSG checkout.
- `pylintrc-parity` fails: DSG changed `pipelines/pylintrc`. Re-vendor it to
  `dsg/pylintrc`, re-lint the source, release, and re-sync.
- `origin/<branch> moved since the sync fetched it`: someone pushed to the PR
  branch during an `--onto-branch` run. Nothing was forced. Discard and re-run.
- `python-version` fails: a pin disagrees with `.python-version` (the one
  file DSG CI, the image and the tooling all follow). Fix the pin in the source.
- `headers` fails: a shipped source file lacks the exact Apache block, or the
  source holder is named in the staged tree. Run `headers.py --fix` in the source.
- Any gate fails. Nothing is committed; the DSG checkout stays on the sync
  branch for inspection (`git -C … switch main` to discard).
- `unknown manifest keys: ['branch']`: REF predates versioned branches
  (before v0.5.1). Sync a newer tag instead.

## Where things live

| Concern | File |
| :-- | :-- |
| What ships, owned paths, index rows, patches to DSG files (e.g. its CI) | `dsg/manifest.yaml` |
| DSG-only files (launch scripts, setup.py, Cloud Build) | `dsg/pipeline/` |
| Terraform module (tables from `config/bq_schema`, landing tables `LIKE` the public ones, optional Flex Template job) | `dsg/terraform/` |
| Public FK model the DSG launches generate | `config/relationships/gcp_public_fk_example.yaml` (a sample: directory scans skip `*_example.yaml`) |
| Model staging (Hugging Face or ModelScope → GCS, no credentials) | `dsg/pipeline/cloudbuild_stage_models.yaml`, `dsg/pipeline/scripts/02_stage_models.sh` |
| Solution guide page | `dsg/use_cases/Synthetic_Data_Generation.md` |
| GPU → machine family, accelerator and allowed models (`l4`: G2; `t4`: N1, Qwen only); the launches pass `gpu` and the launcher derives `vllm_dtype` from it (`bfloat16`, `float16`) | `gpu_profiles` in `dsg/terraform/main.tf` |
| Launch parameters (kept identical; `terraform test` fails on drift) | `dsg/pipeline/scripts/04_run_dataflow.sh`, `dsg/terraform/dataflow.tf` |
| Sensitive-content rules and hashed tokens | `dsg/precheck.yaml`, `dsg/sensitive_token_hashes.txt` |
| Licence header (this repository's holder here, `Google LLC` in the copy, same lines) | `scripts/dsg/headers.py`; staging calls `retitle` |
| The one design document that ships, and its ADR map (decision records do not ship) | `docs/DESIGN.md`, `scripts/doc/sync_design_refs.py` |
| The Python version (single source; the `python-version` gate compares every pin with it) | `.python-version` |
| Link rewriting for the pages that ship | `rewrite_links` in `scripts/dsg/sync.py` |
| PR body | `dsg/PR_TEMPLATE.md` |
| Engine | `scripts/dsg/sync.py`, `scripts/dsg/precheck.py` (+ tests in `packages/sdfb-tests/tests/unit/scripts/test_dsg_*.py`) |
