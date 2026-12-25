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
"""The local stack's text scenarios and its pool-request probe.

`scripts/local/text_scenarios.py` and `scripts/local/pool_ladder.py`, with no
emulator, no model and no download. What is pinned:

  - a scenario is real rows of a public table, the same ones every time
  - its column descriptions are what a launch parses: every marked one
    yields a constraint, and the route each asks for is the one named
  - the descriptions are provisioned on the LANDING table, empty, because
    that is the only place a launch reads its steering from
  - the probe reads rounds, values asked and yield off a launch log, peaks
    and growth off the model server's metrics, and variety off the pool

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pyarrow as pa
import pytest
from sdfb_core.contracts.prompt_constraint import (
    parse_llm_prompt_constraint,
    parse_prompt_constraint,
)
from sdfb_core.observability import format_milestone
from sdfb_core.rag.embedding import HashingEmbedder

_LOCAL = Path(__file__).resolve().parents[5] / "scripts" / "local"
_PRODUCTS = 40
_USERS = 60


def _load(name: str):
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture(scope="module")
def text():
  return _load("text_scenarios")


@pytest.fixture(scope="module")
def ladder():
  return _load("pool_ladder")


@pytest.fixture(scope="module")
def tables(text):
  """Two small tables with the public tables' columns."""

  def rows(columns, count):
    return pa.table({
        name: [f"{name}-{i}" for i in range(count)] if name != "id" else list(
            range(count, 0, -1)) for name in columns
    })

  return {
      "products": rows(text.SCENARIOS["catalog"].descriptions, _PRODUCTS),
      "users": rows(text.SCENARIOS["people"].descriptions, _USERS),
  }


def test_a_scenario_is_real_rows_and_the_same_ones_every_time(text, tables):
  whole = text.build("catalog", tables)
  assert whole.num_rows == _PRODUCTS
  assert whole.column("id").to_pylist() == sorted(
      tables["products"].column("id").to_pylist())
  some = text.build("people", tables, rows=25)
  again = text.build("people", tables, rows=25)
  assert some.num_rows == 25 and some.equals(again)
  assert set(some.column("id").to_pylist()) <= set(
      tables["users"].column("id").to_pylist())
  # Asked for more than there is: every row, never an invented one.
  assert text.build("people", tables, rows=10_000).num_rows == _USERS


@pytest.mark.parametrize("name", ["catalog", "people"])
def test_every_marked_description_is_a_constraint_a_launch_parses(text, name):
  marked = text.constrained(name)
  assert marked
  for column, description in text.SCENARIOS[name].descriptions.items():
    clause = parse_llm_prompt_constraint(description, column=column)
    assert bool(clause) == (column in marked), column
    if column in marked:
      parsed = parse_prompt_constraint(description, column=column)
      assert parsed is not None
      assert parsed.route == marked[column].get("route", "auto")
      # A prose description comes first: the marker never stands alone.
      assert not description.startswith("{")


def test_the_scenarios_send_text_to_the_model_and_to_the_router(text):
  """One column for the model in `catalog`, four in `people` (one ladder
    each, at once), and in both a column whose pattern the router samples
    without the model."""
  routes = {
      name: {
          column: constraint.get("route", "auto")
          for column, constraint in text.constrained(name).items()
      } for name in text.SCENARIOS
  }
  assert routes["catalog"] == {"name": "llm", "sku": "auto"}
  assert routes["people"] == {
      "first_name": "llm",
      "last_name": "llm",
      "street_address": "llm",
      "city": "llm",
      "email": "auto",
  }
  for name in text.SCENARIOS:
    for column, constraint in text.constrained(name).items():
      assert ("pattern" in constraint) == (constraint.get("route")
                                           != "llm"), (name, column)


def test_the_landing_schema_describes_every_column(text, tables):
  table = text.build("catalog", tables)
  fields = text.schema("catalog", table)
  assert [f["name"] for f in fields] == table.column_names
  assert all(f["description"] and f["mode"] == "NULLABLE" for f in fields)
  assert "llm_prompt_constraint" in next(
      f["description"] for f in fields if f["name"] == "name")


class _Client:
  """The three calls `provision_landing` makes."""
  project = "p"

  def __init__(self, existing=()):
    self.tables = {name: None for name in existing}
    self.deleted = []

  def list_tables(self, dataset):
    del dataset
    return [type("T", (), {"table_id": name}) for name in self.tables]

  def delete_table(self, fqn):
    self.deleted.append(fqn)
    del self.tables[fqn.rsplit(".", 1)[-1]]

  def create_table(self, table):
    self.tables[table.table_id] = table


def test_the_descriptions_are_provisioned_on_the_landing_table(text, tables):
  """A launch reads its steering from the landing table and strips the
    source's: left to `create_if_not_exists`, the first launch creates the
    landing table with no description and no constraint is ever found."""
  seed = _load("seed_emulators")
  assert seed.LANDING_FOR[text.SOURCE_DATASET] == text.LANDING_DATASET
  fields = text.schema("catalog", text.build("catalog", tables))
  client = _Client()
  assert seed.provision_landing(client, text.LANDING_DATASET, "catalog", fields)
  created = client.tables["catalog"]
  assert created.num_rows is None  # nothing was loaded: the table is empty
  by_name = {field.name: field.description for field in created.schema}
  assert "llm_prompt_constraint" in by_name["name"]
  # Provisioned once: a second seed leaves the table and what landed in it.
  assert not seed.provision_landing(client, text.LANDING_DATASET, "catalog",
                                    fields)
  assert seed.provision_landing(
      client, text.LANDING_DATASET, "catalog", fields, replace=True)
  assert client.deleted == [f"p.{text.LANDING_DATASET}.catalog"]


def test_a_skew_scenario_gets_a_described_landing_table_too(monkeypatch):
  """The taxi sources were described from the start, and no launch ever saw
    it: the landing table was the one the first launch created."""
  seed = _load("seed_emulators")
  scenarios = seed.skew_scenarios
  table = pa.table({"vendor_id": ["1"], "passenger_count": [2]})
  calls = []
  monkeypatch.setattr(scenarios, "fetch", lambda: None)
  monkeypatch.setattr(scenarios, "read", lambda: table)
  monkeypatch.setattr(scenarios, "build", lambda name, base, rows: base)
  monkeypatch.setattr(seed, "ensure_dataset", lambda *_: None)
  monkeypatch.setattr(
      seed, "load_table", lambda *args, **kwargs: calls.append(
          ("load", args[2], args[3])))
  monkeypatch.setattr(
      seed, "provision_landing",
      lambda client, dataset, name, fields, replace: calls.append(
          ("provision", dataset, name, fields)))
  seed.seed_scenarios(None, None, ("trips",))
  assert calls[0] == ("load", scenarios.SOURCE_DATASET, "trips")
  kind, dataset, name, fields = calls[1]
  assert (kind, dataset, name) == ("provision", scenarios.LANDING_DATASET,
                                   "trips")
  described = {field["name"]: field.get("description") for field in fields}
  assert described["vendor_id"] == scenarios.DESCRIPTIONS["vendor_id"]


def test_a_fresh_loop_run_seeds_a_text_scenario(text, monkeypatch, tmp_path):
  loop = _load("loop")
  steps = []
  monkeypatch.setattr(
      loop, "_step", lambda name, argv, *_, **__: steps.append(
          (name, argv)) or 1.0)
  loop.fresh_stack(text.SOURCE_DATASET, "people", tmp_path / "reset.log")
  assert [name for name, _ in steps] == ["reset", "seed"]
  assert steps[1][1][-2:] == ["--text", "people"]


def _log(*lines):
  return "\n".join(
      f"2026-12-04 02:00:00 [INFO] sdfb.milestone - {line}" for line in lines)


def test_the_probe_reads_a_pool_build_off_the_launch_log(ladder):
  log = _log(
      format_milestone(
          "freetext_pool_shape_topup",
          column="name",
          added=166,
          attempts=8,
          pool_size=512,
          target=512),
      format_milestone(
          "freetext_pool_built",
          column="name",
          pool_size=512,
          target=512,
          format_rejected=242,
          pattern_guided=False,
          seconds=832.8,
          rounds=8,
          lists=4,
          asked=1024,
          parsed=1010,
          llm_values=346,
          copies=3,
          echoes=1,
          **{"yield": 0.338}),
      format_milestone(
          "freetext_pool_built",
          column="city",
          pool_size=64,
          target=64,
          format_rejected=0,
          pattern_guided=False,
          seconds=20.0,
          rounds=1,
          lists=4,
          asked=128,
          parsed=128,
          llm_values=64,
          copies=0,
          echoes=0,
          **{"yield": 0.5}),
      "a line that is not a milestone",
  )
  built = ladder.pool_builds(log)
  assert set(built) == {"name", "city"}
  assert built["name"]["rounds"] == 8 and built["name"]["asked"] == 1024
  assert built["name"]["yield"] == pytest.approx(0.338)
  assert built["name"]["shape_topup"] == 166
  assert "shape_topup" not in built["city"]
  assert "pattern_guided" not in built["name"]


_EXPOSITION = """\
# HELP vllm:kv_cache_usage_perc KV-cache usage. 1 means 100 percent usage.
vllm:kv_cache_usage_perc{engine="0",model_name="m"} 0.25
vllm:num_requests_waiting{engine="0",model_name="m"} 2.0
vllm:num_requests_waiting_by_reason{engine="0",reason="capacity"} 2.0
vllm:num_requests_running{engine="0",model_name="m"} 4.0
vllm:num_preemptions_total{engine="0",model_name="m"} 1.0
vllm:generation_tokens_total{engine="0",model_name="m"} 100.0
vllm:generation_tokens_total{engine="1",model_name="m"} 50.0
vllm:generation_tokens_created{engine="0",model_name="m"} 1.7e9
vllm:prompt_tokens_total{engine="0",model_name="m"} 400.0
"""


def test_the_probe_reads_the_servers_own_metric_names(ladder):
  seen = ladder.parse_metrics(_EXPOSITION)
  assert seen == {
      "kv_peak": 0.25,
      "waiting_peak": 2.0,
      "running_peak": 4.0,
      "preemptions": 1.0,
      "generation_tokens": 150.0,
      "prompt_tokens": 400.0,
  }


def test_a_watch_keeps_the_peak_of_a_gauge_and_the_growth_of_a_counter(ladder):
  watch = ladder.MetricsWatch(url="http://127.0.0.1:9/none")
  assert watch.readings == {}
  watch.note({"kv_peak": 0.1, "waiting_peak": 0.0, "generation_tokens": 100.0})
  watch.note({"kv_peak": 0.9, "waiting_peak": 3.0, "generation_tokens": 400.0})
  watch.note({"kv_peak": 0.2, "waiting_peak": 0.0, "generation_tokens": 900.0})
  assert watch.readings == {
      "kv_peak": 0.9,
      "waiting_peak": 3.0,
      "generation_tokens": 800.0
  }


def test_variety_falls_when_values_share_their_wording(ladder):
  varied = [
      "Northfield Slim Oxford Shirt", "Calloway Ribbed Knit Cardigan",
      "Harbour Quilted Field Jacket", "Meridian Linen Camp Collar"
  ]
  repeated = [
      "Classic Fit Oxford Shirt", "Classic Fit Oxford Shirt Blue",
      "Classic Fit Oxford Shirt Navy", "Classic Fit Oxford Shirt White"
  ]
  assert ladder.distinct_n(varied) == 1.0
  assert ladder.distinct_n(repeated) < 0.5
  assert ladder.distinct_n([]) == 0.0
  assert ladder.mean_similarity(repeated) > ladder.mean_similarity(varied)
  assert ladder.mean_similarity(["one"]) == 0.0


def test_a_setting_is_one_key_of_a_copy_of_the_config(ladder):
  base = {"io": {"dlq_table": "t"}, "free_text": {"prompt_debug": "off"}}
  made = ladder.with_lists(base, 18, ["free_text.free_text_pool_max=256"])
  # A cell asks for rounds of exactly that many lists: the allowance that
  # sizes a round (the default) is switched off unless a setting gives one.
  assert made["free_text"] == {
      "prompt_debug": "off",
      "pool_parallel_choices": 18,
      "pool_max_sequences": None,
      "free_text_pool_max": 256
  }
  assert base["free_text"] == {"prompt_debug": "off"}
  assert ladder.with_lists({}, 4) == {
      "free_text": {
          "pool_parallel_choices": 4,
          "pool_max_sequences": None
      }
  }
  sized = ladder.with_lists({}, 4, ["free_text.pool_max_sequences=25"])
  assert sized["free_text"]["pool_max_sequences"] == 25
  with pytest.raises(SystemExit, match=r"section\.key=value"):
    ladder.with_lists(base, 4, ["nonsense"])


def test_the_values_embedded_for_a_column_are_its_distinct_ones(ladder):
  rows = [{"name": name} for name in ("b", "a", "b", None, "", "c", "a")]
  assert ladder.column_values(rows, "name") == ["b", "a", "c"]
  assert ladder.column_values(rows, "name", limit=2) == ["b", "a"]


def test_rows_are_shuffled_the_same_way_every_time(ladder):
  rows = [{"id": i, "category": "a" if i < 50 else "b"} for i in range(100)]
  mixed = ladder.shuffled(rows)
  assert mixed == ladder.shuffled(list(reversed(rows)))
  assert sorted(row["id"] for row in mixed) == list(range(100))
  # Key order was one category after the other; the first rows now hold both.
  assert {row["category"] for row in mixed[:10]} == {"a", "b"}


def test_seeds_are_compared_per_strategy_without_a_launch(ladder):
  """Two embedders see the same values and each picks eight per strategy;
    the readings say how many they share, how many groups each spans and
    how close each set is. Invented values, the hashing embedder twice."""
  values = [
      f"{style} {item} number {i}" for i in range(6)
      for style in ("Slim", "Relaxed", "Vintage")
      for item in ("Oxford Shirt", "Denim Jacket", "Wool Scarf")
  ]
  groups = {value: value.split()[1] for value in values}
  embedders = {
      "one": HashingEmbedder(dim=64, seed=1),
      "two": HashingEmbedder(dim=64, seed=2)
  }
  picks = ladder.seed_picks(values, embedders)
  assert set(picks) == {"one", "two"}
  for by_strategy in picks.values():
    assert set(by_strategy) == set(ladder.SEED_STRATEGIES)
    for chosen in by_strategy.values():
      assert len(chosen) == ladder.SEEDS and set(chosen) <= set(values)
  same = ladder.seed_picks(values, {"one": embedders["one"]})
  assert same["one"] == picks["one"]  # deterministic
  lines = ladder.seed_readings(picks, embedders["one"], groups)
  assert [line["strategy"] for line in lines] == list(ladder.SEED_STRATEGIES)
  for line in lines:
    assert 0 <= line["common"] <= ladder.SEEDS
    assert 1 <= line["one_groups"] <= 3 and 1 <= line["two_groups"] <= 3
    assert -1.0 <= line["one_closeness"] <= 1.0
    assert line["one_seeds"] == picks["one"][line["strategy"]]
  text = ladder.seed_table("name", lines)
  assert text.splitlines()[0] == "name: of 8 seeds"
  assert len(text.splitlines()) == 1 + len(ladder.SEED_STRATEGIES)
  assert "one: closeness" in text and "groups" in text
  # Without groups the reading is left out, not guessed.
  assert "one_groups" not in ladder.seed_readings(picks, embedders["one"])[0]


def test_the_table_has_a_line_per_setting_and_column(ladder):
  results = [{
      "lists": lists,
      "server": {
          "kv_peak": 0.2,
          "waiting_peak": 0.0,
          "preemptions": 0.0
      },
      "columns": {
          "name": {
              "rounds": 6,
              "seconds": 227.3,
              "asked": 768,
              "llm_values": 553,
              "yield": 0.72,
              "distinct_2": 0.91,
              "mean_similarity": 0.12
          }
      },
  } for lists in (4, 18)]
  lines = ladder.table(results).splitlines()
  assert len(lines) == 3
  assert lines[0].split()[:3] == ["lists", "column", "rounds"]
  assert lines[1].split()[:6] == ["4", "name", "6", "227", "768", "553"]
  assert "20%" in lines[2] and lines[2].split()[0] == "18"


def test_a_model_path_is_a_literal_the_emulator_can_read(ladder):
  assert ladder._quoted("models/a/v1") == "'models/a/v1'"
  assert ladder._quoted("it's") == "'it\\'s'"


def test_a_fresh_probe_seeds_the_table_it_measures(ladder, text):
  seed = ladder.seed_argv(text.SOURCE_DATASET, "people")
  assert seed[-2:] == ["--text", "people"]
  assert ladder.seed_argv("nyc_taxi", "trips")[-2:] == ["--scenario", "trips"]
  # An open dataset is seeded whole: the table named is one of its tables.
  assert ladder.seed_argv("payments",
                          "transactions")[-2:] == ["--open", "payments"]
  # The fixtures and the public tables come back with the reset itself.
  assert ladder.seed_argv("synthetic_source",
                          "customers")[-1].endswith("seed_emulators.py")


class _Pools:
  """A pool store that records the SQL it is asked."""
  project = "p"

  def __init__(self, rows=()):
    self.rows = list(rows)
    self.asked = []

  def query(self, sql):
    self.asked.append(sql)
    rows = self.rows
    return type("Job", (), {"result": lambda self: rows})()


def test_the_probe_finds_a_pool_under_any_ladder_setting(ladder):
  """A pool built with a setting off its default is stored under the
    model's name and a suffix for that setting: matching the bare name
    would neither clear it nor read it back."""
  store = _Pools([{"column": "name", "values": ["a", "b"]}])
  ladder.clear_pools(store, "models/a/v1")
  assert ladder.stored_pools(store, "models/a/v1") == {"name": ["a", "b"]}
  for sql in store.asked:
    assert "STARTS_WITH(model_uri, 'models/a/v1')" in sql
  assert store.asked[0].startswith("DELETE FROM `p.synthetic_rag.")
