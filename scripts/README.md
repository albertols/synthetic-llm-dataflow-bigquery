# scripts/

Every script lives in `scripts/<scope>/`. **New scripts never land at the root.** The docstring of a script, or its `--help`, is its manual.

| Scope | For | Scripts |
| :-- | :-- | :-- |
| `ci/` | the gates of `ci.yml` on this machine, with one verdict | `run_gates.py`; logs in `runs/gates/` |
| `composer/` | the Composer DAGs | `check_dags.py` runs them under Airflow 2.10.5; `sync_compatibility.py --fix` updates the DAG's copy of the compatibility registry (ADR 0055) |
| `config/` | the generator config | `config_digest.py` prints a file's digest (ADR 0044); `capture_master_goldens.py` and `make_abbreviation_golden.py` write test goldens |
| `doc/` | documents and figures (ADR 0057) | `render_diagrams.py`, `check_docs.py`, `sync_design_refs.py`; `render_generator_config.py` (ADR 0043) and `render_eval_catalogue.py`; one `make_<topic>_figures.py` per set of charts; `b1_rag_walkthrough.py`; `probe_sdgx_compat.py` |
| `dsg/` | the Dataflow Solution Guides copy (ADR 0040) | `precheck.py` (sensitive content), `headers.py` (licence headers), `sync.py` (opens the pull request) |
| `e2e/` | after a run on Dataflow: probe, analyse, bundle, redact | `e2e_gcp_probe.py`, `e2e_validation_analysis.py`, `e2e_bundle_export.py`, `e2e_fetch_samples.py`, `source_synthetic_stats_diff.py`, `freetext_crosscheck.py`, `build_full_report.py`; `evaluation_digest.py` and `evaluation_probes.py` for evaluations; `redaction.py`, `redact_doc.py` and `history_mappings.py` for private names |
| `evaluation/` | the standalone evaluator | `make_parity_goldens.py` writes the file that keeps its copied modules equal to the generator's; `--check` only compares |
| `gui/` | the GUI's contract with the Python code (ADR 0042) | `export_knobs.py`, `export_golden_fixtures.py`, `export_compare_golden.py`, `export_scoring_golden.py`, `export_sweep_golden.py` |
| `launch/` | whole-model launches from a checkout (ADR 0045) | `run_model.py`; `--dry_run` prints the plan |
| `local/` | the local stack on a Mac, for development only (ADR 0047) | see the next table |
| `relationships/` | the relationship models, offline | `card.py` prints what a launch would plan (ADR 0032) |
| `release/` | versions, release notes and release reports | `bump_generator_version.py`, `make_release_notes.py`, `make_release_report.py`, run by `.github/workflows/release_tag_report.yaml` |
| `weights/` | the base models for `b5_nemo_safe_synthesizer` (ADR 0054) | `nemo_bases.py`: `list`, `probe`, `fetch`, `verify`; standard library only |

## `local/`

[`docs/LOCAL_STACK.md`](../docs/LOCAL_STACK.md) has the commands. Nothing here ships in the image or in the Dataflow Solution Guides copy, and nothing in `packages/` may import it.

| For | Scripts |
| :-- | :-- |
| installation | `bootstrap_macos.sh` |
| the emulators and the model server | `stack.sh`, `compose.yaml`, `emulator_shims.py`, `serve_llm.py` |
| source tables | `seed_emulators.py`, `public_data.py`, `open_data.py`, `skew_scenarios.py`, `text_scenarios.py`, `relationships/` |
| a launch, and what landed | `run_local.py`, `peek.py`, `on_emulators.py` |
| the loop: launch, evaluate, compare | `loop.py`, `sweeps.py`, `history.py`, `row_checks.py`, `pools.py`, `runlock.py` |
| measurements of the model server | `pool_ladder.py`, `guide_probe.py`, `bakeoff_servers.py` |

## Rules

- Create a new scope when you first need it.
- Four older scripts are still at the root: `extract_ddl.py`, `deployment_prerequisites.py`, `derive_landing_schema.py` and `run_tableset.py`. Move one to a scope when you next change it.
- Documents, prompts, agents and skills name a script by its scoped path.
- Tests load scripts with `importlib`, from `packages/sdfb-tests/tests/unit/scripts/`.
