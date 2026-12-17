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
"""`b5_nemo_safe_synthesizer` — a base model fine-tuned on the table with
NVIDIA NeMo Safe Synthesizer writes the rows (ADR 0054).

Importing this package registers the engine. It imports no torch and no
NeMo: the fit runs in its own environment (`packages/sdfb-nemo`), and this
package plans it (`plan_fit`), writes its input (`frame`) and reads what it
left (`artifact`, `parse`).

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""

from sdfb_core.engines import register_engine
from sdfb_core.engines.b5_nemo_safe_synthesizer.artifact import (
    BASE_FAMILIES,
    MANIFEST_NAME,
    AdapterManifest,
    FitPlan,
    FitReport,
    FitSpec,
    adapter_name_of,
    base_family,
    failed_manifest,
    log_fit_cut,
    plan_fit,
    store_path_of,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.engine import (
    ENGINE_NAME,
    GUIDE_SERVER_CONFIG,
    GUIDE_SERVER_FLAG,
    RECORD_GUIDE_SCHEMA,
    AdapterUnavailableError,
    B5NemoSafeSynthesizerEngine,
)
from sdfb_core.engines.b5_nemo_safe_synthesizer.frame import (
    ModelColumn,
    encode_row,
    encode_rows,
)

register_engine(ENGINE_NAME, B5NemoSafeSynthesizerEngine)

__all__ = [
    "BASE_FAMILIES",
    "ENGINE_NAME",
    "GUIDE_SERVER_CONFIG",
    "GUIDE_SERVER_FLAG",
    "MANIFEST_NAME",
    "RECORD_GUIDE_SCHEMA",
    "AdapterManifest",
    "AdapterUnavailableError",
    "B5NemoSafeSynthesizerEngine",
    "FitPlan",
    "FitReport",
    "FitSpec",
    "ModelColumn",
    "adapter_name_of",
    "base_family",
    "encode_row",
    "encode_rows",
    "failed_manifest",
    "log_fit_cut",
    "plan_fit",
    "store_path_of",
]
