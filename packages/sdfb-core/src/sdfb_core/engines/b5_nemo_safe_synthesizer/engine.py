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
"""``B5NemoSafeSynthesizerEngine`` — a base model fine-tuned on the table with
NVIDIA NeMo Safe Synthesizer writes the rows (ADR 0054).

The engine never trains. A fit stage ahead of generation fine-tunes a LoRA
adapter once per table and leaves it, with a manifest, in the adapter store;
the model server is started with that adapter; this engine samples from it:

  setup(model_client, ctx):       # once per worker process and table
      everything `B2LibraryEngine.setup` does (profiles, FK key pools,
      candidate keys, a driven child's recipe)
      plan the fit of this table (`artifact.plan_fit`): the columns the
      model writes and the key its adapter is stored under
      read that adapter's manifest; a table whose fit failed has none
  generate_batch(n, cfg) / generate_for_keys(keys, cfg):
      b2_library generates the rows: keys, FK tuples, a driven child's
      fan-out, constants, and the columns left to it
      the manifest's prompt is sent to the model server once per seed; each
      completion is a few JSON records, parsed and checked (`parse.py`); a
      refused record is drawn again within a bound
      the model's values replace b2_library's on the columns it writes; a
      row the model has no record for is NOT emitted: the batch is short
  teardown():                     # release b2_library's state

An opt-in exception to ADR 0013, which keeps the bulk rows of the default
engines away from per-row decoding.

PURE sdfb-core: no torch, no NeMo, no Beam. The fit runs in its own
environment (`packages/sdfb-nemo`); this module reads what it wrote.

Design: docs/DESIGN.md §2 Engines; §7 Validation and the dead-letter queue
(ADR 0013, 0054, 0056).
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import random
import threading
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from sdfb_core.contracts import GeneratedRecord
from sdfb_core.engines.b2_library.engine import B2LibraryEngine
from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import (
    AdapterManifest,
    FitPlan,
    ManifestSource,
    adapter_name_of,
    plan_fit,
    store_path_of,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.frame import (
    MIN_ROWS,
    ModelColumn,
    outside_columns,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.parse import (
    NO_RECORD,
    ColumnCheck,
    Refused,
    column_checks,
    parse_completion,
    record_schema,
    refusal,
    refusal_detail,
    utc_instants,
    whole_numbers,
)
from sdfb_core.engines.base import (
    FINISH_ERROR,
    GenerationConfig,
    GenerationContext,
    ModelClient,
    TextCompletionClient,
)
from sdfb_core.observability import log_milestone
from sdfb_core.telemetry import top_reasons

ENGINE_NAME = "b5_nemo_safe_synthesizer"

# Refused records are drawn again, but one request never draws more than
# this many records per row it was asked for.
_MAX_DRAWS_PER_ROW = 4
# The valid share a redraw is sized for is never assumed below this.
_MIN_VALID_SHARE = 0.25
RECORD_MODEL = "record_model"
# `nemo.record_guide`: each completion held to one record's JSON Schema.
RECORD_GUIDE_SCHEMA = "schema"
# What the model server of a guided launch is started with (ADR 0054 D15;
# the launch adds it to the server's flags, `sdfb_beam.nemo.launch`). vLLM
# reads both settings when it starts and from nowhere else: the same two
# words sent with a request are ignored (0.26, 0.30 and 0.34 alike). Left at
# its defaults a server lets a record hold any whitespace and stops a
# bounded number at six decimals, and the adapter was taught up to ten
# (pandas' `to_json`): after the sixth the model can only write a comma it
# never saw there, or whitespace, and it wrote whitespace until its tokens
# ran out on 22 % of one table's sequences (2026-12-17). `guidance` with no
# whitespace writes the compact form the adapter was taught, and a number
# of any length inside its range, on all three releases; `xgrammar` with no
# whitespace puts a space after every comma and colon before 0.34.
GUIDE_SERVER_FLAG = "structured-outputs-config"
GUIDE_SERVER_CONFIG = '{"backend":"guidance","disable_any_whitespace":true}'
# A guided record's token budget, over the longest record the fit saw.
_GUIDED_TOKEN_MARGIN = 1.25
# A reason of the sampling loop's own: a completion request that failed.
REQUEST_ERROR = "request_error"
# A table is said to have a poor adapter, once, when fewer records than the
# share a redraw is sized for were accepted of at least this many drawn.
# When none at all was, this process asks the adapter for no more rows.
_POOR_AFTER_DRAWN = 200
# `prompt_debug`: samples of what was refused, this many per kind of reason,
# table and worker process. `redacted` shows their shape, `full` their text.
_SAMPLES_PER_REASON = 3
_SAMPLE_BEFORE = 100
_SAMPLE_AFTER = 40
_DEBUG_OFF = "off"
_DEBUG_FULL = "full"
# How many JSON errors, and columns a record broke at, one milestone names.
_TOP = 3


class AdapterUnavailableError(RuntimeError):
  """This table has no adapter to sample from: its fit failed, never ran,
    or the model client cannot continue a prompt."""


class B5NemoSafeSynthesizerEngine(B2LibraryEngine):
  """b2_library for the keys and what a model should not write; a base
    model with this table's LoRA adapter for the rest of each row.

    Subclasses `B2LibraryEngine` on its NumPy backend, so every column the
    model does not write is generated by b2_library's own code.
    """

  name = ENGINE_NAME
  # The reference rows below which a table has no model: NeMo's own minimum
  # (`frame.MIN_ROWS`). A class attribute so a test can fit two rows.
  min_rows = MIN_ROWS

  def __init__(self) -> None:
    super().__init__(use_sdgx=False)
    self._plan: FitPlan | None = None
    self._manifest: AdapterManifest | None = None
    # The columns a completion names (the adapter's), their checks, and
    # those of them whose values this engine puts into a row.
    self._names: tuple[str, ...] = ()
    self._checks: list[ColumnCheck] = []
    # The manifest's columns this engine knows, the ones it checks.
    self._known: tuple[ModelColumn, ...] = ()
    # The record's JSON Schema when `nemo.record_guide` is `schema`, and the
    # token budget of one guided record.
    self._guide: dict[str, object] | None = None
    self._guided_tokens = 0
    self._columns: tuple[ModelColumn, ...] = ()
    self._client: TextCompletionClient | None = None
    self._served = ""
    self._key = ""
    # (sequences, records drawn, records valid) over this table's batches.
    self._tally: tuple[int, int, int] = (0, 0, 0)
    # What `drain_sampling` hands the job's telemetry (ADR 0056): the
    # counts of the batches since it was last asked.
    self._drawn = _Drawn()
    self._plan_ready = False
    # Samples of refused text already logged, per kind of reason, and
    # whether this table's poor adapter has been said.
    self._sampled: Counter[str] = Counter()
    self._poor_said = False
    # Nothing this adapter wrote was accepted: it is asked for no more.
    self._silent = False

  # -- lifecycle ----------------------------------------------------------

  def setup(self, model_client: ModelClient, ctx: GenerationContext) -> None:
    if self._fitted:
      return  # idempotent
    super().setup(model_client, ctx)
    if ctx.pool_branch:
      # A pool-build DoFn sets an engine up to collect free-text pools and
      # never generates a row with it.
      return
    try:
      self._bind_adapter(model_client, ctx)
      self._plan_ready = True
      self._log_generation_plan(ctx)
    except BaseException:
      self.teardown()
      raise

  def teardown(self) -> None:
    self._plan = None
    self._manifest = None
    self._names = ()
    self._checks = []
    self._known = ()
    self._guide = None
    self._guided_tokens = 0
    self._columns = ()
    self._client = None
    self._served = ""
    self._key = ""
    self._tally = (0, 0, 0)
    self._drawn = _Drawn()
    self._plan_ready = False
    self._sampled = Counter()
    self._poor_said = False
    self._silent = False
    super().teardown()

  def __getstate__(self) -> dict:
    # A model client holds a server process and an HTTP client: a copy of
    # the engine has to be set up again.
    state = super().__getstate__()
    state["_client"] = None
    state["_fitted"] = False
    state["_plan_ready"] = False
    return state

  def _backend_descriptor(self) -> str:
    return "nemo" if self._columns else "empirical"

  def _log_generation_plan(self, ctx: GenerationContext) -> None:
    # b2_library's setup logs the plan before the adapter is bound; it is
    # logged once the columns the model writes are known.
    if self._plan_ready:
      super()._log_generation_plan(ctx)

  # -- the adapter --------------------------------------------------------

  def _load_manifest(self, ctx: GenerationContext,
                     plan: FitPlan) -> AdapterManifest | None:
    """The manifest the fit stage left for ``plan``, or None."""
    store = cast(ManifestSource | None, ctx.adapter_store)
    if store is None:
      return None
    text = store.read_manifest(
        store_path_of(plan.spec.table, _key_of(ctx, plan)))
    if not text:
      return None
    return AdapterManifest.model_validate_json(text)

  def _bind_adapter(self, model_client: ModelClient,
                    ctx: GenerationContext) -> None:
    plan = plan_fit(ctx, self._profiles, min_rows=self.min_rows)
    self._plan = plan
    key = _key_of(ctx, plan)
    self._key = key
    self._served = adapter_name_of(plan.spec.table, key)
    if isinstance(model_client, TextCompletionClient):
      self._client = model_client
    manifest = self._load_manifest(ctx, plan) if plan.columns else None
    self._manifest = manifest
    table = ctx.table_schema.fqn
    if plan.left:
      log_milestone(
          "nemo_columns_left",
          table=table,
          count=len(plan.left),
          reasons=json.dumps(dict(plan.left), separators=(",", ":")),
          note="generated by b2_library, apart from the rows the model "
          "writes",
      )
    if not plan.columns:
      log_milestone("nemo_ready", table=table, key=key, columns=0)
      return
    if manifest is None or not manifest.fitted:
      log_milestone(
          "nemo_adapter_missing",
          level=logging.ERROR,
          table=table,
          key=key,
          adapter=self._served,
          reason=manifest.fit.reason
          if manifest is not None else "no manifest in the adapter store",
      )
      return
    # A completion names the manifest's columns, so those are what a record
    # is parsed against. A column the key machinery has claimed since the
    # plan is still parsed and checked, and never put into a row.
    by_name = {column.name: column for column in plan.columns}
    claimed = outside_columns(ctx)
    self._names = tuple(manifest.columns)
    known = [by_name[name] for name in self._names if name in by_name]
    self._known = tuple(known)
    self._checks = column_checks(known, self._profiles, ctx.landing_types)
    if ctx.generator_config.nemo.record_guide == RECORD_GUIDE_SCHEMA:
      self._guide = record_schema(self._checks)
      # One record's budget: the longest the fit saw and a margin, inside
      # the budget of a whole completion. A record cut short is drawn again.
      longest = manifest.fit.tokens_per_record_max or math.ceil(
          manifest.max_tokens / max(1, manifest.records_per_example))
      self._guided_tokens = min(manifest.max_tokens,
                                math.ceil(longest * _GUIDED_TOKEN_MARGIN) + 16)
    self._columns = tuple(c for c in known if c.name not in claimed)
    written = {column.name for column in self._columns}
    # No pool is built for a text column the model writes.
    self._free_text_cols = [
        name for name in self._free_text_cols if name not in written
    ]
    fit = manifest.fit
    log_milestone(
        "nemo_ready",
        table=table,
        key=key,
        adapter=self._served,
        columns=len(self._columns),
        model_columns=",".join(column.name for column in self._columns),
        records_per_example=manifest.records_per_example,
        max_tokens=manifest.max_tokens,
        fit_seconds=round(fit.seconds, 1),
        fit_records=fit.records,
        fit_steps=fit.optimizer_steps,
        fit_stopped_by=fit.stopped_by,
        loss_first=_rounded(fit.loss_first),
        loss_last=_rounded(fit.loss_last),
        device=fit.device,
        precision=fit.precision,
        guide=ctx.generator_config.nemo.record_guide,
        guided_tokens=self._guided_tokens or "",
    )

  # -- generation ---------------------------------------------------------

  def generate_batch(
      self,
      n: int,
      cfg: GenerationConfig,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._record_model is None:
      raise RuntimeError(
          "B5NemoSafeSynthesizerEngine.generate_batch called before "
          "setup() (or after teardown()).")
    yield from self._written(super().generate_batch(n, cfg), cfg)

  def generate_for_keys(
      self,
      keys: Sequence[tuple],
      cfg: GenerationConfig,
      matches: Mapping[str, Sequence[Sequence[Sequence]]] | None = None,
      spans: Sequence[Sequence[int]] | None = None,
  ) -> Iterator[GeneratedRecord]:
    if not self._fitted or self._record_model is None:
      raise RuntimeError(
          "B5NemoSafeSynthesizerEngine.generate_for_keys called before "
          "setup()")
    yield from self._written(
        super().generate_for_keys(keys, cfg, matches, spans), cfg)

  def _written(self, outer: Iterator[GeneratedRecord],
               cfg: GenerationConfig) -> Iterator[GeneratedRecord]:
    """b2_library's rows, with the model's values on the columns it
        writes. A row the model has no record for is not emitted."""
    assert self._plan is not None
    if not self._plan.columns:
      yield from outer  # nothing for the model: b2_library's rows as is
      return
    if not self._columns or self._manifest is None:
      raise AdapterUnavailableError(
          f"{ENGINE_NAME}: no adapter for {self._plan.spec.table} "
          f"(key {self._key}): its fit failed or did not run; "
          "see nemo_adapter_missing and the fit stage's nemo_fit entries")
    if self._client is None:
      raise AdapterUnavailableError(
          f"{ENGINE_NAME}: the model client cannot continue a prompt "
          "(serving.client_type must be vllm, vllm_local or fake)")
    assert self._record_model is not None
    seeds = random.Random(cfg.seed) if cfg.seed is not None else None
    size = max(1, int(cfg.batch_size or 1000))
    for chunk in itertools.batched(outer, size, strict=False):
      seed = seeds.getrandbits(63) if seeds is not None else None
      template = chunk[0].model_dump()
      refused = 0
      for record, values in zip(
          chunk, self._sample_rows(len(chunk), seed, template), strict=False):
        try:
          yield self._record_model.model_validate({
              **record.model_dump(),
              **values
          })
        except Exception:  # pylint: disable=broad-exception-caught
          refused += 1
      if refused:
        # Accepted beside the chunk's first row and refused beside its own:
        # counted, never emitted.
        log_milestone(
            "nemo_rows_refused",
            level=logging.WARNING,
            table=self._plan.spec.table,
            count=refused,
        )

  def _sample_rows(
      self,
      n: int,
      seed: int | None,
      template: Mapping[str, object],
  ) -> list[dict[str, object]]:
    """Up to ``n`` records of the columns this engine writes, each one
        checked and accepted by the record model beside ``template``'s
        other columns."""
    assert self._manifest is not None and self._client is not None
    assert self._ctx is not None and self._record_model is not None
    if self._silent:
      # Said once (`nemo_adapter_poor`): nothing it writes is accepted.
      return []
    manifest = self._manifest
    settings = self._ctx.generator_config.nemo
    written = [column.name for column in self._columns]
    rng = random.Random(seed)
    rows: list[dict[str, object]] = []
    reasons: Counter[str] = Counter()
    refused: list[Refused] = []
    drawn = valid = sequences = cut = 0
    # Held to the record's schema, a completion is one record; left to the
    # model, as many as a training example held.
    guide = self._guide
    per_sequence = 1.0 if guide else float(max(1, manifest.records_per_example))
    max_tokens = self._guided_tokens if guide else manifest.max_tokens
    most = math.ceil(n * _MAX_DRAWS_PER_ROW / per_sequence)
    # What earlier batches saw sizes this batch's first request, so one
    # request usually suffices and the server decodes it all together. The
    # rows do not depend on it: they are the first ``n`` valid records in
    # seed order, however the seeds were split into requests.
    seen_share, seen_per_sequence = self._seen()
    if seen_per_sequence and not guide:
      per_sequence = seen_per_sequence
    while len(rows) < n and sequences < most:
      share = max(valid / drawn if drawn else seen_share, _MIN_VALID_SHARE)
      if sequences and drawn and not guide:
        per_sequence = max(drawn / sequences, 1.0)
      ask = math.ceil((n - len(rows)) / (share * per_sequence))
      ask = max(1, min(ask, most - sequences))
      completions = self._client.complete_text(
          manifest.prompt,
          model=self._served,
          seeds=[rng.getrandbits(63) for _ in range(ask)],
          max_tokens=max_tokens,
          temperature=settings.row_temperature,
          top_p=manifest.top_p,
          repetition_penalty=manifest.repetition_penalty,
          max_in_flight=settings.sequences_per_request,
          json_schema=guide,
      )
      sequences += ask
      for completion in completions:
        if completion.finish_reason == FINISH_ERROR:
          # A request the server did not answer: no record, drawn again.
          reasons[REQUEST_ERROR] += 1
          continue
        is_cut = completion.finish_reason == "length"
        cut += is_cut
        records, why = parse_completion(
            completion.text, self._names, cut=is_cut, refused=refused)
        reasons.update(why)
        drawn += len(records) + sum(why.values())
        for parsed in records:
          record = utc_instants(whole_numbers(parsed, self._known), self._known)
          values = {name: record[name] for name in written}
          reason = refusal(record, self._checks) or self._refused_by_model(
              values, template)
          if reason is None:
            valid += 1
            rows.append(values)
          else:
            reasons[reason] += 1
            refused.append(_refused_value(reason, record, self._checks))
    rows = rows[:n]
    short = n - len(rows)
    self._note(_Drawn(n, sequences, drawn, valid, cut, short, reasons))
    log_milestone(
        "nemo_sampled",
        level=logging.WARNING if short else logging.INFO,
        table=self._ctx.table_schema.fqn,
        requested=n,
        sequences=sequences,
        cut=cut,
        drawn=drawn,
        valid=valid,
        rejected=sum(reasons.values()),
        short=short,
        guide=settings.record_guide,
        reasons=json.dumps(dict(reasons.most_common()), separators=(",", ":")),
        **_broken(refused),
    )
    self._log_samples(refused)
    self._say_if_poor()
    return rows

  def _log_samples(self, refused: Sequence[Refused]) -> None:
    """`nemo_refused_sample`: what a few refused stretches looked like,
        when the launch asks (`prompt_debug`): their shape under `redacted`
        (letters as `a`, digits as `9`, the JSON marks as written), their
        text under `full`. At most `_SAMPLES_PER_REASON` per kind of reason,
        table and worker process, so a launch's log stays what it was."""
    assert self._ctx is not None
    mode = self._ctx.prompt_debug
    if mode == _DEBUG_OFF:
      return
    for item in refused:
      kind = item.reason.split(":", 1)[0]
      # An empty completion has no text, and that is what there is to show.
      nothing_to_show = not item.text and kind != NO_RECORD
      if nothing_to_show or self._sampled[kind] >= _SAMPLES_PER_REASON:
        continue
      self._sampled[kind] += 1
      start = max(0, item.at - _SAMPLE_BEFORE)
      excerpt = item.text[start:item.at + _SAMPLE_AFTER]
      log_milestone(
          "nemo_refused_sample",
          level=logging.WARNING if mode == _DEBUG_FULL else logging.INFO,
          table=self._ctx.table_schema.fqn,
          reason=item.reason,
          # The JSON reader's message, or what is wrong with a value that
          # parsed: neither holds the value.
          error=item.error or item.detail,
          column=item.column,
          at=item.at,
          length=len(item.text),
          shown_from=start,
          mode=mode,
          # As JSON text, so a line break the model wrote, or left out,
          # shows as one.
          text=json.dumps(
              excerpt if mode == _DEBUG_FULL else _shape(excerpt),
              ensure_ascii=False),
      )

  def _say_if_poor(self) -> None:
    """`nemo_adapter_poor`, once a table and worker process: most of what
        this adapter writes is refused, so each row costs many draws and
        batches come out short. When nothing at all was accepted, this
        process asks it for no more rows (`sampling=stopped`): one adapter
        answered 8,000 requests with empty completions, which counted as
        nothing drawn, and nothing said so (2026-12-16). A request the
        server did not answer is not a record drawn, so a server that is
        away stops nothing."""
    sequences, drawn, valid = self._tally
    if (self._poor_said or drawn < _POOR_AFTER_DRAWN or
        valid >= drawn * _MIN_VALID_SHARE):
      return
    self._poor_said = True
    self._silent = valid == 0
    assert self._ctx is not None and self._manifest is not None
    fit = self._manifest.fit
    log_milestone(
        "nemo_adapter_poor",
        level=logging.ERROR,
        table=self._ctx.table_schema.fqn,
        adapter=self._served,
        sequences=sequences,
        drawn=drawn,
        valid=valid,
        valid_share=round(valid / drawn, 4),
        draws_per_row=round(drawn / valid, 1) if valid else None,
        fit_stopped_by=fit.stopped_by,
        fit_steps=fit.optimizer_steps,
        guide=self._ctx.generator_config.nemo.record_guide,
        sampling="stopped" if self._silent else "goes on",
        note=("nothing this adapter writes is accepted, so this process "
              "asks it for no more rows and the table lands none from here. "
              if self._silent else "fewer than one record in four is "
              "accepted. ") +
        "Read reasons, json_errors and broke_at on nemo_sampled for what "
        "breaks; a fit its cap cut (nemo_fit_cut) is the usual cause. "
        "nemo.record_guide=schema holds every record to its schema on the "
        "same adapter",
    )

  def drain_sampling(self) -> dict[str, object] | None:
    """The sampling counts of the batches since the last call, as columns
        of a `serving_telemetry` row (ADR 0056); None when no batch asked
        the model."""
    with _DRAWN_LOCK:
      drawn, self._drawn = self._drawn, _Drawn()
    if not drawn.requested:
      return None
    settings = self._ctx.generator_config.nemo if self._ctx else None
    return {
        "adapter_key": self._key or None,
        "adapter_name": self._served or None,
        "rows_requested": drawn.requested,
        "sequences": drawn.sequences,
        "rows_drawn": drawn.drawn,
        "rows_valid": drawn.valid,
        "rows_rejected": sum(drawn.reasons.values()),
        "rows_cut": drawn.cut,
        "rows_short": drawn.short,
        "rejection_reasons": top_reasons(drawn.reasons),
        "guide": settings.record_guide if settings is not None else None,
    }

  def _seen(self) -> tuple[float, float]:
    """The valid share and the records a sequence that earlier batches of
        this table saw: ``(1.0, 0.0)`` before any (0 = no estimate yet)."""
    sequences, drawn, valid = self._tally
    if not sequences or not drawn:
      return 1.0, 0.0
    return valid / drawn, max(drawn / sequences, 1.0)

  def _note(self, batch: _Drawn) -> None:
    # One tuple, replaced whole: threads of a process share the engine, and
    # a batch lost from the tally only makes the next request a little off.
    seen = self._tally
    self._tally = (seen[0] + batch.sequences, seen[1] + batch.drawn,
                   seen[2] + batch.valid)
    # What a reader sums is added under a lock (ADR 0056).
    with _DRAWN_LOCK:
      self._drawn.add(batch)

  def _refused_by_model(self, values: Mapping[str, object],
                        template: Mapping[str, object]) -> str | None:
    """`record_model` when the table's record model refuses the values
        (a date that is not one, a number past its precision)."""
    assert self._record_model is not None
    try:
      self._record_model.model_validate({**template, **values})
    except Exception:  # pylint: disable=broad-exception-caught
      return RECORD_MODEL
    return None


# One lock for every engine of a process: an engine is copied by pickling,
# which a lock of its own would not survive, and it is held for one addition.
_DRAWN_LOCK = threading.Lock()


@dataclass
class _Drawn:
  """What `_sample_rows` drew over the batches since the last drain. Unlike
    `_tally`, which only sizes the next request, these counts are summed by
    a reader: they are added under `_DRAWN_LOCK`."""

  requested: int = 0
  sequences: int = 0
  drawn: int = 0
  valid: int = 0
  cut: int = 0
  short: int = 0
  reasons: Counter[str] = field(default_factory=Counter)

  def add(self, batch: _Drawn) -> None:
    self.requested += batch.requested
    self.sequences += batch.sequences
    self.drawn += batch.drawn
    self.valid += batch.valid
    self.cut += batch.cut
    self.short += batch.short
    self.reasons.update(batch.reasons)


def _broken(refused: Sequence[Refused]) -> dict[str, str]:
  """`json_errors` and `broke_at` of `nemo_sampled`: of the stretches that
    did not parse, the JSON reader's most frequent messages and the columns
    whose value was being written. Empty when everything parsed: no value
    is in either, only what the reader said and a column's name."""
  unparsed = [item for item in refused if item.error]
  if not unparsed:
    return {}
  errors = Counter(item.error for item in unparsed)
  columns = Counter(item.column or "(before any column)" for item in unparsed)
  return {
      "json_errors":
          json.dumps(dict(errors.most_common(_TOP)), separators=(",", ":")),
      "broke_at":
          json.dumps(dict(columns.most_common(_TOP)), separators=(",", ":")),
  }


def _refused_value(reason: str, record: Mapping[str, object],
                   checks: Sequence[ColumnCheck]) -> Refused:
  """A record refused for one column's value (`type:<column>`), as the
    value the model wrote there and what is wrong with it; a record the
    table's record model refused names no column and has no sample."""
  _, _, column = reason.partition(":")
  if column not in record:
    return Refused(reason=reason)
  return Refused(
      reason=reason,
      column=column,
      text=json.dumps(record[column], ensure_ascii=False, default=str),
      detail=refusal_detail(reason, record, checks))


def _shape(text: str) -> str:
  """``text`` with every letter as `a` and every digit as `9`: where the
    quotes, commas, braces and line breaks are, and nothing of what was
    written between them."""
  return "".join("a" if char.isalpha() else "9" if char.isdigit() else char
                 for char in text)


def _key_of(ctx: GenerationContext, plan: FitPlan) -> str:
  """The adapter's key: the one the launch computed when it carried one
    (`GenerationContext.adapter_key`), this context's own otherwise."""
  return ctx.adapter_key or plan.spec.key()


def _rounded(value: float | None) -> float | None:
  return None if value is None else round(value, 4)


__all__ = [
    "ENGINE_NAME",
    "GUIDE_SERVER_CONFIG",
    "GUIDE_SERVER_FLAG",
    "RECORD_GUIDE_SCHEMA",
    "AdapterUnavailableError",
    "B5NemoSafeSynthesizerEngine",
]
