#!/usr/bin/env bash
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

# The local stack (ADR 0047): the BigQuery and GCS emulators, under Colima.
#
#   scripts/local/stack.sh up          start Colima if needed, start both
#                                      emulators, wait until they answer, seed
#   scripts/local/stack.sh status      what is running and whether it answers
#   scripts/local/stack.sh logs [svc]  follow the emulators' logs (bigquery,
#                                      gcs, or both)
#   scripts/local/stack.sh seed [...]  seed again; arguments go to
#                                      seed_emulators.py (--public --users N,
#                                      --scenario NAME|all)
#   scripts/local/stack.sh reset       down, then up: a clean slate, reseeded
#   scripts/local/stack.sh down        stop the emulators; every table and
#                                      object is discarded (state is in memory)
#   scripts/local/stack.sh stop-vm     `down`, then stop the Colima VM too
#   scripts/local/stack.sh llm [...]   run the model server in the foreground
#                                      (serve_llm.py); launches then reuse it
#
# Without `llm` the model server is not started here: the pipeline's client
# starts it on the first generation and stops it at the end, as on a
# Dataflow worker. Day-to-day commands: docs/LOCAL_STACK.md.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "${here}/../.." && pwd)"

BIGQUERY_URL="http://127.0.0.1:9050"
GCS_URL="http://127.0.0.1:4443"
LLM_URL="http://127.0.0.1:8000"

# Homebrew's docker-compose is a standalone binary; Docker Desktop and
# OrbStack ship it as the `docker compose` plugin. Either works.
compose() {
  if command -v docker-compose >/dev/null 2>&1; then
    docker-compose -f "${here}/compose.yaml" "$@"
  else
    docker compose -f "${here}/compose.yaml" "$@"
  fi
}

answers() {
  curl --silent --fail --output /dev/null --max-time 2 "$1"
}

wait_for() {
  local name="$1" url="$2" tries=60
  until answers "${url}"; do
    tries=$((tries - 1))
    if [ "${tries}" -le 0 ]; then
      echo "${name} did not answer at ${url}" >&2
      exit 1
    fi
    sleep 1
  done
  echo "${name} answers at ${url}"
}

ensure_runtime() {
  if docker info >/dev/null 2>&1; then
    return
  fi
  if ! command -v colima >/dev/null 2>&1; then
    echo "no Docker runtime: run scripts/local/bootstrap_macos.sh" >&2
    exit 1
  fi
  # 2 GB is ample for both emulators and leaves the rest of unified memory
  # to the model.
  colima start --cpu 2 --memory 2 --disk 20
}

up() {
  ensure_runtime
  compose up -d
  wait_for "GCS emulator" "${GCS_URL}/storage/v1/b"
  wait_for "BigQuery emulator" \
    "${BIGQUERY_URL}/bigquery/v2/projects/sdfb-local/datasets"
  seed
}

seed() {
  (cd "${repo}" && uv run python scripts/local/seed_emulators.py "$@")
}

command="${1:-}"
[ "$#" -gt 0 ] && shift

case "${command}" in
  up)
    up
    ;;
  status)
    compose ps
    answers "${GCS_URL}/storage/v1/b" \
      && echo "GCS emulator: up" || echo "GCS emulator: down"
    answers "${BIGQUERY_URL}/bigquery/v2/projects/sdfb-local/datasets" \
      && echo "BigQuery emulator: up" || echo "BigQuery emulator: down"
    answers "${LLM_URL}/v1/models" \
      && echo "model server: up on port 8000 (launches reuse it)" \
      || echo "model server: not running (a launch starts its own)"
    docker stats --no-stream --format \
      'memory {{.Name}}: {{.MemUsage}}' 2>/dev/null || true
    ;;
  logs)
    compose logs --tail 50 --follow "$@"
    ;;
  seed)
    seed "$@"
    ;;
  reset)
    compose down
    up
    ;;
  down)
    compose down
    ;;
  stop-vm)
    compose down
    colima stop
    ;;
  llm)
    cd "${repo}"
    exec uv run python scripts/local/serve_llm.py "$@"
    ;;
  *)
    echo "usage: $0 up|status|logs|seed|reset|down|stop-vm|llm" >&2
    exit 2
    ;;
esac
