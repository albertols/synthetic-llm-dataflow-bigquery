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
"""The adapter store: a manifest is written last and read first.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sdfb_beam.nemo.launch import plan_table
from sdfb_beam.nemo.store import AdapterStore, ServedAdapter, ServedAdapters
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    MANIFEST_NAME,
    failed_manifest,
)

from .conftest import orders_config


def _fit(root: str, rows: list[dict]):
  _, fit = plan_table(orders_config(), rows, [], root=root, client_type="fake")
  return fit


def _fitted_dir(tmp_path: Path, fit, rows: list[dict]) -> Path:
  out = tmp_path / "out"
  fit.trainer.fit(fit.plan, rows, str(out))
  (out / "adapter_model.safetensors").write_bytes(b"weights")
  return out


def test_a_store_needs_a_root():
  with pytest.raises(ValueError, match=r"nemo\.adapters_uri"):
    AdapterStore("")


def test_nothing_is_read_before_the_manifest_is_there(tmp_path, adapters_root,
                                                      rows):
  fit = _fit(adapters_root, rows)
  path = fit.plan.spec.store_path()
  # A fit that died after copying its weights: a directory, no manifest.
  half = Path(fit.store.location(path))
  half.mkdir(parents=True)
  (half / "adapter_model.safetensors").write_bytes(b"half")

  assert fit.store.read_manifest(path) is None

  fit.store.publish(path, str(_fitted_dir(tmp_path, fit, rows)))

  assert fit.store.read_manifest(path) is not None
  assert (half / "adapter_model.safetensors").read_bytes() == b"weights"
  assert not [
      p for p in half.iterdir() if p.name.startswith(MANIFEST_NAME + ".")
  ]


def test_a_directory_without_a_manifest_is_not_published(
    tmp_path, adapters_root, rows):
  fit = _fit(adapters_root, rows)
  empty = tmp_path / "empty"
  empty.mkdir()

  with pytest.raises(FileNotFoundError, match="not a finished fit"):
    fit.store.publish(fit.plan.spec.store_path(), str(empty))


def test_a_remote_store_is_a_gcs_prefix():
  store = AdapterStore("gs://bucket/adapters/")
  assert store.remote
  assert store.location("orders/abc") == "gs://bucket/adapters/orders/abc"


def test_a_server_is_given_the_fitted_adapters_only(tmp_path, adapters_root,
                                                    rows):
  fit = _fit(adapters_root, rows)
  good = ServedAdapter("b5-orders-good", fit.plan.spec.store_path())
  fit.store.publish(good.path, str(_fitted_dir(tmp_path, fit, rows)))
  failed = ServedAdapter("b5-people-failed", "people/0000")
  fit.store.publish_manifest(
      failed.path,
      failed_manifest("0000", "a record needs 9000 tokens").model_dump_json())
  missing = ServedAdapter("b5-items-missing", "items/1111")
  served = ServedAdapters(fit.store, [good, failed, missing], max_rank=32)

  assert served.fitted() == [good]
  # A local store is served in place: nothing is copied.
  assert served.modules(str(tmp_path / "unused")) == [
      (good.name, fit.store.location(good.path))
  ]
  assert not (tmp_path / "unused").exists()


def test_a_file_of_an_adapter_is_read_whole_by_its_head_or_by_its_size(
    tmp_path, adapters_root, rows):
  fit = _fit(adapters_root, rows)
  path = fit.plan.spec.store_path()
  assert fit.store.read_text(path, MANIFEST_NAME) is None
  assert fit.store.read_head(path, "adapter_model.safetensors", 4) is None
  assert fit.store.size_of(path, "adapter_model.safetensors") is None

  fit.store.publish(path, str(_fitted_dir(tmp_path, fit, rows)))

  assert fit.store.read_text(path,
                             MANIFEST_NAME) == fit.store.read_manifest(path)
  # The head of the weights file, never the file.
  assert fit.store.read_head(path, "adapter_model.safetensors", 4) == b"weig"
  assert fit.store.read_head(path, "adapter_model.safetensors",
                             4096) == b"weights"
  assert fit.store.size_of(path, "adapter_model.safetensors") == 7
  assert fit.store.read_text(path, "no_such_file.json") is None
