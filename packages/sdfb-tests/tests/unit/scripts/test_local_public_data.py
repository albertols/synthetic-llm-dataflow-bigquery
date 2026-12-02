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
"""The local stack's public data (`scripts/local/public_data.py`), offline.

No network and no emulator: the tables here are a few dozen rows built in
memory with thelook_ecommerce's keys. What is pinned:

  - a subset is closed under every foreign key, composite ones as tuples,
    and the same request gives the same rows
  - nothing is loaded from a set with a duplicate key or an orphan
  - a download that is not the pinned object never becomes the cached copy
  - the three relationship models a local launch can name declare only keys
    the data is verified for, and resolve to the roles the guide says

The download itself and the load into the emulator are exercised by
`tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import datetime
import importlib
import io
import json
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sdfb_core.contracts.relationships import RelationshipRegistry

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"
_DSG_MODEL = _REPO / "config/relationships/gcp_public_fk_example.yaml"
_STAR_MODEL = _LOCAL / "relationships/thelook_star.yaml"
_INVENTORY_MODEL = _LOCAL / "relationships/thelook_inventory.yaml"


@pytest.fixture(scope="module")
def public_data():
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module("public_data")


@pytest.fixture
def tables():
  """Twenty users with thelook_ecommerce's keys, every foreign key valid."""
  centers = [1, 2, 3]
  products = list(range(1, 13))
  center_of = {p: centers[p % 3] for p in products}
  users = list(range(1, 21))
  orders = list(range(1, 31))
  user_of = {o: users[(o * 7) % 20] for o in orders}
  items = list(range(1, 41))
  product_of = {i: products[i % 12] for i in items}
  order_of = {i: orders[i % 30] for i in items}
  when = datetime.datetime(2024, 5, 17, 9, 30, 0, 250000)
  return {
      "distribution_centers":
          pa.table({
              "id": centers,
              "name": [f"center {c}" for c in centers]
          }),
      "products":
          pa.table({
              "id": products,
              "retail_price": [9.5 + p for p in products],
              "distribution_center_id": [center_of[p] for p in products],
          }),
      "users":
          pa.table({
              "id": users,
              "created_at": pa.array([when] * len(users), pa.timestamp("us")),
          }),
      "orders":
          pa.table({
              "order_id": orders,
              "user_id": [user_of[o] for o in orders],
          }),
      "inventory_items":
          pa.table({
              "id": [100 + i for i in items],
              "product_id": [product_of[i] for i in items],
              "product_distribution_center_id": [
                  center_of[product_of[i]] for i in items
              ],
          }),
      "order_items":
          pa.table({
              "id": items,
              "order_id": [order_of[i] for i in items],
              "user_id": [user_of[order_of[i]] for i in items],
              "product_id": [product_of[i] for i in items],
              "inventory_item_id": [100 + i for i in items],
          }),
  }


def _with_row(table: pa.Table, **values) -> pa.Table:
  row = pa.table({name: [values[name]] for name in table.column_names},
                 schema=table.schema)
  return pa.concat_tables([table, row])


def test_every_row_with_its_parents_is_kept(public_data, tables):
  kept = public_data.closed_subset(tables, None)
  assert {
      n: t.num_rows for n, t in kept.items()
  } == {
      n: t.num_rows for n, t in tables.items()
  }
  public_data.verify(kept)


@pytest.mark.parametrize("users", [1, 5, 19])
def test_a_subset_is_closed_under_every_foreign_key(public_data, tables, users):
  subset = public_data.closed_subset(tables, users)
  assert subset["users"].num_rows == users
  assert public_data.problems(subset) == []
  # A dimension is kept whole, and nothing is emptied on the way down.
  assert subset["distribution_centers"].num_rows == 3
  assert all(table.num_rows for table in subset.values())
  # Only what the sampled users reach: fewer rows than the source.
  assert subset["orders"].num_rows < tables["orders"].num_rows


def test_a_subset_spreads_over_the_id_range(public_data, tables):
  ids = public_data.closed_subset(tables, 4)["users"].column("id").to_pylist()
  assert ids == [1, 6, 11, 16]


def test_the_same_request_gives_the_same_rows(public_data, tables):
  first = public_data.closed_subset(tables, 7)
  again = public_data.closed_subset(tables, 7)
  assert all(first[name].equals(again[name]) for name in first)
  shuffled = {
      name: table.take(list(reversed(range(table.num_rows))))
      for name, table in tables.items()
  }
  reordered = public_data.closed_subset(shuffled, 7)
  assert all(first[name].equals(reordered[name]) for name in first)


def test_a_row_whose_tuple_has_no_parent_is_dropped(public_data, tables):
  """Composite keys match as tuples: this item's order exists and so does
    its user, but that order belongs to another user."""
  order = tables["orders"].slice(0, 1).to_pylist()[0]
  wrong_user = order["user_id"] % 20 + 1
  tables["order_items"] = _with_row(
      tables["order_items"],
      id=999,
      order_id=order["order_id"],
      user_id=wrong_user,
      product_id=2,
      inventory_item_id=101)
  (problem,) = public_data.problems(tables)
  assert problem.startswith("order_items(order_id, user_id) -> orders")
  kept = public_data.closed_subset(tables, None)
  assert 999 not in kept["order_items"].column("id").to_pylist()
  public_data.verify(kept)


def test_dropping_an_orphan_cascades_to_its_children(public_data, tables):
  tables["orders"] = _with_row(tables["orders"], order_id=500, user_id=777)
  tables["order_items"] = _with_row(
      tables["order_items"],
      id=998,
      order_id=500,
      user_id=777,
      product_id=2,
      inventory_item_id=101)
  kept = public_data.closed_subset(tables, None)
  assert 500 not in kept["orders"].column("order_id").to_pylist()
  assert 998 not in kept["order_items"].column("id").to_pylist()
  public_data.verify(kept)


def test_verify_names_a_duplicate_key_and_an_orphan(public_data, tables):
  tables["users"] = _with_row(
      tables["users"], id=1, created_at=datetime.datetime(2024, 1, 1))
  tables["products"] = _with_row(
      tables["products"], id=77, retail_price=1.0, distribution_center_id=9)
  with pytest.raises(public_data.IntegrityError) as raised:
    public_data.verify(tables)
  message = str(raised.value)
  assert "users.id: 1 duplicate" in message
  assert ("products(distribution_center_id) -> distribution_centers(id): "
          "1 orphans") in message


def test_every_pinned_table_has_a_key_and_a_public_https_source(public_data):
  assert set(public_data.SNAPSHOT) == set(public_data.PRIMARY_KEYS)
  for name in public_data.SNAPSHOT:
    assert public_data.url(name).startswith(
        "https://storage.googleapis.com/data-analytics-demos/"
        "thelook_ecommerce/")
  for edge in public_data.FOREIGN_KEYS:
    assert {edge.child, edge.parent} <= set(public_data.SNAPSHOT)
    assert len(edge.cols) == len(edge.ref_cols)


class _Response(io.BytesIO):
  """What `urlopen` returns, as far as `fetch` uses it."""

  def __enter__(self):
    return self

  def __exit__(self, *_exc):
    self.close()


def _parquet(table: pa.Table) -> bytes:
  sink = io.BytesIO()
  pq.write_table(table, sink)
  return sink.getvalue()


def test_fetch_caches_the_pinned_bytes_and_downloads_once(
    public_data, tables, tmp_path, monkeypatch):
  payload = {name: _parquet(table) for name, table in tables.items()}
  monkeypatch.setattr(
      public_data, "SNAPSHOT", {
          name: public_data.Snapshot(len(data), public_data._md5(data))
          for name, data in payload.items()
      })
  asked = []

  def opener(url, timeout):
    del timeout
    asked.append(url)
    return _Response(payload[url.rsplit("/", 2)[-2]])

  assert not public_data.cached(tmp_path)
  written = public_data.fetch(tmp_path, opener)
  assert sorted(p.name for p in written) == sorted(
      f"{name}.parquet" for name in payload)
  assert public_data.cached(tmp_path)
  assert public_data.fetch(tmp_path, opener) == []
  assert len(asked) == len(payload)
  read = public_data.read(tmp_path)
  assert read["users"].equals(tables["users"])


def test_fetch_refuses_bytes_that_are_not_the_pinned_object(
    public_data, tmp_path):

  def opener(url, timeout):
    del url, timeout
    return _Response(b"not the export")

  with pytest.raises(public_data.SnapshotMismatchError, match="SNAPSHOT"):
    public_data.fetch(tmp_path, opener)
  assert not list(tmp_path.iterdir())
  with pytest.raises(FileNotFoundError, match=r"public_data\.py fetch"):
    public_data.read(tmp_path)


def test_the_command_says_what_to_run_when_nothing_was_downloaded(
    public_data, tmp_path, monkeypatch, capsys):
  monkeypatch.setattr(public_data, "CACHE", tmp_path)
  assert public_data.main(["check"]) == 1
  captured = capsys.readouterr()
  assert "public_data.py fetch" in captured.err
  assert "Traceback" not in captured.err


def test_a_table_becomes_a_nullable_bigquery_schema(public_data, tables):
  assert public_data.bigquery_schema(tables["users"]) == [
      {
          "name": "id",
          "type": "INT64",
          "mode": "NULLABLE"
      },
      {
          "name": "created_at",
          "type": "TIMESTAMP",
          "mode": "NULLABLE"
      },
  ]
  types = [f["type"] for f in public_data.bigquery_schema(tables["products"])]
  assert types == ["INT64", "FLOAT64", "INT64"]
  with pytest.raises(TypeError, match="tags"):
    public_data.bigquery_schema(pa.table({"tags": [[1, 2]]}))


def test_rows_are_written_as_a_load_job_reads_them(public_data):
  table = pa.table({
      "id": [1, 2],
      "price": [1.5, float("nan")],
      "name": ["a\nb", None],
      "at":
          pa.array([datetime.datetime(2024, 5, 17, 9, 30, 0, 250000), None],
                   pa.timestamp("us")),
  })
  lines = public_data.ndjson(table).decode("utf-8").splitlines()
  assert [json.loads(line) for line in lines] == [
      {
          "id": 1,
          "price": 1.5,
          "name": "a\nb",
          "at": "2024-05-17 09:30:00.250000"
      },
      # JSON has no NaN, and a load job rejects the token.
      {
          "id": 2,
          "price": None,
          "name": None,
          "at": None
      },
  ]


def _registry(path: Path) -> RelationshipRegistry:
  return RelationshipRegistry.from_sources([(str(path),
                                             path.read_text(encoding="utf-8"))])


def _roles(registry: RelationshipRegistry, table: str) -> dict[str, str]:
  return {
      "(" + ",".join(edge.cols) + ")->" + edge.ref: role
      for edge, role in registry.edge_roles(table).items()
  }


@pytest.mark.parametrize(
    "path", [_DSG_MODEL, _STAR_MODEL, _INVENTORY_MODEL], ids=lambda p: p.stem)
def test_a_model_declares_only_keys_the_data_is_verified_for(public_data, path):
  """`closed_subset` guarantees `FOREIGN_KEYS` and nothing else, so a model
    edge outside that list would be a promise the seed does not keep."""
  verified = {
      (e.child, e.cols, e.parent, e.ref_cols) for e in public_data.FOREIGN_KEYS
  }
  registry = _registry(path)
  model = registry.model_for("order_items")
  for name, relations in model.tables.items():
    assert relations.pk == (public_data.PRIMARY_KEYS[name],)
    for edge in relations.fk:
      parent = edge.ref.rsplit(".", 1)[-1]
      assert (name, edge.cols, parent, edge.ref_cols) in verified, edge


def test_the_solution_guides_model_is_a_chain_with_an_external_parent():
  registry = _registry(_DSG_MODEL)
  assert registry.component("order_items") == ("users", "orders", "order_items")
  assert _roles(registry, "order_items") == {
      "(order_id,user_id)->orders": "driving",
      "(user_id)->users": "implied",
      "(product_id)->synthetic_data.products": "external",
  }


def test_the_star_model_generates_five_tables_and_an_independent_edge():
  registry = _registry(_STAR_MODEL)
  assert set(registry.component("order_items")) == {
      "distribution_centers", "products", "users", "orders", "order_items"
  }
  assert _roles(registry, "order_items") == {
      "(order_id,user_id)->orders": "driving",
      "(user_id)->users": "implied",
      "(product_id)->products": "independent",
  }
  # The dimension keeps its own size: as a root it would otherwise take the
  # launch's num_rows, and each center brings hundreds of products.
  assert registry.relations("distribution_centers").num_rows == 10


def test_the_inventory_model_is_one_chain_of_driving_edges():
  registry = _registry(_INVENTORY_MODEL)
  assert registry.generation_order(
      registry.component("order_items")) == ("distribution_centers", "products",
                                             "inventory_items", "order_items")
  assert _roles(registry, "inventory_items") == {
      "(product_id,product_distribution_center_id)->products": "driving",
      "(product_distribution_center_id)->distribution_centers": "implied",
  }
  assert _roles(registry, "order_items") == {
      "(inventory_item_id,product_id)->inventory_items": "driving",
      "(product_id)->products": "implied",
  }
  assert registry.relations("distribution_centers").num_rows == 10
