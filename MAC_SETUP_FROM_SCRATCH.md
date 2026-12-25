# Mac setup from scratch

Set up a new Apple Silicon Mac: first a green workspace (§1 to §7), then what you need of the rest.

| You want | Follow | Needs |
| :-- | :-- | :-- |
| to change and test the Python code | §1 to §7 | no GPU, no GCP |
| to run the pipeline with a real LLM on this Mac | then §11 | about 20 GB of disk |
| to launch on Dataflow | then §8 | a GCP project |

| Tool | Why this project needs it | Required? |
| :-- | :-- | :-- |
| Xcode Command Line Tools, Homebrew | `git`, compilers, and every other install | yes |
| `uv` | installs Python 3.14 and the workspace (`uv.lock`) | yes |
| `gh` | pull requests, releases, CI status | recommended |
| `direnv` | environment variables per machine, from `.envrc` | recommended |
| Node ≥ 22.12 and npm ≥ 10 | the GUI in `gui/` | optional |
| `gcloud`, `bq` | BigQuery reads and Dataflow launches | GCP only |
| Colima, `docker`, `docker-compose`, `vllm-metal` | the emulators and the local LLM server (§11) | local stack |

## 1. Xcode Command Line Tools

```bash
xcode-select --install          # opens a window; wait until it ends
xcode-select -p                 # -> /Library/Developer/CommandLineTools
```

## 2. Homebrew

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"
```

## 3. CLI tools

```bash
brew install uv gh direnv node@22
brew install --cask google-cloud-sdk      # only for GCP access
echo 'export PATH="/opt/homebrew/opt/node@22/bin:$PATH"' >> ~/.zshrc   # node@22 is keg-only
echo 'eval "$(direnv hook zsh)"' >> ~/.zshrc
source ~/.zshrc

git config --global user.name  "<your name>"
git config --global user.email "<your email>"
gh auth login                             # GitHub.com, HTTPS, browser
```

## 4. Python 3.14

```bash
uv python install 3.14
uv python list --only-installed           # look for cpython-3.14.x
```

Do not use `/usr/bin/python3`. The repository's `.venv` uses the Python that `uv` installs.

## 5. Clone and install the workspace

```bash
mkdir -p ~/PycharmProjects && cd ~/PycharmProjects
gh repo clone <owner>/synthetic-llm-dataflow-bigquery
cd synthetic-llm-dataflow-bigquery
uv sync --group dev                                      # creates .venv/
```

| You need | Command |
| :-- | :-- |
| exactly the committed lock | `git checkout -- uv.lock`, then `uv sync --frozen --group dev` |
| the local stack | `uv sync --all-packages --group dev --extra local` |
| that, and the work on `b1_rag` or `b2_library` | `uv sync --all-packages --group dev --extra local --extra embedding --extra library` |
| the evaluator (its own lock) | `uv sync --project packages/sdfb-evaluation` |
| the GUI | `cd gui && npm ci && cd ..` |
| packages from a private mirror | `export UV_DEFAULT_INDEX=https://<your-mirror>/simple`, in your shell only |

- **Name every extra in one command.** A sync removes what you do not ask for. Extras belong to `sdfb-beam`, so they need `--all-packages`.
- **`--extra gpu` does nothing on a Mac.** vLLM's CUDA build is Linux-only and runs in the Dataflow image.
- If you see `ModuleNotFoundError: sdfb_core`, run `uv sync --all-packages --group dev`.

## 6. Health checks

```bash
uv run python scripts/ci/run_gates.py     # every gate of ci.yml, one verdict on the last line
```

`ALL N GATES PASSED` is the only good answer. `INCOMPLETE` means that a gate could not run here, for example without `terraform` (`brew install hashicorp/tap/terraform`). `--only <gate>` runs one gate. [`CLAUDE.md`](CLAUDE.md) lists the gates one by one.

If a test fails on a fresh clone, look at the setup first.

## 7. Environment variables per machine

```bash
cp .envrc.example .envrc                  # .envrc is gitignored
# set the values for this machine, then:
direnv allow
```

`.envrc.example` explains each variable. On a corporate network, also set `HTTPS_PROXY` and `REQUESTS_CA_BUNDLE` there.

## 8. GCP

Do this only on a machine that launches on Dataflow.

1. Sign in. The Python clients use the Application Default Credentials.

   ```bash
   gcloud auth login
   gcloud auth application-default login
   gcloud config set project <your-dev-project>
   ```

2. Check that BigQuery answers. Expect `[Row((1,), {'x': 0})]` in less than 5 s.

   ```bash
   uv run python -c "from google.cloud import bigquery; c = bigquery.Client(project='$(gcloud config get-value project)'); print(list(c.query('SELECT 1 AS x', timeout=30).result(timeout=30)))"
   ```

3. Before a launch, run the preflight. It only reads, and it writes a report with links. Exit code 0 means ready, and 1 means that something is missing.

   ```bash
   uv run python scripts/deployment_prerequisites.py \
       --project "$(gcloud config get-value project)" \
       --source-table <project.dataset.table> \
       --model-uri gs://<bucket>/synthetic/models/gemma4/e4b-it/v1/ \
       --staging-bucket <staging bucket> --templates-bucket <templates bucket>
   ```

**Next:** [what to create](docs/DEPLOYMENT_PREREQUISITES.md), [the model weights](docs/MODEL_LAYOUT.md), [how to launch](docs/RUN_PLAYBOOK.md), or [a personal project with a cost cap](public_cloud/deploy/gcp/README.md).

## 9. Claude Code

```bash
curl -fsSL https://claude.ai/install.sh | bash     # or: brew install --cask claude-code
claude                                             # the first run asks you to sign in
```

Start it in the repository root, so that it loads `CLAUDE.md`, `.claude/skills/` and `.claude/agents/`.

## 10. PyCharm

1. Settings → Project → Python Interpreter → Add Local Interpreter → **uv** → Existing → `<repo>/.venv/bin/python`. Do not create a new virtualenv, because PyCharm's wizard does not know the workspace.
2. Mark `packages/sdfb-tests/tests` as Test Sources Root, and `packages/sdfb-core/src` and `packages/sdfb-beam/src` as Sources Root.
3. Set a 2-space indent (yapf `--style yapf`).
4. Install the EnvFile plugin if your run configurations need the variables of `.envrc`.

## 11. Local stack: a real LLM and BigQuery on this Mac

This part is for development only and touches nothing that a deployment uses ([ADR 0047](docs/adr/0047-local-macos-inference-and-emulators.md)). [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) shows the parts.

### 11.1 One-time setup

```bash
scripts/local/bootstrap_macos.sh --weights --data     # safe to run again
```

| Step | What | Notes |
| :-- | :-- | :-- |
| Docker runtime | `colima`, `docker`, `docker-compose` | no GUI, no licence prompt |
| LLM server | `vllm-metal`, from the vLLM project's tap | its own Python 3.12, about 2.3 GB and 6 minutes; it does not support 3.14, so it is not a project dependency |
| Python client | the `local` extra | adds `openai`, which production also uses |
| `--weights` | `Qwen/Qwen2.5-7B-Instruct` in `models/qwen-2.5-7b-instruct/v1` | 14.2 GiB |
| `--data` | `thelook_ecommerce` and NYC taxi tables in `data/` | 65 MB, checksums pinned |
| `--open_data` | five open datasets in `data/open/` | 67 MB |

`models/` and `data/` are gitignored. This download is the only contact with the Hugging Face Hub, because the server always starts with `HF_HUB_OFFLINE=1`. The checkpoint is not converted: a Dataflow launch reads the same files from GCS.

The files and their sizes in bytes, to check a download:

```text
config.json                          663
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

```bash
scripts/local/stack.sh up
uv run python scripts/local/run_local.py --table customers
uv run python scripts/local/peek.py runs                    # did it pass?
scripts/local/stack.sh down                                 # discards every table and object
```

Everything else is in [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md). A key in the config file wins over its flag ([ADR 0043](docs/adr/0043-generator-config.md)). To change a key, copy [`config/generator.local.example.yaml`](config/generator.local.example.yaml) to `config/<name>.local.yaml` (gitignored) and pass `--config`.

### 11.3 Tests that use the stack

They run only when `-m` names their marker: `uv run pytest -m "local_llm or emulator" -q` ([`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §9).

### 11.4 What differs from Dataflow

| | Dataflow | Local stack |
| :-- | :-- | :-- |
| Model client | `VLLMModelClient` | a subclass that changes only how the server starts |
| Request, guided JSON, parsing | `response_format=json_schema`, strict parse | the same code |
| Server | vLLM on CUDA | vllm-metal: vLLM's frontend, Metal backend |
| Weights | copied from GCS to local disk | the same files, read in place |
| Runner | `DataflowRunner` | `FnApiRunner`, in one process |
| BigQuery, GCS | the real services | emulators, with [limits](docs/LOCAL_STACK.md#10-colima-docker-and-the-emulators-limits) |

Speed and memory on a laptop say nothing about L4 or T4 throughput. Only a 32 GB Mac has run this stack. Qwen 2.5 7B takes about 16.5 GiB there, so 24 GB is tight. Qwen3 4B may fit better, but nobody has tried it here.

### 11.5 Troubleshooting the installation

| Symptom | Fix |
| :-- | :-- |
| `no vllm executable on PATH` | run `scripts/local/bootstrap_macos.sh`, then open a new shell |
| `docker: unknown shorthand flag: 'f'` | use `scripts/local/stack.sh`: Homebrew installs `docker-compose`, not the `docker compose` plugin |
| the Mac swaps after the server starts | close large apps; `stack.sh stop-vm` returns the VM's memory |

For problems after the installation, see [`docs/LOCAL_STACK.md`](docs/LOCAL_STACK.md) §11.
