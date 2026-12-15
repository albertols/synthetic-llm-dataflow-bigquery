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
"""The launcher runs with what the model can run with (ADR 0055): the GPU
and the dtype the compatibility registry decides replace the ones a launch
asked for and cannot use, and the launch says so.

What is pinned:

  - a compatible value the launch asked for is kept, default or not
  - an incompatible GPU or dtype is replaced in the resolved config, so the
    record, the adapter keys and the model client take what runs
  - the context is reported and left as asked (an adapter's key holds it)
  - a job launched on a cheaper card than the model needs is stopped

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import logging

import pytest
from sdfb_beam.cli import compatibility as serving
from sdfb_beam.cli.run_pipeline import config_of, parse_args

_MODELS = "gs://models/synthetic/models"
GEMMA = f"{_MODELS}/gemma4/e4b-it/v1/"
QWEN3 = f"{_MODELS}/qwen3/4b-instruct-2507/v1/"
QWEN7 = f"{_MODELS}/qwen2.5/7b-instruct/v1/"
TINYLLAMA = f"{_MODELS}/tinyllama/1.1b-chat/v1/"
UNREGISTERED = f"{_MODELS}/other/thing/v1/"


def _args(model_uri: str, *more: str):
  args, _ = parse_args([
      "--reference_table=p.d.t", "--landing_table=p.d.landing",
      "--dlq_table=p.d.dlq", "--num_rows=100", "--run_id=r1",
      f"--model_uri={model_uri}", *more
  ])
  return args


def _served(args) -> tuple[str, str, str]:
  return args.gpu, args.vllm_dtype, str(args.vllm_max_model_len)


@pytest.mark.parametrize("model, flags, served, keys", [
    (GEMMA, [], ("l4", "bfloat16", "8192"), []),
    (GEMMA, ["--gpu=t4"], ("l4", "bfloat16", "8192"), ["serving.gpu"]),
    (GEMMA, ["--vllm_dtype=float16"],
     ("l4", "bfloat16", "8192"), ["serving.vllm_dtype"]),
    (QWEN3, ["--gpu=t4"], ("t4", "float16", "8192"), []),
    (QWEN3, ["--gpu=t4", "--vllm_dtype=bfloat16"],
     ("t4", "float16", "8192"), ["serving.vllm_dtype"]),
    (QWEN3, ["--gpu=l4", "--vllm_dtype=float16"],
     ("l4", "float16", "8192"), []),
    (QWEN3, ["--gpu=a100"], ("a100", "bfloat16", "8192"), []),
    (QWEN7, ["--gpu=t4"], ("l4", "bfloat16", "8192"), ["serving.gpu"]),
    (TINYLLAMA, [], ("l4", "bfloat16", "8192"), ["serving.vllm_max_model_len"]),
    (TINYLLAMA, ["--vllm_max_model_len=2048"], ("l4", "bfloat16", "2048"), []),
    (UNREGISTERED, ["--gpu=t4", "--vllm_dtype=auto"],
     ("t4", "auto", "8192"), []),
])
def test_a_launch_runs_with_what_its_model_can(model, flags, served, keys):
  args = _args(model, *flags)
  assert _served(args) == served
  assert [a.key for a in args.serving_resolution.adjustments] == keys
  # The config is the launch's from here on: the record and the keys.
  assert config_of(args).serving.gpu == served[0]


def test_the_context_is_reported_and_left_as_asked():
  args = _args(TINYLLAMA)
  decided = args.serving_resolution
  assert (decided.context, decided.native_context) == (2048, 2048)
  assert config_of(args).serving.vllm_max_model_len == "8192"


def test_a_fake_client_is_not_put_to_the_registry():
  args = _args(GEMMA, "--client_type=fake", "--gpu=t4")
  assert args.serving_resolution is None
  assert args.gpu == "t4"


def test_the_local_server_takes_the_context_only():
  args = _args("models/tinyllama-1.1b-chat/v1", "--client_type=vllm_local",
               "--gpu=t4", "--vllm_dtype=bfloat16")
  assert (args.gpu, args.vllm_dtype) == ("t4", "bfloat16")
  assert [a.key for a in args.serving_resolution.adjustments
         ] == ["serving.vllm_max_model_len"]


def test_the_decision_is_logged_and_recorded(caplog):
  args = _args(GEMMA, "--gpu=t4")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    serving.log(args.serving_resolution, config_of(args))
  resolved = next(r for r in caplog.records if "serving_resolved" in r.message)
  assert "model=gemma4_e4b" in resolved.message and "gpu=l4" in resolved.message
  adjusted = next(r for r in caplog.records if "serving_adjusted" in r.message)
  assert adjusted.levelno == logging.WARNING
  assert "requested=t4" in adjusted.message
  assert serving.record(args.serving_resolution) == [{
      "key": "serving.gpu",
      "requested": "t4",
      "effective": "l4",
      "reason": args.serving_resolution.adjustments[0].reason,
  }]
  assert serving.record(_args(GEMMA).serving_resolution) == []


def test_pools_on_a_short_context_are_said(caplog):
  args = _args(TINYLLAMA, "--engine=b2_library")
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    serving.log(args.serving_resolution, config_of(args))
  assert "serving_note" in caplog.text and "2,048 tokens" in caplog.text
  # b5 writes its own text by default: no pool is asked of the model.
  quiet = _args(TINYLLAMA, "--engine=b5_nemo_safe_synthesizer")
  assert not any("pool" in note for note in quiet.serving_resolution.notes)


_T4 = "worker_accelerator=type:nvidia-tesla-t4;count:1;install-nvidia-driver"
_L4 = "worker_accelerator=type:nvidia-l4;count:1;install-nvidia-driver"
_A100 = "worker_accelerator=type:nvidia-tesla-a100;count:1;install-nvidia-driver"


def test_a_job_on_a_cheaper_card_than_the_model_needs_is_stopped():
  config = config_of(_args(GEMMA, "--gpu=t4"))
  with pytest.raises(SystemExit, match="launch it with gpu=l4"):
    serving.check_accelerator(config, ["use_runner_v2", _T4])


@pytest.mark.parametrize("experiments, said", [
    ([_L4], False),
    ([], False),
    (None, False),
    ([_A100], True),
    (["worker_accelerator=type:nvidia-a100-80gb;count:1"], True),
])
def test_any_other_card_is_left_and_said(caplog, experiments, said):
  config = config_of(_args(GEMMA))
  with caplog.at_level(logging.INFO, logger="sdfb.milestone"):
    serving.check_accelerator(config, experiments)
  assert ("accelerator_mismatch" in caplog.text) == said


def test_a_fake_launch_has_no_card_to_check():
  config = config_of(_args(GEMMA, "--client_type=fake", "--gpu=l4"))
  serving.check_accelerator(config, [_T4])
