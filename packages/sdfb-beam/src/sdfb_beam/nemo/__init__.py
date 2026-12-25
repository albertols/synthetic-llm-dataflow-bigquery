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
"""The fit stage of `b5_nemo_safe_synthesizer` on the Beam side (ADR 0054):
where adapters are kept (`store`) and what trains them (`trainer`, a
subprocess into the NeMo Safe Synthesizer environment; `fake_trainer` when
the launch has no model).

Design: docs/DESIGN.md §2 Engines
(ADR 0054).
"""
