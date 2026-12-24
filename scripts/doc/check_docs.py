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
"""Check the Markdown of this repository: links, diagrams and English.

    uv run python scripts/doc/check_docs.py             # links and diagrams
    uv run python scripts/doc/check_docs.py --fix       # lower the mermaid counts
    uv run python scripts/doc/check_docs.py --english   # Vale, blocking files only
    uv run python scripts/doc/check_docs.py --english README.md docs/DESIGN.md

What fails:

    links      a relative link or image whose target git does not hold, or
               an anchor that no heading of the target makes
    mermaid    a file with more mermaid blocks than `docs_checks.yaml`
               allows, or fewer (`--fix` lowers the count, never raises it)
    diagrams   an SVG of `docs/assets/diagrams/` that no document shows
    english    an error of the rules in `.github/vale/` in a file listed
               under `plain_english`; name files to try others

Links to the web are not fetched: a gate must not fail because a site is
down. `dsg/` is left out: its links are written for the layout of the
Dataflow Solution Guides, and `scripts/dsg/sync.py` checks them there.
Decision: ADR 0057.
"""

from __future__ import annotations

import argparse
import posixpath
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = "scripts/doc/docs_checks.yaml"
VALE_CONFIG = ".github/vale/vale.ini"
VALE = "vale==3.31.0.0"
_DIAGRAMS = "docs/assets/diagrams/"
_SKIP = ("dsg/",)

_FENCE = re.compile(r"^[ \t>]*(`{3,}|~{3,})[ \t]*([\w-]*)")
# A code span may run over a line end, never over an empty line.
_CODE_SPAN = re.compile(r"(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)",
                        re.DOTALL)
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFERENCE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s+<?([^\s>]+)>?")
_HTML = re.compile(r"\b(?:src|srcset|href)=\"([^\"]+)\"")
_HTML_ANCHOR = re.compile(r"<a\s[^>]*?\b(?:id|name)=\"([^\"]+)\"")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_SCHEME = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.IGNORECASE)


def list_files(root: Path) -> list[str]:
  """Files git holds or would hold: an ignored target is a broken link."""
  listed = subprocess.run([
      "git", "-C",
      str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"
  ],
                          capture_output=True,
                          text=True,
                          check=True).stdout
  return sorted({p for p in listed.split("\0") if p and (root / p).exists()})


def split_fences(text: str) -> tuple[list[tuple[int, str]], Counter[str]]:
  """The numbered lines outside code blocks, and the blocks per language."""
  prose: list[tuple[int, str]] = []
  languages: Counter[str] = Counter()
  fence = ""
  for number, line in enumerate(text.splitlines(), start=1):
    found = _FENCE.match(line)
    if fence:
      if (found and not found.group(2) and found.group(1)[0] == fence[0] and
          len(found.group(1)) >= len(fence)):
        fence = ""
      continue
    if found:
      fence = found.group(1)
      languages[found.group(2).lower()] += 1
      continue
    prose.append((number, line))
  return prose, languages


def slug(heading: str) -> str:
  """The anchor GitHub makes from a heading's text."""
  text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
  text = re.sub(r"<[^>]+>", "", text)
  text = re.sub(r"(?<!\w)[*_]{1,3}(\S(?:.*?\S)?)[*_]{1,3}(?!\w)", r"\1", text)
  text = re.sub(r"[^\w\- ]", "", text.strip().lower())
  return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
  """Every anchor of a Markdown document."""
  found: set[str] = set()
  seen: Counter[str] = Counter()
  for _, line in split_fences(text)[0]:
    found.update(_HTML_ANCHOR.findall(line))
    heading = _HEADING.match(line)
    if heading:
      name = slug(heading.group(2))
      found.add(f"{name}-{seen[name]}" if seen[name] else name)
      seen[name] += 1
  return found


def links(text: str) -> list[tuple[int, str]]:
  """The numbered link and image targets of a document, code left out."""
  prose = split_fences(text)[0]
  if not prose:
    return []
  bare = _CODE_SPAN.sub(lambda span: "\n" * span.group().count("\n"),
                        "\n".join(line for _, line in prose))
  found = []
  for (number, _), line in zip(prose, bare.split("\n"), strict=True):
    for pattern in (_LINK, _REFERENCE, _HTML):
      found.extend((number, target) for target in pattern.findall(line))
  return found


def check_links(documents: Mapping[str, str],
                files: Sequence[str]) -> list[str]:
  """Relative links that do not resolve, as `path:line: problem`."""
  held = set(files)
  for path in files:
    held.update(str(parent) for parent in Path(path).parents)
  cache: dict[str, set[str]] = {}
  findings = []
  for rel, text in documents.items():
    for number, target in links(text):
      if _SCHEME.match(target):
        continue
      path, _, anchor = unquote(target).partition("#")
      if path.startswith("/"):
        found = path.lstrip("/")
      elif path:
        found = posixpath.normpath(posixpath.join(posixpath.dirname(rel), path))
      else:
        found = rel
      if found not in held:
        findings.append(f"{rel}:{number}: no such file: {target}")
      elif anchor and found in documents:
        if found not in cache:
          cache[found] = anchors(documents[found])
        if anchor.lower() not in cache[found]:
          findings.append(f"{rel}:{number}: no such heading: {target}")
  return findings


def mermaid_counts(documents: Mapping[str, str]) -> dict[str, int]:
  counts = {
      rel: split_fences(text)[1]["mermaid"] for rel, text in documents.items()
  }
  return {rel: count for rel, count in counts.items() if count}


def check_mermaid(counts: Mapping[str, int],
                  allowed: Mapping[str, int]) -> list[str]:
  """Files whose mermaid count is not the allowed one."""
  findings = []
  for rel in sorted(set(counts) | set(allowed)):
    have, may = counts.get(rel, 0), allowed.get(rel, 0)
    if have > may:
      findings.append(
          f"{rel}: {have} mermaid block(s), {may} allowed: draw it in "
          f"{_DIAGRAMS} (see the visual-first-documentation skill)")
    elif have < may:
      findings.append(f"{rel}: {have} mermaid block(s) left of {may}: run "
                      "scripts/doc/check_docs.py --fix")
  return findings


def check_shown(documents: Mapping[str, str],
                files: Sequence[str]) -> list[str]:
  """Rendered diagrams that no document shows."""
  shown = {
      posixpath.basename(target.partition("#")[0])
      for text in documents.values()
      for _, target in links(text)
  }
  return [
      f"{path}: no document shows it" for path in files
      if path.startswith(_DIAGRAMS) and path.endswith(".svg") and
      posixpath.basename(path) not in shown
  ]


def lower_counts(config_text: str, counts: Mapping[str, int]) -> str:
  """`config_text` with each mermaid count lowered to what is left."""
  out = []
  inside = False
  for line in config_text.splitlines(keepends=True):
    if re.match(r"^\S", line):
      inside = line.startswith("mermaid_allowed:")
    entry = re.match(r"^(  )(\S+): (\d+)$", line.rstrip("\n"))
    if inside and entry:
      have = min(counts.get(entry.group(2), 0), int(entry.group(3)))
      if have:
        out.append(f"  {entry.group(2)}: {have}\n")
      continue
    out.append(line)
  return "".join(out)


def run_vale(root: Path, paths: Sequence[str]) -> int:
  """Vale's own exit status on `paths`: 0 when no rule reports an error."""
  if not paths:
    print("english: no file is listed")
    return 0
  return subprocess.run([
      "uv", "run", "--no-project", "--with", VALE, "vale", "--config",
      VALE_CONFIG, *paths
  ],
                        cwd=root,
                        check=False).returncode


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("paths", nargs="*", help="with --english, files to read")
  parser.add_argument(
      "--fix", action="store_true", help="lower the mermaid counts")
  parser.add_argument("--english", action="store_true", help="run Vale instead")
  parser.add_argument("--root", type=Path, default=_REPO_ROOT)
  args = parser.parse_args(argv)
  if args.paths and not args.english:
    parser.error("paths go with --english")
  root = args.root.resolve()
  config_path = root / CONFIG
  config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
  if args.english:
    return run_vale(root, args.paths or config.get("plain_english") or [])

  files = list_files(root)
  documents = {
      path: (root / path).read_text(encoding="utf-8")
      for path in files
      if path.endswith(".md") and not path.startswith(_SKIP)
  }
  every = documents | {
      path: (root / path).read_text(encoding="utf-8")
      for path in files
      if path.endswith(".md") and path.startswith(_SKIP)
  }
  counts = mermaid_counts(every)
  if args.fix:
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(lower_counts(text, counts), encoding="utf-8")
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
  findings = [
      *check_links(documents, files),
      *check_mermaid(counts,
                     config.get("mermaid_allowed") or {}),
      *check_shown(every, files),
  ]
  for finding in findings:
    print(finding)
  print(f"docs: {len(documents)} file(s) checked, {len(findings)} finding(s), "
        f"{sum(counts.values())} mermaid block(s) left")
  return 1 if findings else 0


if __name__ == "__main__":
  sys.exit(main())
