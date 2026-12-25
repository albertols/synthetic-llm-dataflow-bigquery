#!/usr/bin/env python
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
"""What a record's guide lets the model write, per structured-output backend.

    uv run python scripts/local/guide_probe.py
    uv run python scripts/local/guide_probe.py --model models/smollm3-3b/v1

`nemo.record_guide: schema` has the model server hold each completion to
one record's JSON Schema (ADR 0054 D13). Which texts that allows is the
server's grammar library's business, and it differs by library and by how
vLLM calls it: whether a record may hold spaces and line breaks, and how
many decimals a number with a range may have. An adapter is taught compact
records with up to ten decimals (pandas' `to_json`), so a guide that allows
whitespace and stops a number at six decimals leaves the model, after the
sixth, a comma it never saw there or whitespace; it writes whitespace until
its tokens run out (ADR 0054 D15).

This script asks the libraries themselves, with no model and no server: it
compiles one record schema the way each vLLM release does and feeds each
grammar a few texts. It runs in the local server's own Python (the one
beside the `vllm` executable), which has both libraries; this repository's
environment has neither, so the script starts itself again there.

Read it before changing `GUIDE_SERVER_CONFIG`
(`sdfb_core.engines.b5_nemo_safe_synthesizer.engine`), and after a new
vLLM release: the rows must still say that the configured backend accepts
`compact` and `ten decimals` and refuses both runs.

Design: docs/DESIGN.md §1 Architecture; §2 Engines
(ADR 0047, 0054).
"""

# The grammar libraries and the tokenizer exist only in the model server's
# Python, where `_inside` runs: they are imported there, not at the top.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "models/tinyllama-1.1b-chat/v1"
SERVER_BIN_ENV = "SDFB_VLLM_LOCAL_BIN"

# One record of the shape `parse.record_schema` writes: a number and a
# nullable integer with the reference sample's range, a category, a text.
SCHEMA = {
    "type": "object",
    "properties": {
        "a": {
            "type": "number",
            "minimum": 0,
            "maximum": 1000.5
        },
        "b": {
            "anyOf": [{
                "type": "integer",
                "minimum": 0,
                "maximum": 99
            }, {
                "type": "null"
            }]
        },
        "c": {
            "enum": ["x", "y", None]
        },
        "d": {
            "type": "string"
        },
    },
    "required": ["a", "b", "c", "d"],
    "additionalProperties": False,
}
# A whole record, or the start of one: a grammar accepts a start when the
# model could have written it so far.
TEXTS = {
    "compact (as the adapter is taught)":
        '{"a":12.5,"b":null,"c":"x","d":"hi"}',
    "a space after each comma and colon":
        '{"a": 12.5, "b": null, "c": "x", "d": "hi"}',
    "six decimals":
        '{"a":12.123456,"b"',
    "ten decimals (pandas writes up to ten)":
        '{"a":12.1234567891,"b"',
    "whitespace run after a number":
        '{"a":12.5   \n   \n   \n',
    "whitespace run after six decimals":
        '{"a":12.123456 \n \n',
}
# How each vLLM release compiles a record schema (`v1/structured_output`).
XGRAMMAR_CALLS = {
    "xgrammar, the server's default (whitespace allowed)": {
        "any_whitespace": True
    },
    "xgrammar, disable_any_whitespace, vLLM 0.26 and 0.30": {
        "any_whitespace": False
    },
    "xgrammar, disable_any_whitespace, vLLM 0.34": {
        "any_whitespace": False,
        "separators": (",", ":")
    },
}
GUIDANCE_CALLS = {
    "guidance, whitespace allowed": True,
    "guidance, disable_any_whitespace (what a b5 launch starts)": False,
}


def _server_python() -> str:
  binary = os.environ.get(SERVER_BIN_ENV) or shutil.which("vllm")
  if not binary:
    raise SystemExit(
        "no `vllm` executable on PATH: this probe runs in the local model "
        "server's Python (MAC_SETUP_FROM_SCRATCH.md §11)")
  python = Path(binary).resolve().parent / "python"
  if not python.exists():
    raise SystemExit(f"no Python beside {binary}")
  return str(python)


def _token_ids(tokenizer, text: str) -> list[int]:
  # A tokenizer may mark a text's first token with a leading space:
  # tokenize behind a letter and drop the letter.
  lead = tokenizer.encode("x", add_special_tokens=False)
  ids = tokenizer.encode("x" + text, add_special_tokens=False)
  return ids[len(lead):]


def _xgrammar(tokenizer) -> dict[str, dict[str, bool]]:
  import xgrammar

  info = xgrammar.TokenizerInfo.from_huggingface(
      tokenizer, vocab_size=len(tokenizer))
  compiler = xgrammar.GrammarCompiler(info)
  out = {}
  for label, kwargs in XGRAMMAR_CALLS.items():
    compiled = compiler.compile_json_schema(json.dumps(SCHEMA), **kwargs)
    out[label] = {
        name: bool(xgrammar.GrammarMatcher(compiled).accept_string(text))
        for name, text in TEXTS.items()
    }
  return out


def _guidance(tokenizer) -> dict[str, dict[str, bool]]:
  import llguidance
  import llguidance.hf

  ll_tokenizer = llguidance.hf.from_tokenizer(tokenizer)
  out = {}
  for label, flexible in GUIDANCE_CALLS.items():
    grammar = llguidance.LLMatcher.grammar_from_json_schema(
        json.dumps(SCHEMA), defaults={"whitespace_flexible": flexible})
    accepted = {}
    for name, text in TEXTS.items():
      matcher = llguidance.LLMatcher(ll_tokenizer, grammar)
      accepted[name] = all(
          matcher.consume_token(token) for token in _token_ids(tokenizer, text))
    out[label] = accepted
  return out


def _inside(model: str) -> int:
  """The probe itself, in the server's Python."""
  from importlib.metadata import version

  from transformers import AutoTokenizer

  tokenizer = AutoTokenizer.from_pretrained(model)
  releases = " · ".join(
      f"{package} {version(package)}" for package in ("vllm", "xgrammar",
                                                      "llguidance"))
  print(f"{releases} · tokenizer of {model}")
  width = max(len(name) for name in TEXTS)
  for label, accepted in {
      **_xgrammar(tokenizer),
      **_guidance(tokenizer)
  }.items():
    print(f"\n{label}")
    for name, ok in accepted.items():
      verdict = "accepts" if ok else "REFUSES"
      print(f"  {name:<{width}}  {verdict}")
  return 0


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument(
      "--model",
      default=DEFAULT_MODEL,
      help="a model directory: its tokenizer is the one the grammars are "
      "compiled for")
  parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
  args = parser.parse_args(argv)
  model = str((REPO / args.model).resolve())
  if args.inside:
    return _inside(model)
  # -I: the server's Python must not import this repository's packages.
  done = subprocess.run(
      [_server_python(), "-I", __file__, "--inside", "--model", model],
      check=False)
  return done.returncode


if __name__ == "__main__":
  sys.exit(main())
