# ADR 0043 — Generator config: a typed model, a catalogue, file wins

**Status:** Accepted (2026-10-20). Revised on [2026-10-26](#revision-2026-10-26-the-yaml-holds-the-values) and [2026-12-04](#revision-2026-12-04-a-default-that-moves). D1 to D8 state the decision as it stands after both. Built and tested on a laptop. [The acceptance steps](../UPGRADE_ACCEPTANCE.md#2-prove-the-generation-record) for Dataflow are open.
**Amended by:** [ADR 0055](0055-serving-compatibility-registry.md): a launch replaces a `serving.gpu` or `serving.vllm_dtype` that its model cannot run with.
**Design:** [`docs/DESIGN.md` §8](../DESIGN.md#8-configuration). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0043-generator-config.md).
**Code:** [`sdfb_core/config/`](../../packages/sdfb-core/src/sdfb_core/config/). [`composer/sdfb_batches.py`](../../composer/sdfb_batches.py). [`composer/sdfb_env.yaml`](../../composer/sdfb_env.yaml).
**Builds on:** [ADR 0007](0007-dry-documentation-policy.md). [ADR 0032](0032-relationships-as-config.md). [ADR 0042](0042-self-hosted-platform-gui.md).
**Keeps:** [ADR 0041](0041-evaluation-standalone-package.md): the evaluator's settings stay on its own command line.

## Context

A launch was configured in three places, and none of them held the whole picture:

- 47 command-line flags;
- about 100 constants in code, where one change meant a code edit, a test run and an image rebuild;
- the defaults of each launch surface: the Composer DAG, the Flex Template, Terraform and `tiers.yaml`.

The same default was typed in up to five places:

| Default | Where it was typed |
|---|---|
| 10,000 reference rows | the flag, the BigQuery reader, the DAG's launch body, the Flex help text, the GUI's fallback |
| `vllm_max_model_len` 8192 | the flag, the DAG, `tiers.yaml`, the playbook |
| batch size 16, similarity 0.5 | the flag, `PipelineConfig`, the DAG |
| the 100,000 floor of the FK key sample | two modules |
| the cap of 64 FK candidates | the flag and `FkEdgeSpec` |

Two of them already disagreed: `vllm_dtype` was `float16` in the DAG and `auto` on the command line.

The explanations had the same problem. The GUI scraped 83 settings from the source code, and a person wrote their prose a second time by hand. Seventeen flags for tables and identity appeared nowhere on its page.

## Decision

Every value is typed once and every explanation is written once.

| Part | Holds | Used by |
|---|---|---|
| [`generator.yaml`](../../config/generator.yaml) | the default value of every key | the launcher, the engines, the DAG |
| `model.py` | types, ranges and validators | the launcher and every engine |
| `catalogue.yaml` | the explanation of every key | the comments of `generator.yaml`, and the GUI `/config` page |

### D1 — What is settable

Every flag and every tunable constant is a key in one of ten sections: `io`, `launch`, `sampling`, `generation`, `free_text`, `rag`, `nemo`, `guardrails`, `relational`, `serving`. A flag keeps its name inside its section: `--similarity` is `generation.similarity`.

The first version promoted 28 constants, the ones the GUI already showed as tunable. Their module constants are deleted, so nothing can read an old copy. Every other internal constant stays in code.

Three kinds of entry are documented and cannot be set in a file:

- **Launch identity**, such as `launch.run_id`, is a flag only, because it names one launch.
- **Fixed values** are in the `fixed:` block of the catalogue, each with its reason. They are identities, versions, and the gate's budgets and rules, which `config/thresholds.yml` or code owns. `generation.generation_max_retries` is there because no engine reads it. It stays documented as unused until somebody removes it.
- **Derived values** are the two sampling ladders, in the `derived:` block.

### D2 — A typed model and a strict catalogue

The model is one frozen [Pydantic](https://docs.pydantic.dev/latest/api/config/) class per section, and an unknown key is an error. A test holds the model and the catalogue to a one-to-one match. CI fails when a rendered comment or the GUI's export is out of date.

- **mypy checks each read in the engines.** A misspelt key fails on a laptop, not on a worker.
- **The launcher rebuilds the `argparse` namespace** that the rest of the launcher already read. No code after the parser had to change.
- **Engines receive the config inside the pickled `GenerationContext`.** No global holds it, because Beam runs user code in [other processes on other machines](https://beam.apache.org/documentation/programming-guide/#requirements-for-writing-user-code-for-beam-transforms).
- **`null_means` says what a null does.** A null `serving.vllm_max_model_len` means no cap, so the model's native context, which a T4 cannot hold.

### D3 — File wins

| Launch | Highest to lowest |
|---|---|
| Command line | flag, `generator.yaml` |
| Command line with `--config_uri` | config file, flag, `generator.yaml` |
| Composer DAG | config file, trigger value, `sdfb_env.yaml`, `generator.yaml` |

- A file holds only the keys it changes. A file that restates every key makes every flag useless.
- The parser leaves out a flag that nobody typed ([`argparse.SUPPRESS`](https://docs.python.org/3/library/argparse.html#argument-default)). Without this, a typed value and a default look the same, and the order above is not possible.
- The launcher logs `config_resolved`, and one `config_override` WARNING per flag that the file replaced. A flag with the same value as the file is not an override.
- Each key records its provenance: `file`, `flag` or `default`. A key the DAG passed reads `flag`.
- A `null` pins nothing on a key whose default is null. A block copied from `generator.yaml` shows such keys as null, and must leave them to the flags. On any other key a null is a value.
- Required keys may come from the file or from a flag. The launch fails only when neither gives one.

### D4 — Every flag and param keeps working

The CLI, the Flex Template, the DAG, Terraform and `tiers.yaml` all accept a `config_uri`. A blank one means no file, which is the behaviour from before this ADR.

### D5 — IO belongs in the file

The `io` section holds the tables, so one file describes one environment. Real files are `config/*.local.yaml`, which git ignores because they carry real project and table names, or live in GCS. [`config/generator.personal.example.yaml`](../../config/generator.personal.example.yaml) shows the form with placeholders.

### D6 — Flag fields mirror argparse exactly

A key accepts what its flag accepts, and is never stricter, so every earlier launch still parses. Flags hold text, so native YAML values become that text: `true` becomes `"true"`, `4096` becomes `"4096"`, and a list becomes a comma-separated string.

YAML 1.1 reads an unquoted `on`, `off`, `yes` or `no` [as a boolean](https://yaml.org/type/bool.html). A choice that has an `off` therefore reads `false` as `off`. It reads `true` as `on` only when `on` is one of its choices. Quote such values, as `generator.yaml` does.

Golden files captured from `master` at `edcfdcd` prove that a launch without a file did not change. They hold the parsed flags of a matrix of command lines, every promoted constant, and the landed, DLQ and `validation_runs` rows of a DirectRunner run.

### D7 — Errors fail the launch before any Dataflow work

Each one exits with status 2 and one `error:` line, never a traceback. The errors in a file are:

- the launcher cannot read it, or its `config_version` is newer than the launcher knows
- an unknown key (the message names the closest match), or a key written outside its section (the message names the section)
- a wrong type or an out-of-range value, such as a `rag.bge_max_length` above the checkpoint's 512 positions
- `sampling.top_values_max_distinct` above `free_text.free_text_max_categories`. A column with more distinct values is free text, and the statistics would store its literal source values.
- launch identity, a fixed key or a derived key

### D8 — The settings salt: a cache built under one value is never served under another

Four BigQuery stores keep work between runs. Their keys held only digests and model ids, because the values that shape the content were constants. Once a file can change those values, a run could silently reuse rows built under another one.

A key that shapes a store names it in `shapes_cache` in the catalogue. When such a key leaves the value the stored rows were built under, the store's key gets the suffix `+cfg.<salt>`. The salt is a hash of the changed values. At the original values every store key is unchanged.

| Store | Field that takes the suffix | Shaped by |
|---|---|---|
| `source_table_stats` | `profiler_version` | the profiler keys of `sampling` |
| `freetext_pools` | `model_uri` | the pool ladder, the column routing, retrieval, `generation.row_structure_llm` |
| `rag_chunks` | `embedder_version` | the column routing, two `rag` keys |
| `fk_fanout_stats` | `model_sha` | the column routing |

- **The suffix goes on a field that the key already has.** No table needs a new column.
- **The value counts, not its provenance.** A file that restates the original value keeps the salt empty.
- **One key moves only its own stores.** `free_text.pool_values_per_call: 16` changes the key of `freetext_pools` and of no other store.
- **Not every tunable shapes a store.** Worker counts, memory floors and sample margins change how work is done, not what a store holds. A test pins the mapping.

The first launch under a new value rebuilds that store's rows. Pools cost LLM time again, chunks need new embeddings, and BigQuery measures statistics and fan-out again. The next one is warm again. A launch back at the original values finds the original rows. Nothing prunes the old rows, so each salt adds its own.

## Revision 2026-10-26: the yaml holds the values

The first version kept the values in `model.py` and rendered `generator.yaml` as a reference. The DAG cannot import `sdfb-core`, so it still typed its own defaults, and `vllm_dtype` still disagreed. A plain file can sit next to the DAG.

- **R1 — `generator.yaml` holds the default values.** The model keeps no value. The file ships in the `sdfb-core` package, and `config/generator.yaml` links to it. Edit its value lines by hand; `render_generator_config.py --fix` rewrites only the comments.
- **R2 — Four layers, file wins** (the table of D3). `composer/sdfb_env.yaml` carries the DAG's 19 deploy markers, so the DAG file has none ([how the import fills them](../DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag)). The DAG reads both files from its own folder at parse time.
  - It passes only the keys that differ from `generator.yaml`. When a trigger sets a key back to that file's value, the DAG does not pass it, because the launcher's default is that value.
  - It leaves out the keys that the launch mode does not read, such as `reference_table` under `tables=all`.
  - Each overlay value is a quoted string. A substituted `prd`, `l4` or empty text then stays that text. An overlay key that `generator.yaml` does not have stops the import.
- **R3 — The defaults digest.** The DAG passes a hash of its `generator.yaml`. When the image holds another one, the launcher logs the WARNING `generator_defaults_mismatch`. Then a default the DAG showed may not be the one that ran. The launch continues. The test is byte identity (Ruling R9), so a changed comment logs it too. That is acceptable: a rendered comment changes only when the catalogue changed between the two commits. The generation record keeps both digests, so a skewed run stays visible after the log is gone.
- **R4 — Three machine settings become `serving` keys.** They were DAG params only, so no file could set them:

  | Key | Default | The DAG turns it into |
  |---|---|---|
  | `serving.gpu` | `l4` | the machine type and the accelerator |
  | `serving.sdk_containers` | `multi` | nothing, or under `single` the experiment that runs one SDK process per worker |
  | `serving.launcher_machine_type` | `e2-standard-8` | the launcher VM, which must pull the image and prepare the tables in 12 minutes |

- **R5 — `vllm_dtype` follows the GPU.** Unset, it is float16 on a T4, which has no bfloat16, and bfloat16 on an L4 or an A100. The launcher logs `vllm_dtype_resolved`. A set value wins when the model and the GPU can run it (ADR 0055).
  - *Rejected:* `float16` as the L4 default. It reproduces the old DAG, but it serves bfloat16 checkpoints in float16 on a GPU that has bfloat16. It also keeps two defaults for one key. To compare with an old L4 run, set `serving: {vllm_dtype: float16}` in the file.
  - **Gemma never runs in float16.** It writes empty output with no error ([Gemma discussion 33](https://huggingface.co/google/gemma-3-4b-it/discussions/33), [vLLM issue 40290](https://github.com/vllm-project/vllm/issues/40290)). The worker refuses that pair before vLLM starts, and since ADR 0055 the launch moves to bfloat16 first.
- **R6 — What changes from `master`, on purpose.** Golden files captured from `master` at `edcfdcd` are never regenerated. `config_parity.py::DELIBERATE_CHANGES` lists every key whose default differs, and `MASTERS_VALUES` runs the golden rows under the old values.

  | Key | `master`'s command line | Now | Effect |
  |---|---|---|---|
  | `generation.num_rows` | required | 1000 | the DAG already used 1000 |
  | `rag.build_rag_layer`, `free_text.build_pool_layer` | off | on | each does nothing when its table is not set |
  | `serving.vllm_dtype` | `auto` | derived (R5) | an L4 launch of the DAG moves from float16 to bfloat16; a T4 stays at float16 |
  | the three keys of R4 | absent | the defaults above | none: these were the DAG's values |

  - **Ruling R8:** a *typed* `--build_rag_layer=true` or `--build_pool_layer=true` without its table is still an error. Only the default and a file's value do nothing.
  - **Abbreviated flags.** `argparse` accepts a prefix of a flag, and the new flags made some old prefixes ambiguous. Hidden aliases keep each prefix that `master` accepted on its old flag, such as `--t` for `--thresholds_uri`.
  - **The seed of a batch is hashed instead of summed** (2026-12-04, [ADR 0047](0047-local-macos-inference-and-emulators.md) D16). With a sum, seed `s + 1` replayed the launch of seed `s` one batch along. This is not a key, and no golden row can be derived from it. The parity run puts the sum back, and so still proves that nothing else moved. Launches without a seed are as before.
  - **One scenario was captured again** (2026-12-06, [ADR 0049](0049-b2-sdgx-joint-model.md)). `b2_library` now draws numbers and instants through the whole sorted sample. No key brings the old draws back, so its golden rows moved under every value. `config_parity.RECAPTURED` names the scenario and the change. `pipelines_recaptured.json` holds the new rows, and `master_golden` lays them over `master`'s file, which is still not edited. A test holds the scenario to `master`'s row counts, columns, DLQ and `validation_runs` rows, and names the one column that moved.

**Hardware keys of a file (Rulings R16, R16b).** The DAG builds the machine before the launcher runs. So it reads the `config_uri` file once for `serving.client_type`, `gpu`, `sdk_containers` and `launcher_machine_type` (`with_file_hardware`). Without this, a file with `gpu: t4` would start an L4 machine while the launcher derives float16 for a T4. A file with `client_type: fake` would hold GPU workers for a CPU test. A value it does not know fails the DAG's `route` task, with no retry.

## Revision 2026-12-04: a default that moves

D8 first compared each value with its default, so "no suffix" meant "at the defaults". That holds only while no default moves. [ADR 0048](0048-row-coherent-sampling.md) then moved `free_text.closed_vocabulary_unseen_mass`.

The rows already stored were built under the old default and carry no suffix. The new default must not read them. `sdfb_core/config/salt.py::BUILT_UNDER` keeps the old value of each moved key, and the salt compares with that value:

| A launch runs with | Store key |
|---|---|
| the old value, set in a file | no suffix: it finds the old rows |
| the new default | a suffix: the first launch is cold |

The suffix never depended on what the default was. An environment that had already set the new value in a file therefore keeps its warm rows.

A test freezes the value of every shaping key, so a default cannot move without an entry. The keys moved so far belong to [ADR 0048](0048-row-coherent-sampling.md) and [ADR 0050](0050-llm-requests-sized-and-observable.md).

## Consequences

- One file per environment works on every launch surface.
- **A tuning change is a file edit,** not a code edit and an image rebuild. The GUI names the config key of each setting, and shows the 17 that were missing.
- File wins can surprise a person who types a flag that the file also sets. The WARNING names each case.
- Rebuild the Flex Template before you import a new DAG. An old template refuses parameters it does not declare, and the DAG passes its digest on every launch.
- **A chained evaluation follows the file through the generation record** ([ADR 0044](0044-generation-record.md)). In the first version the evaluation read the DAG params. A file that changed a table or the sample size would generate one thing and evaluate another. Without a record this can still happen, and the launcher logs `config_sets_evaluation_input`.
- **The salt needs that record too.** The evaluator cannot import the salt (ADR 0041). It would look for pools under the key without a suffix, and report pool memorization as not evaluated. The record now carries the effective store keys. For this reason the two ADRs shipped in one release.
- Forbidden: a second copy of a default, a file that sets launch identity, and a store-shaping key without `shapes_cache`.

## Alternatives

- **One YAML file for values and prose, with no typed model.** One file to edit, and the GUI could read it directly. But the values have no type until run time. A misspelt key, or text where an engine expects a number, would fail on a worker, not under mypy. Each loader would also declare the types again. The 2026-10-26 revision moved the values to YAML and kept the typed model, so this objection still holds.
- **A global settings object.** It changes the fewest signatures. But a global set on the launcher is not set on a worker unless something ships it. A module that reads it has a dependency that no signature shows, and each test must set and restore process state.
- **Flag wins.** This is the usual order, often built with [`set_defaults()`](https://docs.python.org/3/library/argparse.html#argparse.ArgumentParser.set_defaults). The DAG passed every param on every trigger at the time, so a file could never have set one. The price of file wins is the surprise above.
- **A file as the only channel.** One channel has no precedence question. But it would break every existing launch at once: Composer triggers, Terraform, `tiers.yaml` and the Solution Guides scripts. It stays possible when launching with a file is the habit.

## Acceptance criteria

| | Criterion |
|---|---|
| AC-A1-1 | with no file, the golden files of `master` reproduce, after `DELIBERATE_CHANGES` |
| AC-A1-2 | `generator.yaml` equals its render; the model and the catalogue match one to one |
| AC-A1-3 | a file value beats a typed flag, with one `config_override` WARNING |
| AC-A1-4 | every error of D7 fires with its message |
| AC-A1-5 | the values the stores were built under leave every store key unchanged; another value changes that store's key only |
| AC-A1-6 | the GUI's export keeps every setting id and value |
| AC-A1-7 | an explicit DAG launch with no file resolves like `master`'s and reads nothing from GCS |
| AC-A1-8 | the overlay's substituted values stay the strings they were |
| AC-A1-9 | another defaults digest logs `generator_defaults_mismatch` with both |
| AC-A1-10 | a set `vllm_dtype` wins over the derived one, and the launcher logs why |
| AC-A1-11 | every flag abbreviation that `master` accepted reaches the same flag |
