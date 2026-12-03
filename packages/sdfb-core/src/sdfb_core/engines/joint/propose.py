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
"""Relations a language model proposes, for the data to accept or refuse.

`relations.discover` reads the rules a search can afford: every pair of
instants, every total a least-squares fit gives away. It cannot know that
two columns far apart in a wide table are an opening and a closing date, or
which seven of two hundred amounts add up to an eighth when the fit is
muddied. A model that reads the column names, their descriptions and a few
rows can guess. This module asks it, once per table.

A guess is never trusted. The model answers in a closed vocabulary (four
kinds of relation, over the table's own column names, enforced by the JSON
schema), and `relations.verify` then holds each candidate to the reference
rows with the thresholds a discovered relation meets. A wrong guess costs
one check and changes nothing. That is the split the literature on
model-proposed dependency graphs converged on: the model for structure, the
data for acceptance (TabKG, arXiv 2605.26823; PromptBN, arXiv 2511.00574).

One call per table, whatever the row count (ADR 0013): `choices` answers
from the one self-hosted model at a low temperature, their candidates
pooled. The engine owns the client and the persistence; nothing here calls
a model or knows an engine.

Design: docs/DESIGN.md §5 Fidelity (ADR 0048).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

KINDS = ("sum", "lag", "calendar_part", "determines")
# A table has only so many rules; a longer answer is the model rambling.
MAX_RELATIONS = 32
MAX_SOURCES = 16
# Cells are shown shortened: the model needs the shape of a value, and a
# long text would crowd the columns out of the prompt.
_CELL_CHARS = 32
_DESCRIPTION_CHARS = 160


@dataclass(frozen=True)
class Card:
  """What the model is told about one column."""
  name: str
  kind: str
  description: str = ""


@dataclass(frozen=True)
class Candidate:
  """One proposed relation: `target` from `sources`, by `kind`."""
  kind: str
  target: str
  sources: tuple[str, ...]

  def as_json(self) -> dict[str, Any]:
    return {
        "kind": self.kind,
        "target": self.target,
        "sources": list(self.sources)
    }


def schema(columns: Sequence[str]) -> dict[str, Any]:
  """The JSON schema of an answer: relations over these column names only,
    so a column the table does not have cannot be written."""
  names = list(columns)
  return {
      "type": "object",
      "properties": {
          "relations": {
              "type": "array",
              "maxItems": MAX_RELATIONS,
              "items": {
                  "type": "object",
                  "properties": {
                      "kind": {
                          "type": "string",
                          "enum": list(KINDS)
                      },
                      "target": {
                          "type": "string",
                          "enum": names
                      },
                      "sources": {
                          "type": "array",
                          "minItems": 1,
                          "maxItems": MAX_SOURCES,
                          "items": {
                              "type": "string",
                              "enum": names
                          },
                      },
                  },
                  "required": ["kind", "target", "sources"],
              },
          }
      },
      "required": ["relations"],
  }


def _shown(value: Any) -> str:
  text = "NULL" if value is None else str(value)
  return text if len(text) <= _CELL_CHARS else text[:_CELL_CHARS - 1] + "…"


def prompt(cards: Sequence[Card], rows: Sequence[Mapping[str, Any]]) -> str:
  """The one prompt of a table: its columns, a few rows, the four kinds."""
  lines = [
      "You are given the columns of one database table and a few of its "
      "rows. Name the columns whose value in a row is fixed by other "
      "columns of the same row.", "", "Kinds of relation:",
      "- sum: the target is the sum of the source columns (a total and its "
      "parts).",
      "- lag: the target is never before, or never less than, the one "
      "source column (an opening and a closing date).",
      "- calendar_part: the target is the year, month, day or hour of the "
      "one source column.",
      "- determines: the one source column fixes the target (a code and "
      "its label).", "",
      "Only use the column names listed. Leave out a relation you are not "
      "sure of. Return a JSON object with one key, relations.", "", "Columns:"
  ]
  for card in cards:
    described = card.description.strip().replace("\n", " ")
    if len(described) > _DESCRIPTION_CHARS:
      described = described[:_DESCRIPTION_CHARS - 1] + "…"
    lines.append(f"- {card.name} ({card.kind})" +
                 (f": {described}" if described else ""))
  if rows:
    lines += ["", "Rows:"]
    for row in rows:
      cells = ", ".join(
          f"{card.name}={_shown(row.get(card.name))}" for card in cards)
      lines.append(f"- {cells}")
  return "\n".join(lines)


def parse(answers: Sequence[Any], columns: Sequence[str]) -> list[Candidate]:
  """The candidates of the model's answers, pooled and deduplicated.

    Anything that is not a relation over these columns is dropped without a
    word: an answer is a guess, and a malformed one is a guess not made.
    """
  known = set(columns)
  seen: dict[tuple, Candidate] = {}
  for answer in answers:
    relations = answer.get("relations") if isinstance(answer, Mapping) else None
    if not isinstance(relations, list):
      continue
    for item in relations:
      if not isinstance(item, Mapping):
        continue
      kind, target, sources = item.get("kind"), item.get("target"), item.get(
          "sources")
      if kind not in KINDS or target not in known or not isinstance(
          sources, list):
        continue
      named = tuple(
          dict.fromkeys(s for s in sources if s in known and s != target))
      if not named:
        continue
      if kind != "sum":
        named = named[:1]
      key = (kind, target, tuple(sorted(named)))
      seen.setdefault(key, Candidate(str(kind), str(target), named))
  return list(seen.values())


def dumps(candidates: Sequence[Candidate]) -> str:
  """Candidates as one JSON string, for a store that holds strings."""
  return json.dumps([c.as_json() for c in candidates], separators=(",", ":"))


def loads(text: str, columns: Sequence[str]) -> list[Candidate]:
  """The inverse of `dumps`, held to the same rules as a model's answer."""
  try:
    relations = json.loads(text)
  except (TypeError, ValueError):
    return []
  return parse([{"relations": relations}], columns)


__all__ = [
    "KINDS", "Candidate", "Card", "dumps", "loads", "parse", "prompt", "schema"
]
