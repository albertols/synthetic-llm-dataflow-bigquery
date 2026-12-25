#  Copyright 2026 The synthetic-llm-dataflow-bigquery Authors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
"""The generation DAG's launch bodies, for both branches (ADR 0043, 0045).

The Composer DAGs cannot import sdfb-core (the Composer environment has
neither it nor pydantic), so this module does, with the standard library and
PyYAML only, what the DAG needs:

    load_layers        the DAG folder's generator.yaml (the defaults) and
                       sdfb_env.yaml (the env overlay workflow 3 fills), and
                       the yaml's digest (sdfb_core.config.defaults' rule)
    param_defaults     each DAG param's default: generator.yaml overlaid
                       with the overlay's `config:` section
    launch_overrides   the template parameters of a launch: only the keys
                       whose value differs from generator.yaml, plus the
                       launch identity and the yaml's digest
    explicit_body      the explicit branch's Flex launch body (master's
                       `start_sdfb`)
    evaluation_body    the chained evaluation's launch body
    parse_config       a config_uri file, parsed once (a PlanError when it
                       is no YAML mapping)
    resolve_tables_mode  which branch runs: a config file's launch.tables
                       wins over the param
    with_file_hardware the file's serving.client_type / gpu /
                       sdk_containers / launcher_machine_type over the
                       params, for the hardware the DAG itself builds
    with_compatible_gpu  the GPU the launch's model can be served on: the
                       cheapest one the compatibility registry's mirror
                       lists for it, when that is not the one asked for
    check_nemo_base    a b5_nemo_safe_synthesizer launch's base model names
                       a family NeMo Safe Synthesizer has (sdfb-core's
                       BASE_FAMILIES, mirrored), before any launch
    plan_batches       the batches of sdfb_core.launch.batches
                       (first-fit-decreasing over whole components)
    planning_inputs    the model file and K the batch launchers will plan
                       with: a config file's keys win over the DAG params,
                       as they do in the launcher (ADR 0043)
    whole_model_params the `all` branch's params: an empty source or
                       landing dataset from the overlay's default tables
    launch_plan        the `all` branch's batch launch bodies
    parallel_cap       how many batch jobs run at once: the trigger's
                       max_parallel_jobs param, else the Variable
                       SDFB_MAX_PARALLEL_JOBS when set, else the yaml's
                       launch.max_parallel_jobs overlaid
    may_launch         whether a bundle may launch its job: the generation
                       wait of every sibling `cap` or more indexes below it
                       has ended
    launch_blocker     the sibling a bundle still waits for, if any
                       (ti_states reads the siblings' states; gate_wait_line
                       is the waiting bundle's log line)
    is_capacity_failure  whether a FAILED batch job may be relaunched: a
                       capacity cause in its messages (capacity_reason) and
                       no work item run (ran_work); capacity_backoff_seconds
                       and relaunch_body make the relaunch
    never_started      the instances the scheduler failed before they ran
    bundle_failures    the bundles whose generation failed, and where
    batch_failure_message  the failed bundles, for fail_if_a_batch_failed
    verdicts_query     the launch's validation_runs rows, by its base run id
    table_verdicts     each planned table's newest row: its status and reason
    failed_tables      the tables that fail the run
    verdict_banner     one line per table that did not pass

Precedence: generator.yaml < sdfb_env.yaml < the trigger's values < a
config_uri file. A key the launch does not pass takes the image's
generator.yaml value, so the launch also passes the digest of the DAG's copy
and the launcher warns (`generator_defaults_mismatch`) when the two differ.
Parity tests pin `cli_text` to sdfb-core's text of every yaml value, the
digest to `defaults_digest`, an explicit launch to master's recorded launch
(packages/sdfb-tests/tests/unit/composer/test_launch_helpers.py), and
`plan_batches` to sdfb-core's on every committed model and on generated
forests of up to 120 tables, and `NEMO_BASE_FAMILIES` to sdfb-core's
`BASE_FAMILIES` (test_sdfb_batches.py); the compatibility mirror to the
registry it is generated from, and `with_compatible_gpu` to sdfb-core's
resolver on every model and GPU (test_compatibility_mirror.py).

The launcher stays authoritative: every batch job plans again from the same
model and K and stops when its count differs from `batch_count`. The planner
reads each table's `enabled` flag and its FK refs, nothing else. It refuses
the refs sdfb-core refuses at load (an edge to the table itself, a bare ref
the model does not declare), so a typo stops `route` rather than every
batch's Flex launch; the launcher validates the rest of the model when a
batch job starts.

The DAGs folder imports this file beside the DAG. It never names the
scheduler: a file in that folder that names it and says "dag" is parsed as
a DAG file.

Design: docs/DESIGN.md §4 Relational generation; §8 Configuration
(ADR 0043, 0045).
"""
# No `from __future__ import annotations`: string annotations make
# @dataclass look this module up in sys.modules, where a loader from the
# file (the tests, an exporter) has not put it.
import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import yaml

__all__ = [
    "A100_ACCELERATOR", "BUNDLE_GROUP", "BUNDLE_LAUNCH", "BUNDLE_WAIT",
    "CAPACITY_FIRST_BACKOFF_SECONDS", "COMPATIBILITY",
    "DEFAULT_MAX_TABLES_PER_JOB", "FILE_HARDWARE_KEYS", "GENERATION_TASKS",
    "GPU_PROFILES", "L4_ACCELERATOR", "MISSING_REASON_COLUMN",
    "NEMO_BASE_FAMILIES", "NEMO_ENGINE", "T4_ACCELERATOR", "TERMINAL_TI_STATES",
    "VERDICT_FAILED_BLOCKER", "VERDICT_FAILED_PREFLIGHT", "VERDICT_NO_ROW",
    "VERDICT_PASSED", "ConfigInput", "Layers", "PlanError", "TablesMode",
    "batch_failure_message", "batch_job_name", "batch_parameters",
    "bundle_failures", "capacity_backoff_seconds", "capacity_reason",
    "check_nemo_base", "cli_text", "common_parameters", "dag_constants",
    "decode_object", "evaluation_body", "explicit_body", "failed_tables",
    "gate_wait_line", "is_capacity_failure", "is_missing_reason_column",
    "launch_blocker", "launch_environment", "launch_overrides", "launch_plan",
    "load_layers", "may_launch", "model_slug", "never_started", "parallel_cap",
    "param_defaults", "parse_config", "plan_banner", "plan_batches",
    "planning_inputs", "ran_work", "relaunch_body", "resolve_tables_mode",
    "table_verdicts", "ti_states", "verdict_banner", "verdicts_query",
    "whole_model_params", "with_compatible_gpu", "with_file_hardware"
]

DEFAULT_MAX_TABLES_PER_JOB = 10
_JOB_NAME_MAX = 63
_MODEL_SUFFIXES = (".yaml", ".yml")
# Pydantic's lax bool vocabulary: the one the generator's model parser
# applies to `enabled:`.
_BOOL_TRUE = frozenset({"true", "yes", "on", "y", "t", "1"})
_BOOL_FALSE = frozenset({"false", "no", "off", "n", "f", "0"})
# The compatibility registry, as far as the DAG needs it (ADR 0055): each
# GPU profile's machine and accelerator, and for each model family and each
# staged checkpoint the profiles it runs on, cheapest first, and why not the
# others. The registry is sdfb-core's
# (packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml), which the
# DAG folder cannot import: scripts/composer/sync_compatibility.py --fix
# writes this block from it, and a test fails when it is stale.
# >>> compatibility mirror (generated; do not edit)
_COMPATIBILITY_JSON = """
{
 "gpus": {
  "l4": {
   "machine_type": "g2-standard-8",
   "accelerator": "nvidia-l4",
   "driver": ""
  },
  "t4": {
   "machine_type": "n1-standard-8",
   "accelerator": "nvidia-tesla-t4",
   "driver": "5xx"
  },
  "a100": {
   "machine_type": "a2-highgpu-1g",
   "accelerator": "nvidia-tesla-a100",
   "driver": ""
  }
 },
 "families": [
  {
   "name": "gemma",
   "match": "gemma",
   "nemo": false,
   "gpus": [
    "l4",
    "a100"
   ],
   "why": {
    "t4": "dtype"
   }
  },
  {
   "name": "tinyllama",
   "match": "tinyllama",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "qwen",
   "match": "qwen",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "llama32",
   "match": "llama32",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "smollm2",
   "match": "smollm2",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "smollm3",
   "match": "smollm3",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "mistral",
   "match": "mistral",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "nemotron",
   "match": "nemotron",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  {
   "name": "granite",
   "match": "granite",
   "nemo": true,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  }
 ],
 "models": {
  "gemma4e4bit": {
   "name": "gemma4_e4b",
   "context": 131072,
   "gpus": [
    "l4",
    "a100"
   ],
   "why": {
    "t4": "dtype"
   }
  },
  "qwen34binstruct2507": {
   "name": "qwen3_4b_instruct_2507",
   "context": 262144,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "qwen257binstruct": {
   "name": "qwen2_5_7b_instruct",
   "context": 32768,
   "gpus": [
    "l4",
    "a100"
   ],
   "why": {
    "t4": "memory"
   }
  },
  "qwen2515binstruct": {
   "name": "qwen2_5_1_5b_instruct",
   "context": 32768,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "smollm33b": {
   "name": "smollm3_3b",
   "context": 65536,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "smollm217binstruct": {
   "name": "smollm2_1_7b_instruct",
   "context": 8192,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "tinyllama11bchat": {
   "name": "tinyllama_1_1b_chat",
   "context": 2048,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "granite332binstruct": {
   "name": "granite_3_3_2b_instruct",
   "context": 131072,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "llama323binstruct": {
   "name": "llama32_3b_instruct",
   "context": 131072,
   "gpus": [
    "t4",
    "l4",
    "a100"
   ],
   "why": {}
  },
  "mistral7binstructv03": {
   "name": "mistral_7b_instruct_v0_3",
   "context": 32768,
   "gpus": [
    "l4",
    "a100"
   ],
   "why": {
    "t4": "memory"
   }
  }
 }
}
"""
# <<< compatibility mirror
COMPATIBILITY: dict[str, Any] = json.loads(_COMPATIBILITY_JSON)


def _accelerator(gpu: Mapping[str, str]) -> str:
  """A profile's `worker_accelerator` experiment (the DAG's
  `additionalExperiments`): one card, its driver installed by Dataflow."""
  kind, driver = gpu["accelerator"], gpu["driver"]
  suffix = f":{driver}" if driver else ""
  return (f"worker_accelerator=type:{kind};count:1;"
          f"install-nvidia-driver{suffix}")


# A GPU profile's worker machine and accelerator experiment. An A100 (40 GB)
# attaches to an A2 machine only; it is the GPU NeMo Safe Synthesizer's own
# fine-tuning recipe is written for (ADR 0054).
GPU_PROFILES: dict[str, tuple[str, str]] = {
    name: (gpu["machine_type"], _accelerator(gpu))
    for name, gpu in COMPATIBILITY["gpus"].items()
}
L4_ACCELERATOR = GPU_PROFILES["l4"][1]
T4_ACCELERATOR = GPU_PROFILES["t4"][1]
A100_ACCELERATOR = GPU_PROFILES["a100"][1]
# b5_nemo_safe_synthesizer fine-tunes serving.model_uri, and NeMo Safe
# Synthesizer picks the model's family from the first of these names found in
# the whole URI (sdfb-core's engine name and BASE_FAMILIES, in their order;
# a parity test pins both). ADR 0054.
NEMO_ENGINE = "b5_nemo_safe_synthesizer"
NEMO_BASE_FAMILIES = tuple(
    family["match"] for family in COMPATIBILITY["families"] if family["nemo"])
# Why a model does not run on a GPU profile (the mirror's `why` codes).
_GPU_PROBLEMS = {
    "dtype": "it runs in bfloat16 only, which a {gpu} does not accelerate",
    "memory": "its weights and a minimal context do not fit a {gpu}",
}
# The DAG folder's files (deploy workflow 3 copies generator.yaml beside the
# DAG and fills the overlay's markers).
GENERATOR_YAML = "generator.yaml"
ENV_OVERLAY = "sdfb_env.yaml"
_CONFIG_VERSION = 1
_OVERLAY_SECTIONS = ("dag", "infra", "config")
_DIGEST_HEX = 12
# The DAG params that set the generator.yaml key of the same name; the
# launcher takes each as the flag of that name.
GENERATOR_PARAMS = ("num_rows", "engine", "batch_size", "similarity",
                    "identity_cols", "pk_cols", "vllm_dtype",
                    "vllm_max_model_len", "client_type", "gpu", "seed",
                    "write_disposition", "create_if_not_exists",
                    "build_rag_layer", "rag_row_docs_limit", "build_pool_layer",
                    "sdk_containers", "initial_workers", "autoscaling",
                    "launcher_machine_type", "uniqueness_mode",
                    "freetext_expansion", "prompt_constraints", "prompt_debug",
                    "source_stats", "fk_parent_landing", "multi_table_mode",
                    "generate_fk_relationships", "pool_seed_strategy",
                    "relationships_uri", "source_dataset", "landing_dataset",
                    "tables", "max_tables_per_job", "prep_workers",
                    "b2_backend")
# The DAG param named otherwise than its generator.yaml key.
_TABLE_PARAM = "table_fqn"
_PARAM_KEYS = {_TABLE_PARAM: "reference_table"}
# The DAG's own params (no generator.yaml key) and their defaults, but
# evaluation_output_dataset, which is the validation-runs table's dataset.
_DAG_PARAM_DEFAULTS: dict[str, Any] = {
    "config_uri": "",
    "run_evaluation": True,
    "evaluation_mode": "",
    "evaluation_machine_type": "e2-standard-8",
    "evaluation_launcher_machine_type": "e2-standard-8",
    "evaluation_max_workers": 8,
    # ADR 0045 D10: how often a bundle whose job failed for capacity is
    # relaunched.
    "capacity_retries": 3,
}
_EVALUATION_OUTPUT_DATASET = "synthetic_data_quality"
# Keys a launch mode does not read (the launcher's launch_option_unused):
# never passed in that mode. Under all the model names every table and each
# schema is extracted live; an explicit launch names its tables, and its
# source_dataset param only tells the evaluation where the sources are.
_UNREAD_UNDER_ALL = frozenset({"reference_table", "landing_table", "ddl_uri"})
_UNREAD_UNDER_EXPLICIT = frozenset({"source_dataset", "landing_dataset"})
_TABLES_ALL = "all"
_TABLES_MODES = ("explicit", _TABLES_ALL)
# A launch's branch: what resolve_tables_mode returns.
TablesMode = Literal["explicit", "all"]
_QUALIFIED_TABLE_PARTS = 3  # project, dataset, table
# Names the DAG gives its jobs and itself (master's generation DAG).
_APP_DOMAIN, _APP_NAME = "synthetic", "sdfb"
_EVALUATION_NAME_MAX = 38
# The chained evaluation's constants (master's generation DAG): the workers'
# boot disk for the generation's multi-GB image, and the trigger the failure
# callback finds the evaluation's RUNNING row by.
EVALUATION_WORKER_DISK_GB = "200"
EVALUATION_TRIGGER = "chained"


class PlanError(ValueError):
  """The DAG cannot plan this launch; the message says what to change."""


@dataclass(frozen=True)
class Layers:
  """The DAG folder's defaults: `defaults` is generator.yaml as
  `{section: {key: value}}` (config_version checked and left out),
  `overlay` the env overlay (`dag`, `infra`, `config`), `digest` the
  generator.yaml digest (the first 12 hex of the sha256 of its bytes)."""
  defaults: dict[str, dict[str, Any]]
  overlay: dict[str, dict[str, Any]]
  digest: str


def _mapping(value: Any, where: str) -> dict[str, Any]:
  if value is None:
    return {}
  if not isinstance(value, Mapping):
    raise ValueError(f"{where} must be a mapping, got {type(value).__name__}")
  return {str(k): v for k, v in value.items()}


def load_layers(folder: str) -> Layers:
  """generator.yaml and sdfb_env.yaml of the DAG folder `folder`.

  The overlay's `config:` may only name keys generator.yaml has: a typo
  would otherwise never reach a launch."""
  with open(os.path.join(folder, GENERATOR_YAML), "rb") as handle:
    raw = handle.read()
  data = _mapping(yaml.safe_load(raw), GENERATOR_YAML)
  version = data.pop("config_version", None)
  if version != _CONFIG_VERSION or isinstance(version, bool):
    raise ValueError(f"{GENERATOR_YAML}: config_version must be "
                     f"{_CONFIG_VERSION}, got {version!r}")
  defaults = {
      section: _mapping(values, f"{GENERATOR_YAML}: section '{section}'")
      for section, values in data.items()
  }
  with open(os.path.join(folder, ENV_OVERLAY), encoding="utf-8") as handle:
    loaded = _mapping(yaml.safe_load(handle), ENV_OVERLAY)
  unknown = sorted(set(loaded) - set(_OVERLAY_SECTIONS))
  if unknown:
    raise ValueError(f"{ENV_OVERLAY}: unknown sections {unknown}; expected "
                     f"{list(_OVERLAY_SECTIONS)}")
  overlay = {
      name: _mapping(loaded.get(name), f"{ENV_OVERLAY}: {name}")
      for name in _OVERLAY_SECTIONS
  }
  config: dict[str, Any] = {}
  for section, values in overlay["config"].items():
    keys = _mapping(values, f"{ENV_OVERLAY}: config.{section}")
    missing = sorted(
        f"{section}.{k}" for k in keys if k not in defaults.get(section, {}))
    if missing:
      names = ", ".join(missing)
      raise ValueError(f"{ENV_OVERLAY}: {names} is no "
                       f"{GENERATOR_YAML} key")
    config[section] = keys
  relational = config.get("relational", {})
  if ("relationships_uri" in relational and
      cli_text(relational["relationships_uri"]) == ""):
    raise ValueError(
        f"{ENV_OVERLAY}: config.relational.relationships_uri is empty — the "
        f"launcher reads '' as relationships OFF for every launch; fill the "
        f"SDFB_RELATIONSHIPS_URI marker, or remove the key to keep "
        f"{GENERATOR_YAML}'s default")
  overlay["config"] = config
  return Layers(
      defaults=defaults,
      overlay=overlay,
      digest=hashlib.sha256(raw).hexdigest()[:_DIGEST_HEX])


def cli_text(value: object) -> str:
  """A yaml value as the launcher's flag text, as sdfb-core's config model
  reads it: null is unset (empty), a boolean true/false, a list
  comma-separated, anything else its str()."""
  if value is None:
    return ""
  if isinstance(value, bool):
    return "true" if value else "false"
  if isinstance(value, (list, tuple)):
    return ",".join(str(v) for v in value)
  return str(value)


def _overlaid(layers: Layers) -> dict[str, Any]:
  """key -> value: generator.yaml with the overlay's `config:` over it."""
  out: dict[str, Any] = {}
  for section, values in layers.defaults.items():
    out.update(values)
    out.update(layers.overlay["config"].get(section, {}))
  return out


def _yaml_defaults(layers: Layers) -> dict[str, Any]:
  return {
      k: v for values in layers.defaults.values() for k, v in values.items()
  }


def _dataset(fqn: str, default: str = "") -> str:
  """The dataset of `project.dataset.table`, else `default`."""
  parts = fqn.split(".")
  return parts[1] if len(parts) == _QUALIFIED_TABLE_PARTS else default


def param_defaults(
    layers: Layers,
    variables: Mapping[str, str] | None = None) -> dict[str, object]:
  """Every DAG param's default. A generator param is generator.yaml
  overlaid with the overlay's `config:`, as text (null is empty); the DAG's
  own params keep theirs. `max_parallel_jobs` is `parallel_cap`'s, as
  text: with `variables` the Variable SDFB_MAX_PARALLEL_JOBS wins over the
  overlaid yaml (ADR 0045 D5)."""
  values = _overlaid(layers)
  out: dict[str, object] = {
      _TABLE_PARAM: cli_text(values[_PARAM_KEYS[_TABLE_PARAM]])
  }
  for name in GENERATOR_PARAMS:
    out[name] = cli_text(values[name])
  out.update(_DAG_PARAM_DEFAULTS)
  out["max_parallel_jobs"] = str(parallel_cap(layers, variables or {}))
  out["evaluation_output_dataset"] = _dataset(
      cli_text(values["validation_runs_table"]), _EVALUATION_OUTPUT_DATASET)
  return out


def launch_overrides(params: Mapping[str, object],
                     layers: Layers) -> dict[str, str]:
  """A launch's template parameters: each key whose text differs from
  generator.yaml's (`cli_text`), whether the overlay or the trigger set it,
  plus `run_id`, `config_uri` when set and the yaml's digest.

  The keys generator.yaml leaves unset (reference_table, landing_table,
  dlq_table, model_uri) differ whenever they are set, so a launch passes
  them; a key the trigger sets back to generator.yaml's value is not passed,
  even where the overlay set another, since the launcher's default is that
  value. The keys the launch's mode does not read are left out
  (`_UNREAD_UNDER_ALL`, `_UNREAD_UNDER_EXPLICIT`)."""
  values = _overlaid(layers)
  for name, value in params.items():
    key = _PARAM_KEYS.get(name, name)
    if name in GENERATOR_PARAMS or name in _PARAM_KEYS:
      values[key] = value
  unread = (
      _UNREAD_UNDER_ALL
      if cli_text(values["tables"]) == _TABLES_ALL else _UNREAD_UNDER_EXPLICIT)
  yaml_values = _yaml_defaults(layers)
  out: dict[str, str] = {}
  for key, value in values.items():
    if key in unread:
      continue
    if cli_text(value) != cli_text(yaml_values[key]):
      out[key] = cli_text(value)
  run_id = cli_text(params.get("run_id")).strip()
  if run_id:
    out["run_id"] = run_id
  config_uri = cli_text(params.get("config_uri")).strip()
  if config_uri:
    out["config_uri"] = config_uri
  out["generator_defaults_digest"] = layers.digest
  return out


# A config file is its text (the DAG reads it once) or that text parsed by
# `parse_config`.
ConfigInput = str | Mapping[str, Any] | None


def parse_config(config: ConfigInput) -> dict[str, Any]:
  """A config_uri file as `{section: value}`: empty or absent is `{}`. Text
  that is no valid YAML, or whose top level is no mapping, is a PlanError
  (the launcher refuses the same file). A mapping passes through, so the
  DAG parses the file once and hands every helper the result."""
  if isinstance(config, Mapping):
    return dict(config)
  try:
    data = yaml.safe_load(config) if config else None
  except yaml.YAMLError as e:
    raise PlanError(f"config_uri: not valid YAML — {e}") from e
  data = {} if data is None else data
  if not isinstance(data, Mapping):
    raise PlanError("config_uri: the top level must be a mapping of sections")
  return {str(k): v for k, v in data.items()}


# The serving keys a config file sets that change the hardware the DAG
# itself asks for (`launch_environment`): each with the values a launch
# accepts, None for any non-empty text.
FILE_HARDWARE_KEYS: dict[str, tuple[str, ...] | None] = {
    "client_type": ("vllm", "fake"),
    "gpu": tuple(GPU_PROFILES),
    "sdk_containers": ("multi", "single"),
    "launcher_machine_type": None,
}


def with_file_hardware(params: Mapping[str, Any],
                       config: ConfigInput) -> dict[str, Any]:
  """`params` with a config file's serving.client_type, serving.gpu,
  serving.sdk_containers and serving.launcher_machine_type over them
  (Rulings R16, R16b; the values the DAG's Params allow).

  The launcher applies the file's keys over the flags (ADR 0043), but the
  machine, accelerator, SDK-container experiments and launcher VM are the
  Flex launch's own, which the DAG builds from these params: without this a
  file's `gpu: t4` would launch an L4 machine while the launcher derives
  float16 for a T4, and a file's `client_type: fake` would hold GPU
  workers for a CPU smoke. A key the file does not set leaves the param as it is;
  a value no launch accepts is a PlanError."""
  data = parse_config(config)
  serving = data.get("serving")
  out = dict(params)
  if serving is None:
    return out
  if not isinstance(serving, Mapping):
    raise PlanError(f"config_uri: section 'serving' must be a mapping, got "
                    f"{serving!r}")
  for key, allowed in FILE_HARDWARE_KEYS.items():
    if key not in serving:
      continue
    value = serving[key]
    if not isinstance(value, str) or not value.strip() or (
        allowed is not None and value not in allowed):
      expected = (f"one of {list(allowed)}"
                  if allowed is not None else "a non-empty machine type")
      raise PlanError(f"config_uri's serving.{key} must be {expected}, got "
                      f"{value!r}")
    out[key] = value
  return out


def _served_model(config: ConfigInput, layers: Layers) -> str:
  """The launch's serving.model_uri as the launcher reads it: the config
  file's, else the overlay's."""
  model_uri = _file_value(config, "serving", "model_uri")
  if model_uri is None:
    model_uri = _overlaid(layers).get("model_uri")
  return cli_text(model_uri)


def _verdicts(model_uri: str) -> tuple[str, Mapping[str, Any]] | None:
  """What the compatibility mirror holds for ``model_uri``, with a name to
  call it by: its own entry (found by its path, with case, dashes, dots and
  slashes ignored; the longest when several are), else its family's (the
  first whose name is in the path). The bucket of a gs:// URI is left out.
  None for a model the mirror knows nothing of."""
  path = (model_uri[len("gs://"):].partition("/")[2]
          if model_uri.startswith("gs://") else model_uri).lower()
  key = re.sub(r"[^a-z0-9]", "", path)
  found = [k for k in COMPATIBILITY["models"] if k in key]
  if found:
    entry = COMPATIBILITY["models"][max(found, key=len)]
    return entry["name"], entry
  family = next((f for f in COMPATIBILITY["families"] if f["match"] in path),
                None)
  if family is None:
    return None
  name = family["name"]
  return f"a {name}-family model", family


def with_compatible_gpu(params: Mapping[str, Any], config: ConfigInput,
                        layers: Layers) -> tuple[dict[str, Any], list[str]]:
  """`params` with a GPU the launch's model can be served on, and a line
  for the log when that is not the one asked for (ADR 0055).

  The model is what the launch is about; the machine gives way: a model the
  compatibility registry knows not to run on the GPU asked for (Gemma on a
  T4, a 7B model on 16 GB) is launched on the cheapest profile it does run
  on. The launcher reaches the same decision from the same registry and
  derives the dtype from it; the DAG decides too because the worker machine
  and its accelerator are the Flex launch's own, which it builds. A GPU the
  launch asked for and that works is kept, whatever the default is. A model
  the registry does not know, and a fake client, are left alone. `params`
  carry the file's hardware already (`with_file_hardware`)."""
  out = dict(params)
  if params.get("client_type") != "vllm":
    return out, []
  model_uri = _served_model(config, layers)
  known = _verdicts(model_uri)
  asked = cli_text(params.get("gpu"))
  if known is None or asked in known[1]["gpus"]:
    return out, []
  label, verdicts = known
  why = _GPU_PROBLEMS[verdicts["why"][asked]].format(gpu=asked)
  if not verdicts["gpus"]:
    raise PlanError(f"{label} ({model_uri!r}) runs on no GPU profile of "
                    f"{list(GPU_PROFILES)}: {why}")
  runs_on = list(verdicts["gpus"])
  out["gpu"] = runs_on[0]
  return out, [
      f"gpu {asked} -> {runs_on[0]} | {label} ({model_uri}): {why}; "
      f"it runs on {runs_on}"
  ]


def _file_value(config: ConfigInput, section: str, key: str) -> Any:
  """A config file's section.key, None when the file does not set it."""
  values = parse_config(config).get(section)
  if values is None:
    return None
  if not isinstance(values, Mapping):
    raise PlanError(f"config_uri: section {section!r} must be a mapping, got "
                    f"{values!r}")
  return values.get(key)


def check_nemo_base(params: Mapping[str, Any], config: ConfigInput,
                    layers: Layers) -> None:
  """Refuse a b5_nemo_safe_synthesizer launch whose base model names no
  family NeMo Safe Synthesizer has, before any launch (ADR 0054).

  The launcher refuses it too (sdfb_beam.nemo.launch.check_launch), but only
  once the Flex launcher has pulled its image. The engine and the model are
  read as the launcher reads them: the config file's generation.engine and
  serving.model_uri win over the param and the overlay. A fake client
  fine-tunes nothing, so its launch is not checked. `params` carry the
  file's hardware already (`with_file_hardware`)."""
  engine = _file_value(config, "generation", "engine")
  if engine is None:
    engine = params.get("engine", "")
  if cli_text(engine) != NEMO_ENGINE or params.get("client_type") == "fake":
    return
  uri = _served_model(config, layers)
  if any(name in uri.lower() for name in NEMO_BASE_FAMILIES):
    return
  families = ", ".join(NEMO_BASE_FAMILIES)
  raise PlanError(
      f"engine={NEMO_ENGINE} fine-tunes serving.model_uri, and NeMo Safe "
      f"Synthesizer picks the model's family from a name in its path: "
      f"{uri!r} holds none of {families}. Set serving.model_uri in the "
      "launch's config_uri file to a base model staged under a path that "
      "names it (docs/MODEL_LAYOUT.md).")


def resolve_tables_mode(params: Mapping[str, object],
                        config_text: ConfigInput) -> TablesMode:
  """The branch a launch takes: the config file's launch.tables when it sets
  one (a file's keys win, ADR 0043), else the `tables` param.

  The file is read as the launcher reads it (sdfb_core.config.resolve): an
  empty file or a `launch:` left empty sets nothing; a `launch:` that is no
  mapping, and a launch.tables that is neither explicit nor all (null
  included: its generator.yaml default is not null, so the launcher refuses
  it rather than reading it as unset), are refused. Every refusal is a
  PlanError: the same file fails the same way on every retry. The file may
  come parsed (`parse_config`)."""
  data = parse_config(config_text)
  launch = data.get("launch")
  if launch is None:
    launch = {}
  if not isinstance(launch, Mapping):
    raise PlanError(f"config_uri: section 'launch' must be a mapping, got "
                    f"{launch!r}")
  if "tables" in launch:
    mode, where = launch["tables"], "config_uri's launch.tables"
  else:
    mode, where = params.get("tables", "explicit"), "the tables param"
  if mode == "explicit":
    return "explicit"
  if mode == _TABLES_ALL:
    return "all"
  raise PlanError(f"{where} must be one of {list(_TABLES_MODES)}, got "
                  f"{mode!r}")


def _version_slug(version: str) -> str:
  """A version as Dataflow job names allow it (lower case, digits, -)."""
  return re.sub(r"[^a-z0-9]+", "-", version.lower()).strip("-")


def dag_constants(layers: Layers, variables: Mapping[str,
                                                     str]) -> dict[str, Any]:
  """What the launch bodies take from the overlay and the Composer
  Variables (PROJECT_ID, REGION, DATAFLOW_SUBNET, SA_DATAFLOW and the
  optional DATAFLOW_NETWORK_TAGS): `launch_environment`'s and `launch_plan`'s
  `constants`, the DAG's id and its jobs' names."""
  dag, infra, values = layers.overlay["dag"], layers.overlay["infra"], (
      _overlaid(layers))
  templates = cli_text(infra["templates_bucket"])
  version = cli_text(dag["project_version"])
  dag_version = cli_text(dag["dag_version"])
  dag_id = f"{_APP_DOMAIN}_{_APP_NAME}_{dag_version}"
  base = f"{_APP_DOMAIN}-{_APP_NAME}-v{_version_slug(version)}"
  slug = model_slug(cli_text(values["model_uri"]))
  tags = str(variables.get("DATAFLOW_NETWORK_TAGS", "") or "").strip()
  evaluation = f"{_APP_NAME}-evaluation-v{_version_slug(version)}"
  return {
      "project_id":
          variables["PROJECT_ID"],
      "region":
          variables["REGION"],
      "subnetwork":
          variables["DATAFLOW_SUBNET"],
      "service_account":
          variables["SA_DATAFLOW"],
      "network_tag_experiments": [
          f"use_network_tags={tags}",
          f"use_network_tags_for_flex_templates={tags}",
      ] if tags else [],
      "bucket_path":
          cli_text(infra["staging_bucket"]),
      "container_spec_gcs_path":
          f"gs://{templates}/synthetic/"
          f"sdfb-{version}-template.json",
      "dag_id":
          dag_id,
      "labels": {
          "app": _APP_NAME,
          "env": cli_text(values["env"]),
          "dag": dag_id
      },
      "job_name":
          (f"{base}-{slug}"[:_JOB_NAME_MAX].rstrip("-") if slug else base),
      "evaluation_job_name":
          evaluation[:_EVALUATION_NAME_MAX].rstrip("-"),
  }


def explicit_body(params: Mapping[str, object], layers: Layers, *,
                  job_name: str, variables: Mapping[str,
                                                    str]) -> dict[str, Any]:
  """The explicit branch's Flex launch body (master's `start_sdfb`): the
  launch's environment, and the parameters `launch_overrides` passes under
  launch.tables explicit (the branch `resolve_tables_mode` chose, whatever
  the `tables` param says). `params` holds the trigger's resolved values
  and the salted `run_id`; `variables` the Composer Variables
  (`dag_constants`)."""
  constants = dag_constants(layers, variables)
  return {
      "launchParameter": {
          "containerSpecGcsPath":
              constants["container_spec_gcs_path"],
          "jobName":
              job_name,
          "environment":
              launch_environment(params, constants=constants),
          "parameters":
              launch_overrides({
                  **params, "tables": "explicit"
              }, layers),
      }
  }


def _evaluation_parameters(params: Mapping[str, object], layers: Layers,
                           generation_job_ids: list[str] | None,
                           mode: TablesMode) -> dict:
  """The evaluator's template parameters (docker/flex_template_metadata.json
  names). Explicit: master's, the launched table its seed. All: the launch's
  base run id and the batch jobs that landed."""
  values = _overlaid(layers)
  common = {
      "scope": "manual",
      "trigger": EVALUATION_TRIGGER,
      "mode": cli_text(params["evaluation_mode"]),
      "output_dataset": cli_text(params["evaluation_output_dataset"]),
      "disk_size_gb": EVALUATION_WORKER_DISK_GB,
  }
  relationships_uri = (
      cli_text(params["relationships_uri"])
      if cli_text(params["generate_fk_relationships"]) == "true" else "")
  if mode not in _TABLES_MODES:
    raise ValueError(f"mode must be one of {list(_TABLES_MODES)}, got "
                     f"{mode!r}")
  if mode == _TABLES_ALL:
    out = {
        "sdfb_job": "evaluation",
        "run_id": cli_text(params["run_id"]),
    }
    if generation_job_ids:
      out["generation_job_ids"] = ",".join(generation_job_ids)
    return {**out, "relationships_uri": relationships_uri, **common}
  if not generation_job_ids or len(generation_job_ids) != 1:
    raise ValueError(f"an explicit launch is one generation job; got "
                     f"generation_job_ids={generation_job_ids!r}")
  table = cli_text(params[_TABLE_PARAM])
  source_dataset = cli_text(params["source_dataset"])
  return {
      "sdfb_job": "evaluation",
      "generation_job_id": generation_job_ids[0],
      "seed_table": table.rsplit(".", 1)[-1],
      "relationships_uri": relationships_uri,
      "landing_dataset": cli_text(values["landing_table"]).rsplit(".", 1)[0],
      "reference_dataset": source_dataset or table.rsplit(".", 1)[0],
      "reference_rows_limit": cli_text(values["reference_rows_limit"]),
      "validation_runs_table": cli_text(values["validation_runs_table"]),
      **common,
  }


def evaluation_body(params: Mapping[str, object],
                    layers: Layers,
                    *,
                    mode: TablesMode,
                    generation_job_ids: list[str] | None,
                    variables: Mapping[str, str],
                    ts_nodash: str,
                    batch_index: int | None = None) -> dict[str, Any]:
  """The chained evaluation's Flex launch body: a CPU-only job from the
  generation's template, master's for an explicit launch.

  `mode` is the branch `resolve_tables_mode` chose (a config file may
  have switched the `tables` param's), and picks the shape. Explicit:
  `generation_job_ids` is the one generation job. All: the `run_id` param
  is the launch's base run id, the `relationships_uri` param the planned
  model, and `generation_job_ids` the batch jobs that landed (None: every
  row of the launch). The job is named after the DAG
  run's `ts_nodash`, and a bundle's evaluation (`batch_index`, ADR 0045
  D7) after its bundle too, `<name>-bNN-<ts>`, inside the same length;
  `variables` are the Composer Variables (`dag_constants`)."""
  constants = dag_constants(layers, variables)
  bucket, name = constants["bucket_path"], constants["evaluation_job_name"]
  if batch_index is not None:
    label = f"-b{batch_index:02d}"
    name = name[:_EVALUATION_NAME_MAX - len(label)].rstrip("-") + label
  return {
      "launchParameter": {
          "containerSpecGcsPath":
              constants["container_spec_gcs_path"],
          "jobName":
              f"{name}-{ts_nodash.lower()}",
          "environment": {
              "tempLocation":
                  f"gs://{bucket}/temp/",
              "stagingLocation":
                  f"gs://{bucket}/staging",
              "subnetwork":
                  constants["subnetwork"],
              "ipConfiguration":
                  "WORKER_IP_PRIVATE",
              "serviceAccountEmail":
                  constants["service_account"],
              "additionalExperiments": [
                  "use_runner_v2", "enable_secure_boot",
                  *constants["network_tag_experiments"]
              ],
              "additionalUserLabels":
                  dict(constants["labels"]),
              "launcherMachineType":
                  cli_text(params["evaluation_launcher_machine_type"]),
              "machineType":
                  cli_text(params["evaluation_machine_type"]),
              "maxWorkers":
                  cli_text(params["evaluation_max_workers"]),
              "workerRegion":
                  constants["region"],
          },
          "parameters":
              _evaluation_parameters(params, layers, generation_job_ids, mode),
      }
  }


def _enabled(value: Any, where: str) -> bool:
  """`enabled:` read the way Pydantic's lax bool reads it."""
  if isinstance(value, bool):
    return value
  if isinstance(value, int) and value in (0, 1):
    return bool(value)
  if isinstance(value, float) and value in (0.0, 1.0):
    return bool(value)
  if isinstance(value, str):
    folded = value.casefold()
    if folded in _BOOL_TRUE:
      return True
    if folded in _BOOL_FALSE:
      return False
  raise PlanError(f"{where}: enabled must be a boolean, got {value!r}")


def _positive_int(value: Any, key: str) -> int:
  """A count from a DAG param (text) or a config file (an int)."""
  if isinstance(value, bool):
    raise PlanError(f"{key} must be a positive integer, got {value!r}")
  if isinstance(value, int):
    number = value
  elif isinstance(value, str) and value.strip().isdigit():
    number = int(value.strip())
  else:
    raise PlanError(f"{key} must be a positive integer, got {value!r}")
  if number < 1:
    raise PlanError(f"{key} must be a positive integer, got {value!r}")
  return number


def _check_refs(model: Any, refs: Mapping[str, Sequence[str]]) -> None:
  """The refs sdfb-core refuses when it loads the model
  (`contracts/relationships.py::_validate_refs`), refused in its words, less
  its file-name prefix: an edge to the table itself, and a bare ref that
  names no table of the model. The other load checks read what the planner
  does not (columns, `enforced`), so the launcher still makes them."""
  known = sorted(refs)
  for table, names in refs.items():
    for ref in names:
      if ref == table or ref.rsplit(".", 1)[-1] == table:
        raise PlanError(f"{table} references itself ({ref}) — an FK edge "
                        f"needs two tables")
      if "." not in ref and ref not in refs:
        raise PlanError(f"{table}'s fk.ref {ref!r} does not name a table in "
                        f"model {model!r} ({known}). Qualify it as "
                        f"dataset.table if the parent lives outside this "
                        f"model.")


def _tables(model_text: str) -> dict[str, tuple[bool, tuple[str, ...]]]:
  """table → (enabled, the in-model tables its FK edges name), in file
  order. An edge whose ref is dotted names another dataset and is left out;
  a ref the core refuses at load is refused (`_check_refs`)."""
  try:
    raw = yaml.safe_load(model_text) or {}
  except yaml.YAMLError as e:
    raise PlanError(f"the model file is not valid YAML — {e}") from e
  if not isinstance(raw, Mapping):
    raise PlanError("the model file's top level must be a mapping")
  tables = raw.get("tables") or {}
  if not isinstance(tables, Mapping):
    raise PlanError("the model file's `tables:` must be a mapping")
  enabled: dict[str, bool] = {}
  refs: dict[str, list[str]] = {}
  for name, spec in tables.items():
    if not isinstance(spec, Mapping):
      raise PlanError(f"tables.{name}: expected a mapping, got "
                      f"{type(spec).__name__}")
    refs[str(name)] = []
    for edge in spec.get("fk") or ():
      ref = edge.get("ref") if isinstance(edge, Mapping) else None
      if isinstance(ref, str):
        refs[str(name)].append(ref)
    enabled[str(name)] = _enabled(spec.get("enabled", True), f"tables.{name}")
  # After every table's shape, as the core validates the refs after it.
  _check_refs(raw.get("model"), refs)
  return {
      name: (on, tuple(r for r in refs[name] if "." not in r))
      for name, on in enabled.items()
  }


def _components(
    tables: Mapping[str, tuple[bool, tuple[str,
                                           ...]]]) -> list[tuple[str, ...]]:
  """The enabled tables' components, walked as RelationshipRegistry.
  component walks them: undirected, over every in-model edge between two
  enabled tables (enforced or documented)."""
  adjacent: dict[str, set[str]] = {name: set() for name in tables}
  for name, (enabled, refs) in tables.items():
    if not enabled:
      continue
    for ref in refs:
      if ref in tables and tables[ref][0]:
        adjacent[name].add(ref)
        adjacent[ref].add(name)
  seen: set[str] = set()
  out: list[tuple[str, ...]] = []
  for name, (enabled, _) in tables.items():
    if not enabled or name in seen:
      continue
    component, frontier = {name}, [name]
    while frontier:
      reached = []
      for current in frontier:
        for neighbour in adjacent[current]:
          if neighbour not in component:
            component.add(neighbour)
            reached.append(neighbour)
      frontier = reached
    seen |= component
    out.append(tuple(sorted(component)))
  return out


def plan_batches(model_text: str,
                 max_tables_per_job: int | str) -> list[dict[str, Any]]:
  """The batches sdfb-core plans for this model and K:
  `[{"index", "label", "tables", "oversized"}]`, tables sorted."""
  k = _positive_int(max_tables_per_job, "max_tables_per_job")
  components = sorted(
      _components(_tables(model_text)), key=lambda c: (-len(c), c[0]))
  if not components:
    raise PlanError("the model enables no table — nothing to generate")
  bins: list[list[tuple[str, ...]]] = []
  for component in components:
    for members in bins:
      if sum(len(c) for c in members) + len(component) <= k:
        members.append(component)
        break
    else:
      bins.append([component])
  bins.sort(key=lambda members: min(t for c in members for t in c))
  return [{
      "index": index,
      "label": f"b{index:02d}",
      "tables": sorted(t for c in members for t in c),
      "oversized": sum(len(c) for c in members) > k,
  } for index, members in enumerate(bins)]


def planning_inputs(params: Mapping[str, Any],
                    config_text: ConfigInput) -> tuple[str, int]:
  """(the model file, K) the batch launchers will plan with: a key the
  config file sets wins over the DAG param, as in the launcher (ADR 0043).
  The file may come parsed (`parse_config`)."""
  data = parse_config(config_text)
  launch = data.get("launch") or {}
  relational = data.get("relational") or {}
  if not isinstance(launch, Mapping) or not isinstance(relational, Mapping):
    raise PlanError("config_uri: `launch` and `relational` must be mappings")
  tables = launch.get("tables", "all")
  if tables != "all":
    raise PlanError(
        f"config_uri sets launch.tables to {tables!r}; a whole-model launch "
        f"launches every enabled table (all). Remove the key, or set "
        f"launch.tables to explicit for one table")
  uri = relational.get("relationships_uri")
  if uri is None:
    uri = params.get("relationships_uri")
  uri = str(uri or "").strip()
  if not (uri.startswith("gs://") and
          uri.rstrip("/").endswith(_MODEL_SUFFIXES)):
    raise PlanError(
        f"relationships_uri must name ONE model file on GCS "
        f"(gs://<bucket>/<path>/<model>.yaml) for a whole-model launch, got "
        f"{uri!r}")
  k = launch.get("max_tables_per_job")
  if k is None:
    k = params.get("max_tables_per_job", DEFAULT_MAX_TABLES_PER_JOB)
  return uri, _positive_int(k, "max_tables_per_job")


def whole_model_params(params: Mapping[str, Any],
                       layers: Layers) -> dict[str, Any]:
  """`params` for a `tables=all` launch: an empty `source_dataset` or
  `landing_dataset` takes the `project.dataset` of the overlay's
  io.reference_table or io.landing_table (the deployment's default source
  table and landing table), as the launcher refuses `tables=all` without
  them; a value the trigger set is kept. A config file that sets either
  still wins in the launcher (ADR 0043)."""
  values = _overlaid(layers)
  out = dict(params)
  for param, table in (("source_dataset", "reference_table"),
                       ("landing_dataset", "landing_table")):
    if not cli_text(out.get(param)).strip():
      parts = cli_text(values[table]).split(".")
      out[param] = (".".join(parts[:2])
                    if len(parts) == _QUALIFIED_TABLE_PARTS else "")
  return out


def decode_object(data: bytes, uri: str) -> str:
  """A GCS object's bytes as UTF-8 text; bytes that are not UTF-8 are a
  PlanError (the same object fails the same way on every retry)."""
  try:
    return data.decode("utf-8")
  except UnicodeDecodeError as e:
    raise PlanError(f"{uri}: not UTF-8 text — {e}") from e


def model_slug(uri: str, max_len: int = 24) -> str:
  """Job-name-safe model slug from the model URI — the generation DAG's
  `_model_slug`, copied (a test pins the two equal)."""
  if not uri.startswith("gs://") or "synthetic/models/" not in uri:
    return ""
  parts = [p for p in uri.split("synthetic/models/", 1)[1].split("/") if p]
  if parts and re.fullmatch(r"v\d+", parts[-1]):
    parts = parts[:-1]  # drop the weights version (…/v1/)
  slug = "-".join(parts[:2]).lower()  # {family}-{model}
  slug = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", slug))
  return slug.strip("-")[:max_len].rstrip("-")


def batch_job_name(job_name: str, index: int, attempt: int = 0) -> str:
  """A batch job's Dataflow name, `<job_name>-bNN`, inside Dataflow's 63
  characters: parallel jobs need distinct names. The launcher names a CLI
  batch job by the same rule (`run_pipeline.batch_job_name`, pinned equal by
  test). Attempt N > 0 of a bundle the DAG relaunched after a capacity
  failure is `<job_name>-bNN-rN` (ADR 0045 D10; the DAG's only)."""
  suffix = f"-b{index:02d}" + (f"-r{attempt}" if attempt else "")
  return job_name[:_JOB_NAME_MAX - len(suffix)].rstrip("-") + suffix


def launch_environment(params: Mapping[str, Any], *,
                       constants: Mapping[str, Any]) -> dict[str, Any]:
  """A generation job's Flex Template `environment`: master's generation
  DAG's, its Jinja conditionals resolved here (the GPU, the SDK containers,
  the machines). Each conditional experiment is `upload_graph` when it does
  not apply, as master renders it (Dataflow drops the duplicate)."""
  vllm = params["client_type"] == "vllm"
  # A profile the table does not hold is the T4's, as it was when the choice
  # was l4 or not.
  gpu_machine, accelerator = GPU_PROFILES.get(params["gpu"], GPU_PROFILES["t4"])
  single = vllm and params["sdk_containers"] == "single"
  experiments = [
      "use_runner_v2",
      "upload_graph",
      "enable_secure_boot",
      accelerator if vllm else "upload_graph",
      "automatically_use_created_reservation" if vllm else "upload_graph",
      "no_use_multiple_sdk_containers" if single else "upload_graph",
      *constants["network_tag_experiments"],
  ]
  machine = gpu_machine if vllm else "e2-standard-8"
  bucket = constants["bucket_path"]
  return {
      "tempLocation": f"gs://{bucket}/temp/",
      "stagingLocation": f"gs://{bucket}/staging",
      "subnetwork": constants["subnetwork"],
      "ipConfiguration": "WORKER_IP_PRIVATE",
      "serviceAccountEmail": constants["service_account"],
      "additionalExperiments": experiments,
      "additionalUserLabels": dict(constants["labels"]),
      "launcherMachineType": str(params["launcher_machine_type"]),
      "machineType": machine,
      "maxWorkers": 4,
      "workerRegion": constants["region"],
  }


def common_parameters(params: Mapping[str, Any], *,
                      layers: Layers) -> dict[str, str]:
  """The template parameters every batch passes: `launch_overrides` under
  launch.tables all (only the keys that differ from generator.yaml, the
  keys that mode does not read left out); `batch_parameters` adds the
  batch's own and the run id."""
  out = launch_overrides({**params, "tables": _TABLES_ALL}, layers)
  out.pop("run_id", None)
  return out


def batch_parameters(common: Mapping[str, str], *, base_run_id: str, index: int,
                     count: int) -> dict[str, str]:
  """One batch's template parameters: the launch base as `run_id` (the
  launcher forms `<base>-bNN`) and the batch identity."""
  return {
      **common,
      "run_id": base_run_id,
      "batch_index": str(index),
      "batch_count": str(count),
  }


def plan_banner(batches: Sequence[Mapping[str, Any]],
                max_tables_per_job: int) -> str:
  """The plan as the `plan` task logs it."""
  lines = [
      f"MODEL LAUNCH PLAN | {len(batches)} batch job(s) of <= "
      f"{max_tables_per_job} tables"
  ]
  for batch in batches:
    flag = ("   [OVERSIZED — one component]" if batch["oversized"] else "")
    label, tables = batch["label"], batch["tables"]
    joined = ", ".join(tables)
    lines.append(f"  {label} | {len(tables):>3} tables | {joined}{flag}")
  return "\n".join(lines)


def launch_plan(params: Mapping[str, Any], *, model_text: str,
                max_tables_per_job: int, relationships_uri: str,
                base_run_id: str, constants: Mapping[str, Any],
                layers: Layers) -> dict[str, Any]:
  """Everything the `all` branch plans: the batches, one Flex Template
  launch body per batch, and the banner. Plain JSON (an XCom). `constants`
  is `dag_constants`' (the environment, the template, the job name)."""
  batches = plan_batches(model_text, max_tables_per_job)
  environment = launch_environment(params, constants=constants)
  common = common_parameters(params, layers=layers)
  bodies = [{
      "launchParameter": {
          "containerSpecGcsPath":
              constants["container_spec_gcs_path"],
          "jobName":
              batch_job_name(constants["job_name"], batch["index"]),
          "environment":
              environment,
          "parameters":
              batch_parameters(
                  common,
                  base_run_id=base_run_id,
                  index=batch["index"],
                  count=len(batches)),
      }
  } for batch in batches]
  return {
      "base_run_id": base_run_id,
      "batch_count": len(batches),
      "relationships_uri": relationships_uri,
      "batches": batches,
      "bodies": bodies,
      "banner": plan_banner(batches, max_tables_per_job),
  }


# -- the launch's table verdicts (ADR 0045) -----------------------------------
# A validation_runs row's status (sdfb_core's run status), and the banner's
# word for a planned table no row names.
VERDICT_PASSED = "PASSED"
VERDICT_FAILED_BLOCKER = "FAILED_BLOCKER"
VERDICT_FAILED_PREFLIGHT = "FAILED_PREFLIGHT"
VERDICT_NO_ROW = "NO_ROW"
# BigQuery's error for a SELECT naming status_reason on a validation_runs
# table created before that column: the caller queries again without it.
MISSING_REASON_COLUMN = "Unrecognized name: status_reason"
_PARALLEL_VARIABLE = "SDFB_MAX_PARALLEL_JOBS"
_PARALLEL_KEY = "launch.max_parallel_jobs"
_TABLE_NAME = re.compile(r"^[A-Za-z0-9_-]+[.:][A-Za-z0-9_]+\.[A-Za-z0-9_$-]+$")


def parallel_cap(layers: Layers,
                 variables: Mapping[str, str],
                 param: object = None) -> int:
  """How many batch jobs run at once: the trigger's `max_parallel_jobs`
  param when it is given (the DAG param's default is this function's value
  without it), else the Variable SDFB_MAX_PARALLEL_JOBS when its text is
  non-empty, else launch.max_parallel_jobs of generator.yaml overlaid by
  sdfb_env.yaml; never below 1. A non-integer raises ValueError naming where
  it came from."""
  text = "" if param is None else str(param).strip()
  source = "the max_parallel_jobs param"
  if text == "":
    text = str(variables.get(_PARALLEL_VARIABLE) or "").strip()
    source = _PARALLEL_VARIABLE
  if text == "":
    text = cli_text(_overlaid(layers)["max_parallel_jobs"])
    source = _PARALLEL_KEY
  try:
    return max(1, int(text))
  except ValueError as err:
    raise ValueError(f"{source} must be an integer, got {text!r}") from err


# -- the bundle: one mapped task group per batch (ADR 0045 D5, D7, D10) ------
# The group's id, and its generation tasks in order: the gate, the launch
# and the wait. A bundle holds a slot of the cap from its launch until its
# wait has ended; its evaluation (eval_body, trigger_eval,
# wait_eval_launch) holds none.
BUNDLE_GROUP = "bundle"
GENERATION_TASKS = ("gate", "launch", "wait_generation")
BUNDLE_LAUNCH = f"{BUNDLE_GROUP}.launch"
BUNDLE_WAIT = f"{BUNDLE_GROUP}.wait_generation"
# The states that end a task instance (TaskInstanceState's values):
# a bundle whose wait is in one of them holds no running batch job.
TERMINAL_TI_STATES = frozenset(
    {"success", "failed", "skipped", "upstream_failed", "removed"})


def launch_blocker(map_index: int, cap: int,
                   states: Mapping[int, str | None]) -> int | None:
  """The lowest sibling bundle `map_index` still waits for (one at index
  `map_index - cap` or below whose `wait_generation` has not ended; a
  missing index has not), or None when it may launch its job."""
  for j in range(map_index - cap + 1):
    if states.get(j) not in TERMINAL_TI_STATES:
      return j
  return None


def may_launch(map_index: int, cap: int, states: Mapping[int,
                                                         str | None]) -> bool:
  """Whether bundle `map_index` may launch its job: the `wait_generation` of
  every sibling at index `map_index - cap` or below has ended (a missing
  index has not). `states` are those waits' (`ti_states(..., BUNDLE_WAIT)`).

  The bundles past the gate and not ended are then a subset of the `cap`
  indices up to the highest of them, so at most `cap` jobs run at once; and
  a bundle waits only on lower indices, so no two wait on each other."""
  return launch_blocker(map_index, cap, states) is None


def ti_states(task_instances: Iterable[Any],
              task_id: str) -> dict[int, str | None]:
  """Each mapped instance of `task_id` by map index: its state as plain
  text (a TaskInstanceState is a str Enum; its value is that text)."""
  states: dict[int, str | None] = {}
  for ti in task_instances:
    if ti.task_id == task_id:
      state = ti.state
      states[int(ti.map_index)] = (None if state is None else str(
          getattr(state, "value", state)))
  return states


def gate_wait_line(map_index: int, blocking: int, cap: int) -> str:
  """The log line of a bundle that waits at the gate."""
  return f"b{map_index:02d} waits for b{blocking:02d} to end (cap {cap})"


def never_started(task_instances: Iterable[Any], task_id: str) -> list[int]:
  """The map indexes of `task_id`'s instances that failed with neither a
  start nor an end date: the scheduler set their state alone, they never
  ran (one that ran and failed has its end date)."""
  return sorted(
      int(ti.map_index)
      for ti in task_instances
      if ti.task_id == task_id and ti.start_date is None and ti.end_date is None
      and str(getattr(ti.state, "value", ti.state)) == "failed")


def bundle_failures(task_instances: Sequence[Any]) -> dict[int, str]:
  """Each bundle whose generation failed, by map index: the first of its
  generation tasks (`GENERATION_TASKS`, in order) that failed. The tasks
  after it are upstream-failed and not named."""
  states = {
      name: ti_states(task_instances, f"{BUNDLE_GROUP}.{name}")
      for name in GENERATION_TASKS
  }
  failures: dict[int, str] = {}
  for name in GENERATION_TASKS:
    for index, state in states[name].items():
      if state == "failed":
        failures.setdefault(index, name)
  return dict(sorted(failures.items()))


def batch_failure_message(task_instances: Sequence[Any]) -> str:
  """Why the run fails when a bundle's generation did: each failed bundle
  and the task it failed in, and the instances among them that never
  started (to clear)."""
  failures = bundle_failures(task_instances)
  labels = ", ".join(
      f"b{i:02d} ({name})" for i, name in failures.items()) or "?"
  message = (f"bundle generation failed for {labels}: those batch jobs "
             f"did not reach JOB_STATE_DONE, and their evaluations did not "
             f"run; every other bundle ran on and was evaluated")
  unstarted = sorted({
      i for name in GENERATION_TASKS
      for i in never_started(task_instances, f"{BUNDLE_GROUP}.{name}")
  })
  if unstarted:
    names = ", ".join(f"b{i:02d}" for i in unstarted)
    message += (
        f". {len(unstarted)} bundle(s) failed without starting ({names}): "
        f"the scheduler failed them, which it does to a DAG with a "
        f"task-level concurrency limit while the DAG is missing from "
        f"serialized_dag (stale-DAG sweep, [scheduler] "
        f"dag_stale_not_seen_duration), or to an instance whose executor "
        f"report disagreed with its state; clear them to launch those "
        f"batches")
  return message


# -- the capacity retry (ADR 0045 D10) ----------------------------------------
# A FAILED batch job is relaunched only when one of its messages names a
# capacity cause and it never ran a work item (`is_capacity_failure`). The
# worker-pool wrapper ("Startup of the worker pool in zone … failed to bring
# up any of the desired N workers") is no cause on its own: it also wraps a
# subnetwork, permission or image failure, which no wait heals. Its cause
# follows it in the same message, and is matched there.
_CAPACITY_CAUSES = (
    re.compile(r"ZONE_RESOURCE_POOL_EXHAUSTED(_WITH_DETAILS)?"),
    re.compile(r"\bQUOTA_EXCEEDED\b"),
    re.compile(r"Quota '[A-Z0-9_]+' exceeded"),
    re.compile(r"does not have enough resources available"),
)
# The first relaunch waits ten minutes, then twice as long each time.
CAPACITY_FIRST_BACKOFF_SECONDS = 600


def capacity_reason(messages: Iterable[str]) -> str | None:
  """The first capacity cause the job's messages name (the matched text),
  or None."""
  for text in messages:
    for pattern in _CAPACITY_CAUSES:
      match = pattern.search(str(text))
      if match:
        return match.group(0)
  return None


def ran_work(job_metrics: Mapping[str, Any] | None) -> bool:
  """Whether a job processed any element: an `ElementCount` metric above
  zero in its JobMetrics (`projects.locations.jobs.getMetrics`). A job whose
  workers never started has none, so no row was written."""
  for update in (job_metrics or {}).get("metrics") or ():
    name = (update.get("name") or {}).get("name") if isinstance(
        update, Mapping) else None
    scalar = update.get("scalar") if isinstance(update, Mapping) else None
    if name == "ElementCount" and isinstance(scalar, (int, float, str)):
      try:
        if float(scalar) > 0:
          return True
      except ValueError:
        continue
  return False


# pylint: disable-next=redefined-outer-name  # the flag is what ran_work says
def is_capacity_failure(messages: Iterable[str], ran_work: bool) -> bool:
  """Whether a FAILED batch job may be relaunched with the same run ids: a
  message names a capacity cause and the job ran no work item (so nothing
  landed). Any other failure (a traceback, `rateLimitExceeded`, a worker
  pool that failed for another reason) is not."""
  return not ran_work and capacity_reason(messages) is not None


def capacity_backoff_seconds(attempt: int) -> int:
  """How long relaunch `attempt` (1-based) waits after the failure: 10, 20,
  40 … minutes."""
  return CAPACITY_FIRST_BACKOFF_SECONDS * 2**(attempt - 1)


def relaunch_body(body: Mapping[str, Any], *, job_name: str, attempt: int,
                  salt: str) -> dict[str, Any]:
  """Relaunch `attempt` of a bundle: its body, the same parameters (the
  same run ids: nothing of the failed attempt landed), named
  `<job_name>-bNN-rN-<salt>` (`salt` is what the provider's
  `append_job_name` would add)."""
  launch = body["launchParameter"]
  index = int(launch["parameters"]["batch_index"])
  return {
      **body, "launchParameter": {
          **launch, "parameters": dict(launch["parameters"]),
          "jobName": f"{batch_job_name(job_name, index, attempt)}-{salt}"
      }
  }


def _dotted(fqn: str) -> str:
  """`project:dataset.table` as `project.dataset.table`."""
  return fqn.replace(":", ".", 1)


def verdicts_query(table_fqn: str, *, with_reason: bool) -> str:
  """The SELECT of a launch's validation_runs rows, its base run id the
  query parameter @base: a row whose launch_run_id is the base, or whose
  run id is one of its batch runs' (`<base>-bNN-…`). The table name is
  checked before it reaches the SQL."""
  if not _TABLE_NAME.fullmatch(table_fqn):
    raise ValueError(f"validation_runs_table must be project.dataset.table, "
                     f"got {table_fqn!r}")
  reason = ", status_reason" if with_reason else ""
  return (f"SELECT landing_table, run_id, status, created_at{reason} "
          f"FROM `{_dotted(table_fqn)}` "
          f"WHERE launch_run_id = @base OR "
          f"STARTS_WITH(run_id, CONCAT(@base, '-b'))")


def is_missing_reason_column(error_text: str) -> bool:
  """Whether a query error is the table lacking the status_reason column."""
  return MISSING_REASON_COLUMN in error_text


def table_verdicts(planned: Sequence[str],
                   rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
  """Each planned landing table's verdict from the launch's rows: the row
  with the greatest (created_at, run_id) per table. `missing` names the
  planned tables no row names, `unplanned` the tables of rows the plan does
  not name. Plain JSON, for an XCom."""
  newest: dict[str, tuple[tuple[str, str], Mapping[str, Any]]] = {}
  for row in rows:
    table = _dotted(str(row["landing_table"]))
    order = (str(row.get("created_at")), str(row.get("run_id")))
    if table not in newest or order > newest[table][0]:
      newest[table] = (order, row)
  wanted = {_dotted(t): None for t in planned}
  verdicts: dict[str, Any] = {}
  for table in wanted:
    if table in newest:
      row = newest[table][1]
      reason = row.get("status_reason")
      verdicts[table] = {
          "status": str(row.get("status")),
          "reason": None if reason is None else str(reason),
          "run_id": str(row.get("run_id")),
      }
  return {
      "verdicts": verdicts,
      "missing": sorted(t for t in wanted if t not in newest),
      "unplanned": sorted(t for t in newest if t not in wanted),
  }


def _fails(status: str, fail_on_blocker: bool) -> bool:
  """A status other than the three known ones fails: a future status never
  passes silently."""
  if status == VERDICT_PASSED:
    return False
  return fail_on_blocker or status != VERDICT_FAILED_BLOCKER


def failed_tables(verdicts: Mapping[str, Any], *,
                  fail_on_blocker: bool) -> list[str]:
  """The tables that fail the run, sorted: every status but PASSED (a
  FAILED_BLOCKER only when `fail_on_blocker`: a fake client's blocker is
  informational), and every planned table with no row."""
  failed = {
      table for table, verdict in verdicts["verdicts"].items()
      if _fails(verdict["status"], fail_on_blocker)
  }
  return sorted(failed | set(verdicts["missing"]))


def _batch_label(table: str, batches: Sequence[Mapping[str, Any]],
                 landing_dataset: str) -> str:
  prefix = _dotted(landing_dataset) + "."
  bare = (
      table[len(prefix):]
      if table.startswith(prefix) else table.rsplit(".", 1)[-1])
  for batch in batches:
    if bare in batch["tables"]:
      return str(batch["label"])
  return "?"


def verdict_banner(verdicts: Mapping[str, Any], *,
                   batches: Sequence[Mapping[str, Any]], landing_dataset: str,
                   fail_on_blocker: bool, reason_column: bool) -> str:
  """The launch's table verdicts for the task log: a count line, then one
  line per planned table that did not pass (in name order), per planned
  table with no row (naming its batch), and per unplanned row's table."""
  rows = verdicts["verdicts"]
  missing, unplanned = verdicts["missing"], verdicts["unplanned"]
  passed = sum(1 for v in rows.values() if v["status"] == VERDICT_PASSED)
  failed = sum(1 for v in rows.values() if _fails(v["status"], fail_on_blocker))
  lines = [
      f"TABLE VERDICTS | {len(rows) + len(missing)} planned · {passed} passed "
      f"· {failed} failed · {len(missing)} no row"
  ]
  no_reason = ("no reason recorded" if reason_column else
               "no reason recorded (the table has no status_reason column)")
  for table in sorted(rows):
    status = rows[table]["status"]
    if status == VERDICT_PASSED:
      continue
    if status == VERDICT_FAILED_BLOCKER and not fail_on_blocker:
      status = f"{status} (informational: client_type=fake)"
    reason = rows[table]["reason"] or no_reason
    reason = " ".join(reason.splitlines())
    lines.append(f"  {table} | {status} | {reason}")
  for table in missing:
    label = _batch_label(table, batches, landing_dataset)
    lines.append(f"  {table} | NO ROW | batch {label} did not reach DONE, "
                 f"or the record is off")
  for table in unplanned:
    lines.append(f"  {table} | UNPLANNED | a row of a table the plan does not "
                 f"name")
  return "\n".join(lines)


def verdict_inputs(params: Mapping[str, Any], config: ConfigInput,
                   layers: Layers) -> dict[str, str]:
  """What `fail_if_a_table_failed` judges a `tables=all` launch with: the
  validation_runs table (a config file's io.validation_runs_table when it
  sets one, empty included; else the overlay's), the landing dataset (a
  config file's io.landing_dataset, which must then be a non-empty
  `project.dataset`; else the one `whole_model_params` resolves) and the
  client type (`params` after `with_file_hardware`). A file's keys win, as
  in the launcher (ADR 0043), and a null is unset: it leaves the key to the
  params and the overlay, as the launcher leaves it to the flag. Plain JSON,
  for an XCom."""
  io = parse_config(config).get("io") or {}
  if not isinstance(io, Mapping):
    raise PlanError("config_uri: section 'io' must be a mapping")
  table = io.get("validation_runs_table")
  if table is None:
    table = _overlaid(layers)["validation_runs_table"]
  landing = io.get("landing_dataset")
  if landing is None:
    landing = cli_text(whole_model_params(params, layers)["landing_dataset"])
  elif not isinstance(landing, str) or not landing.strip():
    raise PlanError(f"config_uri's io.landing_dataset must be a non-empty "
                    f"project.dataset, got {landing!r}")
  return {
      "validation_runs_table": cli_text(table).strip(),
      "landing_dataset": landing.strip(),
      "client_type": cli_text(params.get("client_type")),
  }
