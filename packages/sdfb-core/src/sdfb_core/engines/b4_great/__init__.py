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
"""B.4 engine: a fine-tuned language model writes whole rows (ADR 0053).

Importing this package registers ``B4GreatEngine`` under the name
``"b4_great"``. It imports neither ``torch`` nor ``transformers``: the
engine loads them in ``setup()``, from the `embedding` extra.

Offered on the local loop only (`scripts/local/run_local.py`,
`scripts/local/loop.py`): the Composer DAG and the Flex template do not
accept the name.

Design: docs/DESIGN.md §2 Engines
(ADR 0053).
"""

from __future__ import annotations

from sdfb_core.engines import register_engine
from sdfb_core.engines.b4_great.engine import B4GreatEngine

register_engine("b4_great", B4GreatEngine)

__all__ = ["B4GreatEngine"]
