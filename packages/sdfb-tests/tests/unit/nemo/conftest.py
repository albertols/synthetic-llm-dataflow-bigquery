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
"""A small table and its rows for the `b5_nemo_safe_synthesizer` Beam tests.
"""

# Test module: pytest fixtures are intentional.
# pylint: disable=redefined-outer-name

from __future__ import annotations

import socket

import pytest
from sdfb_beam.dofns.adapters import LOCK_PORT_ENV
from sdfb_beam.dofns.uniqueness import MODE_STREAMING
from sdfb_beam.pipeline import PipelineConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.engines.b5_nemo_safe_synthesizer import ENGINE_NAME
from sdfb_tests.fakes import FakeModelClient

ORDERS_DDL = {
    "table_info": {
        "table_id": "demo.shop.orders"
    },
    "schema": [
        {
            "name": "order_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "customer_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "status",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "quantity",
            "type": "INT64",
            "mode": "NULLABLE"
        },
        {
            "name": "ratio",
            "type": "FLOAT64",
            "mode": "NULLABLE"
        },
        {
            "name": "shipped",
            "type": "BOOL",
            "mode": "NULLABLE"
        },
    ],
    "primary_keys": ["order_id"],
}
MODEL_COLUMNS = ["status", "quantity", "ratio", "shipped"]


def orders_rows(n: int = 240) -> list[dict]:
  return [{
      "order_id": i + 1,
      "customer_id": 900000 + i % 7,
      "status": ("open", "paid", "void")[i % 3],
      "quantity": None if i % 5 == 0 else 1 + i % 4,
      "ratio": round(0.25 * (i % 9), 2),
      "shipped": i % 2 == 0,
  } for i in range(n)]


def orders_config(**updates) -> PipelineConfig:
  """A `b5_nemo_safe_synthesizer` table config over the fake client."""
  values = {
      "table_schema": TableSchema.model_validate(ORDERS_DDL),
      "engine_name": ENGINE_NAME,
      "model_client": FakeModelClient(reference_pool=[{}]),
      "num_rows": 60,
      "batch_size": 30,
      "run_id": "nemo-run",
      "landing_table": "demo.land.orders",
      "identity_columns": ("order_id",),
      "pk_columns": ("order_id",),
      # A declared edge to a parent outside these tests' launches.
      "fk_edges": ({
          "cols": ["customer_id"],
          "ref": "customers"
      },),
      "model_uri": "models/tinyllama-test/v1",
      # The fake echoes source rows, so two generated rows can be equal
      # apart from their key: land them all, these tests are not about
      # duplicates.
      "uniqueness_mode": MODE_STREAMING,
  }
  return PipelineConfig(**{**values, **updates})


@pytest.fixture(autouse=True)
def private_fit_lock(monkeypatch) -> int:
  """A fit lock of this test's own: the machine-wide one may be held by a
    real fit (a local launch running beside the tests), and a test's own
    fits must neither wait on it nor take it."""
  with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
  monkeypatch.setenv(LOCK_PORT_ENV, str(port))
  return port


@pytest.fixture
def rows() -> list[dict]:
  return orders_rows()


@pytest.fixture
def adapters_root(tmp_path) -> str:
  return str(tmp_path / "adapters")
