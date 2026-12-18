#!/usr/bin/env python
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
"""Export the GUI's knob contract: every value IMPORTED from code.

    UV_PROJECT_ENVIRONMENT=.venv-gui uv run python scripts/gui/export_knobs.py
    UV_PROJECT_ENVIRONMENT=.venv-gui uv run python scripts/gui/export_knobs.py --check

Writes `gui/packages/contracts/generated/knobs.json`, which the Synthetic
Platform GUI (ADR 0042) renders as the CONFIG tab's knobs. Nothing here
retypes a number. The generator's knobs are the entries of the setting
catalogue (`sdfb_core/config/catalogue.yaml`, ADR 0043), in its order:

- a settable entry takes its value and its `path:line` from the config model
  (`sdfb_core/config/model.py`) and its config-file key (`config_key`); a
  flag also takes its help text and choices from `run_pipeline.parse_args`'s
  own parser (called with the minimal required flags), its Composer surface
  from the DAG's params and their defaults from the DAG's own helpers
  (`composer/sdfb_batches.py`'s `param_defaults` over generator.yaml and
  `composer/sdfb_env.yaml`, markers raw), and its flex surface from the
  template metadata;
- a fixed or derived entry is read from the code or file that owns it
  (an imported constant, `thresholds.yml`, a Composer DAG param, a function
  the value is derived by).

Every knob carries the catalogue's label, group and unit, the `path:line` of
its definition, found by an AST (or text) search, and the ADRs its catalogue
entry, help text or comment block cites.

Three more sections:

- `annotations`: places where the docs and the code disagree. Each one is
  re-verified on every run against code anchors; an anchor that moved or
  vanished fails the export, so a stale "Docs differ" note cannot ship.
- `measured`: the `MEASURED` blocks of the throughput figure scripts, loaded
  with importlib, with the block header as provenance.
- the EVALUATION channel: the flags of `sdfb-eval plan|run`, read from
  `sdfb_evaluation/cli/main.py` by AST (never imported: the evaluator is a
  standalone project, ADR 0041). Default, choices, help text and line are
  the CLI's own; a listed flag the CLI no longer has fails the export.

Three sibling files, same run:

- `knob_guides.json`: each generator knob's explanation (purpose, what
  raising and lowering it does, tip, formula, sources), rendered from the
  catalogue with the model's defaults filled into its placeholders.
- `relationships.json`: the committed sample relationship models
  (`config/relationships/example_*.yaml`, `*_example.yaml`) parsed by
  `sdfb_core`'s own registry, every edge with its role (driving, implied,
  conditional, independent, external, documented). Real models are
  gitignored and never exported.
- `dlq_rules.json`: every DLQ rule_id with the error_type and stage the
  DoFn envelopes emit (AST scan of `sdfb_beam/dofns`), the pipeline_step
  `dlq.normalize_dlq_record` assigns, and the severity thresholds.yml
  declares.

Each file records `exported_from` (the commit its `path:line` links resolve
at, and any referenced file that had uncommitted edits).

`--check` exits 1 when a fresh export differs from a committed file in a
value, id, anchor token or path; a line number or the export commit may
move, so an unrelated Python edit that shifts a line passes. `--check-strict`
compares line numbers too. The check runs in `.github/workflows/gui.yml`,
not in the Python test suite.

Design: docs/DESIGN.md §8 Configuration; §12 Platform GUI
(ADR 0042, 0043).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import argparse
import ast
import functools
import importlib.util
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import yaml
from sdfb_core.config.catalogue import Entry, load_catalogue, render_text
from sdfb_core.config.model import (DEFAULT_CONFIG, FLAG_KEYS, IDENTITY_KEYS,
                                    REQUIRED_FLAGS, SECTION_TYPES, value_of)

REPO = Path(__file__).resolve().parents[2]
OUT_DIR = REPO / "gui" / "packages" / "contracts" / "generated"
_RELATIONSHIPS = REPO / "config" / "relationships"
_DOFNS = REPO / "packages" / "sdfb-beam" / "src" / "sdfb_beam" / "dofns"
# `path:LINE` anywhere in an export: the tolerant check compares paths only.
_SOURCE_REF = re.compile(r"^(?P<path>[\w./-]+\.(?:py|yml|yaml|json|md)):\d+$")
EVAL_CLI = (
    REPO / "packages" / "sdfb-evaluation" / "src" / "sdfb_evaluation" / "cli" /
    "main.py")
_MODEL = REPO / "packages/sdfb-core/src/sdfb_core/config/model.py"
_COMPOSER = REPO / "composer" / "synthetic_beam_bigquery.py"
_COMPOSER_HELPERS = REPO / "composer" / "sdfb_batches.py"
_COMPOSER_OVERLAY = REPO / "composer" / "sdfb_env.yaml"
_FLEX = REPO / "docker" / "flex_template_metadata.json"
_THRESHOLDS = REPO / "config" / "thresholds.yml"
# Where each staged checkpoint's hub repository, pinned revision and licence
# are recorded: the table the weights are fetched from, once, and the file
# that names the one checkpoint staged another way.
_STAGED_BASES = REPO / "scripts" / "weights" / "nemo_bases.py"
_STAGED_MODELS = REPO / "config" / "models.yml"
_MODEL_CARDS = "https://huggingface.co/"
_MEASURED_SCRIPTS = (
    REPO / "scripts" / "doc" / "make_throughput_figures.py",
    REPO / "scripts" / "doc" / "make_ws5_figures.py",
)
# The minimal flags `parse_args` insists on; their values never reach a knob.
_REQUIRED_ARGV = (
    "--reference_table",
    "project.dataset.source",
    "--landing_table",
    "project.dataset.landing",
    "--dlq_table",
    "project.dataset.dlq",
    "--num_rows",
    "1",
    "--run_id",
    "export-knobs",
    "--model_uri",
    "gs://bucket/synthetic/models/family/model/v1/",
)
# A 15-16 digit run the sensitive-content gate would Luhn-check
# (scripts/dsg/precheck.py `_CARD`). Floats are rounded so none appears.
CARD_LIKE = re.compile(r"(?<![\w-])\d{15,16}(?![\w-])")
_SIGNIFICANT = 10
_ADR = re.compile(r"ADR[ -]?(\d{4})")
_DOC_PATH = re.compile(r"\b(docs/[\w./-]+\.md)\b")
_MEASURED_HEADER = re.compile(r"^# --- (MEASURED.*?)\s*-*$")
_BLOCK_HEADER = re.compile(r"^# --- ")

CHANNELS = (
    ("io", "IO", "Where a launch reads from and writes to."),
    ("launch", "LAUNCH",
     "Which tables a launch generates, how they split into jobs, and its "
     "identity."),
    ("sampling", "SAMPLING",
     "How much of the source the generator reads, and what the profiler "
     "keeps from it."),
    ("generation", "GENERATION",
     "Engine choice and the dials of the bulk sampler."),
    ("free_text", "FREE TEXT",
     "The bounded LLM pool ladder for free-text columns."),
    ("rag", "RAG", "Row documents, value chunks, embedders and retrieval."),
    ("nemo", "NEMO",
     "b5_nemo_safe_synthesizer: NeMo Safe Synthesizer fine-tunes the base "
     "model once per table and the model server writes the rows."),
    ("guardrails", "GUARDRAILS",
     "Mode A gates: uniqueness, the DLQ and the BLOCKER ratio."),
    ("relational", "RELATIONAL",
     "Foreign-key generation across a relationship model."),
    ("serving", "SERVING", "vLLM on the worker and the Dataflow fleet."),
    ("evaluation", "EVALUATION",
     "The standalone evaluator (sdfb-evaluation) and its budgets."),
)

# (flag, unit, label) — the `sdfb-eval plan|run` flags the EVALUATION channel
# shows. Default, choices, help text and line come from the evaluator's CLI.
_EVAL_FLAGS = (
    ("mode", None, "Evaluation mode"),
    ("sample_rows", "rows", "Sample rows per side"),
    ("privacy_sample_rows", "rows", "Privacy sample rows"),
    ("detection_sample_rows", "rows", "Detection sample rows"),
    ("pair_max_columns", "columns", "Pair columns cap"),
    ("row_flags_top_k", "rows", "Flagged rows per check"),
    ("row_flags_source_keys", None, "Flagged source keys"),
    ("max_bytes_billed", "bytes", "BigQuery bytes cap"),
    ("max_shuffle_gb", "GB", "Shuffle budget"),
    ("scope", None, "Evaluation scope"),
    ("allow_contaminated", None, "Allow contaminated scopes"),
)
# How the evaluator's CLI spells two of its flag declarations:
# `_boolean(parser, flag, help)` and a `(flag, default, help)` row.
_BOOLEAN_ARGS = 3
_COUNT_ROW = 3

# ---------------------------------------------------------------- helpers --


def _rel(path: Path) -> str:
  return path.resolve().relative_to(REPO).as_posix()


@functools.cache
def _lines(path: Path) -> tuple[str, ...]:
  return tuple(path.read_text(encoding="utf-8").splitlines())


@functools.cache
def _tree(path: Path) -> ast.Module:
  return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _source(path: Path, line: int) -> str:
  return f"{_rel(path)}:{line}"


def _assign_line(path: Path, name: str) -> int:
  """Line of the module-level assignment that binds `name`."""
  for node in _tree(path).body:
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
      targets = list(node.targets)
    elif isinstance(node, ast.AnnAssign):
      targets = [node.target]
    for target in targets:
      names = target.elts if isinstance(target, ast.Tuple) else [target]
      if any(isinstance(n, ast.Name) and n.id == name for n in names):
        return node.lineno
  raise LookupError(f"{name} is not assigned at module level in {_rel(path)}")


def _class_member_line(path: Path, cls: str, member: str) -> int:
  """Line of `member` (an attribute or a method) in class `cls`."""
  for node in ast.walk(_tree(path)):
    if isinstance(node, ast.ClassDef) and node.name == cls:
      for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(
            item.target, ast.Name) and item.target.id == member:
          return item.lineno
        if isinstance(item, ast.FunctionDef) and item.name == member:
          return item.lineno
  raise LookupError(f"{cls}.{member} not found in {_rel(path)}")


def _def_line(path: Path, name: str) -> int:
  for node in _tree(path).body:
    if isinstance(node, ast.FunctionDef) and node.name == name:
      return node.lineno
  raise LookupError(f"def {name} not found in {_rel(path)}")


def _text_line(path: Path, needle: str, *, after: int = 0) -> int:
  """First line (1-based) at or after `after` that contains `needle`."""
  for number, line in enumerate(_lines(path), start=1):
    if number >= after and needle in line:
      return number
  raise LookupError(f"{needle!r} not found in {_rel(path)}: the code changed; "
                    "re-verify the knob or annotation that anchors on it")


def _comment_above(path: Path, line: int) -> str:
  """The contiguous `#` comment block right above `line`, as one sentence."""
  lines = _lines(path)
  out: list[str] = []
  index = line - 2
  while index >= 0 and lines[index].lstrip().startswith("#"):
    out.append(lines[index].lstrip()[1:].strip())
    index -= 1
  return " ".join(reversed(out)).strip()


def _adrs(*texts: str) -> list[str]:
  found = set()
  for text in texts:
    found.update(_ADR.findall(text or ""))
  return sorted(found)


def _doc_paths(*texts: str) -> list[str]:
  found = set()
  for text in texts:
    for path in _DOC_PATH.findall(text or ""):
      if (REPO / path).is_file():
        found.add(path)
  return sorted(found)


def _round(value: float) -> float:
  if value == 0 or not math.isfinite(value):
    return value
  digits = _SIGNIFICANT - math.floor(math.log10(abs(value))) - 1
  return round(value, max(digits, 0))


def _jsonable(value: Any) -> Any:
  """Tuples → lists, floats rounded (see CARD_LIKE), keys → strings."""
  if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
    return value
  if isinstance(value, float):
    return _round(value)
  if isinstance(value, dict):
    return {str(k): _jsonable(v) for k, v in value.items()}
  if isinstance(value, (list, tuple, frozenset, set)):
    items = sorted(value) if isinstance(value, (set, frozenset)) else value
    return [_jsonable(v) for v in items]
  if hasattr(value, "_asdict"):
    return _jsonable(value._asdict())
  raise TypeError(f"not JSON-serializable: {value!r}")


def _module_file(module) -> Path:
  return Path(module.__file__).resolve()


def _knob(**fields: Any) -> dict[str, Any]:
  """One knob, with the optional keys dropped when empty."""
  base = {
      "id": fields.pop("id"),
      "channel": fields.pop("channel"),
      "group": fields.pop("group"),
      "label": fields.pop("label"),
      "value": _jsonable(fields.pop("value")),
      "unit": fields.pop("unit", None),
      "settable_via": fields.pop("settable_via"),
  }
  config_key = fields.pop("config_key", None)
  if config_key:
    base["config_key"] = config_key
  for key in ("cli_flag", "composer_param", "composer_default", "flex_param",
              "choices", "required", "help", "comment"):
    value = fields.pop(key, None)
    if value not in (None, "", [], False):
      base[key] = _jsonable(value)
  base["source"] = fields.pop("source")
  base["source_token"] = fields.pop("source_token")
  base["related_adrs"] = sorted(set(fields.pop("related_adrs", [])))
  base["docs"] = sorted(set(fields.pop("docs", [])))
  if fields:
    raise TypeError(f"unknown knob fields {sorted(fields)}")
  return base


# ----------------------------------------------------------- CLI surfaces --


@functools.cache
def _cli_actions() -> dict[str, argparse.Action]:
  """`run_pipeline.parse_args`'s argparse actions, by dest."""
  from sdfb_beam.cli import run_pipeline

  parsers: list[argparse.ArgumentParser] = []
  original = argparse.ArgumentParser.parse_known_args

  def spy(self, *args, **kwargs):
    parsers.append(self)
    return original(self, *args, **kwargs)

  with mock.patch.object(argparse.ArgumentParser, "parse_known_args", spy):
    run_pipeline.parse_args(list(_REQUIRED_ARGV))
  return {
      action.dest: action
      for action in parsers[0]._actions  # pylint: disable=protected-access  # argparse keeps its actions private
      if action.option_strings
  }


def _composer_layers():
  """The generation DAG's layers as the repository holds them: sdfb-core's
  generator.yaml and `composer/sdfb_env.yaml` with its deploy markers left
  raw (`{{GPU}}`), read by the DAG's own helpers (ADR 0043)."""
  import shutil
  import tempfile

  from sdfb_core.config.defaults import GENERATOR_YAML

  spec = importlib.util.spec_from_file_location("gui_sdfb_batches",
                                                _COMPOSER_HELPERS)
  helpers = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(helpers)
  with tempfile.TemporaryDirectory(prefix="export_knobs_") as folder:
    shutil.copyfile(GENERATOR_YAML, Path(folder) / helpers.GENERATOR_YAML)
    shutil.copyfile(_COMPOSER_OVERLAY, Path(folder) / helpers.ENV_OVERLAY)
    return helpers, helpers.load_layers(folder)


@functools.cache
def _composer_params() -> dict[str, tuple[str, str]]:
  """DAG param → (its default, generator.yaml's text of the same key, ""
  for a param with no key). Every param the DAG declares (`ast`); each
  default is the DAG's own, `sdfb_batches.param_defaults` (generator.yaml
  overlaid with `sdfb_env.yaml`). Deploy-time markers stay raw."""
  helpers, layers = _composer_layers()
  defaults = helpers.param_defaults(layers)
  yaml_text = {
      key: helpers.cli_text(value) for values in layers.defaults.values()
      for key, value in values.items()
  }
  params: dict[str, tuple[str, str]] = {}
  for node in _tree(_COMPOSER).body:
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and
            isinstance(node.targets[0], ast.Name) and node.targets[0].id
            == "default_dag_params" and isinstance(node.value, ast.Dict)):
      continue
    for key in node.value.keys:
      if isinstance(key, ast.Constant):
        name = str(key.value)
        params[name] = (helpers.cli_text(defaults[name]),
                        yaml_text.get(name, ""))
  return params


# A generation-DAG param only its chained evaluation reads says so first in
# its description. It is no surface of a generator flag, even under a flag's
# name. (`source_dataset` is not one: with tables=all the DAG passes it as
# the generator's io.source_dataset, ADR 0045 D6.)
_EVALUATION_ONLY_PARAM = "Only with run_evaluation"


def _composer_descriptions() -> dict[str, str]:
  """DAG param → its description, as written."""
  out: dict[str, str] = {}
  for node in _tree(_COMPOSER).body:
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and
            isinstance(node.targets[0], ast.Name) and node.targets[0].id
            == "default_dag_params" and isinstance(node.value, ast.Dict)):
      continue
    for key, value in zip(node.value.keys, node.value.values, strict=True):
      if not (isinstance(key, ast.Constant) and isinstance(value, ast.Call)):
        continue
      for keyword in value.keywords:
        if keyword.arg == "description":
          out[str(key.value)] = str(ast.literal_eval(keyword.value))
  return out


def _generation_composer_params() -> dict[str, tuple[str, str]]:
  """`_composer_params`, without the params only the evaluation reads."""
  descriptions = _composer_descriptions()
  return {
      name: param
      for name, param in _composer_params().items()
      if not descriptions.get(name, "").startswith(_EVALUATION_ONLY_PARAM)
  }


@functools.cache
def _flex_params() -> frozenset[str]:
  data = json.loads(_FLEX.read_text(encoding="utf-8"))
  return frozenset(p["name"] for p in data["parameters"])


# ----------------------------------------------------------------- knobs --


def _knob_id(entry: Entry) -> str:
  """`free_text.pool_values_per_call` → `pool_values_per_call`."""
  return entry.key.split(".", 1)[1]


def _place(entry: Entry) -> dict[str, Any]:
  """Where a knob sits and what it is called: all from the catalogue."""
  return {
      "id": _knob_id(entry),
      "channel": entry.key.split(".", 1)[0],
      "group": entry.group,
      "label": entry.label,
      "unit": entry.unit,
  }


def _model_field_line(dotted: str) -> int:
  section, key = dotted.split(".", 1)
  return _class_member_line(_MODEL, SECTION_TYPES[section].__name__, key)


def _settable_knob(entry: Entry, actions: dict[str, argparse.Action],
                   composer: dict[str, tuple[str, str]],
                   flex: frozenset[str]) -> dict[str, Any]:
  """A key of the config model: value and line from the model; a flag also
  gets its help, choices and launch surfaces from argparse, the DAG and the
  flex template. Launch identity is a flag only: a config file may not set
  it, so it has no `config_key`."""
  key = _knob_id(entry)
  line = _model_field_line(entry.key)
  is_flag = key in FLAG_KEYS or key in IDENTITY_KEYS
  action = actions.get(key)
  if is_flag and action is None:
    raise LookupError(f"--{key} is a flag of the config model but not of "
                      "run_pipeline.parse_args: the launcher changed")
  in_file = key not in IDENTITY_KEYS
  via = ["cli"] if is_flag else []
  if is_flag and key in composer:
    via.append("composer")
  if is_flag and key in flex:
    via.append("flex")
  if in_file:
    via.append("config")
  value = None if key in REQUIRED_FLAGS else value_of(DEFAULT_CONFIG, entry.key)
  # The DAG's default where it is not generator.yaml's (a deploy marker the
  # overlay fills, or a value it sets); a null the launcher derives (an
  # unset vllm_dtype) is generator.yaml's own.
  composer_default = None
  if "composer" in via and composer[key][0] != composer[key][1]:
    composer_default = composer[key][0]
  help_text = " ".join((action.help or "").split()) if action else ""
  comment = _comment_above(_MODEL, line)
  return _knob(
      **_place(entry),
      value=value,
      settable_via=via,
      config_key=entry.key if in_file else None,
      cli_flag=f"--{key}" if is_flag else None,
      composer_param=key if "composer" in via else None,
      composer_default=composer_default,
      flex_param=key if "flex" in via else None,
      choices=list(action.choices) if action and action.choices else None,
      required=key in REQUIRED_FLAGS,
      help=help_text,
      comment=comment,
      source=_source(_MODEL, line),
      source_token=key,
      related_adrs=[*_adrs(help_text, comment), *entry.adrs],
      docs=[*_doc_paths(help_text, comment), *entry.docs],
  )


# A knob the catalogue lists as fixed or derived is read from the code or the
# file that owns it; each builder takes its catalogue entry.


def _const_knob(entry: Entry, module, name: str) -> dict[str, Any]:
  """A module constant: value imported, line and comment block from its AST."""
  path = _module_file(module)
  line = _assign_line(path, name)
  comment = _comment_above(path, line)
  return _knob(
      **_place(entry),
      value=getattr(module, name),
      settable_via=["constant"],
      comment=comment,
      source=_source(path, line),
      source_token=name,
      related_adrs=_adrs(comment),
      docs=_doc_paths(comment),
  )


def _profiler_version(entry: Entry) -> dict[str, Any]:
  from sdfb_core.stats import source_stats

  return _const_knob(entry, source_stats, "PROFILER_VERSION")


def _generation_max_retries(entry: Entry) -> dict[str, Any]:
  from sdfb_core.engines import base

  path = _module_file(base)
  fields = base.GenerationConfig.model_fields
  return _knob(
      **_place(entry),
      # pylint: disable-next=unsubscriptable-object  # pydantic's model_fields is a dict
      value=fields["max_retries"].default,
      settable_via=["constant"],
      source=_source(
          path, _class_member_line(path, "GenerationConfig", "max_retries")),
      source_token="max_retries",
  )


def _temperature_ladder(entry: Entry) -> dict[str, Any]:
  from sdfb_core.engines import base

  path = _module_file(base)
  return _knob(
      **_place(entry),
      value=list(base.escalating_temperatures()),
      settable_via=["derived"],
      comment=" ".join((base.escalating_temperatures.__doc__ or "").split()),
      source=_source(path, _def_line(path, "escalating_temperatures")),
      source_token="def escalating_temperatures",
  )


def _sampling_ladder(entry: Entry) -> dict[str, Any]:
  from sdfb_core.engines import base

  path = _module_file(base)
  return _knob(
      **_place(entry),
      value=list(base.escalating_sampling()),
      settable_via=["derived"],
      comment=" ".join((base.escalating_sampling.__doc__ or "").split()),
      source=_source(path, _def_line(path, "escalating_sampling")),
      source_token="def escalating_sampling",
  )


def _hashing_embedder_dim(entry: Entry) -> dict[str, Any]:
  from sdfb_core.rag import embedding

  path = _module_file(embedding)
  return _knob(
      **_place(entry),
      value=embedding.HashingEmbedder().dim,
      settable_via=["constant"],
      source=_source(path,
                     _class_member_line(path, "HashingEmbedder", "__init__")),
      source_token="dim: int = 384",
  )


def _bge_embedder_dim(entry: Entry) -> dict[str, Any]:
  from sdfb_core.rag import embedding

  path = _module_file(embedding)
  return _knob(
      **_place(entry),
      value=embedding.BgeEmbedder("/unused").dim,
      settable_via=["constant"],
      source=_source(
          path,
          _text_line(
              path,
              "dim: int = 384",
              after=_class_member_line(path, "BgeEmbedder", "__init__"))),
      source_token="dim: int = 384",
  )


def _default_embedder_identity(entry: Entry) -> dict[str, Any]:
  from sdfb_core.rag import embedding

  path = _module_file(embedding)
  return _knob(
      **_place(entry),
      value=list(embedding._DEFAULT_EMBEDDER_IDENTITY),  # pylint: disable=protected-access  # shown as-is
      settable_via=["constant"],
      source=_source(path, _assign_line(path, "_DEFAULT_EMBEDDER_IDENTITY")),
      source_token="_DEFAULT_EMBEDDER_IDENTITY",
  )


@functools.cache
def _thresholds() -> dict[str, Any]:
  return yaml.safe_load(_THRESHOLDS.read_text(encoding="utf-8"))


def _blocker_failure_ratio(env: str, entry: Entry) -> dict[str, Any]:
  line = _text_line(
      _THRESHOLDS,
      f"{env}:",
      after=_text_line(_THRESHOLDS, "blocker_failure_ratio:"))
  return _knob(
      **_place(entry),
      value=_thresholds()["defaults"]["blocker_failure_ratio"][env],
      settable_via=["constant"],
      comment="Fraction of records failing any BLOCKER rule before the "
      "Dataflow job is failed (config/thresholds.yml).",
      source=_source(_THRESHOLDS, line),
      source_token=f"{env}:",
  )


def _blocker_rules_declared(entry: Entry) -> dict[str, Any]:
  rules = _thresholds()["rules"]
  return _knob(
      **_place(entry),
      value=sorted(rule for rule, spec in rules.items()
                   if spec.get("severity") == "BLOCKER" and
                   spec.get("scope") != "post_run"),
      settable_via=["constant"],
      source=_source(_THRESHOLDS, _text_line(_THRESHOLDS, "rules:")),
      source_token="rules:",
  )


def _blocker_rule_ids(entry: Entry) -> dict[str, Any]:
  from sdfb_core.validation import summary

  path = _module_file(summary)
  line = _assign_line(path, "BLOCKER_RULE_IDS")
  return _knob(
      **_place(entry),
      value=sorted(summary.BLOCKER_RULE_IDS),
      settable_via=["constant"],
      comment=_comment_above(path, line),
      source=_source(path, line),
      source_token="BLOCKER_RULE_IDS",
  )


_FIXED_BUILDERS: dict[str, Callable[[Entry], dict[str, Any]]] = {
    "profiler_version":
        _profiler_version,
    "generation_max_retries":
        _generation_max_retries,
    "temperature_ladder":
        _temperature_ladder,
    "sampling_ladder":
        _sampling_ladder,
    "hashing_embedder_dim":
        _hashing_embedder_dim,
    "bge_embedder_dim":
        _bge_embedder_dim,
    "default_embedder_identity":
        _default_embedder_identity,
    "blocker_failure_ratio_dev":
        functools.partial(_blocker_failure_ratio, "dev"),
    "blocker_failure_ratio_uat":
        functools.partial(_blocker_failure_ratio, "uat"),
    "blocker_failure_ratio_prd":
        functools.partial(_blocker_failure_ratio, "prd"),
    "blocker_rules_declared":
        _blocker_rules_declared,
    "blocker_rule_ids":
        _blocker_rule_ids,
}


def _generator_knobs() -> list[dict[str, Any]]:
  """Every catalogue entry, in catalogue order, as a knob."""
  entries = load_catalogue().entries.values()
  unbuilt = {_knob_id(e) for e in entries if e.status != "settable"}
  if unbuilt != set(_FIXED_BUILDERS):
    raise LookupError(
        "the catalogue's fixed and derived entries and _FIXED_BUILDERS "
        f"differ: {sorted(unbuilt ^ set(_FIXED_BUILDERS))}")
  actions, composer, flex = (_cli_actions(), _generation_composer_params(),
                             _flex_params())
  knobs = []
  for entry in entries:
    if entry.status == "settable":
      knobs.append(_settable_knob(entry, actions, composer, flex))
      continue
    knob = _FIXED_BUILDERS[_knob_id(entry)](entry)
    knob["related_adrs"] = sorted({*knob["related_adrs"], *entry.adrs})
    knob["docs"] = sorted({*knob["docs"], *entry.docs})
    knobs.append(knob)
  return knobs


def _guide(entry: Entry) -> dict[str, Any]:
  guide: dict[str, Any] = {
      "purpose": render_text(entry.purpose),
      "up": render_text(entry.up),
      "down": render_text(entry.down),
  }
  if entry.tip:
    guide["tip"] = render_text(entry.tip)
  if entry.formula:
    guide["formula"] = render_text(entry.formula)
  if entry.refs:
    guide["refs"] = [{
        k: v for k, v in vars(ref).items() if v not in ("", None)
    } for ref in entry.refs]
  return guide


def build_guides() -> dict[str, Any]:
  """Each generator knob's explanation, from the catalogue (ADR 0043)."""
  return {
      "generated_by": "scripts/gui/export_knobs.py",
      "guides": {
          _knob_id(entry): _guide(entry)
          for entry in load_catalogue().entries.values()
      },
  }


def _eval_cli_flags(
    tree: ast.Module) -> dict[str, tuple[int, dict[str, ast.expr]]]:
  """flag → (line of its own string, its argparse keywords as AST nodes).

  The evaluator's CLI declares a flag in three ways, all read here: an
  `add_argument` call, `_boolean(parser, flag, help)` (a boolean with an
  optional value, default False), and a `(flag, default, help)` row of
  `_COUNT_FLAGS`, which a loop adds.
  """
  found: dict[str, tuple[int, dict[str, ast.expr]]] = {}

  def declare(flag: ast.expr, keywords: dict[str, ast.expr]) -> None:
    if isinstance(flag, ast.Constant) and str(flag.value).startswith("--"):
      found[str(flag.value)[2:]] = (flag.lineno, keywords)

  for node in ast.walk(tree):
    if isinstance(node, ast.Call) and node.args:
      if (isinstance(node.func, ast.Attribute) and
          node.func.attr == "add_argument"):
        declare(node.args[0], {k.arg: k.value for k in node.keywords if k.arg})
      elif (isinstance(node.func, ast.Name) and node.func.id == "_boolean" and
            len(node.args) == _BOOLEAN_ARGS):
        declare(node.args[1], {
            "default": ast.Constant(False),
            "help": node.args[2]
        })
    elif (isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple) and
          any(
              isinstance(target, ast.Name) and target.id == "_COUNT_FLAGS"
              for target in node.targets)):
      for row in node.value.elts:
        if isinstance(row, ast.Tuple) and len(row.elts) == _COUNT_ROW:
          declare(row.elts[0], {"default": row.elts[1], "help": row.elts[2]})
  return found


def _eval_cli_names(tree: ast.Module, cli_path: Path) -> dict[str, Any]:
  """The literal constants a flag of the CLI may name: the module's own and
  those it imports from its package (`from sdfb_evaluation.x import A as B`)."""
  names = _module_constants(tree)
  package = cli_path.resolve().parents[1]
  for node in tree.body:
    if not isinstance(node, ast.ImportFrom) or not node.module:
      continue
    head, _, rest = node.module.partition(".")
    module = package.joinpath(*rest.split(".")).with_suffix(".py")
    if head != package.name or not rest or not module.is_file():
      continue
    constants = _module_constants(_tree(module))
    for alias in node.names:
      if alias.name in constants:
        names[alias.asname or alias.name] = constants[alias.name]
  return names


def _literal(node: ast.expr, names: dict[str, Any]) -> Any:
  """`ast.literal_eval`, which also reads a name in `names` and `*name`
  inside a tuple or a list (`choices=("auto", *SCOPE_MODES)`)."""
  if isinstance(node, ast.Name) and node.id in names:
    return names[node.id]
  if isinstance(node, (ast.Tuple, ast.List)):
    out: list[Any] = []
    for item in node.elts:
      if isinstance(item, ast.Starred):
        out.extend(_literal(item.value, names))
      else:
        out.append(_literal(item, names))
    return out
  return ast.literal_eval(node)


def eval_knobs(cli_path: Path = EVAL_CLI) -> list[dict[str, Any]]:
  """The EVALUATION channel: the evaluator CLI's flags, read by AST."""
  tree = _tree(cli_path)
  flags = _eval_cli_flags(tree)
  names = _eval_cli_names(tree, cli_path)
  try:
    path = _rel(cli_path)
  except ValueError:
    path = cli_path.as_posix()
  out = []
  for name, unit, label in _EVAL_FLAGS:
    if name not in flags:
      raise LookupError(
          f"--{name} is not a flag of {path}: the evaluator changed; "
          "re-verify the EVALUATION channel (_EVAL_FLAGS)")
    line, keywords = flags[name]
    default, choices, help_text = (
        _literal(keywords[key], names) if key in keywords else None
        for key in ("default", "choices", "help"))
    help_text = " ".join(str(help_text or "").split())
    in_flex = name in _flex_params()
    out.append(
        _knob(
            id=f"eval_{name}",
            channel="evaluation",
            group="Evaluator",
            label=label,
            value=default,
            unit=unit,
            settable_via=["cli", "flex"] if in_flex else ["cli"],
            cli_flag=f"--{name}",
            flex_param=name if in_flex else None,
            choices=choices,
            # argparse fills %(default)s in when it prints a help text.
            help=help_text.replace("%(default)s", str(default)),
            source=f"{path}:{line}",
            source_token=f'"--{name}"',
            related_adrs=["0041"],
            docs=["docs/designs/2026-07-07-evaluation-framework-design.md"],
        ))
  return out


# ----------------------------------------------------------- annotations --


def _evidence(path: Path, needle: str, role: str, *, after: int = 0):
  line = _text_line(path, needle, after=after)
  return {"source": _source(path, line), "role": role, "excerpt": needle}


def _annotations() -> list[dict[str, Any]]:
  from sdfb_core.engines import base
  from sdfb_core.engines.b1_rag import _fidelity as b1_fidelity
  from sdfb_core.engines.b1_rag import engine as b1
  from sdfb_core.engines.b2_library import backends as b2_backends
  from sdfb_core.engines.b2_library import engine as b2
  from sdfb_core.engines.b2_library import fidelity as b2_fidelity
  from sdfb_core.engines.b2_library import freetext as b2_freetext
  from sdfb_core.rag import embedding
  from sdfb_core.validation import summary

  b1_fid = _module_file(b1_fidelity)
  out = [{
      "id": "similarity-semantics",
      "title": "similarity means different things in b1 and b2",
      "knobs": ["similarity"],
      "docs_say": "GenerationConfig and the b1 engine docstring: B.1 maps "
                  "similarity to retrieval-neighbourhood tightness and "
                  "sampling variance.",
      "code_does": "b1 uses it only to blend temporal draws (anchored vs "
                   "uniform); numeric and categorical draws and every "
                   "free-text pool ignore it. b2 maps it to a categorical "
                   "sampling temperature 2(1 - s) and an LLM temperature "
                   "1.3 - 1.2 s.",
      "evidence": [
          _evidence(
              _module_file(base),
              "B.1 maps it to a retrieval-vs-perturbation balance", "docs"),
          _evidence(
              _module_file(b1),
              "`similarity` (GenerationConfig) = retrieval-neighborhood tightness +",
              "docs"),
          _evidence(
              b1_fid,
              "blended = similarity * (anchored + jitter) + (1.0 - similarity) * uniform",
              "code"),
          _evidence(
              b1_fid,
              "in-range and novel-by-interpolation; `similarity` is unused here.",
              "code"),
          _evidence(
              _module_file(b1),
              "del similarity  # Unused: pool, routed and expansion draws ignore it.",
              "code"),
          _evidence(
              _module_file(b2), "return round(2.0 * (1.0 - s), 4)", "code"),
          _evidence(
              _module_file(b2_freetext), "return round(1.3 - 1.2 * s, 4)",
              "code"),
      ],
      "related_adrs": ["0013", "0025"],
  }]
  deciles = b2_fidelity._decile_points([float(i) for i in range(100)])  # pylint: disable=protected-access  # verified
  if len(
      deciles
  ) == 11:  # noqa: PLR2004 — the discrepancy holds only while b2 keeps 11 points
    out.append({
        "id": "inverse-cdf-resolution",
        "title": "Inverse-CDF resolution differs by engine",
        "knobs": ["engine", "reference_rows_limit"],
        "docs_say": "Both engines are described as inverse-CDF sampling of "
                    "the source marginal (ADR 0022, ADR 0025).",
        "code_does": "b1 interpolates across the whole sorted reference "
                     "sample (one knot per observed value); b2 interpolates "
                     "across 11 decile points (p0..p100), so b2 cannot "
                     "reproduce any shape inside a decile.",
        "evidence": [
            _evidence(b1_fid, "grid = np.linspace(0.0, 1.0, obs.size)", "code"),
            _evidence(
                _module_file(b2_fidelity),
                "return tuple(ordered[round(i * last / 10)] for i in range(11))",
                "code"),
            _evidence(
                _module_file(b2_backends),
                "draws = np.interp(rng.random(n), grid, np.asarray(p.quantiles))",
                "code"),
        ],
        "related_adrs": ["0022", "0025"],
    })
  embed_path = _module_file(embedding)
  article = REPO / "docs" / "articles" / "04-b1-rag-deep-dive.md"
  out.append({
      "id": "bge-pooling",
      "title": "bge-small is mean-pooled, not CLS-pooled",
      "knobs": ["bge_embedder_dim", "bge_max_length"],
      "docs_say": "The bge-small-en-v1.5 model card pools on the [CLS] token; "
                  "the class docstring calls mean pooling \"the bge recipe\".",
      "code_does": "BgeEmbedder mean-pools the last hidden state over the "
                   "attention mask, then L2-normalizes. Whether [CLS] picks "
                   "better exemplars here is unmeasured.",
      "evidence": [
          _evidence(embed_path, "Mean-pooled, L2-normalized CLS-free", "docs"),
          _evidence(embed_path,
                    "# bge uses mean pooling over the last hidden state.",
                    "code"),
          _evidence(article, "bge was trained for `[CLS]` pooling", "docs"),
      ],
      "links": [{
          "label": "bge-small-en-v1.5 model card",
          "url": "https://huggingface.co/BAAI/bge-small-en-v1.5",
      }],
      "related_adrs": ["0017"],
  })
  if "fk.orphan" not in summary.BLOCKER_RULE_IDS:
    summary_path = _module_file(summary)
    out.append({
        "id": "fk-orphan-not-blocker",
        "title": "fk.orphan is BLOCKER in thresholds.yml but not counted",
        "knobs": ["blocker_rule_ids", "blocker_rules_declared"],
        "docs_say": "config/thresholds.yml declares fk.orphan with severity "
                    "BLOCKER (ADR 0031).",
        "code_does": "BLOCKER_RULE_IDS, the set the run gate counts, omits "
                     "fk.orphan: orphan rows divert to the DLQ but never "
                     "move observed_blocker_ratio.",
        "evidence": [
            _evidence(_THRESHOLDS, "fk.orphan:", "docs"),
            _evidence(
                _THRESHOLDS,
                "severity: BLOCKER",
                "docs",
                after=_text_line(_THRESHOLDS, "fk.orphan:")),
            _evidence(summary_path, "BLOCKER_RULE_IDS = frozenset({", "code"),
        ],
        "related_adrs": ["0031"],
    })
  return out


# -------------------------------------------------------------- measured --


def _load_script(path: Path):
  spec = importlib.util.spec_from_file_location(f"gui_measured_{path.stem}",
                                                path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def _blocks(path: Path) -> list[tuple[str, int, int]]:
  """(header, first line, last line) of each `# --- MEASURED …` block."""
  lines = _lines(path)
  blocks: list[tuple[str, int, int]] = []
  current: tuple[str, int] | None = None
  for number, line in enumerate(lines, start=1):
    starts_def = line.startswith(("def ", "class "))
    if _BLOCK_HEADER.match(line) or starts_def:
      if current:
        blocks.append((current[0], current[1], number - 1))
        current = None
      match = _MEASURED_HEADER.match(line)
      if match:
        current = (match.group(1).rstrip(" -"), number)
    if starts_def and blocks:
      break
  return blocks


def _measured_sources() -> list[dict[str, str]]:
  """Each figure script with its docstring's provenance paragraph."""
  out = []
  for path in _MEASURED_SCRIPTS:
    doc = (ast.get_docstring(_tree(path)) or "").strip().split("\n\n")
    provenance = " ".join((doc[1] if len(doc) > 1 else doc[0]).split())
    out.append({"script": _rel(path), "provenance": provenance})
  return out


def _measured() -> list[dict[str, Any]]:
  out = []
  for path in _MEASURED_SCRIPTS:
    module = _load_script(path)
    blocks = _blocks(path)
    for node in _tree(path).body:
      if not isinstance(node, ast.Assign):
        continue
      names = [
          n.id
          for target in node.targets
          for n in (target.elts if isinstance(target, ast.Tuple) else [target])
          if isinstance(n, ast.Name)
      ]
      header = next((h for h, lo, hi in blocks if lo <= node.lineno <= hi),
                    None)
      for name in names:
        if header is None and not name.endswith("_MEASURED"):
          continue
        line = _lines(path)[node.lineno - 1]
        inline = line.split("#", 1)[1].strip() if "#" in line else ""
        out.append({
            "id": f"{path.stem}.{name}",
            "script": _rel(path),
            "name": name,
            "value": _jsonable(getattr(module, name)),
            "block": header or "MEASURED (named)",
            "comment": inline or _comment_above(path, node.lineno),
            "source": _source(path, node.lineno),
        })
  return out


# ------------------------------------------------------ relationships --


def build_relationships() -> dict[str, Any]:
  """The committed sample models (`example_*.yaml`, `*_example.yaml`), parsed
  by `sdfb_core`'s own registry: tables, keys, every edge with its role."""
  from sdfb_core.contracts.relationships import RelationshipRegistry

  models = []
  paths = sorted(
      p for p in _RELATIONSHIPS.glob("*.yaml")
      if p.name.startswith("example_") or p.stem.endswith("_example"))
  for path in paths:
    registry = RelationshipRegistry.from_sources([
        (_rel(path), path.read_text(encoding="utf-8"))
    ])
    model = registry.models[0]
    tables = []
    for name, relations in model.tables.items():
      roles = registry.edge_roles(name) if relations.enabled else {}
      edges = []
      for edge in relations.fk:
        drawn = registry.widened(name, edge)
        role = "documented" if not edge.enforced else roles.get(drawn, "")
        edges.append({
            "cols": list(edge.cols),
            "ref": edge.ref,
            "ref_cols": list(edge.ref_cols),
            "enforced": edge.enforced,
            "drives": edge.drives,
            "external": edge.external,
            "role": role or ("external" if edge.external else "disabled"),
            "drawn_cols": list(drawn.cols),
            "note": edge.note,
        })
      table: dict[str, Any] = {
          "name": name,
          "pk": list(relations.pk),
          "identity": list(relations.identity),
          "enabled": relations.enabled,
          "note": relations.note,
          "fk": edges,
      }
      # ADR 0045 — only when the model sets them, so a model without them
      # exports exactly as before.
      if relations.source_table is not None:
        table["source_table"] = relations.source_table
      if relations.num_rows is not None:
        table["num_rows"] = relations.num_rows
      tables.append(table)
    order: list[str] = []
    for name in model.tables:
      for table in registry.generation_order(registry.component(name)):
        if table not in order:
          order.append(table)
    models.append({
        "model": model.model,
        "description": model.description,
        "source": _rel(path),
        "sha12": registry.sha12(),
        "generation_order": order,
        "tables": tables,
    })
  return {
      "generated_by": "scripts/gui/export_knobs.py",
      "note": "The committed sample relationship models, parsed by "
              "sdfb_core.contracts.relationships. Real models are gitignored "
              "and never exported.",
      "models": models,
  }


# -------------------------------------------------------------- DLQ rules --


def _module_constants(tree: ast.Module) -> dict[str, Any]:
  out: dict[str, Any] = {}
  for node in tree.body:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(
        node.targets[0], ast.Name):
      try:
        out[node.targets[0].id] = ast.literal_eval(node.value)
      except ValueError:
        continue
  return out


def _dict_entry(node: ast.Dict, key: str) -> ast.expr | None:
  for k, v in zip(node.keys, node.values, strict=True):
    if isinstance(k, ast.Constant) and k.value == key:
      return v
  return None


def _emitted_rules() -> dict[str, dict[str, Any]]:
  """rule_id → (error_type, stage, path:line) from the DLQ envelopes the
  DoFns build (AST; no Beam import). An envelope that spreads a nested
  dict (`**safety`) lends its error_type to the rule_id inside it."""
  found: dict[str, dict[str, Any]] = {}
  for path in sorted(_DOFNS.glob("*.py")):
    tree = _tree(path)
    constants = _module_constants(tree)
    dicts = [n for n in ast.walk(tree) if isinstance(n, ast.Dict)]
    spreads = [
        d for d in dicts if None in d.keys and _dict_entry(d, "error_type")
    ]
    for node in dicts:
      rule = _dict_entry(node, "rule_id")
      if rule is None:
        continue
      if isinstance(rule, ast.Constant) and isinstance(rule.value, str):
        rules = [rule.value]
      else:
        rules = [v for k, v in constants.items() if k.startswith("RULE_")]
      error_node = _dict_entry(node, "error_type")
      stage_node = _dict_entry(node, "stage")
      host = node if error_node is not None else (
          spreads[0] if spreads else None)
      if host is not None:
        error_node = _dict_entry(host, "error_type")
        stage_node = stage_node or _dict_entry(host, "stage")
      for rule_id in rules:
        found.setdefault(
            rule_id, {
                "error_type": getattr(error_node, "value", None),
                "stage": getattr(stage_node, "value", None),
                "emitted_by": _source(path, node.lineno),
            })
  return found


def build_dlq_rules() -> dict[str, Any]:
  """Every DLQ rule: what the code emits (error_type, stage, the step
  `normalize_dlq_record` assigns) and what thresholds.yml declares
  (severity, scope), and whether the BLOCKER gate counts it."""
  from sdfb_core.validation import dlq, summary

  declared = yaml.safe_load(_THRESHOLDS.read_text(encoding="utf-8"))["rules"]
  emitted = _emitted_rules()
  rules = []
  for rule_id in sorted(set(declared) | set(emitted)):
    spec = declared.get(rule_id) or {}
    code = emitted.get(rule_id)
    step = None
    if code:
      step = dlq.normalize_dlq_record(
          {
              "error_type": code["error_type"],
              "rule_id": rule_id
          },
          run_id="export")["pipeline_step"] or None
    rules.append({
        "rule_id": rule_id,
        "emitted": code is not None,
        "error_type": code["error_type"] if code else None,
        "pipeline_step": step,
        "stage": code["stage"] if code else None,
        "emitted_by": code["emitted_by"] if code else None,
        "declared": rule_id in declared,
        "severity": spec.get("severity"),
        "dimension": spec.get("dimension"),
        "scope": spec.get("scope", "in_dag") if rule_id in declared else None,
        "counted_in_blocker_gate": rule_id in summary.BLOCKER_RULE_IDS,
    })
  return {
      "generated_by": "scripts/gui/export_knobs.py",
      "note": "rule_id → what the pipeline code emits (sdfb_beam/dofns, "
              "sdfb_core/validation/dlq.py) and what config/thresholds.yml "
              "declares. post_run rules are scored offline, never DLQ'd.",
      "rules": rules,
  }


# ------------------------------------------------------------------ main --


def _exported_from(docs: Sequence[dict[str, Any]]) -> dict[str, Any]:
  """The commit the `path:LINE` references resolve at, and any referenced
  file with uncommitted changes (links then point one edit behind)."""
  paths = sorted({
      m.group("path") for doc in docs for m in (_SOURCE_REF.match(v)
                                                for v in _strings(doc)) if m
  })
  try:
    commit = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True).stdout.strip()
    status = subprocess.run(
        ["git", "-C",
         str(REPO), "status", "--porcelain", "--", *paths],
        capture_output=True,
        text=True,
        check=True).stdout
    dirty = sorted(line[3:] for line in status.splitlines() if line.strip())
  except (OSError, subprocess.CalledProcessError):
    commit, dirty = None, []
  return {"commit": commit, "dirty": dirty}


def _strings(value: Any):
  if isinstance(value, str):
    yield value
  elif isinstance(value, dict):
    for v in value.values():
      yield from _strings(v)
  elif isinstance(value, list):
    for v in value:
      yield from _strings(v)


def _tolerant(value: Any) -> Any:
  """The export without line numbers and provenance: what `--check` compares."""
  if isinstance(value, str):
    match = _SOURCE_REF.match(value)
    return match.group("path") if match else value
  if isinstance(value, dict):
    return {k: _tolerant(v) for k, v in value.items() if k != "exported_from"}
  if isinstance(value, list):
    return [_tolerant(v) for v in value]
  return value


def build() -> dict[str, Any]:
  knobs = [*_generator_knobs(), *eval_knobs()]
  return {
      "generated_by":
          "scripts/gui/export_knobs.py",
      "note":
          "Generated; do not edit. Re-run the exporter (see its docstring).",
      "channels": [{
          "id": cid,
          "label": label,
          "description": description,
      } for cid, label, description in CHANNELS],
      "knobs":
          knobs,
      "annotations":
          _annotations(),
      "measured_sources":
          _measured_sources(),
      "measured":
          _measured(),
  }


def _staged_bases() -> dict[str, Any]:
  """`scripts/weights/nemo_bases.py`'s table, by registry key. The module is
  registered while it loads: its dataclass is declared with postponed
  annotations, which are resolved through `sys.modules`."""
  name = "gui_export_nemo_bases"
  spec = importlib.util.spec_from_file_location(name, _STAGED_BASES)
  module = importlib.util.module_from_spec(spec)
  sys.modules[name] = module
  try:
    spec.loader.exec_module(module)
  finally:
    sys.modules.pop(name, None)
  return {base.key: base for base in module.CANDIDATES}


def build_models() -> dict[str, Any]:
  """The served models and GPU profiles of the compatibility registry (ADR
  0055), for the GUI's model card: each staged checkpoint with the hub
  repository, pinned revision and licence its weights were fetched from.

  Nothing is typed here. The serving facts are `registry.yaml`'s; the hub
  repository, revision and licence are the staging table's
  (`scripts/weights/nemo_bases.py`), or `config/models.yml`'s for the
  checkpoint that table does not hold. The link is the checkpoint's own card:
  a page to read, never a place the pipeline downloads from at run time."""
  from sdfb_core.compatibility.registry import registry

  loaded = registry()
  bases = _staged_bases()
  listed = yaml.safe_load(_STAGED_MODELS.read_text(encoding="utf-8"))["models"]
  models = []
  for key, model in loaded.models.items():
    base = bases.get(key)
    entry = listed.get(key) or {}
    hub = base.hf_repo if base is not None else entry.get("hf_repo")
    models.append({
        "id": key,
        "path": model.path,
        "family": model.family,
        "context": model.context,
        "dtype": model.dtype,
        "weights_gb": model.weights_gb,
        "load_gib": model.load_gib,
        "kv_bytes_per_token": model.kv_bytes_per_token,
        "hub_repo": hub,
        "revision": base.revision if base is not None else None,
        "licence": base.licence if base is not None else entry.get("license"),
        "card_url": f"{_MODEL_CARDS}{hub}" if hub else None,
        "known": base.known if base is not None else entry.get("description"),
    })
  return {
      "generated_by": "scripts/gui/export_knobs.py",
      "note": "Generated; do not edit. The compatibility registry "
              "(sdfb_core/compatibility/registry.yaml, ADR 0055) with each "
              "checkpoint's hub repository, revision and licence "
              "(scripts/weights/nemo_bases.py, config/models.yml).",
      "gpus": [{
          "id": name,
          "machine_type": gpu.machine_type,
          "accelerator": gpu.accelerator,
          "memory_gib": gpu.memory_gib,
          "compute_capability": gpu.compute_capability,
          "dtype": gpu.dtype,
          "cost_rank": gpu.cost_rank,
      } for name, gpu in loaded.gpus.items()],
      "families": [{
          "name": family.name,
          "match": family.match,
          "nemo": family.nemo,
          "float16": family.float16,
          "evidence": family.evidence,
      } for family in loaded.families],
      "models": models,
  }


def build_all() -> dict[str, dict[str, Any]]:
  """Every file this exporter owns, keyed by name; `exported_from` stamped."""
  docs = {
      "knobs.json": build(),
      "knob_guides.json": build_guides(),
      "relationships.json": build_relationships(),
      "dlq_rules.json": build_dlq_rules(),
      "models.json": build_models(),
  }
  provenance = _exported_from(list(docs.values()))
  for doc in docs.values():
    doc["exported_from"] = provenance
  return docs


def render(doc: dict[str, Any]) -> str:
  return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  mode = parser.add_mutually_exclusive_group()
  mode.add_argument(
      "--check",
      action="store_true",
      help="exit 1 when a value, id, anchor token or path differs from a "
      "fresh export (line numbers and the export commit may move)")
  mode.add_argument(
      "--check-strict",
      action="store_true",
      help="exit 1 on any difference, line numbers included")
  parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
  args = parser.parse_args(argv)
  drift = []
  for name, doc in build_all().items():
    text = render(doc)
    if CARD_LIKE.search(text):
      print(
          f"{name} would carry a card-number-shaped digit run", file=sys.stderr)
      return 1
    path = args.out_dir / name
    if args.check or args.check_strict:
      current = (
          json.loads(path.read_text(
              encoding="utf-8")) if path.is_file() else None)
      fresh = json.loads(text)
      if args.check_strict:
        same = current is not None and {
            k: v for k, v in current.items() if k != "exported_from"
        } == {
            k: v for k, v in fresh.items() if k != "exported_from"
        }
      else:
        same = current is not None and _tolerant(current) == _tolerant(fresh)
      if not same:
        drift.append(path)
      continue
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
  for path in drift:
    print(
        f"{path}: drift — re-run scripts/gui/export_knobs.py", file=sys.stderr)
  return 1 if drift else 0


if __name__ == "__main__":
  sys.exit(main())
