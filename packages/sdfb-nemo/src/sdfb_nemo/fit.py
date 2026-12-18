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
"""One table's fit: rows in, a LoRA adapter and its manifest out.

The job file the generator writes:

    key              the adapter's key (the hash of `spec`)
    spec             `sdfb_core`'s FitSpec: columns with their JSON kinds,
                     the base model as the launch names it, the served
                     context, the `nemo` keys that shape training, a seed
    rows_path        the training rows, one JSON object per line
    base_model_dir   the base model's weights, a directory on this machine
    out_dir          where the adapter and `sdfb_manifest.json` are left
    work_dir         NeMo's own artifacts (it writes the training rows to
                     disk): the caller deletes it

What happens, with NeMo Safe Synthesizer's own objects throughout:

    1. the rows become a DataFrame whose JSON is what the generator wrote
       (nullable integers stay integers)
    2. the base model's family is resolved the way NeMo resolves it, from a
       path that names it
    3. the context is the served one, and records per example are as many as
       fit it, at most NeMo's ten
    4. `process_data()` then `HuggingFaceBackend.train()`: LoRA through PEFT
    5. the manifest records what NeMo's generation would send: its schema
       prompt, its token budget and its sampling values

A failure a retry cannot change (a record longer than the context, a base
model NeMo has no family for) leaves a manifest with `fit.status = failed`
and exits 2. Anything else exits 1 and leaves nothing.

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

import pandas as pd
from datasets import Dataset
from nemo_safe_synthesizer import utils as nemo_utils
from nemo_safe_synthesizer.cli.artifact_structure import Workdir
from nemo_safe_synthesizer.config import SafeSynthesizerParameters
from nemo_safe_synthesizer.llm.metadata import ModelMetadata
from nemo_safe_synthesizer.sdk.library_builder import SafeSynthesizer

from sdfb_nemo import FAMILIES, NEMO_VERSION, RUNTIME
from sdfb_nemo.backend import (
    STOPPED_BY_SECONDS,
    FitWatch,
    curve_points,
    fit_backend,
    is_out_of_memory,
    python_version,
    release_memory,
    say,
)
from sdfb_nemo.device import CUDA, Device, choose

MANIFEST_NAME = "sdfb_manifest.json"
# The fit's loss curve, beside the adapter. Nothing that serves or replays an
# adapter reads it, so a fit that could not write it is still a fit.
PROGRESS_NAME = "sdfb_fit_progress.json"
PROGRESS_VERSION = 1
_PROGRESS_POINTS = 300
# NeMo's `data.max_sequences_per_example` when it is left to "auto".
NEMO_RECORDS_PER_EXAMPLE = 10
# An example is its prompt, a begin token, its records and an end token.
_FRAME_TOKENS = 2
# The checks of NeMo's preflight a fit here answers itself: the base model
# is a directory (never the Hub), nothing is asked of an inference endpoint,
# and the VRAM estimate is for the 12k-token examples this fit does not use.
_PREFLIGHT_OFF = ("gpu.vram", "env.inference", "env.hf_model_availability")
_PREFLIGHT_OFF_WITHOUT_CUDA = ("gpu.cuda",)
_ADAPTER_FILES = (
    "adapter_config.json",
    "adapter_model.safetensors",
    "metadata_v2.json",
    "dataset_schema.json",
)
_PANDAS_DTYPE = {"int": "Int64", "bool": "boolean", "float": "float64"}
# A second attempt after running out of memory gets at least this long,
# however much of the cap the first one used.
_MIN_ATTEMPT_SECONDS = 120.0


class UnfittableError(Exception):
  """This table cannot be fitted as asked, and a retry would not change it."""


def read_frame(rows_path: Path, columns: list[dict[str, Any]]) -> pd.DataFrame:
  """The training rows as NeMo will serialise them again: one column per
    model column, in order, an integer column still integer where it has
    NULLs (pandas would otherwise write `1.0`)."""
  records = [
      json.loads(line)
      for line in rows_path.read_text(encoding="utf-8").splitlines()
      if line.strip()
  ]
  names = [column["name"] for column in columns]
  frame = pd.DataFrame.from_records(records, columns=names)
  for column in columns:
    dtype = _PANDAS_DTYPE.get(column["wire"])
    if dtype is not None:
      frame[column["name"]] = frame[column["name"]].astype(dtype)
  return frame


def family_of(base_model: str) -> type[ModelMetadata]:
  """NeMo's model family for the base model as the launch names it."""
  try:
    return ModelMetadata._resolve_model_class(base_model)  # pylint: disable=protected-access
  except ValueError as error:
    names = ", ".join(FAMILIES)
    raise UnfittableError(
        f"the base model {base_model!r} names no model family NeMo Safe "
        f"Synthesizer has (its path must contain one: {names})") from error


def family_path(base_model_dir: Path, family: type[ModelMetadata],
                scratch: Path) -> Path:
  """A path to the weights that NeMo resolves to ``family``.

    NeMo picks a family by a substring of the model's path, and a worker's
    weights sit in a directory named for nothing. A link named after the
    family gives it the name; the check below is for a scratch directory
    whose own path happens to hold another family's name.
    """
  link = scratch / family.__name__.lower()
  link.symlink_to(base_model_dir.resolve(), target_is_directory=True)
  resolved = ModelMetadata._resolve_model_class(str(link))  # pylint: disable=protected-access
  if resolved is not family:
    raise RuntimeError(
        f"{link} resolves to {resolved.__name__}, not {family.__name__}: "
        "the scratch directory's path names another model family")
  return link


def records_per_example(spec: dict[str, Any], context: int, prompt_tokens: int,
                        longest_record: int) -> int:
  """How many records one training example holds: what the launch asked
    for, bounded by what the context holds beside the prompt."""
  room = context - prompt_tokens - _FRAME_TOKENS
  fits = room // max(longest_record, 1)
  if fits < 1:
    raise UnfittableError(
        f"the longest record is {longest_record} tokens and the schema "
        f"prompt {prompt_tokens}: together they do not fit the served "
        f"context of {context} tokens (serving.vllm_max_model_len)")
  asked = spec.get("records_per_example") or NEMO_RECORDS_PER_EXAMPLE
  return int(min(asked, fits))


def _versions() -> dict[str, str]:
  versions = {"runtime": RUNTIME, "python": python_version()}
  for package in ("nemo-safe-synthesizer", "torch", "transformers", "peft"):
    try:
      versions[package] = importlib_metadata.version(package)
    except importlib_metadata.PackageNotFoundError:
      versions[package] = "unknown"
  return versions


def _metadata(family: type[ModelMetadata], path: Path, workdir: Workdir,
              context: int, records: int) -> ModelMetadata:
  """The family's metadata, with the context a fit here trains inside."""
  probe = family(model_name_or_path=str(path), workdir=workdir)
  native = int(probe.base_max_seq_length or context or 0)
  limit = min(native, context) if context else native
  return family(
      model_name_or_path=str(path),
      workdir=workdir,
      max_sequences_per_example=records,
      base_max_seq_length=limit,
  )


def _token_counts(frame: pd.DataFrame, tokenizer: Any) -> list[int]:
  """Each row's length in tokens, as the JSON line NeMo trains on."""
  lines = frame.to_json(
      orient="records", lines=True, force_ascii=False).splitlines()
  encoded = tokenizer([line + "\n" for line in lines],
                      add_special_tokens=False)["input_ids"]
  return [len(ids) for ids in encoded]


def _train(
    job: dict[str, Any],
    frame: pd.DataFrame,
    family: type[ModelMetadata],
    model_path: Path,
    workdir: Workdir,
    *,
    context: int,
    per_example: int,
    device: Device,
    seconds_cap: float,
) -> tuple[Any, Any, FitWatch]:
  """One attempt: NeMo's data processing and training with ``per_example``
    records an example. Returns the synthesizer, the backend and the watch."""
  spec = job["spec"]
  overrides: dict[str, Any] = {
      "training.pretrained_model":
          str(model_path),
      "training.lora_r":
          int(spec["lora_rank"]),
      "training.rope_scaling_factor":
          1,
      "data.holdout":
          0,
      "data.max_sequences_per_example":
          per_example,
      "data.random_state":
          int(spec["seed"]),
      "replace_pii":
          None,
      "evaluation.enabled":
          False,
      "emit_telemetry":
          False,
      "preflight.disabled_checks": [
          *_PREFLIGHT_OFF,
          *(() if device.kind == CUDA else _PREFLIGHT_OFF_WITHOUT_CUDA)
      ],
  }
  if spec.get("fit_records"):
    overrides["training.num_input_records_to_sample"] = int(spec["fit_records"])
  params = SafeSynthesizerParameters.from_params(**overrides)
  synthesizer = SafeSynthesizer(
      config=params, workdir=workdir,
      emit_telemetry=False).with_data_source(frame)
  # `process_data` builds the family's metadata from the config unless one
  # is there already: this one carries the served context.
  synthesizer._llm_metadata = _metadata(  # pylint: disable=protected-access
      family, model_path, workdir, context, per_example)
  synthesizer.process_data()

  watch = FitWatch(
      device,
      seconds_cap=seconds_cap,
      heartbeat_seconds=float(job.get("heartbeat_seconds", 30)))
  # What `SafeSynthesizer.train()` does, with this job's backend class.
  backend = fit_backend(device, int(spec["seed"]))(
      params=synthesizer._nss_config,  # pylint: disable=protected-access
      model_metadata=synthesizer._llm_metadata,  # pylint: disable=protected-access
      training_dataset=Dataset.from_pandas(synthesizer._training_df),  # pylint: disable=protected-access
      action_executor=None,
      verbose_logging=True,
      maybe_split_dataset=True,
      artifact_path=None,
      workdir=workdir,
      callbacks=[watch],
  )
  backend.load_model()
  backend.train()
  return synthesizer, backend, watch


def fit(job: dict[str, Any]) -> dict[str, Any]:
  """Run the fit ``job`` describes and return the manifest it left."""
  spec = job["spec"]
  out_dir = Path(job["out_dir"])
  work_dir = Path(job["work_dir"])
  out_dir.mkdir(parents=True, exist_ok=True)
  work_dir.mkdir(parents=True, exist_ok=True)
  installed = importlib_metadata.version("nemo-safe-synthesizer")
  if installed != NEMO_VERSION:
    raise RuntimeError(
        f"nemo-safe-synthesizer {installed} is installed; sdfb_nemo is "
        f"written against {NEMO_VERSION}")
  base_model_dir = Path(job["base_model_dir"])
  if not (base_model_dir / "config.json").is_file():
    # The machine's fault, not the table's: NeMo would report it as a
    # parameter it refuses, and the fit would never be tried again.
    raise FileNotFoundError(
        f"no base model at {base_model_dir} (config.json is missing)")
  device = choose(job.get("device", "auto"))
  frame = read_frame(Path(job["rows_path"]), spec["columns"])
  if frame.empty or frame.columns.empty:
    raise UnfittableError("no row or no column to fit")
  family = family_of(spec["base_model"])
  scratch = Path(tempfile.mkdtemp(prefix="family-", dir=str(work_dir)))
  model_path = family_path(base_model_dir, family, scratch)
  workdir = Workdir(
      base_path=work_dir, config_name="sdfb", dataset_name=job["key"])
  columns = list(frame.columns)

  # The context and the records per example, from the tokenizer's own count.
  context = int(spec.get("context_tokens") or 0)
  probe = _metadata(family, model_path, workdir, context, 1)
  context = int(probe.max_seq_length)
  prompt = nemo_utils.create_schema_prompt(
      columns,
      instruction=probe.instruction,
      prompt_template=probe.prompt_config.template)
  prompt_tokens = len(probe.tokenizer.encode(prompt, add_special_tokens=False))
  counts = _token_counts(frame, probe.tokenizer)
  per_example = records_per_example(spec, context, prompt_tokens, max(counts))
  say("nemo_fit_plan",
      table=spec["table"],
      key=job["key"],
      rows=len(frame),
      columns=len(columns),
      family=family.__name__,
      device=device.name,
      precision=device.precision,
      context=context,
      prompt_tokens=prompt_tokens,
      record_tokens_mean=round(sum(counts) / len(counts), 1),
      record_tokens_max=max(counts),
      records_per_example=per_example)

  # As many records an example as the context holds, and then as the
  # accelerator's memory holds: a fit that runs out of it starts again with
  # half as many, unless the launch fixed the number itself.
  started = time.monotonic()
  attempt = 0
  while True:
    attempt += 1
    smaller = max(1, per_example // 2)
    try:
      synthesizer, backend, watch = _train(
          job,
          frame,
          family,
          model_path,
          Workdir(
              base_path=work_dir,
              config_name=f"sdfb-{attempt}",
              dataset_name=job["key"]),
          context=context,
          per_example=per_example,
          device=device,
          seconds_cap=max(
              _MIN_ATTEMPT_SECONDS,
              float(spec["fit_seconds_cap"]) - (time.monotonic() - started)))
      break
    except Exception as error:  # pylint: disable=broad-exception-caught
      shrinkable = (
          is_out_of_memory(error) and per_example > 1 and
          not spec.get("records_per_example"))
      if not shrinkable:
        raise
    # Outside the handler: the failed attempt's model is no longer held by
    # a traceback when its memory is given back.
    say("nemo_fit_shrunk",
        key=job["key"],
        attempt=attempt,
        records_per_example=smaller,
        was=per_example,
        reason="out of accelerator memory")
    per_example = smaller
    release_memory(device)
  seconds = time.monotonic() - started

  manifest = _manifest(job, device, synthesizer, backend, watch, seconds,
                       counts, columns)
  _leave(out_dir, Path(backend.workdir.adapter_path), job["key"], watch,
         manifest)
  say("nemo_fit_done", key=job["key"], **manifest["fit"])
  return manifest


def _leave(out_dir: Path, adapter: Path, key: str, watch: FitWatch,
           manifest: dict[str, Any]) -> None:
  """What a fit leaves in ``out_dir``: the adapter's files, the loss curve,
    and the manifest last, since a directory without one is a fit nobody
    reads."""
  for name in _ADAPTER_FILES:
    shutil.copyfile(adapter / name, out_dir / name)
  write_progress(out_dir, key, watch)
  (out_dir / MANIFEST_NAME).write_text(
      json.dumps(manifest, indent=1), encoding="utf-8")


def write_progress(out_dir: Path, key: str, watch: FitWatch) -> bool:
  """Leave the fit's loss curve in ``out_dir``; True when it was written.

    The job log holds a point every thirty seconds for as long as the log is
    kept, and names no adapter on it. This file holds the curve the trainer
    logged (at most `_PROGRESS_POINTS` of it), the trainer's arguments and
    the parameter counts, under the adapter's own key: numbers and names,
    never a value of the table. Written before the manifest, so whoever
    finds a manifest finds this beside it; never a reason to lose a fit.
    """
  try:
    document = {
        "progress_version": PROGRESS_VERSION,
        "key": key,
        "logged": len(watch.curve),
        "points": curve_points(watch.curve, _PROGRESS_POINTS),
        "training": watch.training,
        "parameters": watch.parameters,
    }
    (out_dir / PROGRESS_NAME).write_text(
        json.dumps(document, allow_nan=False), encoding="utf-8")
  except Exception:  # pylint: disable=broad-exception-caught  # the curve is a record of the fit, not a part of it
    return False
  return True


def _manifest(job: dict[str, Any], device: Device, synthesizer: Any,
              backend: Any, watch: FitWatch, seconds: float, counts: list[int],
              columns: list[str]) -> dict[str, Any]:
  """What generation replays, read from the objects NeMo trained with."""
  meta = synthesizer._llm_metadata  # pylint: disable=protected-access
  resolved = backend.params
  schema = json.loads(Path(backend.workdir.schema_file).read_text("utf-8"))
  written = list(schema["properties"].keys())
  if written != columns:
    raise RuntimeError(
        f"NeMo's schema lists {written}, the fit was given {columns}")
  # As NeMo's VllmBackend builds its prompt and sizes its completions.
  prompt = nemo_utils.create_schema_prompt(
      written,
      instruction=meta.instruction,
      prompt_template=meta.prompt_config.template)
  prompt_tokens = len(meta.tokenizer.encode(prompt))
  examples = getattr(backend, "training_examples", None)
  return {
      "manifest_version":
          1,
      "key":
          job["key"],
      "fit": {
          "status": "fitted",
          "reason": "",
          "seconds": round(seconds, 1),
          "optimizer_steps": watch.optimizer_steps,
          "planned_steps": watch.max_steps,
          "examples": len(examples.train) if examples is not None else 0,
          "records": int(resolved.training.num_input_records_to_sample),
          "rows": len(counts),
          "loss_first": watch.losses[0] if watch.losses else None,
          "loss_last": watch.losses[-1] if watch.losses else None,
          "stopped_by": watch.stopped_by,
          "device": device.name,
          "precision": device.precision,
          "tokens_per_record_mean": round(sum(counts) / len(counts), 1),
          "tokens_per_record_max": max(counts),
          "peak_memory_gb": watch.peak_memory_gb,
      },
      "columns":
          written,
      "prompt":
          prompt,
      "max_tokens":
          int(
              meta.generation_max_tokens_for(
                  prompt_tokens,
                  multiplier=resolved.generation.max_tokens_multiplier)),
      "temperature":
          float(resolved.generation.temperature),
      "top_p":
          float(resolved.generation.top_p),
      "repetition_penalty":
          float(resolved.generation.repetition_penalty),
      "records_per_example":
          int(resolved.data.max_sequences_per_example),
      "context_tokens":
          int(meta.max_seq_length),
      "base_family":
          type(meta).__name__.lower(),
      "versions":
          _versions(),
  }


def failed_manifest(key: str, reason: str) -> dict[str, Any]:
  """The manifest of a fit that cannot be made."""
  return {
      "manifest_version": 1,
      "key": key,
      "fit": {
          "status": "failed",
          "reason": reason
      },
      "versions": _versions(),
  }


__all__ = [
    "MANIFEST_NAME",
    "PROGRESS_NAME",
    "PROGRESS_VERSION",
    "STOPPED_BY_SECONDS",
    "UnfittableError",
    "failed_manifest",
    "family_of",
    "family_path",
    "fit",
    "read_frame",
    "records_per_example",
    "write_progress",
]
