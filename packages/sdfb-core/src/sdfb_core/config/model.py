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
"""The generator's configuration: one typed, frozen model.

Every setting the generator reads at launch lives here exactly once, with its
type. Its default is the value line of `generator.yaml` (`defaults.py` loads
it): a section fills every key its input leaves out from that file, so this
module holds no default literal. Flags keep their CLI names inside their
section; the other fields are the constants the GUI already shows as knobs.
The prose that explains each key lives in `catalogue.yaml`, matched 1:1 by a
test (ADR 0043).

Flag fields mirror argparse exactly — same type, choices and default,
including the string encodings argparse holds (`"true"`, `""`, `"8192"`) —
because the launcher rebuilds today's namespace from this model and nothing
downstream may notice. YAML-native values (`true`, `4096`, `[a, b]`) are
coerced to those encodings on the way in. This module imports nothing from
sdfb_core but `config.defaults`: everything else may import it.

Design: docs/DESIGN.md §2 Engines; §3 Serving; §4 Relational generation;
§5 Fidelity; §8 Configuration
(ADR 0014, 0023, 0028, 0030, 0031, 0033, 0037, 0038, 0043, 0045, 0047, 0048,
0050, 0052, 0054, 0055).
"""
from __future__ import annotations

import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict,
                      Field, model_validator)

from sdfb_core.compatibility.registry import registry as compatibility_registry
from sdfb_core.config.defaults import CONFIG_VERSION, load_defaults

# The value lines of generator.yaml: section -> key -> default.
DEFAULT_VALUES: dict[str, dict[str, object]] = load_defaults()

KIND_FLAG = "flag"
KIND_CONSTANT = "constant"
KIND_IDENTITY = "identity"


def _flag(**constraints: Any) -> Any:
  return Field(json_schema_extra={"kind": KIND_FLAG}, **constraints)


def _const(**constraints: Any) -> Any:
  return Field(json_schema_extra={"kind": KIND_CONSTANT}, **constraints)


def _identity() -> Any:
  # Launch identity is set by flags only: generator.yaml shows it commented
  # out, so unset is None here rather than a value line.
  return Field(default=None, json_schema_extra={"kind": KIND_IDENTITY})


def _true_or(false_as: str) -> BeforeValidator:
  """A string-valued CLI bool: YAML true/false become what argparse holds."""

  def coerce(value: Any) -> Any:
    if isinstance(value, bool):
      return "true" if value else false_as
    return value

  return BeforeValidator(coerce)


def _numeric_text(value: Any) -> Any:
  """A string-valued CLI number: YAML ints become digits, null the off-state."""
  if isinstance(value, bool):
    raise ValueError("expected a number or a string, got a boolean")
  if isinstance(value, int):
    return str(value)
  if value is None:
    return ""
  return value


def _csv_text(value: Any) -> Any:
  if isinstance(value, (list, tuple)):
    return ",".join(str(v) for v in value)
  return value


def _yaml_switch(*, on: bool) -> BeforeValidator:
  """A choice with an `off` (and maybe `on`): YAML 1.1 reads them unquoted
    as booleans. `false` is `off`; `true` is `on` only where `on` is a
    choice, and stays an error elsewhere."""

  def coerce(value: Any) -> Any:
    if value is False:
      return "off"
    if value is True and on:
      return "on"
    return value

  return BeforeValidator(coerce)


def _row_docs(value: Any) -> Any:
  """`--rag_row_docs_limit`: empty means the default, as on the CLI."""
  if isinstance(value, str) and not value.strip():
    return DEFAULT_VALUES["rag"]["rag_row_docs_limit"]
  return value


def _whole_number(value: Any) -> Any:
  """A whole number written as text reads as the number, so a value that
    is one of a few numbers survives the trip through a command line."""
  if isinstance(value, str) and value.strip().isdigit():
    return int(value)
  return value


CliBoolFalse = Annotated[str, _true_or("false")]
# The server flags the client or a key of their own already set: naming one
# in `serving.vllm_server_args` would say it twice.
OWNED_SERVER_FLAGS = frozenset({
    "model",
    "served-model-name",
    "host",
    "port",
    "dtype",
    "max-model-len",
    # ADR 0054: the adapters of a b5_nemo_safe_synthesizer launch.
    "enable-lora",
    "lora-modules",
    "max-loras",
    "max-lora-rank"
})
_SERVER_FLAG = re.compile(r"[a-z][a-z0-9-]*")


def server_flags(text: str) -> dict[str, str | bool]:
  """`serving.vllm_server_args` as the server's flags: flag -> its value,
    or True for a flag that takes none.

    Tokens are separated by spaces and written `flag` or `flag=value`,
    without the leading dashes (`language-model-only
    gpu-memory-utilization=0.92`). An underscore reads as a dash.

    Raises:
      ValueError: a token that is not a flag, a flag given twice, or one of
        `OWNED_SERVER_FLAGS`.
    """
  flags: dict[str, str | bool] = {}
  for token in text.split():
    name, given, value = token.partition("=")
    name = name.replace("_", "-")
    if not _SERVER_FLAG.fullmatch(name) or (given and not value):
      raise ValueError(
          f"vllm_server_args: {token!r} is not `flag` or `flag=value` "
          "(lowercase, without the leading dashes)")
    if name in OWNED_SERVER_FLAGS:
      raise ValueError(
          f"vllm_server_args: {name!r} is set by the client or by a key of "
          "its own (model_uri, vllm_dtype, vllm_max_model_len)")
    if name in flags:
      raise ValueError(f"vllm_server_args: {name!r} is given twice")
    flags[name] = value if given else True
  return flags


def _server_args(text: str) -> str:
  server_flags(text)
  return " ".join(text.split())


CliBoolEmpty = Annotated[str, _true_or("")]
NumericText = Annotated[str, BeforeValidator(_numeric_text)]
CsvText = Annotated[str, BeforeValidator(_csv_text)]
UniquenessMode = Literal["exact", "exact_chained", "streaming"]
_OFF = _yaml_switch(on=False)
_ON_OFF = _yaml_switch(on=True)


class _Section(BaseModel):
  model_config = ConfigDict(frozen=True, extra="forbid")
  # The section's name in generator.yaml (and in GeneratorConfig).
  SECTION: ClassVar[str]

  @model_validator(mode="before")
  @classmethod
  def _yaml_defaults(cls, data: Any) -> Any:
    """Every key the input leaves out takes its generator.yaml value."""
    if isinstance(data, dict):
      return {**DEFAULT_VALUES[cls.SECTION], **data}
    return data


class IoSettings(_Section):
  """Where the launch reads from and writes to."""
  SECTION = "io"
  ddl_uri: str = _flag()
  reference_table: str | None = _flag()
  # A comma-separated list on the CLI; a YAML list in a file.
  landing_table: Annotated[str | None, BeforeValidator(_csv_text)] = _flag()
  dlq_table: str | None = _flag()
  create_if_not_exists: CliBoolFalse = _flag()
  validation_runs_table: str = _flag()
  rag_chunks_table: str = _flag()
  freetext_pools_table: str = _flag()
  fk_fanout_stats_table: str = _flag()
  source_stats_table: str = _flag()
  source_stats_json: str = _flag()
  # ADR 0045 — a whole-model launch (`launch.tables: all`) reads every
  # table's source from `source_dataset` under the table's own name (unless
  # the model gives it a source_table) and lands it in `landing_dataset`.
  # Both project.dataset; an explicit launch reads neither.
  source_dataset: str = _flag()
  landing_dataset: str = _flag()


class LaunchSettings(_Section):
  """Which tables a launch generates and how they split into Dataflow jobs,
  plus the launch's identity, which only flags set (never a file)."""
  SECTION = "launch"
  run_id: str | None = _identity()
  # ADR 0045 — explicit: io.landing_table and the tables its components pull
  # in (every launch before). all: every enabled table of the one model file
  # relational.relationships_uri names.
  tables: Literal["explicit", "all"] = _flag()
  # Under `all`, at most this many tables per Dataflow job; a connected
  # component is never split. An estimate (ADR 0045): each batch launch's
  # margin inside the Flex Template's 12-minute window measures it.
  max_tables_per_job: int = _flag(ge=1)
  # Batch jobs scripts/launch/run_model.py runs at once: each holds its
  # workers' GPUs. The Composer DAG's tables=all branch takes
  # launch.max_parallel_jobs from generator.yaml overlaid with sdfb_env.yaml
  # as its max_parallel_jobs param's default, and the Airflow Variable
  # SDFB_MAX_PARALLEL_JOBS wins when it is set; a trigger's param wins for
  # its run. A launcher runs one job.
  max_parallel_jobs: int = _flag(ge=1)
  # Threads a multi-table launcher reads schemas, reference samples and
  # source stats on before the cross-table steps run in plan order.
  # 1 = one table after another, exactly as before ADR 0045.
  prep_workers: int = _flag(ge=1)
  # The batch this job generates and the count its orchestrator planned.
  batch_index: int | None = _identity()
  batch_count: int | None = _identity()
  # The digest of the generator.yaml the DAG shipped with (ADR 0043); the
  # launcher compares it with its image's own.
  generator_defaults_digest: str | None = _identity()


class SamplingSettings(_Section):
  """The reference sample and the source-stats profiler."""
  SECTION = "sampling"
  reference_rows_limit: int = _flag()
  source_stats: Annotated[Literal["off", "sample", "exact"], _OFF] = _flag()
  # Literal source values land in stats ONLY for enum-routed columns (the T4
  # exemplar-leak lesson): above this distinct count, a column gets shapes /
  # entropy / lengths — never values. It may not exceed
  # free_text.free_text_max_categories (GeneratorConfig refuses it), so a
  # column whose values reach the stats is always one the engines route as
  # an enum, never a free-text one.
  top_values_max_distinct: int = _const(ge=1)
  top_values_top_k: int = _const(ge=1)
  shape_mix_top_k: int = _const(ge=1)
  length_percentiles: tuple[float, float, float] = _const()
  # Row-level null co-occurrence: per-row is-null bitstrings, top-K patterns.
  # Skipped above the column cap — the bitstring alphabet grows with width and
  # the pass is O(rows x cols).
  null_pattern_max_cols: int = _const(ge=1)
  null_pattern_top_k: int = _const(ge=1)

  @model_validator(mode="after")
  def _percentiles_ascending(self) -> SamplingSettings:
    low, mid, high = self.length_percentiles
    if not 0.0 < low < mid < high < 1.0:
      raise ValueError("length_percentiles must be three ascending values "
                       "strictly between 0 and 1")
    return self


class GenerationSettings(_Section):
  """What is generated and how close it stays to the reference."""
  SECTION = "generation"
  engine: str = _flag()
  num_rows: int = _flag()
  similarity: float = _flag()
  seed: NumericText = _flag()
  batch_size: int = _flag()
  # Interim temporal-age policy (2026-07-23): the jitter floor is clamped to
  # now - 10y; fully-historical columns keep their observed range. Subject to
  # per-column DDL-JSON functional descriptions later (audit fields, FK
  # referential integrity, M2+) — see b2_library/fidelity.py for the full
  # rationale.
  temporal_max_age_years_b1: int = _const(ge=1)
  # Interim temporal-age policy (2026-07-23): generated dates/datetimes/
  # timestamps must not be older than this. The jitter floor becomes
  # max(observed_min, now - 10y); columns whose ENTIRE observed range is older
  # keep it unchanged (fabricated recent dates would be worse than old truth).
  # EXPLICITLY interim: per-column behavior will later come from the DDL-JSON
  # description (audit fields that must keep fixed/consistent values, FK
  # referential integrity across linked tables, M2+) and must override this
  # blanket constant — keep the policy a single constant + clamp, not a
  # config surface, until that metadata exists.
  temporal_max_age_years_b2: int = _const(ge=1)
  # ADR 0048: whether the draws of one row are made together. `independent`
  # is every release before it: each column from its own marginal.
  row_structure: Literal["independent", "coupled"] = _const()
  # ADR 0048: with `coupled`, whether the model is asked once per table for
  # relations the search does not find. Every proposal is verified on the
  # reference rows before it is used.
  row_structure_llm: Annotated[Literal["on", "off"], _ON_OFF] = _const()
  # ADR 0048: a value is emitted exactly only when at least this many source
  # rows share it; 0 emits every observed value, as before.
  min_value_count: int = _const(ge=0)


class FreeTextSettings(_Section):
  """Free-text pools: how they are built, routed and expanded."""
  SECTION = "free_text"
  freetext_expansion: Annotated[Literal["off", "identifiers", "all"],
                                _OFF] = _flag()
  pool_seed_strategy: Literal["centroid", "kcenter", "kcenter_rotate"] = _flag()
  prompt_constraints: Annotated[Literal["on", "off"], _ON_OFF] = _flag()
  prompt_debug: Annotated[Literal["off", "redacted", "full"], _OFF] = _flag()
  pool_pattern_guidance: CliBoolEmpty = _flag()
  build_pool_layer: CliBoolEmpty = _flag()
  # The bounded-pool ceiling shared by the engines' free-text ladders and
  # the launcher's PK-capacity preflight (ADR 0028 P4): a constrained
  # column with no samplable pattern can never exceed this many distinct
  # values, so a PK routed there caps at it — the 2026-08-21 run DLQ'd
  # 999 488 of 1M rows exactly this way.
  free_text_pool_max: int = _const(ge=1)
  pool_values_per_call: int = _const(ge=1)
  # Server-side parallel sampling (2026-07-25 perf fix): each pool HTTP round
  # trip requests this many INDEPENDENT array-completions (`n=`) and de-dupes
  # across them, multiplying per-call novel yield ~4x. Safe because pool
  # requests are UNSEEDED — the 2026-07-16 collapse was n=32 single-value
  # choices under a pinned seed, a different shape entirely. The prompt stays
  # byte-identical across attempts (stable prefix ⇒ vLLM APC / LMCache-ready).
  pool_parallel_choices: int = _const(ge=1)
  # A round of `pool_parallel_choices` lists fills a pool of 512 in five to
  # eight round trips, each waiting for the last. With this set, a round asks
  # for what the pool still misses at the yield seen so far, and the lists of
  # all the ladders running at once never exceed it: the sequences the model
  # server then holds in its KV cache. Null keeps every round at
  # `pool_parallel_choices`.
  pool_max_sequences: int | None = _const(ge=1)
  # Stagnation exit (2026-07-23 E2E): 2 of 3 pool columns rode the full
  # 2*ceil(target/32)=32-call budget (~30 min of T4 setup) while marginal
  # novel yield had collapsed to cross-call duplicates and prompt echoes.
  # Once every escalation level has run, pool_stagnation_window consecutive
  # attempts each adding fewer than pool_stagnation_min_novel novel values
  # end the ladder — more retries at the ceiling level cannot outrun the
  # yield decay.
  pool_stagnation_window: int = _const(ge=1)
  # None = max(1, pool_values_per_call // 8), the master derivation.
  pool_stagnation_min_novel: int | None = _const(ge=1)
  # Format-collapse exit (ADR 0033, 2026-08-25/26 R6 A_COL_037): 385/393
  # and 386/393 parsed values were format-rejected — 28-char values into a
  # fixed 31-char bucket, the model echoing its clause's own off-format
  # example — over three ~150 s T4 rounds before the stagnation window
  # closed. A full-yield round with ZERO in-format values is a structural
  # mismatch temperature cannot fix; two in a row end the ladder.
  pool_format_collapse_rounds: int = _const(ge=1)
  # Ladders for different columns are independent — run them on a bounded
  # thread pool. vLLM continuous-batches concurrent requests on the server
  # side; the client (openai/httpx) is thread-safe; embedder work is NOT
  # (HF "Already borrowed") and therefore finishes before any thread spawns.
  pool_build_max_workers: int = _const(ge=1)
  # Above this many distinct values the filter set stops being a cheap
  # worker-side frozenset; the store reports "unavailable" and the engine
  # degrades loudly to sample-only rejection. 1M strings ~= tens of MB on an
  # n1-highmem-8 — far below worker RAM, far above every observed E2E column
  # (max seen: 146k distinct, B_TABLE COL_038).
  source_domain_cap: int = _const(ge=1)
  # A string column with more unique non-null values than this *fraction* of
  # its non-null count, AND a mean rendered length above the threshold, is
  # treated as FREE_TEXT rather than CATEGORICAL. Tuned so low-cardinality
  # enums (country, tier) stay categorical while names / descriptions /
  # free-form notes go to the LLM pool.
  free_text_unique_ratio: float = _const(gt=0.0, le=1.0)
  free_text_min_mean_len: int = _const(ge=0)
  # Above this absolute distinct count a string column is high-cardinality and
  # treated as free text even if short (e.g. emails, ids-as-strings). It
  # caps sampling.top_values_max_distinct (see GeneratorConfig).
  free_text_max_categories: int = _const(ge=1)
  # ADR 0048: a string column whose values have stopped being new is a
  # closed code list however many values it has, and stays categorical. The
  # test is the share of the sample's rows that hold a value seen once (the
  # Good-Turing estimate of the mass of unseen values); null keeps the
  # distinct-count ceiling above as the only rule.
  closed_vocabulary_unseen_mass: float | None = _const(ge=0.0, le=1.0)
  # ADR 0050 (revised): a string column whose values average at most this
  # many characters is a code, not text, and is never asked of the model: a
  # pool may hold no source value (ADR 0023), and the values a model can
  # write for a house number or a floor are the source's own. 0 is off.
  code_max_mean_len: int = _const(ge=0)

  @property
  def stagnation_min_novel(self) -> int:
    """`pool_stagnation_min_novel`, or the derived default when unset."""
    if self.pool_stagnation_min_novel is not None:
      return self.pool_stagnation_min_novel
    return max(1, self.pool_values_per_call // 8)


class RagSettings(_Section):
  """B.1 retrieval: the embedder, the chunk store and the exemplar pick."""
  SECTION = "rag"
  embedder_uri: str = _flag()
  build_rag_layer: CliBoolEmpty = _flag()
  rag_row_docs_limit: Annotated[int, BeforeValidator(_row_docs)] = _flag(ge=1)
  # free_text_col chunks dedupe to distinct (column, value); a pathological
  # near-unique column stays bounded here (consumers pick top-k=8 exemplars).
  max_free_text_values_per_column: int = _const(ge=1)
  # Top-k exemplars retrieved to condition the LLM's free-text inference.
  rag_top_k: int = _const(ge=1)
  # bge-small-en-v1.5 has 512 position embeddings: a longer window passes
  # here and crashes the embedder on a worker after launch, so it is capped.
  bge_max_length: int = _const(ge=1, le=512)
  # bge-small-en-v1.5 is ~130 MB of fp32 weights; activations and CUDA context
  # push the real footprint higher. Require this much FREE VRAM before "auto"
  # picks CUDA. The 2026-07-26 E2E asked for 2 MiB with 2.81 MiB free and
  # OOMed: cuda.is_available() answers "does a GPU exist", never "is there
  # room", and on a DoFn.setup() RETRY the module-level vLLM server reuse
  # (ADR 0014) means the card is already spoken for.
  embedder_min_free_vram: int = _const(ge=0)


class DiffusionSettings(_Section):
  """b3_diffusion: the size, the fit and the sampling of its row model."""
  SECTION = "diffusion"
  # ADR 0052 — the fit runs once per worker process, in the engine's
  # setup(): `fit_steps` optimiser steps of `batch_rows` reference rows
  # each, stopped early at `fit_seconds_max` of wall clock. A fit the clock
  # stops is not reproducible across machines; one the steps end is.
  fit_steps: int = _const(ge=1)
  fit_seconds_max: int = _const(ge=1)
  batch_rows: int = _const(ge=1)
  # The denoiser: `layers` hidden layers of `hidden_width` units.
  hidden_width: int = _const(ge=8)
  layers: int = _const(ge=1)
  # DDIM steps per sampled chunk, out of the 1,000 the model is fitted on.
  sample_steps: int = _const(ge=1, le=1000)
  # A category column takes one feature per value up to this many; above
  # it the rarest values share one slot.
  max_categories: int = _const(ge=2)
  # Columns are encoded in schema order until the row is this wide; the
  # rest are drawn on their own. It may not exceed hidden_width: the
  # denoiser predicts noise of the row's width through its hidden layers.
  max_encoded_width: int = _const(ge=1)

  @model_validator(mode="after")
  def _row_fits_the_hidden_layers(self) -> DiffusionSettings:
    if self.max_encoded_width > self.hidden_width:
      raise ValueError(
          f"max_encoded_width ({self.max_encoded_width}) must not exceed "
          f"hidden_width ({self.hidden_width}): the denoiser predicts noise "
          "as wide as the encoded row through its hidden layers, and a "
          "narrower layer cannot carry it")
    return self


class NemoSettings(_Section):
  """b5_nemo_safe_synthesizer (ADR 0054): a base model fine-tuned once per
  table with NeMo Safe Synthesizer writes the rows. Read by that engine and
  its fit stage only; every key is a file key."""
  SECTION = "nemo"
  # Where a fitted adapter is kept and found again: a gs:// prefix or a
  # local directory. Empty: under the launch's temp location on Dataflow,
  # under output/ in a checkout.
  adapters_uri: str = _const()
  # Who writes a free-text column: the fine-tuned model with the rest of
  # the row, or b2_library's pool path.
  text_columns: Literal["model", "pool"] = _const()
  # Source records the fit shows the model (NeMo's
  # num_input_records_to_sample). None = NeMo's own rule.
  fit_records: int | None = _const(ge=1)
  # One table's fit stops here even when records remain.
  fit_seconds_cap: int = _const(ge=1)
  # Records in a training example, hence in a completion (NeMo's
  # max_sequences_per_example). None = as many as the served context holds,
  # at most NeMo's ten, halved by the fit itself when the GPU runs out of
  # memory; a number set here is never changed.
  records_per_example: int | None = _const(ge=1)
  # The adapter's rank, which the model server is started with as its
  # --max-lora-rank. Its text reads as the number: a flag carries every
  # value as text.
  lora_rank: Annotated[Literal[8, 16, 32, 64],
                       BeforeValidator(_whole_number)] = _const()
  row_temperature: float = _const(gt=0.0)
  # Completions one request keeps in flight on the server.
  sequences_per_request: int = _const(ge=1)
  # Whether the server holds each completion to one record of the table's
  # own shape (schema) or lets the model write as it was taught (off).
  record_guide: Annotated[Literal["off", "schema"], _OFF] = _const()


class GuardrailSettings(_Section):
  """The gate: environment tier, uniqueness and the landing write mode."""
  SECTION = "guardrails"
  env: str = _flag()
  uniqueness_mode: UniquenessMode = _flag()
  driven_uniqueness_mode: UniquenessMode = _flag()
  write_disposition: Literal["append", "overwrite"] = _flag()
  thresholds_uri: str = _flag()
  # Absolute tolerance between the SOURCE key-repeat share and the one the
  # landing table lands with (ADR 0038 §5).
  #
  # The copy is faithful BY CONSTRUCTION — every parent key draws its child
  # count from the same measured histogram — so the only spread is
  # sampling: the per-key draw converges at O(1/sqrt(keys)) (well under
  # half a point at the 52k keys of the 2026-09-12 launch), plus the
  # derived row count's rounding and, on an orphan-heavy source, the fact
  # that the child copies the MATCHED share's distribution rather than the
  # whole source's. Five points is loose enough to survive all three and
  # tight enough that a structural break is unmissable: a fan-out capped
  # to one child lands ~0.00 and a doubled one ~0.75, both far outside.
  repeat_share_tolerance: float = _const(ge=0.0, le=1.0)


class RelationalSettings(_Section):
  """Keys, edges and the FK key samples."""
  SECTION = "relational"
  generate_fk_relationships: CliBoolFalse = _flag()
  relationships_uri: str = _flag()
  multi_table_mode: Literal["single_job", "sequential_jobs"] = _flag()
  on_model_conflict: Literal["adjust", "stop"] = _flag()
  fk_candidate_cap: int = _flag(ge=1)
  identity_cols: CsvText = _flag()
  pk_cols: CsvText = _flag()
  fk_parent_landing: str = _flag()
  # The ADR 0030 side-input cap: a child samples at most this many parent
  # key tuples unless its PK needs more; `io/fk_pools` defaults to it too.
  fk_key_sample_floor: int = _const(ge=1)
  # Largest side input this sizing will ask for. 1M single-column string
  # keys is ~40 MB pickled / ~130 MB live per SDK process; beyond it the
  # scaling answer is the co-partitioned join (ADR 0031 escape hatch).
  fk_key_sample_ceiling: int = _const(ge=1)
  # Capacity / num_rows target: at 10x, expected duplicates are ~4.8%.
  fk_key_sample_margin: int = _const(ge=1)
  # ADR 0037 §7 — a fan-out request carries `keys_per_batch * M` candidate
  # tuples per conditional edge; `keys_per_batch` is lowered so the whole
  # request stays under this many values, whatever the cap is set to.
  max_conditional_values_per_request: int = _const(ge=1)

  @model_validator(mode="after")
  def _floor_below_ceiling(self) -> RelationalSettings:
    if self.fk_key_sample_floor > self.fk_key_sample_ceiling:
      raise ValueError(
          "fk_key_sample_floor must not exceed fk_key_sample_ceiling")
    return self


VllmDtype = Literal["auto", "float16", "bfloat16"]
GpuProfile = Literal["l4", "t4", "a100"]
# The dtype each GPU profile runs when vllm_dtype is null: a T4 has no
# bfloat16, an L4 and an A100 do (and bf16 checkpoints keep their own
# precision). The profiles are the compatibility registry's (ADR 0055).
DTYPE_OF_GPU: dict[str, VllmDtype] = {
    name: gpu.dtype for name, gpu in compatibility_registry().gpus.items()
}


class ServingSettings(_Section):
  """The model, the vLLM server and the worker fleet."""
  SECTION = "serving"
  # vllm_local (ADR 0047) is the Apple Silicon development client; the
  # Flex template's own parameter check does not accept it.
  client_type: Literal["vllm", "fake", "vllm_local"] = _flag()
  model_uri: str | None = _flag()
  # None = derived from gpu (DTYPE_OF_GPU); an explicit value wins.
  vllm_dtype: VllmDtype | None = _flag()
  vllm_max_model_len: NumericText = _flag()
  # ADR 0050: flags for the server's command line that have no key of their
  # own (`server_flags` reads them). A file key: a flag belongs to one model
  # on one GPU, which is what an environment's file describes.
  vllm_server_args: Annotated[str, AfterValidator(_server_args)] = _const()
  autoscaling: Literal["auto", "throughput", "fixed"] = _flag()
  initial_workers: NumericText = _flag()
  # The launch's GPU, worker topology and launcher VM: the Composer DAG
  # turns them into the Flex launch's machine, experiments and launcher
  # machine type; the launcher derives vllm_dtype from gpu and records all
  # three.
  gpu: GpuProfile = _flag()
  sdk_containers: Literal["multi", "single"] = _flag()
  launcher_machine_type: str = _flag(min_length=1)

  @property
  def effective_vllm_dtype(self) -> VllmDtype:
    """`vllm_dtype`, or the GPU profile's dtype when unset."""
    if self.vllm_dtype is not None:
      return self.vllm_dtype
    return DTYPE_OF_GPU[self.gpu]


SECTION_TYPES: dict[str, type[_Section]] = {
    "io": IoSettings,
    "launch": LaunchSettings,
    "sampling": SamplingSettings,
    "generation": GenerationSettings,
    "free_text": FreeTextSettings,
    "rag": RagSettings,
    "diffusion": DiffusionSettings,
    "nemo": NemoSettings,
    "guardrails": GuardrailSettings,
    "relational": RelationalSettings,
    "serving": ServingSettings,
}
SECTIONS: tuple[str, ...] = tuple(SECTION_TYPES)


class GeneratorConfig(BaseModel):
  """The whole generator configuration of one launch."""
  model_config = ConfigDict(frozen=True, extra="forbid")

  config_version: int = CONFIG_VERSION
  io: IoSettings = Field(default_factory=IoSettings)
  launch: LaunchSettings = Field(default_factory=LaunchSettings)
  sampling: SamplingSettings = Field(default_factory=SamplingSettings)
  generation: GenerationSettings = Field(default_factory=GenerationSettings)
  free_text: FreeTextSettings = Field(default_factory=FreeTextSettings)
  rag: RagSettings = Field(default_factory=RagSettings)
  diffusion: DiffusionSettings = Field(default_factory=DiffusionSettings)
  nemo: NemoSettings = Field(default_factory=NemoSettings)
  guardrails: GuardrailSettings = Field(default_factory=GuardrailSettings)
  relational: RelationalSettings = Field(default_factory=RelationalSettings)
  serving: ServingSettings = Field(default_factory=ServingSettings)

  @model_validator(mode="after")
  def _literal_values_only_for_enums(self) -> GeneratorConfig:
    literal_cap = self.sampling.top_values_max_distinct
    enum_cap = self.free_text.free_text_max_categories
    if literal_cap > enum_cap:
      raise ValueError(
          f"sampling.top_values_max_distinct ({literal_cap}) must not exceed "
          f"free_text.free_text_max_categories ({enum_cap}): a column with "
          "more distinct values is free text, and the stats would store its "
          "literal source values")
    return self


def _keys(kind: str) -> dict[str, str]:
  out: dict[str, str] = {}
  for section, cls in SECTION_TYPES.items():
    for name, info in cls.model_fields.items():
      extra = info.json_schema_extra
      if isinstance(extra, dict) and extra.get("kind") == kind:
        out[name] = f"{section}.{name}"
  return out


FLAG_KEYS: dict[str, str] = _keys(KIND_FLAG)
IDENTITY_KEYS: dict[str, str] = _keys(KIND_IDENTITY)
CONSTANT_KEYS: tuple[str, ...] = tuple(_keys(KIND_CONSTANT).values())
ALL_KEYS: tuple[str, ...] = (
    tuple(FLAG_KEYS.values()) + tuple(IDENTITY_KEYS.values()) + CONSTANT_KEYS)
REQUIRED_FLAGS: tuple[str, ...] = ("reference_table", "landing_table",
                                   "dlq_table", "run_id", "model_uri")

DEFAULT_CONFIG = GeneratorConfig()


def value_of(config: GeneratorConfig, dotted: str) -> Any:
  """The effective value of one dotted key (derived defaults resolved)."""
  section, key = dotted.split(".", 1)
  if dotted == "free_text.pool_stagnation_min_novel":
    return config.free_text.stagnation_min_novel
  if dotted == "serving.vllm_dtype":
    return config.serving.effective_vllm_dtype
  return getattr(getattr(config, section), key)
