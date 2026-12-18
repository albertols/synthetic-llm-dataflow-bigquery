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
"""Main Beam DAG composer for synthetic-dataflow-bigquery.

Build the synthesis pipeline by wiring sources / sinks into an existing
`beam.Pipeline`. The caller decides DirectRunner-vs-Dataflow and local
files-vs-BigQuery I/O — `build_pipeline()` is runner-agnostic.

Layouts:
  M1 §8 (laptop):   DirectRunner + in-memory `reference_rows` +
                    `WriteToJsonLines` sinks                  (this file)
  M1 §11 (M4):      DataflowRunner + `ReadFromBigQuery` +
                    `WriteToBigQuery` sinks                   (cli.py TBD)

REFs:
  - .claude/skills/beam-dofn.md
  - .claude/skills/validation-mode-a.md
  - .claude/skills/reference-data.md
  - https://beam.apache.org/documentation/programming-guide/#additional-outputs

Design: docs/DESIGN.md §2 Engines; §4 Relational generation; §5 Fidelity;
§6 Throughput; §7 Validation and the dead-letter queue; §8 Configuration;
§11 Evaluation (sdfb-evaluation)
(ADR 0019, 0022, 0023, 0024, 0028, 0030, 0031, 0032, 0034, 0036, 0037, 0038,
0039, 0043, 0044, 0045, 0046, 0051, 0054, 0056).
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

# f-string fields keep single quotes: yapf 0.43 cannot parse PEP 701
# quote reuse, and pylint reads those quotes as inconsistent.
# pylint: disable=inconsistent-quotes

from __future__ import annotations

import functools
import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import apache_beam as beam
from apache_beam.metrics import Metrics
from apache_beam.transforms import combiners
from apache_beam.transforms.window import GlobalWindows
from sdfb_core.config.model import DEFAULT_CONFIG, GeneratorConfig
from sdfb_core.contracts import TableSchema
from sdfb_core.contracts.model_adjustment import ModelAdjustment
from sdfb_core.engines import GenerationContext, ModelClient
from sdfb_core.engines.fanout import (
    FanoutPlan,
    conditional_edge_id,
    key_rows,
    spans_of,
)
from sdfb_core.observability import log_milestone
from sdfb_core.validation.landing_type import landing_type_columns
from sdfb_core.rag.chunking import (
    MAX_ROW_DOC_ROWS,
    chunk_free_text_value,
    compute_row_digest,
    distinct_free_text_values,
)
from sdfb_core.record import LaunchRecord
from sdfb_core.telemetry import (
    ADAPTER_FITS_TABLE,
    SERVING_TELEMETRY_TABLE,
    TelemetryIdentity,
)
from sdfb_core.version import generator_version
from sdfb_core.validation import (
    GATE_FAILED_STATUSES,
    STATUS_FAILED_BLOCKER,
    STATUS_FAILED_NO_ROWS,
    STATUS_PASSED,
    TableLandedNoRows,
    BlockerThresholdExceeded,
    Thresholds,
    build_run_summary,
    normalize_dlq_record,
)

from sdfb_beam.dofns import (
    EnforceUniqueness,
    GenerateRecordsDoFn,
    PanderaValidateBatchDoFn,
    ValidateRecordDoFn,
)
from sdfb_beam.dofns.adapters import FitAdapterDoFn
from sdfb_beam.dofns.empty_landing import TruncateEmptyLandingDoFn
from sdfb_beam.dofns.fk_integrity import EnforceFkIntegrityDoFn
from sdfb_beam.dofns.pools import BuildFreeTextPoolsDoFn
from sdfb_beam.dofns.telemetry import (
    SERVING_TAG,
    Telemetry,
    adapter_fit_rows,
    write_telemetry,
)
from sdfb_beam.io.digest import compute_reference_digest
from sdfb_beam.io.gce_metadata import read_job_id
from sdfb_beam.rag.population import ChunkReferenceRowsDoFn, EmbedChunksDoFn


@dataclass
class PipelineConfig:
  """All non-I/O knobs for one pipeline run.

    Source / sink wiring is passed separately to `build_pipeline()` so
    that the same config can drive DirectRunner-local and Dataflow-prod
    invocations.
    """

  table_schema: TableSchema
  engine_name: str
  model_client: ModelClient
  num_rows: int
  batch_size: int = DEFAULT_CONFIG.generation.batch_size
  similarity: float = DEFAULT_CONFIG.generation.similarity
  seed: int | None = None
  # Per-row-unique columns (PK/UUID) synthesized fresh each row; never
  # sampled from reference data. See engines/identity.py.
  identity_columns: tuple[str, ...] = ()
  # Declared primary-key columns; duplicate PK tuples divert to the DLQ as
  # rule_id=pk.duplicate (BLOCKER). Empty = PK not declared (rule idle).
  # ADR 0038: EFFECTIVE, not declared — an adjusted table's is empty,
  # so nothing keys, dedupes or caps on a key the source disproved.
  pk_columns: tuple[str, ...] = ()
  # ADR 0038 — the DECLARED PK of an adjusted table, kept for
  # MEASUREMENT only. `EnforceUniqueness` still counts `pk.duplicate`
  # against it (in `streaming` mode, so no row is removed), which is
  # how the run proves the landing table reproduces the source's
  # key-repeat share. Nothing else reads it.
  pk_measure_columns: tuple[str, ...] = ()
  # ADR 0038 — rule_ids excluded from the BLOCKER gate's numerator for
  # this table, and why. `pk.duplicate` on an adjusted table: the
  # duplicates are the point, so counting them would fail every
  # faithful run. Named in the summary row, never hidden.
  gate_excluded_rules: tuple[str, ...] = ()
  # ADR 0038 — the SOURCE key-repeat share this table must reproduce:
  # `1 - key_tuples / rows` over the DECLARED PK, measured on the
  # source child at launch (fix J), which is the same column set
  # `pk_measure_columns` above counts `pk.duplicate` over. The run
  # summary compares it with the landed share.
  source_repeat_share: float | None = None
  # Real-LLM runs re-raise on free-text LLM failure instead of silently
  # copying exemplars. Set from client_type at the CLI boundary.
  strict_freetext: bool = False
  run_id: str = "local-run"
  # Worker-local model paths surfaced to engines via GenerationContext.
  # model_uri = the LLM (also given to the ModelClient); embedder_uri =
  # B.1's embedder. Empty ⇒ the engine uses its dependency-free default.
  model_uri: str = ""
  embedder_uri: str = ""
  # §12 — Mode-A run-level gate + provenance for synthetic_data_quality.
  reference_table: str = ""
  landing_table: str = ""
  # The LANDING table's schema (`resolve_schemas`), None when it is
  # absent or unreachable. A STRING source column it types otherwise is
  # checked against the landing type before the load
  # (`schema.landing_type`, `ValidateRecordDoFn`).
  landing_schema: TableSchema | None = None
  thresholds: Thresholds | None = None
  fail_on_blocker: bool = True
  # A whole-model batch records the BLOCKER verdict in validation_runs
  # instead of failing the job (ADR 0045, revised 2026-10-31).
  blocker_verdict_only: bool = False
  # False when the live validation_runs table lacks status_reason, so
  # FILE_LOADS gets no unknown field.
  write_status_reason: bool = True
  # The landing write replaces the table's rows (WRITE_TRUNCATE). It does
  # so through a load job, and a table that lands no row has none: the
  # pipeline then empties the table itself (ADR 0039, `empty_landing`).
  truncate_empty_landing: bool = False
  # RAG layer (WS2 §4b). rag_chunks_table threads the READ path into the
  # worker ctx (self-gating on data); embedder identity pins the vector
  # space and must come from the ORIGINAL embedder URI (driver-side).
  rag_chunks_table: str = ""
  embedder_id: str = ""
  embedder_version: str = ""
  # `--rag_row_docs_limit` as the launcher resolved it (clamped to the
  # reference sample): the row-doc prefix the population branch writes
  # and the B.1 engine embeds or reads back — one value for both.
  rag_row_docs_limit: int = MAX_ROW_DOC_ROWS
  # Top-up population (`plan_rag_population`): the row_digests the store
  # already holds for this digest + embedder. None = a cold digest:
  # populate the whole prefix plus the value chunks. A set = the store
  # was written with a smaller limit: chunk only the prefix rows it lacks
  # and no value chunks (those depend on the sample, not the limit, and
  # are already there).
  rag_present_row_digests: frozenset[str] | None = None
  # Opt-in decode-time format constraint for identifier-ish free-text
  # pools (2026-07-25 hallucination fix, layer 2). See
  # GenerationContext.pool_pattern_guidance.
  pool_pattern_guidance: bool = False
  # Persisted free-text pools (WS5 §2). Threads the READ path into the
  # worker ctx exactly as rag_chunks_table does; the build branch is
  # gated separately by the driver passing `freetext_pools_store`.
  freetext_pools_table: str = ""
  # WS5 §3 seeding experiment: centroid | kcenter | kcenter_rotate.
  pool_seed_strategy: str = DEFAULT_CONFIG.free_text.pool_seed_strategy
  # Shape-preserving expander (2026-08-05 spec C3): off | identifiers
  # (default) | all. See GenerationContext.freetext_expansion.
  freetext_expansion: str = DEFAULT_CONFIG.free_text.freetext_expansion
  # Attach per-column llm_prompt_constraint (from column-description
  # JSON) to pool prompts (spec C5). See GenerationContext.prompt_constraints.
  prompt_constraints: bool = True
  # off | redacted | full — log each built pool prompt as a
  # freetext_pool_prompt milestone (ADR 0024 §3c). See
  # GenerationContext.prompt_debug.
  prompt_debug: str = DEFAULT_CONFIG.free_text.prompt_debug
  # Tier-2 exact per-column distinct counts (--source_stats=exact,
  # ADR 0022) — feeds free-text pool sizing. Empty = Tier 1 only.
  source_distinct: dict = field(default_factory=dict)
  # Reference-table FQN for the worker-side ADR 0023 source-value store
  # attach (B.2 builds pools lazily in Generate workers). Empty = off.
  source_values_table: str = ""
  # Enforced FK edges → the parent's landed key TUPLES (ADR 0031),
  # loaded driver-side by io/fk_pools for a parent that landed in an
  # earlier job. Same-job parents deliver theirs as a side input.
  fk_key_pools: list = field(default_factory=list)
  # Per-column projection of the same keys — plan/metadata only.
  fk_pools: dict = field(default_factory=dict)
  # Declared FK edges as display metadata for the worker's
  # `relational_e2e` pretty log (ADR 0028 follow-up): each
  # {"cols": [...], "ref": "ds.parent", "parent_landing": fqn}.
  fk_edges: tuple = ()
  # Multi-table launches (ADR 0030): landing table NAME qualifying
  # column references in logs; empty = single-table bare names.
  log_table_prefix: str = ""
  # The relationship card the LAUNCHER rendered from
  # `config/relationships/` (ADR 0032), carried to the workers so both
  # logs show the same model. Empty = this table is in no model.
  relationship_card: str = ""
  # WS6 W3: "exact" (default, today) diverts every duplicate to the DLQ
  # behind up to three shuffle barriers; "streaming" lands rows as they
  # are generated and measures the duplicate rate instead.
  uniqueness_mode: str = DEFAULT_CONFIG.guardrails.uniqueness_mode
  # RAG population embed (ADR 0034 D8, rev. 2026-09-08). The device is
  # the worker GPU on every topology ("auto"); moving it to CPU under
  # multi starved the model pull and the vLLM engine init instead
  # (09-08 cold: 177 s pull, 598 s ignition, 15-min stage). What bounds
  # the contention is the FAN-OUT: at most `rag_embed_shards` embedders
  # run at once (each a CUDA context + 130 MB of weights) instead of
  # one per SDK process, and the pool branch waits for them to finish
  # before its first LLM call spawns vLLM.
  rag_embed_device: str = "auto"
  rag_embed_shards: int = 2
  # ADR 0036 driven-child recipe: a DRIVEN child's `FanoutPlan.to_payload()`
  # dict (driving edge columns, the source fan-out histogram, the
  # PK-completing cell table). Threaded to `GenerationContext.fanout`;
  # None = this table generates from `--num_rows` batch requests as
  # before.
  fanout: dict | None = None
  # ADR 0046 — the candidate keys the launcher adopted for this table
  # (``{"cols", "pk"}`` dicts), threaded to `GenerationContext`. Non-empty
  # also makes `_default_requests` stamp each batch's `row_offset`, the
  # dense row ordinal the engines derive the tuple from.
  candidate_keys: tuple = ()
  # ADR 0043: the launch's resolved generator config, copied into the
  # worker `GenerationContext`.
  generator_config: GeneratorConfig = field(
      default_factory=lambda: DEFAULT_CONFIG)
  # A1 ruling R14 — the pool store key the launcher computed once.
  pool_store_key: str = ""
  # ADR 0054 — `b5_nemo_safe_synthesizer`: where fitted adapters are kept
  # (`sdfb_beam.nemo.store.AdapterStore`, a location and no client) and
  # the key of this table's adapter as the launcher computed it. Threaded
  # to `GenerationContext`; None and empty for every other engine.
  adapter_store: Any = None
  adapter_key: str = ""
  # ADR 0044 — this job's generation record as the launcher built it.
  # None writes exactly master's 21-column summary row (the launcher passes
  # None when validation_runs lacks the record columns).
  record: LaunchRecord | None = None


def _default_requests(p: beam.Pipeline, config: PipelineConfig,
                      label_prefix: str):
  """Driver-side batch request specs from ``--num_rows``/``batch_size``
    — the request stream for a table with no fanout-mode parent edge
    (ADR 0036's ``requests`` override replaces this for a driven child)."""
  request_specs: list[dict] = []
  remaining = config.num_rows
  batch_id = 0
  while remaining > 0:
    n = min(config.batch_size, remaining)
    spec = {"batch_id": batch_id, "n": n}
    if config.candidate_keys:
      # ADR 0046: the batch's first row ordinal — dense and disjoint
      # across batches, so the engines can derive a candidate key's
      # tuple from it without a barrier. Only stamped when one was
      # adopted, so every other table's requests stay byte-identical.
      spec["row_offset"] = config.num_rows - remaining
    request_specs.append(spec)
    remaining -= n
    batch_id += 1
  return p | f"{label_prefix}CreateRequests" >> beam.Create(request_specs)


def generation_context(config: PipelineConfig,
                       reference_rows: list[dict]) -> GenerationContext:
  """What an engine is set up with for one table: the launch's config and
    the reference sample. Built here for the job, and by the launcher when
    it asks an engine for its column plan before the job (ADR 0051)."""
  return GenerationContext(
      table_schema=config.table_schema,
      reference_rows=reference_rows,
      reference_digest=compute_reference_digest(reference_rows),
      pipeline_run_id=config.run_id,
      model_uri=config.model_uri,
      embedder_uri=config.embedder_uri,
      identity_columns=list(config.identity_columns),
      pk_columns=list(config.pk_columns),
      strict_freetext=config.strict_freetext,
      num_rows=config.num_rows,
      embedder_id=config.embedder_id,
      embedder_version=config.embedder_version,
      rag_chunks_table=config.rag_chunks_table,
      rag_row_docs_limit=config.rag_row_docs_limit,
      pool_pattern_guidance=config.pool_pattern_guidance,
      freetext_pools_table=config.freetext_pools_table,
      pool_seed_strategy=config.pool_seed_strategy,
      freetext_expansion=config.freetext_expansion,
      prompt_constraints=config.prompt_constraints,
      prompt_debug=config.prompt_debug,
      fk_pools=config.fk_pools,
      fk_key_pools=[dict(e) for e in config.fk_key_pools],
      fk_edges=[dict(e) for e in config.fk_edges],
      landing_table=config.landing_table,
      log_table_prefix=config.log_table_prefix,
      relationship_card=config.relationship_card,
      source_distinct=config.source_distinct,
      source_values_table=config.source_values_table,
      fanout=config.fanout,
      candidate_keys=[dict(e) for e in config.candidate_keys],
      generator_config=config.generator_config,
      pool_store_key=config.pool_store_key,
      adapter_store=config.adapter_store,
      adapter_key=config.adapter_key,
      landing_types=landing_type_columns(config.table_schema,
                                         config.landing_schema),
  )


@dataclass(frozen=True)
class AdapterFit:
  """One table's adapter fit as the launcher planned it (ADR 0054): what to
    fit (``plan``, a `FitPlan` whose key the launch has already given the
    model server and the engines), where adapters are kept (``store``) and
    what fits one (``trainer``: NeMo Safe Synthesizer in a process of its
    own, or the fake)."""

  plan: Any
  store: Any
  trainer: Any


def adapter_branch(p: beam.Pipeline,
                   config: PipelineConfig,
                   reference_rows: list[dict],
                   fit: AdapterFit,
                   label_prefix: str = ""):
  """One table's fit branch (ADR 0054): one trigger element, one fit, one
    row that says how it went.

    The free-text pool branch's shape, for the same reason: fitted in an
    engine's `setup()`, the adapter would be trained once per SDK process.
    A root of its own, so no shuffle is added and nothing upstream has to
    finish first; what waits on it is the generation, through a side input
    (`build_pipeline`'s ``adapter_gate``)."""
  return (p
          | f"{label_prefix}AdapterTrigger" >> beam.Create([None])
          | f"{label_prefix}FitAdapter" >> beam.ParDo(
              FitAdapterDoFn(
                  fit.plan,
                  reference_rows,
                  fit.store,
                  fit.trainer,
                  model_client=config.model_client,
                  log_table_prefix=config.log_table_prefix,
                  origin=telemetry_identity(config),
              )))


def telemetry_identity(config: PipelineConfig) -> TelemetryIdentity:
  """One table's run as its telemetry rows name it (ADR 0056): the columns
    `validation_runs` has for it, from the same config and launch record."""
  record = config.record
  columns = record.columns if record is not None else {}
  return TelemetryIdentity(
      run_id=config.run_id,
      engine=config.engine_name,
      landing_table=config.landing_table,
      model_uri=config.model_uri,
      launch_run_id=columns.get("launch_run_id"),
      job_name=columns.get("job_name"),
      config_digest=columns.get("config_digest"),
      read_job_id=bool(record is not None and record.read_job_id))


def _adapter_fit_telemetry(fit_rows, config: PipelineConfig, fit: AdapterFit,
                           telemetry: Telemetry | None, label_prefix: str):
  """One table's `adapter_fits` row off its fit branch, or None when the
    job writes none (ADR 0056): a project without the table gets the graph
    it had."""
  if telemetry is None or not telemetry.adapter_fits:
    return None
  return adapter_fit_rows(fit_rows, fit.plan.spec, fit.store,
                          telemetry_identity(config), label_prefix)


def _own_adapter_gate(p: beam.Pipeline, config: PipelineConfig,
                      reference_rows: list[dict],
                      adapter_fit: AdapterFit | None, adapter_gate,
                      telemetry: Telemetry | None, label_prefix: str):
  """(the fit rows this table's generation waits on, its `adapter_fits` row).

    A job's ``adapter_gate`` is kept as given: `build_relational_pipeline`
    built the branches and writes their rows. Otherwise this table's own
    branch is built here from ``adapter_fit``, and with ``telemetry`` its
    row is built off it and loaded (ADR 0056). (None, None) for a launch
    that fits nothing."""
  if adapter_gate is not None or adapter_fit is None:
    return adapter_gate, None
  gate = adapter_branch(p, config, reference_rows, adapter_fit, label_prefix)
  rows = _adapter_fit_telemetry(gate, config, adapter_fit, telemetry,
                                label_prefix)
  if rows is not None and telemetry is not None:
    write_telemetry(rows, telemetry.adapter_fits, ADAPTER_FITS_TABLE,
                    f"{label_prefix}AdapterFits")
  return gate, rows


def _await_adapters(requests, adapter_gate, label_prefix: str):
  """``requests``, held back until the adapter fits have finished (ADR
    0054); unchanged when the launch has none.

    ``adapter_gate`` is the fit rows the generation waits on: a job's, when
    `build_relational_pipeline` built the branches, or this table's own
    branch. Like the pool gate, the AsList side input is a runner-level
    barrier: no Generate bundle is scheduled, and so no model server
    started, until the fits it names have finished and published."""
  if adapter_gate is None:
    return requests
  return requests | f"{label_prefix}AwaitAdapters" >> beam.Map(
      lambda spec, _adapters: spec, _adapters=beam.pvalue.AsList(adapter_gate))


def build_pipeline(
    p: beam.Pipeline,
    *,
    reference_rows: list[dict],
    config: PipelineConfig,
    landing_sink: beam.PTransform,
    dlq_sink: beam.PTransform,
    validation_runs_sink: beam.PTransform | None = None,
    rag_chunks_sink: beam.PTransform | None = None,
    freetext_pools_store: Any = None,
    source_value_store: Any = None,
    label_prefix: str = "",
    fk_side: Any = None,
    requests: Any = None,
    defer_shared_writes: bool = False,
    adapter_fit: AdapterFit | None = None,
    adapter_gate: Any = None,
    planned: Any = None,
    parent_run: Any = None,
    telemetry: Telemetry | None = None,
) -> dict[str, Any]:
  """Wire the synthesis DAG onto an existing Beam Pipeline.

    Returns a metadata dict with the reference digest, run id, and
    handles to the resulting PCollections (`valid`, `dlq`) for callers
    that want to attach further transforms (metrics, additional sinks).

    ``label_prefix`` namespaces every transform label so N tables can
    share ONE pipeline (ADR 0030 single-job relational mode); ``fk_side``
    is that mode's parent-keys side input (`AsSingleton` of a list of
    ``{"cols", "keys"}`` edge payloads, ADR 0031) — it defers the child's
    engine build to the first bundle (`GenerateRecordsDoFn.expect_fk_side`).
    ``requests`` is ADR 0036's DRIVEN-child alternative: a PCollection of
    request dicts (`_fanout_requests`) that REPLACES the driver-built
    ``Create(request_specs)`` below — a driven child has no `--num_rows`
    batch plan, only its parent's landed key batches. ``planned`` is that
    child's plan, the singleton its keys' draws add up to
    (`_driven_requests`), and ``parent_run`` its driving parent's
    `validation_runs` row: with them the child's own row is held to the
    rows it was really to land, and fails with its parent when the parent
    landed none (ADR 0039).

    ``defer_shared_writes`` leaves the three writes N tables share (the RAG
    chunks, the DLQ, the validation_runs row) and the BLOCKER gate to the
    caller: the result carries ``rag_chunks``, ``dlq`` and
    ``validation_run`` for `build_relational_pipeline` to write ONCE per
    destination (`_SharedWrites`; one load job per table per job, not one
    per generated table).

    ``adapter_fit`` (ADR 0054, `b5_nemo_safe_synthesizer`) adds this table's
    fit branch and makes its generation wait on it. ``adapter_gate`` is the
    relational form: the PCollection of EVERY table's fit rows, built by
    `build_relational_pipeline`, which this table's generation waits on in
    place of a branch of its own. A fit takes the whole GPU and so does the
    model server the first generation starts, so no table generates before
    every table is fitted.

    ``telemetry`` names the telemetry tables the job writes (ADR 0056). With
    a fit branch of its own, the table's `adapter_fits` row is built off it
    (``adapter_fits`` in the result) and loaded here, best effort; under
    `build_relational_pipeline` the rows of every table are loaded there.
    With a `serving_telemetry` table, the Generate stage counts its model
    requests and every bundle ends with one row on a tagged output
    (``serving_telemetry`` in the result), loaded here unless
    ``defer_shared_writes`` leaves it to the job. Give it only for a table
    whose generation asks the model.
    """
  for label, cols in (
      ("identity_columns", config.identity_columns),
      ("pk_columns", config.pk_columns),
      ("pk_measure_columns", config.pk_measure_columns),
  ):
    if cols:
      valid_columns = {c.name for c in config.table_schema.columns}
      unknown = [c for c in cols if c not in valid_columns]
      if unknown:
        raise ValueError(f"{label} not found on {config.table_schema.fqn}: "
                         f"{unknown}. Valid columns: {sorted(valid_columns)}")

  ctx = generation_context(config, reference_rows)
  digest = ctx.reference_digest

  if requests is None:
    requests = _default_requests(p, config, label_prefix)

  # WS2 §4b.1 — optional rag_chunks population branch. The driver decides
  # (existence check) whether to pass a sink; None ⇒ branch absent, DAG
  # unchanged (the validation_runs_sink precedent). Feeds on
  # `reference_rows` — the driver-loaded ≤10k sample whose digest is this
  # run's provenance key — NOT a full-table read; scope rationale in
  # sdfb_beam/rag/population.py. Built BEFORE the pool branch so the
  # pool trigger can wait on the embedded chunks (ADR 0034 D8).
  chunks = None
  if rag_chunks_sink is not None:
    chunks = _population_branch(
        p, config, reference_rows, digest, label_prefix=label_prefix)
    if not defer_shared_writes:
      _ = chunks | f"{label_prefix}WriteRagChunks" >> rag_chunks_sink

  # WS5 §2 / 2026-07-29 four-run postmortem — optional free-text pool
  # build branch. The driver decides (digest existence check) whether to
  # pass a store; None ⇒ branch absent, DAG unchanged. The branch builds
  # the pool ladder ONCE, writes `freetext_pools` itself (blocking load
  # job inside the DoFn), and its OUTPUT gates Generate below: on the
  # R1/R3 cold runs an ungated Generate raced the branch and every pool
  # was built twice concurrently on the same GPU (R3: 2x 13 ladders,
  # 2,005 s + 2,026 s of duplicated LLM time). The AsList side input is a
  # runner-level barrier — Generate bundles are not scheduled until the
  # branch (build + store write) completes, so every Generate setup's
  # store fetch hits.
  if freetext_pools_store is not None:
    trigger = p | f"{label_prefix}PoolTrigger" >> beam.Create([None])
    if chunks is not None:
      # ADR 0034 D8: the branch's first LLM call spawns vLLM; wait
      # for the population embedders to finish (and demote) so the
      # spawn meets a free card and idle cores (09-07 R7m: 8 x 20 s
      # unfittable waits; 09-08 cold: a 598 s ignition beside 56
      # CPU embedders).
      trigger = trigger | f"{label_prefix}AwaitRagPopulation" >> beam.Map(
          lambda x, _chunks: x, _chunks=beam.pvalue.AsList(chunks))
    pool_rows = (
        trigger
        | f"{label_prefix}BuildFreeTextPools" >> beam.ParDo(
            BuildFreeTextPoolsDoFn(
                config.engine_name,
                config.model_client,
                ctx,
                store=freetext_pools_store,
                source_value_store=source_value_store,
            )))
    requests = requests | f"{label_prefix}AwaitFreeTextPools" >> beam.Map(
        lambda spec, _pools: spec, _pools=beam.pvalue.AsList(pool_rows))

  adapter_gate, fit_telemetry = _own_adapter_gate(p, config, reference_rows,
                                                  adapter_fit, adapter_gate,
                                                  telemetry, label_prefix)
  requests = _await_adapters(requests, adapter_gate, label_prefix)

  generated, serving_rows = _generate_stage(requests, config, ctx, fk_side,
                                            telemetry, defer_shared_writes,
                                            label_prefix)

  # Line 4 of defense (ADR 0031) — referential integrity, measured per
  # run instead of assumed. Present only when this table declares
  # enforced FK edges; absent ⇒ DAG unchanged.
  generated_main, fk_invalid = _fk_integrity_stage(generated.main, config,
                                                   fk_side, label_prefix)

  record_validated = (
      generated_main
      | f"{label_prefix}ValidateRecord" >> beam.ParDo(
          ValidateRecordDoFn(
              table_schema=config.table_schema,
              landing_schema=config.landing_schema)).with_outputs(
                  "invalid", main="main"))

  batched = (
      record_validated.main
      # WS6 F3 (2026-07-27_10_42_52 E2E): 10-100-row batches meant Pandera
      # validated 1M rows as 10k-100k MICRO-DataFrames — the per-frame
      # construction + schema-compile overhead made PanderaValidate the
      # funnel inside the fused Generate->KeyByRowDigest stage (~0.88k
      # rows/s). Pandera's cost is amortized over rows in the frame, so
      # validate thousands at a time, not tens.
      | f"{label_prefix}Batch" >> beam.BatchElements(
          min_batch_size=1_000, max_batch_size=10_000))
  batch_validated = (
      batched
      | f"{label_prefix}PanderaValidate" >> beam.ParDo(
          PanderaValidateBatchDoFn(table_schema=config.table_schema))
      .with_outputs("invalid", main="main"))

  # Line 3 of defense — full-row and identity-column duplicates divert to
  # the DLQ instead of landing (first occurrence per key wins).
  uniq = batch_validated.main | f"{label_prefix}EnforceUniqueness" >> EnforceUniqueness(
      identity_columns=list(config.identity_columns),
      # ADR 0038 — an ADJUSTED table has no effective PK, but its
      # DECLARED one is exactly the claim under test: `pk.duplicate`
      # must still be MEASURED against it. The launcher pins such a
      # table to `streaming`, where the PK branch is digest-only and
      # removes nothing, so measuring here cannot divert a row.
      pk_columns=list(config.pk_columns or config.pk_measure_columns),
      mode=config.uniqueness_mode,
      # ADR 0034: the exact barrier shuffles rows as value tuples in
      # schema order — half the bytes of a keyed dict per row.
      columns=[c.name for c in config.table_schema.columns],
  )

  # Landing sink — valid, unique records only.
  _ = uniq["unique"] | f"{label_prefix}WriteLanding" >> landing_sink
  if config.truncate_empty_landing:
    # The write replaces the table's rows through its load job, and no row
    # is no load job: what an earlier launch landed would stay.
    _ = (
        uniq["unique"]
        | f"{label_prefix}CountLanded" >> beam.combiners.Count.Globally()
        | f"{label_prefix}TruncateEmptyLanding" >> beam.ParDo(
            TruncateEmptyLandingDoFn(config.landing_table)))

  # DLQ — flatten every failure tag (five with the FK gate wired),
  # then normalize the heterogeneous envelopes into the uniform
  # dead_letter schema before writing.
  dlq_raw = _dlq_inputs(generated, fk_invalid, record_validated,
                        batch_validated,
                        uniq) | f"{label_prefix}FlattenDLQ" >> beam.Flatten()
  dlq = dlq_raw | f"{label_prefix}NormalizeDLQ" >> beam.Map(
      normalize_dlq_record, run_id=config.run_id)
  if not defer_shared_writes:
    _ = dlq | f"{label_prefix}WriteDLQ" >> dlq_sink

  result: dict[str, Any] = {
      "reference_digest": digest,
      "run_id": config.run_id,
      "valid": uniq["unique"],
      "dlq": dlq,
      "rag_chunks": chunks,
      "generation_context": ctx,
      "adapter_fits": fit_telemetry,
      "serving_telemetry": serving_rows,
  }

  # §12 — run-level summary row + BLOCKER gate. Only wired when a
  # validation_runs sink is supplied; happy-path DirectRunner tests that
  # don't assert run metadata omit it. Under `blocker_verdict_only` the
  # gate logs and yields instead of raising; a `SkippedTable` row rides
  # the same job (`write_skipped_validation_run`).
  if validation_runs_sink is not None:
    thresholds = config.thresholds or Thresholds(
        env="dev", blocker_failure_ratio=1.0)
    valid_count, dlq_by_rule = _gate_inputs(uniq, dlq_raw,
                                            config.uniqueness_mode,
                                            label_prefix)
    summary_rows = (
        p
        | f"{label_prefix}SummarySeed" >> beam.Create([None])
        | f"{label_prefix}BuildValidationRun" >> beam.ParDo(
            _BuildValidationRunDoFn(
                record=config.record,
                row_kwargs={
                    "thresholds":
                        thresholds,
                    "run_id":
                        config.run_id,
                    "reference_digest":
                        digest,
                    "num_rows":
                        config.num_rows,
                    "reference_table":
                        config.reference_table,
                    "landing_table":
                        config.landing_table,
                    "engine":
                        config.engine_name,
                    "model_uri":
                        config.model_uri,
                    "excluded_blocker_rules":
                        tuple(config.gate_excluded_rules),
                    "write_status_reason":
                        config.write_status_reason,
                    "source_repeat_share":
                        config.source_repeat_share,
                    "repeat_share_tolerance":
                        config.generator_config.guardrails
                        .repeat_share_tolerance,
                },
            ),
            valid_count=beam.pvalue.AsSingleton(valid_count),
            dlq_by_rule=beam.pvalue.AsSingleton(dlq_by_rule),
            **{
                name: beam.pvalue.AsSingleton(side) for name, side in (
                    ("planned", planned),
                    ("parent_run", parent_run)) if side is not None
            },
        ))
    if not defer_shared_writes:
      write_result = summary_rows | f"{label_prefix}WriteValidationRun" >> validation_runs_sink
      _blocker_gate(summary_rows, write_result, config, label_prefix)
    result["validation_run"] = summary_rows

  return result


def _blocker_gate(summary_rows, write_result, config: PipelineConfig,
                  label_prefix: str) -> None:
  """The table's BLOCKER gate over its summary row, ordered after the
    `validation_runs` write that row went through (its own, or the one a
    relational job's tables share). No gate unless the config asks for
    one."""
  if not (config.fail_on_blocker or config.blocker_verdict_only):
    return
  gate_kwargs = {}
  load_jobs = getattr(write_result, "destination_load_jobid_pairs", None)
  if load_jobs is not None:
    # Order the gate AFTER the FILE_LOADS load jobs commit — a
    # tripped gate must fail the JOB, not suppress the FAILED
    # run's own summary row (2026-07-20 b2 run: zero
    # validation_runs trace). Non-BQ sinks (DirectRunner tests)
    # expose no WriteResult and keep the sibling wiring.
    gate_kwargs["wait_on_write"] = beam.pvalue.AsIter(load_jobs)
  _ = summary_rows | f"{label_prefix}BlockerGate" >> beam.ParDo(
      _BlockerGateDoFn(fail_job=config.fail_on_blocker and
                       not config.blocker_verdict_only), **gate_kwargs)


def _dlq_inputs(generated, fk_invalid, record_validated, batch_validated, uniq):
  """Every failure tag that feeds the DLQ, in stage order. `fk.orphan`
    rides between generation and per-record validation — a row that
    references a parent that does not exist is a failure of the run, not
    of the record's shape."""
  tags = [
      generated.failed,
      record_validated.invalid,
      batch_validated.invalid,
      uniq["duplicates"],
  ]
  if fk_invalid is not None:
    tags.insert(1, fk_invalid)
  return tuple(tags)


def _fk_integrity_stage(generated_main, config, fk_side, label_prefix: str):
  """``(rows to validate, orphan rows or None)``.

    A table with no enforced FK edge keeps its DAG shape unchanged — the
    optional-branch idiom used by the pool/RAG branches."""
  if fk_side is None and not config.fk_key_pools:
    return generated_main, None
  dofn = EnforceFkIntegrityDoFn(
      fk_key_pools=[dict(e) for e in config.fk_key_pools])
  pardo = (
      beam.ParDo(dofn, fk_side=fk_side)
      if fk_side is not None else beam.ParDo(dofn))
  checked = generated_main | f"{label_prefix}EnforceFkIntegrity" >> (
      pardo.with_outputs("invalid", main="main"))
  return checked.main, checked.invalid


def _generate_stage(requests, config: PipelineConfig, ctx, fk_side,
                    telemetry: Telemetry | None, defer_shared_writes: bool,
                    label_prefix: str):
  """(the Generate stage's outputs, its `serving_telemetry` rows or None).

    The bundles' rows are a third output of the stage, declared only by a
    job that writes them (ADR 0056), and loaded here unless
    ``defer_shared_writes`` leaves every table's to the job."""
  serving = bool(telemetry is not None and telemetry.serving_telemetry)
  generated = (
      requests
      | f"{label_prefix}Generate" >>
      _generate_pardo(config, ctx, fk_side, serving).with_outputs(
          *(("failed", SERVING_TAG) if serving else ("failed",)), main="main"))
  if not serving or telemetry is None:
    return generated, None
  rows = generated[SERVING_TAG]
  if not defer_shared_writes:
    write_telemetry(rows, telemetry.serving_telemetry, SERVING_TELEMETRY_TABLE,
                    f"{label_prefix}ServingTelemetry")
  return generated, rows


def _generate_pardo(config: PipelineConfig,
                    ctx,
                    fk_side,
                    serving: bool = False):
  """The Generate ParDo; a child table's parent-key side input rides
    as a process() kwarg and defers the engine build (ADR 0030). With
    ``serving`` its model client counts its requests and every bundle ends
    with a `serving_telemetry` row (ADR 0056)."""
  dofn = GenerateRecordsDoFn(
      engine_name=config.engine_name,
      model_client=config.model_client,
      ctx=ctx,
      similarity=config.similarity,
      seed=config.seed,
      expect_fk_side=fk_side is not None,
      chunk_rows=config.batch_size,
      telemetry=telemetry_identity(config) if serving else None,
  )
  if fk_side is not None:
    return beam.ParDo(dofn, fk_side=fk_side)
  return beam.ParDo(dofn)


@dataclass(frozen=True)
class FkEdgeSpec:
  """One enforced FK edge resolved INSIDE the job (ADR 0030): the
    child's ``child_cols`` sample from the parent's landed ``ref_cols``,
    delivered as a side input — no BQ round-trip, integrity by
    construction. ``parent_pk`` lets the composer skip the Distinct
    shuffle when the ref tuple IS the parent PK (already unique after
    EnforceUniqueness)."""

  child_cols: tuple[str, ...]
  ref_cols: tuple[str, ...]
  parent_landing: str
  # The parent's BARE model name (`FkEdge.ref`), which `edge_id` needs to
  # tell two edges from the same columns to different parents apart
  # (ruling 14). `parent_landing` stays the FQN the composer looks the
  # built PCollection up by.
  parent_table: str = ""
  parent_pk: tuple[str, ...] = ()
  # Parent key tuples the child sees (ADR 0030, 0035): the floor
  # (`relational.fk_key_sample_floor`) unless the child's PK contains this
  # edge's columns, then preflight's sizing from num_rows and the sibling
  # PK members (the 2026-09-09 C_TABLE collapse).
  key_sample_cap: int = DEFAULT_CONFIG.relational.fk_key_sample_floor
  # ADR 0036: "side_input" (ADR 0030 key sample), "fanout" (this edge DRIVES
  # the child — its parent's keys are the child's generation input) or
  # "implied" (satisfied by construction through the driving edge; no DAG
  # edge at all). ADR 0037 adds "conditional": the edge shares columns
  # with the driving edge, so its remaining columns are CO-PARTITIONED —
  # joined on the shared values instead of drawn from a pool.
  mode: str = "side_input"
  # Fanout edges only (ADR 0036 D7). A request of a driven child holds
  # about `rows_per_batch` child rows, `generation.batch_size` as a root's
  # does: keys with few children are packed up to it and a key with more is
  # cut into slices of it. `keys_per_batch` is the most keys one request
  # carries, whatever their rows: the bound on the candidates that ride
  # with them (ADR 0037 §7).
  keys_per_batch: int = 100
  rows_per_batch: int = DEFAULT_CONFIG.generation.batch_size
  # ADR 0037 — conditional edges only. `overlap` is the child columns
  # this edge shares with the driving edge (child names, in
  # `child_cols` order); the rest come from a parent row that holds the
  # shared value. `candidate_cap` is the Top-M bound per shared value
  # (`--fk_candidate_cap`), so a hot shared key never carries an
  # unbounded candidate list into a request. `nullable` says whether
  # every `rest` column is NULLABLE in the landing schema — the engine's
  # NULL policy for a key with no candidate (design §4 ruling B).
  overlap: tuple[str, ...] = ()
  candidate_cap: int = DEFAULT_CONFIG.relational.fk_candidate_cap
  nullable: bool = False
  # ADR 0046 — fanout edges only: the PARENT columns holding the PK of
  # the table the driving tuple comes from
  # (`RelationshipRegistry.driving_key_anchor`). Their distinct count is
  # how many driving keys the parent SHOULD offer; the
  # `fk_parent_key_collapse` milestone compares it with the distinct
  # tuples it did. Empty = compare with the parent's landed rows.
  anchor_cols: tuple[str, ...] = ()

  @property
  def edge_id(self) -> str:
    """The name the payload, the plan and the engine agree on for
        this edge (`ConditionalEdge.id`) — `(child_cols)->parent_table`,
        built by the ONE helper every producer calls."""
    return conditional_edge_id(self.child_cols, self.parent_table)


@dataclass(frozen=True)
class TableSpec:
  """One table of a single-job relational launch (ADR 0030)."""

  config: PipelineConfig
  reference_rows: list[dict]
  landing_sink: beam.PTransform
  dlq_sink: beam.PTransform
  validation_runs_sink: beam.PTransform | None = None
  rag_chunks_sink: beam.PTransform | None = None
  freetext_pools_store: Any = None
  source_value_store: Any = None
  parent_edges: tuple[FkEdgeSpec, ...] = ()
  # ADR 0054 — this table's adapter fit (`AdapterFit`), None for every
  # engine but `b5_nemo_safe_synthesizer` and for a table with no model
  # column.
  adapter_fit: Any = None
  # ADR 0038 — what the full-source measurement forced on this table's
  # DECLARED relationship model. The launcher collects them across
  # every spec and announces the launch's adjustments once.
  adjustments: tuple[ModelAdjustment, ...] = ()


@dataclass(frozen=True)
class SkippedTable:
  """A table the launcher skipped at preflight: its prebuilt
    `FAILED_PREFLIGHT` validation_runs row, written by the same job."""

  landing_table: str
  row: dict
  validation_runs_sink: beam.PTransform


def _edge_key_pools(parent_valid, edge: FkEdgeSpec, prefix: str):
  """The parent's landed key TUPLES for one edge → a one-element
    PCollection holding ``[{"cols": [...], "keys": [(v, …), …]}]``.

    The tuple survives end to end (ADR 0031): splitting it into
    per-column pools here is exactly what let a child assemble a
    combination its parent never held. A key containing NULL is dropped —
    SQL equality never matches NULL, so it is not referenceable.
    """
  tuples = (
      parent_valid
      | f"{prefix}FkTuples" >>
      beam.Map(lambda r, rc=edge.ref_cols: tuple(r[c] for c in rc))
      | f"{prefix}FkDropNullKeys" >>
      beam.Filter(lambda t: all(v is not None for v in t)))
  if tuple(sorted(edge.ref_cols)) != tuple(sorted(edge.parent_pk)):
    tuples = tuples | f"{prefix}FkDistinct" >> beam.Distinct()
  sampled = (
      tuples
      | f"{prefix}FkSample" >> combiners.Sample.FixedSizeGlobally(
          edge.key_sample_cap))
  return sampled | f"{prefix}FkPools" >> beam.Map(
      _key_pool_payload, cols=list(edge.child_cols), cap=edge.key_sample_cap)


def _key_pool_payload(keys, cols: list[str], cap: int) -> list[dict]:
  """One edge's side-input payload. The cap is announced, never
    silent: a child sampling 100k of a larger parent's keys references
    only those, which caps its own FK distinct count."""
  if len(keys) >= cap:
    log_milestone(
        "fk_key_pool_capped",
        level=logging.WARNING,
        columns=",".join(cols),
        cap=cap,
        detail=("the parent holds at least as many distinct keys as the "
                "cap; the child references a uniform sample of them, so "
                "its FK distinct count cannot exceed the cap"),
    )
  return [{"cols": cols, "keys": list(keys)}]


def _join_key_positions(edge: FkEdgeSpec) -> tuple[int, ...]:
  """Positions inside ``edge.ref_cols`` that must not be NULL.

    A widened driving edge (D4) carries INHERITED columns next to the join
    key, and an inherited NULL is ordinary data — the child copies it
    verbatim. Only the join key itself has to be present, so the gate is
    the parent PK's positions inside the ref tuple. With no declared
    parent PK (or a PK that does not appear in the tuple at all) there is
    nothing to single out and every position gates, as before.
    """
  pk = set(edge.parent_pk)
  positions = tuple(i for i, c in enumerate(edge.ref_cols) if c in pk)
  return positions or tuple(range(len(edge.ref_cols)))


class _DropNullJoinKeysDoFn(beam.DoFn):
  """Drop a parent key tuple whose JOIN-KEY columns are NULL, counting
    each drop as ``fanout / keys_dropped_null``.

    A dropped tuple costs the child every row that parent would have
    produced, so the count is a run-level fact the report reads next to
    the derived row count — never a silent Filter.
    """

  def __init__(self, positions: tuple[int, ...]) -> None:
    super().__init__()
    self._positions = tuple(positions)
    self._dropped = Metrics.counter("fanout", "keys_dropped_null")

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, key: tuple):
    if any(key[i] is None for i in self._positions):
      self._dropped.inc()
      return
    yield key


class _DropNullCandidateKeysDoFn(beam.DoFn):
  """Drop a co-parent candidate whose SHARED (join-key) value is NULL,
    counting each drop as ``fanout / candidates_dropped_null``.

    SQL equality never matches NULL, so such a row is not referenceable —
    but it is also a row the child could have inherited a value from, so
    the loss is counted, never silently filtered.
    """

  def __init__(self) -> None:
    super().__init__()
    self._dropped = Metrics.counter("fanout", "candidates_dropped_null")

  def process(self, element: tuple):
    join_key, _ = element
    if any(v is None for v in join_key):
      self._dropped.inc()
      return
    yield element


def _candidate_rank(element: tuple, run_id: str) -> tuple:
  """``(join_key, rest_value)`` → ``(join_key, (rank, rest_value))``.

    The rank is `blake2b(run_id + rest_value)`, never Python's
    process-salted `hash()`: the Top-M below must pick the SAME M
    candidates on a retried bundle and on a re-run of the same run_id.
    The combine orders on the rank ALONE (`_candidate_rank_only`) — only
    the JOIN KEY is NULL-checked, so a `rest_value` legitimately holds a
    None, and ordering on the whole pair would let a 64-bit rank tie
    advance the comparison to `None < "a"` and kill the bundle (and its
    retry, identically).
    """
  join_key, rest_value = element
  rank = int.from_bytes(
      hashlib.blake2b((run_id + repr(rest_value)).encode(),
                      digest_size=8).digest(),
      "big",
  )
  return (join_key, (rank, rest_value))


def _conditional_candidates(parent_valid, edge: FkEdgeSpec, prefix: str,
                            run_id: str) -> Any:
  """One conditional edge's co-parent → ``(join_key, [rest_value, …])``
    (design 2026-09-11 §4).

    ``join_key`` is the edge's SHARED columns (the ones the driving key
    already fixes), ``rest_value`` everything else the edge owns, so the
    CoGroupByKey below hands a driving key only values its co-parent
    actually holds for that shared value. Both sides are keyed on narrow
    tuples — never on rows — and the per-key list is capped at
    ``candidate_cap`` by the combine, so a hot shared value costs a
    bounded amount of shuffle and a bounded request payload.
    """
  join_cols = tuple(
      edge.ref_cols[edge.child_cols.index(o)] for o in edge.overlap)
  rest_cols = tuple(edge.ref_cols[edge.child_cols.index(c)]
                    for c in edge.child_cols
                    if c not in edge.overlap)
  projected = (
      parent_valid
      | f"{prefix}CandidateProject" >>
      beam.Map(lambda r, jc=join_cols, rc=rest_cols: (
          tuple(r[c] for c in jc),
          tuple(r[c] for c in rc),
      ))
      |
      f"{prefix}CandidateDropNull" >> beam.ParDo(_DropNullCandidateKeysDoFn()))
  # The parent PK inside the projection makes every projected pair
  # unique already (EnforceUniqueness landed it), so the Distinct
  # shuffle is pure cost — the `_edge_key_pools` precedent.
  pk_projected = bool(edge.parent_pk) and set(
      edge.parent_pk) <= set(join_cols + rest_cols)
  if not pk_projected:
    projected = projected | f"{prefix}CandidateDistinct" >> beam.Distinct()
  return (projected
          |
          f"{prefix}CandidateRank" >> beam.Map(_candidate_rank, run_id=run_id)
          | f"{prefix}CandidateTopM" >> combiners.Top.SmallestPerKey(
              edge.candidate_cap, key=_candidate_rank_only)
          | f"{prefix}Candidates" >> beam.Map(_drop_candidate_rank))


def _candidate_rank_only(ranked: tuple) -> int:
  """Order key for the Top-M combine: the rank, never the value."""
  return ranked[0]


def _drop_candidate_rank(element: tuple) -> tuple:
  """``(join_key, [(rank, rest_value), …])`` → ``(join_key, [rest_value, …])``."""
  join_key, ranked = element
  return (join_key, [value for _, value in ranked])


def _key_by_overlap(element, positions: tuple[int, ...], paired: bool) -> tuple:
  """A driving key (or a key that already carries matches) keyed by the
    columns it shares with one conditional edge.

    The driving key tuple is aligned to the driving edge's ``ref_cols``,
    and ``child_cols[i]`` names ``ref_cols[i]``, so the position of a
    shared CHILD column inside the driving edge's ``child_cols`` is its
    position inside the key. ``paired`` is decided at graph-construction
    time — never sniffed from the element — so the second conditional
    edge in a chain cannot mistake a key for a pair.
    """
  key, matches = element if paired else (element, {})
  return (tuple(key[i] for i in positions), (key, matches))


def _emit_matches(element: tuple, edge_id: str):
  """One CoGroupByKey group → its driving keys, each carrying this
    edge's candidate list (``[]`` when the co-parent has none for the
    shared value — the key must still reach the engine, which owns the
    NULL policy)."""
  _, group = element
  candidates = list(group["c"])
  matched = candidates[0] if candidates else []
  for key, matches in group["k"]:
    yield (key, {**matches, edge_id: matched})


def _attach_matches(keyed, cands, edge: FkEdgeSpec, prefix: str) -> Any:
  """Join one conditional edge's candidates onto the driving keys.

    ``keyed`` elements are ``(join_key, (key, matches_so_far))`` and
    ``cands`` ``(join_key, [rest_value, …])``; the result is
    ``(key, matches)`` ready for the next edge in the chain."""
  return ({
      "k": keyed,
      "c": cands
  }
          | f"{prefix}CandidateJoin" >> beam.CoGroupByKey()
          | f"{prefix}AttachMatches" >> beam.FlatMap(
              _emit_matches, edge_id=edge.edge_id))


def _fanout_requests(
    parent_valid,
    edge: FkEdgeSpec,
    prefix: str,
    fanout: dict,
    conditional: tuple[tuple[int, FkEdgeSpec, Any], ...] = (),
    run_id: str = "",
) -> Any:
  """`_driven_requests`, without the plan."""
  return _driven_requests(parent_valid, edge, prefix, fanout, conditional,
                          run_id)[0]


def _driven_requests(
    parent_valid,
    edge: FkEdgeSpec,
    prefix: str,
    fanout: dict,
    conditional: tuple[tuple[int, FkEdgeSpec, Any], ...] = (),
    run_id: str = "",
) -> tuple[Any, Any]:
  """The parent's landed key tuples as requests for a DRIVEN child (ADR
    0036): project, Distinct only when the tuple lacks the parent PK, join
    each conditional edge's candidates on the shared columns (ADR 0037),
    read each key's fan-out, Reshuffle off the parent's write path, batch
    by ROWS.

    A request holds about ``edge.rows_per_batch`` child rows (ADR 0036 D7).
    A key's fan-out is the first draw of its own seed (`key_rows`), so it
    is known here, before any engine sees the key: keys with few children
    are packed, and a key with more than a request holds is cut into
    slices, each its own request on whichever worker takes it. Batching by
    a key COUNT sized from the mean fan-out made one hot key one request:
    two keys of 846 held 83 % of a table's rows and ran for six hours each
    on one worker while three others had nothing to do (2026-12-15).

    Each request carries ``n``, the child rows it is for (never below 1),
    alongside ``keys``. ``GenerateRecordsDoFn`` generates from ``keys``;
    the BLOCKER gate weights an ``engine_failure`` DLQ envelope by
    ``raw_request["n"]`` (`_dlq_rule_weight`), so a crashed request counts
    as the rows it was for and not as one.

    Returns ``(requests, planned)``. ``planned`` is the one-element
    PCollection `_FanoutStats` gives: ``(keys, keys with no child, rows,
    most rows on one key)``. Its ``rows`` is what the child is to land,
    which its `validation_runs` row is held to.
    """
  keys = parent_valid | f"{prefix}FanoutKeys" >> beam.Map(
      lambda r, rc=edge.ref_cols: tuple(
          r[c] for c in rc)) | f"{prefix}FanoutDropNull" >> beam.ParDo(
              _DropNullJoinKeysDoFn(_join_key_positions(edge)))
  # An undeclared parent PK (`parent_pk == ()`) proves nothing about
  # uniqueness, so the projection is deduplicated — otherwise a
  # duplicated key in the request stream yields PK-IDENTICAL children
  # (the per-key seed replays the same key and the same cells; the free
  # columns differ, since those are sampled per chunk position),
  # colliding on the child's own PK.
  pk_in_tuple = bool(edge.parent_pk) and set(edge.parent_pk) <= set(
      edge.ref_cols)
  if not pk_in_tuple:
    keys = keys | f"{prefix}FanoutDistinct" >> beam.Distinct()
  _log_parent_key_collapse(parent_valid, keys, edge, prefix, pk_in_tuple)
  # One CoGroupByKey per conditional edge, BEFORE the Reshuffle: the
  # candidates ride with their key into the batch, so generation stays
  # a pure per-request function (no second side input, no lookup).
  paired = False
  for j, cond, cond_parent in conditional:
    cond_prefix = f"{prefix}cond{j}/"
    positions = tuple(edge.child_cols.index(o) for o in cond.overlap)
    candidates = _conditional_candidates(cond_parent, cond, cond_prefix, run_id)
    keyed = keys | f"{cond_prefix}KeyByOverlap" >> beam.Map(
        _key_by_overlap, positions=positions, paired=paired)
    keys = _attach_matches(keyed, candidates, cond, cond_prefix)
    paired = True
  rows_per_item = max(1, int(edge.rows_per_batch))
  sized = keys | f"{prefix}FanoutRows" >> beam.ParDo(
      _KeyRowsDoFn(fanout, run_id, paired=paired))
  planned = _log_fanout_planned(sized, edge, prefix, fanout, rows_per_item)
  batches = (
      sized
      | f"{prefix}FanoutSlices" >> beam.FlatMap(
          _key_slices, rows_per_item=rows_per_item)
      | f"{prefix}FanoutReshuffle" >> beam.Reshuffle()
      | f"{prefix}FanoutBatch" >> beam.ParDo(
          _PackSlicesDoFn(rows_per_item, edge.keys_per_batch)))
  return batches | f"{prefix}FanoutRequests" >> beam.Map(
      _fanout_request_payload, paired=paired), planned


class _PackSlicesDoFn(beam.DoFn):
  """Key slices into requests: as many as fit ``rows`` child rows, and
    never more than ``keys`` of them.

    A slice is at most ``rows`` long (`spans_of`), so a request never holds
    more; a key with no child adds no row, so the keys with none, four in
    five on a sparse edge, ride along up to the key bound instead of
    costing a request each. `BatchElements` with a size function is not
    used: after the first batch of a bundle it replays that batch's size as
    the next target, and a slice longer than a small first batch then
    flushes a batch with nothing in it.
    """

  def __init__(self, rows: int, keys: int) -> None:
    super().__init__()
    self._rows_cap = max(1, int(rows))
    self._keys_cap = max(1, int(keys))
    self._batch: list = []
    self._rows = 0

  def start_bundle(self):
    self._batch, self._rows = [], 0

  def process(self, element):  # pylint: disable=arguments-differ
    n = int(element[2])
    if self._batch and (self._rows + n > self._rows_cap or
                        len(self._batch) >= self._keys_cap):
      yield self._take()
    self._batch.append(element)
    self._rows += n

  def finish_bundle(self):
    if self._batch:
      yield GlobalWindows.windowed_value_at_end_of_window(self._take())

  def _take(self) -> list:
    batch, self._batch, self._rows = self._batch, [], 0
    return batch


class _KeyRowsDoFn(beam.DoFn):
  """Each driving key with the child rows it gets: ``(element, rows)``.

    The fan-out is drawn from the key's own seed (`key_rows`), which is the
    draw the engine makes again when it generates the key, so the two
    agree. The plan is built once per worker, from the payload every
    engine of this table reads (`GenerationContext.fanout`).
    """

  def __init__(self, fanout: dict, run_id: str, *, paired: bool) -> None:
    super().__init__()
    self._fanout = fanout
    self._run_id = run_id
    self._paired = paired
    self._plan: FanoutPlan | None = None

  def setup(self):
    self._plan = FanoutPlan.from_payload(self._fanout)

  def process(self, element):  # pylint: disable=arguments-differ
    plan = self._plan
    assert plan is not None
    if self._paired:
      key, matches = element
      candidates = [matches.get(edge.id) or [] for edge in plan.conditional]
    else:
      key, candidates = element, None
    yield element, key_rows(plan, tuple(key), self._run_id, candidates)


def _key_slices(sized: tuple, rows_per_item: int):
  """``(element, offset, n, rows)`` for each slice of one key: one for a
    key a request holds, several for a key with more children (`spans_of`).
    """
  element, rows = sized
  for offset, n in spans_of(rows, rows_per_item):
    yield element, offset, n, rows


class _FanoutStats(beam.CombineFn):
  """``(keys, keys with no child, rows, most rows on one key)`` over a
    driven child's keys."""

  def create_accumulator(self):  # pylint: disable=arguments-differ
    return (0, 0, 0, 0)

  def add_input(self, mutable_accumulator, element):  # pylint: disable=arguments-differ
    keys, zero, rows, most = mutable_accumulator
    n = int(element[1])
    return keys + 1, zero + (n == 0), rows + n, max(most, n)

  def merge_accumulators(self, accumulators):  # pylint: disable=arguments-differ
    keys = zero = rows = most = 0
    for a_keys, a_zero, a_rows, a_most in accumulators:
      keys, zero, rows = keys + a_keys, zero + a_zero, rows + a_rows
      most = max(most, a_most)
    return keys, zero, rows, most

  def extract_output(self, accumulator):  # pylint: disable=arguments-differ
    return accumulator


def _log_fanout_planned(sized, edge: FkEdgeSpec, prefix: str, fanout: dict,
                        rows_per_item: int):
  """One ``fk_fanout_planned`` milestone per driven child (ADR 0036 D7):
    the rows its keys were DRAWN for, beside the rows the launch projected
    from the mean fan-out, and how hot its hottest key is. A fan-out with
    a long tail has a mean no sample of keys reproduces; this is the
    number the child's requests add up to. Two global combines beside the
    request stream, each one accumulator a bundle. Returns the first, the
    child's plan."""
  stats = sized | f"{prefix}FanoutStats" >> beam.CombineGlobally(_FanoutStats())
  split = (
      sized
      | f"{prefix}FanoutHot" >> beam.Filter(
          lambda element, cap=rows_per_item: len(spans_of(element[1], cap)) > 1)
      | f"{prefix}FanoutHotCount" >> beam.combiners.Count.Globally())
  _ = stats | f"{prefix}FanoutPlanned" >> beam.Map(
      _emit_fanout_planned,
      split=beam.pvalue.AsSingleton(split),
      mean_fanout=FanoutPlan.from_payload(fanout).histogram.mean,
      parent=edge.parent_table or edge.parent_landing,
      child=prefix.rstrip("/"),
      rows_per_item=rows_per_item)
  return stats


def _emit_fanout_planned(stats: tuple, *, split: int, mean_fanout: float,
                         parent: str, child: str, rows_per_item: int) -> None:
  keys, zero, rows, most = stats
  projected = round(keys * mean_fanout)
  fields: dict[str, Any] = {}
  if projected and rows < projected * ROW_SHORTFALL_TOLERANCE:
    # A mean a few keys carry: a sample of keys rarely holds one of them.
    fields = {
        "drawn_share": round(rows / projected, 4),
        "note": "these keys were drawn for fewer rows than the mean fan-out "
                "projects: the mean is carried by a few source keys, which a "
                "draw of this many keys rarely holds. rows is what the table "
                "is to land, and what its validation_runs row is held to",
    }
  log_milestone(
      "fk_fanout_planned",
      level=logging.WARNING if split else logging.INFO,
      table=parent,
      child=child,
      keys=int(keys),
      zero_keys=int(zero),
      rows=int(rows),
      projected_rows=projected,
      max_key_rows=int(most),
      max_key_share=round(most / rows, 4) if rows else 0.0,
      split_keys=int(split),
      rows_per_request=rows_per_item,
      **fields,
  )


# `ApproximateUnique` sample size for an anchor that is not the parent
# PK: exact up to this many distinct values, ~2/sqrt(size) ≈ 0.8% above.
_ANCHOR_SKETCH_SIZE = 65_536
# Below this share of the expected driving keys the milestone is a
# WARNING: 1% absorbs the sketch's error and anchor values whose driving
# tuple is NULL, and still flags b1's 2.4M-of-10M collapse.
_COLLAPSE_WARN_SHARE = 0.99


def _log_parent_key_collapse(parent_valid, keys, edge: FkEdgeSpec, prefix: str,
                             pk_in_tuple: bool) -> None:
  """One ``fk_parent_key_collapse`` milestone per driving edge (ADR
    0046): the distinct driving tuples the parent OFFERED its child
    (``landed``) against how many it should have (``expected``) — the
    distinct values of the anchor (the PK of the table the tuple comes
    from, under the parent's names), or the parent's rows when the tuple
    holds the parent's own PK. Two combiners and no shuffle beyond the
    `FanoutDistinct` the request stream already pays for; the anchor
    count is a KMV sketch past 65,536 values (`expected_method=`)."""
  landed = keys | f"{prefix}CollapseLanded" >> beam.combiners.Count.Globally()
  anchor = tuple(edge.anchor_cols)
  if not anchor or pk_in_tuple or set(anchor) == set(edge.parent_pk):
    expected = (
        parent_valid
        | f"{prefix}CollapseExpected" >> beam.combiners.Count.Globally())
    method = "parent_rows"
  else:
    expected = (
        parent_valid
        | f"{prefix}CollapseAnchor" >>
        beam.Map(lambda r, cols=anchor: repr(tuple(r.get(c) for c in cols)))
        | f"{prefix}CollapseExpected" >>
        beam.ApproximateUnique.Globally(size=_ANCHOR_SKETCH_SIZE))
    method = "anchor_distinct"
  _ = landed | f"{prefix}CollapseLog" >> beam.Map(
      _emit_parent_key_collapse,
      expected=beam.pvalue.AsSingleton(expected),
      parent=edge.parent_table or edge.parent_landing,
      cols=",".join(edge.ref_cols),
      anchor=",".join(anchor),
      child=prefix.rstrip("/"),
      method=method)


def _emit_parent_key_collapse(landed: int, expected: int, *, parent: str,
                              cols: str, anchor: str, child: str,
                              method: str) -> None:
  share = landed / expected if expected else 1.0
  log_milestone(
      "fk_parent_key_collapse",
      level=logging.WARNING if share < _COLLAPSE_WARN_SHARE else logging.INFO,
      table=parent,
      cols=cols,
      child=child,
      expected=int(expected),
      landed=int(landed),
      share=round(share, 4),
      anchor=anchor,
      expected_method=method,
  )


def _fanout_request_payload(items: list, *, paired: bool) -> dict:
  """One request of a driven child, from the key slices batched into it
    (``(element, offset, n, rows)`` each). Stable ``batch_id`` — never
    Python's process-salted `hash()` — so a retried bundle reproduces the
    same seed (`derive_batch_seed`).

    63 bits, not 32: at the 100M-key ceiling a 32-bit id collides on the
    birthday bound long before the batch count does, and two batches
    sharing an id share a seed. The final ``>> 1`` keeps it positive so it
    survives a BigQuery INT64 round trip in a DLQ envelope. The id is the
    hash of the first key, and of where its slice starts when that is not
    the key's first child: the slices of one hot key are requests of their
    own, with seeds of their own.

    ``paired`` says whether a conditional join ran, so the elements are
    ``(key, matches)`` pairs rather than bare key tuples. It is a
    GRAPH-construction fact, never inferred from the element: a widened
    driving edge (D4) can carry an inherited RECORD column, and
    ``(cid, {...})`` is then a plain two-column key that a shape sniff
    would read as a pair — scalar keys, a moved ``batch_id``, and a
    spurious ``"matches"`` tripping the DoFn's gate.

    When paired, the payload gains ``"matches": {edge_id:
    [candidates_for_key_0, …]}``, POSITIONALLY aligned with ``keys`` — an
    unmatched key holds ``[]`` rather than disappearing.

    ``"spans"`` (ADR 0036 D7) is there only when a key of the request is a
    slice: ``[offset, n]`` per key, aligned with ``keys``. A request of
    whole keys is what ADR 0036 produced, with ``n`` the rows its keys were
    drawn for instead of their number times the mean fan-out.
    """
  elements = [element for element, _, _, _ in items]
  keys = [key for key, _ in elements] if paired else list(elements)
  first_offset = items[0][1]
  identity = repr(keys[0]) if not first_offset else repr(
      (keys[0], first_offset))
  batch_id = (
      int.from_bytes(
          hashlib.blake2b(identity.encode(), digest_size=8).digest(), "big") >>
      1)
  payload = {
      "batch_id": batch_id,
      "keys": keys,
      "n": max(1, sum(n for _, _, n, _ in items)),
  }
  if any(n != rows for _, _, n, rows in items):
    payload["spans"] = [[offset, n] for _, offset, n, _ in items]
  if not paired:
    return payload
  # Every element carries every edge id (each one went through the same
  # `_attach_matches` chain), so this is O(keys x edges) with O(1)
  # membership — and it still holds if a future chain skips one.
  edge_ids = dict.fromkeys(
      edge_id for _, matches in elements for edge_id in matches)
  payload["matches"] = {
      edge_id: [matches.get(edge_id, []) for _, matches in elements]
      for edge_id in edge_ids
  }
  return payload


def _partition_parent_edges(
    spec: TableSpec, valid_by_landing: dict[str, Any]
) -> tuple[
    tuple[FkEdgeSpec, Any] | None,
    list[tuple[int, FkEdgeSpec, Any]],
    list[tuple[int, FkEdgeSpec, Any]],
]:
  """``(fanout_edge, side_input_edges, conditional_edges)`` for one
    table's ``parent_edges`` — the four roles of ADR 0037 §2 mapped onto
    the three DAG paths: "fanout" DRIVES the child (at most one — its
    parent's keys become the generation request stream); "side_input" is
    an INDEPENDENT edge on the ADR 0030/0031 sampled-key-pool path;
    "conditional" is co-partitioned with the driving key
    (`_conditional_candidates`); "implied" is satisfied by construction
    through the driving edge and contributes nothing (not even a parent
    lookup)."""
  fanout_edge: tuple[FkEdgeSpec, Any] | None = None
  side_input_edges: list[tuple[int, FkEdgeSpec, Any]] = []
  conditional_edges: list[tuple[int, FkEdgeSpec, Any]] = []
  for j, edge in enumerate(spec.parent_edges):
    if edge.mode == "implied":
      continue
    parent = valid_by_landing.get(edge.parent_landing)
    if parent is None:
      raise ValueError(f"{spec.config.landing_table}: parent "
                       f"{edge.parent_landing!r} not built earlier in the "
                       f"spec list — specs must be parents-first")
    if edge.mode == "fanout":
      if fanout_edge is not None:
        raise ValueError(f"{spec.config.landing_table}: at most one "
                         f"fanout-mode parent edge is supported, got a "
                         f"second one at index {j}")
      fanout_edge = (edge, parent)
    elif edge.mode == "side_input":
      side_input_edges.append((j, edge, parent))
    elif edge.mode == "conditional":
      conditional_edges.append((j, edge, parent))
    else:
      raise ValueError(f"{spec.config.landing_table}: unknown FkEdgeSpec.mode "
                       f"{edge.mode!r} on edge {j}")
  if conditional_edges and fanout_edge is None:
    # A conditional edge draws its candidates by joining on the
    # columns it SHARES with the driving key; with no driving edge
    # there is no join key, and the edge would silently fall back to
    # the child's own marginals (the ADR 0036 D4 corruption).
    raise ValueError(f"{spec.config.landing_table}: conditional parent edges "
                     f"{[list(e.child_cols) for _, e, _ in conditional_edges]} "
                     f"need a fanout-mode (driving) edge on the same table to "
                     f"join against, and this table has none (ADR 0037)")
  if fanout_edge is not None:
    _check_edges_against_driving(spec, fanout_edge[0], side_input_edges,
                                 conditional_edges)
  return fanout_edge, side_input_edges, conditional_edges


def _check_edges_against_driving(
    spec: TableSpec,
    driving: FkEdgeSpec,
    side_input_edges: list[tuple[int, FkEdgeSpec, Any]],
    conditional_edges: list[tuple[int, FkEdgeSpec, Any]],
) -> None:
  """What each non-driving edge must look like next to the driving one,
    AND what every pair of in-job edges must look like next to each other
    (ADR 0037 §4/§5) — every violation here would otherwise surface as a
    stalled job, a measured `fk.orphan` rate, or `tuple.index(x): x not
    in tuple` from deep inside the graph build."""
  driving_cols = set(driving.child_cols)
  for _, edge, _ in side_input_edges:
    # The star is sound only because the independent path is DISJOINT
    # from the driving key: the engine draws a whole pool tuple and
    # the driving key then OVERWRITES the shared column, landing a
    # combination the parent never held (the ADR 0036 D1 corruption).
    # The gate can only measure that; this names it.
    shared = [c for c in edge.child_cols if c in driving_cols]
    if shared:
      raise ValueError(
          f"{spec.config.landing_table}: side_input edge "
          f"{list(edge.child_cols)} shares {shared} with the "
          f"driving edge {list(driving.child_cols)} — an edge that "
          f"overlaps the driving key must be conditional "
          f"(mode='conditional', overlap={shared}), ADR 0037 §5")
  for _, edge, _ in conditional_edges:
    if not edge.overlap:
      # Both sides would key on `()`: the Top-M combine and the
      # CoGroupByKey collapse onto ONE key — no parallelism for the
      # whole driving stream — and an edge with nothing in common
      # with the driving key is independent by definition.
      raise ValueError(
          f"{spec.config.landing_table}: conditional edge "
          f"{list(edge.child_cols)} declares an EMPTY overlap — an "
          f"edge with no column shared with the driving edge "
          f"{list(driving.child_cols)} is independent; use "
          f"mode='side_input' (ADR 0037 §2)")
    # The join key is read off the DRIVING key tuple by position, and
    # the candidates off THIS edge's own columns, so an overlap column
    # missing from either side fails as `x not in tuple` deep in the
    # graph build.
    unshared = [c for c in edge.overlap if c not in driving_cols]
    if unshared:
      raise ValueError(f"{spec.config.landing_table}: conditional edge "
                       f"{list(edge.child_cols)} declares overlap columns "
                       f"{unshared} that the driving edge "
                       f"{list(driving.child_cols)} does not carry — the "
                       f"overlap is the edge's columns SHARED with the driving "
                       f"edge (ADR 0037 §4)")
    unowned = [c for c in edge.overlap if c not in edge.child_cols]
    if unowned:
      raise ValueError(f"{spec.config.landing_table}: conditional edge "
                       f"{list(edge.child_cols)} declares overlap columns "
                       f"{unowned} that are not its own — the overlap is a "
                       f"SUBSET of the edge's child columns (ADR 0037 §4)")
  # Every PAIR of in-job edges, not only each edge against the DRIVING
  # one: the guard was one-sided, so a side_input edge disjoint from
  # the driving key but sharing a column with a CONDITIONAL edge's
  # `rest` built without complaint — and `apply_conditional_overrides`,
  # which runs AFTER the pool draws, then clobbered the pool-drawn
  # tuple. `overlap` is DECLARED rather than derived, so the driving
  # edge belongs in the pairing too: a column it carries that the
  # conditional edge omits from `overlap` falls into that edge's `rest`
  # and overwrites the driving key itself. Defence in depth behind
  # `RelationshipRegistry.edge_roles`, which stops the same shapes for
  # model-declared launches; this catches hand-built specs.
  in_job = [driving, *(e for _, e, _ in side_input_edges + conditional_edges)]
  for index, first in enumerate(in_job):
    for second in in_job[index + 1:]:
      written = _written_child_cols(second)
      shared = [c for c in _written_child_cols(first) if c in written]
      if shared:
        raise ValueError(
            f"{spec.config.landing_table}: edges "
            f"{list(first.child_cols)} (mode={first.mode!r}) and "
            f"{list(second.child_cols)} (mode={second.mode!r}) both "
            f"WRITE {shared} — one child column cannot be owned by "
            f"two edges: the second draw overwrites the first and "
            f"lands a tuple its parent never held (ADR 0037 §2)")


def _written_child_cols(edge: FkEdgeSpec) -> tuple[str, ...]:
  """The child columns this edge actually WRITES into a generated row.

    A `conditional` edge writes only its `rest` — the shared columns come
    from the driving key, never from the candidate. Every other in-job
    mode writes its whole tuple: the driving key itself, or a whole pool
    draw. `implied` edges never reach here — `_partition_parent_edges`
    drops them precisely because they write nothing at all.
    """
  if edge.mode == "conditional":
    return tuple(c for c in edge.child_cols if c not in edge.overlap)
  return edge.child_cols


def _side_input_pools(side_input_edges: list[tuple[int, FkEdgeSpec, Any]],
                      prefix: str):
  """The ADR 0030/0031 merged parent-key side input for a table's
    ``side_input``-mode edges (unchanged path; ``fk_side=None`` when
    there are none)."""
  if not side_input_edges:
    return None
  edge_pools = [
      _edge_key_pools(parent, edge, f"{prefix}edge{j}/")
      for j, edge, parent in side_input_edges
  ]
  if len(edge_pools) == 1:
    merged = edge_pools[0]
  else:
    merged = (
        tuple(edge_pools)
        | f"{prefix}FkEdgeFlatten" >> beam.Flatten()
        | f"{prefix}FkMerge" >> beam.CombineGlobally(
            lambda payloads: [edge for p in payloads for edge in p]))
  return beam.pvalue.AsSingleton(merged)


def _route_parent_edges(spec: TableSpec, valid_by_landing: dict[str, Any],
                        prefix: str) -> tuple[Any, Any, Any, str]:
  """``(fk_side, requests, planned, driving parent)`` for one table (ADR
    0036/0037); the last two are None and "" for a table no parent drives
    (`_driven_requests`). The three
    paths are independent, and a STAR-schema child takes two of them at
    once: a fanout edge supplies the request stream (with its conditional
    edges' candidates already joined on), while independent edges keep
    the ADR 0030/0031 sampled-key-pool side input — which is also what
    wires `_fk_integrity_stage`'s gate, correctly, over exactly the edges
    that are not integral by construction.

    ADR 0036 D1 forbade the combination because a side-input edge sharing
    columns with the driving edge would be overwritten; that shape is
    `conditional` now, so what is left on the side-input path is disjoint
    from the driving key by construction (design §5)."""
  fanout_edge, side_input_edges, conditional_edges = _partition_parent_edges(
      spec, valid_by_landing)
  fanout_payload = spec.config.fanout
  if fanout_edge is not None and fanout_payload is None:
    raise ValueError(f"{spec.config.landing_table}: a fanout-mode parent "
                     f"edge needs PipelineConfig.fanout set (ADR 0036)")
  fk_side = _side_input_pools(side_input_edges, prefix)
  if fanout_edge is None or fanout_payload is None:
    return fk_side, None, None, ""
  edge, parent = fanout_edge
  requests, planned = _driven_requests(
      parent,
      edge,
      prefix,
      fanout_payload,
      conditional=tuple(conditional_edges),
      run_id=spec.config.run_id,
  )
  return fk_side, requests, planned, edge.parent_landing


def _adapter_gate(p: beam.Pipeline,
                  specs: Sequence[TableSpec],
                  telemetry: Telemetry | None = None):
  """Every table's fit branch as ONE PCollection of fit rows, or None when
    no table has one (ADR 0054). Each branch keeps its table's label; the
    Flatten is not a shuffle. Every table of the job waits on it, a table
    with no adapter of its own included: its free-text ladder would start
    the model server beside a fit.

    With ``telemetry``, every branch's `adapter_fits` row is built off it
    and all of them are loaded in one job (ADR 0056): a table's update rate
    is why a relational job writes each shared table once (ADR 0045 D9)."""
  branches = []
  fit_telemetry = []
  for spec in specs:
    if spec.adapter_fit is None:
      continue
    prefix = f"{spec.config.landing_table.rsplit('.', 1)[-1]}/"
    branch = adapter_branch(p, spec.config, spec.reference_rows,
                            spec.adapter_fit, prefix)
    branches.append(branch)
    rows = _adapter_fit_telemetry(branch, spec.config, spec.adapter_fit,
                                  telemetry, prefix)
    if rows is not None:
      fit_telemetry.append(rows)
  if fit_telemetry and telemetry is not None:
    rows = fit_telemetry[0] if len(fit_telemetry) == 1 else (
        fit_telemetry | "AdapterFitRows" >> beam.Flatten())
    write_telemetry(rows, telemetry.adapter_fits, ADAPTER_FITS_TABLE,
                    "AdapterFitRows")
  if not branches:
    return None
  if len(branches) == 1:
    return branches[0]
  return branches | "AdapterFits" >> beam.Flatten()


def build_relational_pipeline(
    p: beam.Pipeline,
    specs: list[TableSpec],
    skipped: Sequence[SkippedTable] = (),
    *,
    record: LaunchRecord | None = None,
    telemetry: Telemetry | None = None) -> dict[str, dict[str, Any]]:
  """N tables, ONE pipeline (ADR 0030): each table's full subgraph
    (pools, RAG, generation, validation, DLQ, gate) label-namespaced by
    its landing table name; a child's FK columns take the parent's
    landed keys as an in-DAG side input, which is also the runner-level
    ordering barrier — children never generate before parents. One
    worker fleet, one vLLM ignition, serves every table.

    ``specs`` must arrive parents-first (`plan_launch` order). Each
    ``skipped`` table gets its prebuilt row written, with ``record``.

    The RAG chunks, the DLQ and the validation_runs rows are written once
    per sink: the tables handed the SAME sink object (the launcher shares
    one per destination table, `run_pipeline._share_sinks`) are flattened
    into one write, so a batch of ten tables fires one load job into each
    shared table instead of ten — BigQuery allows about five table updates
    per ten seconds per table, and the 2026-11-03 batches whose ten
    `rag_chunks` loads landed inside fifteen seconds failed on
    `rateLimitExceeded` (ADR 0045 D9). Each row still carries its own
    table and run id; each table's pool trigger still waits on its own
    chunks (ADR 0034 D8); each table's BLOCKER gate waits on the shared
    write's load jobs. A table alone on its sink keeps its own labelled
    write, as before.
    Returns
    {landing_table: build_pipeline result}."""
  valid_by_landing: dict[str, Any] = {}
  results: dict[str, dict[str, Any]] = {}
  writes = _SharedWrites()
  adapter_gate = _adapter_gate(p, specs, telemetry)
  serving_rows = []
  for spec in specs:
    name = spec.config.landing_table.rsplit(".", 1)[-1]
    prefix = f"{name}/"
    side, requests, planned, driving = _route_parent_edges(
        spec, valid_by_landing, prefix)
    # Named only for a table with an adapter: its generation is the one
    # that asks the model on every batch (ADR 0056).
    telemetry_kwargs: dict[str, Any] = ({
        "telemetry": telemetry
    } if telemetry is not None and spec.adapter_fit is not None else {})
    result = build_pipeline(
        p,
        reference_rows=spec.reference_rows,
        config=spec.config,
        landing_sink=spec.landing_sink,
        dlq_sink=spec.dlq_sink,
        validation_runs_sink=spec.validation_runs_sink,
        rag_chunks_sink=spec.rag_chunks_sink,
        freetext_pools_store=spec.freetext_pools_store,
        source_value_store=spec.source_value_store,
        label_prefix=prefix,
        fk_side=side,
        requests=requests,
        defer_shared_writes=True,
        adapter_gate=adapter_gate,
        planned=planned,
        parent_run=results.get(driving, {}).get("validation_run"),
        **telemetry_kwargs,
    )
    results[spec.config.landing_table] = result
    valid_by_landing[spec.config.landing_table] = result["valid"]
    if result.get("serving_telemetry") is not None:
      serving_rows.append(result["serving_telemetry"])
    if spec.rag_chunks_sink is not None:
      writes.add(_RAG_CHUNKS, spec.rag_chunks_sink,
                 _Write(result["rag_chunks"], f"{prefix}WriteRagChunks"))
    writes.add(_DLQ, spec.dlq_sink, _Write(result["dlq"], f"{prefix}WriteDLQ"))
    if spec.validation_runs_sink is not None:
      writes.add(
          _VALIDATION_RUNS, spec.validation_runs_sink,
          _Write(result["validation_run"], f"{prefix}WriteValidationRun",
                 (spec.config, prefix)))
  for s in skipped:
    name = s.landing_table.rsplit(".", 1)[-1]
    writes.add(
        _VALIDATION_RUNS, s.validation_runs_sink,
        _Write(
            skipped_validation_rows(p, s, record=record),
            f"{name}/WriteSkippedValidationRun"))
  writes.apply()
  if serving_rows and telemetry is not None:
    # Every table's rows in one load job, as the fit rows are (ADR 0056).
    rows = serving_rows[0] if len(serving_rows) == 1 else (
        serving_rows | "ServingTelemetryRows" >> beam.Flatten())
    write_telemetry(rows, telemetry.serving_telemetry, SERVING_TELEMETRY_TABLE,
                    "ServingTelemetryRows")
  return results


def write_skipped_validation_run(p: beam.Pipeline, skipped: SkippedTable, *,
                                 record: LaunchRecord | None) -> None:
  """Write a skipped table's prebuilt `FAILED_PREFLIGHT` row, with the
    launch record's columns and the worker fields when ``record`` is given."""
  name = skipped.landing_table.rsplit(".", 1)[-1]
  _ = (
      skipped_validation_rows(p, skipped, record=record)
      | f"{name}/WriteSkippedValidationRun" >> skipped.validation_runs_sink)


def skipped_validation_rows(p: beam.Pipeline, skipped: SkippedTable, *,
                            record: LaunchRecord | None):
  """A skipped table's one `FAILED_PREFLIGHT` row, unwritten."""
  name = skipped.landing_table.rsplit(".", 1)[-1]
  return (p
          | f"{name}/SkippedSeed" >> beam.Create([None])
          | f"{name}/BuildSkippedValidationRun" >> beam.ParDo(
              _BuildValidationRunDoFn(record=record, prebuilt_row=skipped.row)))


# The writes a relational job's tables share, and the labels a shared one
# takes (`_SharedWrites`): one Flatten, one write.
_RAG_CHUNKS = ("RagChunks", "WriteRagChunks")
_DLQ = ("DLQ", "WriteDLQ")
_VALIDATION_RUNS = ("ValidationRuns", "WriteValidationRun")


@dataclass(frozen=True)
class _Write:
  """One table's rows for a shared sink: the PCollection, the label its
    write takes when the table is alone on the sink, and, for a
    validation_runs row, the (config, label prefix) of its BLOCKER gate."""

  rows: Any
  label: str
  gate: tuple[PipelineConfig, str] | None = None


class _SharedWrites:
  """The shared writes of `build_relational_pipeline`, grouped by sink
    object, in the order the tables added them."""

  def __init__(self) -> None:
    self._groups: dict[tuple[tuple[str, str], int], tuple[Any,
                                                          list[_Write]]] = {}

  def add(self, kind: tuple[str, str], sink: beam.PTransform,
          write: _Write) -> None:
    self._groups.setdefault((kind, id(sink)), (sink, []))[1].append(write)

  def apply(self) -> None:
    """Apply every write: a sink with one table writes under that table's
      label (the graph of before); a sink several tables share writes once,
      over a Flatten, under the kind's label (numbered from the second
      such sink of a kind). Then each validation_runs row's gate."""
    shared: dict[tuple[str, str], int] = {}
    for (kind, _), (sink, writes) in self._groups.items():
      if len(writes) == 1:
        written = writes[0].rows | writes[0].label >> sink
      else:
        shared[kind] = shared.get(kind, 0) + 1
        number = "" if shared[kind] == 1 else str(shared[kind])
        flatten, label = kind
        written = (
            tuple(w.rows for w in writes)
            | f"{flatten}{number}/Flatten" >> beam.Flatten()
            | f"{label}{number}" >> sink)
      for w in writes:
        if w.gate is not None:
          _blocker_gate(w.rows, written, *w.gate)


def _population_branch(
    p: beam.Pipeline,
    config: PipelineConfig,
    reference_rows: list[dict],
    digest: str,
    *,
    label_prefix: str,
):
  """The rag_chunks population branch (WS2 §4b.1): reference rows and
    distinct free-text values → chunks → a BOUNDED embed fan-out
    (ADR 0034 D8). Returns the embedded-chunks PCollection; the caller
    writes it and lets the pool trigger wait on it."""
  # Population is scoped to what its consumers can read (ADR 0019):
  # row_doc chunks cover EXACTLY the engine's read prefix
  # (`_vectors_from_store` is all-or-nothing over
  # rows[:rag_row_docs_limit]) — the 2026-07-25 06:18 run embedded all
  # 10k rows and 90 % could never be read back. free_text_col chunks
  # dedupe to distinct (column, value), computed driver-side
  # (reference_rows is already in memory here); Beam still fans the
  # embed itself out below. A top-up (`rag_present_row_digests` set)
  # chunks only the prefix rows the store lacks, and no values.
  present = config.rag_present_row_digests
  prefix = [
      row for row in reference_rows[:config.rag_row_docs_limit]
      if present is None or compute_row_digest(row) not in present
  ]
  distinct_values: dict[str, list[str]] = {}
  if present is None:
    free_text_columns = _rag_free_text_columns(config.table_schema,
                                               reference_rows,
                                               config.generator_config)
    distinct_values = distinct_free_text_values(
        reference_rows,
        free_text_columns,
        cap=config.generator_config.rag.max_free_text_values_per_column)
  row_doc_chunks = (
      p
      | f"{label_prefix}RagReferenceRows" >> beam.Create(prefix)
      | f"{label_prefix}RagChunkRows" >> beam.ParDo(
          ChunkReferenceRowsDoFn(
              source_fqn=config.table_schema.fqn,
              reference_digest=digest,
              column_order=[c.name for c in config.table_schema.columns],
              free_text_columns=[],  # value chunks come deduped below
              pk_columns=list(config.pk_columns),
              embedder_id=config.embedder_id,
              embedder_version=config.embedder_version,
          )))
  value_chunks = (
      p
      | f"{label_prefix}RagDistinctValues" >> beam.Create(
          [(c, v) for c, vals in distinct_values.items() for v in vals])
      | f"{label_prefix}RagValueChunks" >> beam.MapTuple(
          functools.partial(
              chunk_free_text_value,
              source_fqn=config.table_schema.fqn,
              reference_digest=digest,
              embedder_id=config.embedder_id,
              embedder_version=config.embedder_version,
          )))
  shards = max(1, int(config.rag_embed_shards))
  chunks = (
      (row_doc_chunks, value_chunks)
      | f"{label_prefix}RagAllChunks" >> beam.Flatten()
      # BOUNDED fan-out (ADR 0034 D8): `rag_embed_shards` keyed
      # groups ⇒ at most that many concurrent embedders, whatever
      # the SDK topology. The unbounded Reshuffle put one embedder
      # in every SDK process — eight CUDA contexts per worker under
      # `multi` — beside the vLLM spawn.
      | f"{label_prefix}RagShard" >> beam.Map(lambda c, k=shards:
                                              (_rag_shard_key(c, k), c))
      | f"{label_prefix}RagShardGroup" >> beam.GroupByKey()
      | f"{label_prefix}RagShardValues" >> beam.FlatMap(lambda kv: kv[1])
      | f"{label_prefix}RagBatchChunks" >> beam.BatchElements(
          min_batch_size=32, max_batch_size=256)
      | f"{label_prefix}RagEmbedChunks" >> beam.ParDo(
          EmbedChunksDoFn(
              config.embedder_uri,
              device=config.rag_embed_device,
              max_length=config.generator_config.rag.bge_max_length,
              min_free_vram=config.generator_config.rag.embedder_min_free_vram))
  )
  return chunks


def _rag_shard_key(chunk, shards: int) -> int:
  """Deterministic shard for one chunk — ``shards`` keyed groups bound
    the population's embedder concurrency (ADR 0034 D8)."""
  digest = hashlib.blake2b(
      str(chunk.chunk_id).encode("utf-8"), digest_size=4).digest()
  return int.from_bytes(digest, "big") % max(1, int(shards))


def _rag_free_text_columns(table_schema: TableSchema,
                           reference_rows: list[dict],
                           generator_config: GeneratorConfig) -> list[str]:
  """Columns that get `free_text_col` chunks — B.1's own FREE_TEXT
    classification, minus identifier-shaped ones (retrieval-worthy prose,
    not per-row IDs)."""
  from sdfb_core.engines.b1_rag.profile import ColumnKind, profile_columns

  profiles = profile_columns(
      table_schema, reference_rows, config=generator_config)
  return [
      p.name
      for p in profiles.values()
      if p.kind is ColumnKind.FREE_TEXT and p.identifier_shape is None
  ]


def _gate_inputs(uniq: dict,
                 dlq_raw,
                 uniqueness_mode: str,
                 label_prefix: str = ""):
  """`(valid_count, dlq_by_rule)` singletons for the BLOCKER gate.

    `build_run_summary` computes ``total = valid_count + dlq_count``. In
    STREAMING mode duplicates land instead of diverting, so counting landed
    rows would push `total` above the rows actually generated and quietly
    dilute the blocker ratio — a silently weaker gate. `EnforceUniqueness`
    publishes `distinct_count` for exactly this reason: distinct + excess is
    the number of rows generated, so the arithmetic is identical in both
    modes.

    The same reasoning reaches the EXCLUDED rules (ADR 0038 fix H1): a
    rule dropped from the gate's numerator leaves its denominator too
    (`validation.summary.gate_total`), or every other blocker rule on
    that table would be divided by the duplicates the table is supposed
    to land.
    """
  if uniqueness_mode == "streaming":
    valid_count = uniq["distinct_count"]
  else:
    valid_count = (
        uniq["unique"]
        | f"{label_prefix}CountValid" >> beam.combiners.Count.Globally())
  dlq_by_rule = ((
      dlq_raw
      | f"{label_prefix}DlqRulePairs" >> beam.Map(_dlq_rule_weight),
      # Streaming reports duplicates as measured counts rather than
      # diverted envelopes; the gate folds them identically.
      uniq["rule_counts"],
  )
                 | f"{label_prefix}AllRulePairs" >> beam.Flatten()
                 | f"{label_prefix}DlqRuleCounts" >> beam.CombinePerKey(sum)
                 | f"{label_prefix}DlqRuleDict" >> beam.combiners.ToDict())
  return valid_count, dlq_by_rule


def _dlq_rule_weight(envelope: dict) -> tuple[str, int]:
  """Map a DLQ envelope to a ``(rule_id, weight)`` pair for the BLOCKER
    gate's per-rule counts.

    Every rule counts 1 envelope = 1 lost row, EXCEPT the two whose
    envelope stands for a whole KEY BATCH or a whole KEY, both carrying
    their lost-row count in ``raw_request["n"]``:

    - ``engine_failure`` — one crashed batch request (`raw_request` is the
      batch dict ``{"batch_id": ..., "n": ...}``; `GenerateRecordsDoFn`'s
      ``failed`` tagged output).
    - ``fk.unmatched`` (ADR 0037 §4 ruling B) — one DRIVING KEY dropped
      for having no conditional candidate, weighted by the rows that key
      was expected to produce (`n / len(keys)`).

    Without the weight a half-failed run scores a misleadingly low
    observed_blocker_ratio and wrongly PASSES. Module-level (not a
    lambda) to stay picklable for the Dataflow worker harness.
    """
  rule_id = envelope.get("rule_id", "unknown")
  if rule_id in ("engine_failure", "fk.unmatched"):
    try:
      return (rule_id, max(1, int(envelope.get("raw_request", {}).get("n", 1))))
    except (TypeError, ValueError):
      return (rule_id, 1)
  return (rule_id, 1)


# A table whose valid rows fall below this share of its request logs
# `row_projection_shortfall` (2026-11-13). A WARNING, never a gate: the
# corp TABLE_D shape landed 12.6% of a 713M request under PASSED, and
# nothing compared `valid_count` against `num_rows_requested`.
ROW_SHORTFALL_TOLERANCE = 0.9


def _log_row_shortfall(summary,
                       *,
                       tolerance: float,
                       rows_planned: int | None = None) -> None:
  """`row_projection_shortfall` when the table's valid rows are under
    ``tolerance`` of what it was to land (ADR 0039), whatever the BLOCKER
    gate said.

    What it was to land is ``rows_planned`` for a driven child, the rows
    its parent keys were drawn for (`fk_fanout_planned`), and the launch's
    request otherwise. Held to the request, a child whose edge has a long
    tail read as 24 % landed when every row it was drawn for had landed:
    the request is keys times the MEAN fan-out, and the mean is carried by
    keys a draw rarely holds (2026-12-17)."""
  requested = summary.num_rows_requested
  planned = requested if rows_planned is None else rows_planned
  if planned <= 0:
    return
  ratio = summary.valid_count / planned
  if ratio >= tolerance:
    return
  log_milestone(
      "row_projection_shortfall",
      level=logging.WARNING,
      table=summary.landing_table,
      requested=requested,
      planned=planned,
      valid_count=summary.valid_count,
      dlq_count=summary.dlq_count,
      ratio=round(ratio, 4),
      tolerance=tolerance,
      status=summary.status,
      note="the table landed materially fewer valid rows than it was to "
      "land (planned: the rows its parent keys were drawn for when a "
      "parent drives it, the launch's request otherwise). A table that "
      f"lands none is {STATUS_FAILED_NO_ROWS}; short of that the status "
      "is unchanged (this is not a gate). Read dlq_by_rule for the rows "
      "that diverted and the table's generation milestones for the rows "
      "its engine did not produce",
  )


def _build_validation_run_row(
    unused_seed,
    *,
    valid_count: int,
    dlq_by_rule: dict[str, int],
    thresholds: Thresholds,
    run_id: str,
    reference_digest: str,
    num_rows: int,
    reference_table: str,
    landing_table: str,
    engine: str,
    model_uri: str,
    excluded_blocker_rules: tuple[str, ...] = (),
    source_repeat_share: float | None = None,
    repeat_share_tolerance: float,
    write_status_reason: bool = True,
    rows_planned: int | None = None,
    empty_parent: str = "",
) -> dict:
  """Driver of the single validation_runs row (side inputs are singletons).

    ADR 0038: an ADJUSTED table arrives with ``excluded_blocker_rules``
    (its `pk.duplicate`, which is now expected) and the SOURCE repeat
    share it must reproduce. The comparison is logged as well as
    written — the summary row is the audit trail, the milestone is what
    an operator greps while the job is still running.
    """
  summary = build_run_summary(
      run_id=run_id,
      reference_digest=reference_digest,
      valid_count=valid_count,
      dlq_by_rule=dlq_by_rule,
      thresholds=thresholds,
      num_rows_requested=num_rows,
      reference_table=reference_table,
      landing_table=landing_table,
      engine=engine,
      model_uri=model_uri,
      excluded_blocker_rules=excluded_blocker_rules,
      source_repeat_share=source_repeat_share,
      repeat_share_tolerance=repeat_share_tolerance,
      rows_planned=rows_planned,
      empty_parent=empty_parent,
  )
  if summary.source_repeat_share is not None:
    log_milestone(
        "model_adjustment_repeat_share",
        # A WARNING is for a copy that MISSED its source, or for a
        # pair that produced no landing reading at all. Fix J makes
        # the two shares describe the same columns in every case, so
        # a delta outside tolerance is always evidence.
        level=(logging.INFO if summary.repeat_share_within_tolerance is True
               else logging.WARNING),
        table=landing_table,
        source=round(summary.source_repeat_share, 4),
        landing=(round(summary.landing_repeat_share, 4)
                 if summary.landing_repeat_share is not None else ""),
        delta=(round(summary.repeat_share_delta, 4)
               if summary.repeat_share_delta is not None else ""),
        tolerance=repeat_share_tolerance,
        within_tolerance=summary.repeat_share_within_tolerance,
        excluded_blocker_rules=summary.excluded_blocker_rules,
    )
  _log_row_shortfall(
      summary, tolerance=ROW_SHORTFALL_TOLERANCE, rows_planned=rows_planned)
  if summary.status == STATUS_FAILED_NO_ROWS:
    log_milestone(
        "table_landed_no_rows",
        level=logging.ERROR,
        table=landing_table,
        requested=num_rows,
        planned=num_rows if rows_planned is None else rows_planned,
        dlq_count=summary.dlq_count,
        reason=summary.status_reason,
    )
  return summary.to_bq_row(with_status_reason=write_status_reason)


def _empty_parent(parent_run: dict | None) -> str:
  """The driving parent's landing table when it failed with no valid row,
    else "". A parent that passed with none had none to land, and neither
    has its child."""
  if (not parent_run or parent_run.get("status") == STATUS_PASSED or
      parent_run.get("valid_count")):
    return ""
  return str(parent_run.get("landing_table") or "its driving parent")


class _BuildValidationRunDoFn(beam.DoFn):
  """The table's one `validation_runs` row and, with a launch record, the
    generation record's fourteen columns (ADR 0044).

    `setup()` runs once per DoFn instance on a worker: it reads the
    Dataflow job id from the GCE metadata server — only when the launcher
    ran on Dataflow — and this worker's generator version, and warns once
    when that version is not the launcher's (the rows are the worker's
    code's, so the row records the worker's)."""

  def __init__(self,
               *,
               record: LaunchRecord | None,
               row_kwargs: dict[str, Any] | None = None,
               prebuilt_row: dict | None = None):
    super().__init__()
    if (row_kwargs is None) == (prebuilt_row is None):
      raise ValueError("give exactly one of row_kwargs and prebuilt_row")
    self._record = record
    self._row_kwargs = row_kwargs
    self._prebuilt_row = prebuilt_row
    self._worker: dict[str, Any] = {}

  def setup(self):
    if self._record is None:
      return
    job_id, source = (
        read_job_id() if self._record.read_job_id else (None, "not_dataflow"))
    worker_version = generator_version()
    log_milestone(
        "generation_record_job_id", job_id=job_id or "", source=source)
    if worker_version != self._record.launcher_version:
      log_milestone(
          "generator_version_mismatch",
          level=logging.WARNING,
          launcher=self._record.launcher_version,
          worker=worker_version,
      )
    self._worker = {"job_id": job_id, "generator_version": worker_version}

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self,
              unused_seed,
              valid_count=None,
              dlq_by_rule=None,
              planned=None,
              parent_run=None):
    if self._prebuilt_row is not None:
      row = dict(self._prebuilt_row)
    else:
      row = _build_validation_run_row(
          unused_seed,
          valid_count=valid_count,
          dlq_by_rule=dlq_by_rule,
          # `_FanoutStats`: (keys, keys with no child, rows, most on a key).
          rows_planned=None if planned is None else int(planned[2]),
          empty_parent=_empty_parent(parent_run),
          **self._row_kwargs)
    if self._record is not None:
      row.update(self._record.columns)
      row.update(self._worker)
    yield row


class _BlockerGateDoFn(beam.DoFn):
  """Fails the Dataflow job when the run summary tripped the BLOCKER gate,
    or its table landed none of the rows it was to land (`FAILED_NO_ROWS`).

    With ``fail_job=False`` (a whole-model batch) it logs
    ``blocker_gate_recorded`` and yields instead.

    ``wait_on_write`` is an optional ``AsIter`` side input over the
    upstream sink's FILE_LOADS ``destination_load_jobid_pairs`` (see
    `build_pipeline`). It is never read in the body — its only purpose is
    the Dataflow-graph ordering edge it creates, forcing this DoFn's stage
    to run after the load jobs commit. Without it, a tripped gate tears
    the job down concurrently with (and can race ahead of) the
    `validation_runs` FILE_LOADS write, so a FAILED run's own summary row
    never lands — exactly what happened on the 2026-07-20 b2 E2E run,
    which left zero trace in `synthetic_data_quality.validation_runs`.
    """

  def __init__(self, *, fail_job: bool = True):
    super().__init__()
    self._fail_job = fail_job

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, row: dict, wait_on_write=None):  # pylint: disable=unused-argument
    status = row.get("status")
    if status in GATE_FAILED_STATUSES and not self._fail_job:
      log_milestone(
          "blocker_gate_recorded",
          level=logging.ERROR,
          table=(row.get("landing_table") or "").rsplit(".", 1)[-1],
          run_id=row.get("run_id"),
          status=status,
          blocker_count=row.get("blocker_count"),
          observed=row.get("observed_blocker_ratio"),
          gate=row.get("blocker_failure_ratio"),
      )
    elif status == STATUS_FAILED_BLOCKER:
      raise BlockerThresholdExceeded(
          f"run_id={row.get('run_id')} blocker_count={row.get('blocker_count')} "
          f"observed={row.get('observed_blocker_ratio')} > "
          f"gate={row.get('blocker_failure_ratio')} (env={row.get('env')})")
    elif status == STATUS_FAILED_NO_ROWS:
      raise TableLandedNoRows(
          f"run_id={row.get('run_id')} table={row.get('landing_table')} "
          f"{row.get('status_reason') or 'landed none of its rows'}")
    yield row
