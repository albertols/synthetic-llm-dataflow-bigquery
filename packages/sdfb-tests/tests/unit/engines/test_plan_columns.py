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
"""`GenerationEngine.plan_columns`: how an engine will generate each column,
said before the job from the context alone (ADR 0051).

The launcher records the answer, and the evaluator and the GUI read from it
which columns a model wrote. So it must be what a worker then does: the
last test sets a `b1_rag` engine up for real and checks every column the
build asked the model for, expanded or sampled from a clause against the
plan.

Design: docs/DESIGN.md §5 Fidelity; §11 Evaluation (sdfb-evaluation)
(ADR 0024, 0028, 0051).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import pytest
from sdfb_core.contracts import TableSchema
from sdfb_core.engines import get_engine
from sdfb_core.engines.base import GenerationContext, GenerationEngine
from sdfb_core.engines.generation_plan import (
    CONSTRAINT_PREFIX,
    FOREIGN_KEY,
    MODEL_POOL,
    SHAPE_EXPANSION,
    clear_generation_plan_log,
)

_PATTERN = ('{"llm_prompt_constraint": {"format": "postal code", '
            '"pattern": "^[0-9]{5}$"}}')
# `route: llm` sends a column to the model whatever its shape (ADR 0024).
_ASK_THE_MODEL = ('{"llm_prompt_constraint": {"format": "a street name", '
                  '"route": "llm"}}')
_SCHEMA = TableSchema.model_validate({
    "table_info": {
        "table_id": "p.d.shops"
    },
    "schema": [
        {
            "name": "shop_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "owner_id",
            "type": "INT64",
            "mode": "NULLABLE"
        },
        {
            "name": "amount",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "status",
            "type": "STRING",
            "mode": "NULLABLE"
        },
        {
            "name": "street",
            "type": "STRING",
            "mode": "NULLABLE",
            "description": _ASK_THE_MODEL
        },
        {
            "name": "reference",
            "type": "STRING",
            "mode": "NULLABLE"
        },
        {
            "name": "postal_code",
            "type": "STRING",
            "mode": "NULLABLE",
            "description": _PATTERN
        },
    ],
})
_WORDS = ("Alder", "Birch", "Cedar", "Dogwood", "Elm", "Fir", "Ginkgo", "Hazel")


def _street(i: int) -> str:
  """Prose, a different one each row, of three or four words: nothing a
    shape describes."""
  first, second, third = _WORDS[i % 8], _WORDS[(i // 8) % 8], _WORDS[(i // 64) %
                                                                     8]
  tail = " lane" if i % 2 else " old market road"
  return f"{first} {second.lower()} by the {third.lower()}{tail}"


def _rows(count: int = 240) -> list[dict]:
  return [
      {
          "shop_id": i,
          "owner_id": i % 7,
          "amount": round(10 + i * 1.37, 2),
          "status": ("open", "closed", "moved")[i % 3],
          # Long, nearly all distinct: free text.
          "street": _street(i),
          # No whitespace, varying positions: an identifier-like shape mix.
          "reference": f"RF-{i:05d}-{chr(65 + i % 26)}{chr(65 + (i * 7) % 26)}",
          "postal_code": f"{10000 + i * 37:05d}",
      } for i in range(count)
  ]


def _context(**extra) -> GenerationContext:
  return GenerationContext(
      table_schema=_SCHEMA,
      reference_rows=_rows(),
      reference_digest="digest-plan",
      fk_edges=[{
          "cols": ["owner_id"]
      }],
      **extra)


@pytest.fixture(autouse=True)
def _fresh_state():
  clear_generation_plan_log()
  yield
  clear_generation_plan_log()


def test_an_engine_that_does_not_say_plans_nothing():

  class Silent(GenerationEngine):
    name = "silent"

    def setup(self, model_client, ctx):
      del model_client, ctx

    def generate_batch(self, n, cfg):
      del n, cfg
      return iter(())

    def teardown(self):
      pass

  assert not Silent().plan_columns(_context())


def test_b1_says_where_each_text_column_comes_from():
  plan = get_engine("b1_rag")().plan_columns(_context())
  assert list(plan) == sorted(plan)
  assert plan["amount"] == "numeric" and plan["status"] == "categorical"
  assert plan["owner_id"] == FOREIGN_KEY
  # The model writes it: its clause asks for the model and defines no
  # value space of its own.
  assert plan["street"] == MODEL_POOL
  # A clause that defines the value space is sampled from it (ADR 0028).
  assert plan["postal_code"] == CONSTRAINT_PREFIX + "pattern"
  # An identifier-like shape mix is expanded, or generated from its template.
  assert plan["reference"] in (SHAPE_EXPANSION, "shaped_identifier")


def test_b1_reads_the_launchs_expansion_and_constraint_switches():
  engine = get_engine("b1_rag")
  off = engine().plan_columns(_context(freetext_expansion="off"))
  assert off["reference"] in (MODEL_POOL, "shaped_identifier")
  unconstrained = engine().plan_columns(_context(prompt_constraints=False))
  assert unconstrained["postal_code"] == MODEL_POOL


def test_b2_names_its_columns_with_its_own_labels():
  plan = get_engine("b2_library")().plan_columns(_context())
  assert set(plan) == {c.name for c in _SCHEMA.columns}
  assert plan["owner_id"] == FOREIGN_KEY
  assert plan["street"] == MODEL_POOL
  assert plan["amount"] == "numeric"


class _Lists:
  """A model that answers every pool request with new values."""

  def __init__(self) -> None:
    self.calls = 0

  def generate_json(self, prompt, json_schema, **kwargs):
    del prompt, json_schema
    out = []
    for _ in range(int(kwargs.get("n") or 1)):
      self.calls += 1
      out.append({
          "values": [
              f"Linden walk number {self.calls} house {k}" for k in range(32)
          ]
      })
    return out


def test_the_plan_is_what_a_worker_then_does():
  ctx = _context()
  plan = get_engine("b1_rag")().plan_columns(ctx)
  engine = get_engine("b1_rag")()
  engine.setup(_Lists(), ctx)
  try:
    sources = dict(engine._pool_sources)
  finally:
    engine.teardown()
  asked = {
      column for column, source in sources.items()
      if source in ("llm_ladder", "store", "process_cache", "binary_fallback")
  }
  assert asked == {c for c, route in plan.items() if route == MODEL_POOL}
  assert {c for c, s in sources.items() if s == "expansion_no_pool"
         } == {c for c, route in plan.items() if route == SHAPE_EXPANSION}
  assert {
      CONSTRAINT_PREFIX + s for c, s in sources.items() if c == "postal_code"
  } == {plan["postal_code"]}
