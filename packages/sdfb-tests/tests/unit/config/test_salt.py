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
"""A cache built under one value is never served under another (ADR 0043).

Design: docs/DESIGN.md §8 Configuration
(ADR 0043).
"""
import pytest
from sdfb_core.config import salt
from sdfb_core.config.catalogue import CACHES, load_catalogue
from sdfb_core.config.model import DEFAULT_CONFIG, GeneratorConfig
from sdfb_core.config.salt import built_under, salted, settings_salt

# The value of every cache-shaping key under which the unsuffixed cache keys
# of every deployment were built. Frozen: when a default moves, the old
# value goes into `salt.BUILT_UNDER` and this table does not change.
UNSUFFIXED_AT = {
    "free_text.closed_vocabulary_unseen_mass": None,
    "free_text.free_text_max_categories": 50,
    "free_text.free_text_min_mean_len": 20,
    "free_text.free_text_pool_max": 512,
    "free_text.free_text_unique_ratio": 0.9,
    "free_text.pool_format_collapse_rounds": 2,
    "free_text.pool_parallel_choices": 4,
    "free_text.pool_stagnation_min_novel": 4,
    "free_text.pool_stagnation_window": 3,
    "free_text.pool_values_per_call": 32,
    "free_text.source_domain_cap": 1000000,
    "generation.row_structure_llm": "off",
    "rag.bge_max_length": 512,
    "rag.max_free_text_values_per_column": 1024,
    "rag.rag_top_k": 8,
    "sampling.length_percentiles": (0.05, 0.5, 0.95),
    "sampling.null_pattern_max_cols": 64,
    "sampling.null_pattern_top_k": 8,
    "sampling.shape_mix_top_k": 8,
    "sampling.top_values_max_distinct": 50,
    "sampling.top_values_top_k": 8,
}


def _config(dotted: str, value: object) -> GeneratorConfig:
  section, key = dotted.split(".")
  return GeneratorConfig.model_validate({section: {key: value}})


def test_the_values_the_unsuffixed_keys_were_built_under_never_move():
  """A default of a cache-shaping key cannot move on its own: the rows
    stored under the old value would be served to the new one. Moving it
    takes an entry in `salt.BUILT_UNDER`; a new shaping key takes a row
    here."""
  shaping = {
      dotted for keys in load_catalogue().caches_shaped_by.values()
      for dotted in keys
  }
  assert shaping == set(UNSUFFIXED_AT)
  assert {dotted: built_under(dotted) for dotted in shaping} == UNSUFFIXED_AT


def test_a_moved_default_takes_a_suffix_and_the_old_value_none(monkeypatch):
  """What `BUILT_UNDER` is for, on a key whose default has not moved: say
    its caches were built under another value, and the default is the one
    that takes a suffix."""
  moved = "rag.rag_top_k"
  monkeypatch.setitem(salt.BUILT_UNDER, moved, 4)
  assert len(settings_salt(DEFAULT_CONFIG, "freetext_pools")) == 12
  assert settings_salt(_config(moved, 4), "freetext_pools") == ""


def test_a_value_the_caches_were_built_under_can_be_none(monkeypatch):
  """Looked up by membership: an old value of None ("off") is a value, not
    a missing entry that falls back to the default."""
  moved = "rag.rag_top_k"
  monkeypatch.setitem(salt.BUILT_UNDER, moved, None)
  assert built_under(moved) is None
  assert len(settings_salt(DEFAULT_CONFIG, "freetext_pools")) == 12


def test_a_suffix_does_not_depend_on_what_the_default_is_now(monkeypatch):
  """Rows stored under a value keep their key when that value becomes the
    default: the suffix is computed from the value, never from the default."""
  moved, value = "free_text.closed_vocabulary_unseen_mass", 0.01
  before = settings_salt(_config(moved, value), "freetext_pools")
  monkeypatch.setitem(salt.BUILT_UNDER, moved, None)
  assert settings_salt(_config(moved, value), "freetext_pools") == before
  assert len(before) == 12


@pytest.mark.parametrize("cache", CACHES)
def test_defaults_leave_every_cache_key_unchanged(cache):
  """True of a cache while no default that shapes it has moved."""
  moved = set(salt.BUILT_UNDER) & set(load_catalogue().caches_shaped_by[cache])
  assert bool(settings_salt(DEFAULT_CONFIG, cache)) == bool(moved)
  assert salted("v1", "") == "v1"


def test_a_file_restating_a_default_is_still_unsalted():
  cfg = GeneratorConfig.model_validate({
      "rag": {
          "rag_top_k": 8
      },
      "free_text": {
          "pool_stagnation_min_novel": 4
      }
  })
  assert settings_salt(cfg, "freetext_pools") == ""


def test_a_changed_value_salts_only_the_caches_it_shapes():
  cfg = GeneratorConfig.model_validate({"rag": {"bge_max_length": 256}})
  assert len(settings_salt(cfg, "rag_chunks")) == 12
  assert settings_salt(cfg, "freetext_pools") == ""
  assert settings_salt(cfg, "source_stats") == ""
  assert salted("v1", settings_salt(cfg, "rag_chunks")).startswith("v1+cfg.")


def test_salt_is_deterministic_and_value_sensitive():
  a = GeneratorConfig.model_validate({"rag": {"rag_top_k": 4}})
  b = GeneratorConfig.model_validate({"rag": {"rag_top_k": 4}})
  c = GeneratorConfig.model_validate({"rag": {"rag_top_k": 5}})
  assert settings_salt(a,
                       "freetext_pools") == settings_salt(b, "freetext_pools")
  assert settings_salt(a,
                       "freetext_pools") != settings_salt(c, "freetext_pools")
