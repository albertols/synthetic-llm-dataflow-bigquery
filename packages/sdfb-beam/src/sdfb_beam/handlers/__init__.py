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
"""`ModelClient` implementations.

Production (Linux + L4 + CUDA):
  - `vllm_client.py` — vLLM-backed; owns the vLLM server on the worker.

Local stack (Apple Silicon development):
  - `vllm_local_client.py` — the production client over a local vllm-metal
    server (gated by the `[local]` extra).

Test / development:
  - `fake_client.py` — deterministic `ModelClient` for CI and DirectRunner.

All three satisfy the `ModelClient` Protocol; engines never know which one
is in use. See ADR 0006, ADR 0014 and ADR 0047.

Design: docs/DESIGN.md §2 Engines; §3 Serving
(ADR 0006, 0014, 0047).
"""

from sdfb_beam.handlers.fake_client import FakeModelClient

# vllm_client and vllm_local_client are intentionally NOT imported at package
# level — they have heavy / platform-specific runtime deps. Import them only
# at the call site (or via the factory in `sdfb_beam.cli.run_pipeline`).

__all__ = ["FakeModelClient"]
