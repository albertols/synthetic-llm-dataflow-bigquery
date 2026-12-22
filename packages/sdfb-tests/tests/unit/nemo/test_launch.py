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
"""What a launch decides for `b5_nemo_safe_synthesizer` before its job.
"""

from __future__ import annotations

import json
import logging
import os
import sys

import pytest
from sdfb_beam.nemo import launch
from sdfb_beam.nemo.fake_trainer import FakeAdapterTrainer
from sdfb_beam.nemo.trainer import PYTHON_ENV, SubprocessTrainer
from sdfb_beam.pipeline import TableSpec, generation_context
from sdfb_core.config.model import DEFAULT_CONFIG
from sdfb_core.contracts import TableSchema
from sdfb_core.config.model import NemoSettings
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    BASE_FAMILIES,
    ENGINE_NAME,
    GUIDE_SERVER_CONFIG,
    GUIDE_SERVER_FLAG,
    base_family,
    plan_fit,
)

from .conftest import MODEL_COLUMNS, ORDERS_DDL, orders_config, orders_rows


def test_only_this_engine_is_nemo():
  assert launch.is_nemo(ENGINE_NAME)
  assert not launch.is_nemo("b2_library")


@pytest.mark.parametrize("client_type", ["", "openai"])
def test_a_client_that_cannot_continue_a_prompt_stops_the_launch(client_type):
  with pytest.raises(SystemExit, match=r"serving\.client_type"):
    launch.check_launch(
        client_type=client_type, model_uri="gs://b/models/smollm3/3b/v1/")


def test_a_base_model_of_no_family_stops_the_launch():
  with pytest.raises(SystemExit, match="picks the model's family"):
    launch.check_launch(
        client_type="vllm", model_uri="gs://b/synthetic/models/llm/x/v1/")


@pytest.mark.parametrize("family", BASE_FAMILIES)
def test_every_family_passes(family):
  launch.check_launch(
      client_type="vllm", model_uri=f"gs://b/models/{family}/x/v1/")
  assert base_family(f"/Models/{family.upper()}-3B") == family


def test_the_fake_client_needs_no_model():
  launch.check_launch(client_type="fake", model_uri="")


def test_the_local_stack_needs_the_environment_on_this_machine(
    monkeypatch, tmp_path):
  monkeypatch.setenv(PYTHON_ENV, sys.executable)
  launch.check_launch(
      client_type="vllm_local", model_uri="models/smollm3-3b/v1")

  monkeypatch.setenv(PYTHON_ENV, str(tmp_path / "none"))
  monkeypatch.setattr("sdfb_beam.nemo.trainer.__file__",
                      str(tmp_path / "a/b/c/d/e/trainer.py"))
  with pytest.raises(SystemExit, match="uv sync --project packages/sdfb-nemo"):
    launch.check_launch(
        client_type="vllm_local", model_uri="models/smollm3-3b/v1")


def test_where_adapters_are_kept():
  assert launch.adapters_root(
      "gs://keep/adapters", "gs://tmp/t", remote=True) == "gs://keep/adapters"
  assert launch.adapters_root(
      "", "gs://tmp/t/", remote=True) == "gs://tmp/t/sdfb-adapters"
  # A launch on this machine serves a directory, whatever its temp bucket.
  local = launch.adapters_root("", "gs://emulated/tmp", remote=False)
  assert local == os.path.abspath(os.path.join("output", "adapters"))
  assert launch.adapters_root("kept/here", "", remote=False) == "kept/here"


@pytest.mark.parametrize(("configured", "temp"), [
    ("", ""),
    ("", "/tmp/beam"),
    ("output/adapters", "gs://tmp/t"),
])
def test_remote_workers_are_never_given_a_disk_of_their_own(configured, temp):
  # Workers share no disk: an adapter written to one would be found by no
  # other, and every row would fail for want of it.
  with pytest.raises(SystemExit, match="gs:// prefix"):
    launch.adapters_root(configured, temp, remote=True)


def test_the_plan_is_keyed_once_and_carried_in_the_config(adapters_root):
  rows = orders_rows()
  config, fit = launch.plan_table(
      orders_config(), rows, [], root=adapters_root, client_type="fake")

  assert fit is not None
  assert [c.name for c in fit.plan.columns] == MODEL_COLUMNS
  assert config.adapter_key == fit.plan.spec.key()
  assert config.adapter_store is fit.store
  assert fit.plan.spec.base_model == "models/tinyllama-test/v1"
  assert isinstance(fit.trainer, FakeAdapterTrainer)
  # The context the workers get carries both, and plans the same fit.
  ctx = generation_context(config, rows)
  assert ctx.adapter_key == config.adapter_key
  assert plan_fit(ctx).spec.key() == config.adapter_key


def test_a_real_client_gets_the_subprocess_trainer(adapters_root):
  _, fit = launch.plan_table(
      orders_config(),
      orders_rows(), [],
      root=adapters_root,
      client_type="vllm")
  assert isinstance(fit.trainer, SubprocessTrainer)


def test_columns_an_in_job_parent_fills_are_not_the_models(adapters_root):
  rows = orders_rows()
  undeclared = orders_config(fk_edges=())
  _, alone = launch.plan_table(
      undeclared, rows, [], root=adapters_root, client_type="fake")
  _, in_job = launch.plan_table(
      undeclared,
      rows, [("customer_id",)],
      root=adapters_root,
      client_type="fake")

  assert "customer_id" in [c.name for c in alone.plan.columns]
  assert [c.name for c in in_job.plan.columns] == MODEL_COLUMNS
  assert alone.plan.spec.key() != in_job.plan.spec.key()


def test_the_server_is_told_every_adapter_of_the_job(adapters_root):
  specs = []
  client = orders_config().model_client
  for name in ("orders", "returns"):
    rows = orders_rows()
    config = orders_config(
        model_client=client,
        landing_table=f"demo.land.{name}",
        table_schema=TableSchema.model_validate({
            **ORDERS_DDL, "table_info": {
                "table_id": f"demo.shop.{name}"
            }
        }))
    config, fit = launch.plan_table(
        config, rows, [], root=adapters_root, client_type="fake")
    specs.append(
        TableSpec(
            config=config,
            reference_rows=rows,
            landing_sink=None,
            dlq_sink=None,
            adapter_fit=fit))
  few_config, no_fit = launch.plan_table(
      orders_config(model_client=client),
      orders_rows(20), [],
      root=adapters_root,
      client_type="fake")
  specs.append(
      TableSpec(
          config=few_config,
          reference_rows=orders_rows(20),
          landing_sink=None,
          dlq_sink=None,
          adapter_fit=no_fit))

  launch.serve_adapters(client, specs, DEFAULT_CONFIG)

  names = [spec.adapter_fit.plan.spec.adapter_name() for spec in specs[:2]]
  assert [a.name for a in client.adapters.adapters] == names
  assert client.adapters.max_rank == DEFAULT_CONFIG.nemo.lora_rank
  # The fake echoes each table's rows under its adapter's name.
  assert sorted(client.adapter_pools) == sorted(names)
  assert len(client.adapter_pools[names[0]]) == 240


class _Served:
  """A client that starts a model server: what a launch can tell it."""

  def __init__(self, **flags) -> None:
    self.server_flags = dict(flags)


def _fitted_spec(adapters_root, client) -> TableSpec:
  rows = orders_rows()
  config, fit = launch.plan_table(
      orders_config(model_client=client),
      rows, [],
      root=adapters_root,
      client_type="fake")
  return TableSpec(
      config=config,
      reference_rows=rows,
      landing_sink=None,
      dlq_sink=None,
      adapter_fit=fit)


def test_a_guided_launch_starts_its_server_for_compact_records(
    adapters_root, caplog):
  """vLLM reads the guide's backend and its whitespace rule when the server
    starts, and ignores them on a request: left at its defaults the model
    wrote whitespace until its tokens ran out on 22 % of one table's
    sequences (2026-12-17)."""
  client = _Served(**{"language-model-only": True})
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    launch.serve_adapters(client, [_fitted_spec(adapters_root, client)],
                          DEFAULT_CONFIG)

  assert DEFAULT_CONFIG.nemo.record_guide == "schema"
  assert client.server_flags == {
      "language-model-only": True,
      GUIDE_SERVER_FLAG: GUIDE_SERVER_CONFIG,
  }
  assert json.loads(GUIDE_SERVER_CONFIG) == {
      "backend": "guidance",
      "disable_any_whitespace": True
  }
  # One argument on a command line: no space in it.
  assert " " not in GUIDE_SERVER_CONFIG
  assert "name=nemo_guide_server" in caplog.text
  assert f"source={ENGINE_NAME}" in caplog.text


def test_a_launch_that_names_the_guides_backend_keeps_its_own(
    adapters_root, caplog):
  own = '{"backend":"xgrammar"}'
  client = _Served(**{GUIDE_SERVER_FLAG: own})
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    launch.serve_adapters(client, [_fitted_spec(adapters_root, client)],
                          DEFAULT_CONFIG)
  assert client.server_flags == {GUIDE_SERVER_FLAG: own}
  assert "source=serving.vllm_server_args" in caplog.text


def test_an_unguided_launch_and_a_client_with_no_server_get_no_flag(
    adapters_root):
  unguided = DEFAULT_CONFIG.model_copy(
      update={"nemo": NemoSettings(record_guide="off")})
  client = _Served()
  launch.serve_adapters(client, [_fitted_spec(adapters_root, client)], unguided)
  assert not client.server_flags

  fake = orders_config().model_client
  launch.serve_adapters(fake, [_fitted_spec(adapters_root, fake)],
                        DEFAULT_CONFIG)
  assert not hasattr(fake, "server_flags")


def test_a_job_without_adapters_leaves_the_client_alone(adapters_root):
  config, fit = launch.plan_table(
      orders_config(),
      orders_rows(20), [],
      root=adapters_root,
      client_type="fake")
  spec = TableSpec(
      config=config,
      reference_rows=[],
      landing_sink=None,
      dlq_sink=None,
      adapter_fit=fit)

  launch.serve_adapters(config.model_client, [spec], DEFAULT_CONFIG)

  assert fit is None
  assert not hasattr(config.model_client, "adapters")
