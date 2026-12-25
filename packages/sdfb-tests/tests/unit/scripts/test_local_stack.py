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
  - the launcher builds the production launcher's own flags, for a fixture
    table and for a relational launch on the public data
  - the foreground server runner starts what a launch would have started
  - the inspection tool's key checks ask the questions they claim to
  - the compose file pins its images and binds loopback only

The stack itself is exercised by `tests/integration/test_local_stack.py`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access,redefined-outer-name

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import google.auth
import pytest
import yaml
from apache_beam.io.gcp import bigquery_tools, gce_metadata_util
from apache_beam.io.gcp.internal.clients.bigquery import bigquery_v2_client
from apitools.base.py import base_api
from google.auth.credentials import AnonymousCredentials
from google.cloud import bigquery, storage
from google.cloud.bigquery import retry as bq_retry
from sdfb_beam.cli import run_pipeline as launcher
from sdfb_beam.handlers.vllm_local_client import SERVER_BIN_ENV
from sdfb_core.config.catalogue import CACHES
from sdfb_core.config.model import value_of
from sdfb_core.config.resolve import parse_config_text, resolve
from sdfb_core.config.salt import settings_salt
from sdfb_core.contracts.relationships import parse_relationship_model
from sdfb_tests.config_parity import MASTERS_VALUES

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
  monkeypatch.setattr(bigquery.Client, "load_table_from_json",
                      bigquery.Client.load_table_from_json)
  monkeypatch.setattr(bigquery_tools.BigQueryWrapper, "_insert_load_job",
                      bigquery_tools.BigQueryWrapper._insert_load_job)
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
  # Off, not the default folder scan: a developer's own models may be there.
  assert "--relationships_uri=" in argv
  # A second run starts from the state the first one did.
  assert "--write_disposition=overwrite" in argv
  assert f"--config_uri={run_local.FIXTURE_CONFIG}" in argv
  assert argv[-1] == "--client_type=fake"


def test_launcher_builds_a_relational_launch_on_the_public_data():
  run_local = _load("run_local")
  model = "config/relationships/gcp_public_fk_example.yaml"
  args, passthrough = run_local.parse_args([
      "--table", "order_items", "--source_dataset", "thelook_ecommerce",
      "--relationships", model
  ])
  argv = run_local.build_argv(args, passthrough)
  assert "--reference_table=sdfb-local.thelook_ecommerce.order_items" in argv
  # Its own landing dataset: the fixtures also have an `orders`.
  assert "--landing_table=sdfb-local.thelook_synthetic.order_items" in argv
  assert f"--relationships_uri={model}" in argv
  assert f"--config_uri={run_local.DEFAULT_CONFIG}" in argv
  # Keys come from the model.
  assert not [flag for flag in argv if flag.startswith("--pk_cols")]
  # The file must not win over the flag (ADR 0043).
  resolved = launcher.parse_args(argv)[0]
  assert resolved.relationships_uri == model
  assert resolved.write_disposition == "overwrite"


def test_launcher_lands_where_it_is_told():
  run_local = _load("run_local")
  args, _ = run_local.parse_args([
      "--table", "order_items", "--source_dataset", "thelook_ecommerce",
      "--landing_dataset", "thelook_star", "--relationships", "m.yaml"
  ])
  assert "--landing_table=sdfb-local.thelook_star.order_items" in (
      run_local.build_argv(args, []))
  # The fixtures' `orders` is not the public one: no fixture key, no
  # fixture config, for a table that only shares the name.
  args, _ = run_local.parse_args([
      "--table", "orders", "--source_dataset", "thelook_ecommerce", "--pk_cols",
      "order_id"
  ])
  assert args.config == run_local.DEFAULT_CONFIG
  assert args.pk_cols == "order_id"


def test_launcher_refuses_a_key_next_to_a_relationship_model(capsys):
  run_local = _load("run_local")
  with pytest.raises(SystemExit):
    run_local.parse_args(
        ["--table", "orders", "--relationships", "m.yaml", "--pk_cols", "id"])
  assert "the keys come from the model" in capsys.readouterr().err


@pytest.mark.parametrize("flag",
                         ["--runner=DataflowRunner", "--runner=DirectRunner"])
def test_launcher_refuses_a_runner_the_shims_cannot_reach(flag):
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args(["--table", "customers", "--", flag])
  with pytest.raises(run_local.RunnerRefusedError):
    run_local.build_argv(args, passthrough)


@pytest.mark.parametrize("flag", [
    "--direct_num_workers=4",
    "--direct_num_workers=0",
    "--direct_running_mode=multi_threading",
    "--direct_running_mode=multi_processing",
])
def test_launcher_refuses_more_than_one_worker(flag):
  """Measured: with four threads Beam's in-process runner fails on this
    pipeline (`Invalid PaneInfoEncoding`) after taking 11 GiB, on both
    engines; other processes would not see the shims at all. One line
    before the launch is better than that."""
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args(["--table", "customers", "--", flag])
  with pytest.raises(run_local.RunnerRefusedError, match="one worker"):
    run_local.build_argv(args, passthrough)


def test_launcher_accepts_the_one_worker_it_runs_with():
  run_local = _load("run_local")
  flags = ["--direct_num_workers=1", "--direct_running_mode=in_memory"]
  args, passthrough = run_local.parse_args(
      ["--table", "customers", "--", *flags])
  assert run_local.build_argv(args, passthrough)[-2:] == flags


def test_lines_are_regrouped_into_parts_that_end_on_a_line(shims):
  lines = [b"aaaa\n", b"bb\n", b"cccccc\n", b"d"]
  assert list(shims.load_parts(lines,
                               6)) == [b"aaaa\nbb\n", b"cccccc\n", b"d\n"]
  assert list(shims.load_parts(lines, 1_000)) == [b"aaaa\nbb\ncccccc\nd\n"]
  assert not list(shims.load_parts([], 6))


@pytest.fixture
def beam_loads(shims, monkeypatch):
  """The shims installed over a bucket held in memory and a Beam load job
    that only records: `(shims, objects, record)`. `objects` are the staged
    inputs by path; `record` holds the jobs submitted, what was uploaded for
    them, and what was deleted and waited for."""
  objects: dict[str, bytes] = {}
  record = {"jobs": [], "uploaded": {}, "deleted": [], "waited": []}

  class _Blob:
    """One object: a staged input when it has data, a part otherwise."""

    def __init__(self, name, data=None):
      self.name, self._data = name, data

    @property
    def size(self):
      return len(self._data)

    def download_to_filename(self, path):
      Path(path).write_bytes(self._data)

    def upload_from_string(self, data, content_type):
      assert content_type == "application/json"
      record["uploaded"][self.name] = data

    def delete(self):
      record["deleted"].append(self.name)

  class _Bucket:
    """The staged inputs, and a place for the parts."""

    def get_blob(self, path):
      return _Blob(path, objects[path]) if path in objects else None

    def blob(self, name):
      return _Blob(name)

  class _Storage:

    def __init__(self, project=None):
      del project

    def bucket(self, name):
      assert name == shims.DEFAULT_BUCKET
      return _Bucket()

  def submitted(self, project_id, job_id, table_reference, **kwargs):
    del self, project_id, table_reference
    record["jobs"].append((job_id, kwargs))
    return f"reference:{job_id}"

  monkeypatch.setattr(storage, "Client", _Storage)
  monkeypatch.setattr(bigquery_tools.BigQueryWrapper, "_insert_load_job",
                      submitted)
  monkeypatch.setattr(
      bigquery_tools.BigQueryWrapper,
      "wait_for_bq_job",
      lambda self, reference, sleep_duration_sec=5: record["waited"].append(
          reference))
  shims.install()
  return shims, objects, record


def _beam_load(uris, source_format="NEWLINE_DELIMITED_JSON"):
  wrapper = object.__new__(bigquery_tools.BigQueryWrapper)
  return bigquery_tools.BigQueryWrapper._insert_load_job(
      wrapper,
      "sdfb-local",
      "beam_job",
      "the-table",
      source_uris=uris,
      schema="the-schema",
      write_disposition="WRITE_TRUNCATE",
      create_disposition="CREATE_IF_NEEDED",
      source_format=source_format)


def test_a_small_beam_load_job_is_left_as_it_is(beam_loads):
  _, objects, record = beam_loads
  objects["tmp/a"] = b'{"n":1}\n{"n":2}\n'
  uris = ["gs://sdfb-local/tmp/a"]
  assert _beam_load(uris) == "reference:beam_job"
  ((job_id, sent),) = record["jobs"]
  assert job_id == "beam_job" and sent["source_uris"] == uris
  assert sent["write_disposition"] == "WRITE_TRUNCATE"
  assert not record["uploaded"] and not record["waited"]


def test_a_large_beam_load_job_reaches_the_emulator_in_parts(
    beam_loads, monkeypatch):
  """The emulator reads a load job's whole input into memory, and a
    million landed rows are one 500 MB object. Above the threshold the job
    is run as parts: every row once and in order, the caller's disposition
    on the first and appends after, the caller's job id on the last, which
    is the job Beam waits for. Each part's object is removed after it."""
  shims, objects, record = beam_loads
  monkeypatch.setattr(shims, "LOAD_SPLIT_BYTES", 20)
  monkeypatch.setattr(shims, "LOAD_PART_BYTES", 16)
  rows = [json.dumps({"n": n}).encode() + b"\n" for n in range(10)]
  # Two staged objects, the second without a final line end.
  objects["tmp/a"] = b"".join(rows[:6])
  objects["tmp/b"] = b"".join(rows[6:]).rstrip(b"\n")
  reference = _beam_load(["gs://sdfb-local/tmp/a", "gs://sdfb-local/tmp/b"])
  assert reference == "reference:beam_job"
  ids = [job_id for job_id, _ in record["jobs"]]
  assert len(ids) > 2
  assert ids == [f"beam_job_part{n:04d}" for n in range(len(ids) - 1)
                ] + ["beam_job"]
  assert [sent["write_disposition"] for _, sent in record["jobs"]
         ] == ["WRITE_TRUNCATE"] + ["WRITE_APPEND"] * (
             len(ids) - 1)
  payloads = []
  for _, sent in record["jobs"]:
    assert sent["schema"] == "the-schema"
    assert sent["create_disposition"] == "CREATE_IF_NEEDED"
    assert sent["source_format"] == "NEWLINE_DELIMITED_JSON"
    (uri,) = sent["source_uris"]
    name = uri.removeprefix(f"gs://{shims.DEFAULT_BUCKET}/")
    assert name.startswith(f"{shims.SHIM_LOAD_PREFIX}/")
    payloads.append(record["uploaded"][name])
  assert b"".join(payloads) == b"".join(rows)
  assert all(payload.endswith(b"\n") for payload in payloads)
  assert sorted(record["deleted"]) == sorted(record["uploaded"])
  assert record["waited"] == [f"reference:{job_id}" for job_id in ids]


@pytest.mark.parametrize("source_format, uris", [
    ("AVRO", ["gs://sdfb-local/tmp/a"]),
    ("NEWLINE_DELIMITED_JSON", ["gs://sdfb-local/tmp/missing"]),
])
def test_a_load_job_the_shim_cannot_split_is_passed_on(beam_loads, monkeypatch,
                                                       source_format, uris):
  """Another format, or an input that is not in the bucket: the emulator
    gets the job as Beam wrote it and answers for it."""
  shims, objects, record = beam_loads
  monkeypatch.setattr(shims, "LOAD_SPLIT_BYTES", 1)
  objects["tmp/a"] = b'{"n":1}\n{"n":2}\n'
  assert _beam_load(uris, source_format) == "reference:beam_job"
  ((_, sent),) = record["jobs"]
  assert sent["source_uris"] == uris
  assert not record["uploaded"]


def test_installing_twice_splits_a_load_job_once(beam_loads, monkeypatch):
  shims, objects, record = beam_loads
  shims.install()
  monkeypatch.setattr(shims, "LOAD_SPLIT_BYTES", 1)
  monkeypatch.setattr(shims, "LOAD_PART_BYTES", 1)
  objects["tmp/a"] = b'{"n":1}\n{"n":2}\n'
  _beam_load(["gs://sdfb-local/tmp/a"])
  assert [job_id for job_id, _ in record["jobs"]
         ] == ["beam_job_part0000", "beam_job"]


def test_a_json_load_job_reads_its_rows_from_the_bucket(shims, monkeypatch):
  """The stores outside Beam's sinks load with `load_table_from_json`, an
    uploaded job the emulator never finishes; the shim keeps it a load job,
    with the caller's schema and disposition, reading from the GCS emulator.
    The staged object is the job's input only: it is gone once the job is
    over, also when the job fails."""
  uploaded, loads, events = {}, [], []

  class _Blob:

    def __init__(self, name):
      self.name = name

    def upload_from_string(self, data, content_type):
      uploaded[self.name] = (data, content_type)

    def delete(self):
      events.append("deleted")

  class _Job:

    def __init__(self, error=None):
      self._error = error

    def result(self):
      events.append("finished")
      if self._error is not None:
        raise self._error
      return self

  class _Storage:

    def __init__(self, project=None):
      del project

    def bucket(self, name):
      assert name == shims.DEFAULT_BUCKET
      return type("_Bucket", (), {"blob": staticmethod(_Blob)})

  monkeypatch.setattr(storage, "Client", _Storage)
  job = _Job()
  monkeypatch.setattr(
      bigquery.Client,
      "load_table_from_uri",
      lambda self, uri, destination, job_config=None: loads.append(
          (uri, destination, job_config)) or job)
  shims.install()
  given = bigquery.LoadJobConfig(
      write_disposition=bigquery.WriteDisposition.WRITE_APPEND)
  client = bigquery.Client(project=shims.DEFAULT_PROJECT)
  rows = [{"column": "a", "values": ["x", "y"]}, {"column": "b", "values": []}]
  assert client.load_table_from_json(
      rows, "sdfb-local.synthetic_rag.freetext_pools", job_config=given) is job
  assert events == ["finished", "deleted"]
  assert len(loads) == len(uploaded) == 1
  uri, destination, config = loads[0]
  name = next(iter(uploaded))
  assert uri == f"gs://{shims.DEFAULT_BUCKET}/{name}"
  assert name.startswith(f"{shims.SHIM_LOAD_PREFIX}/")
  assert destination == "sdfb-local.synthetic_rag.freetext_pools"
  data, content_type = uploaded[name]
  assert content_type == "application/json"
  assert [json.loads(line) for line in data.splitlines()] == rows
  assert config.write_disposition == "WRITE_APPEND"
  assert config.source_format == "NEWLINE_DELIMITED_JSON"
  # The caller's config is left as it was given.
  assert given.source_format is None
  # A job that fails still leaves nothing staged, and its error is the
  # caller's to see.
  job._error = RuntimeError("load failed")
  events.clear()
  with pytest.raises(RuntimeError, match="load failed"):
    client.load_table_from_json(
        rows, "sdfb-local.synthetic_rag.freetext_pools", job_config=given)
  assert events == ["finished", "deleted"]


def test_seed_provisions_every_schema_a_deployment_does():
  """`config/bq_schema/<dataset>/<table>.schema.json` is the layout a
    deployment provisions from; the emulator gets each of them."""
  seed = _load("seed_emulators")
  tables = {(dataset, name) for dataset, name, _ in seed.provisioned_tables()}
  on_disk = {(path.parent.name, path.name.removesuffix(".schema.json"))
             for path in (_REPO / "config" / "bq_schema").glob("*/*.json")}
  assert tables == on_disk
  assert {
      ("synthetic_data_quality", "dlq"),
      ("synthetic_data_quality", "validation_runs"),
      ("synthetic_data_quality", "fk_fanout_stats"),
      ("synthetic_rag", "freetext_pools"),
      ("synthetic_rag", "rag_chunks"),
      ("synthetic_rag", "source_table_stats"),
  } <= tables
  for _, _, path in seed.provisioned_tables():
    assert seed.load_safe_schema(json.loads(path.read_text(encoding="utf-8")))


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
  # The two a launch uses, and the run history's own (ADR 0047 D13).
  assert set(compose["services"]) == {"bigquery", "gcs", "history"}
  for service in compose["services"].values():
    tag = service["image"].rsplit(":", 1)[1]
    assert tag[0].isdigit(), service["image"]
    assert all(p.startswith("127.0.0.1:") for p in service["ports"])
  # Without a limit the emulator's heap grows until the VM kills it: two
  # relational launches were enough (measured, 1.9 GiB VM).
  for name in ("bigquery", "history"):
    assert compose["services"][name]["environment"]["GOMEMLIMIT"]
  # The history is the same emulator, pinned to the same release: a row
  # published to it reads back as the work instance would read it.
  assert compose["services"]["history"]["image"] == (
      compose["services"]["bigquery"]["image"])
  # Staged objects live in a volume a stop removes, not in the VM's memory.
  assert "-backend=filesystem" in compose["services"]["gcs"]["command"]
  assert compose["volumes"] == {"gcs-objects": None}


@pytest.mark.parametrize("name", [
    "config/generator.local.example.yaml",
    "config/generator.local.fixtures.example.yaml",
    "config/generator.local.coupled.example.yaml",
    "config/generator.local.independent.example.yaml",
    "config/generator.local.great.example.yaml"
])
def test_local_example_configs_pin_the_environment_not_the_run(name):
  """A key in the file wins over its flag, so a file must not pin what a
    run needs to choose: the client (`-- --client_type=fake`), the weights,
    or the relationship model (`--relationships`)."""
  values = parse_config_text((_REPO / name).read_text(), source=name)
  assert "serving" not in values
  assert "relational" not in values
  config = resolve({"run_id": "r"}, values).config
  assert config.io.dlq_table.startswith("sdfb-local.")
  assert config.io.create_if_not_exists == "true"
  # Every store the file names is a table the seed step creates, and every
  # table the seed step creates in a store dataset is a store the file names.
  # Landing-table schemas kept beside them (a deployment's own target
  # tables) live in other datasets and are not stores.
  seed = _load("seed_emulators")
  named = {
      config.io.dlq_table, config.io.validation_runs_table,
      config.io.freetext_pools_table, config.io.source_stats_table,
      config.io.fk_fanout_stats_table, config.io.rag_chunks_table
  }
  store_datasets = {fqn.split(".")[1] for fqn in named}
  provisioned = {
      f"sdfb-local.{dataset}.{table}"
      for dataset, table, _ in seed.provisioned_tables()
      if dataset in store_datasets
  }
  assert named == provisioned


def test_only_the_fixture_config_changes_free_text():
  """The two keys exist so a ten-row fixture reaches the model; the public
    tables run on the product's own defaults."""

  def free_text(name: str) -> dict:
    text = (_REPO / name).read_text()
    return parse_config_text(text, source=name).get("free_text", {})

  assert free_text("config/generator.local.example.yaml") == {}
  assert free_text("config/generator.local.fixtures.example.yaml") == {
      "free_text_min_mean_len": 10,
      "freetext_expansion": "off"
  }


def test_the_coupled_config_is_the_local_one_plus_the_row_structure_keys():

  def values(name: str) -> dict:
    return parse_config_text((_REPO / name).read_text(), source=name)

  plain = values("config/generator.local.example.yaml")
  coupled = values("config/generator.local.coupled.example.yaml")
  assert coupled["io"] == plain["io"]
  assert coupled["generation"] == {
      "row_structure": "coupled",
      "min_value_count": 10
  }
  assert coupled["free_text"] == {"closed_vocabulary_unseen_mass": 0.01}


def test_the_great_config_is_the_local_one_plus_the_base_model():
  """ADR 0053: the one key b4_great cannot run without, a local directory
    under models/ (gitignored), and the path the bootstrap fetches into."""

  def values(name: str) -> dict:
    return parse_config_text((_REPO / name).read_text(), source=name)

  plain = values("config/generator.local.example.yaml")
  great = values("config/generator.local.great.example.yaml")
  assert great == {**plain, "great": {"base_model_uri": "models/distilgpt2/v1"}}
  bootstrap = (_REPO / "scripts/local/bootstrap_macos.sh").read_text()
  assert 'GREAT_DIR="${repo}/models/distilgpt2/v1"' in bootstrap
  assert "--great_weights) great_weights=true ;;" in bootstrap
  # Safetensors only, at one revision: never the pickled checkpoint.
  assert "pytorch_model.bin" not in bootstrap.split("GREAT_FILES=(")[1].split(
      ")")[0]
  assert '--revision "${GREAT_REVISION}"' in bootstrap


def test_the_local_launcher_offers_b4_great():
  run_local = _load("run_local")
  args, passthrough = run_local.parse_args(
      ["--table", "customers", "--engine", "b4_great", "--run_id", "r1"])
  assert "--engine=b4_great" in run_local.build_argv(args, passthrough)


def test_b4_great_is_offered_on_the_local_loop_only():
  """ADR 0053: no Dataflow launch can name it. Neither the Composer DAG nor
    the Flex template accepts the name, and the image is unchanged."""
  for path in ("composer/synthetic_beam_bigquery.py",
               "composer/sdfb_batches.py", "docker/flex_template_metadata.json",
               "docker/Dockerfile"):
    assert "b4_great" not in (_REPO / path).read_text(encoding="utf-8"), path
  # `loop.py` takes its choices from the same tuple.
  assert "b4_great" in _load("run_local").ENGINES
  loop = (_REPO / "scripts/local/loop.py").read_text(encoding="utf-8")
  assert "choices=list(run_local.ENGINES)" in loop


def test_the_independent_config_sets_every_moved_default_as_it_was():
  """The "before" of every comparison with the defaults: master's value for
    each default that moved, so the caches stored before the move are found
    again (no cache key takes a suffix)."""
  name = "config/generator.local.independent.example.yaml"
  values = parse_config_text((_REPO / name).read_text(), source=name)
  plain = parse_config_text(
      (_REPO / "config/generator.local.example.yaml").read_text(),
      source="plain")
  assert values["io"] == plain["io"]
  config = resolve({"run_id": "r"}, values).config
  assert {
      dotted: value_of(config, dotted) for dotted in MASTERS_VALUES
  } == MASTERS_VALUES
  assert {settings_salt(config, cache) for cache in CACHES} == {""}


def test_a_local_launch_lets_torch_and_faiss_load_together(monkeypatch):
  """On macOS each wheel brings an OpenMP runtime and the second to load
    aborts the process; the launcher lets it in, there only, and leaves a
    value the caller set alone."""
  run_local = _load("run_local")
  monkeypatch.delenv("KMP_DUPLICATE_LIB_OK", raising=False)
  run_local.allow_two_openmp_runtimes("linux")
  assert "KMP_DUPLICATE_LIB_OK" not in os.environ
  run_local.allow_two_openmp_runtimes("darwin")
  assert os.environ["KMP_DUPLICATE_LIB_OK"] == "TRUE"
  monkeypatch.setenv("KMP_DUPLICATE_LIB_OK", "FALSE")
  run_local.allow_two_openmp_runtimes("darwin")
  assert os.environ["KMP_DUPLICATE_LIB_OK"] == "FALSE"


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
  resolved = launcher.parse_args(argv)[0]
  assert resolved.client_type == "fake"
  # Without the override, the local client and the repo-relative weights.
  resolved = launcher.parse_args(run_local.build_argv(args, []))[0]
  assert resolved.client_type == "vllm_local"
  assert resolved.model_uri == run_local.DEFAULT_MODEL
  assert not Path(resolved.model_uri).is_absolute()


# ---------------------------------------------------------------------------
# The foreground server runner (`stack.sh llm`).
# ---------------------------------------------------------------------------


def test_the_foreground_server_is_the_one_a_launch_starts(monkeypatch):
  """Same argv, same served name: that is what makes a launch reuse it."""
  monkeypatch.setenv(SERVER_BIN_ENV, sys.executable)
  serve_llm = _load("serve_llm")
  model = serve_llm.DEFAULT_MODEL
  assert serve_llm.server_command(model, "4096") == [
      sys.executable, "serve", model, "--served-model-name", model, "--host",
      "127.0.0.1", "--port", "8000", "--gpu-memory-utilization", "0.7",
      "--max-model-len", "4096"
  ]
  launcher_default = _load("run_local").DEFAULT_MODEL
  assert launcher_default == model


def test_the_foreground_server_runs_offline(monkeypatch, tmp_path):
  monkeypatch.setenv(SERVER_BIN_ENV, sys.executable)
  monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
  serve_llm = _load("serve_llm")
  (tmp_path / "weights").mkdir()
  (tmp_path / "weights" / "config.json").write_text("{}")
  monkeypatch.setattr(serve_llm, "REPO", tmp_path)
  monkeypatch.chdir(tmp_path)
  started = []
  monkeypatch.setattr(serve_llm.os, "execve",
                      lambda path, argv, env: started.append((path, argv, env)))
  assert serve_llm.main(["--model", "weights"]) == 0
  assert len(started) == 1
  path, argv, env = started[0]
  assert path == argv[0] == sys.executable
  assert argv[2] == "weights"
  # Hard constraint 2: the server never reaches for the Hub.
  assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"


def test_the_foreground_server_names_the_setup_step_when_weights_are_missing(
    monkeypatch, tmp_path, capsys):
  serve_llm = _load("serve_llm")
  monkeypatch.setattr(serve_llm, "REPO", tmp_path)
  monkeypatch.chdir(tmp_path)
  monkeypatch.setattr(serve_llm.os, "execve",
                      lambda *_: pytest.fail("started a server"))
  assert serve_llm.main(["--model", "absent"]) == 1
  assert "bootstrap_macos.sh --weights" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The inspection tool (`peek.py`).
# ---------------------------------------------------------------------------


def test_peek_counts_duplicated_keys_and_orphan_keys():
  peek = _load("peek")
  assert peek.duplicate_key_sql(
      "p.d.t",
      ("a", "b")) == ("SELECT COUNT(*) AS n FROM (SELECT `a`, `b` FROM `p.d.t` "
                      "GROUP BY `a`, `b` HAVING COUNT(*) > 1)")
  # A set difference: the emulator has no indexes for an anti join.
  assert peek.orphan_sql(
      "p.d.child", ("x", "y"), "p.d.parent",
      ("k",
       "y")) == ("SELECT COUNT(*) AS n FROM (SELECT `x`, `y` FROM `p.d.child` "
                 "WHERE `x` IS NOT NULL AND `y` IS NOT NULL "
                 "EXCEPT DISTINCT SELECT `k`, `y` FROM `p.d.parent`)")


class _Landed:
  """A BigQuery client that has `tables` in one dataset and counts nothing
    wrong; it records the SQL it was asked."""

  project = "p"

  def __init__(self, tables: list[str]) -> None:
    self._tables = tables
    self.asked: list[str] = []

  def list_tables(self, dataset: str):
    del dataset
    return [type("T", (), {"table_id": name}) for name in self._tables]

  def query(self, sql: str):
    self.asked.append(sql)
    return type("Job", (), {"result": lambda self: [{"n": 0}]})()


def test_peek_checks_the_keys_of_what_landed_and_only_that():
  peek = _load("peek")
  model = parse_relationship_model(
      (_REPO / "config/relationships/gcp_public_fk_example.yaml").read_text())
  client = _Landed(["orders", "order_items", "products"])
  checks = peek.key_checks(client, model, "landed")
  # `users` did not land: no check of it, and no edge into it.
  assert [(c.table, c.check) for c in checks] == [
      ("orders", "pk(order_id) unique"),
      ("order_items", "pk(id) unique"),
      ("order_items", "(order_id, user_id) -> orders(order_id, user_id)"),
      # The external parent is read where a launch reads it: the landing
      # dataset, under its table name.
      ("order_items", "(product_id) -> products(id)"),
  ]
  assert "FROM `p.landed.products`" in client.asked[-1]
  assert not any("synthetic_data" in sql for sql in client.asked)


def test_peek_renders_an_aligned_table():
  peek = _load("peek")
  assert peek.render(["table", "rows"],
                     [["users", 200], ["order_items", None]]).splitlines() == [
                         "table        rows",
                         "-----------  ----",
                         "users        200",
                         "order_items  NULL",
                     ]
  assert len(peek.cell("x" * 500)) == peek.MAX_CELL
  assert peek.cell("two\nlines") == "two lines"


@pytest.mark.parametrize("argv", [
    ["tables"],
    ["schema", "thelook_ecommerce.users"],
    ["head", "thelook_synthetic.orders", "-n", "3"],
    ["sql", "SELECT 1"],
    ["runs"],
    ["dlq", "--run_id", "r1"],
    ["fk", "config/relationships/gcp_public_fk_example.yaml"],
    ["gcs", "ls", "seed/"],
    ["gcs", "cat", "gs://sdfb-local/seed/thelook_ecommerce/users.jsonl"],
])
def test_peek_accepts_every_documented_command(argv):
  args = _load("peek").build_parser().parse_args(argv)
  assert callable(args.run)


def test_a_stopped_emulator_is_reported_in_one_line(shims, monkeypatch):
  shims.install()
  # A loopback port nothing listens on.
  monkeypatch.setenv("BIGQUERY_EMULATOR_HOST", "http://127.0.0.1:9")
  with pytest.raises(SystemExit) as stopped:
    shims.require_running()
  message = str(stopped.value)
  assert "BigQuery emulator does not answer" in message
  assert "scripts/local/stack.sh up" in message


def _stack_with_stubs(tmp_path, *argv):
  """Run `stack.sh` with `docker-compose`, `docker`, `curl` and `uv`
    replaced by stubs that note how they were called: the calls, in order."""
  calls = tmp_path / "calls"
  for name in ("docker-compose", "docker", "curl", "uv"):
    stub = tmp_path / name
    stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n')
    stub.chmod(0o755)
  done = subprocess.run(["bash", str(_LOCAL / "stack.sh"), *argv],
                        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
                        capture_output=True,
                        text=True,
                        check=False)
  assert done.returncode == 0, done.stderr
  return calls.read_text().splitlines()


def test_a_history_rebuild_starts_from_an_empty_emulator(tmp_path):
  """The emulator does not give back the memory of a dropped table:
    rebuilt in place at its memory limit, the history did not finish in ten
    minutes; from an empty emulator a hundred entries took 73 seconds."""
  calls = _stack_with_stubs(tmp_path, "history", "rebuild", "--last", "7")
  removed = next(i for i, call in enumerate(calls)
                 if call.endswith("rm --stop --force history"))
  started = next(i for i, call in enumerate(calls) if call.endswith("up -d"))
  rebuilt = calls.index("uv run python scripts/local/history.py rebuild "
                        "--last 7")
  assert removed < started < rebuilt
  assert any(call.startswith("curl ") for call in calls[started:rebuilt])


def test_the_other_history_commands_leave_the_emulator_running(tmp_path):
  calls = _stack_with_stubs(tmp_path, "history", "list")
  assert calls == ["uv run python scripts/local/history.py list"]


def test_the_stack_script_parses_and_names_its_commands():
  script = str(_LOCAL / "stack.sh")
  assert subprocess.run(["bash", "-n", script], check=False).returncode == 0
  usage = subprocess.run(["bash", script, "nonsense"],
                         capture_output=True,
                         text=True,
                         check=False)
  assert usage.returncode == 2
  assert usage.stderr.strip().endswith(
      "up|status|logs|seed|reset|down|history|gui|vm|resize|stop-vm|llm")
