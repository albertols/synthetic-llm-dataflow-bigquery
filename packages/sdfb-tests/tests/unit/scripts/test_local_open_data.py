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
"""The open datasets of the local loop (`scripts/local/open_data.py`).

No network and no real row: every reader is fed rows invented for this file,
in the layout its source publishes. What is pinned:

  - each reader's typing: codes stay text, amounts are decimals, dates are
    dates, what the source writes for "not reported" is missing
  - the keys a source does not carry are derived the same way every time
  - a fetch writes nothing unless every table came back whole
  - a seeded subset is closed under the dataset's foreign keys
  - every local relationship model declares only keys the registry verifies

Design: docs/DESIGN.md §1 Architecture (ADR 0047).
"""

# Test module: white-box access is intentional. The invented sources below
# are CSV rows in each publisher's layout, one row a line whatever its width.
# pylint: disable=protected-access,redefined-outer-name,line-too-long

from __future__ import annotations

import datetime
import gzip
import importlib
import io
import json
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest
from sdfb_core.contracts.relationships import parse_relationship_model

_REPO = Path(__file__).resolve().parents[5]
_LOCAL = _REPO / "scripts" / "local"


def _load(name: str):
  if str(_LOCAL) not in sys.path:
    sys.path.insert(0, str(_LOCAL))
  return importlib.import_module(name)


@pytest.fixture
def od():
  return _load("open_data")


# -- invented sources, in each publisher's layout ---------------------------
_PAYMENTS = """User,Card,Year,Month,Day,Time,Amount,Use Chip,Merchant Name,Merchant City,Merchant State,Zip,MCC,Errors?,Is Fraud?
0,0,2018,12,31,23:59,$1.00,Swipe Transaction,11,Springfield,OR,97477.0,5411,,No
0,0,2019,1,2,06:21,$134.09,Chip Transaction,-22,Springfield,OR,97477.0,5300,,No
0,1,2019,3,4,18:05,$-20.00,Online Transaction,33,ONLINE,,,4784,"Bad PIN,",No
1,0,2019,7,9,09:30,$7.50,Chip Transaction,44,Lisbon,Portugal,,5812,"Bad PIN,Insufficient Balance,",Yes
2,0,2019,1,1,00:00,$9.99,Chip Transaction,55,Eugene,OR,97401.0,5411,,No
"""

_BENEFICIARIES = '''"DESYNPUF_ID","BENE_BIRTH_DT","BENE_DEATH_DT","SP_STATE_CODE","BENE_HI_CVRAGE_TOT_MONS","MEDREIMB_IP"
00000000000000AA,19400131,,01,12,1200.50
00000000000000BB,19351207,20090315,26,3,0.00
'''
_INPATIENT = '''"DESYNPUF_ID","CLM_ID","SEGMENT","CLM_FROM_DT","CLM_THRU_DT","CLM_PMT_AMT","CLM_UTLZTN_DAY_CNT","ICD9_DGNS_CD_1","HCPCS_CD_1"
00000000000000AA,100,1,20090110,20090114,4000.00,4,V5841,
00000000000000AA,100,2,,,0.00,,,
00000000000000BB,200,1,20080201,20080201,-50.00,0,4580,
'''

_MORTGAGES = """activity_year,lei,derived_msa-md,action_taken,loan_amount,loan_to_value_ratio,interest_rate,loan_term,income,applicant_age,co-applicant_age
2023,LEI0000000000000001,38900,1,255000.0,80.0,6.625,360,120,35-44,9999
2023,LEI0000000000000002,99999,3,105000.0,NA,Exempt,NA,NA,45-54,8888
"""

_HOUSING_PAGE = """"num_cas","adre_a","numero","codi_postal","metres_cadastre","any_construccio","qualificaci_de_consum_d","energia_prim_ria_no_renovable","solar_termica","vehicle_electric","georeferencia","data_entrada"
"C2","Carrer de la Prova","12","08001","80.5","1975","E","210.4","SI","NO","POINT (2.1 41.4)","2024-03-05T00:00:00.000"
"C1","Avinguda Inventada","S/N","17001","","","G","402.75","","NO","","2024-01-10T00:00:00.000"
"""
_HOUSING_NEXT = """"num_cas","adre_a","numero","codi_postal","metres_cadastre","any_construccio","qualificaci_de_consum_d","energia_prim_ria_no_renovable","solar_termica","vehicle_electric","georeferencia","data_entrada"
"C2","Carrer de la Prova","12","08001","80.5","1975","E","210.4","SI","NO","POINT (2.1 41.4)","2024-03-05T00:00:00.000"
"C3","Passeig Fictici","3","25001","61","2001","B","44","NO","SI","","2024-12-30T00:00:00.000"
"""

_ACCIDENTS = ("﻿num_expediente;fecha;hora;localizacion;numero;cod_distrito;"
              "distrito;tipo_accidente;estado_meteorológico;tipo_vehiculo;"
              "tipo_persona;rango_edad;sexo;cod_lesividad;lesividad;"
              "coordenada_x_utm;coordenada_y_utm;positiva_alcohol;"
              "positiva_droga\n"
              "2025S000001;17/01/2025;14:30:00;CALL. INVENTADA, 1;1;11;"
              "CARABANCHEL;Alcance;Despejado;Turismo;Conductor;"
              "De 30 a 34 años;Hombre;14;Sin asistencia sanitaria;"
              "439059;4475310;N;\n"
              "2025S000001;17/01/2025;14:30:00;CALL. INVENTADA, 1;1;11;"
              "CARABANCHEL;Alcance;Despejado;Turismo;Pasajero;"
              "De 25 a 29 años;Mujer;;;439059;4475310;S;1\n"
              "2025S000002;06/02/2025;8:05:00;AVDA. FICTICIA / CALL. FALSA;0;"
              "13;PUENTE DE VALLECAS;Atropello a persona;;Furgoneta;Peatón;"
              "Desconocido;Desconocido;;;443148;4471444;;\n")


def _tgz(text: str, cut: int | None = None) -> io.BytesIO:
  """`text` as the one member of a gzipped tar, optionally cut short."""
  body = text.encode("utf-8")
  header = b"card_transaction.v1.csv".ljust(
      124, b"\0") + (f"{len(body):011o}".encode() + b"\0").ljust(388, b"\0")
  assert len(header) == 512
  packed = gzip.compress(header + body)
  return io.BytesIO(packed if cut is None else packed[:cut])


def _zip(text: str) -> bytes:
  sink = io.BytesIO()
  with zipfile.ZipFile(sink, "w") as archive:
    archive.writestr("file.csv", text)
  return sink.getvalue()


# -- payments ---------------------------------------------------------------
def test_payments_are_one_year_of_the_first_users(od):
  tables = od.parse_payments(
      od.payment_lines(_tgz(_PAYMENTS)), users=2, year=2019)
  payments = tables["transactions"].to_pylist()
  # 2018 is another year and user 2 is past the slice.
  assert [row["card_id"] for row in payments
         ] == ["U0000-C0", "U0000-C1", "U0001-C0"]
  assert [row["transaction_id"] for row in payments] == [1, 2, 3]
  assert payments[0]["amount"] == Decimal("134.09")
  assert payments[1]["amount"] == Decimal("-20.00")  # a refund
  assert payments[0]["occurred_at"] == datetime.datetime(2019, 1, 2, 6, 21)
  assert payments[0]["zip"] == "97477" and payments[1]["zip"] is None
  assert payments[1]["merchant_state"] is None
  assert [row["errors"] for row in payments
         ] == [None, "Bad PIN", "Bad PIN,Insufficient Balance"]
  assert [row["is_fraud"] for row in payments] == [False, False, True]
  assert payments[0]["merchant_id"] == "-22"  # an opaque number stays text
  cards = tables["cards"].to_pylist()
  assert [(c["card_id"], c["user_id"], c["payments"]) for c in cards
         ] == [("U0000-C0", 0, 1), ("U0000-C1", 0, 1), ("U0001-C0", 1, 1)]
  assert not od.public_data.problems(tables,
                                     od.DATASETS["payments"].primary_keys,
                                     od.DATASETS["payments"].foreign_keys)


def test_a_download_cut_short_ends_the_rows(od):
  whole = list(od.payment_lines(_tgz(_PAYMENTS)))
  packed = _tgz(_PAYMENTS).getvalue()
  short = list(od.payment_lines(_tgz(_PAYMENTS, cut=len(packed) - 12)))
  assert short and len(short) <= len(whole)
  assert short == whole[:len(short)] or short[:-1] == whole[:len(short) - 1]


# -- claims -----------------------------------------------------------------
def test_claims_keep_codes_as_text_and_one_row_a_claim(od):
  tables = od.parse_claims({
      "beneficiaries": _BENEFICIARIES.encode(),
      "inpatient_claims": _INPATIENT.encode()
  })
  people = tables["beneficiaries"].to_pylist()
  assert people[0]["sp_state_code"] == "01"  # a code, not the number 1
  assert people[0]["bene_birth_dt"] == datetime.date(1940, 1, 31)
  assert people[0]["bene_death_dt"] is None
  assert people[1]["bene_death_dt"] == datetime.date(2009, 3, 15)
  assert people[0]["medreimb_ip"] == Decimal("1200.50")
  assert people[1]["bene_hi_cvrage_tot_mons"] == 3
  claims = tables["inpatient_claims"]
  # The continuation row of claim 100 is gone, and with it the column.
  assert claims.column("clm_id").to_pylist() == ["100", "200"]
  assert "segment" not in claims.column_names
  # No row fills it.
  assert "hcpcs_cd_1" not in claims.column_names
  first, second = claims.to_pylist()
  assert first["clm_from_dt"] <= first["clm_thru_dt"]
  assert first["icd9_dgns_cd_1"] == "V5841" and first["clm_utlztn_day_cnt"] == 4
  assert second["clm_pmt_amt"] == Decimal("-50.00")


# -- mortgages --------------------------------------------------------------
def test_mortgages_read_not_reported_as_missing(od):
  table = od.parse_mortgages(_MORTGAGES.encode())["applications"]
  assert table.column_names[:2] == ["application_id", "activity_year"]
  # A dash is not a column name BigQuery takes.
  assert "derived_msa_md" in table.column_names
  assert "co_applicant_age" in table.column_names
  first, second = table.to_pylist()
  assert (first["application_id"], second["application_id"]) == (1, 2)
  assert first["loan_amount"] == Decimal("255000.00")
  assert first["interest_rate"] == 6.625 and first["loan_term"] == 360
  assert first["action_taken"] == "1"  # a code stays text
  assert second["loan_to_value_ratio"] is None  # NA
  assert second["interest_rate"] is None  # Exempt
  assert second["loan_term"] is None and second["income"] is None
  # A sentinel among the bands stays what the register wrote.
  assert first["co_applicant_age"] == "9999"


# -- housing_es -------------------------------------------------------------
def test_certificates_come_once_each_in_key_order(od):
  table = od.parse_housing([_HOUSING_PAGE.encode(),
                            _HOUSING_NEXT.encode()])["certificates"]
  rows = table.to_pylist()
  assert [row["num_cas"] for row in rows] == ["C1", "C2", "C3"]
  assert "georeferencia" not in table.column_names
  first, second, third = rows
  assert first["metres_cadastre"] is None and first["any_construccio"] is None
  assert second["metres_cadastre"] == 80.5 and second["any_construccio"] == 1975
  assert second["codi_postal"] == "08001"  # the leading zero is kept
  assert (first["solar_termica"], second["solar_termica"],
          third["solar_termica"]) == (None, True, False)
  assert third["vehicle_electric"] is True
  assert third["data_entrada"] == datetime.date(2024, 12, 30)
  assert first["numero"] == "S/N"


def test_a_page_is_one_year_in_a_fixed_order(od):
  url = od.housing_url(50_000, year=2024)
  assert url.startswith(od.HOUSING_URL + "?")
  assert "%24order=num_cas" in url and "%24offset=50000" in url
  assert "2024-01-01T00%3A00%3A00" in url and "2024-12-31T23%3A59%3A59" in url


# -- accidents_es -----------------------------------------------------------
def test_accidents_split_into_the_accident_and_its_people(od):
  tables = od.parse_accidents(_ACCIDENTS.encode("utf-8"))
  accidents = tables["accidents"].to_pylist()
  assert [a["num_expediente"] for a in accidents
         ] == ["2025S000001", "2025S000002"]
  assert accidents[0]["occurred_at"] == datetime.datetime(2025, 1, 17, 14, 30)
  assert accidents[1]["occurred_at"] == datetime.datetime(2025, 2, 6, 8, 5)
  assert accidents[0]["people_involved"] == 2
  assert accidents[1]["estado_meteorologico"] is None  # the accent is gone
  assert accidents[0]["coordenada_x_utm"] == 439059.0
  people = tables["people"].to_pylist()
  assert [p["person_id"] for p in people
         ] == ["2025S000001-1", "2025S000001-2", "2025S000002-1"]
  assert [p["person_no"] for p in people] == [1, 2, 1]
  assert [p["positiva_alcohol"] for p in people] == [False, True, None]
  assert [p["positiva_droga"] for p in people] == [None, True, None]
  assert people[1]["lesividad"] is None
  assert "localizacion" not in tables["people"].column_names
  assert not od.public_data.problems(tables,
                                     od.DATASETS["accidents_es"].primary_keys,
                                     od.DATASETS["accidents_es"].foreign_keys)


def test_the_years_file_is_found_in_the_catalogue_entry(od):
  package = json.dumps({
      "result": {
          "resources": [{
              "name": "Accidentes 2024",
              "url": "https://example.invalid/a_2024.csv"
          }, {
              "name": "Accidentes 2025. xlsx",
              "url": "https://example.invalid/a_2025.xlsx"
          }, {
              "name": "Accidentes 2025",
              "url": "https://example.invalid/a_2025.csv"
          }]
      }
  }).encode()
  assert od.accidents_file(
      package, year=2025) == "https://example.invalid/a_2025.csv"
  with pytest.raises(od.OpenDataError, match="no CSV for 2031"):
    od.accidents_file(package, year=2031)


# -- fetch, cache, subset ----------------------------------------------------
class _Response(io.BytesIO):

  def __enter__(self):
    return self

  def __exit__(self, *_exc):
    self.close()


def _opener(answers: dict[str, bytes]):
  asked = []

  def opener(request, timeout=0):
    del timeout
    url = request.full_url
    asked.append(url)
    for part, data in answers.items():
      if part in url:
        return _Response(data)
    raise AssertionError(f"unexpected request: {url}")

  return opener, asked


def _accidents_opener():
  year = _load("open_data").ACCIDENTS_YEAR
  package = json.dumps({
      "result": {
          "resources": [{
              "name": f"Accidentes {year}",
              "url": "https://example.invalid/accidentes.csv"
          }]
      }
  }).encode()
  return _opener({
      "package_show": package,
      "accidentes.csv": _ACCIDENTS.encode("utf-8")
  })


def test_a_fetch_writes_the_tables_and_says_where_they_came_from(
    od, tmp_path, monkeypatch):
  monkeypatch.setitem(
      od.DATASETS, "accidents_es", od.DATASETS["accidents_es"]._replace(floor={
          "accidents": 2,
          "people": 3
      }))
  opener, asked = _accidents_opener()
  assert not od.cached("accidents_es", tmp_path)
  assert od.fetch("accidents_es", tmp_path, opener) is True
  assert od.cached("accidents_es", tmp_path)
  assert len(asked) == 2  # the catalogue entry, then the file
  # Cached: nothing is asked again.
  assert od.fetch("accidents_es", tmp_path, opener) is False
  assert len(asked) == 2
  tables = od.read("accidents_es", tmp_path)
  assert {
      name: table.num_rows for name, table in tables.items()
  } == {
      "accidents": 2,
      "people": 3
  }
  record = od.manifest("accidents_es", tmp_path)
  assert record["urls"] == asked
  assert record["licence"] == "CC BY 4.0"
  assert "Ayuntamiento de Madrid" in record["attribution"]
  assert record["tables"]["people"]["rows"] == 3
  assert record["tables"]["people"]["sha256"] == od.digest(tables["people"])
  assert datetime.datetime.fromisoformat(record["fetched_at"]).tzinfo


def test_a_short_answer_is_refused_and_nothing_is_written(od, tmp_path):
  """A portal that answers with a page of an error, or half a file, must
    not become the cached copy: the registry knows how many rows the source
    held when it was written."""
  opener, _ = _accidents_opener()
  with pytest.raises(od.OpenDataError, match="fewer than"):
    od.fetch("accidents_es", tmp_path, opener)
  assert not od.cached("accidents_es", tmp_path)
  assert not list(tmp_path.rglob("*.parquet"))
  with pytest.raises(FileNotFoundError, match=r"open_data\.py fetch accidents"):
    od.read("accidents_es", tmp_path)


def test_a_pinned_file_that_changed_is_refused(od):
  opener, _ = _opener({"beneficiary": _zip(_BENEFICIARIES)})
  with pytest.raises(od.OpenDataError, match="pinned file"):
    od.fetch_claims(opener)


def test_a_subset_is_cut_from_the_root_and_closed_under_the_keys(od):
  accidents = pa.table({
      "num_expediente": [f"A{i:03d}" for i in range(40)],
      "distrito": ["CENTRO"] * 40
  })
  people = pa.table({
      "person_id": [f"A{i:03d}-{n}" for i in range(40) for n in (1, 2)],
      "num_expediente": [f"A{i:03d}" for i in range(40) for _ in (1, 2)]
  })
  tables = {"accidents": accidents, "people": people}
  small = od.subset("accidents_es", tables, rows=10)
  assert small["accidents"].num_rows == 10 and small["people"].num_rows == 20
  kept = set(small["accidents"].column("num_expediente").to_pylist())
  assert set(small["people"].column("num_expediente").to_pylist()) == kept
  # Evenly across the keys, the same rows every time.
  assert sorted(kept)[:3] == ["A000", "A004", "A008"]
  assert od.subset(
      "accidents_es", tables, rows=10)["people"].equals(small["people"])
  # 0 is every row; so is a count the table does not exceed.
  assert od.subset("accidents_es", tables, rows=0)["people"].num_rows == 80
  assert od.subset("accidents_es", tables)["accidents"].num_rows == 40


# -- the registry ------------------------------------------------------------
def test_every_dataset_names_its_terms_and_describes_its_keys(od):
  assert set(od.DATASETS) == {
      "payments", "claims", "mortgages", "housing_es", "accidents_es"
  }
  for name, dataset in od.DATASETS.items():
    assert dataset.terms.licence and dataset.terms.attribution, name
    assert dataset.terms.url.startswith("https://"), name
    assert "@" not in dataset.terms.attribution, name  # no address in a credit
    assert dataset.root in dataset.primary_keys, name
    assert set(dataset.floor) == set(dataset.primary_keys), name
    assert set(dataset.descriptions) == set(dataset.primary_keys), name
    for table, key in dataset.primary_keys.items():
      assert key in dataset.descriptions[table], (name, table)
    for edge in dataset.foreign_keys:
      assert {edge.child, edge.parent} <= set(dataset.primary_keys), name
  text = od.listing()
  assert "Apache-2.0" in text and "CC BY 4.0" in text
  assert "Institut Català d'Energia" in text


def test_a_landing_schema_carries_the_descriptions_a_launch_reads(od):
  table = od.parse_housing([_HOUSING_PAGE.encode()])["certificates"]
  fields = {
      field["name"]: field
      for field in od.schema("housing_es", "certificates", table)
  }
  assert fields["num_cas"]["description"] == "Certificate key."
  assert fields["metres_cadastre"]["type"] == "FLOAT64"
  assert fields["solar_termica"]["type"] == "BOOL"
  assert fields["data_entrada"]["type"] == "DATE"
  assert "description" not in fields["numero"]
  found = od.constrained("housing_es")["certificates"]
  assert found["adre_a"]["route"] == "llm"
  assert found["codi_postal"] == {"pattern": "^[0-9]{5}$"}
  # An example shown to the model is rejected if it comes back: it is
  # invented here, never a street of the register.
  assert "Carrer de les Oliveres" in found["adre_a"]["examples"]


def test_every_dataset_lands_in_a_dataset_of_its_own(od):
  seed = _load("seed_emulators")
  for name in od.DATASETS:
    assert seed.LANDING_FOR[od.source_dataset(name)] == f"{name}_synthetic"
  assert len(set(seed.LANDING_FOR.values())) == len(seed.LANDING_FOR)


@pytest.mark.parametrize("model,dataset",
                         [("open_payments", "payments"),
                          ("open_claims", "claims"),
                          ("open_accidents_es", "accidents_es")])
def test_a_local_model_declares_only_keys_the_registry_verifies(
    od, model, dataset):
  """A fetch refuses a duplicate key and an orphan foreign key of the
    registry's keys. A model that declared another would promise a launch
    something nothing checked."""
  path = _LOCAL / "relationships" / f"{model}.yaml"
  parsed = parse_relationship_model(path.read_text(), source=str(path))
  registry = od.DATASETS[dataset]
  assert set(parsed.tables) == set(registry.primary_keys)
  edges = {(edge.child, edge.parent, edge.cols[0], edge.ref_cols[0])
           for edge in registry.foreign_keys}
  for name, table in parsed.tables.items():
    assert list(table.pk) == [registry.primary_keys[name]]
    for fk in table.fk:
      assert (name, fk.ref, fk.cols[0], fk.ref_cols[0]) in edges
