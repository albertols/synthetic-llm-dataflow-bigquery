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
"""Settings salts: a cache built under one value is never served under another.

Four BigQuery caches persist work across runs. Their keys were built from
digests and model ids only, because the values that shape them were fixed
constants. Now that a config file can change those values, each cache key
gains a suffix — empty at the values the unsuffixed keys were built under,
so every existing key is unchanged (ADR 0043).

Those values are the defaults, until a default moves: the rows an
environment stored before the move were built under the old value, and the
new default must not be served them. `BUILT_UNDER` keeps the old value of
every such key, so the new default takes a suffix and a file that sets the
old value finds the old rows (ADR 0043 D8, revised 2026-12-04).

Design: docs/DESIGN.md §5 Fidelity; §8 Configuration
(ADR 0043, 0048, 0050).
"""
from __future__ import annotations

import hashlib
import json

from sdfb_core.config.catalogue import load_catalogue
from sdfb_core.config.model import DEFAULT_CONFIG, GeneratorConfig, value_of

# dotted key -> the value the unsuffixed cache keys were built under, for
# every cache-shaping key whose default has moved since. A key that is not
# here was built under its default. Looked up by membership: an old value
# can be None. tests/unit/config/test_salt.py pins the value of every
# shaping key, so a default cannot move without an entry.
BUILT_UNDER: dict[str, object] = {
    # off until 2026-12-04 (ADR 0048 D1, revised)
    "free_text.closed_vocabulary_unseen_mass": None,
    # unset until 2026-12-04 (ADR 0050 D5, revised)
    "free_text.pool_max_sequences": None,
    # off until 2026-12-06 (ADR 0050, revised)
    "free_text.code_max_mean_len": 0,
}


def built_under(dotted: str) -> object:
  """The value of `dotted` the unsuffixed cache keys were built under."""
  if dotted in BUILT_UNDER:
    return BUILT_UNDER[dotted]
  return value_of(DEFAULT_CONFIG, dotted)


def settings_salt(config: GeneratorConfig, cache: str) -> str:
  """The suffix of `cache`'s keys under `config`: empty when every value
  that shapes the cache is the one the unsuffixed keys were built under."""
  changed = {}
  for dotted in load_catalogue().caches_shaped_by[cache]:
    value = value_of(config, dotted)
    if value != built_under(dotted):
      changed[dotted] = list(value) if isinstance(value, tuple) else value
  if not changed:
    return ""
  blob = json.dumps(changed, sort_keys=True, separators=(",", ":"))
  return hashlib.sha256(blob.encode()).hexdigest()[:12]


def salted(key: str, salt: str) -> str:
  return f"{key}+cfg.{salt}" if salt else key


def pool_store_model_key(model_uri: str, config: GeneratorConfig) -> str:
  """The `model_uri` a persisted free-text pool is keyed on.

  Every pool-store call — the launcher's exists/taint/delete, the worker's
  fetch, the pool branch's write — goes through here, so a pool built
  under one ladder is never served under another."""
  return salted(model_uri, settings_salt(config, "freetext_pools"))
