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
"""Source tables whose text the model writes, for the local emulators.

    uv run python scripts/local/text_scenarios.py check
    uv run python scripts/local/seed_emulators.py --text all

The skew scenarios (`skew_scenarios.py`) hold numbers, codes and instants,
and the public `thelook_ecommerce` tables are loaded with no description: at
the product's defaults a launch on either never calls the model. Its
free-text route, the pool ladder and the constraint router run only where a
column description carries an `llm_prompt_constraint` (ADR 0024), as the
columns of a curated warehouse table do.

These scenarios are the public `thelook_ecommerce` rows again
(`public_data.py`; nothing new is downloaded), in a dataset of their own.
The descriptions are on the LANDING tables, provisioned empty before the
first launch as a deployment's Terraform provisions them: a launch reads its
steering from there and strips whatever the source says
(`run_pipeline.py::overlay_target_metadata`). The source tables carry none.

  catalog   `products`, every row. One column the model writes (`name`),
            one the constraint router samples from its pattern without the
            model (`sku`), and an order between two amounts whose gap is as
            wide as the amounts (`cost` <= `retail_price`): a copula keeps
            it as correlation, not as a rule
  people    a seeded choice of `users`. Four columns the model writes at
            once (`first_name`, `last_name`, `street_address`, `city`), and
            one the router samples from its pattern (`email`). In the source
            the city fixes the state and the email is built from the two
            names: a pool breaks both, which is what the scenario is for

`thelook_ecommerce` itself stays as it is, undescribed, like the tables of
the deployment the relational launches mirror.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, NamedTuple

import numpy as np
import public_data
import pyarrow as pa

SOURCE_DATASET = "thelook_text"
LANDING_DATASET = "thelook_text_synthetic"
SEED = 20261204
# The marker a column description carries its generation hints under.
MARKER = "llm_prompt_constraint"


def _described(prose: str, **constraint: Any) -> str:
  """A column description: `prose`, then the constraint object when one
    is given, as ADR 0024 reads it out of a description."""
  if not constraint:
    return prose
  return f"{prose} {json.dumps({MARKER: constraint}, ensure_ascii=False)}"


class Scenario(NamedTuple):
  """One text scenario: the public table it is made of, how many of its
    rows (None: every row), and its column descriptions."""
  source: str
  rows: int | None
  what: str
  descriptions: dict[str, str]


# The examples are invented for this file: an example is shown to the model
# and is rejected if it comes back, so it must never be a source value.
_CATALOG = {
    "id":
        "Product key.",
    "cost":
        "What the retailer pays for one unit, in US dollars; never above "
        "the retail price.",
    "category":
        "Product category, from a closed list.",
    "name":
        _described(
            "Product title as shown on the product page.",
            route="llm",
            format="clothing product title: the brand, who it is for "
            "(Men's, Women's), then the item and its style",
            examples=[
                "Northfield Men's Slim Fit Oxford Shirt",
                "Calloway Women's Ribbed Knit Cardigan"
            ],
            locale="en-US",
            notes="Fictitious brands and items; never a real product title."),
    "brand":
        "Brand that makes the product.",
    "retail_price":
        "What a customer pays for one unit, in US dollars; at or above the "
        "cost.",
    "department":
        "Men or Women.",
    "sku":
        _described(
            "Stock keeping unit.",
            format="32-character uppercase hexadecimal identifier",
            pattern="^[0-9A-F]{32}$",
            length=32),
    "distribution_center_id":
        "Distribution centre that ships the product.",
}

_PEOPLE = {
    "id":
        "Customer key.",
    "first_name":
        _described(
            "Given name.",
            route="llm",
            format="one given name, capitalised",
            examples=["Marisol", "Tobias"],
            notes="Fictitious; no title, no initial."),
    "last_name":
        _described(
            "Family name.",
            route="llm",
            format="one family name, capitalised",
            examples=["Okafor", "Lindqvist"],
            notes="Fictitious."),
    "email":
        _described(
            "Contact address, built from the two names.",
            format="lowercase letters, then @example.com, @example.net or "
            "@example.org",
            pattern="^[a-z]{4,24}@example\\.(com|net|org)$"),
    "age":
        "Age in years.",
    "gender":
        "M or F.",
    "state":
        "State, province or region of the address.",
    "street_address":
        _described(
            "First line of the postal address.",
            route="llm",
            format="house number, street name, then optionally Apt. or "
            "Suite and a unit number",
            examples=["4821 Juniper Hollow Apt. 212", "97 Calder Row"],
            notes="Fictitious."),
    "postal_code":
        "Postal code of the address.",
    "city":
        _described(
            "City of the address.",
            route="llm",
            format="one city name",
            examples=["Port Lindhaven", "East Marlow"],
            notes="Fictitious."),
    "country":
        "Country of the address.",
    "latitude":
        "Latitude of the address, in degrees.",
    "longitude":
        "Longitude of the address, in degrees.",
    "traffic_source":
        "How the customer first arrived, from a closed list.",
    "created_at":
        "When the account was created.",
}

SCENARIOS: dict[str, Scenario] = {
    "catalog":
        Scenario(
            "products", None, "one column the model writes, one the "
            "router samples, an order between two amounts", _CATALOG),
    "people":
        Scenario(
            "users", 30_000, "four columns the model writes at once, "
            "one the router samples", _PEOPLE),
}


def build(name: str,
          tables: public_data.Tables,
          rows: int | None = None) -> pa.Table:
  """Scenario `name` of the public `tables`: real rows only, in key order.

    The same `tables`, name and row count always give the same table: the
    choice is seeded from the scenario's position, not its name.
    """
  scenario = SCENARIOS[name]
  table = tables[scenario.source]
  wanted = rows or scenario.rows
  if wanted is None or wanted >= table.num_rows:
    return table.sort_by("id")
  rng = np.random.default_rng([SEED, list(SCENARIOS).index(name)])
  picked = np.sort(rng.choice(table.num_rows, size=wanted, replace=False))
  return table.take(pa.array(picked)).sort_by("id")


def schema(name: str, table: pa.Table) -> list[dict[str, str]]:
  """The scenario's LANDING schema: the source's columns, described."""
  return public_data.bigquery_schema(table, SCENARIOS[name].descriptions)


def constrained(name: str) -> dict[str, dict[str, Any]]:
  """The columns of scenario `name` whose description carries a
    constraint, with the constraint."""
  found = {}
  for column, text in SCENARIOS[name].descriptions.items():
    start = text.find("{")
    if start >= 0:
      found[column] = json.loads(text[start:])[MARKER]
  return found


def summary(tables: dict[str, pa.Table]) -> str:
  """One line per scenario table: its size and who writes its text."""
  lines = [
      "  " + "table".ljust(10) + "rows".rjust(9) +
      "  the model writes / the router"
  ]
  for name, table in tables.items():
    marked = constrained(name)
    model = sorted(c for c, k in marked.items() if k.get("route") == "llm")
    router = sorted(c for c, k in marked.items() if k.get("route") != "llm")
    writers = ", ".join(model) + " / " + ", ".join(router)
    lines.append(f"  {name.ljust(10)}{table.num_rows:>9,}  {writers}")
  return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
  """Report each text scenario: its size and its constrained columns."""
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("check", help="the size and columns of every scenario")
  parser.parse_args(sys.argv[1:] if argv is None else argv)
  try:
    tables = public_data.read()
  except FileNotFoundError as error:
    # What to do next is in the message; a traceback would bury it.
    print(error, file=sys.stderr)
    return 1
  print(summary({name: build(name, tables) for name in SCENARIOS}))
  return 0


if __name__ == "__main__":
  sys.exit(main())
