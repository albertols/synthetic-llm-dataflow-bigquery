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
"""What ties the columns of one row together (ADR 0048).

An engine that draws each column from its own marginal reproduces every
column and no row: two instants that are ordered in the source land in
either order, a total stops being the sum of its parts. This package holds
the two mechanisms that restore the row, both fitted once on the reference
sample and both independent of how a column's own values are drawn:

  coupling    a Gaussian copula over one latent per column: the marginals
              stay the engine's, the uniforms that feed them are drawn
              together (`coupling.fit`, `Coupling.uniforms`)
  relations   rules a row obeys exactly: a column computed from others
              instead of drawn (`relations`), and how a drawn batch is made
              to obey them (`derive`)

and the order a column with none is cut in, so that a latent can carry what
it moves with (`scaling.nominal_order`).

Engine-agnostic and Beam-free: NumPy only, no engine import. An engine
supplies each column's normal scores on the reference rows and maps the
uniforms it gets back through its own inverse CDFs.

Design: docs/DESIGN.md §5 Fidelity
(ADR 0048).
"""

from sdfb_core.engines.joint.coupling import (
    Coupling,
    correlation,
    fit,
    rank_scores,
    state_scores,
)
from sdfb_core.engines.joint.scaling import nominal_order

__all__ = [
    "Coupling", "correlation", "fit", "nominal_order", "rank_scores",
    "state_scores"
]
