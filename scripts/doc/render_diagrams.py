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
"""Render the diagrams of `docs/assets/diagrams/` and check they are current.

    uv run python scripts/doc/render_diagrams.py            # check, exit 1 on findings
    uv run python scripts/doc/render_diagrams.py --fix      # render what is stale
    uv run python scripts/doc/render_diagrams.py --fix --all

A diagram is a source and the SVG made from it, side by side with one name:

    <name>.drawio   architecture, placed by hand (draw.io desktop)
    <name>.d2       modules, flows and sequences (D2); shares `_style.d2`
    <name>.svg      what a document embeds; never edited by hand

The last line of an SVG is a stamp with two digests: one of everything the
diagram is made from (its source; for D2 also the style and the icons it
names) and one of the SVG itself. The check compares digests, so CI needs
neither D2 nor draw.io, and a change to the style or to an icon makes every
diagram that uses it stale. A byte comparison of two renders would fail on
fonts alone.

The check also requires that every icon is one `docs/assets/icons/icons.yaml`
lists, with the bytes it lists: a D2 file names icons by path, a draw.io file
embeds them. Decision: ADR 0057.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
DIAGRAMS = Path("docs/assets/diagrams")
ICONS = Path("docs/assets/icons")
REGISTER = "icons.yaml"
_SUFFIXES = (".d2", ".drawio")
_REQUIRED = ("shows", "sha256", "source", "terms")
_RENDER_TIMEOUT_SECONDS = 120
_WORKERS = 4

_STAMP = re.compile(
    r"\n?<!-- render_diagrams source=([0-9a-f]{64}) svg=([0-9a-f]{64}) -->\n\Z")
_D2_IMPORT = re.compile(r"@([\w./-]+)")
_D2_ICON = re.compile(r"^[^#\n]*?\bicon:\s*([^\s;{}]+)", re.MULTILINE)
_DRAWIO_IMAGE = re.compile(r"image=data:image/[\w.+-]+,([A-Za-z0-9+/=]+)")


class RenderError(RuntimeError):
  """A tool is missing or refused a diagram."""


def _sha256(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()


def sources(root: Path) -> list[Path]:
  """The diagram sources; a leading underscore marks a shared D2 file."""
  return sorted(
      path for path in (root / DIAGRAMS).glob("*")
      if path.suffix in _SUFFIXES and not path.name.startswith("_"))


def _d2_inputs(path: Path) -> list[Path]:
  """`path`, the D2 files it imports and the icons they name, in order."""
  found: list[Path] = []
  queue = [path]
  while queue:
    current = queue.pop(0)
    if current in found:
      continue
    found.append(current)
    if current.suffix != ".d2" or not current.is_file():
      continue
    text = current.read_text(encoding="utf-8")
    for name in _D2_IMPORT.findall(text):
      imported = current.parent / name
      queue.append(imported.with_suffix(".d2").resolve())
    for name in _D2_ICON.findall(text):
      queue.append((current.parent / name).resolve())
  return found


def inputs(source: Path) -> list[Path]:
  """Every file the diagram's SVG is made from."""
  return _d2_inputs(source.resolve()) if source.suffix == ".d2" else [source]


def source_digest(source: Path) -> str:
  """One digest of the names and bytes of the diagram's inputs."""
  digest = hashlib.sha256()
  for path in inputs(source):
    data = path.read_bytes()
    digest.update(f"{path.name}\0{len(data)}\0".encode())
    digest.update(data)
  return digest.hexdigest()


def stamp(svg: str, digest: str) -> str:
  """`svg` with its stamp as the last line, in place of an older one."""
  body = _STAMP.sub("", svg).rstrip("\n") + "\n"
  own = _sha256(body.encode())
  return f"{body}<!-- render_diagrams source={digest} svg={own} -->\n"


def svg_problem(source: Path) -> str | None:
  """Why the SVG beside `source` is not its current render, or None."""
  svg = source.with_suffix(".svg")
  if not svg.is_file():
    return "not rendered"
  text = svg.read_text(encoding="utf-8")
  found = _STAMP.search(text)
  if not found:
    return "the SVG has no stamp"
  body = text[:found.start()].rstrip("\n") + "\n"
  if _sha256(body.encode()) != found.group(2):
    return "the SVG was edited by hand"
  if source_digest(source) != found.group(1):
    return "the source, the style or an icon changed after the render"
  return None


def load_register(root: Path) -> dict[str, dict[str, str]]:
  path = root / ICONS / REGISTER
  if not path.is_file():
    return {}
  return yaml.safe_load(path.read_text(encoding="utf-8")).get("icons") or {}


def check_icons(root: Path, register: Mapping[str, Mapping[str,
                                                           str]]) -> list[str]:
  """Findings on the icon folder itself: unlisted, changed or missing."""
  findings = []
  folder = root / ICONS
  present = {
      path.name for path in folder.glob("*") if path.suffix in (".svg", ".png")
  }
  for name in sorted(present - set(register)):
    findings.append(f"{ICONS / name}: not listed in {REGISTER}")
  for name, entry in sorted(register.items()):
    lacks = [key for key in _REQUIRED if not entry.get(key)]
    if lacks:
      missing = ", ".join(lacks)
      findings.append(f"{ICONS / REGISTER}: {name} lacks {missing}")
    if name not in present:
      findings.append(f"{ICONS / REGISTER}: {name} is listed but missing")
    elif _sha256((folder / name).read_bytes()) != entry.get("sha256"):
      findings.append(f"{ICONS / name}: its bytes are not the listed ones")
  return findings


def _check_used_icons(root: Path, source: Path,
                      digests: Iterable[str]) -> list[str]:
  """Icons a diagram uses that the register does not hold."""
  rel = source.relative_to(root)
  known = set(digests)
  if source.suffix == ".drawio":
    unknown = 0
    for data in _DRAWIO_IMAGE.findall(source.read_text(encoding="utf-8")):
      try:
        unknown += _sha256(base64.b64decode(data, validate=True)) not in known
      except binascii.Error:
        unknown += 1
    return [f"{rel}: {unknown} embedded image(s) not in {ICONS}"
           ] if unknown else []
  findings = []
  for path in inputs(source):
    if not path.is_file():
      findings.append(f"{rel}: names a missing file, {path.name}")
    elif path.suffix != ".d2" and _sha256(path.read_bytes()) not in known:
      findings.append(f"{rel}: {path.name} is not an icon of {ICONS}")
  return findings


def check(root: Path) -> list[str]:
  """One line per problem; an empty list when every diagram is current."""
  register = load_register(root)
  findings = check_icons(root, register)
  digests = [entry.get("sha256", "") for entry in register.values()]
  names: dict[str, Path] = {}
  for source in sources(root):
    rel = source.relative_to(root)
    if source.stem in names:
      findings.append(f"{rel}: the name is taken by {names[source.stem].name}")
    names[source.stem] = source
    used = _check_used_icons(root, source, digests)
    findings.extend(used)
    if any("missing file" in line for line in used):
      continue
    problem = svg_problem(source)
    if problem:
      findings.append(f"{rel}: {problem}")
  for svg in sorted((root / DIAGRAMS).glob("*.svg")):
    if svg.stem not in names:
      findings.append(f"{svg.relative_to(root)}: has no source beside it")
  return findings


def _command(source: Path, out: Path) -> list[str]:
  if source.suffix == ".d2":
    return ["d2", str(source), str(out)]
  return [
      "drawio", "--export", "--format", "svg", "--embed-svg-images", "--theme",
      "light", "--border", "8", "--output",
      str(out),
      str(source)
  ]


def render(source: Path) -> None:
  """Write the stamped SVG beside `source`."""
  digest = source_digest(source)
  with tempfile.TemporaryDirectory(prefix="sdfb-diagram-") as scratch:
    out = Path(scratch) / (source.stem + ".svg")
    command = _command(source, out)
    try:
      done = subprocess.run(
          command,
          capture_output=True,
          text=True,
          timeout=_RENDER_TIMEOUT_SECONDS,
          check=False)
    except FileNotFoundError as error:
      package = {"drawio": "--cask drawio"}.get(command[0], command[0])
      raise RenderError(f"{command[0]} is not installed: "
                        f"brew install {package}") from error
    except subprocess.TimeoutExpired as error:
      raise RenderError(f"{source.name}: {command[0]} did not end in "
                        f"{_RENDER_TIMEOUT_SECONDS} s") from error
    # draw.io exits 0 on some failures: the file is the evidence.
    if done.returncode or not out.is_file():
      raise RenderError(f"{source.name}: {(done.stderr or done.stdout)[-600:]}")
    svg = out.read_text(encoding="utf-8")
  source.with_suffix(".svg").write_text(stamp(svg, digest), encoding="utf-8")


def render_all(chosen: Sequence[Path]) -> list[str]:
  """Render `chosen`: D2 files side by side, draw.io files one at a time
  (two draw.io processes share one profile directory)."""
  errors = []

  def attempt(source: Path) -> str | None:
    try:
      render(source)
    except RenderError as error:
      return str(error)
    print(f"rendered {source.stem}.svg", flush=True)
    return None

  with ThreadPoolExecutor(_WORKERS) as pool:
    jobs = [pool.submit(attempt, s) for s in chosen if s.suffix == ".d2"]
    errors += [attempt(s) for s in chosen if s.suffix == ".drawio"]
    errors += [job.result() for job in jobs]
  return [error for error in errors if error]


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument(
      "--fix", action="store_true", help="render the diagrams that are stale")
  parser.add_argument(
      "--all", action="store_true", help="with --fix, render every diagram")
  parser.add_argument("--root", type=Path, default=_REPO_ROOT)
  args = parser.parse_args(argv)
  root = args.root.resolve()
  if args.fix:
    errors = render_all(
        [s for s in sources(root) if args.all or svg_problem(s)])
    for error in errors:
      print(error, file=sys.stderr)
    if errors:
      return 1
  findings = check(root)
  for finding in findings:
    print(finding)
  print(f"diagrams: {len(sources(root))} checked, {len(findings)} finding(s)")
  return 1 if findings else 0


if __name__ == "__main__":
  sys.exit(main())
