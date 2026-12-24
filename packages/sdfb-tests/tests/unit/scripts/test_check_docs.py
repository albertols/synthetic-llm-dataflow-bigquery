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
"""`scripts/doc/check_docs.py`: links, mermaid counts, unused diagrams."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).parents[5]
_SCRIPT = _REPO / "scripts" / "doc" / "check_docs.py"
_spec = importlib.util.spec_from_file_location("check_docs", _SCRIPT)
docs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = docs
_spec.loader.exec_module(docs)

_MERMAID = "```mermaid\nflowchart LR\n```\n"


@pytest.mark.parametrize(("heading", "anchor"), [
    ("3. Serving: a vLLM server", "3-serving-a-vllm-server"),
    ("CPU/GPU split & vLLM serving", "cpugpu-split--vllm-serving"),
    ("`generation_plan` — per-type synthesis",
     "generation_plan--per-type-synthesis"),
    ("See [ADR 0036](x.md) **now**", "see-adr-0036-now"),
    ("6e. `--rag_row_docs_limit`", "6e---rag_row_docs_limit"),
])
def test_slug_is_githubs(heading, anchor):
  assert docs.slug(heading) == anchor


def test_a_repeated_heading_gets_a_number():
  assert docs.anchors("# A\n## A\n```\n# B\n```\n") == {"a", "a-1"}


def _links(text: str, files=("a.md", "docs/b.md", "docs/c.png")) -> list[str]:
  documents = {"a.md": text, "docs/b.md": "# Real heading\n"}
  return docs.check_links(documents, files)


@pytest.mark.parametrize("text", [
    "[b](docs/b.md) [b](docs/b.md#real-heading) [d](docs/) ![c](docs/c.png)",
    "[web](https://example.com/x) [mail](mailto:a@example.com)",
    "# Here\n[up](#here)",
    "`[code](none.md)` and `a span\nover [a line](none.md)`",
    "```\n[fenced](none.md)\n```",
])
def test_good_links_and_code_have_no_finding(text):
  assert not _links(text)


@pytest.mark.parametrize(("text", "finding"), [
    ("\n[b](docs/none.md)", "a.md:2: no such file: docs/none.md"),
    ("[b](docs/b.md#gone)", "a.md:1: no such heading: docs/b.md#gone"),
    ("[up](#gone)", "a.md:1: no such heading: #gone"),
    ('<img src="docs/none.svg">', "a.md:1: no such file: docs/none.svg"),
    ("[![badge](https://x.y/z)](NONE)", "a.md:1: no such file: NONE"),
    ("[ref]: docs/none.md", "a.md:1: no such file: docs/none.md"),
])
def test_a_broken_link_is_named_with_its_line(text, finding):
  assert _links(text) == [finding]


def test_mermaid_may_only_go_down():
  counts = docs.mermaid_counts({"a.md": _MERMAID * 2, "b.md": "text"})
  assert counts == {"a.md": 2}
  assert docs.check_mermaid(counts, {"a.md": 2}) == []
  assert "2 mermaid block(s), 1 allowed" in docs.check_mermaid(
      counts, {"a.md": 1})[0]
  assert "--fix" in docs.check_mermaid(counts, {"a.md": 3})[0]


def test_fix_lowers_a_count_and_never_raises_one():
  config = ("# kept\nplain_english:\n  - x.md\nmermaid_allowed:\n"
            "  a.md: 2\n  b.md: 1\n  c.md: 1\n")
  lowered = docs.lower_counts(config, {"a.md": 1, "c.md": 9, "new.md": 4})
  assert lowered == ("# kept\nplain_english:\n  - x.md\nmermaid_allowed:\n"
                     "  a.md: 1\n  c.md: 1\n")


def test_a_diagram_that_no_document_shows():
  files = ["docs/assets/diagrams/a.svg", "docs/assets/diagrams/b.svg"]
  found = docs.check_shown({"x.md": "![a](docs/assets/diagrams/a.svg)"}, files)
  assert found == ["docs/assets/diagrams/b.svg: no document shows it"]


def test_a_target_git_ignores_is_not_held(tmp_path):
  subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
  (tmp_path / ".gitignore").write_text("private.md\n")
  (tmp_path / "private.md").write_text("x")
  (tmp_path / "public.md").write_text("x")
  assert docs.list_files(tmp_path) == [".gitignore", "public.md"]


def test_english_with_no_listed_file_passes_without_vale(tmp_path, monkeypatch):
  monkeypatch.setenv("PATH", "")
  assert docs.run_vale(tmp_path, []) == 0
