# scripts/ — scoped script layout

Every script lives under `scripts/<scope>/`. New scripts NEVER land at the
root. Current scopes:

| Scope | Owns |
|---|---|
| `doc/` | figure/report generators for documentation (`make_<topic>_figures.py`; see `.claude/skills/visual-first-documentation/SKILL.md`), `probe_sdgx_compat.py` (a self-contained `uv run --script` probe with its own inline dependencies; prints the evidence table of the B.2 backend assessment) and `sync_design_refs.py` (the generated `Design:` docstring line that maps a module's ADR citations to `docs/DESIGN.md` sections, also in CI) |
| `ci/` | `run_gates.py` runs the `run:` steps of `.github/workflows/ci.yml` on this machine, each with its own exit status, and ends in one verdict (`ALL N GATES PASSED`, `FAILED`, or `INCOMPLETE` when a gate could not run or only a subset ran); logs in `runs/gates/` |
| `composer/` | the Composer DAGs under a real Airflow 2.10.5 (own Python 3.11 venv, recipe in the docstring): `check_dags.py` imports the DAG folder into a `DagBag`, runs `dag.test()` per scenario, each in its own process, with the Google calls patched and writes the Dataflow launch bodies (master's are the goldens `packages/sdfb-tests/tests/fixtures/config_parity/dag_bodies_master.json` and `dag_param_defaults_master.json`) |
| `config/` | generator-config tools (master goldens capture: `capture_master_goldens.py`; `config_digest.py` prints a config file's digest — ADR 0044) |
| `e2e/` | integration-test analysis, GCP probes, sample fetch, crosschecks, redaction; `evaluation_digest.py` (one or many stored evaluations → a deterministic digest whose `oss/` twin is aliased for every table, plus `show`, `scan` and `decode`) and `evaluation_probes.py` (opt-in, DEV-only probes of row coherence the metric catalogue does not measure), both driven by the evaluation report prompt |
| `evaluation/` | tooling for the standalone `packages/sdfb-evaluation/` project: `make_parity_goldens.py` (root env; regenerates `packages/sdfb-evaluation/tests/fixtures/parity/goldens.json`, the two-sided golden file that pins the eval project's `sdfb_core`/`sdfb_beam` mirrors — `--check` verifies without writing) |
| `launch/` | orchestrating launches from a checkout: `run_model.py` plans a whole relationships model into batch jobs exactly as the launcher does and runs them at most `launch.max_parallel_jobs` at a time (ADR 0045); `--dry_run` prints the plan |
| `local/` | the Apple Silicon local stack (ADR 0047; commands in `docs/LOCAL_STACK.md`, setup in `MAC_SETUP_FROM_SCRATCH.md`): `bootstrap_macos.sh` (one-time installs, `--weights` for the model, `--data` for the public tables), `stack.sh` (`up`/`status`/`logs`/`seed`/`reset`/`down` the BigQuery and GCS emulators of `compose.yaml`; `llm` runs the model server in the foreground), `public_data.py` (downloads the pinned `thelook_ecommerce` tables to `data/` and builds a referentially closed subset), `seed_emulators.py` (fixture tables, the public subset, the quality tables), `relationships/` (two relationship models over the public tables), `emulator_shims.py` (points this process's Google and Beam clients at the emulators; loopback only), `run_local.py` (the unchanged pipeline launcher on the local stack, single-table or `--relationships`), `serve_llm.py` (the server a launch would start, kept running), `peek.py` (read-only: tables, rows, runs, DLQ, key checks, bucket objects) `bakeoff_servers.py` (measures a candidate local LLM server against the production request; raw results in `runs/local_bakeoff/`), `text_scenarios.py` (two public scenarios whose text the model writes, described on their landing tables; `seed_emulators.py --text`) and `pool_ladder.py` (one cold free-text pool build per request size, with the model server's metrics and the pool's variety; `runs/local_pool_ladder/`; ADR 0050). Development only: nothing here ships in the image or the DSG copy |
| `release/` | post-merge versioning + release reports (see `.github/workflows/release_tag_report.yaml`) |
| `relationships/` | reading/rendering `config/relationships/` models offline (`card.py` prints exactly what a launch would plan — ADR 0032) |
| `dsg/` | the Dataflow Solution Guides replica: `precheck.py` (sensitive-content gate, also in CI), `headers.py` (Apache-2.0 licence header on every source file, also in CI; the sync rewrites its holder line) and `sync.py` (golden source → DSG PR; ADR 0040, skill `.claude/skills/dsg-sync/`) |

Future scopes (`ddl/`, `gcp/`, `automation/`, …) are created on
first need. Root-level scripts (`extract_ddl.py`, `deployment_prerequisites.py`,
`derive_landing_schema.py`, `run_tableset.py`) are grandfathered and move to a scope when next touched.

Docs, prompts, agents and skills reference scripts by their scoped path.
Tests load scripts via importlib from `packages/sdfb-tests/tests/unit/scripts/`.
