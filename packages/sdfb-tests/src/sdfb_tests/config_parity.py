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
"""Behaviour goldens for the generator-config refactor.

Observations of what the launcher and the pipeline DO, captured once from
master and compared on every later commit: the parsed namespace for a matrix
of argv shapes, the launcher's error for a set of bad argv, every promoted
constant's value, and DirectRunner output for b1_rag, b2_library and a
two-table relational launch with fixed seeds.

The goldens are never regenerated. What the branch changes on purpose is one
table, `DELIBERATE_CHANGES`, which `master_golden` applies to a golden before
it is compared (ADR 0043). A value a flag accepts since master, with its
default untouched, is listed in `ADDED_CHOICES` instead (ADR 0047).

The pipeline goldens are rows, and a default that moves changes them: their
scenarios run under master's value for every such key (`MASTERS_VALUES`).

One difference is not a key and cannot be applied to a golden: the seed of a
batch in a launch with an explicit seed, which master summed and the pipeline
now hashes. `observe_pipelines` puts master's sum back while it runs
(`masters_batch_seed`), so the pipeline goldens still prove that nothing else
moved.

A change to how an engine draws, with no key to put the old draws back, moves
a scenario's rows under every value. Such a scenario is listed in
`RECAPTURED`, with the change that moved it; its rows were captured again at
that change, under master's values and batch seeds, into
`pipelines_recaptured.json`, which `master_golden` lays over master's file.
Master's file is still never edited.

Design: docs/DESIGN.md §2 Engines; §3 Serving; §4 Relational generation;
§8 Configuration
(ADR 0043, 0045, 0047, 0049, 0055).
"""
from __future__ import annotations

import contextlib
import copy
import importlib
import io
import json
from pathlib import Path
from typing import Any

GOLDENS_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" /
    "config_parity")

# Attributes the refactor adds to the namespace on purpose: the config file
# (ADR 0043) and the whole-model launch keys (ADR 0045). The namespace golden
# does not compare them; test_model_launch_keys.py pins the latter's
# defaults on every master argv instead.
MODEL_LAUNCH_ATTRS = frozenset({
    "source_dataset", "landing_dataset", "tables", "max_tables_per_job",
    "max_parallel_jobs", "prep_workers", "batch_index", "batch_count",
    "generator_defaults_digest"
})
# A flag master's CLI did not have and that is no launch key: ADR 0049's b2
# backend, a file key until 2026-12-06. The namespace golden does not compare
# it; tests/unit/config/test_b2_backend_key.py pins its value on every master
# argv instead.
NEW_FLAG_ATTRS = frozenset({"b2_backend"})
# `serving_resolution` is what the compatibility registry decided (ADR 0055):
# an object beside the namespace's values, like the resolution itself.
EXCLUDED_ATTRS = frozenset({
    "config_uri", "config_resolution", "serving_resolution"
}) | MODEL_LAUNCH_ATTRS | NEW_FLAG_ATTRS

# A key master's CLI did not have: a Composer-only DAG parameter then.
ABSENT = "<absent on master>"
# A key master's CLI refused a launch without.
REQUIRED = "<required on master>"

# The seven deliberate differences from master (spec §4.4), and nothing
# else: dotted key -> (master's CLI, now). `now` is the generator.yaml value
# line. The three serving keys and the two build layers take master's DAG
# defaults (master's DAG also defaulted num_rows to 1000); vllm_dtype's null
# derives the dtype from serving.gpu, so an L4 DAG launch moves from
# master's float16 to bfloat16, and a CLI L4 launch from auto to bfloat16.
DELIBERATE_CHANGES: dict[str, tuple[object, object]] = {
    "generation.num_rows": (REQUIRED, 1000),
    "rag.build_rag_layer": ("", "true"),
    "free_text.build_pool_layer": ("", "true"),
    "serving.vllm_dtype": ("auto", None),
    "serving.gpu": (ABSENT, "l4"),
    "serving.sdk_containers": (ABSENT, "multi"),
    "serving.launcher_machine_type": (ABSENT, "e2-standard-8"),
}

# The keys the committed fixture overlay sets, and no yaml default change:
# generator.yaml keeps `config/relationships`, and sdfb_env.yaml sets the
# default relationship model from its marker (ADR 0045, revised 2026-10-31).
# dotted key -> the marker whose value the overlay sets. Master comparisons
# leave them out and assert the marker's value instead.
OVERLAY_SET_KEYS: dict[str, str] = {
    "relational.relationships_uri": "SDFB_RELATIONSHIPS_URI",
}

ARGV_BASE = [
    "--reference_table=p.src.t",
    "--landing_table=p.land.t",
    "--dlq_table=p.q.dlq",
    "--num_rows=10",
    "--run_id=r1",
    "--model_uri=gs://b/synthetic/models/m/v1/",
]

ARGV_CASES: dict[str, list[str]] = {
    "minimal":
        ARGV_BASE,
    "every_flag_non_default": [
        *ARGV_BASE,
        "--ddl_uri=gs://b/ddl.json",
        "--reference_rows_limit=500",
        "--rag_row_docs_limit=64",
        "--write_disposition=overwrite",
        "--create_if_not_exists=true",
        "--autoscaling=fixed",
        "--initial_workers=3",
        "--batch_size=40",
        "--similarity=0.8",
        "--seed=42",
        "--identity_cols=a,b",
        "--pk_cols=a",
        "--engine=b2_library",
        "--embedder_uri=gs://b/synthetic/models/embedders/bge/v1/",
        "--build_rag_layer=true",
        "--rag_chunks_table=p.r.chunks",
        "--build_pool_layer=true",
        "--freetext_pools_table=p.r.pools",
        "--uniqueness_mode=streaming",
        "--fk_fanout_stats_table=p.q.fanout",
        "--fk_candidate_cap=8",
        "--driven_uniqueness_mode=exact",
        "--on_model_conflict=stop",
        "--pool_seed_strategy=kcenter",
        "--pool_pattern_guidance=true",
        "--freetext_expansion=all",
        "--prompt_constraints=off",
        "--prompt_debug=redacted",
        "--source_stats=exact",
        "--source_stats_table=p.q.stats",
        "--source_stats_json=gs://b/stats.json",
        "--generate_fk_relationships=false",
        "--fk_parent_landing=p.other",
        "--multi_table_mode=sequential_jobs",
        "--relationships_uri=config/relationships/example_retail.yaml",
        "--validation_runs_table=p.q.vr",
        "--env=prd",
        "--thresholds_uri=gs://b/thresholds.yml",
        "--client_type=fake",
        "--vllm_dtype=float16",
        "--vllm_max_model_len=4096",
    ],
    "string_bools_and_empties": [
        *ARGV_BASE,
        "--create_if_not_exists=yes",
        "--build_rag_layer",
        "--rag_chunks_table=p.r.chunks",
        "--build_pool_layer=false",
        "--generate_fk_relationships=0",
        "--initial_workers=",
        "--vllm_max_model_len=",
        "--seed=",
        "--rag_row_docs_limit=",
    ],
    "beam_passthrough": [
        *ARGV_BASE,
        "--runner=DirectRunner",
        "--temp_location=gs://b/tmp",
        "--disk_size_gb=50",
    ],
    "abbreviated_flag": [
        "--reference_table=p.src.t",
        "--landing_table=p.land.t",
        "--dlq_table=p.q.dlq",
        "--num_row=10",
        "--run_id=r1",
        "--model_uri=gs://b/synthetic/models/m/v1/",
    ],
    "multi_target": [
        "--reference_table=p.src.a",
        "--landing_table=p.land.a,p.land.b",
        "--dlq_table=p.q.dlq",
        "--num_rows=10",
        "--run_id=r1",
        "--model_uri=gs://b/synthetic/models/m/v1/",
    ],
}

ERROR_CASES: dict[str, list[str]] = {
    "missing_required": ["--reference_table=p.src.t"],
    "rag_layer_without_table": [*ARGV_BASE, "--build_rag_layer=true"],
    "pool_layer_without_table": [*ARGV_BASE, "--build_pool_layer=true"],
    "bad_choice": [*ARGV_BASE, "--uniqueness_mode=nope"],
    "bad_candidate_cap": [*ARGV_BASE, "--fk_candidate_cap=0"],
    "bad_row_docs": [*ARGV_BASE, "--rag_row_docs_limit=0"],
    "bad_int": [*ARGV_BASE, "--batch_size=many"],
}

# Every constant this phase promotes into the config model (knob id →
# master module + attribute). `pool_stagnation_min_novel` is recorded as its
# master value (4 = max(1, 32 // 8)).
CONSTANT_SOURCES: dict[str, tuple[str, str]] = {
    "top_values_max_distinct":
        ("sdfb_core.stats.source_stats", "_TOP_VALUES_MAX_DISTINCT"),
    "top_values_top_k": ("sdfb_core.stats.source_stats", "_TOP_VALUES_TOP_K"),
    "shape_mix_top_k": ("sdfb_core.stats.source_stats", "_SHAPE_MIX_TOP_K"),
    "length_percentiles": ("sdfb_core.stats.source_stats", "_LEN_PCTS"),
    "null_pattern_max_cols":
        ("sdfb_core.stats.source_stats", "_NULL_PATTERN_MAX_COLS"),
    "null_pattern_top_k":
        ("sdfb_core.stats.source_stats", "_NULL_PATTERN_TOP_K"),
    "temporal_max_age_years_b1":
        ("sdfb_core.engines.b1_rag.profile", "_MAX_TEMPORAL_AGE_YEARS"),
    "temporal_max_age_years_b2":
        ("sdfb_core.engines.b2_library.fidelity", "_MAX_TEMPORAL_AGE_YEARS"),
    "free_text_pool_max":
        ("sdfb_core.engines.generation_plan", "FREE_TEXT_POOL_MAX"),
    "pool_values_per_call":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_VALUES_PER_CALL"),
    "pool_parallel_choices":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_PARALLEL_CHOICES"),
    "pool_stagnation_window":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_STAGNATION_WINDOW"),
    "pool_stagnation_min_novel":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_STAGNATION_MIN_NOVEL"),
    "pool_format_collapse_rounds":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_FORMAT_COLLAPSE_ROUNDS"),
    "pool_build_max_workers":
        ("sdfb_core.engines.b1_rag.engine", "_POOL_BUILD_MAX_WORKERS"),
    "source_domain_cap": ("sdfb_beam.io.source_values", "_DEFAULT_CAP"),
    "free_text_unique_ratio":
        ("sdfb_core.engines.b1_rag.profile", "_FREE_TEXT_UNIQUE_RATIO"),
    "free_text_min_mean_len":
        ("sdfb_core.engines.b1_rag.profile", "_FREE_TEXT_MIN_MEAN_LEN"),
    "free_text_max_categories":
        ("sdfb_core.engines.b1_rag.profile", "_FREE_TEXT_MAX_CATEGORIES"),
    "max_free_text_values_per_column":
        ("sdfb_core.rag.chunking", "MAX_FREE_TEXT_VALUES_PER_COLUMN"),
    "rag_top_k": ("sdfb_core.engines.b1_rag.engine", "_DEFAULT_TOP_K"),
    "embedder_min_free_vram":
        ("sdfb_core.rag.embedding", "_MIN_FREE_VRAM_BYTES"),
    "repeat_share_tolerance":
        ("sdfb_core.contracts.model_adjustment", "REPEAT_SHARE_TOLERANCE"),
    "fk_key_sample_floor":
        ("sdfb_core.engines.pk_capacity", "FK_KEY_SAMPLE_FLOOR"),
    "fk_key_sample_ceiling":
        ("sdfb_core.engines.pk_capacity", "FK_KEY_SAMPLE_CEILING"),
    "fk_key_sample_margin":
        ("sdfb_core.engines.pk_capacity", "FK_KEY_SAMPLE_MARGIN"),
    "max_conditional_values_per_request":
        ("sdfb_beam.cli.run_pipeline", "_MAX_CONDITIONAL_VALUES_PER_REQUEST"),
}


def _resolved(dotted: str, now: object) -> object:
  """What a launch that leaves the key unset holds: `now`, or, for a null
    default, the value the model derives from the other defaults."""
  if now is not None:
    return now
  from sdfb_core.config.model import DEFAULT_CONFIG, value_of  # pylint: disable=import-outside-toplevel  # test-time only
  return value_of(DEFAULT_CONFIG, dotted)


def _typed(argv: list[str], dest: str) -> bool:
  """Whether an argv sets `--dest`, abbreviated as argparse allows."""
  return any(
      arg.startswith("--") and f"--{dest}".startswith(arg.split("=", 1)[0])
      for arg in argv)


_REQUIRED_PREFIX = "the following arguments are required: "

# Values a flag accepts that master's did not, appended to master's own list
# and changing no default: dotted key -> the added values. `vllm_local` is
# the Apple Silicon development client (ADR 0047).
ADDED_CHOICES: dict[str, tuple[str, ...]] = {
    "serving.client_type": ("vllm_local",),
}

# Values master's flag accepted that this one refuses, taken out of master's
# list and changing no default: dotted key -> the removed values. `mlx` was
# the in-process Apple Silicon client, retired for `vllm_local` (ADR 0047).
REMOVED_CHOICES: dict[str, tuple[str, ...]] = {
    "serving.client_type": ("mlx",),
}


def _not_required_any_more(error: str, dest: str) -> str:
  if not error.startswith(_REQUIRED_PREFIX):
    return error
  flags = error[len(_REQUIRED_PREFIX):].split(", ")
  return _REQUIRED_PREFIX + ", ".join(f for f in flags if f != f"--{dest}")


def _apply_to_namespaces(golden: dict[str, Any]) -> dict[str, Any]:
  """An argv that does not type a changed key now holds its new value; the
    missing-required error no longer names a key that is not required."""
  for case, observed in golden.items():
    for dotted, (master, now) in DELIBERATE_CHANGES.items():
      dest = dotted.split(".", 1)[1]
      if "args" not in observed:
        if master == REQUIRED:
          observed["error"] = _not_required_any_more(observed["error"], dest)
        continue
      if master == ABSENT or not _typed(ARGV_CASES[case], dest):
        observed["args"][dest] = _resolved(dotted, now)
  return golden


def _apply_to_parser(golden: dict[str, Any]) -> dict[str, Any]:
  """Each changed flag's default is its new value (a new flag is added,
    its choices left to the model's tests), and none is required."""
  for dotted, (master, now) in DELIBERATE_CHANGES.items():
    dest = dotted.split(".", 1)[1]
    action = golden.setdefault(dest, {
        "choices": None,
        "const": None,
        "nargs": None,
        "required": False
    }) if master == ABSENT else golden[dest]
    action["default"] = _resolved(dotted, now)
    action["required"] = False
  for dotted, removed in REMOVED_CHOICES.items():
    action = golden[dotted.split(".", 1)[1]]
    action["choices"] = [c for c in action["choices"] if c not in removed]
  for dotted, added in ADDED_CHOICES.items():
    action = golden[dotted.split(".", 1)[1]]
    action["choices"] = [*action["choices"], *added]
  return golden


# Pipeline scenarios whose rows moved on purpose with no key to put the old
# rows back: scenario -> the change. Each one's rows at that change are in
# `pipelines_recaptured.json`, captured with `observe_pipelines` (master's
# values and batch seeds), and replace master's in the comparison.
RECAPTURED: dict[str, str] = {
    "b2_library":
        "2026-12-06: b2_library draws numbers and instants through the whole "
        "sorted sample, not 11 deciles (ADR 0049, revised)",
}


def _apply_to_pipelines(golden: dict[str, Any]) -> dict[str, Any]:
  """Each recaptured scenario's rows are the ones captured at its change."""
  recaptured = json.loads(
      (GOLDENS_DIR / "pipelines_recaptured.json").read_text())
  assert set(recaptured) == set(RECAPTURED), set(recaptured) ^ set(RECAPTURED)
  return {**golden, **recaptured}


_APPLY = {
    "namespaces": _apply_to_namespaces,
    "parser": _apply_to_parser,
    "pipelines": _apply_to_pipelines,
}


def raw_golden(name: str) -> dict[str, Any]:
  """A master golden exactly as captured."""
  return json.loads((GOLDENS_DIR / f"{name}.json").read_text())


def master_golden(name: str) -> dict[str, Any]:
  """A master golden with `DELIBERATE_CHANGES` applied, and the pipeline
    golden with its `RECAPTURED` scenarios: what the branch must observe.
    The constants golden holds none of the seven keys and comes back
    unchanged."""
  golden = raw_golden(name)
  apply = _APPLY.get(name)
  return apply(copy.deepcopy(golden)) if apply else golden


def jsonable(value):
  """Plain JSON for any namespace value: tuples → lists, sets sorted."""
  if isinstance(value, (list, tuple)):
    return [jsonable(v) for v in value]
  if isinstance(value, (set, frozenset)):
    return sorted(jsonable(v) for v in value)
  if isinstance(value, dict):
    return {str(k): jsonable(v) for k, v in sorted(value.items())}
  if value is None or isinstance(value, (bool, int, float, str)):
    return value
  return repr(value)


def _error_text(stderr: str) -> str:
  """The argparse message without the program name (pytest vs python)."""
  lines = [line for line in stderr.strip().splitlines() if line]
  return lines[-1].split("error: ", 1)[-1] if lines else ""


def observe_namespaces() -> dict:
  """`parse_args` over the argv matrix, and the error for each bad argv."""
  from sdfb_beam.cli import run_pipeline as rp  # pylint: disable=import-outside-toplevel  # heavy import, test-time only
  out: dict = {}
  for name, argv in ARGV_CASES.items():
    args, beam_argv = rp.parse_args(list(argv))
    out[name] = {
        "args": {
            k: jsonable(v)
            for k, v in sorted(vars(args).items())
            if k not in EXCLUDED_ATTRS
        },
        "beam_argv": list(beam_argv),
    }
  for name, argv in ERROR_CASES.items():
    err = io.StringIO()
    code: object = None
    with contextlib.redirect_stderr(err):
      try:
        rp.parse_args(list(argv))
      except SystemExit as e:
        code = e.code
    out[name] = {"exit": jsonable(code), "error": _error_text(err.getvalue())}
  return out


def observe_parser() -> dict:
  """Master only: every argparse action's default, choices and requiredness."""
  from sdfb_tests.launch_surface import generator_parser  # pylint: disable=import-outside-toplevel  # test-time only
  parser = generator_parser()
  out = {}
  for action in parser._actions:  # pylint: disable=protected-access  # argparse exposes no public action list
    if action.dest == "help":
      continue
    out[action.dest] = {
        "default": jsonable(action.default),
        "choices": jsonable(list(action.choices)) if action.choices else None,
        "required": bool(action.required),
        "nargs": action.nargs,
        "const": jsonable(action.const),
    }
  return out


def observe_constants() -> dict:
  """Master only: the value of every constant this phase promotes."""
  out = {}
  for knob, (module, attr) in sorted(CONSTANT_SOURCES.items()):
    out[knob] = jsonable(getattr(importlib.import_module(module), attr))
  return out


def _normalise(rows: list[dict], drop: tuple[str, ...]) -> list[dict]:
  cleaned = [{k: v for k, v in r.items() if k not in drop} for r in rows]
  return sorted(cleaned, key=lambda r: json.dumps(r, sort_keys=True))


def _read_jsonl(prefix: Path) -> list[dict]:
  rows: list[dict] = []
  for f in sorted(prefix.parent.glob(prefix.name + "*")):
    rows.extend(json.loads(line) for line in f.read_text().splitlines() if line)
  return rows


def _run_single(tmp: Path, engine: str, seed: int, generator_config) -> dict:
  import apache_beam as beam  # pylint: disable=import-outside-toplevel  # test-time only
  from apache_beam.options.pipeline_options import PipelineOptions  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.io.local_sinks import WriteToJsonLines  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.pipeline import PipelineConfig, build_pipeline  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_core.validation import Thresholds  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_tests.fakes import FakeModelClient  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_tests.fixtures import load_ddl, load_reference  # pylint: disable=import-outside-toplevel  # test-time only

  schema, reference = load_ddl("customers"), load_reference("customers")
  config = PipelineConfig(
      table_schema=schema,
      engine_name=engine,
      model_client=FakeModelClient(reference_pool=reference),
      num_rows=30,
      batch_size=10,
      seed=seed,
      run_id=f"parity-{engine}",
      reference_table="proj.ds.customers",
      landing_table="proj.ds.customers_landing",
      identity_columns=("customer_id",),
      thresholds=Thresholds(env="dev", blocker_failure_ratio=0.20),
      fail_on_blocker=False,
      generator_config=generator_config,
  )
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_pipeline(
        p,
        reference_rows=reference,
        config=config,
        landing_sink=WriteToJsonLines(str(tmp / "landing"), num_shards=1),
        dlq_sink=WriteToJsonLines(str(tmp / "dlq"), num_shards=1),
        validation_runs_sink=WriteToJsonLines(str(tmp / "vr"), num_shards=1),
    )
  return {
      "landing":
          _normalise(_read_jsonl(tmp / "landing"), ()),
      "dlq":
          _normalise(_read_jsonl(tmp / "dlq"), ("dlq_inserted_at",)),
      # `status_reason` (ADR 0045, revised 2026-10-31) is a column master
      # never had; a PASSED row's is None, so dropping it compares the rest.
      "validation_runs":
          _normalise(_read_jsonl(tmp / "vr"), ("created_at", "status_reason")),
  }


def _run_relational(tmp: Path, seed: int, generator_config) -> dict:
  import apache_beam as beam  # pylint: disable=import-outside-toplevel  # test-time only
  from apache_beam.options.pipeline_options import PipelineOptions  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.io.local_sinks import WriteToJsonLines  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.pipeline import (  # pylint: disable=import-outside-toplevel  # test-time only
      FkEdgeSpec, PipelineConfig, TableSpec, build_relational_pipeline)
  from sdfb_core.contracts import TableSchema  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_tests.fakes import FakeModelClient  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_tests.fixtures import load_ddl, load_reference  # pylint: disable=import-outside-toplevel  # test-time only

  child_schema = TableSchema.model_validate({
      "table_info": {
          "table_id": "p.src.orders_flat"
      },
      "schema": [
          {
              "name": "ORDER_ID",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name": "CUST_ID",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "AMOUNT",
              "type": "INT64",
              "mode": "REQUIRED"
          },
      ],
  })
  child_reference = [{
      "ORDER_ID": f"ORD{i:05d}",
      "CUST_ID": 900000 + i,
      "AMOUNT": i * 3
  } for i in range(40)]
  parent_schema, parent_reference = load_ddl("customers"), load_reference(
      "customers")
  parent = PipelineConfig(
      table_schema=parent_schema,
      engine_name="b1_rag",
      model_client=FakeModelClient(reference_pool=parent_reference),
      num_rows=50,
      batch_size=25,
      seed=seed,
      run_id="parity-rel-parent",
      landing_table="p.land.customers",
      log_table_prefix="customers",
      identity_columns=("customer_id",),
      generator_config=generator_config)
  child = PipelineConfig(
      table_schema=child_schema,
      engine_name="b1_rag",
      model_client=FakeModelClient(reference_pool=child_reference),
      num_rows=80,
      batch_size=40,
      seed=seed + 1,
      run_id="parity-rel-child",
      landing_table="p.land.orders_flat",
      log_table_prefix="orders_flat",
      generator_config=generator_config)
  specs = [
      TableSpec(
          config=parent,
          reference_rows=parent_reference,
          landing_sink=WriteToJsonLines(str(tmp / "parent"), num_shards=1),
          dlq_sink=WriteToJsonLines(str(tmp / "dlq_parent"), num_shards=1)),
      TableSpec(
          config=child,
          reference_rows=child_reference,
          landing_sink=WriteToJsonLines(str(tmp / "child"), num_shards=1),
          dlq_sink=WriteToJsonLines(str(tmp / "dlq_child"), num_shards=1),
          parent_edges=(FkEdgeSpec(
              child_cols=("CUST_ID",),
              ref_cols=("customer_id",),
              parent_landing="p.land.customers",
              parent_pk=("customer_id",)),)),
  ]
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs)
  return {
      "parent":
          _normalise(_read_jsonl(tmp / "parent"), ()),
      "child":
          _normalise(_read_jsonl(tmp / "child"), ()),
      "dlq_parent":
          _normalise(_read_jsonl(tmp / "dlq_parent"), ("dlq_inserted_at",)),
      "dlq_child":
          _normalise(_read_jsonl(tmp / "dlq_child"), ("dlq_inserted_at",)),
  }


# dotted key -> master's default, for every key whose default has moved
# since and shapes a generated row or a stored cache. The pipeline goldens
# are master's rows,
# so their scenarios run under these values (`masters_config`); every
# cache-shaping key among them is also in `sdfb_core.config.salt.BUILT_UNDER`
# with the same value (tests/unit/config/test_master_goldens.py).
MASTERS_VALUES: dict[str, object] = {
    "generation.row_structure": "independent",
    "generation.min_value_count": 0,
    "free_text.closed_vocabulary_unseen_mass": None,
    # A key since 2026-12-03 (ADR 0049); every release drew b2 this way.
    "generation.b2_backend": "empirical",
    "free_text.pool_max_sequences": None,
    "free_text.code_max_mean_len": 0,
}


def masters_sections(
    extra: dict[str, dict[str, object]] | None = None
) -> dict[str, dict[str, object]]:
  """Master's value for every moved default, as config sections, with
    `extra`'s keys set over them."""
  nested: dict[str, dict[str, object]] = {}
  for dotted, value in MASTERS_VALUES.items():
    section, key = dotted.split(".")
    nested.setdefault(section, {})[key] = value
  for section, keys in (extra or {}).items():
    nested.setdefault(section, {}).update(keys)
  return nested


def masters_config(extra: dict[str, dict[str, object]] | None = None):
  """The default config with master's value for every moved default: the
    config under which every stored cache key is unsuffixed."""
  from sdfb_core.config.model import GeneratorConfig  # pylint: disable=import-outside-toplevel  # test-time only
  return GeneratorConfig.model_validate(masters_sections(extra))


def masters_file(extra: dict[str, dict[str, object]] | None = None) -> str:
  """`masters_sections` as the text of a `--config_uri` file."""
  import yaml  # pylint: disable=import-outside-toplevel  # test-time only
  return yaml.safe_dump({"config_version": 1, **masters_sections(extra)})


def masters_batch_seed(seed: int, batch_id: int) -> int:
  """Master's seed for one batch of a launch with an explicit seed: the sum.

    The pipeline hashes the pair since 2026-12-04
    (`sdfb_core.seeding.derive_seeded_batch_seed`): summed, the launch seeded
    ``s + 1`` replayed the launch seeded ``s`` one batch along. The pipeline
    goldens were captured with the sum, and rows drawn from other seeds
    cannot be derived from them."""
  return seed + batch_id


def observe_pipelines(tmp: Path,
                      *,
                      masters_seeds: bool = True,
                      masters_values: bool = True) -> dict:
  """DirectRunner output of the three parity scenarios (fixed seeds).

    With `masters_seeds` (what the goldens are compared with) each batch is
    drawn from master's seed for it, `masters_batch_seed`; without, from the
    seed the pipeline derives today. The runner executes the DoFns in this
    process, which is what lets the function be swapped for the run.

    With `masters_values` (also what the goldens are compared with) the
    scenarios run under master's value for every default that has moved
    (`masters_config`); without, under today's defaults."""
  from sdfb_core.config.model import DEFAULT_CONFIG  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.dofns import generate  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_beam.dofns.generate import _reset_engine_registry  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_core.engines.b1_rag.engine import clear_free_text_pool_cache  # pylint: disable=import-outside-toplevel  # test-time only
  from sdfb_core.engines.generation_plan import clear_generation_plan_log  # pylint: disable=import-outside-toplevel  # test-time only
  out = {}
  config = masters_config() if masters_values else DEFAULT_CONFIG
  derived = generate.derive_seeded_batch_seed
  if masters_seeds:
    generate.derive_seeded_batch_seed = masters_batch_seed
  try:
    for name, run in (
        ("b1_rag", lambda d: _run_single(d, "b1_rag", 7, config)),
        ("b2_library", lambda d: _run_single(d, "b2_library", 11, config)),
        ("relational", lambda d: _run_relational(d, 13, config)),
    ):
      _reset_engine_registry()
      clear_free_text_pool_cache()
      (tmp / name).mkdir(parents=True, exist_ok=True)
      out[name] = run(tmp / name)
  finally:
    generate.derive_seeded_batch_seed = derived
    # The worker logs each plan (and its relationship card) once per
    # process; leaving these runs' keys behind silences the same plan in
    # the next test that builds the same engine/digest/table.
    clear_generation_plan_log()
  return out
