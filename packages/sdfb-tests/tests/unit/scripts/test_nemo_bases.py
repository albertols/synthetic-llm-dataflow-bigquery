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
"""The pinned base models of `b5_nemo_safe_synthesizer`
(`scripts/weights/nemo_bases.py`).

What is pinned:

  - every candidate's bucket path resolves, through the engine's own
    resolver, to the family it is listed under, and the whole URI does too
  - pins are well formed and keys and paths unique
  - a fetch falls back to the next source when one fails, and a weight file
    whose bytes are not the pinned ones is deleted, never kept
  - a file already fetched and still its pinned bytes is not fetched again
  - the compatibility registry holds every candidate, with its context and
    the size of its weights

Design: docs/DESIGN.md §2 Engines (ADR 0054).
"""

# Test module: white-box access is intentional.
# pylint: disable=protected-access

from __future__ import annotations

import hashlib
import importlib.util
import io
import re
import sys
import urllib.error
from pathlib import Path

import pytest

from sdfb_core.compatibility import registry
from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import (
    BASE_FAMILIES,
    base_family,
)

_REPO = Path(__file__).resolve().parents[5]
_SPEC = importlib.util.spec_from_file_location(
    "nemo_bases", _REPO / "scripts" / "weights" / "nemo_bases.py")
assert _SPEC and _SPEC.loader
nb = importlib.util.module_from_spec(_SPEC)
sys.modules["nemo_bases"] = nb
_SPEC.loader.exec_module(nb)


@pytest.mark.parametrize("base", nb.CANDIDATES, ids=lambda b: b.key)
def test_bucket_path_names_its_family(base):
  assert base.family in BASE_FAMILIES
  assert base_family(base.path) == base.family
  uri = f"gs://models-bucket/synthetic/models/{base.path}/"
  assert base_family(uri) == base.family


@pytest.mark.parametrize("base", nb.CANDIDATES, ids=lambda b: b.key)
def test_the_compatibility_registry_holds_every_candidate(base):
  """The registry decides what a launch serves a base with (ADR 0055): its
    entry is the candidate's, to the context and the size of its weights."""
  model = registry().model_of(f"gs://models/synthetic/models/{base.path}/")
  assert model is not None, base.key
  assert (model.name, model.family) == (base.key, base.family)
  assert model.context == base.context
  assert model.weights_gb == base.size_gb


def test_pins_are_well_formed_and_unique():
  keys = [b.key for b in nb.CANDIDATES]
  paths = [b.path for b in nb.CANDIDATES]
  assert len(set(keys)) == len(keys)
  assert len(set(paths)) == len(paths)
  for base in nb.CANDIDATES:
    assert re.fullmatch(r"[0-9a-f]{40}", base.revision), base.key
    assert base.weights, base.key
    assert all(
        re.fullmatch(r"[0-9a-f]{64}", sha) for sha in base.weights.values())
    assert all(name.endswith(".safetensors") for name in base.weights)
    assert "config.json" in base.files
    assert re.fullmatch(r"[a-z0-9.]+/[a-z0-9.-]+/v\d+", base.path), base.key


def _base(weight: bytes):
  return nb.Base(
      key="tinyllama_test",
      hf_repo="org/tiny",
      revision="0" * 40,
      modelscope_repo="mirror/tiny",
      path="tinyllama/test/v1",
      family="tinyllama",
      weights={"model.safetensors": hashlib.sha256(weight).hexdigest()},
      files=("config.json",),
      licence="apache-2.0",
      gated=False,
      context=2048,
      size_gb=0.0,
      gpus="t4",
      known="test",
  )


class _Opener:
  """Serves ``files`` by URL; anything else is a 404. Counts requests."""

  def __init__(self, files):
    self.files = files
    self.urls = []

  def __call__(self, request):
    self.urls.append(request.full_url)
    if request.full_url not in self.files:
      raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None,
                                   None)
    return io.BytesIO(self.files[request.full_url])


def test_fetch_falls_back_to_the_next_source(tmp_path):
  weight = b"weights"
  base = _base(weight)
  ms = "https://ms.example"
  opener = _Opener({
      nb.source_url(base, "modelscope", "config.json", modelscope=ms):
          b"{}",
      nb.source_url(base, "modelscope", "model.safetensors", modelscope=ms):
          weight,
  })
  result = nb.fetch_one(
      base,
      tmp_path,
      nb.SOURCES,
      opener=opener,
      modelscope=ms,
      log=lambda _: None)
  assert result["ok"]
  assert result["served"] == {
      "config.json": "modelscope",
      "model.safetensors": "modelscope"
  }
  assert (tmp_path / base.path / "model.safetensors").read_bytes() == weight
  assert not nb.verify_one(base, tmp_path)


def test_a_weight_that_is_not_the_pinned_bytes_is_deleted(tmp_path):
  base = _base(b"weights")
  opener = _Opener({
      nb.source_url(base, "huggingface", "config.json"): b"{}",
      nb.source_url(base, "huggingface", "model.safetensors"): b"tampered",
  })
  result = nb.fetch_one(
      base, tmp_path, ["huggingface"], opener=opener, log=lambda _: None)
  assert not result["ok"]
  assert result["missing"] == ["model.safetensors"]
  assert "deleted" in result["errors"]["model.safetensors"][0]
  assert not (tmp_path / base.path / "model.safetensors").exists()
  assert not list((tmp_path / base.path).glob("*.part"))


def test_a_file_already_fetched_is_not_fetched_again(tmp_path):
  weight = b"weights"
  base = _base(weight)
  folder = tmp_path / base.path
  folder.mkdir(parents=True)
  (folder / "config.json").write_bytes(b"{}")
  (folder / "model.safetensors").write_bytes(weight)
  opener = _Opener({})
  result = nb.fetch_one(
      base, tmp_path, nb.SOURCES, opener=opener, log=lambda _: None)
  assert result["ok"]
  assert not opener.urls


def test_a_gated_repository_without_a_token_skips_hugging_face(
    tmp_path, monkeypatch):
  monkeypatch.delenv("HF_TOKEN", raising=False)
  weight = b"weights"
  base = nb.dataclasses.replace(_base(weight), gated=True)
  opener = _Opener({
      nb.source_url(base, "modelscope", "config.json"): b"{}",
      nb.source_url(base, "modelscope", "model.safetensors"): weight,
  })
  result = nb.fetch_one(
      base, tmp_path, nb.SOURCES, opener=opener, log=lambda _: None)
  assert result["ok"]
  assert all("huggingface.co" not in url for url in opener.urls)


class _Broken(io.BytesIO):
  """A response that fails half way."""

  def read(self, *args):
    raise urllib.error.URLError("connection reset")


def test_a_download_cut_short_leaves_no_part_file(tmp_path):
  base = _base(b"weights")
  url = nb.source_url(base, "huggingface", "config.json")
  with pytest.raises(urllib.error.URLError):
    nb._download(url, {}, tmp_path / "config.json", lambda _: _Broken())
  assert not list(tmp_path.iterdir())
