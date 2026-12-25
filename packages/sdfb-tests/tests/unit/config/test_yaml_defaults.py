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
"""`generator.yaml` holds the defaults; the model keeps the types only
(ADR 0043).

Design: docs/DESIGN.md §2 Engines; §4 Relational generation; §5 Fidelity;
§8 Configuration
(ADR 0043, 0045, 0048, 0050, 0053, 0054).
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest
from sdfb_core.config.defaults import (GENERATOR_YAML, defaults_digest,
                                       load_defaults)
from sdfb_core.config.catalogue import load_catalogue, render_text
from sdfb_core.config.model import (DEFAULT_CONFIG, IDENTITY_KEYS,
                                    SECTION_TYPES, GeneratorConfig)

_REPO = Path(__file__).resolve().parents[5]
_MODEL_PY = _REPO / "packages/sdfb-core/src/sdfb_core/config/model.py"
_SCRIPT = _REPO / "scripts/doc/render_generator_config.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
  return subprocess.run([sys.executable, str(_SCRIPT), *args],
                        capture_output=True,
                        text=True,
                        check=False,
                        cwd=_REPO)


def _copy(tmp_path: Path) -> Path:
  target = tmp_path / "generator.yaml"
  target.write_bytes(GENERATOR_YAML.read_bytes())
  return target


def _set_similarity(path: Path, value: str) -> None:
  text = path.read_text(encoding="utf-8")
  assert text.count("\n  similarity: 0.5\n") == 1
  path.write_text(
      text.replace("\n  similarity: 0.5\n", f"\n  similarity: {value}\n"),
      encoding="utf-8")


def test_default_config_is_the_yaml():
  from_yaml = GeneratorConfig.model_validate(load_defaults())
  assert (DEFAULT_CONFIG.model_dump(mode="python") == from_yaml.model_dump(
      mode="python"))


def test_model_py_holds_no_default_literal():
  calls = [
      node for node in ast.walk(ast.parse(_MODEL_PY.read_text()))
      if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and
      node.func.id in {"_flag", "_const"}
  ]
  assert calls  # the walk found the fields
  for call in calls:
    assert not call.args, f"line {call.lineno}: a positional default"
    assert all(k.arg != "default" for k in call.keywords), (
        f"line {call.lineno}: a default= keyword")


def test_a_changed_yaml_value_changes_the_default(tmp_path):
  target = _copy(tmp_path)
  _set_similarity(target, "0.7")
  assert load_defaults(target)["generation"]["similarity"] == 0.7
  assert load_defaults()["generation"]["similarity"] == 0.5


def test_the_root_path_is_the_packaged_file():
  # A link here; the Dataflow Solution Guides copy carries the same bytes as
  # a real file (scripts/dsg/sync.py copies through the link, and
  # test_dsg_overlay pins the link in this repository).
  root = _REPO / "config/generator.yaml"
  assert root.read_bytes() == GENERATOR_YAML.read_bytes()
  if root.is_symlink():
    assert root.resolve() == GENERATOR_YAML.resolve()


def test_the_digest_is_the_file_bytes(tmp_path):
  target = _copy(tmp_path)
  digest = defaults_digest(target)
  assert digest == defaults_digest() and len(digest) == 12
  _set_similarity(target, "0.7")
  assert defaults_digest(target) != digest


def test_a_wrong_config_version_is_refused(tmp_path):
  target = _copy(tmp_path)
  text = target.read_text(encoding="utf-8")
  target.write_text(
      text.replace("\nconfig_version: 1\n", "\nconfig_version: 2\n"),
      encoding="utf-8")
  with pytest.raises(ValueError, match="config_version"):
    load_defaults(target)


def _scramble_comments(path: Path) -> None:
  lines = path.read_text(encoding="utf-8").splitlines()
  out = []
  for line in lines:
    stripped = line.lstrip()
    if stripped.startswith("# ") and ":" not in stripped:
      out.append(line[:len(line) - len(stripped)] + "# scrambled")
    else:
      out.append(line)
  path.write_text("\n".join(out) + "\n", encoding="utf-8")


def test_fix_never_changes_a_value(tmp_path):
  target = _copy(tmp_path)
  _set_similarity(target, "0.7")
  before = load_defaults(target)
  _scramble_comments(target)
  assert _run("--check", str(target)).returncode == 1
  fixed = _run("--fix", str(target))
  assert fixed.returncode == 0, fixed.stderr
  assert load_defaults(target) == before
  assert load_defaults(target)["generation"]["similarity"] == 0.7
  assert "scrambled" not in target.read_text(encoding="utf-8")
  assert _run("--check", str(target)).returncode == 0


def test_check_fails_on_stale_comments(tmp_path):
  target = _copy(tmp_path)
  lines = target.read_text(encoding="utf-8").splitlines()
  at = lines.index("  similarity: 0.5")
  lines[at - 1] = "  # a stale comment"
  target.write_text("\n".join(lines) + "\n", encoding="utf-8")
  checked = _run("--check", str(target))
  assert checked.returncode == 1
  assert "generation.similarity" in checked.stderr
  assert _run("--check").returncode == 0


def test_every_yaml_key_is_a_model_field_and_back():
  values = load_defaults()
  assert set(values) == set(SECTION_TYPES)
  identity = {d.split(".", 1)[1] for d in IDENTITY_KEYS.values()}
  for section, cls in SECTION_TYPES.items():
    assert set(values[section]) == set(cls.model_fields) - identity, section


def test_the_image_resolves_the_root_link():
  # The relative link resolves only where config/ and packages/sdfb-core/src
  # land side by side under the one WORKDIR.
  final = (_REPO / "docker/Dockerfile").read_text().rsplit("\nFROM ", 1)[1]
  assert "\nWORKDIR /workspace\n" in final
  assert "\nCOPY packages/sdfb-core/src packages/sdfb-core/src\n" in final
  assert "\nCOPY config config\n" in final


# 87.5 % of the 749-line baseline: full catalogue text, separators kept.
_BASE_BUDGET = 656
# Task 3's additions, exactly: the three serving launch keys (gpu,
# sdk_containers, launcher_machine_type) at 4 lines each (blank, head, ↑/↓,
# value; their longer text is the catalogue's tip, shown by the GUI), and
# vllm_dtype's `# null = derived from gpu` line. The edited build-layer
# entries keep their line count.
_SERVING_LAUNCH_KEYS_LINES = 3 * 4
_VLLM_DTYPE_NULL_LINE = 1
# Task 5's identity key launch.generator_defaults_digest: blank + 6 comment
# lines + the commented null. Ruling R10: R1's 4-lines-per-key limit was
# sized for short serving entries and R4 forbids clipping catalogue text, so
# this identity key's full text costs 8.
_DEFAULTS_DIGEST_KEY_LINES = 8
# launch.max_parallel_jobs' purpose names both of its readers and the
# Variable over them (ADR 0045, revised 2026-10-31): one line more.
_MAX_PARALLEL_JOBS_PURPOSE_LINE = 1
# ADR 0048's generation.row_structure: blank, three lines of purpose, three
# of ↑/↓ (two modes, each said in full), the value.
_ROW_STRUCTURE_KEY_LINES = 8
# ADR 0048's free_text.closed_vocabulary_unseen_mass: blank, three lines of
# purpose, three of ↑/↓, the `# null =` line, the value.
_CLOSED_VOCABULARY_KEY_LINES = 9
# ADR 0048's generation.row_structure_llm: blank, three lines of purpose,
# four of ↑/↓, the value.
_ROW_STRUCTURE_LLM_KEY_LINES = 9
# ADR 0048's generation.min_value_count: blank, three lines of purpose,
# three of ↑/↓, the value.
_MIN_VALUE_COUNT_KEY_LINES = 8
# ADR 0053's `great` section, the first new section since the baseline. Its
# frame: two rules, the title, `great:` and the blank line that ends it. Its
# eight keys at their full catalogue text, in file order: base_model_uri
# (seven comment lines and the value; the first key has no blank above),
# then blank, comments and value for fit_steps, fit_seconds_max,
# fit_batch_size, learning_rate, temperature, max_columns and sample_batch.
_GREAT_SECTION_FRAME_LINES = 5
_GREAT_KEYS_LINES = 8 + 7 + 6 + 6 + 7 + 7 + 8 + 6
# ADR 0050's free_text.pool_max_sequences: blank, three lines of purpose,
# three of ↑/↓, the `# null =` line, the value.
_POOL_MAX_SEQUENCES_KEY_LINES = 9
# ADR 0050's serving.vllm_server_args: blank, three lines of purpose, four
# of ↑/↓ (two flags named in full), the value.
_VLLM_SERVER_ARGS_KEY_LINES = 9
# ADR 0050's free_text.code_max_mean_len: blank, three lines of purpose,
# three of ↑/↓, the value.
_CODE_MAX_MEAN_LEN_KEY_LINES = 8
# ADR 0054's `nemo` section, the second new section since the baseline. Its
# frame: two rules, the title, `nemo:` and the blank line that ends it. Its
# nine keys at their full catalogue text, in file order: adapters_uri (seven
# comment lines and the value; the first key has no blank above), then blank,
# comments and value for text_columns, fit_records, fit_seconds_cap,
# records_per_example, lora_rank, row_temperature, sequences_per_request and
# record_guide.
_NEMO_SECTION_FRAME_LINES = 5
_NEMO_KEYS_LINES = 8 + 9 + 9 + 7 + 11 + 6 + 6 + 7 + 11
# ADR 0054 also names its engine in generation.engine's purpose and the a100
# profile in serving.gpu's ↑ line: one more comment line each.
_B5_ENGINE_AND_A100_LINES = 2
_LINE_BUDGET = (
    _BASE_BUDGET + _SERVING_LAUNCH_KEYS_LINES + _VLLM_DTYPE_NULL_LINE +
    _DEFAULTS_DIGEST_KEY_LINES + _MAX_PARALLEL_JOBS_PURPOSE_LINE +
    _ROW_STRUCTURE_KEY_LINES + _CLOSED_VOCABULARY_KEY_LINES +
    _ROW_STRUCTURE_LLM_KEY_LINES + _MIN_VALUE_COUNT_KEY_LINES +
    _POOL_MAX_SEQUENCES_KEY_LINES + _VLLM_SERVER_ARGS_KEY_LINES +
    _CODE_MAX_MEAN_LEN_KEY_LINES + _GREAT_SECTION_FRAME_LINES +
    _GREAT_KEYS_LINES + _NEMO_SECTION_FRAME_LINES + _NEMO_KEYS_LINES +
    _B5_ENGINE_AND_A100_LINES)


def test_reference_is_compact():
  lines = GENERATOR_YAML.read_text(encoding="utf-8").splitlines()
  assert len(lines) <= _LINE_BUDGET, len(lines)


def _paragraphs(dotted: str) -> list[str]:
  """The comment lines above `section.key`, joined into paragraphs (a
  paragraph starts at `# Label — `, `# ↑ ` or `# null = `)."""
  section, key = dotted.split(".")
  lines = GENERATOR_YAML.read_text(encoding="utf-8").splitlines()
  start = lines.index(f"{section}:")
  at = next(
      i for i in range(start, len(lines))
      if lines[i].strip() in {f"{key}:", f"# {key}: null"} or
      lines[i].startswith(f"  {key}:"))
  above = []
  while lines[at - 1].startswith("  #"):
    at -= 1
    above.insert(0, lines[at][4:])
  paragraphs: list[str] = []
  for line in above:
    if not paragraphs or line.startswith(("↑ ", "null = ")):
      paragraphs.append(line)
    else:
      paragraphs[-1] += " " + line
  return paragraphs


def test_compact_entry_layout():
  paragraphs = _paragraphs("generation.similarity")
  head, raise_lower = paragraphs[0], paragraphs[1]
  assert head.startswith("Similarity — ") and "--similarity" in head
  assert raise_lower.startswith("↑ ") and " · ↓ " in raise_lower


def test_no_comment_is_clipped():
  cat = load_catalogue()
  text = GENERATOR_YAML.read_text(encoding="utf-8")
  for section, cls in SECTION_TYPES.items():
    for key in cls.model_fields:
      dotted = f"{section}.{key}"
      entry = cat.entries[dotted]
      shown = " ".join(" ".join(_paragraphs(dotted)).split())
      for field in (entry.purpose, entry.up, entry.down):
        assert " ".join(render_text(field).split()) in shown, dotted
  # "…" only where the catalogue's own text has one.
  texts = [
      render_text(f)
      for section, cls in SECTION_TYPES.items()
      for key in cls.model_fields
      for f in (cat.entries[f"{section}.{key}"].purpose,
                cat.entries[f"{section}.{key}"].up,
                cat.entries[f"{section}.{key}"].down)
  ]
  assert text.count("…") == sum(t.count("…") for t in texts)
