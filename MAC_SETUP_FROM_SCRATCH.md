# Mac setup from scratch

> Onboarding for a **brand-new Apple Silicon Mac** (nothing installed but the stock
> `/usr/bin/git` and `/usr/bin/python3`): from zero to a green workspace (§1–§10), then to
> the **local stack** (§11) — a real LLM and BigQuery/GCS emulators on this machine, so the
> pipeline runs end to end with no GCP project and no Dataflow job.
> Running against real GCP is [`docs/M4_SETUP.md`](docs/M4_SETUP.md); the decision behind the
> local stack is [ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md).

```mermaid
flowchart LR
  A[Xcode CLT] --> B[Homebrew] --> C[CLI tools<br/>uv · gh · gcloud · node · direnv]
  C --> D[uv python install 3.14]
  D --> E[clone repo]
  E --> F[uv sync --group dev]
  F --> G[health checks green]
  G --> H{needs GCP?}
  H -- yes --> I[gcloud auth + .envrc]
  H -- no --> J[laptop work only]
  G --> K[bootstrap_macos.sh<br/>Colima · vllm-metal · weights · data]
  K --> L[stack.sh up<br/>BigQuery + GCS emulators]
  L --> M[run_local.py<br/>pipeline end to end, real LLM]
```

| Tool | Why this project needs it | Required? |
|---|---|---|
| Xcode Command Line Tools | compilers, `git`, needed by Homebrew | yes |
| Homebrew | installs everything else | yes |
| `uv` | manages Python 3.14 + the 3-member workspace (`pyproject.toml`, `uv.lock`) | yes |
| Python 3.14 | `requires-python = ">=3.14,<3.15"`, `.python-version` = `3.14` | yes (uv provisions it) |
| `gh` | PRs, releases, CI status | recommended |
| Node ≥ 22.12 + npm ≥ 10 | only for the self-hosted GUI in `gui/` (ADR 0042) | optional |
| `gcloud` (+ `bq`) | BigQuery reads, Dataflow submissions — **M4 / GCP machine only** | optional |
| `direnv` | per-machine env vars from `.envrc` | recommended |
| Claude Code | this assistant | yes |
| Colima + `docker` + `docker-compose` | headless Docker runtime for the BigQuery and GCS emulators (§11) | local stack |
| vllm-metal (`vllm`) | the local LLM server, in its own Python 3.12 (§11) | local stack |

---


## 1. Xcode Command Line Tools

```bash
xcode-select --install          # GUI prompt; wait for it to finish
xcode-select -p                 # -> /Library/Developer/CommandLineTools
```

## 2. Homebrew

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Apple Silicon: put brew on PATH (the installer prints these two lines too)
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"

brew --version
```

## 3. CLI tools

```bash
brew install uv gh direnv node@22
brew install --cask google-cloud-sdk      # skip on a laptop with no GCP access

# node@22 is keg-only: add it to PATH
echo 'export PATH="/opt/homebrew/opt/node@22/bin:$PATH"' >> ~/.zshrc

# direnv hook
echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc

source ~/.zshrc
uv --version && gh --version && node --version && direnv version
```

Git identity (once per machine):

```bash
git config --global user.name  "<your name>"
git config --global user.email "<your email>"
gh auth login                    # GitHub.com → HTTPS → browser
```

## 4. Python 3.14 (via uv — do not use the system python3)

```bash
uv python install 3.14
uv python list --only-installed   # confirm a cpython-3.14.x
```

`/usr/bin/python3` stays untouched; the repo's `.venv` uses the uv-managed 3.14.

## 5. Clone + bootstrap the workspace

```bash
mkdir -p ~/PycharmProjects && cd ~/PycharmProjects
gh repo clone <owner>/synthetic-llm-dataflow-bigquery
cd synthetic-llm-dataflow-bigquery

uv sync --group dev               # creates .venv/ with sdfb-core, sdfb-beam[gcp], sdfb-tests + dev tools
```

To install **exactly** the committed lock: `uv sync --frozen --group dev`.
If you see `ModuleNotFoundError: sdfb_core`: `uv sync --all-packages --group dev`.

Optional extras (see `docs/M4_SETUP.md` §3). Extras belong to `sdfb-beam`, so name the
workspace with `--all-packages`; list every extra you want in ONE command, because a sync
removes what it is not asked for:

```bash
uv sync --all-packages --group dev --extra local                                    # the local stack (§11)
uv sync --all-packages --group dev --extra local --extra embedding --extra library  # + B.1 RAG / B.2 library dev
# never --extra gpu on a Mac: vLLM's CUDA build is Linux-only and runs only in the Dataflow image
```

Evaluator (standalone project, own lock — ADR 0041):

```bash
uv sync --project packages/sdfb-evaluation
```

GUI (optional):

```bash
cd gui && npm ci && cd ..
```

## 6. Health checks — all must be green

```bash
uv run python scripts/ci/run_gates.py     # every gate CI runs, one verdict on the last line
```

It reads the steps from `.github/workflows/ci.yml` and exits 0 only when every one passed. A
gate whose tool is not installed (`terraform`, for the Solution Guides' format check) is
reported as `NOT RUN` and the verdict is `INCOMPLETE`, never "passed"; install it
(`brew install hashicorp/tap/terraform`) for a full verdict. The same gates one by one:

```bash
uv run pytest -m "not gpu and not gcp" -q
uv run ruff check .
uv run mypy packages/sdfb-core/src
uv run yapf --diff -r --style yapf packages scripts composer public_cloud dsg docker   # no output
uv run pylint --rcfile dsg/pylintrc packages scripts composer public_cloud dsg docker  # 10.00/10
uv run python scripts/dsg/precheck.py
uv run python scripts/dsg/headers.py
uv run python scripts/doc/sync_design_refs.py

uv run --project packages/sdfb-evaluation pytest packages/sdfb-evaluation/tests -q -m "not gcp"
uv run --project packages/sdfb-evaluation mypy packages/sdfb-evaluation/src
```

## 7. Per-machine env (`direnv`)

```bash
cp .envrc.example .envrc          # .envrc is gitignored
# edit: uncomment/set values for this machine
direnv allow
```

## 8. GCP (only on the machine that talks to GCP)

```bash
gcloud init
gcloud auth login
gcloud auth application-default login
gcloud config set project <your-dev-project>
gcloud config get-value project
```

Then follow [`docs/DEPLOYMENT_PREREQUISITES.md`](docs/DEPLOYMENT_PREREQUISITES.md) and
[`public_cloud/deploy/gcp/README.md`](public_cloud/deploy/gcp/README.md).

## 9. Claude Code

```bash
curl -fsSL https://claude.ai/install.sh | bash     # or: brew install --cask claude-code
claude                                             # first run → log in
```

Run it from the repo root so `CLAUDE.md`, `.claude/skills/` and `.claude/agents/` load.

## 10. PyCharm

Settings → Project → Python Interpreter → Add Local Interpreter → **uv** → Existing →
`<repo>/.venv/bin/python`. Mark `packages/sdfb-tests/tests` as Test Sources Root, and
`packages/sdfb-core/src`, `packages/sdfb-beam/src` as Sources Root.
Formatter: the repo is Google style, **2-space indent** (yapf `--style yapf`).

## 11. Local stack — a real LLM and BigQuery on this Mac

Everything below is development only and touches nothing a Dataflow deployment uses
([ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md)).

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563
  R["📄 run_local.py<br/>installs the shims"]:::data --> P["🔀 same pipeline<br/>FnApiRunner"]:::beam
  P --> C["🧠 VLLMLocalModelClient<br/>production request"]:::gpu
  C --> S["🧠 vllm serve<br/>vllm-metal, own Python"]:::gpu
  S --> W[("📄 models/qwen-2.5-7b-instruct/v1")]:::store
  P --> BQ[("🗄️ bigquery-emulator<br/>:9050")]:::store
  P --> G[("🪣 fake-gcs-server<br/>:4443")]:::store
  G --> BQ
```

The model client is the production `VLLMModelClient` with one thing replaced, the command
that starts the server. The pipeline, the launcher and Beam's BigQuery sinks are unchanged;
`run_local.py` only points this process's Google clients at the emulators first.

### 11.1 One-time setup

```bash
scripts/local/bootstrap_macos.sh --weights --data
```

It is safe to re-run and does five things:

| Step | What | Notes |
|---|---|---|
| Docker runtime | `brew install colima docker docker-compose` | no GUI, no licence prompt |
| LLM server | `brew tap vllm-project/vllm-metal https://github.com/vllm-project/vllm-metal` then `brew install vllm-project/vllm-metal/vllm-metal` | a private Python 3.12; about 2.3 GB and 6 minutes. It does not support Python 3.14, which is why it is not a project dependency |
| Python client | `uv sync --all-packages --group dev --extra local` | adds `openai`, the client library production also uses |
| Weights (`--weights`) | `Qwen/Qwen2.5-7B-Instruct` → `models/qwen-2.5-7b-instruct/v1` | 14.2 GiB, once; `models/` is gitignored |
| Public tables (`--data`) | six `thelook_ecommerce` tables → `data/thelook_ecommerce/`; two months of NYC taxi trips → `data/nyc_taxi/` | 65 MB, once, from a public bucket that needs no account; checksums pinned; `data/` is gitignored |

The weights are the unconverted Hugging Face checkpoint (bf16 safetensors), the same files a
Dataflow launch reads from GCS. This download is the only time the Hub is contacted: the
server is always started with `HF_HUB_OFFLINE=1`.

Expected directory, byte for byte:

```text
config.json                          663
configuration.json                     2   # "{}": written by hand, not on the Hub
generation_config.json               243
merges.txt                       1671839
model-00001-of-00004.safetensors 3945441440
model-00002-of-00004.safetensors 3864726352
model-00003-of-00004.safetensors 3864726424
model-00004-of-00004.safetensors 3556377672
model.safetensors.index.json       27752
tokenizer.json                   7031645
tokenizer_config.json               7305
vocab.json                       2776833
```

### 11.2 Every day

The commands, the data, the three relational models, how to look inside the emulators and
how to keep the model server running between runs are in one place:
**[`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md)**. The shortest loop:

```bash
scripts/local/stack.sh up        # Colima (if stopped, 4 CPU / 8 GiB) + the emulators + seed
uv run python scripts/local/run_local.py --table customers          # one table, real model
uv run python scripts/local/run_local.py --table order_items \
    --source_dataset thelook_ecommerce \
    --relationships config/relationships/gcp_public_fk_example.yaml  # three related tables
uv run python scripts/local/peek.py runs                             # did they pass?
scripts/local/stack.sh down      # discards every emulator table and object
```

A run lands in the emulator and records itself in `validation_runs`, exactly as on Dataflow.
The LLM server is not part of the stack: a launch starts it on the first generation and stops
it at the end, as a worker does (`scripts/local/stack.sh llm` keeps one running instead).

As on every launch, a key set in the config file wins over its flag
([ADR 0043](docs/adr/0043-generator-config.md)), so
[`config/generator.local.example.yaml`](config/generator.local.example.yaml) pins only the
emulator's tables; the client, the weights and the relationship model are launcher flags. To
change a file key, copy the file to `config/<name>.local.yaml` (gitignored) and pass `--config`.

### 11.3 Tests that use the stack

They are opt-in: each runs only when `-m` names its marker, so the default
`pytest -m "not gpu and not gcp"` is unchanged on every machine.

```bash
uv run pytest -m emulator -q                  # BigQuery + GCS paths, fake client, three relational models
uv run pytest -m local_llm -q                 # the production request against the real server
uv run pytest -m "local_llm or emulator" -q   # all of it, including a real-model launch per engine
```

### 11.4 What differs from Dataflow, and what does not

| | Dataflow | Local stack |
|---|---|---|
| Model client code | `VLLMModelClient` | the same class; `VLLMLocalModelClient` overrides the server command only |
| Request, guided JSON, parsing | `response_format=json_schema`, strict parse | identical (inherited) |
| Server | vLLM on CUDA (L4/T4) | vllm-metal: upstream vLLM frontend and decoder, Metal backend |
| Weights | pulled from GCS to local SSD | the same files, read in place |
| Runner | `DataflowRunner` | `FnApiRunner` (in-process) |
| BigQuery / GCS | the real services | emulators; see the limits below |

The emulator is an approximation and has to be reset now and then; its limits are listed in
[`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §10. Speed and memory on a laptop say nothing
about L4/T4 throughput: for that, see [`docs/RUN_PLAYBOOK.md`](docs/RUN_PLAYBOOK.md).

Why vllm-metal and not vllm-mlx, with the measurements:
[`docs/designs/2026-12-01-local-llm-server-bakeoff.md`](docs/designs/2026-12-01-local-llm-server-bakeoff.md).

### 11.5 Troubleshooting the installation

| Symptom | Cause | Fix |
|---|---|---|
| `no vllm executable on PATH` | server not installed, or a shell opened before the install | `scripts/local/bootstrap_macos.sh`; open a new shell |
| `docker: unknown shorthand flag: 'f'` | Homebrew ships compose as `docker-compose`, not the `docker compose` plugin | use `scripts/local/stack.sh`, which handles both |
| Server starts, then the Mac swaps heavily | not enough free unified memory for a 14 GiB checkpoint | close memory-heavy apps; `stack.sh stop-vm` returns the VM's memory (8 GiB by default, `docs/LOCAL_STACK.md` §10) |

Everything that can go wrong once it is installed: [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §11.

---

### Quick copy-paste (laptop, no GCP)

```bash
xcode-select --install
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile && eval "$(/opt/homebrew/bin/brew shellenv)"
brew install uv gh direnv node@22
echo 'export PATH="/opt/homebrew/opt/node@22/bin:$PATH"' >> ~/.zshrc
echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc && source ~/.zshrc
uv python install 3.14
cd ~/PycharmProjects/synthetic-llm-dataflow-bigquery
uv sync --group dev
uv run pytest -m "not gpu and not gcp" -q
```

### Quick copy-paste (local stack, after the block above)

```bash
scripts/local/bootstrap_macos.sh --weights --data
scripts/local/stack.sh up
uv run python scripts/local/run_local.py --table customers
uv run pytest -m "local_llm or emulator" -q      # then: docs/LOCAL_STACK.md
```
