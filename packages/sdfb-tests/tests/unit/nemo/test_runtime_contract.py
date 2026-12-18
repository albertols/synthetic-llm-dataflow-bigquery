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
"""What the generator and the NeMo runtime must agree on, held by test.

`packages/sdfb-nemo` is a project of its own and imports nothing from the
workspace, so the two meet in files: the manifest's schema, and three
constants read here from the runtime's source without importing it (its
dependencies are not this environment's).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from sdfb_beam.nemo import trainer
from sdfb_core.engines.b5_nemo_safe_synthesizer import (
    BASE_FAMILIES,
    MANIFEST_NAME,
    AdapterManifest,
    frame,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import RUNTIME
from sdfb_core.engines.b5_nemo_safe_synthesizer.telemetry import PROGRESS_NAME

_RUNTIME_ROOT = Path(__file__).resolve().parents[5] / "packages" / "sdfb-nemo"
_PACKAGE = _RUNTIME_ROOT / "src" / "sdfb_nemo"


def _constants(path: Path) -> dict[str, object]:
  values: dict[str, object] = {}
  for node in ast.parse(path.read_text(encoding="utf-8")).body:
    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
      try:
        values[node.targets[0].id] = ast.literal_eval(node.value)
      except ValueError:
        continue
  return values


def test_the_manifest_schema_the_runtime_ships_is_this_one():
  # Regenerate with:
  #   uv run python -c "import json; from sdfb_core.engines.\
  #   b5_nemo_safe_synthesizer import AdapterManifest as M; \
  #   print(json.dumps(M.model_json_schema(), indent=1, sort_keys=True))" \
  #   > packages/sdfb-nemo/src/sdfb_nemo/manifest.schema.json
  shipped = json.loads((_PACKAGE / "manifest.schema.json").read_text("utf-8"))
  assert shipped == json.loads(
      json.dumps(AdapterManifest.model_json_schema(), sort_keys=True))


def test_the_runtime_string_is_part_of_every_key_on_both_sides():
  assert _constants(_PACKAGE / "__init__.py")["RUNTIME"] == RUNTIME


def test_both_sides_know_the_same_model_families():
  assert _constants(_PACKAGE / "__init__.py")["FAMILIES"] == BASE_FAMILIES


def test_both_sides_name_the_manifest_alike():
  assert _constants(_PACKAGE / "fit.py")["MANIFEST_NAME"] == MANIFEST_NAME


def test_both_sides_name_the_curve_file_alike():
  # The fit writes it, the generator reads it; neither imports the other.
  assert _constants(_PACKAGE / "fit.py")["PROGRESS_NAME"] == PROGRESS_NAME


def test_the_exit_statuses_are_the_runtimes():
  statuses = _constants(_PACKAGE / "train.py")
  assert statuses["FITTED"] == trainer.FITTED
  assert statuses["UNFITTABLE"] == trainer.UNFITTABLE


def test_the_minimum_rows_is_the_one_the_runtime_checks_against_nemo():
  # `packages/sdfb-nemo/tests/test_fit.py` reads NeMo's own number and
  # asserts this one.
  tests = (_RUNTIME_ROOT / "tests" / "test_fit.py").read_text("utf-8")
  assert f"assert sizes == [{frame.MIN_ROWS}]" in tests
