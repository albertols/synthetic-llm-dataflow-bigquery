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
"""Write the compatibility registry's mirror into the Composer DAG's helpers.

The Composer DAG folder cannot import sdfb-core, so `composer/sdfb_batches.py`
holds a generated copy of what it needs from the compatibility registry
(`packages/sdfb-core/src/sdfb_core/compatibility/registry.yaml`, ADR 0055):
each GPU profile's machine and accelerator, and the profiles each model and
each family runs on. Run this after editing the registry:

    uv run python scripts/composer/sync_compatibility.py         # check
    uv run python scripts/composer/sync_compatibility.py --fix   # rewrite

Without `--fix` it changes nothing and exits 1 when the copy is stale; the
laptop-side test suite makes the same comparison
(`tests/unit/composer/test_compatibility_mirror.py`).

Design: docs/DESIGN.md §3 Serving; §8 Configuration
(ADR 0055).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sdfb_core.compatibility.resolve import (MIRROR_BEGIN, MIRROR_END,
                                             render_mirror)

TARGET = Path(__file__).resolve().parents[2] / "composer" / "sdfb_batches.py"


def replaced(text: str, block: str) -> str:
  """``text`` with the lines from `MIRROR_BEGIN` to `MIRROR_END` replaced by
    ``block``.

    Raises:
      ValueError: the two marker lines are not there, once each, in order.
    """
  if text.count(MIRROR_BEGIN) != 1 or text.count(MIRROR_END) != 1:
    raise ValueError("expected one mirror block, between "
                     f"{MIRROR_BEGIN!r} and {MIRROR_END!r}")
  start, end = text.index(MIRROR_BEGIN), text.index(MIRROR_END)
  if end < start:
    raise ValueError("the mirror's end marker comes before its begin marker")
  return text[:start] + block + text[end + len(MIRROR_END):]


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument(
      "--fix", action="store_true", help="rewrite the mirror in place")
  args = parser.parse_args(argv)
  text = TARGET.read_text(encoding="utf-8")
  fresh = replaced(text, render_mirror())
  if fresh == text:
    return 0
  if not args.fix:
    print(
        f"{TARGET}: the compatibility mirror is stale; run "
        "`uv run python scripts/composer/sync_compatibility.py --fix`",
        file=sys.stderr)
    return 1
  TARGET.write_text(fresh, encoding="utf-8")
  print(f"rewrote the compatibility mirror in {TARGET}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
