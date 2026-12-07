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
"""`generation.b2_backend` is the copula by default, and a flag, a DAG
parameter and a template parameter (ADR 0049, revised 2026-12-06).

`empirical`, every release before, is the way back on every surface:
`--b2_backend=empirical`, the DAG param, or a config file. The key shapes no
stored cache, so it has no salt entry.

Design: docs/DESIGN.md §2 Engines
(ADR 0049).
"""
from __future__ import annotations

import json
import re
import typing
from pathlib import Path

import pytest
from sdfb_beam.cli import run_pipeline as rp
from sdfb_core.config import salt
from sdfb_core.config.catalogue import load_catalogue
from sdfb_core.config.model import (DEFAULT_CONFIG, FLAG_KEYS, B2Backend,
                                    GeneratorConfig)
from sdfb_core.config.resolve import parse_config_text, resolve
from sdfb_tests import config_parity as cp

_REPO = Path(__file__).resolve().parents[5]
_METADATA = _REPO / "docker" / "flex_template_metadata.json"


def test_the_copula_is_the_default_and_empirical_was():
  assert DEFAULT_CONFIG.generation.b2_backend == "copula"
  assert cp.MASTERS_VALUES["generation.b2_backend"] == "empirical"


def test_the_key_is_a_flag_with_every_value_the_file_accepts():
  assert FLAG_KEYS["b2_backend"] == "generation.b2_backend"
  args, _ = rp.parse_args([*cp.ARGV_BASE, "--b2_backend=empirical"])
  assert args.b2_backend == "empirical"
  assert args.config_resolution.config.generation.b2_backend == "empirical"
  for value in typing.get_args(B2Backend):
    args, _ = rp.parse_args([*cp.ARGV_BASE, f"--b2_backend={value}"])
    assert args.b2_backend == value
  with pytest.raises(SystemExit):
    rp.parse_args([*cp.ARGV_BASE, "--b2_backend=sdgx_gaussian"])


@pytest.mark.parametrize("case", sorted(cp.ARGV_CASES))
def test_master_argv_leaves_the_backend_at_its_default(case):
  """What the namespace golden does not compare (NEW_FLAG_ATTRS), pinned
    here: none of master's argv names the flag, so each holds the default."""
  args, _ = rp.parse_args(list(cp.ARGV_CASES[case]))
  assert {
      k: getattr(args, k) for k in cp.NEW_FLAG_ATTRS
  } == {
      "b2_backend": "copula"
  }


def test_a_file_wins_over_the_flag():
  values = parse_config_text(
      "config_version: 1\ngeneration:\n  b2_backend: empirical\n",
      source="f.yaml")
  typed = {"b2_backend": "sdgx_ctgan"}
  assert resolve(typed, values).config.generation.b2_backend == "empirical"


def test_the_backend_shapes_no_stored_cache():
  shaping = {
      dotted for keys in load_catalogue().caches_shaped_by.values()
      for dotted in keys
  }
  assert "generation.b2_backend" not in shaping
  assert "generation.b2_backend" not in salt.BUILT_UNDER
  empirical = GeneratorConfig.model_validate(
      {"generation": {
          "b2_backend": "empirical"
      }})
  for cache in load_catalogue().caches_shaped_by:
    assert salt.settings_salt(empirical, cache) == salt.settings_salt(
        DEFAULT_CONFIG, cache)


def test_the_template_accepts_every_value_the_flag_does():
  metadata = {
      p["name"]: p
      for p in json.loads(_METADATA.read_text(encoding="utf-8"))["parameters"]
  }
  (pattern,) = metadata["b2_backend"]["regexes"]
  for value in typing.get_args(B2Backend):
    assert re.fullmatch(pattern, value), value
  assert re.fullmatch(pattern, "")
  assert not re.fullmatch(pattern, "sdgx_gaussian")
