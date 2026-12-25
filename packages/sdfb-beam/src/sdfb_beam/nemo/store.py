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
"""Where fitted adapters are kept: a gs:// prefix or a local directory.

One directory per adapter, at `<root>/<FitSpec.store_path()>`:

    adapter_config.json, adapter_model.safetensors   the LoRA adapter (PEFT)
    metadata_v2.json, dataset_schema.json            NeMo's own records
    sdfb_manifest.json                               what generation replays

The manifest is written LAST and read FIRST: a directory without one is a
fit in progress or a fit that died, and nobody reads it. A fit that failed
for a reason a retry cannot change leaves a manifest alone, with
`fit.status = failed`, so the next attempt does not train again.

The store holds a location and no client, so it pickles into a DoFn and
into a `GenerationContext` (`adapter_store`). An adapter is fitted on
source rows: the root must be as private as the source.
"""

# Heavy or optional dependencies are imported lazily, where they are used.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    AdapterManifest,
)

from sdfb_beam.gcs import localize_gcs_prefix, split_gs_uri

logger = logging.getLogger(__name__)


class AdapterStore:
  """Adapters under one root, addressed by `FitSpec.store_path()`."""

  def __init__(self, root: str) -> None:
    if not root:
      raise ValueError("AdapterStore needs a root: a gs:// prefix or a "
                       "directory (nemo.adapters_uri)")
    self.root = root.rstrip("/")

  @property
  def remote(self) -> bool:
    return self.root.startswith("gs://")

  def location(self, path: str) -> str:
    """The directory of the adapter at ``path``."""
    return f"{self.root}/{path}"

  # -- reading ------------------------------------------------------------

  def read_manifest(self, path: str) -> str | None:
    """The manifest JSON of the adapter at ``path``, or None when no fit
        has finished there."""
    return self.read_text(path, MANIFEST_NAME)

  def read_text(self, path: str, name: str) -> str | None:
    """The text of the file ``name`` of the adapter at ``path``, or None
        when the adapter has no such file."""
    if not self.remote:
      local = Path(self.location(path)) / name
      return local.read_text(encoding="utf-8") if local.is_file() else None
    blob = self._blob(f"{path}/{name}")
    if not blob.exists():
      return None
    return blob.download_as_text(encoding="utf-8")

  def read_head(self, path: str, name: str, length: int) -> bytes | None:
    """The first ``length`` bytes of the file ``name`` of the adapter at
        ``path`` (all of it when it is shorter), or None when the adapter
        has no such file: a weights file's header, without its weights."""
    if not self.remote:
      local = Path(self.location(path)) / name
      if not local.is_file():
        return None
      with local.open("rb") as handle:
        return handle.read(length)
    blob = self._blob(f"{path}/{name}")
    if not blob.exists():
      return None
    return blob.download_as_bytes(start=0, end=length - 1)

  def size_of(self, path: str, name: str) -> int | None:
    """The size in bytes of the file ``name`` of the adapter at ``path``,
        or None when the adapter has no such file."""
    if not self.remote:
      local = Path(self.location(path)) / name
      return local.stat().st_size if local.is_file() else None
    blob = self._blob(f"{path}/{name}")
    if not blob.exists():
      return None
    blob.reload()
    return int(blob.size) if blob.size is not None else None

  def localize(self, path: str, local_dir: str) -> str:
    """The adapter's files on this machine's disk, for a server that reads
        a directory: the store's own directory when it is local, a pull into
        ``local_dir`` otherwise."""
    if not self.remote:
      return self.location(path)
    return localize_gcs_prefix(self.location(path) + "/", local_dir)

  # -- writing ------------------------------------------------------------

  def publish(self, path: str, source_dir: str) -> None:
    """Store every file of ``source_dir`` at ``path``, the manifest last."""
    source = Path(source_dir)
    names = sorted(p.name for p in source.iterdir() if p.is_file())
    if MANIFEST_NAME not in names:
      raise FileNotFoundError(
          f"{source_dir} holds no {MANIFEST_NAME}: not a finished fit")
    names.remove(MANIFEST_NAME)
    for name in [*names, MANIFEST_NAME]:
      self._put(f"{path}/{name}", source / name)
    logger.info("Published adapter %s (%d files)", self.location(path),
                len(names) + 1)

  def publish_manifest(self, path: str, manifest_json: str) -> None:
    """Store a manifest alone: the record of a fit that failed."""
    with tempfile.TemporaryDirectory() as scratch:
      manifest = Path(scratch) / MANIFEST_NAME
      manifest.write_text(manifest_json, encoding="utf-8")
      self._put(f"{path}/{MANIFEST_NAME}", manifest)

  # -- the two backends ---------------------------------------------------

  def _put(self, relative: str, source: Path) -> None:
    if self.remote:
      self._blob(relative).upload_from_filename(str(source))
      return
    target = Path(self.root) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    # Written beside its final name and renamed: a reader sees the whole
    # file or none of it.
    handle, staged = tempfile.mkstemp(
        prefix=target.name + ".", dir=str(target.parent))
    os.close(handle)
    shutil.copyfile(source, staged)
    os.replace(staged, target)

  def _blob(self, relative: str):
    from google.cloud import storage

    bucket, prefix = split_gs_uri(self.root + "/")
    return storage.Client().bucket(bucket).blob(prefix + relative)


@dataclass(frozen=True)
class ServedAdapter:
  """One adapter of a launch: the name requests send as `model`, and where
    it is under the store's root."""

  name: str
  path: str


class ServedAdapters:
  """The adapters of a launch, for the model server that serves them.

    A vLLM server takes its LoRA adapters on its command line, so the
    launch names every table's adapter before the job starts and the model
    client carries this object to the workers. Which of them exist is only
    known once the fits have run: `fitted` asks the store, and a client
    asks it when it first needs a server, which the job's gate puts after
    every fit. An adapter whose fit failed is left out; its table's
    requests fail in the engine, before any request is sent.
    """

  def __init__(self, store: AdapterStore, adapters: Sequence[ServedAdapter],
               max_rank: int) -> None:
    self.store = store
    self.adapters = tuple(adapters)
    self.max_rank = max_rank

  def fitted(self) -> list[ServedAdapter]:
    """The adapters whose manifest says the fit succeeded."""
    served = []
    for adapter in self.adapters:
      text = self.store.read_manifest(adapter.path)
      if text and AdapterManifest.model_validate_json(text).fitted:
        served.append(adapter)
    return served

  def context_tokens(self) -> int:
    """The longest context a fitted adapter of the launch was trained
        inside (its manifest's `context_tokens`); 0 with none fitted."""
    longest = 0
    for adapter in self.adapters:
      text = self.store.read_manifest(adapter.path)
      if not text:
        continue
      manifest = AdapterManifest.model_validate_json(text)
      if manifest.fitted:
        longest = max(longest, manifest.context_tokens)
    return longest

  def modules(self, local_root: str) -> list[tuple[str, str]]:
    """``(name, directory on this machine)`` of every fitted adapter,
        pulled under ``local_root`` when the store is remote."""
    return [(adapter.name,
             self.store.localize(adapter.path,
                                 str(Path(local_root) / adapter.name)))
            for adapter in self.fitted()]


__all__ = ["AdapterStore", "ServedAdapter", "ServedAdapters"]
