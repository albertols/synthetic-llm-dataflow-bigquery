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
"""A landing table that received no row holds no row (ADR 0039).

`WriteToBigQuery` replaces a table's rows through its load job
(`WRITE_TRUNCATE`), and a table that is sent no row gets no load job. What
an earlier launch left there stayed, and read as this launch's: an
evaluation scored two tables that had landed nothing on the two and three
million rows of another launch (2026-12-16). This step empties such a
table, so a landing table always holds the rows of the launch that last
wrote it, or none.

Design: docs/DESIGN.md §4 Relational generation
(ADR 0039).
"""

# The BigQuery client is imported where it is used: a worker that never
# empties a table never loads it.
# pylint: disable=import-outside-toplevel

from __future__ import annotations

import logging
from typing import Any

import apache_beam as beam
from sdfb_core.observability import log_milestone

# How much of a refusal's own text the milestone keeps.
_ERROR_MAX = 300


class TruncateEmptyLandingDoFn(beam.DoFn):
  """Empties ``table`` when its element, the rows the table was sent, is 0.

    Wired only for a launch whose landing write replaces the table. A table
    that does not exist, or holds nothing, is left alone: nothing in it is
    stale and no statement is issued. `TRUNCATE TABLE` keeps the table's
    schema, description and labels. It is a statement and not a load, so
    an account that may load a table is not thereby allowed to truncate
    it (`roles/bigquery.dataEditor` on the landing dataset is). A refusal
    is said at ERROR with BigQuery's own words and never raised: the
    table's `validation_runs` row and its gate are worth more than this
    step.
    """

  def __init__(self, table: str):
    super().__init__()
    self._table = table.replace(":", ".")
    self._client: Any = None

  def setup(self):
    from google.cloud import bigquery

    self._client = bigquery.Client()

  # pylint: disable-next=arguments-renamed  # Beam passes the element positionally
  def process(self, landed: int):
    if int(landed) > 0:
      return
    from google.api_core import exceptions

    try:
      held = self._client.get_table(self._table).num_rows
    except exceptions.NotFound:
      return
    if held == 0:
      return
    try:
      self._client.query(f"TRUNCATE TABLE `{self._table}`").result()
    except Exception as error:  # pylint: disable=broad-exception-caught
      log_milestone(
          "landing_truncate_failed",
          level=logging.ERROR,
          table=self._table,
          rows=held if held is not None else "",
          error=f"{type(error).__name__}: {error}"[:_ERROR_MAX],
          note="this launch landed no row in the table and could not empty "
          "it: the rows it holds are an earlier launch's. Empty it by hand, "
          "or give the worker's service account what the error names "
          "(roles/bigquery.dataEditor on the landing dataset allows the "
          "statement)",
      )
      return
    log_milestone(
        "landing_truncated",
        level=logging.WARNING,
        table=self._table,
        rows=held if held is not None else "",
        note="this launch landed no row in the table, so the load that "
        "replaces its rows never ran; the rows of an earlier launch were "
        "removed",
    )
    yield self._table


__all__ = ["TruncateEmptyLandingDoFn"]
