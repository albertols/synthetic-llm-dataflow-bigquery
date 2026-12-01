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
"""Unit tests for `scripts/e2e/redaction.py` (extracted from the bundle exporter).

Loaded via importlib the same way `test_e2e_bundle_export.py` loads
`scripts/e2e/e2e_bundle_export.py` (see that file's docstring/idiom).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).parents[5] / "scripts" / "e2e" / "redaction.py"
_spec = importlib.util.spec_from_file_location("redaction", _SCRIPT)
red = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = red
_spec.loader.exec_module(red)


def test_redact_text_replaces_known_identifiers():
  m = red.Mapping()
  m.identifiers["real-project-id"] = "PROJECT_1"
  out = red.redact_text(m, "job ran in real-project-id today")
  assert "real-project-id" not in out and "PROJECT_1" in out


def test_leak_scan_flags_surviving_token(tmp_path):
  m = red.Mapping()
  m.identifiers["secret-dataset"] = "DATASET_1"
  (tmp_path / "r.md").write_text("still says secret-dataset")
  hits = red.leak_scan(tmp_path, m)
  assert hits


def _write_real_png(path):
  """A real matplotlib-rendered PNG (Agg backend) — proves `leak_scan`
    tolerates binary files instead of crashing with `UnicodeDecodeError` on
    a non-UTF8 byte sequence (e.g. the PNG magic bytes `\\x89PNG`, which is
    guaranteed to raise under strict `Path.read_text()` decoding)."""
  import matplotlib

  matplotlib.use("Agg")
  import matplotlib.pyplot as plt

  fig, ax = plt.subplots()
  ax.plot([1, 2, 3], [1, 4, 9])
  fig.savefig(path)
  plt.close(fig)


def test_leak_scan_tolerates_a_real_binary_png(tmp_path):
  _write_real_png(tmp_path / "chart.png")
  m = red.Mapping()
  m.identifiers["secret-dataset"] = "DATASET_1"
  # Must not raise UnicodeDecodeError, and a chart with no textual content
  # carries no identifiers to flag.
  assert red.leak_scan(tmp_path, m) == []


def test_leak_scan_catches_text_leak_next_to_a_binary_png(tmp_path):
  _write_real_png(tmp_path / "chart.png")
  m = red.Mapping()
  m.identifiers["secret-dataset"] = "DATASET_1"
  (tmp_path / "report.md").write_text("still mentions secret-dataset in prose")

  hits = red.leak_scan(tmp_path, m)
  assert ("report.md", "secret-dataset") in hits


# --------------------------------------------------------------------------
# build_mapping + stats_diff.json: source-only column names (table.skipped)
# and every profiled column name (columns dict keys) must be registered, not
# just the landing-side columns _collect_columns already walks.
# --------------------------------------------------------------------------
def _stats_diff_metrics() -> dict:
  return {
      "stats_diff": {
          "columns": {
              "amount": {
                  "entropy_gap": 0.05,
                  "decile_ks": 0.1
              }
          },
          "table": {
              "skipped": ["source_only_ssn_col"],
              "source_rows": 100,
              "synthetic_rows": 100,
          },
          "evaluation": None,
      },
  }


def test_build_mapping_registers_stats_diff_skipped_column():
  m = red.build_mapping(_stats_diff_metrics())
  assert "source_only_ssn_col" in m.columns
  assert "amount" in m.columns


def test_redact_text_replaces_stats_diff_skipped_column():
  m = red.build_mapping(_stats_diff_metrics())
  out = red.redact_text(
      m, "column source_only_ssn_col diverged badly; amount also drifted")
  assert "source_only_ssn_col" not in out
  assert "amount" not in out


def test_leak_scan_catches_stats_diff_skipped_column_survivor(tmp_path):
  m = red.build_mapping(_stats_diff_metrics())
  # Simulate a bundle export that forgot to redact the raw stats_diff.json
  # copy (the exact bug this fix closes): the source-only column name
  # survives verbatim into an oss/ artifact.
  (tmp_path / "stats_diff_metrics.json"
  ).write_text('{"table": {"skipped": ["source_only_ssn_col"]}}')
  hits = red.leak_scan(tmp_path, m)
  assert ("stats_diff_metrics.json", "source_only_ssn_col") in hits


def test_build_mapping_ignores_non_stats_diff_shaped_metrics():
  # gcp/offline dicts have no top-level "columns" + "table" pair — must
  # not be misdetected as stats_diff-shaped.
  metrics = {
      "gcp": {
          "project": "p",
          "bigquery": {}
      },
      "offline": {
          "primary_key": [],
          "identity_columns": [],
          "engines": {}
      },
  }
  m = red.build_mapping(metrics)
  assert m.columns == {}


def test_mapping_from_dict_reapplies_the_same_replacements():
  """A persisted mapping.json must redact post-bundle artifacts with the
    SAME replacements the original export used (oss/ twins of late docs)."""
  m = red.Mapping()
  m.add_identifier("real-project-id", "PROJECT_1")
  m.add_column("customer_name")
  m.add_value("Alice Smith")

  rebuilt = red.mapping_from_dict(m.to_dict())
  text = "customer_name in real-project-id was Alice Smith"
  assert rebuilt.redact_text(text) == m.redact_text(text)
  assert "Alice Smith" not in rebuilt.redact_text(text)


# ---------------------------------------------------------------------------
# 2026-08-26 R6 10M bundle (ADR 0033): the redacted gcp metrics still carried
# the Dataflow job's network-tag names inside `parameters.experiments`
# (`use_network_tags=<tag>;<tag>…`, `use_network_tags_for_flex_templates=…`)
# — infrastructure identifiers no other rule touched. They must map like
# any identifier so the bundle, the release report and its leak scan all
# see NETWORK_TAG_n instead.
# ---------------------------------------------------------------------------


def _gcp_with_network_tags():
  return {
      "project":
          "real-project",
      "bigquery": {
          "source_fqn": "real-project.src_ds.tbl",
          "landing_fqn": "real-project.land_ds.tbl"
      },
      "dataflow": [{
          "job_id": "2026-08-26_05_01_16-1",
          "parameters": {
              "subnetwork":
                  "REDACTED",
              "experiments": (
                  "['use_runner_v2', "
                  "'use_network_tags=corp-net-a;corp-egress-b', "
                  "'use_network_tags_for_flex_templates=corp-net-a;corp-egress-b', "
                  "'beam_fn_api']"),
          },
      }],
  }


def test_build_mapping_registers_dataflow_network_tags():
  m = red.build_mapping({"gcp": _gcp_with_network_tags(), "offline": {}})
  assert m.identifiers.get("corp-net-a") == "NETWORK_TAG_1"
  assert m.identifiers.get("corp-egress-b") == "NETWORK_TAG_2"


def test_redact_text_scrubs_network_tags_from_experiments():
  m = red.build_mapping({"gcp": _gcp_with_network_tags(), "offline": {}})
  out = red.redact_text(
      m,
      "use_network_tags=corp-net-a;corp-egress-b use_network_tags_for_flex_templates=corp-net-a"
  )
  assert "corp-net-a" not in out and "corp-egress-b" not in out
  assert "NETWORK_TAG_1" in out and "NETWORK_TAG_2" in out


# --------------------------------------------------------------------------
# Column names embedded in longer strings (milestones, JSON-string configs)
# --------------------------------------------------------------------------
def _key_mapping():
  m = red.Mapping()
  m.add_column("ID", role="pk")
  m.add_column("ID_EXT")
  m.add_column("NAME")
  m.add_column("USER_ID")
  return m


def test_embedded_columns_in_milestone_are_aliased():
  m = _key_mapping()
  out = m.redact_scalar("SDFB_MILESTONE fk_resolved cols=ID,NAME")
  assert out == "SDFB_MILESTONE fk_resolved cols=PK_COL,COL_002"


def test_embedded_columns_in_json_string_config_are_aliased():
  m = _key_mapping()
  snapshot = '{"pk_cols": ["ID"], "fk": {"USER_ID": "ID_EXT"}}'
  out = m.redact_json({"config_snapshot": snapshot})["config_snapshot"]
  for real in ("\"ID\"", "USER_ID", "ID_EXT", "NAME"):
    assert real not in out
  assert out == '{"pk_cols": ["PK_COL"], "fk": {"COL_003": "COL_001"}}'


def test_embedded_columns_leave_substrings_alone():
  m = red.Mapping()
  m.add_column("ID")
  assert m.redact_scalar("GRID USER_ID IDX ID2") == "GRID USER_ID IDX ID2"
  assert m.redact_scalar("key ID.") == "key COL_001."


def test_embedded_columns_prefer_the_longest_name():
  m = red.Mapping()
  m.add_column("ID")
  m.add_column("ID_EXT")
  assert m.redact_scalar("join ID_EXT on ID") == "join COL_002 on COL_001"


def test_embedded_column_regex_rebuilds_on_a_same_size_rename():
  m = red.Mapping()
  m.add_column("OLD_NAME")
  assert m.redact_scalar("x OLD_NAME") == "x COL_001"
  m.columns = {"NEW_NAME": "COL_001"}  # same size, different key
  assert m.redact_scalar("x NEW_NAME") == "x COL_001"


def test_embedded_columns_noop_without_columns():
  assert red.Mapping().redact_scalar("cols=A,B") == "cols=A,B"
