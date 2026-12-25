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
"""What a launch decides for `b5_nemo_safe_synthesizer` before its job
starts (ADR 0054).

Three things are fixed driver-side, once, because three parties must agree
on them and none can ask another:

    the fit stage     stores a table's adapter under a key
    the model server  is started with every adapter of the job, by name
    the engines       look their table's adapter up and ask for it by name

The key is a hash of the table's fit spec (`plan_fit`), and the name and
the store path are made from it. `plan_table` computes it from the launch's
own context, with the columns in-job parent edges will claim already left
out, and puts it in the table's config: an engine built later, from a
context the job has amended, reads that key and never recomputes it.

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from sdfb_core.config.model import GeneratorConfig
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    ENGINE_NAME,
    GUIDE_SERVER_CONFIG,
    GUIDE_SERVER_FLAG,
    RECORD_GUIDE_SCHEMA,
    base_family,
    encode_row,
    plan_fit,
)
from sdfb_core.observability import log_milestone

from sdfb_beam.handlers.fake_client import FakeModelClient
from sdfb_beam.nemo.fake_trainer import FakeAdapterTrainer
from sdfb_beam.nemo.store import AdapterStore, ServedAdapter, ServedAdapters
from sdfb_beam.nemo.trainer import SubprocessTrainer, runtime_python
from sdfb_beam.pipeline import (
    AdapterFit,
    PipelineConfig,
    TableSpec,
    generation_context,
)

logger = logging.getLogger(__name__)

CLIENT_FAKE = "fake"
CLIENT_LOCAL = "vllm_local"
# The clients that can continue a prompt as written (`complete_text`).
CLIENTS = ("vllm", CLIENT_LOCAL, CLIENT_FAKE)
# The variables the images bake their coordinates into (docker/Dockerfile).
IMAGE_ENV = "SDFB_SDK_CONTAINER_IMAGE"
NEMO_IMAGE_ENV = "SDFB_NEMO_SDK_CONTAINER_IMAGE"
# Under the job's temp location, and under a checkout's working directory.
_TEMP_DIRECTORY = "sdfb-adapters"
# Rows a batch below which a launch is told its batches are small.
SMALL_BATCH = 64
_LOCAL_DIRECTORY = os.path.join("output", "adapters")


def is_nemo(engine: str) -> bool:
  return engine == ENGINE_NAME


def check_launch(*, client_type: str, model_uri: str) -> None:
  """Stop a launch that cannot work, before anything is read or started.

    Raises:
      SystemExit: the client cannot continue a prompt, the base model names
        no family NeMo Safe Synthesizer has, or (on the local stack, where
        this machine is also the worker) the NeMo environment is missing.
    """
  if client_type not in CLIENTS:
    clients = ", ".join(CLIENTS)
    raise SystemExit(f"engine={ENGINE_NAME} needs serving.client_type in "
                     f"{clients}; got {client_type!r}")
  if client_type == CLIENT_FAKE:
    return
  if base_family(model_uri) is None:
    raise SystemExit(
        f"engine={ENGINE_NAME} fine-tunes serving.model_uri, and NeMo Safe "
        "Synthesizer picks the model's family from a name in its path: "
        f"{model_uri!r} holds none of tinyllama, qwen, llama32, smollm2, "
        "smollm3, mistral, nemotron, granite. Stage the base model under a "
        "path that names it (docs/MODEL_LAYOUT.md).")
  if client_type == CLIENT_LOCAL:
    try:
      runtime_python()
    except RuntimeError as error:
      raise SystemExit(str(error)) from error


def worker_image(engine: str, environ: Mapping[str, str]) -> str | None:
  """The worker image of a b5 launch, from what the launcher's image bakes.

    The image that also holds the NeMo environment
    (`SDFB_NEMO_SDK_CONTAINER_IMAGE`, docker/nemo/Dockerfile). A deployment
    that builds one image for everything has no second coordinate: the
    generator's own is used, and the launch says that its workers must carry
    the NeMo environment, since a fit fails without it.
    """
  if not is_nemo(engine):
    return None
  image = environ.get(NEMO_IMAGE_ENV)
  if image:
    return image
  fallback = environ.get(IMAGE_ENV)
  log_milestone(
      "nemo_worker_image_unset",
      level=logging.WARNING,
      variable=NEMO_IMAGE_ENV,
      fallback=fallback or "",
      note="workers run the generator's own image: a table's fit fails "
      "unless that image holds the NeMo environment (build "
      "docker/nemo/Dockerfile and bake its coordinate, or pass "
      "--sdk_container_image)",
  )
  return fallback


def adapters_root(configured: str, temp_location: str, *, remote: bool) -> str:
  """Where this launch keeps adapters: `nemo.adapters_uri` when set;
    otherwise under the job's temp location on a remote runner, and under
    `output/` of the working directory when the launch runs on this
    machine (its model server reads a directory).

    Raises:
      SystemExit: a remote runner with no `gs://` place for them. Workers
        do not share a disk: an adapter one of them wrote to its own would
        be found by no other, and every row would fail for want of it.
    """
  if not remote:
    return configured or os.path.abspath(_LOCAL_DIRECTORY)
  root = configured
  if not root and temp_location.startswith("gs://"):
    root = temp_location.rstrip("/") + "/" + _TEMP_DIRECTORY
  if not root.startswith("gs://"):
    found = root or "none: no --temp_location, no --staging_location"
    raise SystemExit(
        f"engine={ENGINE_NAME} keeps its adapters where every worker can "
        "read them: set nemo.adapters_uri to a gs:// prefix, or launch "
        f"with a gs:// --temp_location (got {found})")
  return root


def without_layers(table: str, rag_chunks_sink: Any,
                   freetext_pools_store: Any) -> tuple[None, None]:
  """The RAG population sink and the pool store of a b5 launch: none.

    This engine reads neither layer (its free text is the model's, or
    b2_library's own ladder), and both branches would take the GPU beside
    the adapter fit. Says so when the launch asked for one.
    """
  if rag_chunks_sink is not None or freetext_pools_store is not None:
    log_milestone(
        "nemo_layers_not_built",
        table=table,
        rag=rag_chunks_sink is not None,
        pools=freetext_pools_store is not None,
        note=f"{ENGINE_NAME} reads neither; build_rag_layer and "
        "build_pool_layer are ignored for this launch",
    )
  return None, None


def plan_table(
    config: PipelineConfig,
    reference_rows: list[dict],
    in_job_key_columns: Iterable[Sequence[str]],
    *,
    root: str,
    client_type: str,
) -> tuple[PipelineConfig, AdapterFit | None]:
  """One table's config with its adapter store and key, and its fit.

    ``in_job_key_columns`` are the column tuples of the table's in-job
    parent edges. Their keys reach the engine as a side input, after the
    launch, and claim those columns then; the plan leaves them to the key
    machinery now, so the model is not fitted to write them.

    The fit is None when the model writes no column of the table (a
    reference sample under NeMo's minimum, or a table of keys):
    b2_library generates all of it and nothing is fitted.
    """
  store = AdapterStore(root)
  config = replace(config, adapter_store=store)
  ctx = generation_context(config, reference_rows)
  claimed = [{"cols": list(cols)} for cols in in_job_key_columns]
  plan = plan_fit(
      ctx.model_copy(update={"fk_edges": [*ctx.fk_edges, *claimed]}))
  key = plan.spec.key()
  config = replace(config, adapter_key=key)
  log_milestone(
      "nemo_fit_planned",
      table=plan.spec.table,
      key=key,
      adapter=plan.spec.adapter_name() if plan.columns else "",
      model_columns=len(plan.columns),
      left=len(plan.left),
      location=store.location(plan.spec.store_path()),
  )
  if not plan.columns:
    return config, None
  if config.batch_size < SMALL_BATCH:
    # One batch is one sampling loop, and a loop keeps only the completions
    # its own rows need in flight.
    log_milestone(
        "nemo_batch_size_small",
        level=logging.WARNING,
        table=plan.spec.table,
        batch_size=config.batch_size,
        note="each batch asks the model for its own rows only: with few "
        "rows a batch the server decodes few completions at a time. Raise "
        "generation.batch_size (256 or more) for this engine",
    )
  trainer: Any = (
      FakeAdapterTrainer()
      if client_type == CLIENT_FAKE else SubprocessTrainer())
  return config, AdapterFit(plan=plan, store=store, trainer=trainer)


def serve_adapters(model_client: Any, specs: Sequence[TableSpec],
                   config: GeneratorConfig) -> None:
  """Name every table's adapter for the job's model server.

    The server takes its adapters on its command line, and one server per
    worker serves every table, so the client must carry all of them before
    the job starts. A client that serves none is left as it was. The fake
    client has no server: it is handed each table's reference rows, as the
    model is taught them, to echo under the adapter's name.
    """
  fitted = [spec for spec in specs if spec.adapter_fit is not None]
  if not fitted:
    return
  if config.nemo.record_guide == RECORD_GUIDE_SCHEMA:
    serve_compact_records(model_client)
  fits = [spec.adapter_fit for spec in fitted]
  names = [fit.plan.spec.adapter_name() for fit in fits]
  model_client.adapters = ServedAdapters(
      fits[0].store,
      [
          ServedAdapter(name, fit.plan.spec.store_path())
          for name, fit in zip(names, fits, strict=True)
      ],
      max_rank=config.nemo.lora_rank,
  )
  if isinstance(model_client, FakeModelClient):
    for name, spec in zip(names, fitted, strict=True):
      model_client.adapter_pools[name] = [
          encode_row(row, spec.adapter_fit.plan.columns)
          for row in spec.reference_rows
      ]
  log_milestone(
      "nemo_adapters_declared",
      count=len(fits),
      names=",".join(names),
      root=fits[0].store.root,
  )


def serve_compact_records(model_client: Any) -> None:
  """Start the job's model server so that a guided record is written as
    the adapter was taught: compact, with numbers of any length (ADR 0054
    D15, `GUIDE_SERVER_CONFIG`).

    The server reads this when it starts, never from a request, so it goes
    on the command line with the flags of `serving.vllm_server_args`, and
    shares their fate: a server that will not start with them is started
    once more without (`vllm_server_args_dropped`), and the records then
    say so themselves (`whitespace_run` on `nemo_sampled`). A launch that
    sets the flag itself keeps its own value. A client with no server (the
    fake one) is left alone.
    """
  flags = getattr(model_client, "server_flags", None)
  if flags is None:
    return
  own = GUIDE_SERVER_FLAG in flags
  if not own:
    flags[GUIDE_SERVER_FLAG] = GUIDE_SERVER_CONFIG
  log_milestone(
      "nemo_guide_server",
      flag=GUIDE_SERVER_FLAG,
      value=flags[GUIDE_SERVER_FLAG],
      source="serving.vllm_server_args" if own else ENGINE_NAME,
  )


__all__ = [
    "CLIENTS",
    "adapters_root",
    "check_launch",
    "is_nemo",
    "plan_table",
    "serve_adapters",
    "serve_compact_records",
    "without_layers",
    "worker_image",
]
