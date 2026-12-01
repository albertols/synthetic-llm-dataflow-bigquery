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

    scripts/local/stack.sh up
    uv run pytest -m emulator -q                  # ~30 s: BigQuery + GCS
    uv run pytest -m local_llm -q                 # the real model
    uv run pytest -m "local_llm or emulator" -q   # everything, end to end

  emulator    the BigQuery and GCS emulators answer on loopback
  local_llm   vllm-metal is installed and the weights are under models/

Having opted in, a missing prerequisite FAILS with what to run; it does not
skip. A green run therefore means the stack was really exercised.

What the three groups prove:

  emulator              the pipeline's own readers, and the unchanged
                        launcher with Beam's FILE_LOADS sinks, work against
                        the emulators (fake client, so it is fast)
  local_llm             the production request, sent by the local client to
                        a real server, returns schema-valid JSON
  local_llm + emulator  one launch, real model and emulators: rows land, the
                        run is recorded PASSED, and the server was used

Design: docs/DESIGN.md §1 Architecture; §3 Serving (ADR 0047).
"""

# Test module: fixtures are redefined as arguments on purpose, and the
# pipeline and Google imports wait for the shims to be installed.
# pylint: disable=redefined-outer-name,import-outside-toplevel

from __future__ import annotations

import importlib
import logging
import re
import shutil
import sys
import uuid
from pathlib import Path
from urllib.request import urlopen

import pytest

_REPO = Path(__file__).resolve().parents[4]
_LOCAL = _REPO / "scripts" / "local"
MODEL = "models/qwen-2.5-7b-instruct/v1"
PROJECT = "sdfb-local"
SOURCE = f"{PROJECT}.synthetic_source.customers"
LANDING = f"{PROJECT}.synthetic_data.customers"
QUALITY = f"{PROJECT}.synthetic_data_quality"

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


@pytest.fixture(scope="session")
def emulators():
  """Shims installed for the session; fails when an emulator is down."""
  shims = _script("emulator_shims")
  for name, url in (("BigQuery",
                     f"{shims.DEFAULT_BIGQUERY_HOST}/bigquery/v2/projects/"
                     f"{PROJECT}/datasets"),
                    ("GCS", f"{shims.DEFAULT_GCS_HOST}/storage/v1/b")):
    try:
      with urlopen(url, timeout=3):
        pass
    except OSError as exc:
      pytest.fail(f"the {name} emulator does not answer at {url} ({exc}); "
                  "run scripts/local/stack.sh up")
  shims.install()
  _script("seed_emulators").seed()
  return shims


@pytest.fixture(scope="session")
def bigquery_client(emulators):  # pylint: disable=unused-argument
  """A google-cloud-bigquery client on the emulator."""
  from google.cloud import bigquery
  return bigquery.Client()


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


def _launch(engine: str, extra: list[str]) -> str:
  """One local launch of `customers`; returns its run id."""
  run_id = f"it-{engine}-{uuid.uuid4().hex[:8]}"
  # The launcher sets the process arguments and the working directory, as a
  # script may; a test puts both back.
  with pytest.MonkeyPatch.context() as patch:
    patch.setattr(sys, "argv", list(sys.argv))
    patch.chdir(Path.cwd())
    rc = _script("run_local").main([
        "--table", "customers", "--engine", engine, "--num_rows", "20",
        "--run_id", run_id, "--", "--write_disposition=overwrite", *extra
    ])
  assert rc == 0
  return run_id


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
