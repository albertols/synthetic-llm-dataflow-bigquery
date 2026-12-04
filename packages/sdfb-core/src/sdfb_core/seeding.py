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
"""Per-batch seed derivation, with or without an explicit ``--seed``.

Without a seed, ``seed=None`` would reach the engines' ``_mix_seed(None) → 0``
path and every batch would replay an identical draw (the 97.6 %-duplicate
defect from the 2026-07 E2E report). Deriving from ``(run_id, batch_id)``
keeps runs reproducible — re-running the same run_id reproduces the exact
output — while guaranteeing no two batches share an RNG stream.

With a seed, the batch seed is derived from ``(seed, batch_id)`` the same
way, never added: ``seed + batch_id`` made the launch seeded ``s + 1`` replay
the launch seeded ``s`` one batch along (`derive_seeded_batch_seed`).

Design: docs/DESIGN.md §4 Relational generation
(ADR 0037).
"""

from __future__ import annotations

import hashlib


def derive_batch_seed(run_id: str, batch_id: int) -> int:
  """Stable, collision-resistant seed from (run_id, batch_id), in [0, 2^63)."""
  digest = hashlib.blake2b(
      f"{run_id}\x1f{batch_id}".encode(), digest_size=8).digest()
  return int.from_bytes(digest, "big") >> 1


def derive_seeded_batch_seed(seed: int, batch_id: int) -> int:
  """Stable seed for one batch of a launch with an explicit seed, in
    [0, 2^63).

    A hash of the pair, not their sum. With ``seed + batch_id`` two
    launches whose seeds were closer than a launch has batches drew most
    batches from the same seeds: seeds 1 and 2 landed 4,976 of 5,000 rows
    the same (2026-12-03, the local loop). Hashed, every ``(seed,
    batch_id)`` pair is its own stream, as every ``(run_id, batch_id)`` pair
    already was.

    The payload starts with ``seed`` and a separator a run id never holds,
    so a seeded launch and an unseeded one cannot share a batch seed.
    """
  return derive_batch_seed(f"seed\x1f{int(seed)}", batch_id)


def derive_key_seed(run_id: str, key: tuple, salt: str = "") -> int:
  """Stable seed for one parent key's children (design 2026-09-10):
    the same parent yields the same children on a re-run of ``run_id``
    and on a retried bundle. ``repr`` keeps mixed-type tuples total.

    ``salt`` (design 2026-09-11, ADR 0037) mixes in a second stream for
    the same ``(run_id, key)`` — e.g. one per conditional edge, so two
    edges shuffle a key's candidates independently. The default keeps
    every seed derived before ``salt`` existed byte-identical: an empty
    salt hashes exactly the pre-``salt`` payload, no separator added.
    """
  payload = f"{run_id}\x1f{key!r}"
  if salt:
    payload = f"{payload}\x1f{salt}"
  digest = hashlib.blake2b(payload.encode(), digest_size=8).digest()
  return int.from_bytes(digest, "big") >> 1
