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
"""A driven child's requests are sized by rows, and a hot key is cut
(ADR 0036 D7).

The request stream used to batch parent keys by a COUNT sized from the
mean fan-out. On a fan-out with a long tail the mean describes no key: a
launch of 2026-12-15 had 846 keys, 694 of them with no child and two with
9,500 children each, one request per key, and those two ran for six hours
on one worker each. These tests hold what replaced it: a key's rows are
read before the request is built, keys with few children are packed, a key
with many is cut into slices, and the children that land are the same ones
either way.

Design: docs/DESIGN.md §4 Relational generation
(ADR 0036, 0037).
"""

# Tests reach into the modules under test and repeat their fixtures.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import ast
import json
import logging
from collections import Counter
from pathlib import Path

import apache_beam as beam
import pytest
from apache_beam.options.pipeline_options import PipelineOptions
from apache_beam.testing.test_pipeline import TestPipeline
from sdfb_beam.dofns.generate import GenerateRecordsDoFn, keys_digest
from sdfb_beam.io.local_sinks import WriteToJsonLines
from sdfb_beam.pipeline import (
    FkEdgeSpec,
    PipelineConfig,
    TableSpec,
    _PackSlicesDoFn,
    _fanout_request_payload,
    _fanout_requests,
    build_relational_pipeline,
)
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import GenerationContext
from sdfb_core.engines.fanout import (
    _MAX_SPANS_PER_KEY,
    FanoutPlan,
    expand_keys,
    joint_key_draw,
    key_rows,
    span_starts,
    spans_of,
)
from sdfb_core.observability import parse_milestone
from sdfb_tests.fakes import FakeModelClient

# Nine keys in ten have no child or one; one in twenty has forty.
_SKEWED = {
    "driving_cols": ["PID"],
    "histogram": {
        "0": 12,
        "1": 6,
        "3": 1,
        "40": 1
    },
    "cells": None,
    "exact_cells": False,
}
_CELLS = {
    "cols": ["SLOT"],
    "rows": [[f"s{i:02d}"] for i in range(48)],
    "counts": [1] * 48,
}


def _plan(**changes) -> FanoutPlan:
  return FanoutPlan.from_payload({**_SKEWED, **changes})


def _children(plan: FanoutPlan, keys, run_id: str, **kwargs) -> list:
  return [
      pair for chunk in expand_keys(plan, keys, run_id, 7, **kwargs)
      for pair in chunk
  ]


# -- the core: a key's rows, and its slices -----------------------------------


@pytest.mark.parametrize("changes", [{}, {
    "cells": _CELLS,
    "exact_cells": True
}, {
    "cells": _CELLS,
    "exact_cells": False
}])
def test_a_keys_rows_are_what_the_engine_then_generates(changes):
  plan = _plan(**changes)
  keys = [(f"P{i:03d}",) for i in range(200)]
  for key in keys:
    assert key_rows(plan, key, "run-a") == len(_children(plan, [key], "run-a"))
  # The skew is really there: keys with no child, and one hot key at least.
  counts = Counter(key_rows(plan, key, "run-a") for key in keys)
  assert counts[0] > 100 and counts[40] >= 1


def test_a_capped_key_counts_the_children_it_can_hold():
  """A conditional edge that keys the child bounds a key's children: the
    request is sized for what the engine will emit, not for what the
    histogram drew."""
  plan = FanoutPlan.from_payload({
      **_SKEWED,
      "histogram": {
          "40": 1
      },
      "cells": {
          "cols": ["SLOT"],
          "rows": [["a"], ["b"]],
          "counts": [1, 1]
      },
      "exact_cells":
          True,
      "conditional": [{
          "id": "(PID,R)->right",
          "cols": ["R"],
          "nullable": False,
          "pk_member": True
      }],
  })
  candidates = [[("r1",), ("r2",), ("r3",)]]
  draw = joint_key_draw(plan, ("P1",), "run-a", candidates)
  assert draw.requested == 40 and draw.n_children == 6
  assert key_rows(plan, ("P1",), "run-a", candidates) == 6


def test_slices_cover_a_key_once_and_none_is_longer_than_a_request():
  assert spans_of(0, 16) == [(0, 0)]
  assert spans_of(16, 16) == [(0, 16)]
  spans = spans_of(40, 16)
  assert spans == [(0, 16), (16, 16), (32, 8)]
  # A key too hot for that many slices gets longer ones, still covering it.
  rows = 16 * _MAX_SPANS_PER_KEY * 3
  hot = spans_of(rows, 16)
  assert len(hot) == _MAX_SPANS_PER_KEY
  assert sum(n for _, n in hot) == rows
  assert [offset for offset, _ in hot
         ] == [i * 48 for i in range(_MAX_SPANS_PER_KEY)]


@pytest.mark.parametrize("exact", [True, False])
def test_the_slices_of_a_key_are_its_children(exact):
  plan = _plan(cells=_CELLS, exact_cells=exact)
  hot = next((f"P{i:03d}",)
             for i in range(400)
             if key_rows(plan, (f"P{i:03d}",), "run-a") == 40)
  whole = _children(plan, [hot], "run-a")
  sliced = []
  for span in spans_of(40, 16):
    sliced.extend(_children(plan, [hot], "run-a", spans=[span]))
  assert sliced == whole
  if exact:
    # The cells key the child: no two children of the key share one.
    assert len({cell for _, cell in sliced}) == 40


def test_a_slice_continues_the_keys_child_counter():
  assert not span_starts([("a",), ("b",)], None)
  assert span_starts([("a",), ("b",)], [(0, 3), (16, 16)]) == {("b",): 16}


# -- the request stream --------------------------------------------------------


def _requests(tmp_path: Path, *, rows_per_batch: int, parents: int,
              caplog) -> tuple[list[dict], dict]:
  edge = FkEdgeSpec(
      child_cols=("PID",),
      ref_cols=("PID",),
      parent_landing="p.land.parent",
      parent_table="parent",
      parent_pk=("PID",),
      mode="fanout",
      keys_per_batch=10_000,
      rows_per_batch=rows_per_batch,
  )
  out = tmp_path / f"requests-{rows_per_batch}"
  with caplog.at_level(
      logging.INFO, logger="sdfb.milestone"), TestPipeline() as p:
    parent = p | beam.Create([{"PID": f"P{i:03d}"} for i in range(parents)])
    requests = _fanout_requests(parent, edge, "child/", _SKEWED, run_id="r1")
    _ = (
        requests
        | beam.Map(repr)
        | beam.io.WriteToText(str(out), shard_name_template=""))
  payloads = [ast.literal_eval(line) for line in out.read_text().splitlines()]
  planned = [
      fields
      for fields in (parse_milestone(r.getMessage()) for r in caplog.records)
      if fields and fields.get("name") == "fk_fanout_planned"
  ]
  assert len(planned) == 1
  return payloads, planned[0]


def test_no_request_is_for_more_rows_than_a_batch_and_a_hot_key_is_cut(
    tmp_path, caplog):
  plan = _plan()
  keys = [(f"P{i:03d}",) for i in range(300)]
  rows = {key: key_rows(plan, key, "r1") for key in keys}
  hot = [key for key, n in rows.items() if n == 40]
  assert hot, "the fixture needs a hot key"

  payloads, planned = _requests(
      tmp_path, rows_per_batch=8, parents=300, caplog=caplog)

  assert max(payload["n"] for payload in payloads) <= 8
  slices: dict[tuple, list[tuple[int, int]]] = {key: [] for key in keys}
  for payload in payloads:
    spans = payload.get("spans") or [
        (0, rows[tuple(key)]) for key in payload["keys"]
    ]
    for key, (offset, n) in zip(payload["keys"], spans, strict=True):
      slices[tuple(key)].append((offset, n))
  # Every key is asked for, each of its children once.
  for key in keys:
    assert sorted(slices[key]) == spans_of(rows[key], 8), key
  # A hot key is five requests of eight rows, not one of forty.
  assert len(slices[hot[0]]) == 5
  # A request's seed is its own: no two share an id.
  ids = [payload["batch_id"] for payload in payloads]
  assert len(ids) == len(set(ids))
  # The keys with no child ride along: far fewer requests than keys.
  assert len(payloads) < len(keys) / 2

  assert int(planned["keys"]) == 300
  assert int(planned["rows"]) == sum(rows.values())
  assert int(planned["zero_keys"]) == sum(1 for n in rows.values() if n == 0)
  assert int(planned["max_key_rows"]) == 40
  assert int(planned["split_keys"]) == sum(1 for n in rows.values() if n > 8)
  assert int(planned["rows_per_request"]) == 8
  assert planned["child"] == "child"


def test_a_request_of_whole_keys_carries_no_slice(tmp_path, caplog):
  payloads, planned = _requests(
      tmp_path, rows_per_batch=1000, parents=60, caplog=caplog)
  assert all("spans" not in payload for payload in payloads)
  assert int(planned["split_keys"]) == 0
  assert sum(payload["n"] for payload in payloads) >= int(planned["rows"])


def test_the_slices_of_one_key_are_requests_with_ids_of_their_own():
  first = _fanout_request_payload([(("P1",), 0, 8, 40)], paired=False)
  later = _fanout_request_payload([(("P1",), 8, 8, 40)], paired=False)
  whole = _fanout_request_payload([(("P1",), 0, 40, 40)], paired=False)
  assert first["spans"] == [[0, 8]] and later["spans"] == [[8, 8]]
  assert "spans" not in whole and whole["n"] == 40
  # A key's first slice keeps the id the whole key has: only where the
  # slice starts tells the others apart.
  assert first["batch_id"] == whole["batch_id"] != later["batch_id"]
  # A request with no child is still weighted as one row by the gate.
  assert _fanout_request_payload([(("P1",), 0, 0, 0)], paired=False)["n"] == 1


def _pack(items: list, *, rows: int, keys: int) -> list[list]:
  dofn = _PackSlicesDoFn(rows, keys)
  dofn.start_bundle()
  batches = [batch for item in items for batch in dofn.process(item)]
  batches.extend(last.value for last in dofn.finish_bundle())
  return batches


def _item(name: str, n: int, offset: int = 0) -> tuple:
  return ((name,), offset, n, max(n, offset + n))


def test_slices_are_packed_to_a_batch_of_rows_and_never_an_empty_one():
  # A small key, then a full slice: the slice does not fit beside it, and it
  # is the request after, not a request with nothing in it before.
  items = [_item("a", 3), _item("hot", 8), _item("hot", 8, 8), _item("b", 2)]
  batches = _pack(items, rows=8, keys=100)
  assert [[item[0][0] for item in batch] for batch in batches] == [["a"],
                                                                   ["hot"],
                                                                   ["hot"],
                                                                   ["b"]]
  assert all(batches)
  # Small keys fill a request; the one that would pass the rows opens the
  # next.
  small = [_item(f"k{i}", 3) for i in range(5)]
  assert [len(batch) for batch in _pack(small, rows=8, keys=100)] == [2, 2, 1]


def test_keys_with_no_child_ride_along_up_to_the_key_bound():
  items = [_item(f"z{i}", 0) for i in range(7)] + [_item("a", 5)]
  # They add no row: one request, with the key that has children.
  assert [len(batch) for batch in _pack(items, rows=8, keys=100)] == [8]
  # The bound on keys still closes a request (ADR 0037's candidates).
  assert [len(batch) for batch in _pack(items, rows=8, keys=3)] == [3, 3, 2]
  assert not _pack([], rows=8, keys=3)


def test_two_slices_of_a_key_are_two_batches_to_the_ledger():
  keys = [("hot",)]
  whole = keys_digest(keys)
  # A key's first slice is the key: a launch that never cuts keeps its
  # digests. A later slice is another batch.
  assert keys_digest(keys, [(0, 8)]) == whole
  assert keys_digest(keys, [(8, 8)]) != whole
  assert keys_digest(keys, [(8, 8)]) != keys_digest(keys, [(16, 8)])
  # Order-free, as before.
  assert keys_digest([("a",), ("hot",)],
                     [(0, 2), (8, 8)]) == keys_digest([("hot",), ("a",)],
                                                      [(8, 8), (0, 2)])


# -- the generation DoFn -------------------------------------------------------

_SCHEMA = TableSchema.model_validate({
    "table_info": {
        "table_id": "p.src.child"
    },
    "schema": [{
        "name": "PID",
        "type": "STRING",
        "mode": "REQUIRED"
    }, {
        "name": "V",
        "type": "INT64",
        "mode": "REQUIRED"
    }]
})
_ROWS = [{"PID": f"P{i}", "V": i} for i in range(20)]


class _Recorder:
  """What the DoFn hands the engine."""

  def __init__(self) -> None:
    self.calls: list[dict] = []

  def generate_for_keys(self, keys, cfg, **extra):  # pylint: disable=unused-argument
    self.calls.append({"keys": list(keys), **extra})
    return iter(())


def _dofn() -> GenerateRecordsDoFn:
  return GenerateRecordsDoFn(
      engine_name="b1_rag",
      model_client=FakeModelClient(reference_pool=_ROWS),
      ctx=GenerationContext(
          table_schema=_SCHEMA,
          reference_rows=_ROWS,
          reference_digest="rows-per-request",
          pipeline_run_id="dofn-run",
          fanout=_SKEWED,
      ),
  )


def test_the_dofn_hands_the_engine_a_requests_slices_and_only_those(caplog):
  dofn = _dofn()
  dofn._engine = _Recorder()
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    list(
        dofn.process({
            "batch_id": 1,
            "keys": [("P1",), ("P2",)],
            "n": 11,
            "spans": [[16, 8], [0, 3]]
        }))
    list(dofn.process({"batch_id": 2, "keys": [("P3",)], "n": 2}))
  sliced, whole = dofn._engine.calls
  assert sliced == {"keys": [("P1",), ("P2",)], "spans": [(16, 8), (0, 3)]}
  assert whole == {"keys": [("P3",)]}
  starts = [
      fields
      for fields in (parse_milestone(r.getMessage()) for r in caplog.records)
      if fields and fields.get("name") == "batch_start"
  ]
  # A batch says what it is for when it starts.
  assert [int(fields["expected_rows"]) for fields in starts] == [11, 2]


# -- end to end: the same children, cut or not --------------------------------


def _land(tmp_path: Path, name: str, child_batch: int) -> list[dict]:
  """A root of 60 rows and a child driven by it, the child's requests
    holding ``child_batch`` rows; the child's landed rows."""

  def schema(table, cols):
    return TableSchema.model_validate({
        "table_info": {
            "table_id": f"p.src.{table}"
        },
        "schema": [{
            "name": n,
            "type": t,
            "mode": "REQUIRED"
        } for n, t in cols]
    })

  parent_schema = schema("parent", [("PID", "STRING"), ("AMT", "INT64")])
  parent_ref = [{"PID": f"B{i:05d}", "AMT": i} for i in range(60)]
  child_schema = schema("child", [("PID", "STRING"), ("SLOT", "STRING"),
                                  ("V", "INT64")])
  child_ref = [{"PID": f"X{i}", "SLOT": "s00", "V": i} for i in range(60)]

  def cfg(table_schema, ref, table, batch_size, **kw):
    return PipelineConfig(
        table_schema=table_schema,
        engine_name="b2_library",
        model_client=FakeModelClient(reference_pool=ref),
        run_id="rows-per-request",
        landing_table=f"p.land.{table}",
        log_table_prefix=table,
        batch_size=batch_size,
        **kw)

  out = tmp_path / name
  specs = [
      TableSpec(
          config=cfg(
              parent_schema,
              parent_ref,
              "parent",
              20,
              num_rows=60,
              pk_columns=("PID",),
              identity_columns=("PID",)),
          reference_rows=parent_ref,
          landing_sink=WriteToJsonLines(str(out / "parent")),
          dlq_sink=WriteToJsonLines(str(out / "dlq_parent"))),
      TableSpec(
          config=cfg(
              child_schema,
              child_ref,
              "child",
              child_batch,
              num_rows=200,
              pk_columns=("PID", "SLOT"),
              uniqueness_mode="streaming",
              fanout={
                  **_SKEWED, "cells": _CELLS,
                  "exact_cells": True
              }),
          reference_rows=child_ref,
          landing_sink=WriteToJsonLines(str(out / "child")),
          dlq_sink=WriteToJsonLines(str(out / "dlq_child")),
          parent_edges=(FkEdgeSpec(
              child_cols=("PID",),
              ref_cols=("PID",),
              parent_landing="p.land.parent",
              parent_table="parent",
              parent_pk=("PID",),
              mode="fanout",
              keys_per_batch=10_000,
              rows_per_batch=child_batch),)),
  ]
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs)
  rows = []
  for path in sorted(out.glob("child*")):
    rows.extend(
        json.loads(line) for line in path.read_text().splitlines() if line)
  return rows


def test_a_cut_key_lands_the_children_it_lands_whole(tmp_path):
  whole = _land(tmp_path, "whole", child_batch=10_000)
  cut = _land(tmp_path, "cut", child_batch=4)

  def children(rows):
    return Counter((r["PID"], r["SLOT"]) for r in rows)

  assert children(cut) == children(whole)
  # The child's key holds: a parent's children never share a slot, however
  # many requests wrote them.
  assert max(children(cut).values()) == 1
  per_parent = Counter(r["PID"] for r in cut)
  assert max(per_parent.values()) == 40, "the fixture needs a hot key"
