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
"""The fit branch in the DAG: every adapter is fitted once, before any
table generates, and a table whose fit fails does not take the job with it.

DirectRunner over the fake client and the fake trainer: the graph, the
gate, the store and the engine are the real ones.
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=arguments-renamed,protected-access,unused-argument

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path

import apache_beam as beam
from apache_beam.options.pipeline_options import PipelineOptions
from apache_beam.pipeline import PipelineVisitor
from sdfb_beam.dofns import generate as generate_dofns
from sdfb_beam.dofns import telemetry as telemetry_dofns
from sdfb_beam.dofns.telemetry import Telemetry
from sdfb_beam.io.local_sinks import WriteToJsonLines
from sdfb_beam.nemo.fake_trainer import FAKE_LOSSES, FakeAdapterTrainer
from sdfb_beam.nemo.launch import plan_table, serve_adapters
from sdfb_beam.pipeline import (
    FkEdgeSpec,
    TableSpec,
    build_pipeline,
    build_relational_pipeline,
)
from sdfb_core.config.model import DEFAULT_CONFIG
from sdfb_core.contracts import TableSchema
from sdfb_core.engines.b5_nemo_safe_synthesizer import AdapterManifest
from sdfb_core.telemetry import ADAPTER_FIT_COLUMNS, SERVING_TELEMETRY_COLUMNS

from .conftest import MODEL_COLUMNS, orders_config, orders_rows

_CUSTOMERS_DDL = {
    "table_info": {
        "table_id": "demo.shop.customers"
    },
    "schema": [
        {
            "name": "customer_id",
            "type": "INT64",
            "mode": "REQUIRED"
        },
        {
            "name": "tier",
            "type": "STRING",
            "mode": "REQUIRED"
        },
        {
            "name": "active",
            "type": "BOOL",
            "mode": "NULLABLE"
        },
    ],
    "primary_keys": ["customer_id"],
}


def _customers_rows(n: int = 240) -> list[dict]:
  return [{
      "customer_id": i + 1,
      "tier": ("gold", "silver", "bronze", "none")[i % 4],
      "active": i % 3 != 0,
  } for i in range(n)]


class _Labels(PipelineVisitor):

  def __init__(self):
    self.labels: list[str] = []

  def visit_transform(self, node):
    self.labels.append(node.full_label)


def _labels_of(pipeline) -> list[str]:
  visitor = _Labels()
  pipeline.visit(visitor)
  return visitor.labels


def _built(labels, name: str) -> bool:
  """Whether the graph holds a transform labelled ``name``."""
  return any(label == name or label.startswith(name + "/") for label in labels)


def _read(prefix: Path) -> list[dict]:
  rows: list[dict] = []
  for path in sorted(prefix.parent.glob(prefix.name + "*")):
    rows.extend(
        json.loads(line) for line in path.read_text().splitlines() if line)
  return rows


class _Recording(FakeAdapterTrainer):
  """The fake trainer; every fit leaves a line in a file, since a DoFn
    runs on a copy of this object."""

  def __init__(self, journal: Path, fail_tables: tuple[str, ...] = ()):
    self.journal = journal
    self.fail_tables = fail_tables

  def fit(self, plan, rows, out_dir, *, base_model_dir="", scratch_dir=""):
    with self.journal.open("a") as handle:
      handle.write(plan.spec.table + "\n")
    if plan.spec.table in self.fail_tables:
      return 1
    return super().fit(plan, rows, out_dir)


def _spec(tmp_path: Path,
          config,
          rows,
          root: str,
          *,
          trainer=None,
          parent_edges=()) -> TableSpec:
  name = config.landing_table.rsplit(".", 1)[-1]
  config, fit = plan_table(
      config,
      rows, [edge.child_cols for edge in parent_edges],
      root=root,
      client_type="fake")
  if fit is not None and trainer is not None:
    fit = replace(fit, trainer=trainer)
  return TableSpec(
      config=config,
      reference_rows=rows,
      landing_sink=WriteToJsonLines(str(tmp_path / name)),
      dlq_sink=WriteToJsonLines(str(tmp_path / f"dlq_{name}")),
      parent_edges=tuple(parent_edges),
      adapter_fit=fit,
  )


def _run_single(tmp_path: Path, spec: TableSpec, telemetry=None) -> list[str]:
  serve_adapters(spec.config.model_client, [spec], DEFAULT_CONFIG)
  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_pipeline(
        p,
        reference_rows=spec.reference_rows,
        config=spec.config,
        landing_sink=spec.landing_sink,
        dlq_sink=spec.dlq_sink,
        adapter_fit=spec.adapter_fit,
        telemetry=telemetry,
    )
    labels = _labels_of(p)
  return labels


_FITS_TABLE = "demo.quality.adapter_fits"
_TELEMETRY = Telemetry(adapter_fits=_FITS_TABLE)
_TELEMETRY_STAGES = ("AdapterFitTelemetry", "BuildAdapterFitRow")
_SERVING_TABLE = "demo.quality.serving_telemetry"
_SERVING = Telemetry(serving_telemetry=_SERVING_TABLE)
_BOTH = Telemetry(adapter_fits=_FITS_TABLE, serving_telemetry=_SERVING_TABLE)


def _loads(monkeypatch) -> list[tuple[str, list[dict]]]:
  """Every load job the job's telemetry asks for, in place of BigQuery."""
  loaded: list[tuple[str, list[dict]]] = []
  monkeypatch.setattr(telemetry_dofns, "_load",
                      lambda table, rows: loaded.append((table, rows)))
  return loaded


def test_one_table_is_fitted_and_then_generated(tmp_path, adapters_root, rows,
                                                caplog):
  journal = tmp_path / "fits.txt"
  spec = _spec(
      tmp_path,
      orders_config(),
      rows,
      adapters_root,
      trainer=_Recording(journal))

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    labels = _run_single(tmp_path, spec)

  for name in ("AdapterTrigger", "FitAdapter", "AwaitAdapters"):
    assert _built(labels, name), name
  # Neither layer of the other engines is built.
  assert not [
      label for label in labels
      if "FreeTextPools" in label or "RagChunks" in label
  ]
  assert journal.read_text().splitlines() == ["demo.shop.orders"]
  landed = _read(tmp_path / "orders")
  assert len(landed) == spec.config.num_rows
  # The model's columns hold what the model was taught; the keys are the
  # key machinery's.
  source = {tuple(row[c] for c in MODEL_COLUMNS) for row in rows}
  assert {tuple(row[c] for c in MODEL_COLUMNS) for row in landed} <= source
  assert len({row["order_id"] for row in landed}) == len(landed)
  assert "nemo_fit_published" in caplog.text
  assert "nemo_ready" in caplog.text and "nemo_sampled" in caplog.text
  assert not _read(tmp_path / "dlq_orders")


def test_a_second_launch_fits_nothing(tmp_path, adapters_root, rows):
  journal = tmp_path / "fits.txt"
  for attempt in ("first", "second"):
    out = tmp_path / attempt
    out.mkdir()
    spec = _spec(
        out,
        orders_config(run_id=attempt),
        rows,
        adapters_root,
        trainer=_Recording(journal))
    _run_single(out, spec)
    assert len(_read(out / "orders")) == spec.config.num_rows

  assert journal.read_text().splitlines() == ["demo.shop.orders"]


def test_a_table_of_few_rows_has_no_fit_and_still_lands(tmp_path,
                                                        adapters_root):
  few = orders_rows(40)
  spec = _spec(tmp_path, orders_config(), few, adapters_root)

  assert spec.adapter_fit is None
  labels = _run_single(tmp_path, spec)

  assert not _built(labels, "FitAdapter")
  assert not _built(labels, "AwaitAdapters")
  assert len(_read(tmp_path / "orders")) == spec.config.num_rows


def _relational_specs(tmp_path, root, trainer) -> list[TableSpec]:
  customers = orders_config(
      table_schema=TableSchema.model_validate(_CUSTOMERS_DDL),
      landing_table="demo.land.customers",
      log_table_prefix="customers",
      identity_columns=("customer_id",),
      pk_columns=("customer_id",),
      fk_edges=(),
      num_rows=50,
      batch_size=25,
      run_id="rel-customers",
  )
  model_client = customers.model_client
  orders = orders_config(
      model_client=model_client,
      log_table_prefix="orders",
      # The edge is the job's own: no declared metadata names the column.
      fk_edges=(),
      num_rows=80,
      batch_size=40,
      run_id="rel-orders",
  )
  edge = FkEdgeSpec(
      child_cols=("customer_id",),
      ref_cols=("customer_id",),
      parent_landing="demo.land.customers",
      parent_pk=("customer_id",),
  )
  return [
      _spec(tmp_path, customers, _customers_rows(), root, trainer=trainer),
      _spec(
          tmp_path,
          orders,
          orders_rows(),
          root,
          trainer=trainer,
          parent_edges=(edge,)),
  ]


def test_every_table_is_fitted_before_any_table_generates(
    tmp_path, adapters_root, caplog):
  journal = tmp_path / "fits.txt"
  specs = _relational_specs(tmp_path, adapters_root, _Recording(journal))
  serve_adapters(specs[0].config.model_client, specs, DEFAULT_CONFIG)

  # The child's adapter does not write the column its parent's keys fill.
  assert [c.name for c in specs[1].adapter_fit.plan.columns] == MODEL_COLUMNS
  with (
      caplog.at_level(logging.INFO, logger="sdfb.milestone"),
      beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p,
  ):
    build_relational_pipeline(p, specs)
    labels = _labels_of(p)

  for name in ("customers/FitAdapter", "orders/FitAdapter", "AdapterFits",
               "customers/AwaitAdapters", "orders/AwaitAdapters"):
    assert _built(labels, name), name
  assert sorted(journal.read_text().splitlines()) == [
      "demo.shop.customers", "demo.shop.orders"
  ]
  # Both fits were published before the first batch of either table.
  events = [
      line.split("name=", 1)[1].split(" ", 1)[0]
      for line in caplog.text.splitlines()
      if "SDFB_MILESTONE" in line
  ]
  assert events.index("batch_start") > max(
      i for i, name in enumerate(events) if name == "nemo_fit_published")
  parents = _read(tmp_path / "customers")
  children = _read(tmp_path / "orders")
  assert len(parents) == 50 and children
  # Keys by construction: the child's key column is the parent's landed keys.
  assert {r["customer_id"] for r in children
         } <= {r["customer_id"] for r in parents}
  # The engine read the launch's key although the side input moved its own.
  orders_fit = specs[1].adapter_fit
  manifest = AdapterManifest.model_validate_json(
      orders_fit.store.read_manifest(orders_fit.plan.spec.store_path()))
  assert manifest.key == specs[1].config.adapter_key


def test_a_failed_fit_fails_its_own_table_only(tmp_path, adapters_root, caplog):
  journal = tmp_path / "fits.txt"
  specs = _relational_specs(
      tmp_path, adapters_root,
      _Recording(journal, fail_tables=("demo.shop.orders",)))
  serve_adapters(specs[0].config.model_client, specs, DEFAULT_CONFIG)

  with (
      caplog.at_level(logging.INFO, logger="sdfb.milestone"),
      beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p,
  ):
    build_relational_pipeline(p, specs)

  assert len(_read(tmp_path / "customers")) == 50
  assert not _read(tmp_path / "orders")
  failed = _read(tmp_path / "dlq_orders")
  assert failed and {row["rule_id"] for row in failed} == {"engine_failure"}
  assert "AdapterUnavailableError" in json.dumps(failed[0])
  assert "nemo_adapter_missing" in caplog.text
  # Tried twice, stored nowhere: the next launch fits it again.
  assert journal.read_text().splitlines().count("demo.shop.orders") == 2


def test_a_launch_without_the_table_has_the_graph_it_had(
    tmp_path, adapters_root, rows, monkeypatch):
  loaded = _loads(monkeypatch)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  for telemetry in (None, Telemetry()):
    out = tmp_path / str(telemetry is None)
    out.mkdir()
    labels = _run_single(out, replace(spec), telemetry)
    for name in _TELEMETRY_STAGES:
      assert not _built(labels, name), name

  assert not loaded


def test_a_fit_and_the_next_launchs_reuse_are_a_row_each(
    tmp_path, adapters_root, rows, monkeypatch):
  loaded = _loads(monkeypatch)
  for attempt in ("first", "second"):
    out = tmp_path / attempt
    out.mkdir()
    spec = _spec(out, orders_config(run_id=attempt), rows, adapters_root)
    labels = _run_single(out, spec, _TELEMETRY)
    assert len(_read(out / "orders")) == spec.config.num_rows

  for name in _TELEMETRY_STAGES:
    assert _built(labels, name), name
  assert [table for table, _ in loaded] == [_FITS_TABLE, _FITS_TABLE]
  (first,), (second,) = (job_rows for _, job_rows in loaded)
  assert list(first) == list(ADAPTER_FIT_COLUMNS)
  assert (first["run_id"], first["outcome"]) == ("first", "trained")
  assert (second["run_id"], second["outcome"]) == ("second", "reused")
  # One adapter, two jobs: that is its lineage.
  assert first["adapter_key"] == second["adapter_key"] == spec.config.adapter_key
  assert first["engine"] == "b5_nemo_safe_synthesizer"
  assert first["landing_table"] == "demo.land.orders"
  assert [point["loss"] for point in json.loads(second["progress"])
         ] == list(FAKE_LOSSES)
  assert first["telemetry_error"] is None


def test_a_load_that_fails_costs_the_job_a_warning(tmp_path, adapters_root,
                                                   rows, monkeypatch, caplog):

  def refuse(table, job_rows):
    raise RuntimeError("notFound: the table was dropped")

  monkeypatch.setattr(telemetry_dofns, "_load", refuse)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _run_single(tmp_path, spec, _TELEMETRY)

  assert len(_read(tmp_path / "orders")) == spec.config.num_rows
  assert not _read(tmp_path / "dlq_orders")
  assert "telemetry_load_error" in caplog.text


def test_a_row_that_cannot_be_built_costs_the_job_a_warning(
    tmp_path, adapters_root, rows, monkeypatch, caplog):
  loaded = _loads(monkeypatch)

  def refuse(*_, **__):
    raise RuntimeError("no")

  monkeypatch.setattr(telemetry_dofns, "read_fit", refuse)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _run_single(tmp_path, spec, _TELEMETRY)

  assert len(_read(tmp_path / "orders")) == spec.config.num_rows
  assert "telemetry_error" in caplog.text
  assert not loaded


def test_a_relational_job_loads_every_tables_row_in_one_job(
    tmp_path, adapters_root, monkeypatch):
  loaded = _loads(monkeypatch)
  journal = tmp_path / "fits.txt"
  specs = _relational_specs(tmp_path, adapters_root, _Recording(journal))
  serve_adapters(specs[0].config.model_client, specs, DEFAULT_CONFIG)

  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs, telemetry=_TELEMETRY)
    labels = _labels_of(p)

  for name in ("customers/BuildAdapterFitRow", "orders/BuildAdapterFitRow",
               "AdapterFitRows", "AdapterFitRowsLoad"):
    assert _built(labels, name), name
  # A table allows about five updates in ten seconds: one job, both rows.
  assert len(loaded) == 1
  table, job_rows = loaded[0]
  assert table == _FITS_TABLE
  assert sorted((row["landing_table"], row["run_id"], row["outcome"])
                for row in job_rows) == [
                    ("demo.land.customers", "rel-customers", "trained"),
                    ("demo.land.orders", "rel-orders", "trained"),
                ]
  assert len(_read(tmp_path / "customers")) == 50


def test_a_table_whose_fit_failed_has_a_row_that_says_so(
    tmp_path, adapters_root, monkeypatch):
  loaded = _loads(monkeypatch)
  journal = tmp_path / "fits.txt"
  specs = _relational_specs(
      tmp_path, adapters_root,
      _Recording(journal, fail_tables=("demo.shop.orders",)))
  serve_adapters(specs[0].config.model_client, specs, DEFAULT_CONFIG)

  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs, telemetry=_TELEMETRY)

  assert len(loaded) == 1
  job_rows = loaded[0][1]
  outcomes = {row["landing_table"]: row["outcome"] for row in job_rows}
  assert outcomes == {
      "demo.land.customers": "trained",
      "demo.land.orders": "failed"
  }
  failed = next(r for r in job_rows if r["outcome"] == "failed")
  # Nothing was stored for it: the row is its plan and its verdict.
  assert failed["fit_status"] is None and failed["adapter_key"]


def _rows_of(loaded, table: str) -> list[dict]:
  return [row for name, job_rows in loaded if name == table for row in job_rows]


def test_a_generation_leaves_its_serving_rows(tmp_path, adapters_root, rows,
                                              monkeypatch):
  loaded = _loads(monkeypatch)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  labels = _run_single(tmp_path, spec, _BOTH)

  assert _built(labels, "ServingTelemetryLoad")
  assert len(_read(tmp_path / "orders")) == spec.config.num_rows
  # One load job a table: the fit's row and the bundles' rows.
  assert sorted(table for table, _ in loaded) == [_FITS_TABLE, _SERVING_TABLE]
  serving = _rows_of(loaded, _SERVING_TABLE)
  assert serving
  for row in serving:
    assert list(row) == list(SERVING_TELEMETRY_COLUMNS)
    assert row["run_id"] == spec.config.run_id
    assert row["engine"] == "b5_nemo_safe_synthesizer"
    assert row["landing_table"] == "demo.land.orders"
    # What joins a row to its adapter's `adapter_fits` rows.
    assert row["adapter_key"] == spec.config.adapter_key
    assert row["sampler"] is False
    assert json.loads(row["server"]) == {"fake": True}
    assert row["telemetry_error"] is None
  # Every number is a gain: the rows of a job add up to what it did.
  assert sum(row["rows_valid"] for row in serving) >= spec.config.num_rows
  assert sum(row["requests"] for row in serving) == sum(
      row["sequences"] for row in serving)
  assert sum(row["completion_tokens"] for row in serving) > 0
  (fit,) = _rows_of(loaded, _FITS_TABLE)
  assert fit["adapter_key"] == serving[0]["adapter_key"]


def test_a_project_with_one_of_the_two_tables_writes_that_one(
    tmp_path, adapters_root, rows, monkeypatch):
  loaded = _loads(monkeypatch)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  fits_only = tmp_path / "fits"
  fits_only.mkdir()
  labels = _run_single(fits_only, replace(spec), _TELEMETRY)
  assert not _built(labels, "ServingTelemetry")
  assert [table for table, _ in loaded] == [_FITS_TABLE]

  loaded.clear()
  serving_only = tmp_path / "serving"
  serving_only.mkdir()
  labels = _run_single(serving_only, replace(spec), _SERVING)
  assert not _built(labels, "BuildAdapterFitRow")
  assert [table for table, _ in loaded] == [_SERVING_TABLE]


def test_a_serving_row_that_cannot_be_built_costs_the_job_a_warning(
    tmp_path, adapters_root, rows, monkeypatch, caplog):
  loaded = _loads(monkeypatch)

  def refuse(*_, **__):
    raise RuntimeError("no")

  monkeypatch.setattr(generate_dofns, "serving_row", refuse)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _run_single(tmp_path, spec, _SERVING)

  assert len(_read(tmp_path / "orders")) == spec.config.num_rows
  assert not _read(tmp_path / "dlq_orders")
  assert "telemetry_error" in caplog.text and "serving_row" in caplog.text
  assert not loaded


def test_a_serving_load_that_fails_costs_the_job_a_warning(
    tmp_path, adapters_root, rows, monkeypatch, caplog):

  def refuse(table, job_rows):
    raise RuntimeError("rateLimitExceeded")

  monkeypatch.setattr(telemetry_dofns, "_load", refuse)
  spec = _spec(tmp_path, orders_config(), rows, adapters_root)

  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    _run_single(tmp_path, spec, _BOTH)

  assert len(_read(tmp_path / "orders")) == spec.config.num_rows
  assert caplog.text.count("telemetry_load_error") == 2


def test_a_relational_job_loads_every_tables_serving_rows_in_one_job(
    tmp_path, adapters_root, monkeypatch):
  loaded = _loads(monkeypatch)
  journal = tmp_path / "fits.txt"
  specs = _relational_specs(tmp_path, adapters_root, _Recording(journal))
  serve_adapters(specs[0].config.model_client, specs, DEFAULT_CONFIG)

  with beam.Pipeline(options=PipelineOptions(["--runner=DirectRunner"])) as p:
    build_relational_pipeline(p, specs, telemetry=_BOTH)
    labels = _labels_of(p)

  for name in ("ServingTelemetryRows", "ServingTelemetryRowsLoad"):
    assert _built(labels, name), name
  # No table writes its own: a table allows about five updates in ten
  # seconds, and a batch has more tables than that.
  assert not _built(labels, "orders/ServingTelemetry")
  assert sorted(table for table, _ in loaded) == [_FITS_TABLE, _SERVING_TABLE]
  serving = _rows_of(loaded, _SERVING_TABLE)
  by_table = {row["landing_table"]: row["run_id"] for row in serving}
  assert by_table == {
      "demo.land.customers": "rel-customers",
      "demo.land.orders": "rel-orders",
  }
  # Each table's rows name its own adapter, on the one server they share.
  keys = {row["landing_table"]: row["adapter_key"] for row in serving}
  assert keys["demo.land.customers"] != keys["demo.land.orders"]
