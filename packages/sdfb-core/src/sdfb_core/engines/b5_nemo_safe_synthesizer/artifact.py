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
"""The fit of one table, as a spec that names it and a manifest that reports it.

    FitSpec           what a fit is given: the reference sample's digest, the
                      columns the model writes, the base model, the served
                      context, the GPU profile and the `nemo` keys that shape
                      training. Its hash is the adapter's key, so an adapter
                      trained under one spec is never served under another.
    AdapterManifest   what a fit leaves beside the adapter, written by the
                      fit's own process with NeMo Safe Synthesizer's objects:
                      the prompt it would send, the token budget, the sampling
                      values, and how the training went. The engine replays
                      it; it holds no copy of NeMo's prompt templates.

`plan_fit` is the one function the launcher, the fit stage and the engine
call to agree on a table's key before, during and after the job.

Design: docs/DESIGN.md §3 Serving
(ADR 0055).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from sdfb_core.compatibility.registry import registry as compatibility_registry
from sdfb_core.engines.b2_library.fidelity import ColumnProfile, profile_table
from sdfb_core.engines.b5_nemo_safe_synthesizer.frame import (
    MIN_ROWS,
    ModelColumn,
    plan_model_columns,
)
from sdfb_core.engines.base import GenerationContext
from sdfb_core.observability import log_milestone

# The file a fit leaves beside its adapter, and the one a failed fit leaves
# alone.
MANIFEST_NAME = "sdfb_manifest.json"
# Bumped when the fit's runner (`packages/sdfb-nemo`) changes how it trains
# or what it writes: adapters of an earlier runner are then never read.
RUNTIME = "sdfb-nemo/1"

FITTED: Final = "fitted"
FAILED: Final = "failed"
# `FitReport.stopped_by` of a fit its time cap cut.
STOPPED_BY_SECONDS: Final = "seconds"

_KEY_HEX = 16
_NAME_KEY_HEX = 8
_NAME_TABLE_MAX = 40
_UNSAFE = re.compile(r"[^a-z0-9]+")


class FitColumn(BaseModel):
  """A column of the fit's input file."""

  model_config = ConfigDict(frozen=True, extra="forbid")

  name: str
  wire: str
  nullable: bool


class FitSpec(BaseModel):
  """Everything that decides what a table's adapter is."""

  model_config = ConfigDict(frozen=True, extra="forbid")

  # The key hashes these fields, not the code that writes the training
  # rows: a change to the text a reference row is taught as (`encode_rows`)
  # bumps this, so no adapter fitted on the old text is found.
  spec_version: int = 1
  runtime: str = RUNTIME
  table: str
  reference_digest: str
  # `serving.model_uri` as the launch names it (a gs:// prefix, or a
  # directory in a checkout): the model the adapter is trained on and must
  # be served with.
  base_model: str
  columns: tuple[FitColumn, ...]
  # `serving.vllm_max_model_len`: the fit trains examples that fit what the
  # server will hold. 0 = the base model's own context.
  context_tokens: int = Field(ge=0)
  # `serving.gpu`: decides the precision the fit runs at.
  gpu: str
  fit_records: int | None
  fit_seconds_cap: int
  records_per_example: int | None
  lora_rank: int
  seed: int

  def key(self) -> str:
    """The adapter's key: a hash of every field."""
    blob = json.dumps(
        self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:_KEY_HEX]

  def adapter_name(self) -> str:
    """`adapter_name_of` this spec's table and key."""
    return adapter_name_of(self.table, self.key())

  def store_path(self) -> str:
    """`store_path_of` this spec's table and key."""
    return store_path_of(self.table, self.key())


# The model families NeMo Safe Synthesizer 0.2.1 has, in the order it tries
# them. It picks one by finding its name in the base model's path, which
# decides the prompt template and the special tokens, so a launch whose
# `serving.model_uri` names none is stopped before a worker starts. The
# runtime holds the same tuple beside NeMo itself and checks it there
# (`sdfb_nemo.FAMILIES`); a test here holds the two equal. They are written
# once, in the compatibility registry (ADR 0055).
BASE_FAMILIES: tuple[str, ...] = compatibility_registry().nemo_families


def base_family(model_uri: str) -> str | None:
  """The family NeMo Safe Synthesizer resolves ``model_uri`` to, or None."""
  lowered = model_uri.lower()
  return next((name for name in BASE_FAMILIES if name in lowered), None)


def _table_slug(table: str) -> str:
  slug = _UNSAFE.sub("-", table.rsplit(".", 1)[-1].lower()).strip("-")
  return slug[:_NAME_TABLE_MAX] or "table"


def adapter_name_of(table: str, key: str) -> str:
  """The name the model server lists an adapter under: readable in a log,
    unique through the key."""
  return f"b5-{_table_slug(table)}-{key[:_NAME_KEY_HEX]}"


def store_path_of(table: str, key: str) -> str:
  """Where an adapter lives under the adapter store's root: a directory per
    table, one per key inside it."""
  return f"{_table_slug(table)}/{key}"


class FitReport(BaseModel):
  """How a fit went."""

  model_config = ConfigDict(extra="ignore")

  status: Literal["fitted", "failed"]
  # Why a failed fit failed, for the operator: never a source value.
  reason: str = ""
  seconds: float = 0.0
  optimizer_steps: int = 0
  # The steps the fit set out to make: more than `optimizer_steps` when the
  # cap cut it. 0 in a manifest written before the fit reported it.
  planned_steps: int = 0
  examples: int = 0
  records: int = 0
  rows: int = 0
  loss_first: float | None = None
  loss_last: float | None = None
  # "records": the fit saw what it was asked to. "seconds": the cap cut it.
  stopped_by: str = ""
  device: str = ""
  precision: str = ""
  tokens_per_record_mean: float = 0.0
  tokens_per_record_max: int = 0
  peak_memory_gb: float | None = None


class AdapterManifest(BaseModel):
  """What generation needs from a fit, and the fit's report."""

  model_config = ConfigDict(extra="ignore")

  manifest_version: int = 1
  key: str
  fit: FitReport
  # Empty for a failed fit: everything below describes a fitted adapter.
  columns: tuple[str, ...] = ()
  prompt: str = ""
  max_tokens: int = 0
  temperature: float = 0.9
  top_p: float = 1.0
  repetition_penalty: float = 1.0
  records_per_example: int = 1
  context_tokens: int = 0
  base_family: str = ""
  versions: dict[str, str] = Field(default_factory=dict)

  @property
  def fitted(self) -> bool:
    return self.fit.status == FITTED


def log_fit_cut(table: str, manifest: AdapterManifest) -> bool:
  """`nemo_fit_cut` when the time cap ended this adapter's fit: how far it
    got, and what would let it finish. True when it was said.

    Of five adapters of one launch, the one whose fit ended by itself wrote
    93 % valid records and the four that were cut 5 to 21 % (2026-12-15).
    The fit stage says it, once a table and job, for a fit it ran and for
    one it found in the store. The engine used to, in every worker process
    that read the manifest: 34 lines for five adapters (2026-12-17).
    """
  fit = manifest.fit
  if not manifest.fitted or fit.stopped_by != STOPPED_BY_SECONDS:
    return False
  planned, done = fit.planned_steps, fit.optimizer_steps
  fields: dict[str, object] = {}
  if planned > done > 0:
    fields = {
        "planned_steps":
            planned,
        "steps_share":
            round(done / planned, 3),
        # What `nemo.fit_records` would have ended inside the cap, with a
        # tenth to spare.
        "fit_records_in_cap":
            max(100,
                int(fit.records * done / planned * 0.9) // 100 * 100),
    }
  log_milestone(
      "nemo_fit_cut",
      level=logging.WARNING,
      table=table,
      key=manifest.key,
      adapter=adapter_name_of(table, manifest.key),
      fit_steps=done,
      fit_seconds=round(fit.seconds, 1),
      fit_records=fit.records,
      **fields,
      note="nemo.fit_seconds_cap ended this adapter's fit before it had "
      "seen its records, with the learning rate still high. Give the fit "
      "the time (nemo.fit_seconds_cap) or fewer records (nemo.fit_records) "
      "so it ends by itself; either one is a new adapter, fitted on the "
      "next launch",
  )
  return True


class ManifestSource(Protocol):
  """Where the engine reads a manifest from: the adapter store, as far as
    sdfb-core knows it (`GenerationContext.adapter_store`)."""

  def read_manifest(self, path: str) -> str | None:
    """The manifest JSON at ``path`` (`FitSpec.store_path`), or None when
        there is none."""


def failed_manifest(key: str, reason: str) -> AdapterManifest:
  """The manifest of a fit that did not produce an adapter."""
  return AdapterManifest(key=key, fit=FitReport(status=FAILED, reason=reason))


@dataclass(frozen=True)
class FitPlan:
  """One table's fit as the launch plans it."""

  spec: FitSpec
  columns: tuple[ModelColumn, ...]
  # column -> why b2_library generates it (`frame.LEFT_*`).
  left: Mapping[str, str]


def plan_fit(
    ctx: GenerationContext,
    profiles: Mapping[str, ColumnProfile] | None = None,
    *,
    min_rows: int = MIN_ROWS,
) -> FitPlan:
  """The fit of ``ctx``'s table: which columns, under which key.

    A pure function of the context, so the launcher (before the job), the
    fit stage (before any parent lands) and a worker (while generating)
    compute the same key. ``profiles`` are b2_library's when the caller has
    them; they are profiled here otherwise. ``min_rows`` is NeMo's own
    minimum everywhere but in a test.
    """
  config = ctx.generator_config
  if profiles is None:
    profiles = profile_table(
        ctx.table_schema,
        ctx.reference_rows,
        max_age_years=config.generation.temporal_max_age_years_b2)
  columns, left = plan_model_columns(ctx, profiles, min_rows=min_rows)
  table = ctx.table_schema.fqn
  seed = int.from_bytes(
      hashlib.sha256(f"{ctx.reference_digest}|{table}".encode()).digest()[:4],
      "big")
  served = config.serving.vllm_max_model_len
  spec = FitSpec(
      table=table,
      reference_digest=ctx.reference_digest,
      # The model the launch's client serves; the config's own when a
      # context is built without one (a plan asked for before a launch).
      base_model=ctx.model_uri or config.serving.model_uri or "",
      columns=tuple(
          FitColumn(name=c.name, wire=c.wire, nullable=c.nullable)
          for c in columns),
      context_tokens=int(served) if served else 0,
      gpu=config.serving.gpu,
      fit_records=config.nemo.fit_records,
      fit_seconds_cap=config.nemo.fit_seconds_cap,
      records_per_example=config.nemo.records_per_example,
      lora_rank=config.nemo.lora_rank,
      seed=seed,
  )
  return FitPlan(spec=spec, columns=tuple(columns), left=dict(left))


__all__ = [
    "BASE_FAMILIES",
    "FAILED",
    "FITTED",
    "MANIFEST_NAME",
    "RUNTIME",
    "STOPPED_BY_SECONDS",
    "AdapterManifest",
    "FitColumn",
    "FitPlan",
    "FitReport",
    "FitSpec",
    "ManifestSource",
    "adapter_name_of",
    "base_family",
    "failed_manifest",
    "log_fit_cut",
    "plan_fit",
    "store_path_of",
]
