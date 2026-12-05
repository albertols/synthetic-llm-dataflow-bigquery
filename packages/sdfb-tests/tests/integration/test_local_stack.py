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
"""The Apple Silicon local stack, for real (ADR 0047).

Opt-in: every test here needs something only a set-up Mac has, so each runs
only when `-m` names its marker (`tests/conftest.py`).

    uv run pytest -m emulator -q                  # ~3 min: BigQuery + GCS
    uv run pytest -m local_llm -q                 # the real model
    uv run pytest -m "local_llm or emulator" -q   # everything, end to end

The emulator tests RESET the stack first (`scripts/local/stack.sh reset`): a
session starts from fresh emulators, and what had landed in them is gone.

  emulator    the BigQuery and GCS emulators answer on loopback; the
              relational tests also need the public tables in data/
              (`scripts/local/bootstrap_macos.sh --data`, once)
  local_llm   vllm-metal is installed and the weights are under models/

Having opted in, a missing prerequisite FAILS with what to run; it does not
skip. A green run therefore means the stack was really exercised.

What the three groups prove:

  emulator              the pipeline's own readers, and the unchanged
                        launcher with Beam's FILE_LOADS sinks, work against
                        the emulators (fake client, so it is fast); a
                        relational launch of each public-data model lands
                        its whole component with every key intact and
                        writes the stores a deployment provisions; and the
                        inner loop scores a launch on a skew scenario with
                        the standalone evaluator
  local_llm             the production request, sent by the local client to
                        a real server, returns schema-valid JSON
  local_llm + emulator  one launch, real model and emulators: rows land, the
                        run is recorded PASSED, and the server was used; and
                        one relational launch whose text comes from the model

Design: docs/DESIGN.md §1 Architecture; §3 Serving (ADR 0047).
"""

# Test module: fixtures are redefined as arguments on purpose, and the
# pipeline and Google imports wait for the shims to be installed.
# pylint: disable=redefined-outer-name,import-outside-toplevel

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_LOCAL = _REPO / "scripts" / "local"
MODEL = "models/qwen-2.5-7b-instruct/v1"
PROJECT = "sdfb-local"
SOURCE = f"{PROJECT}.synthetic_source.customers"
LANDING = f"{PROJECT}.synthetic_data.customers"
QUALITY = f"{PROJECT}.synthetic_data_quality"

# The three relationship models a local launch can name on the public data:
# model file, landing dataset, and the tables one launch of `order_items`
# generates.
RELATIONAL = {
    "solution_guides":
        ("config/relationships/gcp_public_fk_example.yaml", "thelook_synthetic",
         ("users", "orders", "order_items")),
    "star": ("scripts/local/relationships/thelook_star.yaml", "thelook_star",
             ("distribution_centers", "products", "users", "orders",
              "order_items")),
    "inventory": ("scripts/local/relationships/thelook_inventory.yaml",
                  "thelook_inventory", ("distribution_centers", "products",
                                        "inventory_items", "order_items")),
}

# The pool schema `B1RagEngine._pool_json_schema` sends for a column with a
# declared format: `pattern` constrains decoding itself.
EMAIL_PATTERN = r"[a-z]{3,12}\.[a-z]{3,12}@example\.(com|org|net)"
POOL_SCHEMA = {
    "type": "object",
    "properties": {
        "values": {
            "type": "array",
            "items": {
                "type": "string",
                "pattern": EMAIL_PATTERN
            }
        }
    },
    "required": ["values"],
}
POOL_PROMPT = ("Generate 8 distinct fictitious e-mail addresses for the column "
               "`email`. Return a JSON object with one key, `values`, holding "
               "the list.")


def _script(name: str):
  """Import `scripts/local/<name>.py`; its siblings import by bare name."""
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


def _reset_stack() -> None:
  """`stack.sh reset`: fresh emulators, with the default tables seeded."""
  reset = subprocess.run([str(_LOCAL / "stack.sh"), "reset"],
                         capture_output=True,
                         text=True,
                         check=False)
  if reset.returncode != 0:
    pytest.fail("scripts/local/stack.sh reset failed; is a Docker runtime "
                "installed (scripts/local/bootstrap_macos.sh)?\n" +
                reset.stderr[-800:])


@pytest.fixture(scope="session")
def emulators():
  """A FRESH pair of emulators, with the shims installed for the session.

    The stack is reset first: the BigQuery emulator keeps every query's
    result and slows down as they pile up, so a session on one that has
    been busy would not measure the same thing twice. Whatever had landed
    is discarded, as `stack.sh reset` says.
    """
  _reset_stack()
  shims = _script("emulator_shims")
  shims.install()
  shims.require_running()
  return shims


@pytest.fixture(scope="session")
def bigquery_client(emulators):  # pylint: disable=unused-argument
  """A google-cloud-bigquery client on the emulator."""
  from google.cloud import bigquery
  return bigquery.Client()


@pytest.fixture(scope="session")
def public_tables(emulators):  # pylint: disable=unused-argument
  """The public tables, seeded; fails when they were never downloaded."""
  if not _script("public_data").cached():
    pytest.fail("no public tables in data/thelook_ecommerce; run "
                "scripts/local/bootstrap_macos.sh --data")
  _script("seed_emulators").seed(public=True)


@pytest.fixture(scope="session")
def taxi_trips(bigquery_client):
  """A 3,000-row `trips` scenario, partitioned by day; fails when the
    public files were never downloaded. Small on purpose: the emulator keeps
    every table read back from it for the rest of the session.

    The stack is reset again before it. By this point a session has run the
    relational launches, and the emulator holds every result of theirs: on
    a 2 GB VM one full session in four ran out of memory in the loop test
    that follows (2026-12-03, `exit=137 oom=true`), and every test after it
    failed on a refused connection. A reset reseeds what `stack.sh up` seeds
    (the fixture tables and the public ones), which is what the later tests
    read; nothing they need was landed by an earlier test.
    """
  scenarios, seed = _script("skew_scenarios"), _script("seed_emulators")
  if not scenarios.cached():
    pytest.fail("no NYC taxi files in data/nyc_taxi; run "
                "scripts/local/bootstrap_macos.sh --data")
  _reset_stack()
  from google.cloud import storage
  table = scenarios.build("trips", scenarios.read(), 3_000)
  for dataset in (scenarios.SOURCE_DATASET, scenarios.LANDING_DATASET):
    seed.ensure_dataset(bigquery_client, dataset)
  seed.load_table(
      bigquery_client,
      storage.Client(),
      scenarios.SOURCE_DATASET,
      "trips",
      table,
      replace=True,
      fields=scenarios.schema(table),
      partition_by=scenarios.PARTITION_COLUMN)
  return table


@pytest.fixture(scope="session")
def local_server_ready():
  """Fails unless the server binary and the weights are in place."""
  if shutil.which("vllm") is None:
    pytest.fail("no `vllm` on PATH; run scripts/local/bootstrap_macos.sh")
  if not (_REPO / MODEL / "config.json").is_file():
    pytest.fail(f"no weights at {MODEL}; run "
                "scripts/local/bootstrap_macos.sh --weights")


@pytest.fixture(scope="module")
def local_client(local_server_ready, monkeypatch_module):  # pylint: disable=unused-argument
  """One real server for the module, stopped at the end."""
  from sdfb_beam.handlers.vllm_local_client import VLLMLocalModelClient

  # The served name is the repo-relative path, as in a launch.
  monkeypatch_module.chdir(_REPO)
  client = VLLMLocalModelClient(MODEL)
  yield client
  client.teardown()


@pytest.fixture(scope="module")
def monkeypatch_module():
  """A module-scoped `monkeypatch`."""
  patcher = pytest.MonkeyPatch()
  yield patcher
  patcher.undo()


class _Milestones(logging.Handler):
  """Collects `SDFB_MILESTONE` lines.

    Attached to the milestone logger itself: the launcher's
    `logging.basicConfig(force=True)` clears the root logger's handlers,
    `caplog`'s included.
    """

  def __init__(self) -> None:
    super().__init__()
    self.names: list[str] = []

  def emit(self, record: logging.LogRecord) -> None:
    match = re.search(r"name=(\w+)", record.getMessage())
    if match:
      self.names.append(match.group(1))


@pytest.fixture
def milestones():
  """The milestone names a launch logs."""
  handler = _Milestones()
  logger = logging.getLogger("sdfb.milestone")
  logger.addHandler(handler)
  yield handler.names
  logger.removeHandler(handler)


def _run_local(argv: list[str]) -> None:
  """One local launch; it must succeed."""
  # The launcher sets the process arguments and the working directory, as a
  # script may; a test puts both back.
  with pytest.MonkeyPatch.context() as patch:
    patch.setattr(sys, "argv", list(sys.argv))
    patch.chdir(Path.cwd())
    assert _script("run_local").main(argv) == 0


def _launch(engine: str, extra: list[str]) -> str:
  """One local launch of `customers`; returns its run id."""
  run_id = f"it-{engine}-{uuid.uuid4().hex[:8]}"
  _run_local([
      "--table", "customers", "--engine", engine, "--num_rows", "20",
      "--run_id", run_id, "--", *extra
  ])
  return run_id


def _launch_relational(name: str, num_rows: int, extra: list[str]) -> str:
  """One launch of `order_items` under a public-data model; its run id."""
  model, landing = RELATIONAL[name][:2]
  run_id = f"it-{name}-{uuid.uuid4().hex[:8]}"
  _run_local([
      "--table", "order_items", "--source_dataset", "thelook_ecommerce",
      "--landing_dataset", landing, "--relationships", model, "--num_rows",
      str(num_rows), "--run_id", run_id, "--", *extra
  ])
  return run_id


def _assert_component_landed_with_its_keys(client, name: str,
                                           run_id: str) -> dict[str, int]:
  """Every table of the component landed, recorded PASSED, with unique
    primary keys and no orphan foreign key; returns the rows per table."""
  from sdfb_core.contracts.relationships import parse_relationship_model

  model, landing, tables = RELATIONAL[name]
  checks = _script("peek").key_checks(
      client, parse_relationship_model((_REPO / model).read_text()), landing)
  assert {check.table for check in checks} == set(tables)
  assert [check for check in checks if check.violations] == []
  rows = {check.table: check.rows for check in checks}
  assert all(rows.values()), rows
  records = _rows(
      client, "SELECT landing_table, status, dlq_count "
      f"FROM `{QUALITY}.validation_runs` "
      f"WHERE STARTS_WITH(run_id, '{run_id}-')")
  assert {
      r["landing_table"]: (r["status"], r["dlq_count"]) for r in records
  } == {
      f"{PROJECT}.{landing}.{table}": ("PASSED", 0) for table in tables
  }
  return rows


def _rows(client, sql: str) -> list:
  return list(client.query(sql).result())


def _assert_landed_and_recorded(client, run_id: str) -> None:
  (landed,) = _rows(
      client, "SELECT COUNT(*) AS n, COUNT(DISTINCT customer_id) AS k "
      f"FROM `{LANDING}`")
  assert (landed["n"], landed["k"]) == (20, 20)
  (record,) = _rows(
      client, "SELECT status, engine, model_uri, valid_count "
      f"FROM `{QUALITY}.validation_runs` WHERE run_id = '{run_id}'")
  assert record["status"] == "PASSED"
  assert record["valid_count"] == 20
  # Recorded exactly as launched: a repo-relative path, no home directory.
  assert record["model_uri"] == MODEL
  (rejected,) = _rows(
      client,
      f"SELECT COUNT(*) AS n FROM `{QUALITY}.dlq` WHERE run_id = '{run_id}'")
  assert rejected["n"] == 0


# ---------------------------------------------------------------------------
# emulator: the pipeline's BigQuery and GCS paths, no model.
# ---------------------------------------------------------------------------


@pytest.mark.emulator
def test_reference_sample_reads_the_emulator(emulators):  # pylint: disable=unused-argument
  from sdfb_beam.io.bq_sources import load_reference_rows

  rows = load_reference_rows(table=SOURCE, limit=5)
  assert len(rows) == 5
  assert {"customer_id", "email", "signup_at", "tier"} <= set(rows[0])


@pytest.mark.emulator
def test_ddl_is_extracted_live_from_the_emulator(emulators):  # pylint: disable=unused-argument
  from sdfb_beam.ddl.extractor import extract_table_schema

  schema = extract_table_schema(SOURCE)
  assert [c.name for c in schema.columns] == [
      "customer_id", "email", "signup_at", "country", "tier", "lifetime_value"
  ]
  assert schema.columns[0].description == "Surrogate customer key."


@pytest.mark.emulator
def test_launch_with_the_fake_client_lands_rows(bigquery_client):
  """The unchanged launcher and Beam's FILE_LOADS sinks, on the emulators."""
  run_id = _launch("b1_rag", ["--client_type=fake"])
  _assert_landed_and_recorded(bigquery_client, run_id)


@pytest.mark.emulator
@pytest.mark.parametrize("name", sorted(RELATIONAL))
def test_a_relational_launch_lands_a_component_with_its_keys_intact(
    name, bigquery_client, public_tables):  # pylint: disable=unused-argument
  """One job per model, on the public tables: every table of the component
    lands, no key repeats and no foreign key is orphaned."""
  run_id = _launch_relational(name, 100, ["--client_type=fake"])
  rows = _assert_component_landed_with_its_keys(bigquery_client, name, run_id)
  if name == "inventory":
    # The model's last edge is one-to-one in the source, so no stock item
    # is sold twice in what landed.
    (sold,) = _rows(
        bigquery_client, "SELECT COUNT(*) AS n, "
        "COUNT(DISTINCT inventory_item_id) AS k "
        f"FROM `{PROJECT}.thelook_inventory.order_items`")
    assert sold["n"] == sold["k"] == rows["order_items"]
    # A root with its own row count in the model keeps it.
    assert rows["distribution_centers"] == 10
  else:
    assert rows["users"] == 100


@pytest.mark.emulator
def test_the_public_subset_in_the_emulator_is_referentially_closed(
    bigquery_client, public_tables):  # pylint: disable=unused-argument
  """What was loaded, checked where it landed and by SQL: the seed's own
    verification ran on the tables before the load, not after it."""
  peek, public_data = _script("peek"), _script("public_data")
  for edge in public_data.FOREIGN_KEYS:
    sql = peek.orphan_sql(f"{PROJECT}.thelook_ecommerce.{edge.child}",
                          edge.cols,
                          f"{PROJECT}.thelook_ecommerce.{edge.parent}",
                          edge.ref_cols)
    (orphans,) = _rows(bigquery_client, sql)
    assert orphans["n"] == 0, edge
  (catalog,) = _rows(
      bigquery_client,
      f"SELECT COUNT(*) AS n FROM `{PROJECT}.thelook_synthetic.products`")
  (source,) = _rows(
      bigquery_client,
      f"SELECT COUNT(*) AS n FROM `{PROJECT}.thelook_ecommerce.products`")
  assert catalog["n"] == source["n"] > 0


@pytest.mark.emulator
def test_a_launch_writes_the_stores_a_deployment_provisions(
    bigquery_client, public_tables):  # pylint: disable=unused-argument
  """ADR 0047 D10: with the stores named, as the local config names them, a
    relational launch populates the RAG chunks, records its source
    statistics and caches the fan-out it measured, as a Dataflow launch
    does. The last two are load jobs the emulator only finishes through the
    shim."""
  _launch_relational("solution_guides", 60, ["--client_type=fake"])
  for table in ("synthetic_rag.rag_chunks", "synthetic_rag.source_table_stats",
                "synthetic_data_quality.fk_fanout_stats"):
    (count,) = _rows(bigquery_client,
                     f"SELECT COUNT(*) AS n FROM `{PROJECT}.{table}`")
    assert count["n"] > 0, table


@pytest.fixture(scope="session")
def text_catalog(bigquery_client, public_tables):  # pylint: disable=unused-argument
  """The `catalog` text scenario at 400 rows, its landing table provisioned
    empty and described (ADR 0050 D1); returns the scenarios module."""
  text, seed = _script("text_scenarios"), _script("seed_emulators")
  from google.cloud import storage
  table = text.build("catalog", _script("public_data").read(), 400)
  for dataset in (text.SOURCE_DATASET, text.LANDING_DATASET):
    seed.ensure_dataset(bigquery_client, dataset)
  seed.load_table(
      bigquery_client,
      storage.Client(),
      text.SOURCE_DATASET,
      "catalog",
      table,
      replace=True)
  seed.provision_landing(
      bigquery_client,
      text.LANDING_DATASET,
      "catalog",
      text.schema("catalog", table),
      replace=True)
  return text


@pytest.mark.emulator
def test_a_launch_reads_its_constraints_from_the_landing_table(
    bigquery_client, text_catalog, milestones):
  """ADR 0050 D1. The source carries no description and the landing table,
    provisioned before the launch, carries them all: the launch finds both
    constraints, samples the pattern one without the model and runs a pool
    ladder for the other. The descriptions are still on the landing table
    after the launch has overwritten its rows."""
  landing = f"{PROJECT}.{text_catalog.LANDING_DATASET}.catalog"
  source = bigquery_client.get_table(
      f"{PROJECT}.{text_catalog.SOURCE_DATASET}.catalog")
  assert not any(field.description for field in source.schema)
  _run_local([
      "--table", "catalog", "--source_dataset", text_catalog.SOURCE_DATASET,
      "--num_rows", "60", "--run_id", f"it-text-{uuid.uuid4().hex[:8]}", "--",
      "--client_type=fake"
  ])
  assert "target_metadata_overlaid" in milestones, milestones
  assert "prompt_constraints_found" in milestones
  assert "prompt_constraints_none" not in milestones
  assert "constraint_sampler_active" in milestones
  assert "freetext_pool_built" in milestones
  rows = _rows(bigquery_client, f"SELECT name, sku FROM `{landing}`")
  assert len(rows) == 60
  assert all(re.fullmatch(r"[0-9A-F]{32}", row["sku"]) for row in rows)
  described = {
      field.name: field.description or ""
      for field in bigquery_client.get_table(landing).schema
  }
  assert all(described.values())
  assert text_catalog.MARKER in described["name"]


@pytest.mark.emulator
def test_a_scenario_table_keeps_its_partitioning_and_descriptions(
    bigquery_client, taxi_trips):
  """ADR 0047 D11: what a launch reads back from the source."""
  table = bigquery_client.get_table(f"{PROJECT}.nyc_taxi.trips")
  assert table.time_partitioning.field == "pickup_datetime"
  assert all(field.description for field in table.schema)
  (count,) = _rows(bigquery_client,
                   f"SELECT COUNT(*) AS n FROM `{PROJECT}.nyc_taxi.trips`")
  assert count["n"] == taxi_trips.num_rows == 3_000


@pytest.fixture(scope="session")
def loop_run(taxi_trips, tmp_path_factory):  # pylint: disable=unused-argument
  """One run of the inner loop on the 3,000-row scenario: `(run directory,
    ledger directory, the history module)`.

    The ledger is a temporary directory and the history is served by the
    emulator this session resets, so a test run is in nobody's history.
    """
  if shutil.which("uv") is None:
    pytest.fail("no `uv` on PATH: the loop runs the standalone evaluator "
                "with `uv run --project packages/sdfb-evaluation`")
  out = tmp_path_factory.mktemp("loop")
  loop, history = _script("loop"), _script("history")
  work = _script("emulator_shims").DEFAULT_BIGQUERY_HOST
  with pytest.MonkeyPatch.context() as patch:
    patch.setattr(loop, "RUNS", out)
    patch.setattr(loop, "SOURCES", out / "_sources")
    patch.setattr(history, "LEDGER", out / "_history")
    patch.setattr(history, "HOST", work)
    assert loop.main([
        "run", "--table", "trips", "--source_dataset", "nyc_taxi", "--num_rows",
        "1000", "--reference_rows", "1500", "--label", "it", "--",
        "--client_type=fake", "--seed=7"
    ]) == 0
    (run,) = [p for p in out.iterdir() if not p.name.startswith("_")]
    yield run, out / "_history", history


@pytest.mark.emulator
def test_the_loop_scores_what_a_launch_landed(loop_run):
  """ADR 0047 D12, end to end: launch, export in reference order, the
    standalone evaluator offline, the digest, the scoreboard. The engine
    draws each column on its own, so the readings are the known defect: the
    evaluator fails the correlation and detection tests, the dependent pairs
    are lost (all, or all but one: on a thousand rows one pair can land
    inside the tolerance by chance, and which seed does it is not the
    engine's doing), and the within-row rules of the source are broken."""
  run, _, _ = loop_run
  board = json.loads((run / "scoreboard.json").read_text(encoding="utf-8"))
  trips = board["tables"]["trips"]
  assert (trips["rows_source"], trips["rows_synthetic"]) == (3_000, 1_000)
  structure = trips["structure"]
  assert structure["table.corr_max_delta"]["status"] == "fail"
  assert structure["table.detection_auc"]["status"] == "fail"
  spearman = board["dependence"]["pair.spearman_delta"]
  assert spearman["source_dependent"] > 1
  assert spearman["lost"] >= spearman["source_dependent"] - 1
  assert spearman["invented"] == 0
  rules = {
      (r["kind"], tuple(r["columns"])): r["violations"] for r in trips["rules"]
  }
  assert rules[("ordered", ("pickup_datetime", "dropoff_datetime"))] > 0.2
  assert trips["partition"]["column"] == "pickup_datetime"
  # What the run cost, for the ledger.
  assert board["seconds"]["launch"] > 0 and board["seconds"]["evaluate"] > 0
  # The evidence pack the report prompt reads, both sides.
  for side in ("real", "oss"):
    assert (run / "digest" / side / "evaluation_digest.json").is_file()
  # The source rows of the fixture are in the launch's reference order.
  from sdfb_beam.io.bq_sources import load_reference_rows
  first = load_reference_rows(table=f"{PROJECT}.nyc_taxi.trips", limit=5)
  exported = json.loads(
      (run / "fixture" / "trips.source.json").read_text(encoding="utf-8"))
  assert [row["pickup_datetime"] for row in exported[:5]
         ] == [row["pickup_datetime"].isoformat() for row in first]


@pytest.mark.emulator
def test_a_loop_runs_evaluation_names_the_generation_it_scored(
    loop_run, bigquery_client):
  """ADR 0047 D13: the launch's `validation_runs` rows travel with the
    evaluation, so its registry row names the run ids, the generator's
    version and its configuration; both are in the ledger, and in the
    history the GUI reads."""
  run, ledger, history = loop_run
  board = json.loads((run / "scoreboard.json").read_text(encoding="utf-8"))
  entry = history.entry(run.name, ledger)
  assert history.unlinked(entry) == []
  final, (launched,) = entry.final(), entry.generation()
  assert final["base_run_id"] == launched["run_id"] == board["run_id"]
  assert final["params_source"] == "validation_runs"
  assert final["generator_version"] == launched["generator_version"]
  assert final["generator_config_digest"] == launched["config_digest"]
  assert final["seed"] == "7"
  # The evaluator's reference panel is the sample the generator digested.
  assert [(t["run_id"], t["reference_verified"]) for t in final["tables"]
         ] == [(launched["run_id"], True)]
  facts = entry.facts()
  assert facts["rows_landed"] == 1_000 and facts["rows_per_second"] > 0
  identifier = final["evaluation_id"]
  (served,) = _rows(
      bigquery_client, "SELECT a.evaluation_id, r.run_id, r.generator_version "
      f"FROM `{QUALITY}.evaluation_latest` AS a "
      f"JOIN `{QUALITY}.validation_runs` AS r ON r.run_id = a.base_run_id "
      f"WHERE a.evaluation_id = '{identifier}'")
  assert served["run_id"] == launched["run_id"]
  assert served["generator_version"] == launched["generator_version"]
  # The nested record reads back field by field: the reason rows are
  # inserted and not loaded (the emulator misreads a loaded record).
  (table,) = _rows(
      bigquery_client, "SELECT t.name, t.run_id, t.scope_reason FROM "
      f"`{QUALITY}.evaluation_latest` AS a, UNNEST(a.tables) AS t "
      f"WHERE a.evaluation_id = '{identifier}'")
  assert (table["name"], table["run_id"]) == ("trips", launched["run_id"])
  assert table["scope_reason"].startswith("offline fixture")


def _free_port() -> int:
  with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    return int(sock.getsockname()[1])


def _get_json(url: str, timeout: float = 60.0):
  with urllib.request.urlopen(url, timeout=timeout) as response:
    return json.loads(response.read().decode("utf-8"))


@pytest.fixture
def gui_api(loop_run):  # pylint: disable=unused-argument
  """The platform GUI's server reading the emulator the loop published to,
    as `stack.sh gui` starts it: its base URL. Skipped where the GUI was
    never installed (it has its own toolchain and its own checks)."""
  gui = _REPO / "gui"
  if shutil.which("npm") is None or not (gui / "node_modules").is_dir():
    pytest.skip("the GUI is not installed on this machine: "
                "`scripts/local/stack.sh gui` installs and starts it")
  port = _free_port()
  base = f"http://127.0.0.1:{port}"
  env = {
      **os.environ,
      "DATA_SOURCE": "bigquery",
      "GCP_PROJECT": PROJECT,
      "BQ_EMULATOR_HOST": _script("emulator_shims").DEFAULT_BIGQUERY_HOST,
      "PORT": str(port),
      "LOG_LEVEL": "error",
  }
  # Its own process group: `npm start` runs the server as a grandchild.
  with subprocess.Popen(["npm", "start", "--silent"],
                        cwd=gui,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        start_new_session=True) as server:
    try:
      deadline = time.monotonic() + 60
      while True:
        try:
          _get_json(f"{base}/api/health", timeout=2)
          break
        except (urllib.error.URLError, OSError):
          if server.poll() is not None or time.monotonic() > deadline:
            output = server.stdout.read().decode() if server.stdout else ""
            pytest.fail(f"the GUI server did not start:\n{output[-2000:]}")
          time.sleep(0.5)
      yield base
    finally:
      with contextlib.suppress(ProcessLookupError):
        os.killpg(server.pid, signal.SIGTERM)
      server.wait(timeout=20)


@pytest.mark.emulator
def test_the_gui_serves_a_published_run_with_its_generation(loop_run, gui_api):
  """ADR 0047 D13: the GUI's own queries, sent to an emulator through
    `BQ_EMULATOR_HOST`, list the loop's run as an evaluation, join it to the
    generation it scored and compare two evaluations of it. Every answer
    passes the server's contract validation, or the route would answer
    500."""
  run, ledger, history = loop_run
  entry = history.entry(run.name, ledger)
  final, (launched,) = entry.final(), entry.generation()
  identifier = final["evaluation_id"]
  assert _get_json(f"{gui_api}/api/health")["mode"] == "bigquery"
  listed = _get_json(f"{gui_api}/api/evaluations")
  (item,) = [
      row for row in listed["items"] if row["evaluation_id"] == identifier
  ]
  assert item["base_run_id"] == launched["run_id"]
  assert item["params_source"] == "validation_runs"
  assert item["generator_version"] == launched["generator_version"]
  assert item["generator_config_digest"] == launched["config_digest"]
  one = _get_json(f"{gui_api}/api/evaluations/{identifier}")
  assert identifier in json.dumps(one)
  # The run view's generation record: the launch's own row and its snapshot.
  record = _get_json(f"{gui_api}/api/evaluations/{identifier}/record")
  assert [row["run_id"] for row in record["runs"]] == [launched["run_id"]]
  assert record["snapshot_run_id"] == launched["run_id"]
  assert record["snapshot"]["values"]
  assert record["version_mismatch"] is False
  # The list's filters, and one metric over time.
  facets = _get_json(f"{gui_api}/api/facets")
  assert launched["generator_version"] in json.dumps(facets)
  trend = _get_json(
      f"{gui_api}/api/trend?metric_id=table.detection_auc&table=trips")
  assert identifier in json.dumps(trend)
  # Compare needs two: the same landed rows evaluated again, which is a
  # second evaluation of the same generation.
  assert _script("loop").main([
      "eval", "--table", "trips", "--source_dataset", "nyc_taxi", "--num_rows",
      "1000", "--reference_rows", "1500", "--run_id", launched["run_id"],
      "--label", "again"
  ]) == 0
  again = [
      found.final()["evaluation_id"]
      for found in history.entries(ledger)
      if found.run != run.name
  ]
  assert len(again) == 1 and again[0] != identifier
  compared = _get_json(f"{gui_api}/api/compare?ids={identifier},{again[0]}")
  assert {row["evaluation_id"] for row in compared["evaluations"]
         } == {identifier, again[0]}
  assert compared["missing"] == []
  assert compared["metrics"] and compared["params"]
  # Two evaluations of one generation differ in no generation parameter.
  assert {row["base_run_id"] for row in compared["evaluations"]
         } == {launched["run_id"]}


@pytest.mark.emulator
def test_the_history_is_rebuilt_from_the_ledger_alone(loop_run,
                                                      bigquery_client):
  """Publishing twice adds nothing, and an emptied history comes back from
    the files: the ledger is the record, the emulator a serving copy."""
  run, ledger, history = loop_run
  kept = history.entries(ledger)
  served = history.client()
  assert sum(history.publish(history.entry(run.name, ledger),
                             served).values()) == 0
  assert history.rebuild(served, ledger) == (len(kept), [])
  (count,) = _rows(bigquery_client,
                   f"SELECT COUNT(*) AS n FROM `{QUALITY}.evaluation_latest`")
  assert count["n"] == len(kept) >= 1
  (metrics,) = _rows(
      bigquery_client,
      f"SELECT COUNT(*) AS n FROM `{QUALITY}.evaluation_metrics`")
  assert metrics["n"] == sum(
      len(found.evaluation("evaluation_metrics")) for found in kept) > 0


# ---------------------------------------------------------------------------
# local_llm: the production request against a real local server.
# ---------------------------------------------------------------------------


@pytest.mark.local_llm
def test_guided_json_returns_schema_valid_choices(local_client):
  """`response_format=json_schema` with `n=4`, as `b1_rag` builds a pool."""
  choices = local_client.generate_json(POOL_PROMPT, POOL_SCHEMA, n=4)
  assert len(choices) == 4
  for choice in choices:
    assert choice["values"]
    for value in choice["values"]:
      assert re.fullmatch(EMAIL_PATTERN, value), value


@pytest.mark.local_llm
def test_sampling_overrides_are_accepted(local_client):
  """A seed, and the escalation ladder's `top_p=1.0, top_k=0`."""
  seeded = [
      local_client.generate_json(POOL_PROMPT, POOL_SCHEMA, seed=1234)
      for _ in range(2)
  ]
  assert seeded[0] == seeded[1]
  assert local_client.generate_json(
      POOL_PROMPT, POOL_SCHEMA, temperature=1.0, top_p=1.0, top_k=0)


@pytest.mark.local_llm
def test_a_second_client_reuses_the_running_server(local_client):
  """The inherited reuse probe: one server per process, however many
    clients (one per DoFn thread on a worker)."""
  from sdfb_beam.handlers.vllm_local_client import VLLMLocalModelClient

  local_client.setup()
  second = VLLMLocalModelClient(MODEL)
  second.setup()
  try:
    assert second._server is None  # pylint: disable=protected-access
    assert second.generate_json(POOL_PROMPT, POOL_SCHEMA)
  finally:
    second.teardown()
  # The first client's server survives its sibling's teardown.
  assert local_client.generate_json(POOL_PROMPT, POOL_SCHEMA)


# ---------------------------------------------------------------------------
# local_llm + emulator: one launch, the whole local stack.
# ---------------------------------------------------------------------------


@pytest.mark.local_llm
@pytest.mark.emulator
@pytest.mark.parametrize("engine", ["b1_rag", "b2_library"])
def test_launch_with_the_real_model_lands_rows(engine, bigquery_client,
                                               local_server_ready, milestones):  # pylint: disable=unused-argument
  run_id = _launch(engine, [])
  _assert_landed_and_recorded(bigquery_client, run_id)
  # A run that never reached the model would prove nothing about serving.
  assert {"vllm_ready", "vllm_reuse"} & set(milestones), milestones


@pytest.mark.local_llm
@pytest.mark.emulator
def test_a_relational_launch_takes_its_text_from_the_model(
    bigquery_client, public_tables, local_server_ready, milestones):  # pylint: disable=unused-argument
  """About three minutes. With the product's defaults the public tables
    need no model at all (every text column is grown from its shape), so
    the expansion is switched off to put the model in the loop."""
  run_id = _launch_relational("solution_guides", 40,
                              ["--freetext_expansion=off"])
  rows = _assert_component_landed_with_its_keys(bigquery_client,
                                                "solution_guides", run_id)
  assert rows["users"] == 40
  assert {"vllm_ready", "vllm_reuse"} & set(milestones), milestones
  assert "freetext_pool_built" in milestones
