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
"""Pytest config + shared fixtures.

Design: docs/DESIGN.md §2 Engines; §3 Serving; §6 Throughput
(ADR 0034, 0047, 0052).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import pytest
from sdfb_tests.fixtures import load_ddl, load_reference

# ---------------------------------------------------------------------------
# Opt-in markers: tests that need one machine's local stack (ADR 0047), or
# an optional heavy library (ADR 0052).
# ---------------------------------------------------------------------------

# A test carrying one of these runs only when `-m` names the marker, e.g.
# `pytest -m "local_llm or emulator"`. The documented default selection
# (`-m "not gpu and not gcp"`) names none, so it stays green in CI and on
# a machine with no server, no weights, no emulators and no PyTorch.
# `torch` marks the tests that fit the b3_diffusion model: `pytest -m torch`
# after `uv sync --group dev --extra embedding`.
OPT_IN_MARKERS = ("local_llm", "emulator", "torch")


def pytest_collection_modifyitems(config, items):
  """Skip opt-in tests whose marker the `-m` expression does not name."""
  expression = config.getoption("markexpr") or ""
  for item in items:
    unnamed = [
        m for m in OPT_IN_MARKERS
        if item.get_closest_marker(m) and m not in expression
    ]
    if unnamed:
      names = " and ".join(unnamed)
      item.add_marker(
          pytest.mark.skip(reason=f"opt-in: run with -m naming {names}"))


# ---------------------------------------------------------------------------
# Process-global state isolation.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_b1_pool_cache():
  """B.1's free-text pool cache is deliberately process-lived (it must
    survive Dataflow bundle retries), so tests sharing a reference_digest
    would cross-pollute without this reset."""
  from sdfb_beam.dofns.generate import _reset_engine_registry
  from sdfb_core.engines.b1_rag.engine import clear_free_text_pool_cache

  # The shared-engine registry (ADR 0034) is process-lived for the same
  # reason; tests that build DoFns with equal keys would share engines.
  _reset_engine_registry()
  clear_free_text_pool_cache()
  yield
  clear_free_text_pool_cache()
  _reset_engine_registry()


# ---------------------------------------------------------------------------
# File-backed fixtures (canonical reference data).
# ---------------------------------------------------------------------------


@pytest.fixture
def customers_schema():
  """Narrow customers table loaded from `fixtures/ddl/customers_ddl.json`."""
  return load_ddl("customers")


@pytest.fixture
def customers_reference():
  """10 customer reference rows from `fixtures/reference/customers_reference.json`."""
  return load_reference("customers")


@pytest.fixture
def orders_schema():
  """Wide orders table (STRUCT + REPEATED) from `fixtures/ddl/orders_ddl.json`."""
  return load_ddl("orders")


@pytest.fixture
def orders_reference():
  """5 order reference rows with nested + repeated fields."""
  return load_reference("orders")


# ---------------------------------------------------------------------------
# Inline-dict fixtures (kept for isolated unit tests — small, fast, no I/O).
# ---------------------------------------------------------------------------


@pytest.fixture
def narrow_ddl_dict() -> dict:
  """A small valid `_ddl.json` with 4 columns and a single-column PK.

    Uses canonical BQ JSON-schema keys (`"type"`, not `"field_type"`).
    """
  return {
      "table_info": {
          "table_id": "demo_project.demo_dataset.customers",
          "description": "Test fixture table.",
      },
      "schema": [
          {
              "name": "customer_id",
              "type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "email",
              "type": "STRING",
              "mode": "REQUIRED",
              "max_length": 255,
          },
          {
              "name": "signup_at",
              "type": "TIMESTAMP",
              "mode": "REQUIRED"
          },
          {
              "name": "lifetime_value",
              "type": "NUMERIC",
              "mode": "NULLABLE",
              "precision": 18,
              "scale": 2,
          },
      ],
      "primary_keys": ["customer_id"],
  }


@pytest.fixture
def struct_ddl_dict() -> dict:
  """A `_ddl` with STRUCT + REPEATED columns for recursion tests."""
  return {
      "table_info": {
          "table_id": "demo.orders"
      },
      "schema": [
          {
              "name": "order_id",
              "type": "STRING",
              "mode": "REQUIRED"
          },
          {
              "name":
                  "line_items",
              "type":
                  "RECORD",
              "mode":
                  "REPEATED",
              "fields": [
                  {
                      "name": "sku",
                      "type": "STRING",
                      "mode": "REQUIRED"
                  },
                  {
                      "name": "qty",
                      "type": "INT64",
                      "mode": "REQUIRED"
                  },
              ],
          },
      ],
      "primary_keys": ["order_id"],
  }


@pytest.fixture
def legacy_field_type_ddl_dict() -> dict:
  """A `_ddl` using the `bigquery_ddl_metadata.py` legacy key `"field_type"`."""
  return {
      "table_info": {
          "table_id": "demo.legacy"
      },
      "schema": [
          {
              "name": "id",
              "field_type": "INT64",
              "mode": "REQUIRED"
          },
          {
              "name": "label",
              "field_type": "STRING",
              "mode": "NULLABLE"
          },
      ],
      "primary_keys": ["id"],
  }
