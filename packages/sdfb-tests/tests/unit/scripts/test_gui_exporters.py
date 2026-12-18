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
"""`scripts/gui/export_{knobs,golden_fixtures}.py` — the GUI's Python truth.

The Synthetic Platform GUI (ADR 0042) never retypes a value from the Python
side: every knob is IMPORTED from code with its `path:line`, and the TS
ports of the hashing embedder, GReaT serialization and retrieval are pinned
against golden files these scripts write. These tests prove the exporters
read the code (not a copy of it), that every `source` points at the line it
claims, that the known docs-vs-code discrepancies are still true, and that
`--check` fails on drift.

Skipped when `gui/` or `scripts/gui/` is absent (the DSG copy ships
neither).
"""

# Test module: pytest fixtures and white-box access are intentional.
# pylint: disable=import-outside-toplevel,protected-access,redefined-outer-name

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).parents[5]
_SCRIPTS = _REPO / "scripts" / "gui"

pytestmark = pytest.mark.skipif(
    not (_REPO / "gui").is_dir() or not _SCRIPTS.is_dir(),
    reason="the GUI workspace is not part of this tree",
)

_CHANNELS = {
    "io", "launch", "sampling", "generation", "free_text", "rag", "nemo",
    "guardrails", "relational", "serving", "evaluation"
}


def _load(name: str):
  spec = importlib.util.spec_from_file_location(f"gui_{name}",
                                                _SCRIPTS / f"{name}.py")
  module = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = module
  spec.loader.exec_module(module)
  return module


@pytest.fixture(scope="module")
def knobs_module():
  return _load("export_knobs")


@pytest.fixture(scope="module")
def knobs(knobs_module):
  return knobs_module.build()


@pytest.fixture(scope="module")
def golden_module():
  return _load("export_golden_fixtures")


def _by_id(doc: dict) -> dict[str, dict]:
  return {knob["id"]: knob for knob in doc["knobs"]}


def _line_of(source: str) -> str:
  path, line = source.rsplit(":", 1)
  return (_REPO / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]


# ------------------------------------------------------------------ knobs --


def test_every_knob_is_complete_and_in_a_known_channel(knobs):
  assert {c["id"] for c in knobs["channels"]} == _CHANNELS
  seen = set()
  for knob in knobs["knobs"]:
    assert knob["id"] not in seen, knob["id"]
    seen.add(knob["id"])
    for key in ("id", "channel", "group", "label", "value", "unit",
                "settable_via", "source", "related_adrs", "docs"):
      assert key in knob, (knob["id"], key)
    assert knob["channel"] in _CHANNELS
    assert set(knob["settable_via"]) <= {
        "cli", "composer", "flex", "config", "constant", "derived"
    }
  channels_used = {knob["channel"] for knob in knobs["knobs"]}
  assert channels_used == _CHANNELS


def test_values_are_imported_from_code_not_retyped(knobs):
  from sdfb_beam.cli import run_pipeline
  from sdfb_core.config.model import DEFAULT_CONFIG
  from sdfb_core.rag import chunking
  from sdfb_core.rag.embedding import BgeEmbedder, HashingEmbedder
  from sdfb_core.stats import source_stats

  by_id = _by_id(knobs)
  assert by_id["rag_row_docs_limit"]["value"] == chunking.MAX_ROW_DOC_ROWS
  assert by_id["rag_row_docs_limit"]["settable_via"] == [
      "cli", "composer", "flex", "config"
  ]
  assert (by_id["max_free_text_values_per_column"]["value"] ==
          DEFAULT_CONFIG.rag.max_free_text_values_per_column)
  assert by_id["free_text_pool_max"][
      "value"] == DEFAULT_CONFIG.free_text.free_text_pool_max
  assert by_id["rag_top_k"]["value"] == DEFAULT_CONFIG.rag.rag_top_k
  assert by_id["hashing_embedder_dim"]["value"] == HashingEmbedder().dim
  assert by_id["bge_embedder_dim"]["value"] == BgeEmbedder("/nowhere").dim
  assert by_id["profiler_version"]["value"] == source_stats.PROFILER_VERSION
  args, _ = run_pipeline.parse_args([
      "--reference_table", "p.d.s", "--landing_table", "p.d.l", "--dlq_table",
      "p.d.q", "--num_rows", "1", "--run_id", "r", "--model_uri", "gs://b/m/"
  ])
  assert by_id["reference_rows_limit"]["value"] == args.reference_rows_limit
  assert by_id["similarity"]["value"] == args.similarity
  assert by_id["uniqueness_mode"]["value"] == args.uniqueness_mode
  assert by_id["fk_candidate_cap"]["value"] == args.fk_candidate_cap
  assert by_id["blocker_failure_ratio_prd"]["value"] == 0.01
  assert by_id["temperature_ladder"]["value"] == [0.7, 1.0, 1.3]


def test_every_source_points_at_the_line_it_claims(knobs):
  for knob in knobs["knobs"]:
    source = knob["source"]
    line = _line_of(source)
    needle = knob.get("source_token")
    assert needle and needle in line, (knob["id"], source, line)


def test_cli_knobs_carry_their_launch_surfaces(knobs):
  by_id = _by_id(knobs)
  similarity = by_id["similarity"]
  assert similarity["cli_flag"] == "--similarity"
  assert {"cli", "composer", "flex"} <= set(similarity["settable_via"])
  assert similarity["composer_param"] == "similarity"
  # A promoted constant is set from a config file only (ADR 0043).
  assert by_id["free_text_pool_max"]["settable_via"] == ["config"]
  # The DAG's defaults are generator.yaml overlaid with sdfb_env.yaml
  # (ADR 0043): a Composer default is reported only where the overlay
  # differs, a deploy marker as written. A null vllm_dtype shows the dtype
  # the default GPU (l4) derives, on the CLI and on Composer alike.
  assert by_id["vllm_dtype"]["value"] == "bfloat16"
  assert "composer_default" not in by_id["vllm_dtype"]
  assert by_id["gpu"]["composer_default"] == "{{GPU}}"
  assert "composer_default" not in by_id["num_rows"]
  # The serving launch keys are settings now, no longer Composer-only.
  for key, value in (("gpu", "l4"), ("sdk_containers", "multi"),
                     ("launcher_machine_type", "e2-standard-8")):
    assert by_id[key]["value"] == value
    assert set(
        by_id[key]["settable_via"]) == {"cli", "composer", "flex", "config"}


def _schema_vocabulary(table: str, *path: str) -> list[str]:
  """A field's closed vocabulary, from its description in the evaluator's
  BigQuery schema (`a | b | c`): the evaluator's own second statement of it."""
  fields = json.loads(
      (_REPO / "packages" / "sdfb-evaluation" / "src" / "sdfb_evaluation" /
       "schemas" / f"{table}.schema.json").read_text(encoding="utf-8"))
  for name in path:
    field = next(f for f in fields if f["name"] == name)
    fields = field.get("fields", [])
  return [part.split()[0] for part in field["description"].split(" | ")]


def test_evaluation_channel_is_the_evaluator_cli(knobs_module, knobs):
  evaluation = [k for k in knobs["knobs"] if k["channel"] == "evaluation"]
  ids = {k["id"] for k in evaluation}
  assert {
      "eval_mode", "eval_sample_rows", "eval_privacy_sample_rows",
      "eval_detection_sample_rows", "eval_pair_max_columns",
      "eval_row_flags_top_k", "eval_row_flags_source_keys",
      "eval_max_bytes_billed", "eval_max_shuffle_gb", "eval_scope",
      "eval_allow_contaminated"
  } == ids
  cli = knobs_module.EVAL_CLI.relative_to(_REPO).as_posix()
  for knob in evaluation:
    assert knob["source"].rsplit(":", 1)[0] == cli, knob["id"]
    assert knob["help"], knob["id"]
    assert knob["flex_param"] == knob["cli_flag"][2:], knob["id"]
  by_id = _by_id(knobs)
  assert by_id["eval_max_bytes_billed"]["value"] == 1_099_511_627_776
  # No argparse default: the runner decides (the help text says how).
  assert by_id["eval_mode"]["value"] is None
  assert by_id["eval_mode"]["choices"] == _schema_vocabulary(
      "evaluation_data_history", "mode")
  # `choices=("auto", *SCOPE_MODES)`: a name imported from another module.
  assert by_id["eval_scope"]["choices"] == [
      "auto",
      *_schema_vocabulary("evaluation_data_history", "tables", "scope_mode")
  ]
  assert by_id["eval_scope"]["help"].endswith("(default auto)")
  # Raw source keys are never written: one choice, and no flag to change it.
  assert by_id["eval_row_flags_source_keys"]["choices"] == ["hashed"]


def test_evaluation_channel_reads_every_way_the_cli_declares_a_flag(
    knobs_module, tmp_path):
  declared = {
      "mode", "scope", "sample_rows", "pair_max_columns", "allow_contaminated"
  }
  rest = [
      name for name, _, _ in knobs_module._EVAL_FLAGS if name not in declared
  ]
  cli = tmp_path / "main.py"
  cli.write_text(
      "import argparse\n"
      "_MODES = ('table', 'manual')\n"
      "_COUNT_FLAGS = (\n"
      "    ('--sample_rows', 123456, 'rows per side'),\n"
      "    ('--pair_max_columns', 7, 'columns'),\n"
      ")\n"
      "def _boolean(parser, name, help_text):\n"
      "  parser.add_argument(name, nargs='?', const=True, default=False)\n"
      "def build():\n"
      "  p = argparse.ArgumentParser()\n"
      "  p.add_argument(\n"
      "      '--mode', choices=('exact', 'sampled'), help='every row, or '\n"
      "      'a sample')\n"
      "  p.add_argument('--scope', choices=('auto', *_MODES), default='auto',\n"
      "                 help='rows in scope (default %(default)s)')\n"
      "  _boolean(p, '--allow_contaminated', 'evaluate it anyway')\n"
      "  for name, default, help_text in _COUNT_FLAGS:\n"
      "    p.add_argument(name, type=int, default=default, help=help_text)\n" +
      "".join(f"  p.add_argument('--{name}', default=1)\n" for name in rest) +
      "  return p\n",
      encoding="utf-8")
  entries = {k["id"]: k for k in knobs_module.eval_knobs(cli)}
  assert set(entries) == {
      f"eval_{name}" for name, _, _ in knobs_module._EVAL_FLAGS
  }
  mode = entries["eval_mode"]
  assert (mode["value"], mode["choices"]) == (None, ["exact", "sampled"])
  assert mode["help"] == "every row, or a sample"
  # The line that holds the flag, not the line the call starts on.
  assert mode["source"].endswith("main.py:12")
  scope = entries["eval_scope"]
  assert scope["choices"] == ["auto", "table", "manual"]
  assert scope["help"] == "rows in scope (default auto)"
  rows = entries["eval_sample_rows"]
  assert (rows["value"], rows["help"]) == (123456, "rows per side")
  assert rows["source"].endswith("main.py:4")
  contaminated = entries["eval_allow_contaminated"]
  assert contaminated["value"] is False
  assert contaminated["help"] == "evaluate it anyway"
  assert contaminated["source"].endswith("main.py:16")


def test_a_flag_the_evaluator_dropped_fails_the_export(knobs_module, tmp_path):
  cli = tmp_path / "main.py"
  cli.write_text(
      "import argparse\n"
      "p = argparse.ArgumentParser()\n" +
      "".join(f"p.add_argument('--{name}', default=1)\n"
              for name, _, _ in knobs_module._EVAL_FLAGS[1:]),
      encoding="utf-8")
  with pytest.raises(LookupError, match="--mode is not a flag"):
    knobs_module.eval_knobs(cli)


def test_docs_differ_annotations_are_verified_in_code(knobs):
  annotations = {a["id"]: a for a in knobs["annotations"]}
  assert {
      "similarity-semantics", "inverse-cdf-resolution", "bge-pooling",
      "fk-orphan-not-blocker"
  } <= set(annotations)
  known = {k["id"] for k in knobs["knobs"]}
  for annotation in annotations.values():
    assert set(annotation["knobs"]) <= known, annotation["id"]
    assert annotation["evidence"], annotation["id"]
    for evidence in annotation["evidence"]:
      assert evidence["excerpt"] in _line_of(evidence["source"]), evidence


def test_fk_orphan_annotation_tracks_the_code(knobs):
  from sdfb_core.validation.summary import BLOCKER_RULE_IDS

  ids = {a["id"] for a in knobs["annotations"]}
  assert ("fk-orphan-not-blocker" in ids) == ("fk.orphan"
                                              not in BLOCKER_RULE_IDS)


def test_measured_values_come_from_the_figure_scripts(knobs):
  measured = {m["id"]: m for m in knobs["measured"]}
  wall = measured["make_throughput_figures.WALL_MIN_COLD"]
  assert wall["value"] == 93.8
  assert "MEASURED" in wall["block"]
  assert "WALL_MIN_COLD" in _line_of(wall["source"])
  assert measured["make_ws5_figures.POOL_BUILD_LLM"]["value"] == 68_805.0
  assert measured["make_throughput_figures.FLEET_ROWS_PER_S_MEASURED"][
      "value"] == 10_500


# The committed files are checked by .github/workflows/gui.yml (`--check`,
# tolerant of line shifts), not here: an unrelated Python PR that moves a
# line must not fail this suite.


def test_check_ignores_line_shifts_but_not_values(knobs_module, tmp_path):
  assert knobs_module.main(["--out-dir", str(tmp_path)]) == 0
  assert knobs_module.main(["--check", "--out-dir", str(tmp_path)]) == 0
  path = tmp_path / "knobs.json"
  doc = json.loads(path.read_text(encoding="utf-8"))
  knob = doc["knobs"][0]
  file, line = knob["source"].rsplit(":", 1)
  knob["source"] = f"{file}:{int(line) + 7}"
  doc["exported_from"] = {"commit": "0" * 40, "dirty": []}
  path.write_text(json.dumps(doc), encoding="utf-8")
  assert knobs_module.main(["--check", "--out-dir", str(tmp_path)]) == 0
  assert knobs_module.main(["--check-strict", "--out-dir", str(tmp_path)]) == 1
  knob["source_token"] = "moved elsewhere"
  path.write_text(json.dumps(doc), encoding="utf-8")
  assert knobs_module.main(["--check", "--out-dir", str(tmp_path)]) == 1


def test_check_fails_on_value_drift_in_every_file(knobs_module, tmp_path):
  for name, tamper in (
      ("knobs.json", lambda d: d["knobs"][0].update(value="tampered")),
      ("knob_guides.json", lambda d: d["guides"]["seed"].update(up="tampered")),
      ("relationships.json",
       lambda d: d["models"][0]["tables"][0].update(pk=["tampered"])),
      ("dlq_rules.json", lambda d: d["rules"][0].update(severity="INFO")),
  ):
    assert knobs_module.main(["--out-dir", str(tmp_path)]) == 0
    path = tmp_path / name
    doc = json.loads(path.read_text(encoding="utf-8"))
    tamper(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert knobs_module.main(["--check", "--out-dir", str(tmp_path)]) == 1, name


def test_exports_record_the_commit_their_links_resolve_at(knobs_module):
  docs = knobs_module.build_all()
  stamps = {json.dumps(doc["exported_from"]) for doc in docs.values()}
  assert len(stamps) == 1
  stamp = docs["knobs.json"]["exported_from"]
  assert stamp["commit"] is None or len(stamp["commit"]) == 40
  assert isinstance(stamp["dirty"], list)


def test_relationship_export_is_the_registry_view(knobs_module):
  from sdfb_core.contracts.relationships import RelationshipRegistry

  doc = knobs_module.build_relationships()
  by_model = {m["model"]: m for m in doc["models"]}
  thelook = by_model["gcp_public_thelook"]
  assert thelook["source"] == "config/relationships/gcp_public_fk_example.yaml"
  assert thelook["generation_order"] == ["users", "orders", "order_items"]
  path = _REPO / thelook["source"]
  registry = RelationshipRegistry.from_sources([
      (thelook["source"], path.read_text(encoding="utf-8"))
  ])
  assert thelook["sha12"] == registry.sha12()
  items = {t["name"]: t for t in thelook["tables"]}["order_items"]
  roles = {(tuple(e["cols"]), e["ref"]): e["role"] for e in items["fk"]}
  assert roles == {
      (("order_id", "user_id"), "orders"): "driving",
      (("user_id",), "users"): "implied",
      (("product_id",), "synthetic_data.products"): "external",
  }
  # Only committed sample models: real ones are gitignored.
  assert all("example" in Path(m["source"]).stem for m in doc["models"])


def test_dlq_rule_export_matches_the_code(knobs_module):
  from sdfb_core.validation import dlq
  from sdfb_core.validation.summary import BLOCKER_RULE_IDS

  rules = {r["rule_id"]: r for r in knobs_module.build_dlq_rules()["rules"]}
  expected = {
      "schema.types": ("pydantic", "ValidateRecordDoFn"),
      "schema.batch": ("pandera", "PanderaValidateBatchDoFn"),
      "schema.column": ("pandera", "PanderaValidateBatchDoFn"),
      "schema.non_finite": ("load_safety", None),
      "schema.landing_type": ("load_safety", "ValidateRecordDoFn"),
      "row.duplicate": ("uniqueness", "EnforceUniqueness"),
      "pk.duplicate": ("uniqueness", "EnforceUniqueness"),
      "identity.unique": ("uniqueness", "EnforceUniqueness"),
      "fk.orphan": ("referential_integrity", "EnforceFkIntegrityDoFn"),
      "fk.unmatched": ("referential_integrity", "GenerateRecordsDoFn"),
      "engine_failure": ("engine", "GenerateRecordsDoFn"),
  }
  emitted = {
      k: (r["error_type"], r["pipeline_step"])
      for k, r in rules.items()
      if r["emitted"]
  }
  assert emitted == expected
  for rule_id, (error_type, step) in expected.items():
    normalized = dlq.normalize_dlq_record(
        {
            "error_type": error_type,
            "rule_id": rule_id
        }, run_id="r")
    assert (normalized["pipeline_step"] or None) == step, rule_id
    assert _line_of(rules[rule_id]["emitted_by"]).strip(), rule_id
  assert rules["fk.unmatched"]["stage"] == "pre_generate"
  # Declared as a BLOCKER, counted by the gate, never emitted by a DoFn.
  assert rules["null.required"]["declared"]
  assert not rules["null.required"]["emitted"]
  assert {r for r, v in rules.items() if v["counted_in_blocker_gate"]
         } == set(BLOCKER_RULE_IDS)


def test_the_models_export_is_the_registry_with_where_each_was_staged_from(
    knobs_module):
  from sdfb_core.compatibility.registry import registry

  doc = knobs_module.build_models()
  loaded = registry()

  # ADR 0055: the registry's own facts, one entry a staged checkpoint.
  assert [m["id"] for m in doc["models"]] == list(loaded.models)
  assert [g["id"] for g in doc["gpus"]] == list(loaded.gpus)
  assert [f["name"] for f in doc["families"]
         ] == [f.name for f in loaded.families]
  smollm3 = next(m for m in doc["models"] if m["id"] == "smollm3_3b")
  assert smollm3["context"] == loaded.models["smollm3_3b"].context
  assert smollm3["weights_gb"] == loaded.models["smollm3_3b"].weights_gb
  # Where its weights were fetched from, once: the staging table's.
  assert smollm3["hub_repo"] == "HuggingFaceTB/SmolLM3-3B"
  assert smollm3[
      "card_url"] == "https://huggingface.co/HuggingFaceTB/SmolLM3-3B"
  assert len(smollm3["revision"]) == 40 and smollm3["licence"] == "apache-2.0"
  # The one checkpoint that table does not hold is read from config/models.yml.
  gemma = next(m for m in doc["models"] if m["id"] == "gemma4_e4b")
  assert gemma["hub_repo"] == "google/gemma-4-E4B-it"
  assert gemma["revision"] is None and gemma["licence"]
  for model in doc["models"]:
    # A card is a page to read: https, and only for a checkpoint with a repo.
    assert (model["card_url"] is None) == (model["hub_repo"] is None)
    assert model["card_url"] is None or model["card_url"].startswith("https://")
  l4 = next(g for g in doc["gpus"] if g["id"] == "l4")
  assert l4["memory_gib"] == loaded.gpus["l4"].memory_gib


def test_the_models_export_is_one_of_the_checked_files(knobs_module):
  docs = knobs_module.build_all()
  assert "models.json" in docs
  assert docs["models.json"]["exported_from"] == docs["knobs.json"][
      "exported_from"]


def test_no_float_in_the_file_can_trip_the_card_number_gate(knobs_module):
  text = knobs_module.render(knobs_module.build())
  assert not knobs_module.CARD_LIKE.search(text)


# ----------------------------------------------------------------- golden --


def test_hashing_golden_matches_the_python_embedder(golden_module):
  from sdfb_core.rag.embedding import HashingEmbedder

  doc = golden_module.build()["hashing_embedder"]
  texts = [case["text"] for case in doc["cases"]]
  assert len(texts) == 40
  joined = "".join(texts)
  for char in ("\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\ufeff", "\t"):
    assert char in joined, repr(char)
  embedder = HashingEmbedder(dim=doc["dim"], seed=doc["seed"])
  for case, vector in zip(doc["cases"], embedder.embed(texts), strict=True):
    dense = [0.0] * doc["dim"]
    for index, value in case["nonzero"]:
      dense[index] = value
    assert max(abs(a - b) for a, b in zip(dense, vector, strict=True)) < 1e-9
    assert case["tokens"] == (case["text"].split() or [case["text"]])


def test_great_golden_matches_serialize(golden_module):
  from sdfb_core.rag.serialize import serialize_row

  doc = golden_module.build()["great_serialize"]
  assert len(doc["rows"]) == 10
  for case in doc["rows"]:
    row = golden_module.decode_row(case["row"])
    assert serialize_row(row, doc["column_order"]) == case["text"]


def test_retrieval_golden_matches_python_picks(golden_module):
  from sdfb_core.rag import retrieval

  doc = golden_module.build()["retrieval"]
  matrices = {
      name: golden_module.matrix(spec) for name, spec in doc["matrices"].items()
  }
  assert (len(matrices["main"]), len(matrices["main"][0])) == (64, 384)
  assert len({tuple(row) for row in matrices["collapsed"]}) == 3
  for case in doc["cases"]:
    vectors = matrices[case["matrix"]]
    items = list(range(len(vectors)))
    if case["strategy"] == "centroid":
      expected = golden_module.centroid_top_k(vectors, case["k"])
    else:
      start = ((case["attempt"] * case["k"]) %
               len(vectors) if case["strategy"] == "kcenter_rotate" else None)
      expected = retrieval.retrieve_kcenter_k(
          vectors, items, case["k"], start=start)
    assert case["picks"] == expected, case


def test_compare_golden_holds_the_evaluators_own_verdicts(golden_module):
  import math

  doc = golden_module.build()["compare"]
  render = sys.modules["sdfb_evaluation.report.render"]
  catalogue = render.load_catalogue()
  known = set(catalogue.ids())
  decode = {"+inf": math.inf, "-inf": -math.inf, "nan": math.nan}

  def row(side: dict) -> dict:
    return {
        key: value if key == "status" else decode.get(value, value)
        for key, value in side.items()
    }

  # Each pair alone through the function `compare` judges a pair with.
  for case in doc["cases"]:
    metric_id = case["metric_id"]
    entry = render._delta(
        ("users", metric_id, case["id"], None, None), row(case["a"]),
        row(case["b"]),
        catalogue.get(metric_id) if metric_id in known else None)
    assert (entry["verdict"], entry["noise"]) == (case["python"]["verdict"],
                                                  case["python"]["noise"]), case
  assert {c["python"]["verdict"] for c in doc["cases"]} == set(doc["verdicts"])
  # Judged against both floors, the intervals, nothing, or not judged at all.
  assert {(c["python"]["noise"] or "none").split()[0] for c in doc["cases"]
         } == {"floor", "CI", "no", "none"}


def test_golden_check_detects_drift(golden_module, tmp_path):
  assert golden_module.main(["--out-dir", str(tmp_path)]) == 0
  assert golden_module.main(["--check", "--out-dir", str(tmp_path)]) == 0
  path = tmp_path / "retrieval.json"
  doc = json.loads(path.read_text(encoding="utf-8"))
  doc["cases"][0]["picks"] = [0]
  path.write_text(json.dumps(doc), encoding="utf-8")
  assert golden_module.main(["--check", "--out-dir", str(tmp_path)]) == 1


def test_the_committed_golden_files_are_current(golden_module):
  assert golden_module.main(["--check"]) == 0


# ------------------------------------------------- config model (ADR 0043) --


@pytest.fixture(scope="module")
def outputs(knobs_module):
  return knobs_module.build_all()


def test_generator_knobs_come_from_the_catalogue(outputs):
  knobs = _by_id(outputs["knobs.json"])
  assert knobs["pool_values_per_call"][
      "config_key"] == "free_text.pool_values_per_call"
  assert "config" in knobs["pool_values_per_call"]["settable_via"]
  assert knobs["pool_values_per_call"]["source"].startswith(
      "packages/sdfb-core/src/sdfb_core/config/model.py:")
  assert "config" in knobs["similarity"]["settable_via"]
  assert knobs["profiler_version"]["settable_via"] == ["constant"]
  assert "reference_table" in knobs and knobs["reference_table"][
      "channel"] == "io"


def test_every_generator_knob_has_a_guide(outputs):
  ids = {
      k["id"]
      for k in outputs["knobs.json"]["knobs"]
      if k["channel"] != "evaluation"
  }
  assert set(outputs["knob_guides.json"]["guides"]) == ids
  # 97 + serving.launcher_machine_type (gpu and sdk_containers were knobs)
  # + launch.generator_defaults_digest + ADR 0048's four (row_structure,
  # row_structure_llm, min_value_count, closed_vocabulary_unseen_mass)
  # + ADR 0050's three (pool_max_sequences, vllm_server_args,
  # code_max_mean_len) + ADR 0054's nine (the `nemo` section) + ADR 0056's
  # serving.telemetry_sample_seconds.
  assert len(ids) == 116


def test_knob_values_are_unchanged(knobs_module, outputs):
  from sdfb_tests import config_parity as cp

  constants = json.loads(
      (cp.GOLDENS_DIR / "constants.json").read_text(encoding="utf-8"))
  knobs = _by_id(outputs["knobs.json"])
  for knob, value in constants.items():
    assert knobs_module._jsonable(knobs[knob]["value"]) == value, knob


def test_launch_identity_is_a_flag_only(outputs):
  doc = outputs["knobs.json"]
  assert [c["id"] for c in doc["channels"][:2]] == ["io", "launch"]
  run_id = _by_id(doc)["run_id"]
  # A config file may not set it (resolve refuses), so no config key.
  assert (run_id["channel"], run_id["settable_via"]) == ("launch",
                                                         ["cli", "flex"])
  assert "config_key" not in run_id and run_id["required"]


def test_guides_are_the_catalogue_rendered(outputs):
  guides = outputs["knob_guides.json"]["guides"]
  margin = guides["fk_key_sample_margin"]
  # Placeholders are filled with the model's defaults.
  assert "at 10" in margin["purpose"] and "4.8 %" in margin["purpose"]
  assert "{{" not in margin["formula"]
  # Optional fields are dropped when the catalogue leaves them empty.
  assert set(guides["seed"]) == {"purpose", "up", "down"}
  refs = [ref for guide in guides.values() for ref in guide.get("refs", [])]
  assert {
      "kind": "doc",
      "label": "Article 2 — the 10k sample, its knobs and their aftermath",
      "path": "docs/articles/02-type-system-freetext-resolution.md",
      "line": 262,
  } in refs
  for ref in refs:
    assert set(ref) in ({"kind", "label",
                         "url"}, {"kind", "label", "path", "line"}), ref
    assert "path" not in ref or (_REPO / ref["path"]).is_file(), ref
  for knob in outputs["knobs.json"]["knobs"]:
    for path in knob["docs"]:
      assert (_REPO / path).is_file(), (knob["id"], path)


def test_the_relationships_export_carries_the_model_launch_keys(outputs):
  """ADR 0045: a table's source_table / num_rows reach the GUI when the
    model sets them, and only then: every other export is as before."""
  models = {m["model"]: m for m in outputs["relationships.json"]["models"]}
  forest = {t["name"]: t for t in models["isolated_forest_example"]["tables"]}
  assert forest["T_RATES"]["source_table"] == "other_ds.RATES_V2"
  assert forest["T_RATES"]["num_rows"] == 5000
  assert "source_table" not in forest["T_ACCOUNTS"]
  assert forest["T_LEGACY"]["enabled"] is False
  for name in ("example_retail", "example_star_diamond", "gcp_public_thelook"):
    for table in models[name]["tables"]:
      assert "source_table" not in table and "num_rows" not in table


def test_the_model_launch_knobs(outputs):
  """ADR 0045: the six settable keys are flags and config keys; the two
    batch keys are launch identity; the generation DAG's `tables=all`
    branch passes `source_dataset`, `landing_dataset`, `tables`,
    `max_tables_per_job` and `prep_workers` (D6), and its cap on parallel
    jobs is the DAG param `max_parallel_jobs` (D5, revised 2026-11-04),
    which the launcher never reads."""
  knobs = _by_id(outputs["knobs.json"])
  assert knobs["tables"]["channel"] == "launch"
  assert knobs["tables"]["choices"] == ["explicit", "all"]
  assert knobs["max_tables_per_job"]["config_key"] == (
      "launch.max_tables_per_job")
  assert "flex" not in knobs["max_parallel_jobs"]["settable_via"]
  assert knobs["source_dataset"]["channel"] == "io"
  for key in ("source_dataset", "landing_dataset", "tables",
              "max_tables_per_job", "prep_workers", "max_parallel_jobs"):
    assert "composer" in knobs[key]["settable_via"], key
    assert knobs[key]["composer_param"] == key
  for key in ("batch_index", "batch_count"):
    assert "config_key" not in knobs[key]
    assert knobs[key]["settable_via"] == ["cli", "flex"]
