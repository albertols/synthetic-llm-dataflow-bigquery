# M4 Pro onboarding — synthetic-dataflow-bigquery

End-to-end setup for picking up the project on the M4 Pro after the laptop checkpoint. Covers venv, GCP auth, PyCharm wiring, the recommended task order, and the gotchas that bite later.

Companion to `MODEL_LAYOUT.md` — that doc covers weights only; this one covers everything else.

## TL;DR

```bash
brew install uv
cd ~/IdeaProjects/synthetic-dataflow-bigquery
git pull --rebase
uv sync --group dev
uv run pytest -m "not gpu and not gcp" -q          # expect "68 passed"
gcloud auth application-default login
gcloud config set project <your-dev-project>
```

Point PyCharm at `.venv/bin/python`. Done.

## Venv recommendation — `uv`, not PyCharm's built-in

Use **`uv`** to manage the venv (matches the repo's pyproject layout — three-member uv virtual workspace with dependency groups), and **point PyCharm at the resulting venv** as its interpreter. Don't use PyCharm's "New Environment → Virtualenv" wizard — it doesn't understand the workspace.

Why uv-first:
- One `uv sync` brings all three packages + dev deps + the pinned Python into `.venv/` deterministically.
- Same command runs in CI later — zero environment skew.
- PyCharm 2024.3+ has native uv support.

## Step-by-step

### 0. Prerequisites

```bash
which git python3 gcloud   # all three should resolve
python3 --version          # any: uv installs the pinned 3.14 (.python-version)
```

Install missing tools:
- `git` — should be there on macOS.
- `python3` — `brew install python@3.14` if missing; `uv sync` provisions the pinned 3.14 for the workspace either way.
- `gcloud` — https://cloud.google.com/sdk/docs/install-sdk

### 1. Clone (or pull)

```bash
cd ~/IdeaProjects
git clone <repo-url> synthetic-dataflow-bigquery   # skip if already cloned
cd synthetic-dataflow-bigquery
git pull --rebase                                   # if already cloned
```

### 2. Install `uv`

```bash
brew install uv
# OR: curl -LsSf https://astral.sh/uv/install.sh | sh
uv --version   # confirm >= 0.4
```

### 3. Bootstrap the workspace

```bash
uv sync --group dev
```

One-time ~2–3 min on first install, ~600 MB on disk. Installs `sdfb-core` + `sdfb-beam[gcp]` + `sdfb-tests` + dev tools (ruff, mypy, pytest, hypothesis). Creates `.venv/` at the repo root.

Packages resolve from PyPI (`uv.lock` pins `files.pythonhosted.org`). To use
a private mirror instead, point uv at it for your shell only — e.g.
`export UV_DEFAULT_INDEX=https://<your-mirror>/simple` — rather than editing
`pyproject.toml`.

A machine that resolves again keeps the versions its own `uv.lock` holds
wherever they are still allowed, so its environment can differ from the
committed lock. To install exactly the committed lock, restore it
(`git checkout -- uv.lock`) and run `uv sync --frozen --group dev`, then
`uv run --frozen …`.

If you ever see `ModuleNotFoundError: No module named 'sdfb_core'` after a sync, it means the workspace members weren't installed (e.g. someone removed `sdfb-tests` from the root `dev` group). Quick fix: `uv sync --all-packages --group dev`.

Optional extras for M4 work:

```bash
uv sync --all-packages --group dev --extra embedding --extra library   # RAG (§7) / library (§6) dev
uv sync --all-packages --group dev --extra local                        # the local stack: a real LLM on this Mac
```

**Do NOT install `--extra gpu` on the M4.** vLLM is CUDA-only and the `[gpu]` extra is marked `sys_platform == 'linux'`, so it's a no-op here by design — vLLM's CUDA build only ever runs inside the Dataflow container. The `[gpu]` extra is resolved only when the linux GPU image is built (`docker/Dockerfile`).

A Mac runs the **production client** against a local server instead ([ADR 0047](adr/0047-local-macos-inference-and-emulators.md)): vllm-metal, the vLLM project's Metal backend, installed outside this project's Python, plus BigQuery and GCS emulators. That is the local stack — one-time setup in [`MAC_SETUP_FROM_SCRATCH.md`](../MAC_SETUP_FROM_SCRATCH.md) §11, daily commands in [`LOCAL_STACK.md`](LOCAL_STACK.md). It replaced the in-process MLX smoke of ADR 0010, which is removed. Measured on a 32 GB machine with Qwen 2.5 7B (about 16.5 GiB): on this 24 GB M4 Pro that checkpoint is tight and the registry's smaller Qwen3 4B is the likelier fit — neither has been tried here yet.

### 4. Sanity check — the laptop test suite must pass on the M4

```bash
uv run pytest -m "not gpu and not gcp" -q
```

Expected: all green (~1,737 tests as of 2026-09-14; the exact count grows —
any failure is a setup problem, not a flaky suite).

If any test fails: paste the last ~30 lines back — that's the fastest signal something diverges between the laptop and M4 environments.

### 5. PyCharm wiring (one-time)

1. Settings → Project → Python Interpreter → Add Local Interpreter.
2. Choose the "uv" tab → "Existing environment" → select `<repo>/.venv/bin/python`.
3. In the Project view, right-click `packages/sdfb-tests/tests` → Mark Directory As → "Test Sources Root".
4. (Optional) Right-click `packages/sdfb-core/src` and `packages/sdfb-beam/src` → Mark Directory As → "Sources Root". PyCharm then resolves imports correctly without the `pythonpath` hack.

### 5b. Per-machine env vars via `direnv` (recommended)

Encode per-machine env vars (GCP project, BigQuery client timeout, and — if your network needs them — the standard `HTTPS_PROXY` / `REQUESTS_CA_BUNDLE` vars) in a repo-local `.envrc` so every shell + IDE that enters the directory picks them up automatically. The real `.envrc` is gitignored; commit only `.envrc.example`.

```bash
brew install direnv
echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc       # or your shell rc
source ~/.zshrc
cp .envrc.example .envrc
# edit .envrc — uncomment + set the values for YOUR machine
direnv allow
```

To verify direnv is active: `cd` out of the repo and back in — you should see `direnv: loading .envrc`. To verify BigQuery is reachable from this machine:

```bash
uv run python -c "from google.cloud import bigquery; c = bigquery.Client(project='$(gcloud config get-value project)'); print(list(c.query('SELECT 1 AS x', timeout=30).result(timeout=30)))"
```

Expected: `[Row((1,), {'x': 0})]` in <5s.

PyCharm: install the **EnvFile** plugin (or 2024.3+ has direnv recognition) so the run configs inherit `.envrc` env vars without manual duplication.

### 6. GCP auth

```bash
gcloud auth application-default login    # browser flow
gcloud config set project <your-dev-project>
gcloud auth list                          # confirm active account
gcloud config get-value project           # confirm project
```

Application Default Credentials are what `google-cloud-bigquery` and `apache_beam[gcp]` pick up automatically — no env var plumbing needed.

## What to send back from the M4

After each step, paste these into chat (terse is fine):

1. **After step 2**: `uv --version` output (one line).
2. **After step 3**: last 5 lines of `uv sync --group dev` output, especially if it errored.
3. **After step 4**: the pytest summary line. If anything fails: the last ~30 lines.
4. **After step 6**: output of `gcloud config get-value project` (so we can use the right project ID in subsequent commands).

Once those four come back green, we pick the next task.

## What to run from the M4

The M1 build-out this section used to sequence (DDL extraction → CI image →
vLLM handler → first E2E) shipped in v0.1.0 — current scope lives in
[`ROADMAP.md`](ROADMAP.md), and launching/validating runs is
[`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md)'s job. From the M4 you typically:
trigger CI workflows (`gh workflow run …`, see [`.github/workflows/`](../.github/workflows/)), stage
model weights ([`MODEL_LAYOUT.md`](MODEL_LAYOUT.md)), iterate on real-LLM
behaviour without Dataflow on the local stack
([`LOCAL_STACK.md`](LOCAL_STACK.md)), and launch/interpret Dataflow
runs.

**Gate every run campaign with the predeployment preflight** — one read-only
command that generates the schema files and verifies every
GCS/BigQuery/weights prerequisite exists, printing an OK/KO report with
clickable paths (no DataflowRunner, no `bq mk`):

```bash
uv run python scripts/deployment_prerequisites.py \
    --project "$(gcloud config get-value project)" \
    --source-table <project.dataset.table> \
    --model-uri gs://<bucket>/synthetic/models/gemma4/e4b-it/v1/ \
    --staging-bucket <…-dataflow-staging> --templates-bucket <…-dataflow-templates> \
    --ddl-uri gs://<bucket>/…/ddl.json
```

Exit 0 = ready to launch; 1 = KO (see the `## Actions needed` section of the report). Full checklist + remediation → [`DEPLOYMENT_PREREQUISITES.md`](DEPLOYMENT_PREREQUISITES.md). It supersedes Step A's manual extract (it runs `extract_ddl.py` for you unless `--no-extract`).

## Cross-doc map

When you need information on a concern, go here — don't restate it elsewhere.

- **Infra to provision beforehand** — GCS buckets, BigQuery datasets/tables, IAM (per env) → [`DEPLOYMENT_PREREQUISITES.md`](DEPLOYMENT_PREREQUISITES.md)
- **CI/CD pipeline** (image build, Flex Template deploy, DAG import) → [`.github/workflows/`](../.github/workflows/) + [`docker/Dockerfile`](../docker/Dockerfile); personal-project Cloud Build path → [`public_cloud/deploy/gcp/`](../public_cloud/deploy/gcp/README.md); L4 quota + Dataflow flags → [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md)
- **A real model and BigQuery on this Mac** (no Dataflow, no GCP) → [`LOCAL_STACK.md`](LOCAL_STACK.md)
- **Model weights** — GCS layout, Kaggle download, runtime load, Apple-Silicon caveat → [`MODEL_LAYOUT.md`](MODEL_LAYOUT.md)
- **Locked architecture decisions**, package contract, hard constraints → [`../CLAUDE.md`](../CLAUDE.md)
- **Recipe cards** (DoFn lifecycle, model handler, Mode A validation, …) → `../.claude/skills/*.md`
- **Sub-agent boundaries** (ddl-codegen, gpu-image-builder, b1-rag-engineer, …) → `../.claude/agents/*.md`

## Repo layout

```
packages/sdfb-core/               pure-Python contracts + ABC + codegen (laptop-installable)
packages/sdfb-beam/               Beam pipeline + DoFns + DDL extractor + handlers + CLI
packages/sdfb-tests/              unit + integration tests
docker/                           Dockerfile + .dockerignore + flex_entry.py (the template's entry) + flex_template_metadata.json
scripts/                          extract_ddl, e2e/, release/, doc/, local/
config/                           generator.yaml (link to sdfb-core's defaults) + thresholds.yml + models.yml + relationships/
composer/                         synthetic_beam_bigquery.py (the generation DAG, no deploy marker) + sdfb_batches.py + sdfb_env.yaml (the env overlay workflow 3's sed fills) + evaluation_framework.py
.github/workflows/                ci.yml + gui.yml + release_tag_report.yaml (1_build / 2_deploy / 3_import_dag are untracked: RUN_PLAYBOOK §0a/§0b)
```

When in doubt: `CLAUDE.md` + [`adr/`](adr/) carry the locked decisions from planning. Re-read them if anything ever feels ambiguous.
