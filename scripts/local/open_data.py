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
"""Open datasets for the local loop: payments, claims, mortgages, Spain.

    uv run python scripts/local/open_data.py list
    uv run python scripts/local/open_data.py fetch payments
    uv run python scripts/local/open_data.py fetch all
    uv run python scripts/local/open_data.py check

The loop's first tables are a retailer's catalogue and a taxi fleet. These
five add the shapes a bank, an insurer or a public register has:

  payments      synthetic card payments (IBM TabFormer): a card and its
                payments, signed amounts, a long tail of merchants
  claims        synthetic Medicare claims (CMS DE-SynPUF): a beneficiary
                and their inpatient and outpatient claims, wide rows with
                blocks of NULLs and ordered dates
  mortgages     US mortgage applications of one state and year (HMDA):
                one wide table of codes, sentinels and ratios
  housing_es    energy certificates of dwellings in Catalonia: letters
                that follow numbers, totals that are sums of parts on nine
                rows in ten, a place hierarchy and real street text
  accidents_es  traffic accidents in the city of Madrid: an accident and
                the people involved

Each is downloaded once, without an account, into `data/open/<name>/`
(gitignored), as one Parquet file a table and a `manifest.json` that says
where the rows came from, when, and how many there are. Nothing of it is
ever committed, and `housing_es` (real building addresses) and `mortgages`
(coarse demographics of real applicants) never leave that folder: tests use
invented rows and documents show aggregates.

A file that never changes is pinned by size and MD5 (`claims`); a slice of
one (`payments`) or of a live portal is recorded in the manifest and checked
by its columns and a floor on its rows, because the same request need not
return the same bytes twice.

Every source's terms and the attribution it asks for are in `DATASETS` and
printed by `list`.

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# The readers are long lists of columns; a reader is one function per source.
# pylint: disable=too-many-lines

from __future__ import annotations

import argparse
import csv
import datetime
import gzip
import hashlib
import io
import json
import sys
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import public_data
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
from public_data import ForeignKey, Snapshot, Tables

REPO = Path(__file__).resolve().parents[2]
CACHE = REPO / "data" / "open"
MANIFEST = "manifest.json"
USER_AGENT = "open-data-fetch/1.0"
MARKER = "llm_prompt_constraint"

Opener = Callable[..., Any]

# ---------------------------------------------------------------------------
# payments: IBM TabFormer, synthetic card transactions
# ---------------------------------------------------------------------------
PAYMENTS_URL = ("https://media.githubusercontent.com/media/IBM/TabFormer/main/"
                "data/credit_card/transactions.tgz")
# The file holds 24 million payments of 2,000 users over three decades,
# sorted by user: the slice is one year of the first users, read off the
# head of the stream, which is then closed.
PAYMENTS_USERS = 300
PAYMENTS_YEAR = 2019
_TAR_BLOCK = 512

# ---------------------------------------------------------------------------
# claims: CMS DE-SynPUF, Sample 1
# ---------------------------------------------------------------------------
_CMS = ("https://www.cms.gov/research-statistics-data-and-systems/"
        "downloadable-public-use-files/synpufs/downloads")
CLAIMS_FILES: dict[str, tuple[str, Snapshot]] = {
    "beneficiaries":
        (f"{_CMS}/de1_0_2008_beneficiary_summary_file_sample_1.zip",
         Snapshot(3_119_160, "PWwkrV/DjWYSuVWCHRoPog==")),
    "inpatient_claims":
        (f"{_CMS}/de1_0_2008_to_2010_inpatient_claims_sample_1.zip",
         Snapshot(4_162_147, "3dVvRq7uGLldO9sKa5Un/w==")),
    "outpatient_claims":
        (f"{_CMS}/de1_0_2008_to_2010_outpatient_claims_sample_1.zip",
         Snapshot(34_456_300, "opsuCNUnlSW2p0sq04JswQ==")),
}
_CLAIM_DATES = ("clm_from_dt", "clm_thru_dt", "clm_admsn_dt",
                "nch_bene_dschrg_dt", "bene_birth_dt", "bene_death_dt")

# ---------------------------------------------------------------------------
# mortgages: HMDA loan application register, one state and year
# ---------------------------------------------------------------------------
MORTGAGES_STATE = "OR"
MORTGAGES_YEAR = 2023
MORTGAGES_URL = ("https://ffiec.cfpb.gov/v2/data-browser-api/view/csv?" +
                 urlencode({
                     "states": MORTGAGES_STATE,
                     "years": MORTGAGES_YEAR,
                     "actions_taken": "1,2,3,4,5,6,7,8"
                 }))
# What the register writes where a number is not reported.
_MORTGAGE_NULLS = ("", "NA", "Exempt")
_MORTGAGE_MONEY = ("loan_amount", "total_loan_costs", "total_points_and_fees",
                   "origination_charges", "discount_points", "lender_credits",
                   "property_value")
_MORTGAGE_FLOATS = ("loan_to_value_ratio", "interest_rate", "rate_spread",
                    "income", "tract_minority_population_percent",
                    "tract_to_msa_income_percentage")
_MORTGAGE_INTEGERS = ("activity_year", "loan_term", "prepayment_penalty_term",
                      "intro_rate_period", "tract_population",
                      "ffiec_msa_md_median_family_income",
                      "tract_owner_occupied_units",
                      "tract_one_to_four_family_homes",
                      "tract_median_age_of_housing_units")

# ---------------------------------------------------------------------------
# housing_es: energy performance certificates, Catalonia
# ---------------------------------------------------------------------------
HOUSING_URL = "https://analisi.transparenciacatalunya.cat/resource/j6ii-t3w2.csv"
HOUSING_YEAR = 2024
HOUSING_PAGE = 50_000
# The same point as longitud and latitud, as text.
_HOUSING_DROPPED = ("georeferencia",)
_HOUSING_FLAGS = ("vehicle_electric", "solar_termica", "solar_fotovoltaica",
                  "sistema_biomassa", "xarxa_districte", "energia_geotermica",
                  "rehabilitacio_energetica")
_HOUSING_INTEGERS = ("any_construccio",)
_HOUSING_FLOATS = ("metres_cadastre", "energia_prim_ria_no_renovable",
                   "emissions_de_co2", "consum_d_energia_final",
                   "cost_anual_aproximat_d_energia", "valor_aillaments",
                   "valor_finestres", "valor_aillaments_cte",
                   "valor_finestres_cte", "utm_x", "utm_y",
                   "emissions_calefacci", "emissions_refrigeraci",
                   "emissions_acs", "emissions_enllumenament",
                   "energia_calefacci", "energia_refrigeraci", "energia_acs",
                   "energia_enllumenament", "energia_calefacci_demanda",
                   "energia_refrigeraci_demanda", "ventilacio_us_residencial",
                   "longitud", "latitud")

# ---------------------------------------------------------------------------
# accidents_es: traffic accidents, city of Madrid
# ---------------------------------------------------------------------------
ACCIDENTS_PACKAGE = ("https://datos.madrid.es/api/3/action/package_show?"
                     "id=300228-0-accidentes-trafico-detalle")
ACCIDENTS_YEAR = 2025
# What is true of the accident; the rest of a row is one person involved.
_ACCIDENT_COLUMNS = ("num_expediente", "fecha", "hora", "localizacion",
                     "numero", "cod_distrito", "distrito", "tipo_accidente",
                     "estado_meteorologico", "coordenada_x_utm",
                     "coordenada_y_utm")
_PERSON_COLUMNS = ("tipo_vehiculo", "tipo_persona", "rango_edad", "sexo",
                   "cod_lesividad", "lesividad", "positiva_alcohol",
                   "positiva_droga")


class Terms(NamedTuple):
  """What a source's publisher allows and asks for."""
  licence: str
  url: str
  attribution: str


class Dataset(NamedTuple):
  """One source: its tables, their keys, and how it is fetched.

    `root` is the table a seeded subset is cut from: `rows` of it, evenly
    across its keys, with every row of the other tables that hangs from
    them. `floor` is the fewest rows of each table a fetch may return
    before it is refused.
    """
  what: str
  terms: Terms
  primary_keys: dict[str, str]
  foreign_keys: tuple[ForeignKey, ...]
  root: str
  rows: int
  floor: dict[str, int]
  fetch: Callable[[Opener], tuple[Tables, list[str]]]
  descriptions: dict[str, dict[str, str]]


class OpenDataError(RuntimeError):
  """A source answered with something other than its dataset."""


def described(prose: str, **constraint: Any) -> str:
  """A column description: prose, then the constraint block a launch reads
    off the landing table (docs/DDL_CONTRACT_GUIDE.md)."""
  if not constraint:
    return prose
  block = json.dumps({MARKER: constraint}, ensure_ascii=False)
  return f"{prose} {block}"


def _get(url: str, opener: Opener) -> bytes:
  with opener(
      Request(url, headers={"User-Agent": USER_AGENT}),
      timeout=600) as response:
    return response.read()


def _nulls(table: pa.Table, values: Sequence[str] = ("",)) -> pa.Table:
  """`table` with those values, and blank strings, read as missing in its
    string columns."""
  columns = []
  for field in table.schema:
    column = table.column(field.name)
    if pa.types.is_string(field.type):
      stripped = pc.utf8_trim_whitespace(column)
      column = pc.if_else(
          pc.is_in(stripped, value_set=pa.array(list(values))),
          pa.scalar(None, pa.string()), stripped)
    columns.append(column)
  return pa.table(columns, names=table.column_names)


def _cast(table: pa.Table, columns: Iterable[str],
          kind: pa.DataType) -> pa.Table:
  """The named string columns of `table` as `kind`."""
  for name in columns:
    if name not in table.column_names:
      continue
    values = table.column(name)
    if pa.types.is_decimal(kind):
      values = pc.cast(pc.cast(values, pa.float64()), kind, safe=False)
    else:
      values = pc.cast(values, kind)
    table = table.set_column(table.column_names.index(name), name, values)
  return table


def _whole(table: pa.Table, columns: Iterable[str]) -> pa.Table:
  """The named string columns as integers (`360`, and `360.0` too)."""
  for name in columns:
    if name in table.column_names:
      whole = pc.cast(pc.cast(table.column(name), pa.float64()), pa.int64())
      table = table.set_column(table.column_names.index(name), name, whole)
  return table


def _flags(table: pa.Table, columns: Iterable[str],
           yes: Sequence[str]) -> pa.Table:
  """The named string columns as booleans: true for a value of `yes`,
    missing where the source says nothing."""
  for name in columns:
    if name in table.column_names:
      column = pc.utf8_upper(table.column(name))
      flag = pc.if_else(
          pc.is_null(column), pa.scalar(None, pa.bool_()),
          pc.is_in(column, value_set=pa.array(list(yes))))
      table = table.set_column(table.column_names.index(name), name, flag)
  return table


def _strings(data: bytes, delimiter: str = ",") -> pa.Table:
  """A CSV with a header row, every column as text."""
  header = next(
      csv.reader(
          io.StringIO(data[:1 << 16].decode("utf-8-sig", "replace")),
          delimiter=delimiter))
  return pacsv.read_csv(
      io.BytesIO(data),
      read_options=pacsv.ReadOptions(encoding="utf8"),
      parse_options=pacsv.ParseOptions(
          delimiter=delimiter, newlines_in_values=True),
      convert_options=pacsv.ConvertOptions(
          column_types={name: pa.string() for name in header},
          strings_can_be_null=False))


def _snake(name: str) -> str:
  """A column name BigQuery takes: lower case, no dash, no accent."""
  plain = name.strip().lower().replace("-", "_").replace(" ", "_")
  return plain.translate(str.maketrans("áéíóúñç?", "aeiounc_")).strip("_")


def _renamed(table: pa.Table) -> pa.Table:
  return table.rename_columns([_snake(name) for name in table.column_names])


def _dates(table: pa.Table, columns: Iterable[str], fmt: str) -> pa.Table:
  for name in columns:
    if name in table.column_names:
      parsed = pc.cast(
          pc.strptime(table.column(name), format=fmt, unit="s"), pa.date32())
      table = table.set_column(table.column_names.index(name), name, parsed)
  return table


# -- payments ---------------------------------------------------------------
def payment_lines(stream: Any) -> Iterator[list[str]]:
  """The rows of the one CSV inside the gzipped tar `stream`, header first.

    Read as a stream so that a caller can stop at the row it wants and
    close the connection: the archive is 280 MB and the slice is its head.
    A download cut short ends the rows instead of raising."""
  unzipped = gzip.GzipFile(fileobj=stream)
  unzipped.read(_TAR_BLOCK)  # the tar header of the single member
  reader = csv.reader(io.TextIOWrapper(unzipped, encoding="utf-8", newline=""))
  try:
    yield from reader
  except EOFError:
    return


def parse_payments(rows: Iterable[Sequence[str]],
                   users: int = PAYMENTS_USERS,
                   year: int = PAYMENTS_YEAR) -> Tables:
  """`cards` and `transactions` from TabFormer's rows (header first): the
    payments of `year` made by the first `users` users.

    The source has no key of its own: a card is its user and its index, a
    payment its position in the slice."""
  rows = iter(rows)
  header = [_snake(name) for name in next(rows)]
  at = {name: index for index, name in enumerate(header)}
  kept: list[Sequence[str]] = []
  for row in rows:
    if int(row[at["user"]]) >= users:
      break
    if int(row[at["year"]]) == year:
      kept.append(row)

  def column(name: str) -> list[str]:
    return [row[at[name]] for row in kept]

  card_ids = [
      f"U{int(u):04d}-C{int(c)}"
      for u, c in zip(column("user"), column("card"), strict=True)
  ]
  stamps = [
      datetime.datetime(int(y), int(m), int(d), int(t[:2]), int(t[3:5]))
      for y, m, d, t in zip(
          column("year"),
          column("month"),
          column("day"),
          column("time"),
          strict=True)
  ]
  transactions = pa.table({
      "transaction_id":
          pa.array(range(1,
                         len(kept) + 1), pa.int64()),
      "card_id":
          card_ids,
      "user_id":
          pa.array([int(u) for u in column("user")], pa.int64()),
      "occurred_at":
          pa.array(stamps, pa.timestamp("us")),
      "amount":
          column("amount"),
      "channel":
          column("use_chip"),
      "merchant_id":
          column("merchant_name"),
      "merchant_city":
          column("merchant_city"),
      "merchant_state":
          column("merchant_state"),
      "zip": [z.split(".")[0] for z in column("zip")],
      "mcc":
          column("mcc"),
      "errors": [e.strip().rstrip(",") for e in column("errors")],
      "is_fraud":
          pa.array([f == "Yes" for f in column("is_fraud")], pa.bool_()),
  })
  amount = pc.replace_substring(transactions.column("amount"), "$", "")
  transactions = _nulls(
      transactions.set_column(
          transactions.column_names.index("amount"), "amount", amount))
  transactions = _cast(transactions, ["amount"], pa.decimal128(12, 2))
  used = transactions.group_by(["card_id", "user_id"
                               ]).aggregate([("occurred_at", "min"),
                                             ("occurred_at", "max"),
                                             ("transaction_id", "count")])
  cards = used.rename_columns(
      ["card_id", "user_id", "first_used_at", "last_used_at",
       "payments"]).sort_by("card_id")
  return {"cards": cards, "transactions": transactions}


def fetch_payments(opener: Opener) -> tuple[Tables, list[str]]:
  with opener(
      Request(PAYMENTS_URL, headers={"User-Agent": USER_AGENT}),
      timeout=600) as response:
    tables = parse_payments(payment_lines(response))
  return tables, [PAYMENTS_URL]


# -- claims -----------------------------------------------------------------
def _unzipped(data: bytes) -> bytes:
  with zipfile.ZipFile(io.BytesIO(data)) as archive:
    return archive.read(archive.infolist()[0])


def parse_claims(files: Mapping[str, bytes]) -> Tables:
  """The three DE-SynPUF tables from their CSVs.

    Codes stay text (a state code is `01`, a diagnosis `V5841`), dates are
    dates, amounts are decimals. A claim that runs over the columns of one
    row continues on a second (`SEGMENT` 2) with no dates of its own; the
    first row of each claim is kept, so a claim is one row and `clm_id`
    its key. A column no row fills (the inpatient file has 45) is left
    out."""
  tables: Tables = {}
  for name, data in files.items():
    table = _nulls(_renamed(_strings(data)))
    if "segment" in table.column_names:
      table = table.filter(pc.equal(table.column("segment"), "1"))
      table = table.drop_columns(["segment"])
    filled = [
        field.name
        for field in table.schema
        if table.column(field.name).null_count < table.num_rows
    ]
    table = _dates(table.select(filled), _CLAIM_DATES, "%Y%m%d")
    money = [
        column for column in table.column_names
        if column.endswith(("_amt",
                            "_am")) or column.startswith(("medreimb_",
                                                          "benres_", "pppymt_"))
    ]
    table = _cast(table, money, pa.decimal128(12, 2))
    counts = [c for c in table.column_names if c.endswith(("_mons", "_cnt"))]
    tables[name] = _cast(table, counts, pa.int64())
  return tables


def fetch_claims(opener: Opener) -> tuple[Tables, list[str]]:
  files = {}
  for name, (url, pin) in CLAIMS_FILES.items():
    data = _get(url, opener)
    md5 = public_data._md5(data)  # pylint: disable=protected-access  # the pin's own digest
    if len(data) != pin.size or md5 != pin.md5:
      raise OpenDataError(
          f"{url} is {len(data)} bytes with MD5 {md5}; the pinned file is "
          f"{pin.size} bytes with MD5 {pin.md5}. Check the new file, then "
          "update its entry in CLAIMS_FILES.")
    files[name] = _unzipped(data)
  return parse_claims(files), [url for url, _ in CLAIMS_FILES.values()]


# -- mortgages --------------------------------------------------------------
def parse_mortgages(data: bytes) -> Tables:
  """`applications` from one HMDA export: codes as text, the measures as
    numbers, and `NA` and `Exempt` as missing. The register carries no
    application number, so a row's key is its position."""
  table = _nulls(_renamed(_strings(data)), _MORTGAGE_NULLS)
  table = _cast(table, _MORTGAGE_MONEY, pa.decimal128(14, 2))
  table = _whole(
      _cast(table, _MORTGAGE_FLOATS, pa.float64()), _MORTGAGE_INTEGERS)
  key = pa.array(range(1, table.num_rows + 1), pa.int64())
  return {"applications": table.add_column(0, "application_id", key)}


def fetch_mortgages(opener: Opener) -> tuple[Tables, list[str]]:
  return parse_mortgages(_get(MORTGAGES_URL, opener)), [MORTGAGES_URL]


# -- housing_es -------------------------------------------------------------
def housing_url(offset: int, year: int = HOUSING_YEAR) -> str:
  """One page of the certificates registered in `year`, in a fixed order."""
  return HOUSING_URL + "?" + urlencode({
      "$where": (f"data_entrada between '{year}-01-01T00:00:00' and "
                 f"'{year}-12-31T23:59:59'"),
      "$order": "num_cas",
      "$limit": HOUSING_PAGE,
      "$offset": offset,
  })


def parse_housing(pages: Sequence[bytes]) -> Tables:
  """`certificates` from the register's pages: measures as numbers, the
    yes/no columns as booleans, the day of registration as a date. A
    certificate renewed within the year appears once, by its number."""
  table = pa.concat_tables([_strings(page) for page in pages if page.strip()])
  table = _nulls(
      _renamed(table).drop_columns(
          [c for c in _HOUSING_DROPPED if c in table.column_names]))
  table = _whole(_cast(table, _HOUSING_FLOATS, pa.float64()), _HOUSING_INTEGERS)
  table = _flags(table, _HOUSING_FLAGS, ("SI",))
  day = pc.utf8_slice_codeunits(table.column("data_entrada"), 0, 10)
  table = _dates(
      table.set_column(
          table.column_names.index("data_entrada"), "data_entrada", day),
      ["data_entrada"], "%Y-%m-%d")
  first = table.group_by(
      "num_cas", use_threads=False).aggregate([("data_entrada", "count")])
  if first.num_rows != table.num_rows:
    seen: set[str] = set()
    keep = []
    for value in table.column("num_cas").to_pylist():
      keep.append(value not in seen)
      seen.add(value)
    table = table.filter(pa.array(keep))
  return {"certificates": table.sort_by("num_cas")}


def fetch_housing(opener: Opener) -> tuple[Tables, list[str]]:
  pages, urls, offset = [], [], 0
  while True:
    url = housing_url(offset)
    page = _get(url, opener)
    urls.append(url)
    rows = max(0, page.count(b"\n") - 1)
    if rows:
      pages.append(page)
    if page.count(b"\n") - 1 < HOUSING_PAGE // 2:
      break
    offset += HOUSING_PAGE
  return parse_housing(pages), urls


# -- accidents_es -----------------------------------------------------------
def accidents_file(package: bytes, year: int = ACCIDENTS_YEAR) -> str:
  """The URL of `year`'s CSV in the catalogue entry `package` (the
    portal names its files differently from one year to the next)."""
  resources = json.loads(package)["result"]["resources"]
  for resource in resources:
    url = resource.get("url", "")
    named = resource.get("name", "") + " " + url
    if str(year) in named and url.lower().endswith(".csv"):
      return str(url)
  raise OpenDataError(f"no CSV for {year} in the portal's catalogue entry")


def parse_accidents(data: bytes) -> Tables:
  """`accidents` and `people` from the file's rows, each of which is one
    person involved in an accident and repeats the accident's own columns.

    An accident keeps the columns it carries on its first row; a person is
    numbered within their accident."""
  table = _nulls(_renamed(_strings(data, delimiter=";")))
  number = table.column("num_expediente").to_pylist()
  position: dict[str, int] = {}
  order = []
  for value in number:
    position[value] = position.get(value, 0) + 1
    order.append(position[value])
  people = _flags(
      table.select(["num_expediente", *_PERSON_COLUMNS]),
      ("positiva_alcohol", "positiva_droga"), ("S", "1"))
  ids = [f"{n}-{i}" for n, i in zip(number, order, strict=True)]
  people = people.add_column(0, "person_id", pa.array(ids))
  people = people.add_column(2, "person_no", pa.array(order, pa.int64()))
  firsts = table.filter(pa.array([i == 1 for i in order]))
  accidents = firsts.select(list(_ACCIDENT_COLUMNS))
  stamp = pc.strptime(
      pc.binary_join_element_wise(
          accidents.column("fecha"), accidents.column("hora"), " "),
      format="%d/%m/%Y %H:%M:%S",
      unit="us")
  accidents = accidents.drop_columns(["fecha", "hora"
                                     ]).add_column(1, "occurred_at", stamp)
  accidents = _cast(accidents, ["coordenada_x_utm", "coordenada_y_utm"],
                    pa.float64())
  involved = pa.array(
      [position[n] for n in accidents.column("num_expediente").to_pylist()],
      pa.int64())
  accidents = accidents.append_column("people_involved", involved)
  return {"accidents": accidents, "people": people}


def fetch_accidents(opener: Opener) -> tuple[Tables, list[str]]:
  url = accidents_file(_get(ACCIDENTS_PACKAGE, opener))
  return parse_accidents(_get(url, opener)), [ACCIDENTS_PACKAGE, url]


# ---------------------------------------------------------------------------
# the registry
# ---------------------------------------------------------------------------
_PAYMENTS = {
    "cards": {
        "card_id": "Card key: the user and the card's index.",
        "user_id": "The synthetic cardholder.",
        "first_used_at": "The card's first payment of the year.",
        "last_used_at": "The card's last payment of the year.",
        "payments": "Payments made with the card in the year.",
    },
    "transactions": {
        "transaction_id":
            "Payment key.",
        "card_id":
            "The card that paid.",
        "user_id":
            "The synthetic cardholder.",
        "occurred_at":
            "When the payment was made, local time.",
        "amount":
            "Amount in US dollars; a refund is negative.",
        "channel":
            "How the card was read: chip, swipe or online.",
        "merchant_id":
            "The merchant, as an opaque number.",
        "merchant_city":
            "The merchant's city; ONLINE for a payment made online.",
        "merchant_state":
            "US state, or a country for a payment abroad; empty online.",
        "zip":
            described(
                "The merchant's ZIP code; empty online or abroad.",
                pattern="^[0-9]{4,5}$"),
        "mcc":
            "Merchant category code.",
        "errors":
            "What went wrong, if anything, as a comma-separated list.",
        "is_fraud":
            "Whether the payment is labelled fraudulent.",
    },
}
_CLAIMS = {
    "beneficiaries": {
        "desynpuf_id":
            described("Synthetic beneficiary key.", pattern="^[0-9A-F]{16}$"),
        "bene_birth_dt":
            "Date of birth.",
        "bene_death_dt":
            "Date of death; empty for the living.",
        "sp_state_code":
            "State of residence, as a two-digit code.",
    },
    "inpatient_claims": {
        "clm_id": "Claim key.",
        "desynpuf_id": "The beneficiary the claim is for.",
        "clm_from_dt": "First day the claim covers; never after the last.",
        "clm_thru_dt": "Last day the claim covers.",
        "clm_admsn_dt": "Day of admission.",
        "nch_bene_dschrg_dt": "Day of discharge; never before admission.",
        "clm_pmt_amt": "What Medicare paid, in US dollars.",
    },
    "outpatient_claims": {
        "clm_id": "Claim key.",
        "desynpuf_id": "The beneficiary the claim is for.",
        "clm_from_dt": "First day the claim covers; never after the last.",
        "clm_thru_dt": "Last day the claim covers.",
        "clm_pmt_amt": "What Medicare paid, in US dollars.",
    },
}
_MORTGAGES = {
    "applications": {
        "application_id":
            "Row key; the register carries none.",
        "lei":
            "The lender, by its legal entity identifier.",
        "action_taken":
            "What became of the application: 1 originated, 3 denied, "
            "4 withdrawn, and so on.",
        "loan_amount":
            "Amount applied for, in US dollars.",
        "property_value":
            "Value of the property, in US dollars.",
        "loan_to_value_ratio":
            "The loan over the property's value, in percent.",
        "income":
            "Applicant income, in thousands of US dollars.",
    },
}
_HOUSING = {
    "certificates": {
        "num_cas":
            "Certificate key.",
        "adre_a":
            described(
                "Street name of the dwelling, without the number.",
                route="llm",
                format="street name in Catalonia, in Catalan or Spanish: the "
                "kind of street, then its name",
                examples=["Carrer de les Oliveres", "Avinguda del Riu Sec"],
                locale="ca-ES"),
        "codi_postal":
            described("Postal code.", pattern="^[0-9]{5}$"),
        "poblacio":
            "Municipality.",
        "comarca":
            "County of the municipality.",
        "nom_provincia":
            "Province of the county.",
        "metres_cadastre":
            "Floor area, in square metres.",
        "any_construccio":
            "Year the building was built.",
        "qualificaci_de_consum_d":
            "Energy rating, A to G: the less energy the better the letter, on "
            "a scale that depends on the kind of building and its climate.",
        "energia_prim_ria_no_renovable":
            "Non-renewable primary energy use, in kWh per square metre a year.",
        "qualificacio_d_emissions":
            "Emissions rating, A to G, on the same kind of scale.",
        "emissions_de_co2":
            "CO2 emissions, in kg per square metre a year: for a dwelling, "
            "those of heating, cooling, hot water and lighting added up.",
        "data_entrada":
            "Day the certificate was registered.",
    },
}
_ACCIDENTS = {
    "accidents": {
        "num_expediente":
            "Accident key: the police file number.",
        "occurred_at":
            "When the accident happened.",
        "localizacion":
            described(
                "Where: a street and number, or the junction of two streets.",
                route="llm",
                format="a Madrid street with a number, or two streets joined "
                "by a slash; street kinds abbreviated (CALL., AVDA., PASEO.)",
                examples=[
                    "CALL. DE LOS ALMENDROS, 12",
                    "AVDA. DEL PARQUE / CALL. DEL MOLINO"
                ],
                locale="es-ES"),
        "distrito":
            "District of the city; decided by its code.",
        "tipo_accidente":
            "Kind of accident.",
        "estado_meteorologico":
            "Weather at the time.",
        "people_involved":
            "People recorded for the accident.",
    },
    "people": {
        "person_id": "Person key: the accident and a number within it.",
        "num_expediente": "The accident the person was involved in.",
        "person_no": "The person's number within the accident.",
        "tipo_vehiculo": "Vehicle the person was in or on.",
        "tipo_persona": "Driver, passenger or pedestrian.",
        "rango_edad": "Age band.",
        "sexo": "Sex.",
        "lesividad": "Injury and care received; empty when none.",
        "positiva_alcohol": "Whether an alcohol test was positive.",
        "positiva_droga": "Whether a drug test was positive.",
    },
}

DATASETS: dict[str, Dataset] = {
    "payments":
        Dataset(
            what="synthetic card payments: a card and its payments of "
            f"{PAYMENTS_YEAR}, the first {PAYMENTS_USERS} users",
            terms=Terms(
                "Apache-2.0", "https://github.com/IBM/TabFormer",
                "IBM TabFormer, synthetic credit card transactions "
                "(Padhi et al., 2021)."),
            primary_keys={
                "cards": "card_id",
                "transactions": "transaction_id"
            },
            foreign_keys=(ForeignKey("transactions", ("card_id",), "cards",
                                     ("card_id",)),),
            root="cards",
            rows=60,
            floor={
                "cards": 400,
                "transactions": 200_000
            },
            fetch=fetch_payments,
            descriptions=_PAYMENTS),
    "claims":
        Dataset(
            what="synthetic Medicare claims: a beneficiary and their "
            "inpatient and outpatient claims, 2008 to 2010",
            terms=Terms(
                "US federal public-use file, synthetic; no licence text "
                "published",
                "https://www.cms.gov/data-research/statistics-trends-and-"
                "reports/medicare-claims-synthetic-public-use-files",
                "Centers for Medicare & Medicaid Services, 2008-2010 Data "
                "Entrepreneurs' Synthetic Public Use File (DE-SynPUF), "
                "Sample 1."),
            primary_keys={
                "beneficiaries": "desynpuf_id",
                "inpatient_claims": "clm_id",
                "outpatient_claims": "clm_id"
            },
            foreign_keys=(ForeignKey("inpatient_claims", ("desynpuf_id",),
                                     "beneficiaries", ("desynpuf_id",)),
                          ForeignKey("outpatient_claims", ("desynpuf_id",),
                                     "beneficiaries", ("desynpuf_id",))),
            root="beneficiaries",
            rows=4_000,
            floor={
                "beneficiaries": 116_352,
                "inpatient_claims": 66_705,
                "outpatient_claims": 779_537
            },
            fetch=fetch_claims,
            descriptions=_CLAIMS),
    "mortgages":
        Dataset(
            what=f"US mortgage applications, {MORTGAGES_STATE} "
            f"{MORTGAGES_YEAR}: real applications, coarse demographics",
            terms=Terms(
                "US federal public data; no licence text published",
                "https://ffiec.cfpb.gov/data-browser/",
                "FFIEC, Home Mortgage Disclosure Act loan application "
                f"register, {MORTGAGES_YEAR}."),
            primary_keys={"applications": "application_id"},
            foreign_keys=(),
            root="applications",
            rows=24_000,
            floor={"applications": 50_000},
            fetch=fetch_mortgages,
            descriptions=_MORTGAGES),
    "housing_es":
        Dataset(
            what="energy certificates of dwellings in Catalonia, "
            f"{HOUSING_YEAR}: real building addresses",
            terms=Terms(
                "Llicència oberta d'ús d'informació - Catalunya",
                "https://web.gencat.cat/ca/generalitat/dades-indicadors/"
                "dades-obertes/llicencies",
                "Generalitat de Catalunya. Institut Català d'Energia "
                "(ICAEN). Certificats d'eficiència energètica d'edificis, "
                "as of the date in the manifest."),
            primary_keys={"certificates": "num_cas"},
            foreign_keys=(),
            root="certificates",
            rows=24_000,
            floor={"certificates": 100_000},
            fetch=fetch_housing,
            descriptions=_HOUSING),
    "accidents_es":
        Dataset(
            what="traffic accidents in the city of Madrid, "
            f"{ACCIDENTS_YEAR}: an accident and the people involved",
            terms=Terms(
                "CC BY 4.0",
                "https://creativecommons.org/licenses/by/4.0/legalcode.es",
                "Ayuntamiento de Madrid. Accidentes de tráfico de la Ciudad "
                "de Madrid (datos.madrid.es)."),
            primary_keys={
                "accidents": "num_expediente",
                "people": "person_id"
            },
            foreign_keys=(ForeignKey("people", ("num_expediente",), "accidents",
                                     ("num_expediente",)),),
            root="accidents",
            rows=10_000,
            floor={
                "accidents": 10_000,
                "people": 20_000
            },
            fetch=fetch_accidents,
            descriptions=_ACCIDENTS),
}


def source_dataset(name: str) -> str:
  """The emulator dataset `name` is seeded into."""
  return name


def landing_dataset(name: str) -> str:
  return f"{name}_synthetic"


def table_path(name: str, table: str, cache: Path = CACHE) -> Path:
  return cache / name / f"{table}.parquet"


def cached(name: str, cache: Path = CACHE) -> bool:
  """True when every table of `name` and its manifest are on disk."""
  folder = cache / name
  return (folder / MANIFEST).is_file() and all(
      table_path(name, table, cache).is_file()
      for table in DATASETS[name].primary_keys)


def problems(name: str, tables: Tables) -> list[str]:
  """What is wrong with `tables` as dataset `name`: a table that is
    missing or too short, a duplicate key, an orphan foreign key."""
  dataset = DATASETS[name]
  found = []
  for table, floor in dataset.floor.items():
    if table not in tables:
      found.append(f"{table}: missing")
    elif tables[table].num_rows < floor:
      found.append(f"{table}: {tables[table].num_rows:,} rows, fewer than "
                   f"the {floor:,} the source held when this was written")
  if found:
    return found
  return public_data.problems(tables, dataset.primary_keys,
                              dataset.foreign_keys)


def digest(table: pa.Table) -> str:
  """A fingerprint of a table's rows, in order."""
  sink = io.BytesIO()
  pq.write_table(table, sink, compression="none")
  return hashlib.sha256(sink.getvalue()).hexdigest()


def fetch(name: str,
          cache: Path = CACHE,
          opener: Opener = urlopen,
          refresh: bool = False) -> bool:
  """Download dataset `name` unless it is cached; True when it downloaded.

    Nothing is written unless every table came back whole: with its keys
    unique, its foreign keys resolved and at least its floor of rows."""
  if cached(name, cache) and not refresh:
    return False
  tables, urls = DATASETS[name].fetch(opener)
  found = problems(name, tables)
  if found:
    raise OpenDataError(f"{name}: " + "; ".join(found))
  folder = cache / name
  folder.mkdir(parents=True, exist_ok=True)
  for table, rows in tables.items():
    part = table_path(name, table, cache).with_suffix(".part")
    pq.write_table(rows, part)
    part.replace(table_path(name, table, cache))
  terms = DATASETS[name].terms
  record = {
      "dataset":
          name,
      "fetched_at":
          datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
      "urls":
          urls,
      "licence":
          terms.licence,
      "attribution":
          terms.attribution,
      "tables": {
          table: {
              "rows": rows.num_rows,
              "columns": rows.column_names,
              "sha256": digest(rows)
          } for table, rows in tables.items()
      },
  }
  (folder / MANIFEST).write_text(json.dumps(record, indent=1), "utf-8")
  return True


def read(name: str, cache: Path = CACHE) -> Tables:
  """The cached tables of `name`, whole."""
  if not cached(name, cache):
    shown = public_data._shown(cache / name)  # pylint: disable=protected-access  # one way to show a path
    raise FileNotFoundError(
        f"no copy of {name} in {shown}: run "
        f"`uv run python scripts/local/open_data.py fetch {name}`")
  return {
      table: pq.read_table(table_path(name, table, cache))
      for table in DATASETS[name].primary_keys
  }


def manifest(name: str, cache: Path = CACHE) -> dict[str, Any]:
  loaded: dict[str, Any] = json.loads(
      (cache / name / MANIFEST).read_text("utf-8"))
  return loaded


def subset(name: str, tables: Tables, rows: int | None = None) -> Tables:
  """`rows` rows of the root table of `name`, evenly across its keys, and
    every row of the other tables that hangs from them. `None` takes the
    dataset's own default, 0 every row."""
  dataset = DATASETS[name]
  wanted = dataset.rows if rows is None else rows
  return public_data.subset_under(
      tables,
      wanted or None,
      root=dataset.root,
      primary_keys=dataset.primary_keys,
      foreign_keys=dataset.foreign_keys)


def schema(name: str, table: str, rows: pa.Table) -> list[dict[str, str]]:
  """The LANDING schema of one table: its columns, described."""
  return public_data.bigquery_schema(rows,
                                     DATASETS[name].descriptions.get(table, {}))


def constrained(name: str) -> dict[str, dict[str, dict[str, Any]]]:
  """table -> column -> the constraint its description carries."""
  found: dict[str, dict[str, dict[str, Any]]] = {}
  for table, columns in DATASETS[name].descriptions.items():
    for column, text in columns.items():
      start = text.find("{")
      if start >= 0:
        found.setdefault(table, {})[column] = json.loads(text[start:])[MARKER]
  return found


def listing() -> str:
  """Every dataset: what it is, its tables, its terms, whether it is here."""
  lines = []
  for name, dataset in DATASETS.items():
    here = "cached" if cached(name) else "not fetched"
    lines.append(f"{name} ({here}): {dataset.what}")
    lines.append("  tables: " + ", ".join(dataset.primary_keys))
    lines.append(f"  terms: {dataset.terms.licence} ({dataset.terms.url})")
    lines.append(f"  attribution: {dataset.terms.attribution}")
  return "\n".join(lines)


def summary(name: str, tables: Tables) -> str:
  width = max(len(table) for table in tables)
  return "\n".join(f"{name}.{table:<{width}}  {rows.num_rows:>9,} rows  "
                   f"{rows.num_columns:>3} columns"
                   for table, rows in tables.items())


def _names(value: str) -> list[str]:
  if value == "all":
    return list(DATASETS)
  if value not in DATASETS:
    known = ", ".join(DATASETS)
    raise SystemExit(f"unknown dataset {value!r}: one of {known}, or all")
  return [value]


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("list", help="every dataset, its terms, whether cached")
  fetching = commands.add_parser("fetch", help="download a dataset, once")
  fetching.add_argument("name", help="a dataset, or all")
  fetching.add_argument(
      "--refresh",
      action="store_true",
      help="download again and replace the cached copy")
  checking = commands.add_parser(
      "check", help="row counts, keys and foreign keys of what is cached")
  checking.add_argument("name", nargs="?", default="all")
  args = parser.parse_args(sys.argv[1:] if argv is None else argv)
  if args.command == "list":
    print(listing())
    return 0
  status = 0
  for name in _names(args.name):
    if args.command == "fetch":
      done = fetch(name, refresh=args.refresh)
      print(f"{name}: " + ("downloaded" if done else "already cached"))
    if not cached(name):
      print(f"{name}: not fetched")
      continue
    tables = read(name)
    print(summary(name, tables))
    found = problems(name, tables)
    for problem in found:
      print(f"  PROBLEM {problem}")
    status = status or int(bool(found))
  return status


if __name__ == "__main__":
  sys.exit(main())
