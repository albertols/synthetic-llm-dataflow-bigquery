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
"""The local stack's scripts (`scripts/local/`), without the stack.

No emulator, server or weights are needed: these pin the contracts the local
stack rests on, so a dependency bump that breaks one fails here, in the
default suite, rather than on the next person's Mac.

  - the emulator shims redirect exactly what they claim to, and only ever to
    loopback
  - Beam's BigQuery client really does take its endpoint from the patched
    class attribute (the one assumption about Beam internals)
  - the launcher builds the production launcher's own flags
  - the compose file pins its images and binds loopback only

The stack itself is exercised by `tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import google.auth
import pytest
import yaml
from apache_beam.io.gcp import bigquery_tools, gce_metadata_util
from apache_beam.io.gcp.internal.clients.bigquery import bigquery_v2_client
from apitools.base.py import base_api
from google.auth.credentials import AnonymousCredentials
from google.cloud.bigquery import retry as bq_retry
from sdfb_beam.cli import run_pipeline as launcher
from sdfb_core.config.resolve import parse_config_text, resolve

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"
_RETRIES = ("DEFAULT_RETRY", "DEFAULT_JOB_RETRY",
            "_DEFAULT_QUERY_JOB_INSERT_RETRY",
            "_DEFAULT_GET_JOB_CONFLICT_RETRY")


def _load(name: str):
  """Import `scripts/local/<name>.py` as running it would: its siblings
    (`emulator_shims`, `seed_emulators`) are imported by bare name."""
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture
def shims(monkeypatch):
  """The shim module, with everything `install` patches put back after."""
  module = _load("emulator_shims")
  for name in ("BIGQUERY_EMULATOR_HOST", "STORAGE_EMULATOR_HOST",
               "GOOGLE_CLOUD_PROJECT", "NO_PROXY", "no_proxy"):
    monkeypatch.setenv(name, os.environ.get(name, ""))
  # Re-setting each attribute to itself registers the original for undo.
  monkeypatch.setattr(google.auth, "default", google.auth.default)
  monkeypatch.setattr(bigquery_v2_client.BigqueryV2, "BASE_URL",
                      bigquery_v2_client.BigqueryV2.BASE_URL)
  monkeypatch.setattr(base_api, "_SkipGetCredentials",
                      base_api._SkipGetCredentials)
  monkeypatch.setattr(gce_metadata_util, "fetch_dataflow_job_id",
                      gce_metadata_util.fetch_dataflow_job_id)
  for name in _RETRIES:
    retry = getattr(bq_retry, name)
    monkeypatch.setattr(retry, "_timeout", retry._timeout)
  return module


@pytest.mark.parametrize("url", [
    "https://bigquery.googleapis.com",
    "http://bigquery.googleapis.com",
    "https://127.0.0.1:9050",
    "http://10.0.0.5:9050",
    "127.0.0.1:9050",
])
def test_a_host_that_is_not_loopback_http_is_refused(shims, url):
  """Anonymous credentials are never aimed at a real endpoint."""
  with pytest.raises(shims.NotLoopbackError):
    shims.install(bigquery_host=url)
  assert bigquery_v2_client.BigqueryV2.BASE_URL.startswith("https://bigquery.")


def test_install_points_the_google_clients_at_the_emulators(shims):
  shims.install()
  assert os.environ["BIGQUERY_EMULATOR_HOST"] == shims.DEFAULT_BIGQUERY_HOST
  assert os.environ["STORAGE_EMULATOR_HOST"] == shims.DEFAULT_GCS_HOST
  assert os.environ["GOOGLE_CLOUD_PROJECT"] == shims.DEFAULT_PROJECT
  assert "127.0.0.1" in os.environ["NO_PROXY"].split(",")
  credentials, project = google.auth.default(scopes=["anything"])
  assert isinstance(credentials, AnonymousCredentials)
  assert project == shims.DEFAULT_PROJECT


def test_install_keeps_an_existing_no_proxy(shims, monkeypatch):
  monkeypatch.setenv("NO_PROXY", "corp.internal")
  shims.install()
  assert os.environ["NO_PROXY"].split(",") == [
      "corp.internal", "127.0.0.1", "localhost"
  ]


def test_beam_load_jobs_go_to_the_emulator(shims):
  """The one assumption about Beam's internals: `BigQueryWrapper` builds its
    apitools client with no URL, so the class attribute decides the host. A
    Beam release that changes this breaks local runs, and this test."""
  shims.install()
  wrapper = bigquery_tools.BigQueryWrapper()
  assert wrapper.client.url == f"{shims.DEFAULT_BIGQUERY_HOST}/bigquery/v2/"
  assert wrapper.gcp_bq_client._connection.API_BASE_URL == (
      shims.DEFAULT_BIGQUERY_HOST)
  assert gce_metadata_util.fetch_dataflow_job_id() == ""


def test_install_bounds_the_bigquery_retries(shims):
  """The emulator reports "exists" and "not found" as 500s, which the client
    would retry for minutes."""
  assert bq_retry.DEFAULT_RETRY._timeout > 60
  shims.install()
  for name in _RETRIES:
    assert getattr(bq_retry, name)._timeout == shims.RETRY_DEADLINE_S, name


def test_launcher_builds_the_pipeline_flags_for_a_fixture_table():
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args(
      ["--table", "customers", "--run_id", "r1", "--", "--client_type=fake"])
  argv = run_local.build_argv(args, passthrough)
  assert argv[0] == "--runner=FnApiRunner"
  assert "--project=sdfb-local" in argv
  assert "--temp_location=gs://sdfb-local/tmp" in argv
  assert "--reference_table=sdfb-local.synthetic_source.customers" in argv
  assert "--landing_table=sdfb-local.synthetic_data.customers" in argv
  assert "--engine=b1_rag" in argv
  assert "--client_type=vllm_local" in argv
  assert "--model_uri=models/qwen-2.5-7b-instruct/v1" in argv
  assert "--run_id=r1" in argv
  # The emulator keeps no constraints: the fixture DDL's key is declared.
  assert "--pk_cols=customer_id" in argv
  assert "--identity_cols=customer_id" in argv
  assert argv[-1] == "--client_type=fake"


@pytest.mark.parametrize("flag",
                         ["--runner=DataflowRunner", "--runner=DirectRunner"])
def test_launcher_refuses_a_runner_the_shims_cannot_reach(flag):
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args(["--table", "customers", "--", flag])
  with pytest.raises(run_local.RunnerRefusedError):
    run_local.build_argv(args, passthrough)


def test_seed_schemas_drop_what_the_emulator_rejects():
  seed = _load("seed_emulators")
  field = {
      "name": "amount",
      "type": "NUMERIC",
      "mode": "NULLABLE",
      "description": "d",
      "precision": 18,
      "scale": 2,
      "fields": [{
          "name": "code",
          "type": "STRING",
          "maxLength": 3
      }],
  }
  assert seed._load_safe(field) == {
      "name": "amount",
      "type": "NUMERIC",
      "mode": "NULLABLE",
      "description": "d",
      "fields": [{
          "name": "code",
          "type": "STRING"
      }],
  }


def test_compose_pins_its_images_and_binds_loopback_only():
  compose = yaml.safe_load((_LOCAL / "compose.yaml").read_text())
  assert set(compose["services"]) == {"bigquery", "gcs"}
  for service in compose["services"].values():
    tag = service["image"].rsplit(":", 1)[1]
    assert tag[0].isdigit(), service["image"]
    assert all(p.startswith("127.0.0.1:") for p in service["ports"])


def test_local_example_config_pins_the_environment_not_the_client():
  """A key in the file wins over its flag, so the file must not pin what a
    run needs to choose: the client (`-- --client_type=fake`) or the weights."""
  text = (_REPO / "config/generator.local.example.yaml").read_text()
  values = parse_config_text(text, source="example")
  assert "serving" not in values
  config = resolve({"run_id": "r"}, values).config
  assert config.io.dlq_table.startswith("sdfb-local.")
  assert config.io.create_if_not_exists == "true"
  assert config.relational.relationships_uri == ""


def test_a_flag_after_the_separator_overrides_the_launcher_defaults():
  """Regression: with the client pinned in the config file, a run asked for
    the fake client silently used the real one."""
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args([
      "--table", "customers", "--config",
      str(_REPO / "config/generator.local.example.yaml"), "--",
      "--client_type=fake"
  ])
  argv = run_local.build_argv(args, passthrough)
  assert "--client_type=vllm_local" in argv
  resolved, _beam = launcher.parse_args(argv)
  assert resolved.client_type == "fake"
  # Without the override, the local client and the repo-relative weights.
  resolved, _beam = launcher.parse_args(run_local.build_argv(args, []))
  assert resolved.client_type == "vllm_local"
  assert resolved.model_uri == run_local.DEFAULT_MODEL
  assert not Path(resolved.model_uri).is_absolute()
