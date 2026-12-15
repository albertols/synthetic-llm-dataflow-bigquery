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
"""The serving compatibility registry and what it decides (ADR 0055).

What is pinned:

  - the registry reads, and its GPU profiles, families and models agree
    with the rest of the repository (the config's GPU values, NeMo's family
    order, the staging catalogue `config/models.yml`)
  - a checkpoint's context is the lower bound of vLLM's rule: the smallest
    position limit of config.json and the tokenizer, nested configs read
  - the model is the anchor: a dtype, a context and a GPU it cannot run
    with give way, cheapest first; what it can run with is kept
  - a registry no entry of which fits is refused at load

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
# Test module: an empty tuple is compared as one, to say what is expected.
# pylint: disable=use-implicit-booleaness-not-comparison

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest
import yaml
from sdfb_core.compatibility import (IncompatibleError, Request,
                                     checkpoint_facts, compatible_gpus,
                                     fit_context, load_registry, native_context,
                                     registry, resolve)
from sdfb_core.compatibility.facts import MIN_POOL_CONTEXT, capped_context
from sdfb_core.compatibility.registry import REGISTRY_YAML
from sdfb_core.config.model import DTYPE_OF_GPU, GpuProfile
from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import (
    BASE_FAMILIES,
    base_family,
)

_REPO = Path(__file__).resolve().parents[5]
_MODELS = "gs://models/synthetic/models"
REG = registry()


def _uri(path: str) -> str:
  return f"{_MODELS}/{path}/v1/"


# -- the registry ------------------------------------------------------------
def test_the_gpu_profiles_are_the_configs():
  assert set(REG.gpus) == set(get_args(GpuProfile))
  assert DTYPE_OF_GPU == {"l4": "bfloat16", "t4": "float16", "a100": "bfloat16"}
  assert [gpu.name for gpu in REG.by_cost] == ["t4", "l4", "a100"]
  assert [gpu.bfloat16 for gpu in REG.by_cost] == [False, True, True]


def test_nemos_families_are_in_the_order_it_looks_for_them():
  assert REG.nemo_families == BASE_FAMILIES == ("tinyllama", "qwen", "llama32",
                                                "smollm2", "smollm3", "mistral",
                                                "nemotron", "granite")


@pytest.mark.parametrize(
    "model", list(REG.models.values()), ids=lambda m: m.name)
def test_a_model_is_found_by_its_path_and_its_family(model):
  uri = _uri(model.path)
  assert REG.model_of(uri) is model
  assert REG.family_of(uri).name == model.family
  # A checkout's directory: dashes for slashes, as `models/` holds them.
  directory = model.path.replace("/", "-")
  assert REG.model_of(f"models/{directory}/v1") is model
  if REG.family(model.family).nemo:
    assert base_family(uri) == model.family


def test_the_staging_catalogue_names_models_the_registry_holds():
  catalogue = yaml.safe_load(
      (_REPO / "config" / "models.yml").read_text(encoding="utf-8"))
  for key, entry in catalogue["models"].items():
    uri = entry["gcs_uri"].replace("{bucket}", "models")
    assert REG.family_of(uri) is not None, key
    if key != "gemma4_26b_a4b_awq":  # never staged: its family speaks for it
      assert REG.model_of(uri) is not None, key


def test_a_bucket_name_decides_nothing():
  uri = "gs://gemma-and-tinyllama/synthetic/models/qwen3/4b-instruct-2507/v1/"
  assert REG.family_of(uri).name == "qwen"
  assert REG.family_of("gs://qwen-bucket/synthetic/models/m/v1/") is None


def _registry_text(**changes) -> str:
  data = yaml.safe_load(REGISTRY_YAML.read_text(encoding="utf-8"))
  for dotted, value in changes.items():
    target = data
    *parents, leaf = dotted.split("__")
    for parent in parents:
      target = target[parent]
    target[leaf] = value
  return yaml.safe_dump(data)


@pytest.mark.parametrize("changes, message", [
    ({
        "registry_version": 2
    }, "registry_version"),
    ({
        "gpus__t4__cost_rank": 2
    }, "cost_rank"),
    ({
        "models__smollm3_3b__family": "qwen"
    }, "does not name its family"),
    ({
        "models__smollm3_3b__path": "tinyllama/smollm3-3b"
    }, "NeMo Safe Synthesizer reads"),
    ({
        "models__smollm3_3b__family": "bert"
    }, "no family"),
])
def test_a_registry_that_contradicts_itself_is_refused(tmp_path, changes,
                                                       message):
  path = tmp_path / "registry.yaml"
  path.write_text(_registry_text(**changes), encoding="utf-8")
  with pytest.raises(ValueError, match=message):
    load_registry(path)


# -- a checkpoint's own facts ------------------------------------------------
@pytest.mark.parametrize(
    "config, tokenizer, context",
    [
        ({
            "max_position_embeddings": 2048
        }, {
            "model_max_length": 2048
        }, 2048),
        ({
            "max_position_embeddings": 65536
        }, {
            "model_max_length": 131072
        }, 65536),
        ({
            "max_position_embeddings": 32768
        }, {
            "model_max_length": 4096
        }, 4096),
        # A tokenizer with no limit writes a huge number.
        ({
            "max_position_embeddings": 32768
        }, {
            "model_max_length": 10**30
        }, 32768),
        # A multimodal checkpoint keeps the language model's config nested.
        ({
            "text_config": {
                "max_position_embeddings": 131072
            }
        }, None, 131072),
        # A RoPE factor is never multiplied in: the lower bound of every release.
        ({
            "max_position_embeddings": 8192,
            "rope_scaling": {
                "factor": 4.0,
                "type": "linear"
            }
        }, None, 8192),
        ({
            "n_positions": 1024,
            "max_position_embeddings": 4096
        }, None, 1024),
        ({}, None, None),
        ({
            "max_position_embeddings": True
        }, {}, None),
    ])
def test_a_checkpoints_context_is_its_smallest_limit(config, tokenizer,
                                                     context):
  assert native_context(config, tokenizer) == context


def test_facts_are_read_from_a_checkpoints_directory(tmp_path):
  assert checkpoint_facts(tmp_path) is None
  (tmp_path / "config.json").write_text(
      json.dumps({
          "model_type": "llama",
          "torch_dtype": "bfloat16",
          "max_position_embeddings": 2048
      }))
  (tmp_path / "tokenizer_config.json").write_text("not json")
  facts = checkpoint_facts(tmp_path)
  assert (facts.context, facts.dtype, facts.model_type) == (2048, "bfloat16",
                                                            "llama")


@pytest.mark.parametrize("requested, native, served", [(8192, 2048, 2048),
                                                       (2048, 8192, 2048),
                                                       (8192, None, 8192),
                                                       (None, 2048, None)])
def test_a_context_is_capped_never_raised(requested, native, served):
  assert capped_context(requested, native) == served


@pytest.mark.parametrize("name", [
    "tinyllama-1.1b-chat", "smollm3-3b", "gemma-4-e4b-it",
    "qwen-2.5-7b-instruct"
])
def test_the_registry_says_what_a_local_checkpoint_says(name):
  folder = _REPO / "models" / name / "v1"
  facts = checkpoint_facts(folder)
  if facts is None:
    pytest.skip(f"{folder} is not on this machine")
  model = REG.model_of(str(folder))
  assert model is not None
  assert (model.context, model.dtype) == (facts.context, facts.dtype)


# -- what a launch serves with -------------------------------------------------
@pytest.mark.parametrize("path, gpus", [
    ("gemma4/e4b-it", ("l4", "a100")),
    ("qwen3/4b-instruct-2507", ("t4", "l4", "a100")),
    ("qwen2.5/7b-instruct", ("l4", "a100")),
    ("mistral/7b-instruct-v0.3", ("l4", "a100")),
    ("smollm3/3b", ("t4", "l4", "a100")),
    ("tinyllama/1.1b-chat", ("t4", "l4", "a100")),
])
def test_the_profiles_a_model_runs_on_are_cheapest_first(path, gpus):
  model = REG.model_of(_uri(path))
  assert compatible_gpus(REG, REG.family(model.family), model) == gpus


def _decide(path: str, gpu: str, dtype=None, context=8192, pools=False):
  return resolve(
      Request(
          model_uri=_uri(path),
          gpu=gpu,
          dtype=dtype,
          context=context,
          pools=pools))


def _changed(decision) -> dict[str, tuple[str, str]]:
  return {a.key: (a.requested, a.effective) for a in decision.adjustments}


def test_a_gpu_the_model_cannot_run_on_gives_way_to_the_cheapest_that_can():
  gemma = _decide("gemma4/e4b-it", "t4")
  assert (gemma.gpu, gemma.dtype) == ("l4", None)
  assert _changed(gemma) == {"serving.gpu": ("t4", "l4")}
  assert "bfloat16 only" in gemma.adjustments[0].reason
  big = _decide("qwen2.5/7b-instruct", "t4")
  assert _changed(big) == {"serving.gpu": ("t4", "l4")}
  assert "do not fit" in big.adjustments[0].reason


@pytest.mark.parametrize("path, gpu, dtype", [
    ("gemma4/e4b-it", "l4", None),
    ("gemma4/e4b-it", "a100", "bfloat16"),
    ("qwen3/4b-instruct-2507", "t4", "float16"),
    ("qwen3/4b-instruct-2507", "l4", "float16"),
    ("qwen3/4b-instruct-2507", "a100", "auto"),
    ("smollm3/3b", "t4", None),
])
def test_what_the_launch_asked_for_and_works_is_kept(path, gpu, dtype):
  decision = _decide(path, gpu, dtype)
  assert (decision.gpu, decision.dtype, decision.context) == (gpu, dtype, 8192)
  assert decision.adjustments == ()


@pytest.mark.parametrize("path, gpu, asked, served", [
    ("gemma4/e4b-it", "l4", "float16", "bfloat16"),
    ("qwen3/4b-instruct-2507", "t4", "bfloat16", "float16"),
    ("qwen3/4b-instruct-2507", "t4", "auto", "float16"),
])
def test_a_dtype_the_model_or_the_card_cannot_run_gives_way(
    path, gpu, asked, served):
  decision = _decide(path, gpu, asked)
  assert (decision.gpu, decision.dtype) == (gpu, served)
  assert _changed(decision) == {"serving.vllm_dtype": (asked, served)}


def test_the_gpu_moves_first_and_the_dtype_follows_it():
  decision = _decide("gemma4/e4b-it", "t4", "float16")
  assert (decision.gpu, decision.dtype) == ("l4", "bfloat16")
  assert list(_changed(decision)) == ["serving.gpu", "serving.vllm_dtype"]


def test_a_context_above_the_checkpoints_own_is_the_checkpoints():
  short = _decide("tinyllama/1.1b-chat", "l4")
  assert (short.context, short.native_context) == (2048, 2048)
  assert _changed(short) == {"serving.vllm_max_model_len": ("8192", "2048")}
  assert _decide("smollm2/1.7b-instruct", "l4").adjustments == ()
  # No cap asked: the checkpoint's own, and nothing to report.
  native = _decide("smollm3/3b", "l4", context=None)
  assert (native.context, native.adjustments) == (65536, ())


def test_pools_on_a_context_too_short_for_them_are_said_not_refused():
  with_pools = _decide("tinyllama/1.1b-chat", "l4", pools=True)
  assert any(f"{MIN_POOL_CONTEXT:,}" in note for note in with_pools.notes)
  assert not any(
      "pool" in note for note in _decide("tinyllama/1.1b-chat", "l4").notes)
  assert _decide("smollm3/3b", "l4", pools=True).notes == ()


def test_float16_nobody_measured_for_a_family_is_said():
  assert any("float16" in n for n in _decide("smollm3/3b", "t4").notes)
  assert _decide("qwen3/4b-instruct-2507", "t4").notes == ()
  assert _decide("smollm3/3b", "l4").notes == ()


def test_a_model_the_registry_does_not_hold_is_left_alone():
  decision = resolve(
      Request(
          model_uri=_uri("other/thing"), gpu="t4", dtype="auto", context=8192))
  assert (decision.gpu, decision.dtype, decision.context,
          decision.model) == ("t4", "auto", 8192, "")
  assert decision.adjustments == ()


def test_a_model_no_profile_runs_is_refused(tmp_path):
  path = tmp_path / "registry.yaml"
  path.write_text(
      _registry_text(models__gemma4_e4b__load_gib=64.0), encoding="utf-8")
  with pytest.raises(IncompatibleError, match="runs on no GPU profile"):
    resolve(
        Request(model_uri=_uri("gemma4/e4b-it"), gpu="l4"), load_registry(path))


def test_the_memory_arithmetic_is_the_contended_t4s():
  # 2026-07-29: 7.03 GiB of Qwen3 4B on the 9 GiB a contended T4 had left.
  fitted = fit_context(
      8192,
      budget_bytes=int(9.0 * 1024**3),
      weights_bytes=int(7.0 * 1024**3),
      kv_bytes_per_token=147456)
  assert fitted == 5456
