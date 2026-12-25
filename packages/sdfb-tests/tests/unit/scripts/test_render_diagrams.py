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
"""`scripts/doc/render_diagrams.py`: is a committed SVG its source's render?

The check runs in CI with neither D2 nor draw.io, so each test here writes
the SVG a tool would have written and stamps it. No tool is started.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).parents[5] / "scripts" / "doc" / "render_diagrams.py"
_spec = importlib.util.spec_from_file_location("render_diagrams", _SCRIPT)
diagrams = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = diagrams
_spec.loader.exec_module(diagrams)

_ICON = b"<svg>icon</svg>"


@pytest.fixture(name="repo")
def _repo(tmp_path: Path) -> Path:
  """A repository with one style, one icon and one current D2 diagram."""
  folder = tmp_path / diagrams.DIAGRAMS
  icons = tmp_path / diagrams.ICONS
  folder.mkdir(parents=True)
  icons.mkdir(parents=True)
  (icons / "box.svg").write_bytes(_ICON)
  _register(tmp_path, {"box.svg": _ICON})
  (folder / "_style.d2").write_text("classes: {}\n", encoding="utf-8")
  (folder / "flow.d2").write_text(
      "...@_style\na: {icon: ../icons/box.svg}\n", encoding="utf-8")
  _rendered(folder / "flow.d2")
  return tmp_path


def _register(root: Path, icons: dict[str, bytes]) -> None:
  entries = {
      name: {
          "shows": "a box",
          "sha256": hashlib.sha256(data).hexdigest(),
          "source": "drawn here",
          "terms": "ours",
      } for name, data in icons.items()
  }
  (root / diagrams.ICONS / diagrams.REGISTER).write_text(
      yaml.safe_dump({"icons": entries}), encoding="utf-8")


def _rendered(source: Path) -> None:
  source.with_suffix(".svg").write_text(
      diagrams.stamp("<svg/>\n", diagrams.source_digest(source)),
      encoding="utf-8")


def test_a_current_diagram_has_no_finding(repo):
  assert diagrams.check(repo) == []


@pytest.mark.parametrize("changed", [
    "docs/assets/diagrams/flow.d2",
    "docs/assets/diagrams/_style.d2",
])
def test_a_changed_source_or_style_makes_the_svg_stale(repo, changed):
  path = repo / changed
  path.write_text(path.read_text() + "# more\n", encoding="utf-8")
  assert diagrams.check(repo) == [
      "docs/assets/diagrams/flow.d2: the source, the style or an icon "
      "changed after the render"
  ]


def test_a_replaced_icon_makes_the_svg_stale(repo):
  new = b"<svg>new</svg>"
  (repo / diagrams.ICONS / "box.svg").write_bytes(new)
  _register(repo, {"box.svg": new})
  assert "changed after the render" in "\n".join(diagrams.check(repo))


def test_a_hand_edited_svg_is_named(repo):
  svg = repo / diagrams.DIAGRAMS / "flow.svg"
  svg.write_text(svg.read_text().replace("<svg/>", "<svg>x</svg>"))
  assert diagrams.check(repo) == [
      "docs/assets/diagrams/flow.d2: the SVG was edited by hand"
  ]


def test_a_missing_svg_and_an_svg_with_no_source(repo):
  folder = repo / diagrams.DIAGRAMS
  (folder / "flow.svg").rename(folder / "other.svg")
  assert diagrams.check(repo) == [
      "docs/assets/diagrams/flow.d2: not rendered",
      "docs/assets/diagrams/other.svg: has no source beside it",
  ]


def test_an_unlisted_icon_and_a_changed_one(repo):
  icons = repo / diagrams.ICONS
  (icons / "extra.png").write_bytes(b"png")
  assert "extra.png: not listed" in "\n".join(diagrams.check(repo))
  (icons / "extra.png").unlink()
  (icons / "box.svg").write_bytes(b"<svg>altered</svg>")
  assert "its bytes are not the listed ones" in "\n".join(diagrams.check(repo))


def test_a_d2_file_that_names_a_missing_icon(repo):
  source = repo / diagrams.DIAGRAMS / "flow.d2"
  source.write_text("a: {icon: ../icons/none.svg}\n", encoding="utf-8")
  assert diagrams.check(repo) == [
      "docs/assets/diagrams/flow.d2: names a missing file, none.svg"
  ]


@pytest.mark.parametrize(("data", "found"), [(_ICON, 0), (b"other", 1)])
def test_a_drawio_file_embeds_only_listed_icons(repo, data, found):
  source = repo / diagrams.DIAGRAMS / "map.drawio"
  image = base64.b64encode(data).decode()
  source.write_text(
      f'<mxCell style="shape=image;image=data:image/svg+xml,{image};"/>',
      encoding="utf-8")
  _rendered(source)
  assert len(diagrams.check(repo)) == found


def test_stamping_twice_keeps_one_stamp():
  once = diagrams.stamp("<svg/>", "a" * 64)
  assert diagrams.stamp(once, "a" * 64) == once


def test_a_missing_tool_says_how_to_install_it(repo, monkeypatch):
  monkeypatch.setenv("PATH", "")
  with pytest.raises(diagrams.RenderError, match="brew install d2"):
    diagrams.render(repo / diagrams.DIAGRAMS / "flow.d2")
