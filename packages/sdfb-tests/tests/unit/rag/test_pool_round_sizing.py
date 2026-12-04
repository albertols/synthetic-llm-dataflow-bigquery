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
"""ADR 0050: a pool round is sized from what the pool still misses.

Unset, `free_text.pool_max_sequences` changes nothing: every round asks
`pool_parallel_choices` lists. Set, a round asks for what the missing values
need at the yield seen so far, under the ladder's share of that number. What
is pinned:

  - the rule itself (`_round_lists`): the first round on an assumed yield,
    the next on the observed one, the cap above and below the fixed count
  - a ladder fills in one round where the fixed one takes four, in two at
    half the yield, and stops once it has asked for as many values as the
    fixed one may, unless an escalation level has not had its round
  - the share of a ladder is the allowance over the ladders running at once

Design: docs/DESIGN.md §5 Fidelity
(ADR 0050).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from sdfb_core.config.model import DEFAULT_CONFIG, GeneratorConfig
from sdfb_core.engines.b1_rag import B1RagEngine
from sdfb_core.engines.b1_rag.engine import (
    _FIRST_ROUND_YIELD,
    _ROUND_MARGIN,
    _ladder_counts,
    _pool_llm_yield,
    _round_lists,
)
from sdfb_core.engines.b1_rag.profile import ColumnKind, ColumnProfile
from sdfb_core.engines.base import escalating_sampling

_LADDER = DEFAULT_CONFIG.free_text
_PER_LIST = _LADDER.pool_values_per_call
_BASE = _LADDER.pool_parallel_choices
_TARGET = 512


class _YieldClient:
  """Honors `n`: every list holds `_PER_LIST` values, of which the share
    `kept` is new and the rest repeat one token. Records each call's `n`."""

  def __init__(self, kept: float = 1.0) -> None:
    self.lists: list[int] = []
    self._new = round(_PER_LIST * kept)
    self._issued = 0

  def generate_json(self, prompt, json_schema, *, n=1, **_):
    del prompt, json_schema
    self.lists.append(n)
    out = []
    for _ in range(n):
      fresh = [f"novel-{self._issued + i:06d}" for i in range(self._new)]
      self._issued += self._new
      out.append({"values": fresh + ["a repeat"] * (_PER_LIST - self._new)})
    return out


def _profile() -> ColumnProfile:
  return ColumnProfile(
      name="col_a",
      bq_type="STRING",
      kind=ColumnKind.FREE_TEXT,
      nullable=False,
      null_fraction=0.0,
      observed_values=tuple(f"observed value number {i}" for i in range(600)),
      text_examples=("observed value number 0", "observed value number 1"),
  )


def _ladder(client, cap: int | None):
  return _pool_llm_yield(
      client,
      "p", {},
      _profile(), ["seed"],
      target=_TARGET,
      n_choices=_BASE,
      ladder=_LADDER,
      max_choices=cap)


def test_without_a_cap_a_round_is_the_fixed_count():
  for missing, kept, asked in ((512, 0, 0), (139, 373, 576), (1, 511, 9000)):
    assert _round_lists(missing, _PER_LIST, kept, asked, _BASE, None) == _BASE


def test_the_first_round_is_sized_from_the_target():
  wanted = math.ceil(_ROUND_MARGIN * _TARGET / (_PER_LIST * _FIRST_ROUND_YIELD))
  assert wanted == 20
  assert _round_lists(_TARGET, _PER_LIST, 0, 0, _BASE, 64) == wanted


def test_a_later_round_is_sized_from_the_yield_seen():
  # 373 kept of 576 asked: 139 missing need 139 / (32 x 0.648) = 6.7 lists,
  # and the margin makes it 8.
  assert _round_lists(139, _PER_LIST, 373, 576, _BASE, 64) == 8
  # At twice the yield, half the lists, and never fewer than the base.
  assert _round_lists(139, _PER_LIST, 576, 576, _BASE, 64) == 5
  assert _round_lists(10, _PER_LIST, 576, 576, _BASE, 64) == _BASE


def test_the_cap_binds_above_and_below_the_fixed_count():
  assert _round_lists(_TARGET, _PER_LIST, 0, 0, _BASE, 12) == 12
  # Below the fixed count it is still the ceiling: many ladders at once.
  assert _round_lists(_TARGET, _PER_LIST, 0, 0, _BASE, 2) == 2
  assert _round_lists(_TARGET, _PER_LIST, 0, 0, _BASE, 0) == 1


def test_a_ladder_that_kept_nothing_is_not_asked_for_more():
  assert _round_lists(_TARGET, _PER_LIST, 0, 640, _BASE, 64) == _BASE
  assert _round_lists(_TARGET, _PER_LIST, 0, 640, _BASE, 2) == 2


def test_a_sized_ladder_fills_in_one_round_where_the_fixed_one_takes_four():
  fixed, sized = _YieldClient(), _YieldClient()
  y_fixed, y_sized = _ladder(fixed, None), _ladder(sized, 64)
  assert fixed.lists == [_BASE] * 4 and y_fixed.attempts == 4
  assert sized.lists == [20] and y_sized.attempts == 1
  assert len(y_fixed.pool) >= _TARGET and len(y_sized.pool) >= _TARGET
  assert (y_fixed.asked, y_fixed.max_lists) == (4 * _BASE * _PER_LIST, _BASE)
  assert (y_sized.asked, y_sized.max_lists) == (20 * _PER_LIST, 20)


def test_at_half_the_yield_the_second_round_is_sized_on_it():
  client = _YieldClient(kept=0.5)
  y = _ladder(client, 64)
  # 20 lists keep 320; the 192 missing need 192 / (32 x 0.5) = 12 lists,
  # 14 with the margin.
  assert client.lists == [20, 14]
  assert len(y.pool) >= _TARGET
  assert y.asked == 34 * _PER_LIST
  counts = _ladder_counts(y, _PER_LIST, _LADDER)
  assert (counts["rounds"], counts["lists"], counts["lists_max"]) == (2, _BASE,
                                                                      20)
  assert counts["yield"] == pytest.approx(len(y.pool) / y.asked, abs=1e-3)


def test_a_sized_ladder_stops_at_the_fixed_ladders_budget():
  """A column that keeps almost nothing: the fixed ladder may ask for
    eight rounds of four lists. The sized one spends that sooner and stops,
    once every escalation level has had its round."""
  levels = len(escalating_sampling())
  budget = 8 * _BASE * _PER_LIST
  fixed = _ladder(_YieldClient(kept=5 / _PER_LIST / _BASE), None)
  assert fixed.attempts == 8 and fixed.asked == budget
  client = _YieldClient(kept=5 / _PER_LIST / 20)
  sized = _ladder(client, 20)
  assert client.lists[0] == 20
  assert sized.attempts == max(levels, math.ceil(budget / (20 * _PER_LIST)))
  assert sized.attempts < fixed.attempts


def test_a_ladders_share_is_the_allowance_over_the_ladders_at_once():
  engine = B1RagEngine()
  engine._ctx = SimpleNamespace(generator_config=DEFAULT_CONFIG)
  assert DEFAULT_CONFIG.free_text.pool_max_sequences == 24
  assert engine._lists_cap(1) == 24 and engine._lists_cap(4) == 6
  unset = GeneratorConfig.model_validate(
      {"free_text": {
          "pool_max_sequences": None
      }})
  engine._ctx = SimpleNamespace(generator_config=unset)
  assert engine._lists_cap(1) is None and engine._lists_cap(4) is None
  config = GeneratorConfig.model_validate(
      {"free_text": {
          "pool_max_sequences": 72
      }})
  engine._ctx = SimpleNamespace(generator_config=config)
  assert engine._lists_cap(1) == 72
  assert engine._lists_cap(4) == 18
  assert engine._lists_cap(100) == 1


def test_the_allowance_is_a_positive_count_or_unset():
  with pytest.raises(ValueError, match="pool_max_sequences"):
    GeneratorConfig.model_validate({"free_text": {"pool_max_sequences": 0}})
