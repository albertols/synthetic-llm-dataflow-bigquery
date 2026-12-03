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
"""Point THIS process's BigQuery and GCS clients at the local emulators.

The pipeline is not changed to know about emulators. `install()` is called by
the local launcher (`scripts/local/run_local.py`) and by the `emulator`
tests, before any client exists, and redirects what the pipeline already
uses:

  google-cloud-bigquery   honours `BIGQUERY_EMULATOR_HOST` on its own, but
                          still asks `google.auth.default()` for credentials
  google-cloud-storage    honours `STORAGE_EMULATOR_HOST`
  Beam `WriteToBigQuery`  submits its load jobs through an apitools client
                          whose base URL is a class attribute, not an option

So the shim sets the two variables, makes `google.auth.default()` return
anonymous credentials, and repoints that one class attribute. It also bounds
the BigQuery client's retries, which the emulator's error codes would
otherwise stretch to minutes (`_cap_bigquery_retries`). It patches
process state, which is why it only works with an in-process runner
(`FnApiRunner`, the launcher's choice) and why it refuses any host that is
not loopback: anonymous credentials must never be aimed at a real endpoint.

Nothing in `packages/` imports this module.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# The Google and Beam imports happen inside `install`, after the environment
# they read at import or construction time is in place.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import os
from urllib.parse import urlsplit

DEFAULT_BIGQUERY_HOST = "http://127.0.0.1:9050"
DEFAULT_GCS_HOST = "http://127.0.0.1:4443"
DEFAULT_PROJECT = "sdfb-local"
# The GCS emulator's one bucket: the launcher's temp location, the seed
# files, and the rows of the load jobs `_load_json_through_gcs` reroutes.
DEFAULT_BUCKET = "sdfb-local"
SHIM_LOAD_PREFIX = "shim-loads"

# How long a BigQuery call may be retried against the emulator.
RETRY_DEADLINE_S = 5.0

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class NotLoopbackError(ValueError):
  """An emulator host that is not on this machine."""


def require_loopback(url: str) -> str:
  """Return `url` unchanged when it names a loopback HTTP endpoint."""
  parts = urlsplit(url)
  if parts.scheme != "http" or parts.hostname not in _LOOPBACK:
    raise NotLoopbackError(
        f"{url!r} is not a loopback http:// address; the emulator shims send "
        "anonymous credentials and only ever target this machine")
  return url


def install(
    bigquery_host: str = DEFAULT_BIGQUERY_HOST,
    gcs_host: str = DEFAULT_GCS_HOST,
    project: str = DEFAULT_PROJECT,
) -> None:
  """Redirect this process's BigQuery and GCS traffic to the emulators.

    Idempotent. Call it before the first client is built; a client that
    already exists keeps the endpoint it was created with.
    """
  bigquery_host = require_loopback(bigquery_host).rstrip("/")
  gcs_host = require_loopback(gcs_host).rstrip("/")

  os.environ["BIGQUERY_EMULATOR_HOST"] = bigquery_host
  os.environ["STORAGE_EMULATOR_HOST"] = gcs_host
  os.environ["GOOGLE_CLOUD_PROJECT"] = project
  # A corporate proxy must not see, or swallow, loopback traffic.
  for name in ("NO_PROXY", "no_proxy"):
    hosts = [h for h in os.environ.get(name, "").split(",") if h]
    for host in ("127.0.0.1", "localhost"):
      if host not in hosts:
        hosts.append(host)
    os.environ[name] = ",".join(hosts)

  import google.auth
  from google.auth.credentials import AnonymousCredentials

  def _anonymous_default(*_args: object,
                         **_kwargs: object) -> tuple[AnonymousCredentials, str]:
    return AnonymousCredentials(), project

  google.auth.default = _anonymous_default

  # Beam's load, copy and extract jobs (apitools). `url=''` falls back to
  # this attribute in `BigqueryV2.__init__`.
  from apache_beam.io.gcp.internal.clients.bigquery import bigquery_v2_client
  bigquery_v2_client.BigqueryV2.BASE_URL = f"{bigquery_host}/bigquery/v2/"

  # With credentials supplied apitools never looks for its own; this closes
  # the path where it would, which ends in an interactive OAuth flow.
  from apitools.base.py import base_api
  base_api._SkipGetCredentials = lambda: True  # pylint: disable=protected-access

  # Every BigQuery sink asks the GCE metadata server for a Dataflow job id:
  # a 5 s timeout per sink on a machine that has no such server.
  from apache_beam.io.gcp import gce_metadata_util
  gce_metadata_util.fetch_dataflow_job_id = lambda: ""

  _cap_bigquery_retries(RETRY_DEADLINE_S)
  _load_json_through_gcs(DEFAULT_BUCKET)


def require_running(project: str = DEFAULT_PROJECT) -> None:
  """Exit with one line, not a retry traceback, when an emulator is down.

    Call it after `install`. An emulator that stopped (the BigQuery one is
    killed when the VM runs out of memory) otherwise surfaces as a connection
    error several layers down in whichever client asked first.
    """
  from urllib.error import URLError
  from urllib.request import urlopen

  bigquery_host = os.environ["BIGQUERY_EMULATOR_HOST"]
  gcs_host = os.environ["STORAGE_EMULATOR_HOST"]
  probes = {
      "BigQuery": f"{bigquery_host}/bigquery/v2/projects/{project}/datasets",
      "GCS": f"{gcs_host}/storage/v1/b",
  }
  for name, url in probes.items():
    try:
      with urlopen(url, timeout=3):
        pass
    except (URLError, OSError) as error:
      raise SystemExit(
          f"the {name} emulator does not answer at {url} ({error}). "
          "Start the stack: scripts/local/stack.sh up") from error


def _cap_bigquery_retries(seconds: float) -> None:
  """Bound google-cloud-bigquery's default retry deadlines, in place.

    The emulator reports most failures as `internalError` (HTTP 500), also
    where BigQuery answers 404 or 409, and the client treats that reason as
    transient: it retries for 10 minutes on a call and 40 on a query job. A
    probe the pipeline wraps in `try/except` would stall a local run that
    long before its `except` ran. Measured: `create_dataset(exists_ok=True)`
    on an existing dataset held a script for 8 minutes.

    The objects are mutated rather than replaced because every client method
    captured them as a default argument when the library was imported.
    """
  from google.cloud.bigquery import retry as bq_retry

  for name in ("DEFAULT_RETRY", "DEFAULT_JOB_RETRY",
               "_DEFAULT_QUERY_JOB_INSERT_RETRY",
               "_DEFAULT_GET_JOB_CONFLICT_RETRY"):
    default = getattr(bq_retry, name, None)
    if default is not None:
      default._timeout = seconds  # pylint: disable=protected-access


def _load_json_through_gcs(bucket: str) -> None:
  """Make `Client.load_table_from_json` a load job the emulator finishes.

    The emulator's reply to an UPLOADED load job carries no state, which the
    client reads as "not started" and re-submits; a load job that reads
    `gs://` from the GCS emulator completes normally. The stores that append
    outside Beam's sinks (free-text pools, source statistics, fan-out
    statistics) all load with `load_table_from_json`, so here the rows go to
    the bucket as newline-delimited JSON and the same job config loads them
    from there. It stays a load job, with its schema and write disposition,
    not a streamed insert.

    The object is only that job's input, so it is removed once the job is
    over: a session that appends to the stores thousands of times would
    otherwise keep every one of them on the emulator's disk.
    """
  import contextlib
  import json
  import uuid

  from google.cloud import bigquery, storage

  def load_table_from_json(self, json_rows, destination, **kwargs):
    given = kwargs.get("job_config")
    # A copy: the caller's config is not this shim's to change.
    job_config = bigquery.LoadJobConfig.from_api_repr(
        given.to_api_repr()) if given is not None else bigquery.LoadJobConfig()
    job_config.source_format = bigquery.SourceFormat.NEWLINE_DELIMITED_JSON
    blob = storage.Client(project=self.project).bucket(bucket).blob(
        f"{SHIM_LOAD_PREFIX}/{uuid.uuid4().hex}.jsonl")
    lines = (json.dumps(row, separators=(",", ":")) for row in json_rows)
    blob.upload_from_string(
        "\n".join(lines) + "\n", content_type="application/json")
    job = self.load_table_from_uri(
        f"gs://{bucket}/{blob.name}", destination, job_config=job_config)
    try:
      # The caller's own `.result()` then returns at once, or raises what
      # this raises.
      job.result()
    finally:
      with contextlib.suppress(Exception):
        blob.delete()
    return job

  bigquery.Client.load_table_from_json = load_table_from_json
