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

# The local stack (ADR 0047): the BigQuery and GCS emulators a launch uses and
# the run history's own BigQuery emulator, under Colima.
#
#   scripts/local/stack.sh up          start Colima if needed, start the
#                                      emulators, wait until they answer, seed,
#                                      and fill the history from its ledger
#   scripts/local/stack.sh status      what is running and whether it answers
#   scripts/local/stack.sh logs [svc]  follow the emulators' logs (bigquery,
#                                      gcs, or both)
#   scripts/local/stack.sh seed [...]  seed again; arguments go to
#                                      seed_emulators.py (--public --users N,
#                                      --scenario NAME|all, --text NAME|all,
#                                      --open NAME|all)
#   scripts/local/stack.sh reset       restart the two emulators a launch
#                                      uses: a clean slate, reseeded. The run
#                                      history is left as it is
#   scripts/local/stack.sh down        stop every emulator; tables and objects
#                                      are discarded (the history's ledger, on
#                                      disk, is not: `up` fills it again)
#   scripts/local/stack.sh history ... the run history (history.py): list,
#                                      check RUN, publish RUN, rebuild (which
#                                      restarts the history's emulator first)
#   scripts/local/stack.sh gui [--dev] the GUI on the run history, at
#                                      http://127.0.0.1:8787 (--dev: with hot
#                                      reload, at http://127.0.0.1:5173)
#   scripts/local/stack.sh vm          the VM the emulators run in: its size,
#                                      and the size this script asks for
#   scripts/local/stack.sh resize      restart the Colima VM at the configured
#                                      size (the emulators come back empty,
#                                      reseeded)
#   scripts/local/stack.sh stop-vm     `down`, then stop the Colima VM too
#   scripts/local/stack.sh llm [...]   run the model server in the foreground
#                                      (serve_llm.py); launches then reuse it
#
# Without `llm` the model server is not started here: the pipeline's client
# starts it on the first generation and stops it at the end, as on a
# Dataflow worker. Day-to-day commands: docs/LOCAL_STACK.md.
#
# The VM's size comes from three variables (defaults in brackets):
#   SDFB_LOCAL_VM_CPUS [4]  SDFB_LOCAL_VM_MEMORY_GB [8]  SDFB_LOCAL_VM_DISK_GB [60]
# The defaults are for a 32 GB Mac: the model server holds about 16 GB of
# unified memory, and the pipeline process and macOS need the rest. With the
# fake client (no model server) 12 GB or more is fine.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "${here}/../.." && pwd)"

BIGQUERY_URL="http://127.0.0.1:9050"
GCS_URL="http://127.0.0.1:4443"
HISTORY_URL="http://127.0.0.1:9051"
LLM_URL="http://127.0.0.1:8000"

VM_CPUS="${SDFB_LOCAL_VM_CPUS:-4}"
VM_MEMORY_GB="${SDFB_LOCAL_VM_MEMORY_GB:-8}"
VM_DISK_GB="${SDFB_LOCAL_VM_DISK_GB:-60}"
# The share of the runtime's memory each BigQuery emulator's collector may
# use before it works to stay under it (compose.yaml, GOMEMLIMIT): the one a
# launch uses, and the run history's.
EMULATOR_MEMORY_PERCENT=60
HISTORY_MEMORY_PERCENT=20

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

start_vm() {
  colima start --cpu "${VM_CPUS}" --memory "${VM_MEMORY_GB}" \
    --disk "${VM_DISK_GB}"
}

ensure_runtime() {
  if docker info >/dev/null 2>&1; then
    return
  fi
  if ! command -v colima >/dev/null 2>&1; then
    echo "no Docker runtime: run scripts/local/bootstrap_macos.sh" >&2
    exit 1
  fi
  start_vm
}

# What the Docker runtime that answers actually has: "<cpus> <memory MiB>".
runtime_size() {
  docker info --format '{{.NCPU}} {{.MemTotal}}' 2>/dev/null \
    | awk '{ printf "%d %d\n", $1, $2 / 1048576 }'
}

# The emulator's memory limit follows the runtime it finds, not the size
# asked for: a VM started before this script grew is still its old size.
memory_limit() {
  local percent="$1" fallback="$2" size memory
  size="$(runtime_size)"
  memory="${size#* }"
  if [ -z "${memory}" ] || [ "${memory}" -le 0 ]; then
    echo "${fallback}"
    return
  fi
  echo "$(( memory * percent / 100 ))MiB"
}

compose_up() {
  SDFB_LOCAL_GOMEMLIMIT="$(memory_limit "${EMULATOR_MEMORY_PERCENT}" 1024MiB)" \
    SDFB_LOCAL_HISTORY_GOMEMLIMIT="$(memory_limit "${HISTORY_MEMORY_PERCENT}" 512MiB)" \
    compose up -d
}

# The two emulators a launch uses, gone with what they held. The run
# history keeps running.
down_work() {
  compose rm --stop --force --volumes gcs bigquery
  docker volume rm --force sdfb-local_gcs-objects >/dev/null 2>&1 || true
}

history() {
  (cd "${repo}" && uv run python scripts/local/history.py "$@")
}

# The run history's emulator, started again and empty. The emulator does not
# give back the memory of a table it dropped: a rebuild in place holds the
# old window beside the new one, and at the memory limit it does not end.
fresh_history() {
  compose rm --stop --force history
  compose_up
  wait_for "run history" \
    "${HISTORY_URL}/bigquery/v2/projects/sdfb-local/datasets"
}

vm() {
  local size cpus memory want_memory
  size="$(runtime_size)"
  if [ -z "${size}" ]; then
    echo "no Docker runtime answers; \`up\` starts Colima at" \
      "${VM_CPUS} CPU / ${VM_MEMORY_GB} GiB / ${VM_DISK_GB} GiB"
    return
  fi
  cpus="${size% *}"
  memory="${size#* }"
  want_memory=$(( VM_MEMORY_GB * 1024 ))
  echo "VM: ${cpus} CPU, ${memory} MiB" \
    "(asked for: ${VM_CPUS} CPU, ${want_memory} MiB, ${VM_DISK_GB} GiB disk)"
  # A VM reports a little less than it was given.
  if [ "${memory}" -lt $(( want_memory * 9 / 10 )) ] \
    || [ "${cpus}" -lt "${VM_CPUS}" ]; then
    echo "note: smaller than asked for. \`scripts/local/stack.sh resize\`" \
      "restarts it at that size (the emulators come back empty, reseeded)."
  fi
}

resize() {
  if ! command -v colima >/dev/null 2>&1; then
    echo "resize restarts a Colima VM; with another Docker runtime, set its" \
      "memory in that runtime's own settings" >&2
    exit 1
  fi
  if docker info >/dev/null 2>&1; then
    compose down --volumes
  fi
  colima stop 2>/dev/null || true
  start_vm
  up
  vm
}

up() {
  ensure_runtime
  compose_up
  wait_for "GCS emulator" "${GCS_URL}/storage/v1/b"
  wait_for "BigQuery emulator" \
    "${BIGQUERY_URL}/bigquery/v2/projects/sdfb-local/datasets"
  wait_for "run history" \
    "${HISTORY_URL}/bigquery/v2/projects/sdfb-local/datasets"
  seed
  # A history that was just started is empty: fill it from the ledger.
  history fill
}

gui() {
  if ! answers "${HISTORY_URL}/bigquery/v2/projects/sdfb-local/datasets"; then
    echo "the run history does not answer at ${HISTORY_URL}:" \
      "scripts/local/stack.sh up" >&2
    exit 1
  fi
  cd "${repo}/gui"
  [ -d node_modules ] || npm ci
  export DATA_SOURCE=bigquery GCP_PROJECT=sdfb-local
  export BQ_EMULATOR_HOST="${HISTORY_URL}"
  if [ "${1:-}" = "--dev" ]; then
    echo "GUI (dev) on http://127.0.0.1:5173, reading the run history"
    exec npm run dev
  fi
  npm run build -w @synthetic-platform/web
  echo "GUI on http://127.0.0.1:8787, reading the run history"
  exec npm start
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
    answers "${HISTORY_URL}/bigquery/v2/projects/sdfb-local/datasets" \
      && echo "run history: up (scripts/local/stack.sh gui shows it)" \
      || echo "run history: down"
    answers "${LLM_URL}/v1/models" \
      && echo "model server: up on port 8000 (launches reuse it)" \
      || echo "model server: not running (a launch starts its own)"
    docker stats --no-stream --format \
      'memory {{.Name}}: {{.MemUsage}}' 2>/dev/null || true
    # A container the kernel killed for memory says so here and nowhere else.
    for id in $(compose ps --all --quiet 2>/dev/null); do
      docker inspect --format \
        '{{.Name}}: {{.State.Status}}{{if .State.OOMKilled}}, killed for memory (out of memory in the VM){{end}}' \
        "${id}" 2>/dev/null | sed 's|^/||' || true
    done
    vm
    ;;
  logs)
    compose logs --tail 50 --follow "$@"
    ;;
  seed)
    seed "$@"
    ;;
  reset)
    down_work
    up
    ;;
  history)
    if [ "${1:-}" = "rebuild" ]; then
      fresh_history
    fi
    history "$@"
    ;;
  gui)
    gui "$@"
    ;;
  down)
    compose down --volumes
    ;;
  vm)
    vm
    ;;
  resize)
    resize
    ;;
  stop-vm)
    compose down --volumes
    colima stop
    ;;
  llm)
    cd "${repo}"
    exec uv run python scripts/local/serve_llm.py "$@"
    ;;
  *)
    echo "usage: $0 up|status|logs|seed|reset|down|history|gui|vm|resize|stop-vm|llm" >&2
    exit 2
    ;;
esac
