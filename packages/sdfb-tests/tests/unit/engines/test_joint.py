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
"""What ties a row together, engine-free (`sdfb_core.engines.joint`).

What is pinned:

  - the normal table: its two directions are inverses, and it agrees with
    `math.erf` far below what a rank transform can tell apart
  - coupled uniforms are uniform one by one and dependent together, and a
    seed repeats them
  - a discrete column that is a function of another comes back tied to it:
    scoring whole intervals understates a correlation, and the fit puts
    back what it loses
  - two copies of one column do not break the factorisation
  - a column with no order of its own is ordered along the latent it
    explains best
  - relations: a gap is derived only for a pair that is ordered AND tight; a
    total finds its parts, a flat fee among them, and the amount it has no
    column for; a looked-up column must be a function, not a tendency; two
    columns that fix each other keep one direction
  - derive: a drawn batch obeys its rules through any engine's cells, and a
    row keeps its own NULLs
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from sdfb_core.engines.joint import (
    correlation,
    fit,
    nominal_order,
    normal,
    rank_scores,
    state_scores,
)
from sdfb_core.engines.joint import derive, propose
from sdfb_core.engines.joint import relations as rules

N = 6_000


def _rank_correlation(a: np.ndarray, b: np.ndarray) -> float:
  return float(np.corrcoef(a.argsort().argsort(), b.argsort().argsort())[0, 1])


# ---------------------------------------------------------------------------
# the normal table
# ---------------------------------------------------------------------------
def test_the_normal_table_is_its_own_inverse_and_agrees_with_erf():
  z = np.linspace(-5.5, 5.5, 1_001)
  assert np.abs(normal.ppf(normal.cdf(z)) - z).max() < 1e-6
  exact = np.asarray([0.5 * (1 + math.erf(x / math.sqrt(2))) for x in z])
  assert np.abs(normal.cdf(z) - exact).max() < 1e-7
  # Outside the table the CDF is clamped, never past 0 or 1.
  assert 0.0 < normal.cdf(np.asarray([-50.0]))[0] < 1e-8
  assert np.isfinite(normal.ppf(np.asarray([0.0, 1.0]))).all()


def test_an_interval_scores_the_mean_of_a_normal_over_it():
  half = math.sqrt(2 / math.pi)  # E|Z|
  means = normal.interval_mean(
      np.asarray([0.0, 0.5, 0.0]), np.asarray([0.5, 1.0, 1.0]))
  assert means == pytest.approx([-half, half, 0.0], abs=1e-6)
  # A sliver scores its midpoint.
  sliver = normal.interval_mean(np.asarray([0.69995]), np.asarray([0.70005]))
  assert sliver[0] == pytest.approx(normal.ppf(np.asarray([0.7]))[0], abs=1e-4)


# ---------------------------------------------------------------------------
# scores and the coupling
# ---------------------------------------------------------------------------
def test_tied_values_share_one_score_and_missing_ones_stay_missing():
  values = np.asarray([0.0, 0.0, 0.0, np.nan, 5.0, 7.0])
  scores = rank_scores(values)
  assert np.isnan(scores[3])
  assert scores[0] == scores[1] == scores[2] < scores[4] < scores[5]
  assert rank_scores(np.asarray([np.nan, np.nan])).tolist() != [0.0, 0.0]


def test_coupled_uniforms_are_uniform_alone_and_dependent_together():
  rng = np.random.default_rng(1)
  a = rng.lognormal(size=N)
  b = a * 1.3 + rng.normal(scale=0.3, size=N)
  free = rng.normal(size=N)
  coupling = fit({
      "a": rank_scores(a),
      "b": rank_scores(b),
      "free": rank_scores(free)
  })
  drawn = coupling.uniforms(np.random.default_rng(2), 100_000)
  assert drawn.shape == (100_000, 3)
  assert drawn.mean(axis=0) == pytest.approx([0.5] * 3, abs=0.01)
  assert drawn.var(axis=0) == pytest.approx([1 / 12] * 3, abs=0.003)
  kept = _rank_correlation(drawn[:, 0], drawn[:, 1])
  assert kept == pytest.approx(_rank_correlation(a, b), abs=0.03)
  # Nothing is invented between columns that were independent.
  assert abs(_rank_correlation(drawn[:, 0], drawn[:, 2])) < 0.03
  assert coupling.index("b") == 1


def test_a_seed_repeats_a_draw_and_another_seed_does_not():
  coupling = fit({
      "a": rank_scores(np.arange(50.0)),
      "b": rank_scores(np.arange(50.0)[::-1].copy())
  })
  first = coupling.uniforms(np.random.default_rng(7), 20)
  assert np.array_equal(first, coupling.uniforms(np.random.default_rng(7), 20))
  assert not np.array_equal(first,
                            coupling.uniforms(np.random.default_rng(8), 20))


def test_a_discrete_function_of_a_column_comes_back_tied_to_it():
  """A category that is `a` cut in two is fully determined by `a`. Its
    score is one number per half, so the plain correlation with `a` is 0.8,
    not 1; drawn at 0.8 the two would disagree on one row in five."""
  rng = np.random.default_rng(3)
  a = rng.normal(size=N)
  cut = (a > np.median(a)).astype(int)
  null = cut == 0  # a NULL block that is a function of the category
  scores = {
      "a": rank_scores(a),
      "cut": state_scores(cut, np.asarray([0.5, 0.5])),
      "null": state_scores(np.where(null, 0, 1), np.asarray([0.5, 0.5])),
  }
  matrix = correlation(scores)
  assert matrix[0, 1] > 0.98 and matrix[1, 2] > 0.99
  drawn = fit(scores).uniforms(np.random.default_rng(4), 50_000)
  agree = ((drawn[:, 0] > 0.5) == (drawn[:, 1] > 0.5)).mean()
  assert agree > 0.95
  together = ((drawn[:, 1] < 0.5) == (drawn[:, 2] < 0.5)).mean()
  assert together > 0.99


def test_two_copies_of_a_column_still_have_a_factor():
  a = np.random.default_rng(5).normal(size=500)
  coupling = fit({"a": rank_scores(a), "copy": rank_scores(a.copy())})
  drawn = coupling.uniforms(np.random.default_rng(6), 5_000)
  assert np.abs(drawn[:, 0] - drawn[:, 1]).max() < 0.01


def test_a_pair_seen_together_on_too_few_rows_is_left_independent():
  rng = np.random.default_rng(9)
  a = rng.normal(size=400)
  b = np.full(400, np.nan)
  b[:10] = a[:10]  # perfectly tied, on ten rows
  flat = np.zeros(400)
  matrix = correlation({
      "a": rank_scores(a),
      "b": rank_scores(b),
      "flat": rank_scores(flat)
  })
  assert matrix[0, 1] == 0.0
  assert matrix[0, 2] == matrix[1, 2] == 0.0
  assert np.linalg.eigvalsh(matrix).min() > 0


def test_a_nominal_column_is_ordered_along_the_latent_it_explains_best():
  """Three states that are thirds of `a`, numbered in no order of `a`'s:
    the order comes back as `a`'s, whichever latent is listed first, and a
    column no latent tells apart keeps the order it has."""
  rng = np.random.default_rng(6)
  a = rng.normal(size=N)
  low, high = np.quantile(a, [1 / 3, 2 / 3])
  codes = np.where(a > high, 0, np.where(a < low, 1, 2))  # high, low, middle
  scores = {
      "noise": rank_scores(rng.normal(size=N)),
      "own": state_scores(codes, np.full(3, 1 / 3)),
      "a": rank_scores(a),
  }
  assert nominal_order(codes, scores, own="own").tolist() == [1, 2, 0]
  # Its own latent would explain it perfectly, and says nothing.
  assert nominal_order(codes, {"own": scores["own"]}, own="own") is None
  # Rows with no state are left out; two states need no order.
  codes[:100] = -1
  assert nominal_order(codes, scores, own="own").tolist() == [1, 2, 0]
  assert nominal_order(np.minimum(codes, 1), scores, own="own") is None
  flat = {"flat": np.zeros(N)}
  assert nominal_order(codes, flat) is None


# ---------------------------------------------------------------------------
# relations
# ---------------------------------------------------------------------------
def _instants(rng, n=N):
  start = 1_650_000_000.0  # two months of seconds
  opened = start + rng.uniform(0, 60 * 86_400, size=n)
  gap = rng.gamma(2.0, 600.0, size=n)  # minutes, not months
  return opened, opened + gap


def test_a_gap_is_derived_for_a_pair_that_is_ordered_and_tight():
  rng = np.random.default_rng(11)
  opened, closed = _instants(rng)
  unrelated = 1_650_000_000.0 + rng.uniform(0, 60 * 86_400, size=N)
  found = rules.discover([
      rules.Column("opened", rules.INSTANT, axis=opened),
      rules.Column("closed", rules.INSTANT, axis=closed),
      rules.Column("unrelated", rules.INSTANT, axis=unrelated),
  ])
  assert len(found) == 1
  lag = found[0]
  assert (lag.kind, lag.target, lag.base) == ("lag", "closed", "opened")
  assert lag.gaps.size == N and (np.diff(lag.gaps) >= 0).all()
  drawn = rules.draw_from(lag.gaps, np.random.default_rng(1).random(10_000))
  assert drawn.min() >= lag.gaps[0] and drawn.max() <= lag.gaps[-1]
  assert np.median(drawn) == pytest.approx(np.median(lag.gaps), rel=0.05)


def test_columns_that_are_only_correlated_get_no_gap():
  """`distance <= fare` on every row, and the difference is as wide as the
    fare: that is two columns that move together, the copula's business."""
  rng = np.random.default_rng(12)
  distance = rng.gamma(2.0, 2.0, size=N)
  fare = 3.0 + 2.5 * distance + rng.gamma(2.0, 1.0, size=N)
  assert not rules.discover([
      rules.Column("distance", rules.NUMBER, axis=distance, scale=2),
      rules.Column("fare", rules.NUMBER, axis=fare, scale=2),
  ])


def test_a_total_finds_its_parts_a_flat_fee_and_the_amount_it_has_no_column_for(
):
  rng = np.random.default_rng(13)
  fare = np.round(rng.gamma(2.0, 8.0, size=N), 2)
  tip = np.round(np.where(rng.random(N) < 0.4, 0.0, fare * 0.2), 2)
  # A fee that is the same on nearly every row: no variance to fit on.
  fee = np.where(rng.random(N) < 0.97, 0.5, 0.0)
  airport = np.where(rng.random(N) < 0.05, 1.25, 0.0)
  airport[:200] = np.nan  # NULL on some rows: adds nothing there
  hidden = np.where(rng.random(N) < 0.6, 2.5, 0.0)  # no column holds it
  total = np.round(fare + tip + fee + np.nan_to_num(airport) + hidden, 2)
  other = rng.gamma(2.0, 3.0, size=N)
  found = rules.discover([
      rules.Column("fare", rules.NUMBER, axis=fare, scale=2),
      rules.Column("tip", rules.NUMBER, axis=tip, scale=2),
      rules.Column("fee", rules.CATEGORY, axis=fee, keys=fee.tolist(), scale=2),
      rules.Column(
          "airport",
          rules.CATEGORY,
          axis=airport,
          keys=[None if np.isnan(v) else v for v in airport.tolist()],
          scale=2),
      rules.Column("total", rules.NUMBER, axis=total, scale=2),
      rules.Column("other", rules.NUMBER, axis=other, scale=2),
  ])
  total_rule = next(r for r in found if r.kind == "sum")
  assert total_rule.target == "total"
  # The plain sum: every part added, none taken away.
  assert dict(total_rule.parts) == {"fare": 1, "tip": 1, "fee": 1, "airport": 1}
  assert set(np.unique(total_rule.rests).tolist()) == {0.0, 2.5}
  assert total_rule.support == 1.0
  # A rest is one of the observed ones, never a value in between.
  drawn = rules.step_from(total_rule.rests,
                          np.random.default_rng(2).random(5_000))
  assert set(np.unique(drawn).tolist()) == {0.0, 2.5}
  assert (drawn == 2.5).mean() == pytest.approx(0.6, abs=0.03)


def test_an_integer_column_that_is_the_month_of_an_instant_is_read_off_it():
  rng = np.random.default_rng(14)
  opened, _ = _instants(rng)
  month = rules.calendar_part(opened, "month")
  year = rules.calendar_part(opened, "year")
  assert set(np.unique(year).tolist()) == {2022.0}
  found = rules.discover([
      rules.Column("opened", rules.INSTANT, axis=opened),
      rules.Column(
          "month",
          rules.CATEGORY,
          axis=month,
          keys=[int(m) for m in month],
          integral=True),
  ])
  assert len(found) == 1
  part = found[0]
  assert (part.kind, part.target, part.base,
          part.part) == ("calendar_part", "month", "opened", "month")
  stamps = np.asarray([0.0, 86_400.0 * 45 + 3_600.0 * 5, np.nan])
  assert rules.calendar_part(stamps, "day")[:2].tolist() == [1.0, 15.0]
  assert rules.calendar_part(stamps, "hour")[1] == 5.0
  assert np.isnan(rules.calendar_part(stamps, "month")[2])


def _codes(rng, exceptions: float):
  code = [f"C{int(i)}" for i in rng.integers(0, 12, size=N)]
  label = [f"label of {c}" for c in code]
  stray = rng.random(N) < exceptions
  label = ["label of C0" if s else v for s, v in zip(stray, label, strict=True)]
  return code, label


def test_a_looked_up_column_must_be_a_function_not_a_tendency():
  rng = np.random.default_rng(15)
  code, label = _codes(rng, exceptions=0.0)
  found = rules.discover([
      rules.Column("code", rules.CATEGORY, keys=code),
      rules.Column("label", rules.CATEGORY, keys=label),
  ])
  # Each fixes the other; one direction is kept, the first found.
  assert len(found) == 1
  rule = found[0]
  assert rule.kind == "determines"
  assert {rule.target, rule.base} == {"code", "label"}
  key = "C3" if rule.base == "code" else "label of C3"
  values, upper = rule.table[key]
  assert len(values) == 1 and upper[-1] == pytest.approx(1.0)

  code, label = _codes(rng, exceptions=0.02)  # holds on 98 % of the rows
  assert not rules.discover([
      rules.Column("code", rules.CATEGORY, keys=code),
      rules.Column("label", rules.CATEGORY, keys=label),
  ])


def test_relations_come_out_sources_first():
  rng = np.random.default_rng(16)
  opened, closed = _instants(rng)
  month = rules.calendar_part(closed, "month")
  found = rules.discover([
      rules.Column(
          "month",
          rules.CATEGORY,
          axis=month,
          keys=[int(m) for m in month],
          integral=True),
      rules.Column("closed", rules.INSTANT, axis=closed),
      rules.Column("opened", rules.INSTANT, axis=opened),
  ])
  by_target = [r.target for r in found]
  # `month` reads `closed`, which is itself computed from `opened`.
  assert set(by_target) == {"closed", "month"}
  month_rule = next(r for r in found if r.target == "month")
  if month_rule.base == "closed":
    assert by_target.index("closed") < by_target.index("month")
  assert rules.summary(found)["relations_lag"] == 1


# ---------------------------------------------------------------------------
# derive: a drawn batch made to obey the rules, whatever the engine
# ---------------------------------------------------------------------------
class _PlainCells:
  """The simplest engine there is: every cell is a float or None."""

  def axis(self, name, cells):
    del name
    return np.asarray([np.nan if c is None else float(c) for c in cells])

  def cell(self, name, number):
    return round(number) if name == "month" else number


def test_a_batch_is_made_to_obey_its_rules_and_keeps_its_own_nulls():
  rng = np.random.default_rng(13)
  opened, closed = _instants(rng)
  views = [
      rules.Column("opened", rules.INSTANT, axis=opened),
      rules.Column("closed", rules.INSTANT, axis=closed),
      rules.Column(
          "month",
          rules.NUMBER,
          axis=rules.calendar_part(opened, "month"),
          integral=True),
  ]
  found = rules.discover(views)
  assert sorted(derive.named(r) for r in found) == [
      "closed<-lag(opened)", "month<-calendar_part(opened)"
  ]
  # What a lag still draws has a latent, named for its target; a calendar
  # part draws nothing.
  parts = derive.part_scores(found, views)
  assert list(parts) == ["closed"]
  latent, scores = parts["closed"]
  assert latent == "lag:closed" and scores.shape == opened.shape
  assert _rank_correlation(scores, closed - opened) > 0.999
  # A batch drawn column by column: every rule broken somewhere.
  n = 500
  columns = {
      "opened": rng.choice(opened, size=n).tolist(),
      "closed": rng.choice(closed, size=n).tolist(),
      "month": [0.0] * n,
  }
  columns["closed"][0] = None  # the column's own NULL
  columns["opened"][1] = None  # a source that is NULL
  kept = columns["closed"][1]
  derive.apply(found, columns, {"closed": rng.random(n)}, _PlainCells(), rng)
  assert columns["closed"][0] is None and columns["closed"][1] == kept
  rows = range(2, n)
  assert all(columns["closed"][i] >= columns["opened"][i] for i in rows)
  months = rules.calendar_part(np.asarray(columns["opened"][2:]), "month")
  assert [columns["month"][i] for i in rows] == months.tolist()
  assert columns["month"][1] == 0.0
  # A relation whose columns the batch does not hold is left alone.
  derive.apply(found, {"closed": [1.0]}, {}, _PlainCells(), rng)


# ---------------------------------------------------------------------------
# proposals: a model's guesses, held to the data
# ---------------------------------------------------------------------------
def test_an_answer_can_only_name_the_tables_own_columns():
  schema = propose.schema(["opened", "closed", "total"])
  item = schema["properties"]["relations"]["items"]["properties"]
  assert item["target"]["enum"] == ["opened", "closed", "total"]
  assert item["sources"]["items"]["enum"] == ["opened", "closed", "total"]
  assert item["kind"]["enum"] == list(propose.KINDS)


def test_a_prompt_names_the_columns_and_shows_shortened_rows():
  cards = [
      propose.Card("opened", "TIMESTAMP", "When the account was opened."),
      propose.Card("note", "STRING", "x" * 500),
  ]
  text = propose.prompt(cards, [{"opened": "2022-03-01", "note": "n" * 90}])
  assert "- opened (TIMESTAMP): When the account was opened." in text
  assert "x" * 200 not in text and "n" * 40 not in text
  assert "opened=2022-03-01" in text
  for kind in propose.KINDS:
    assert f"- {kind}:" in text


def test_only_well_formed_guesses_over_known_columns_are_kept():
  columns = ["opened", "closed", "total", "fare", "tip"]
  answers = [
      {
          "relations": [
              {
                  "kind": "lag",
                  "target": "closed",
                  "sources": ["opened", "fare"]
              },
              {
                  "kind": "sum",
                  "target": "total",
                  "sources": ["fare", "tip"]
              },
              {
                  "kind": "sum",
                  "target": "total",
                  "sources": ["tip", "fare"]
              },
              {
                  "kind": "lag",
                  "target": "closed",
                  "sources": ["ghost"]
              },
              {
                  "kind": "magic",
                  "target": "closed",
                  "sources": ["opened"]
              },
              {
                  "kind": "lag",
                  "target": "closed",
                  "sources": ["closed"]
              },
              "not a relation",
          ]
      },
      {
          "something": "else"
      },
      "not an answer",
  ]
  found = propose.parse(answers, columns)
  assert [(c.kind, c.target, c.sources) for c in found] == [
      # One source for every kind but a sum; the same sum written twice once.
      ("lag", "closed", ("opened",)),
      ("sum", "total", ("fare", "tip")),
  ]
  assert propose.loads(propose.dumps(found), columns) == found
  assert not propose.loads("not json", columns)


class _Guess:

  def __init__(self, kind, target, *sources):
    self.kind, self.target, self.sources = kind, target, sources


def test_a_proposed_order_is_kept_however_wide_the_gap_when_it_holds():
  """A search needs a gap to be tight to tell a rule from a correlation. A
    proposal says which it is; the data only has to bear the order out."""
  rng = np.random.default_rng(31)
  opened = 1_600_000_000.0 + rng.uniform(0, 300 * 86_400, size=N)
  renewed = opened + rng.uniform(0, 400 * 86_400, size=N)  # as wide as it
  columns = [
      rules.Column("opened", rules.INSTANT, axis=opened),
      rules.Column("renewed", rules.INSTANT, axis=renewed),
  ]
  assert not rules.discover(columns)
  kept = rules.verify([_Guess("lag", "renewed", "opened")], columns)
  assert [(r.kind, r.target, r.base) for r in kept] == [("lag", "renewed",
                                                         "opened")]
  # The same guess the wrong way round does not hold on the rows.
  assert not rules.verify([_Guess("lag", "opened", "renewed")], columns)


def test_a_wrong_guess_changes_nothing():
  rng = np.random.default_rng(32)
  a = np.round(rng.gamma(2.0, 5.0, size=N), 2)
  b = np.round(rng.gamma(2.0, 5.0, size=N), 2)
  c = np.round(rng.gamma(2.0, 5.0, size=N), 2)
  label = [f"L{int(i)}" for i in rng.integers(0, 9, size=N)]
  other = [f"M{int(i)}" for i in rng.integers(0, 9, size=N)]
  columns = [
      rules.Column("a", rules.NUMBER, axis=a, scale=2),
      rules.Column("b", rules.NUMBER, axis=b, scale=2),
      rules.Column("c", rules.NUMBER, axis=c, scale=2),
      rules.Column("label", rules.CATEGORY, keys=label),
      rules.Column("other", rules.CATEGORY, keys=other),
  ]
  guesses = [
      _Guess("sum", "c", "a", "b"),  # three unrelated amounts
      _Guess("lag", "b", "a"),  # no order between them
      _Guess("determines", "other", "label"),  # two unrelated codes
      _Guess("calendar_part", "a", "b"),  # not even an instant
      _Guess("sum", "c", "ghost"),  # a column no rule reads
  ]
  assert not rules.verify(guesses, columns)


def test_a_proposal_fills_what_the_search_did_not_find_and_no_more():
  rng = np.random.default_rng(33)
  opened, closed = _instants(rng)
  renewed = opened + rng.uniform(0, 400 * 86_400, size=N)
  columns = [
      rules.Column("opened", rules.INSTANT, axis=opened),
      rules.Column("closed", rules.INSTANT, axis=closed),
      rules.Column("renewed", rules.INSTANT, axis=renewed),
  ]
  found = rules.discover(columns)
  proposed = rules.verify(
      [
          _Guess("lag", "renewed", "opened"),
          _Guess("lag", "closed", "renewed"),  # does not hold: dropped
      ],
      columns)
  both = rules.merged(found, proposed)
  assert {(r.target, r.base) for r in both} == {("closed", "opened"),
                                                ("renewed", "opened")}
  # `closed` keeps the relation that was read off the data.
  assert next(r for r in both if r.target == "closed") is found[0]
