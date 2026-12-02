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
"""CLI entrypoints for sdfb-beam.

`run_pipeline.py` is what a Flex Template launch runs on Dataflow: the
image's `FLEX_TEMPLATE_PYTHON_PY_FILE`, `docker/flex_entry.py`, calls its
`main` with the launch's arguments. The same script also runs under
DirectRunner with `--client_type=fake`, and on the Apple Silicon local stack
with `--client_type=vllm_local` (`scripts/local/run_local.py`, ADR 0047).

Design: docs/DESIGN.md §3 Serving
(ADR 0047).
"""
