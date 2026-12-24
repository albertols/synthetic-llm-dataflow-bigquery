# ADR 0043 — Generator config: a typed model, a catalogue, file wins

**Status:** Accepted (2026-10-20). Revised on [2026-10-26](#revision-2026-10-26-the-yaml-holds-the-values) and [2026-12-04](#revision-2026-12-04-a-default-that-moves). The text below states the decision as it stands after both.
**Amended by:** [ADR 0055](0055-serving-compatibility-registry.md): a launch replaces a `serving.gpu` or `serving.vllm_dtype` that its model cannot run with.
**Design:** [`docs/DESIGN.md` §8](../DESIGN.md#8-configuration). **Full text:** [this record at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0043-generator-config.md).
**Code:** [`sdfb_core/config/`](../../packages/sdfb-core/src/sdfb_core/config/). [`composer/sdfb_batches.py`](../../composer/sdfb_batches.py). [`composer/sdfb_env.yaml`](../../composer/sdfb_env.yaml).
**Builds on:** [ADR 0007](0007-dry-documentation-policy.md). [ADR 0032](0032-relationships-as-config.md). [ADR 0042](0042-self-hosted-platform-gui.md).
**Keeps:** [ADR 0041](0041-evaluation-standalone-package.md): the evaluator's settings stay on its own command line.

## Context

A launch was configured in three places: 47 command-line flags, about 100 constants in code, and the defaults of each launch surface. The same default was typed in up to five places, and two of them disagreed. To change a constant, a person had to edit code and rebuild the image. The GUI explained the settings in a second, hand-written copy.

## Decision

Every value is typed once and every explanation is written once.

| Part | Holds | Used by |
|---|---|---|
| [`generator.yaml`](../../config/generator.yaml) | the default value of every key | the launcher, the engines, the DAG |
| `model.py` | types, ranges and validators | the launcher and every engine |
| `catalogue.yaml` | the explanation of every key | the comments of `generator.yaml`, and the GUI `/config` page |

### D1 — What is settable

Every flag and every tunable constant is a key in one of ten sections: `io`, `launch`, `sampling`, `generation`, `free_text`, `rag`, `nemo`, `guardrails`, `relational`, `serving`. A flag keeps its name inside its section: `--similarity` is `generation.similarity`.

Three kinds of entry are documented and cannot be set in a file. Launch identity (`launch.run_id`) is a flag only. Fixed values and derived values are in the `fixed:` and `derived:` blocks of the catalogue, each with its reason.

### D2 — A typed model and a strict catalogue

The model is one frozen [Pydantic](https://docs.pydantic.dev/latest/api/config/) class per section, and an unknown key is an error. A test holds the model and the catalogue to a one-to-one match. CI fails when a rendered comment or the GUI's export is out of date. Engines receive the config inside the pickled `GenerationContext`. No global holds it, because Beam runs user code in [other processes on other machines](https://beam.apache.org/documentation/programming-guide/#requirements-for-writing-user-code-for-beam-transforms).

### D3 — File wins

| Launch | Highest to lowest |
|---|---|
| Command line | flag, `generator.yaml` |
| Command line with `--config_uri` | config file, flag, `generator.yaml` |
| Composer DAG | config file, trigger value, `sdfb_env.yaml`, `generator.yaml` |

- A file holds only the keys it changes. A file that restates every key makes every flag useless.
- The launcher logs `config_resolved`, and one `config_override` WARNING per flag that the file replaced.
- Each key records its provenance: `file`, `flag` or `default`. A key the DAG passed reads `flag`.
- A `null` pins nothing on a key whose default is null. On any other key it is a value.

### D4 — Every flag and param keeps working

The CLI, the Flex Template, the DAG, Terraform and `tiers.yaml` all accept a `config_uri`. A blank one means no file.

### D5 — IO belongs in the file

The `io` section holds the tables, so one file describes one environment. Real files are `config/*.local.yaml`, which git ignores, or live in GCS. [`config/generator.personal.example.yaml`](../../config/generator.personal.example.yaml) shows the form with placeholders.

### D6 — Flag fields mirror argparse exactly

A key accepts what its flag accepts, so every earlier launch still parses. YAML 1.1 reads an unquoted `on`, `off`, `yes` or `no` [as a boolean](https://yaml.org/type/bool.html). Quote such values, as `generator.yaml` does.

### D7 — Errors fail the launch before any Dataflow work

Each one exits with status 2 and one `error:` line. The errors in a file are:

- the launcher cannot read it, or its `config_version` is newer than the launcher knows
- an unknown key (the message names the closest match)
- a wrong type or an out-of-range value
- launch identity, or a fixed key

### D8 — The settings salt: a cache built under one value is never served under another

Four BigQuery stores keep work between runs. A key that shapes a store names it in `shapes_cache` in the catalogue. When such a key leaves the value the stored rows were built under, the store's key gets the suffix `+cfg.<salt>`. The salt is a hash of the changed values. At the original values every store key is unchanged.

| Store | Field that takes the suffix | Shaped by |
|---|---|---|
| `source_table_stats` | `profiler_version` | the profiler keys of `sampling` |
| `freetext_pools` | `model_uri` | the pool ladder, the column routing, retrieval, `generation.row_structure_llm` |
| `rag_chunks` | `embedder_version` | the column routing, two `rag` keys |
| `fk_fanout_stats` | `model_sha` | the column routing |

The first launch under a new value rebuilds that store's rows. The next one is warm again. Nothing prunes the old rows.

## Revision 2026-10-26: the yaml holds the values

- **R1 — `generator.yaml` holds the default values.** The model keeps no value. The file ships in the `sdfb-core` package, and `config/generator.yaml` links to it. Edit its value lines by hand; `render_generator_config.py --fix` rewrites only the comments.
- **R2 — Four layers, file wins** (the table of D3). `composer/sdfb_env.yaml` carries the DAG's 19 deploy markers, so the DAG file has none ([how the import fills them](../DEPLOY_WORKFLOWS.md#workflow-3-import-the-generation-dag)). The DAG reads both files from its own folder at parse time. It passes only the keys that differ from `generator.yaml`.
- **R3 — The defaults digest.** The DAG passes a hash of its `generator.yaml`. When the image holds another one, the launcher logs the WARNING `generator_defaults_mismatch`. Then a default the DAG showed may not be the one that ran. The launch continues. The test is byte identity (Ruling R9), so a changed comment logs it too.
- **R4 — Three machine settings become `serving` keys.** `gpu`, `sdk_containers` and `launcher_machine_type` were DAG params only.
- **R5 — `vllm_dtype` follows the GPU.** Unset, it is float16 on a T4, which has no bfloat16, and bfloat16 on an L4 or an A100. The launcher logs `vllm_dtype_resolved`. A set value wins when the model and the GPU can run it (ADR 0055).
- **R6 — What changes from `master`, on purpose.** Golden files captured from `master` at `edcfdcd` are never regenerated. `config_parity.py::DELIBERATE_CHANGES` lists every key whose default differs, and `MASTERS_VALUES` runs the golden rows under the old values. The seed of a batch is hashed instead of summed ([ADR 0047](0047-local-macos-inference-and-emulators.md) D16), and the parity run puts the sum back.

**Hardware keys of a file (Rulings R16, R16b).** The DAG builds the machine before the launcher runs. So it reads the `config_uri` file once for `serving.client_type`, `gpu`, `sdk_containers` and `launcher_machine_type` (`with_file_hardware`). A value it does not know fails the DAG's `route` task, with no retry.

## Revision 2026-12-04: a default that moves

The rows already stored were built under the old default and carry no suffix. The new default must not read them. `sdfb_core/config/salt.py::BUILT_UNDER` keeps the old value of each moved key, and the salt compares with that value:

| A launch runs with | Store key |
|---|---|
| the old value, set in a file | no suffix: it finds the old rows |
| the new default | a suffix: the first launch is cold |

A test freezes the value of every shaping key, so a default cannot move without an entry. The keys moved so far belong to [ADR 0048](0048-row-coherent-sampling.md) and [ADR 0050](0050-llm-requests-sized-and-observable.md).

## Consequences

- One file per environment works on every launch surface.
- File wins can surprise a person who types a flag that the file also sets. The WARNING names each case.
- Rebuild the Flex Template before you import a new DAG. An old template refuses parameters it does not declare.
- A chained evaluation follows the file through the generation record ([ADR 0044](0044-generation-record.md)). Without a record it reads the DAG params, and the launcher logs `config_sets_evaluation_input`.
- Forbidden: a second copy of a default, and a store-shaping key without `shapes_cache`.

## Alternatives

- **One YAML file for values and prose, with no typed model.** A misspelt key would fail on a worker, not under mypy.
- **A global settings object.** A global set on the launcher is not set on a worker.
- **Flag wins.** The DAG passed every param on every trigger at the time, so a file could never have set one.
- **A file as the only channel.** It would break every existing launch at once.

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
