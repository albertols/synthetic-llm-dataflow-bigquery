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

# synthetic-dataflow-bigquery — the worker image of `b5_nemo_safe_synthesizer`
# (ADR 0054): the project's image, plus the environment NVIDIA NeMo Safe
# Synthesizer fine-tunes in.
#
# Why a second image and not a layer of the first:
#   NeMo Safe Synthesizer pins a training stack the generator's environment
#   cannot hold (its own torch, transformers and pandas), so it gets a virtual
#   environment of its own, which adds several GB. Only a b5 launch needs it,
#   and the Flex Template launcher pulls the FIRST image under a time limit:
#   the launcher stays on docker/Dockerfile's image and the b5 workers pull
#   this one (the launcher reads its coordinate from
#   SDFB_NEMO_SDK_CONTAINER_IMAGE, which docker/Dockerfile bakes).
#
# What it adds, and nothing else:
#   /opt/sdfb-nemo           packages/sdfb-nemo: its sources and its own .venv,
#                            installed from ITS lock (`uv sync --frozen`)
#   SDFB_NEMO_PYTHON         that environment's interpreter: the fit stage runs
#                            `python -m sdfb_nemo.train` with it, as a process
#                            of its own (sdfb_beam.nemo.trainer)
#
# The generator's environment, PYTHONPATH, entrypoint and Flex contract are the
# base image's, untouched: this image runs every engine the base image runs.
#
# Build (after the base image is pushed; any builder, no BuildKit needed):
#   docker build -f docker/nemo/Dockerfile \
#     --build-arg BASE_IMAGE=<registry>/sdfb-python:<tag> \
#     -t <registry>/sdfb-python-nemo:<tag> .
#
# The image NAME carries the suffix, not the tag: registry cleanup policies
# keep versions per image name, and a `-nemo` tag would be the next version of
# the base image to them.
#
# No system CUDA install, as in the base image: torch's wheels bring their
# CUDA runtime, the NVIDIA driver is the worker's (`install-nvidia-driver`).
# NeMo's torch is built for CUDA 13.0, as the base image's own torch is (both
# locks hold cuda-toolkit 13.0): the worker's driver needs nothing new.

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# The lock decides everything: no resolution, no Python download, no cache
# left in a layer.
ENV UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

WORKDIR /opt/sdfb-nemo

# Dependency layer first: it changes with the lock only.
COPY packages/sdfb-nemo/pyproject.toml packages/sdfb-nemo/uv.lock \
     packages/sdfb-nemo/README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY packages/sdfb-nemo/src src
RUN uv sync --frozen --no-dev

ENV SDFB_NEMO_PYTHON="/opt/sdfb-nemo/.venv/bin/python"

# Fail the BUILD, not a worker an hour into a job, when the environment
# cannot do what a fit needs: the pinned release is there, the three methods
# sdfb_nemo.backend overrides still exist, and importing the training stack
# reaches neither the Hub nor a telemetry endpoint (the switches are set
# before the import, as `sdfb_nemo.train` sets them). Run without the
# generator's PYTHONPATH, as the fit stage runs it.
RUN PYTHONPATH= "${SDFB_NEMO_PYTHON}" -c "\
from sdfb_nemo import guards; guards.apply(); \
import importlib.metadata as m, torch, transformers, peft, sdfb_nemo; \
from sdfb_nemo import backend, fit; \
backend.check_overrides(); \
assert m.version('nemo-safe-synthesizer') == sdfb_nemo.NEMO_VERSION, m.version('nemo-safe-synthesizer'); \
print('sdfb-nemo: nemo-safe-synthesizer', m.version('nemo-safe-synthesizer'), \
      '| torch', torch.__version__, 'cuda', torch.version.cuda, \
      '| transformers', transformers.__version__, '| peft', peft.__version__)"

# SDFB_NEMO_SDK_CONTAINER_IMAGE is the base image's (docker/Dockerfile bakes
# this image's coordinate into it), so a launcher in either image pins b5
# workers to this one. It is deliberately not declared again here: a second
# declaration would reset it to empty in a build that passes no argument.

WORKDIR /workspace
