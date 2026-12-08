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
"""The local loop at scale (`scripts/local/runlock.py`, `pools.py`, and the
closed sample of `loop.py`), offline.

No emulator and no model. What is pinned:

  - one measurement at a time: a second holder waits, says for whom, and a
    step started by the holder does not wait for its own parent
  - a relational launch can be evaluated on a closed sample: roots in the
    launch's own ranking, every other table the rows that hang from them,
    and no reference panel claimed where the file does not hold it
  - `--source_rows 0` seeds every row of an open dataset
  - pools are kept one row a key and only the missing ones are put back
  - a launch on the local client says early when the client is not installed

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import importlib
import multiprocessing
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

_LOCAL = Path(__file__).resolve().parents[5] / "scripts" / "local"


def _load(name: str):
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture(scope="module")
def loop():
  return _load("loop")


@pytest.fixture(scope="module")
def runlock():
  return _load("runlock")


@pytest.fixture(scope="module")
def pools():
  return _load("pools")


def _hold(path: str, ready, release) -> None:
  lock = _load("runlock")
  with lock.held("the first run", Path(path)):
    ready.set()
    release.wait(30)


def test_a_second_run_waits_and_says_for_whom(runlock, tmp_path):
  path = tmp_path / "run.lock"
  context = multiprocessing.get_context("spawn")
  ready, release = context.Event(), context.Event()
  first = context.Process(target=_hold, args=(str(path), ready, release))
  first.start()
  try:
    assert ready.wait(30)
    assert "the first run" in runlock.holder(path)
    release.set()
    with runlock.held("the second run", path, poll_s=0.05) as waited:
      assert waited >= 0.0
      assert "the second run" in runlock.holder(path)
  finally:
    release.set()
    first.join(30)
  assert first.exitcode == 0


def test_the_lock_names_who_is_waited_for(runlock, tmp_path, capsys,
                                          monkeypatch):
  path = tmp_path / "run.lock"
  attempts = []

  def flock(handle, how):
    del handle
    attempts.append(how)
    if len(attempts) == 1:
      path.write_text("pid 1: a sweep of trips\n", encoding="utf-8")
      raise BlockingIOError

  monkeypatch.setattr(runlock.fcntl, "flock", flock)
  with runlock.held("mine", path, poll_s=0.0):
    pass
  assert "waiting for the local stack: pid 1: a sweep of trips" in (
      capsys.readouterr().err)


def test_a_step_does_not_wait_for_its_own_parent(runlock, tmp_path,
                                                 monkeypatch):
  path = tmp_path / "run.lock"
  with runlock.held("the loop", path):
    assert runlock.os.environ[runlock.HELD] == "1"
    # What a child process sees: the variable, and so no second lock.
    with runlock.held("its launch", path) as waited:
      assert waited == 0.0
  assert runlock.HELD not in runlock.os.environ
  monkeypatch.setenv(runlock.HELD, "1")
  with runlock.held("a launch started by a holder", tmp_path / "other"):
    assert not (tmp_path / "other").exists()


def _model():
  edge = SimpleNamespace(
      cols=("card_id", "user_id"), ref="cards", ref_cols=("card_id", "user_id"))
  return {
      "cards": SimpleNamespace(fk=()),
      "transactions": SimpleNamespace(fk=(edge,)),
  }


class _Rows:
  """A client that answers a query with every row of the table it names:
    more than the key lists keep, so the exact filter is what is tested."""

  def __init__(self, tables):
    self.tables, self.sql = tables, []

  def query(self, sql):
    self.sql.append(sql)
    (name,) = [name for name in self.tables if f".{name}`" in sql]
    rows = [SimpleNamespace(items=row.items) for row in self.tables[name]]
    return rows[:int(sql.rsplit("LIMIT", 1)[1])] if "LIMIT" in sql else rows


def test_a_closed_sample_takes_roots_then_what_hangs_from_them(loop):
  cards = [{"card_id": 0, "user_id": 7}, {"card_id": 1, "user_id": 9}]
  transactions = [
      {
          "card_id": 0,
          "user_id": 7,
          "amount": 1
      },
      # Each key value was kept, but not this pair: no kept card is it.
      {
          "card_id": 1,
          "user_id": 7,
          "amount": 2
      },
      {
          "card_id": 1,
          "user_id": 9,
          "amount": 3
      },
      {
          "card_id": None,
          "user_id": 9,
          "amount": 4
      },
  ]
  client = _Rows({
      "cards": cards,
      "transactions": [
          *transactions, {
              "card_id": 3,
              "user_id": 3,
              "amount": 5
          }
      ]
  })
  kept = loop.closed_rows(client, "p", "payments", ["transactions", "cards"],
                          _model(), 2)
  assert kept["cards"] == cards
  assert [row["amount"] for row in kept["transactions"]] == [1, 3]
  assert len(client.sql) == 2
  root, child = client.sql[0], client.sql[1]
  assert root == ("SELECT * FROM `p.payments.cards` AS ref ORDER BY "
                  "FARM_FINGERPRINT(TO_JSON_STRING(ref)) LIMIT 2")
  # No join for the emulator to run row by row: one value list a key column.
  assert "JOIN" not in child
  assert "ref.`card_id` IN (0, 1) AND ref.`user_id` IN (7, 9)" in child
  # Every row that hangs from a kept root, in the launch's own ranking.
  assert "LIMIT" not in child
  assert child.endswith("ORDER BY FARM_FINGERPRINT(TO_JSON_STRING(ref))")


def test_a_string_key_is_quoted_and_no_kept_key_reads_no_row(loop):
  edge = SimpleNamespace(cols=("id",), ref="a", ref_cols=("id",))
  sql = loop.child_query("p.d.b", edge, {('o"k',), ("ñ",)})
  assert 'ref.`id` IN ("o\\"k", "ñ")' in sql
  assert loop.child_query("p.d.b", edge, set()) is None
  assert loop.parent_keys(edge, [{"id": None}]) == set()
  with pytest.raises(loop.ClosedSampleError, match="INT64 and STRING"):
    loop.child_query("p.d.b", edge, {(1.5,)})


def test_a_closed_sample_follows_a_chain(loop):
  model = {
      "a":
          SimpleNamespace(fk=()),
      "b":
          SimpleNamespace(
              fk=(SimpleNamespace(cols=("a_id",), ref="a", ref_cols=("id",)),)),
      "c":
          SimpleNamespace(
              fk=(SimpleNamespace(cols=("b_id",), ref="b", ref_cols=("id",)),)),
  }
  assert [name for name, _ in loop.closed_order(["c", "b", "a"], model)
         ] == ["a", "b", "c"]
  client = _Rows({
      "a": [{
          "id": 1
      }, {
          "id": 2
      }],
      "b": [{
          "id": 10,
          "a_id": 1
      }, {
          "id": 20,
          "a_id": 2
      }],
      "c": [{
          "id": 100,
          "b_id": 10
      }, {
          "id": 200,
          "b_id": 20
      }],
  })
  kept = loop.closed_rows(client, "p", "d", ["c", "b", "a"], model, 1)
  assert [row["id"] for row in kept["c"]] == [100]


def test_a_table_with_two_parents_is_refused(loop):
  model = _model()
  model["merchants"] = SimpleNamespace(fk=())
  model["transactions"] = SimpleNamespace(
      fk=(
          model["transactions"].fk[0],
          SimpleNamespace(
              cols=("merchant_id",), ref="merchants", ref_cols=("id",)),
      ))
  with pytest.raises(loop.ClosedSampleError, match="2 parents"):
    loop.closed_order(["cards", "merchants", "transactions"], model)
  # A parent that is not in the launch is no parent here.
  assert "transactions" in dict(
      loop.closed_order(["cards", "transactions"], model))


def test_a_closed_sample_claims_no_panel_it_does_not_hold(loop):
  # A root that kept the reference sample and as many held-out rows.
  assert loop.closed_panel(0, 20_000, 10_000) == 10_000
  # A root that kept fewer: its rows are all reference rows, none held out.
  assert loop.closed_panel(0, 2_000, 10_000) == 0
  # A child: its kept rows are not the launch's sample of that table.
  assert loop.closed_panel(1, 50_000, 10_000) == 0


def test_zero_source_rows_is_every_row_of_an_open_dataset(
    loop, tmp_path, monkeypatch):
  seen = []
  monkeypatch.setattr(
      loop,
      "_step",
      lambda name, argv, log, peaks=None: seen.append(
          (name, list(argv))) or 0.0)
  for rows, expected in ((0, ["--open_rows",
                              "0"]), (500, ["--open_rows", "500"]), (None, [])):
    seen.clear()
    loop.fresh_stack("payments", "transactions", tmp_path / "reset.log", rows)
    (_, argv) = seen[-1]
    assert argv[-(2 + len(expected)):] == ["--open", "payments", *expected]


def test_the_closed_sample_and_pool_flags_are_arguments(loop):
  args, _ = loop.parse_args([
      "run", "--table", "transactions", "--source_dataset", "payments",
      "--relationships", "m.yaml", "--eval_roots", "300", "--fresh",
      "--keep_pools", "--source_rows", "0"
  ])
  assert (args.eval_roots, args.keep_pools, args.source_rows) == (300, True, 0)
  args, _ = loop.parse_args(["run", "--table", "trips"])
  assert (args.eval_roots, args.keep_pools, args.source_rows) == (0, False,
                                                                  None)


def _launch(plan):
  return [{
      "run_id": "r-00-shops",
      "config": '{"derived": {"generation_plan": ' + plan + "}}"
  }]


def test_the_columns_a_model_wrote_are_read_off_the_launchs_record(loop):
  plan = ('{"p.land.shops": {"street": "freetext_llm_pool", "status": '
          '"categorical", "note": "freetext_llm_pool"}}')
  assert loop.model_columns(_launch(plan), "p.land.shops") == ["note", "street"]
  assert not loop.model_columns(_launch(plan), "p.land.other")
  # A launch of before the plan was recorded, and one with no snapshot.
  assert not loop.model_columns([{"run_id": "r", "config": "{}"}], "p.land.s")
  assert not loop.model_columns([{"run_id": "r", "config": None}], "p.land.s")


class _Counts:
  """The emulator as `value_spread` asks it: one row of counts a table."""

  def __init__(self, counts):
    self.counts, self.asked = counts, []

  def query(self, sql):
    self.asked.append(sql)
    fqn = next(name for name in self.counts if f"`{name}`" in sql)
    distinct, rows, top = self.counts[fqn]
    row = {"distinct_values": distinct, "value_rows": rows, "top": top}
    return SimpleNamespace(result=lambda: [row])


def test_text_spread_counts_the_whole_tables(loop):
  client = _Counts({
      "p.src.shops": (14_787, 24_000, 12),
      "p.land.shops": (512, 1_000_000, 2_100)
  })
  (cell,) = loop.text_spread(client, "p.src.shops", "p.land.shops", ["street"])
  assert cell == {
      "column": "street",
      "distinct_source": 14_787,
      "distinct_synthetic": 512,
      "rows_per_value": 1953.12,
      "top_share_source": 0.0005,
      "top_share_synthetic": 0.0021,
  }
  assert all("`street` IS NOT NULL GROUP BY v" in sql for sql in client.asked)
  # A column that landed only NULLs has no spread to speak of.
  empty = _Counts({"p.src.shops": (5, 10, 2), "p.land.shops": (0, None, None)})
  assert not loop.text_spread(empty, "p.src.shops", "p.land.shops", ["street"])


def test_the_scoreboard_says_how_far_a_pool_was_stretched(loop):
  table = {
      "rows_source":
          24_000,
      "rows_synthetic":
          1_000_000,
      "structure": {},
      "privacy": {},
      "rules": [],
      "columns": {},
      "text": [{
          "column": "street",
          "distinct_source": 14_787,
          "distinct_synthetic": 512,
          "rows_per_value": 1953.12,
          "top_share_source": 0.0005,
          "top_share_synthetic": 0.0021,
      }]
  }
  board = {
      "run": "r",
      "engine": "b1_rag",
      "num_rows": 1_000_000,
      "evaluation_id": "e",
      "status": "SUCCEEDED",
      "tables": {
          "shops": table
      }
  }
  text = loop.render(board)
  assert "| `street` | 14,787 | 512 | 1,953.1 | 0.21% (0.05%) |" in text
  flat = loop._flat(board)
  assert flat["shops · distinct values landed · street"] == 512
  assert flat["shops · landed rows a value · street"] == 1953.12


def _pool(column, digest="d1", values=("a",), target=512):
  return {
      "reference_digest": digest,
      "model_uri": "models/m/v1",
      "column": column,
      "target": target,
      "values": list(values),
      "stagnated": False,
      "attempts": 2,
  }


def test_pools_are_kept_one_row_a_key_the_newer_build_winning(pools):
  kept = [_pool("name", values=("old",)), _pool("city")]
  stored = [_pool("name", values=("new",)), _pool("name", digest="d2")]
  rows = pools.merged(kept, stored)
  assert len(rows) == 3
  assert next(r for r in rows
              if pools.key_of(r) == pools.key_of(kept[0]))["values"] == ["new"]


def test_only_the_pools_a_store_lacks_are_put_back(pools):
  kept = [_pool("name"), _pool("city"), _pool("city", target=64)]
  assert pools.missing(kept, [_pool("name")]) == [kept[1], kept[2]]
  assert not pools.missing(kept, kept)


def test_kept_pools_survive_the_file(pools, tmp_path):
  path = tmp_path / "_pools" / "freetext_pools.jsonl"
  assert pools.read_kept(path) == []
  rows = [_pool("name", values=("Carrer de l'Om", "x")), _pool("city")]
  pools.write_kept(rows, path)
  assert pools.read_kept(path) == rows
  assert "name | 2 | 512 | models/m/v1 | d1" in pools.listing(rows)
  assert pools.listing([]) == "no pool is kept"


class _Store:
  """The pool store as `pools.py` reads it."""
  project = "sdfb-local"

  def __init__(self, rows, tables=("freetext_pools",)):
    self.rows, self.tables, self.loads = rows, tables, []

  def list_tables(self, dataset):
    del dataset
    return [SimpleNamespace(table_id=name) for name in self.tables]

  def query(self, sql):
    del sql
    return [
        SimpleNamespace(items=lambda row=row: [(k, tuple(v) if isinstance(
            v, list) else v) for k, v in row.items()]) for row in self.rows
    ]


def test_saving_reads_the_store_and_tolerates_none(pools, tmp_path):
  path = tmp_path / "kept.jsonl"
  assert pools.save(_Store([], tables=()), path) == 0 and not path.exists()
  assert pools.save(_Store([_pool("name")]), path) == 1
  # A REPEATED column comes back as a list, as the load job reads it.
  assert pools.read_kept(path)[0]["values"] == ["a"]
  assert pools.save(_Store([_pool("city")]), path) == 2


def test_the_local_client_is_announced_missing_before_the_launch():
  run_local = _load("run_local")
  argv = ["--client_type=vllm_local", "--engine=b1_rag"]
  assert "--extra local" in run_local.client_note(argv, installed=False)
  assert run_local.client_note(argv, installed=True) == ""
  # The last flag wins, as the launcher reads it.
  assert run_local.client_note([*argv, "--client_type=fake"],
                               installed=False) == ""


def test_a_flat_reading_says_how_many_pairs_were_graded(loop):
  """Lost pairs compare two runs only beside the pairs each graded."""
  board = {
      "dependence": {
          "pair.cramers_v_delta": {
              "source_dependent": 18,
              "lost": 14,
              "invented": 0
          }
      },
      "tables": {}
  }
  flat = loop._flat(board)
  assert flat["dependence lost · pair.cramers_v_delta"] == 14
  assert flat["dependence graded · pair.cramers_v_delta"] == 18
