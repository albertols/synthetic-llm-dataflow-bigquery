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
"""The generator behaves exactly as on master (spec AC-A1-1), but for the
seven deliberate changes `config_parity.DELIBERATE_CHANGES` lists, for
the seed of a batch in a launch with an explicit seed, and for the pipeline
scenarios `config_parity.RECAPTURED` names.

The goldens are master's and never edited: each comparison applies the
tables to the golden first, and the pipeline scenarios run with master's
batch seeds (`config_parity.masters_batch_seed`).

Design: docs/DESIGN.md §3 Serving
(ADR 0047).
"""
from __future__ import annotations

import pytest
from sdfb_core import seeding
from sdfb_core.config import salt
from sdfb_core.config.catalogue import load_catalogue
from sdfb_core.config.model import (CONSTANT_KEYS, DEFAULT_CONFIG,
                                    DEFAULT_VALUES, value_of)
from sdfb_tests import config_parity as cp

_SEVEN = {
    "generation.num_rows", "rag.build_rag_layer", "free_text.build_pool_layer",
    "serving.vllm_dtype", "serving.gpu", "serving.sdk_containers",
    "serving.launcher_machine_type"
}


def test_master_goldens_differ_only_by_deliberate_changes():
  assert set(cp.DELIBERATE_CHANGES) == _SEVEN
  assert cp.observe_namespaces() == cp.master_golden("namespaces")
  constants = cp.master_golden("constants")
  assert {
      knob:
          cp.jsonable(
              value_of(DEFAULT_CONFIG,
                       next(k
                            for k in CONSTANT_KEYS
                            if k.endswith(f".{knob}")))) for knob in constants
  } == constants


def test_every_deliberate_change_is_the_yaml_default_and_changes_a_golden():
  for dotted, (master, now) in cp.DELIBERATE_CHANGES.items():
    section, key = dotted.split(".", 1)
    assert DEFAULT_VALUES[section][key] == now, dotted
    assert master != now, dotted
  assert cp.master_golden("namespaces") != cp.raw_golden("namespaces")
  assert cp.master_golden("parser") != cp.raw_golden("parser")


def test_choices_change_only_as_declared_and_move_no_default():
  """ADR 0047: a value added since master is appended to master's own
    choices, a retired one is taken out of them, and neither moves a
    default. A value cannot be both, and the default is never retired."""
  raw, now = cp.raw_golden("parser"), cp.master_golden("parser")
  assert set(cp.ADDED_CHOICES) == {"serving.client_type"}
  assert set(cp.REMOVED_CHOICES) == {"serving.client_type"}
  for dotted in set(cp.ADDED_CHOICES) | set(cp.REMOVED_CHOICES):
    dest = dotted.split(".", 1)[1]
    added = cp.ADDED_CHOICES.get(dotted, ())
    removed = cp.REMOVED_CHOICES.get(dotted, ())
    assert dotted not in cp.DELIBERATE_CHANGES
    assert not set(added) & set(raw[dest]["choices"])
    assert set(removed) <= set(raw[dest]["choices"])
    assert raw[dest]["default"] not in removed
    assert now[dest]["choices"] == [
        *(c for c in raw[dest]["choices"] if c not in removed), *added
    ]
    assert now[dest]["default"] == raw[dest]["default"]


def test_the_changes_touch_no_constant_golden_and_only_recaptured_rows():
  assert cp.master_golden("constants") == cp.raw_golden("constants")
  now, raw = cp.master_golden("pipelines"), cp.raw_golden("pipelines")
  assert set(now) == set(raw)
  assert {scenario for scenario in raw if now[scenario] != raw[scenario]
         } == set(cp.RECAPTURED) == {"b2_library"}


def test_a_recaptured_scenario_moved_its_drawn_values_and_nothing_else():
  """As many rows in every sink, the same columns, the same DLQ and
    `validation_runs` rows; other landed values. Of the customers table only
    `lifetime_value` is a number b2 draws through its sorted sample."""
  now, raw = cp.master_golden("pipelines"), cp.raw_golden("pipelines")
  for scenario in cp.RECAPTURED:
    assert set(now[scenario]) == set(raw[scenario])
    for sink, rows in raw[scenario].items():
      got = now[scenario][sink]
      assert len(got) == len(rows), (scenario, sink)
      if sink != "landing":
        assert got == rows, (scenario, sink)
        continue
      assert {tuple(sorted(row)) for row in got
             } == {tuple(sorted(row)) for row in rows}
      moved = {
          column for column in rows[0]
          if sorted(map(str, (r[column] for r in got
                             ))) != sorted(map(str, (r[column] for r in rows)))
      }
      assert moved == {"lifetime_value"}, moved


def test_constants_golden_is_complete():
  assert set(cp.raw_golden("constants")) == set(cp.CONSTANT_SOURCES)


@pytest.mark.slow
def test_pipelines_match_master(tmp_path):
  """With master's batch seeds the pipeline lands master's rows (a
    recaptured scenario's, the rows captured at its change): the seed
    of a batch is the only thing that differs."""
  assert cp.observe_pipelines(tmp_path) == cp.master_golden("pipelines")


def test_the_hashed_batch_seeds_move_the_draws_and_nothing_else(tmp_path):
  """Without master's seeds: as many rows in every sink, the same columns,
    the same DLQ and `validation_runs` rows, every child on a landed parent,
    and other values (the seeds are other seeds)."""
  golden = cp.master_golden("pipelines")
  now = cp.observe_pipelines(tmp_path, masters_seeds=False)
  drawn = {("b1_rag", "landing"), ("b2_library", "landing"),
           ("relational", "parent"), ("relational", "child")}
  assert {
      scenario: set(sinks) for scenario, sinks in now.items()
  } == {
      scenario: set(sinks) for scenario, sinks in golden.items()
  }
  for scenario, sinks in golden.items():
    for sink, rows in sinks.items():
      got = now[scenario][sink]
      assert len(got) == len(rows), (scenario, sink)
      if (scenario, sink) in drawn:
        assert {tuple(sorted(row)) for row in got
               } == {tuple(sorted(row)) for row in rows}, (scenario, sink)
        assert got != rows, (scenario, sink)
      else:
        assert got == rows, (scenario, sink)
  parents = {row["customer_id"] for row in now["relational"]["parent"]}
  assert len(parents) == len(now["relational"]["parent"])
  assert all(row["CUST_ID"] in parents for row in now["relational"]["child"])


@pytest.mark.slow
def test_the_moved_defaults_move_b1_rows_and_no_others(tmp_path):
  """Today's defaults against master's rows, master's batch seeds kept:
    `b1_rag` now draws the columns of a row together, so its rows and the
    relational launch's (two b1 tables) are other rows of the same shape;
    `b2_library` now defaults to the copula, which the customers fixture's
    ten reference rows are too few to fit (it draws as `empirical` and says
    so), so it lands its golden rows.

    As many rows are generated. One that repeats an earlier row whole is
    rejected, as ever, and a three-column table whose columns are functions
    of each other now yields one."""
  golden = cp.master_golden("pipelines")
  now = cp.observe_pipelines(tmp_path, masters_values=False)
  assert now["b2_library"] == golden["b2_library"]
  for scenario, sink, dlq in (("b1_rag", "landing",
                               "dlq"), ("relational", "parent", "dlq_parent"),
                              ("relational", "child", "dlq_child")):
    got, rows = now[scenario][sink], golden[scenario][sink]
    rejected = now[scenario][dlq]
    assert len(got) + len(rejected) == len(rows) + len(golden[scenario][dlq])
    assert {
        row["rule_id"] for row in rejected
    } <= {"row.duplicate"} | {row["rule_id"] for row in golden[scenario][dlq]}
    assert {tuple(sorted(row)) for row in got
           } == {tuple(sorted(row)) for row in rows}, (scenario, sink)
    assert got != rows, (scenario, sink)


def test_every_moved_default_is_declared_once_and_the_same_everywhere():
  """`MASTERS_VALUES` holds master's value of a default that has moved, and
    nothing else; a cache-shaping key whose default moved keeps its stored
    rows apart under the same value (`salt.BUILT_UNDER`)."""
  masters, now = cp.masters_config(), DEFAULT_CONFIG
  for dotted, value in cp.MASTERS_VALUES.items():
    assert value_of(masters, dotted) == value
    assert value_of(now, dotted) != value, f"{dotted} is still the default"
  shaping = {
      dotted for keys in load_catalogue().caches_shaped_by.values()
      for dotted in keys
  }
  moved_and_shaping = {
      dotted: value
      for dotted, value in cp.MASTERS_VALUES.items()
      if dotted in shaping
  }
  assert moved_and_shaping == salt.BUILT_UNDER


def test_masters_batch_seed_is_the_sum_the_pipeline_no_longer_uses():
  assert cp.masters_batch_seed(7, 2) == 9
  assert seeding.derive_seeded_batch_seed(7, 2) != 9
