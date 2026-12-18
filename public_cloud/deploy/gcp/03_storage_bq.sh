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

# Buckets + BQ datasets + DQ tables + bucket IAM + source snapshots + landing
# tables. Idempotent. Usage: ./03_storage_bq.sh [--dry-run]
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
source "${SCRIPT_DIR}/env.sh"
source "${SCRIPT_DIR}/lib/common.sh" "$@"

require_env PROJECT_SUFFIX

# --- buckets ---------------------------------------------------------------
make_bucket() {  # <name>
  if probe gcloud storage buckets describe "gs://$1"; then
    log "bucket $1 exists"
  else
    run gcloud storage buckets create "gs://$1" \
      --project "${PROJECT_ID}" --location "${REGION}" --uniform-bucket-level-access
  fi
}
make_bucket "${MODELS_BUCKET}"
make_bucket "${DATAFLOW_BUCKET}"
run gcloud storage buckets update "gs://${DATAFLOW_BUCKET}" \
  --lifecycle-file "${SCRIPT_DIR}/dataflow_bucket_lifecycle.json"

# --- bucket-level IAM (deferred from 02: buckets must exist) ----------------
run gcloud storage buckets add-iam-policy-binding "gs://${MODELS_BUCKET}" \
  --member "serviceAccount:${WORKER_SA}" --role roles/storage.objectViewer
run gcloud storage buckets add-iam-policy-binding "gs://${DATAFLOW_BUCKET}" \
  --member "serviceAccount:${WORKER_SA}" --role roles/storage.objectAdmin
run gcloud storage buckets add-iam-policy-binding "gs://${MODELS_BUCKET}" \
  --member "serviceAccount:${BUILD_SA}" --role roles/storage.objectAdmin

# --- datasets ----------------------------------------------------------------
make_dataset() {  # <name>
  if probe bq show --dataset "${PROJECT_ID}:$1"; then
    log "dataset $1 exists"
  else
    run bq --location="${BQ_LOCATION}" mk --dataset "${PROJECT_ID}:$1"
  fi
}
make_dataset "${SRC_DATASET}"
make_dataset "${LANDING_DATASET}"
make_dataset "${QUALITY_DATASET}"

# --- DQ tables (committed schemas; DAY partitions per DEPLOYMENT_PREREQUISITES) --
if probe bq show "${PROJECT_ID}:${QUALITY_DATASET}.dlq"; then
  log "dlq table exists"
else
  run bq mk --table \
    --schema "${REPO_ROOT}/config/bq_schema/synthetic_data_quality/dlq.schema.json" \
    --time_partitioning_type DAY --time_partitioning_field dlq_inserted_at \
    "${PROJECT_ID}:${QUALITY_DATASET}.dlq"
fi
if probe bq show "${PROJECT_ID}:${QUALITY_DATASET}.validation_runs"; then
  log "validation_runs table exists"
else
  run bq mk --table \
    --schema "${REPO_ROOT}/config/bq_schema/synthetic_data_quality/validation_runs.schema.json" \
    --time_partitioning_type DAY --time_partitioning_field created_at \
    "${PROJECT_ID}:${QUALITY_DATASET}.validation_runs"
fi
if probe bq show "${PROJECT_ID}:${QUALITY_DATASET}.adapter_fits"; then
  log "adapter_fits table exists"
else
  # ADR 0056: optional. Without it a launch that fits adapters writes no
  # telemetry row and says so once.
  run bq mk --table \
    --schema "${REPO_ROOT}/config/bq_schema/synthetic_data_quality/adapter_fits.schema.json" \
    --time_partitioning_type DAY --time_partitioning_field created_at \
    "${PROJECT_ID}:${QUALITY_DATASET}.adapter_fits"
fi
if probe bq show "${PROJECT_ID}:${QUALITY_DATASET}.serving_telemetry"; then
  log "serving_telemetry table exists"
else
  # ADR 0056: optional, like adapter_fits. Without it the model clients
  # count nothing and no server is sampled.
  run bq mk --table \
    --schema "${REPO_ROOT}/config/bq_schema/synthetic_data_quality/serving_telemetry.schema.json" \
    --time_partitioning_type DAY --time_partitioning_field created_at \
    "${PROJECT_ID}:${QUALITY_DATASET}.serving_telemetry"
fi

# ADR 0044: append the generation-record columns to a table created before
# them. Idempotent: the committed schema is a superset, and on a table this
# script just created it changes nothing.
run bq update --schema "${REPO_ROOT}/config/bq_schema/synthetic_data_quality/validation_runs.schema.json" \
  "${PROJECT_ID}:${QUALITY_DATASET}.validation_runs"

# --- one-time public-table snapshots (spec: snapshot-once cost strategy) -----
# Frozen 50k-row copies; reruns are no-ops via IF NOT EXISTS. citibike has no
# natural PK -> GENERATE_UUID() trip_id (pk_cols/identity_cols in tiers.yaml).
run bq query --use_legacy_sql=false --location="${BQ_LOCATION}" --project_id="${PROJECT_ID}" \
  "CREATE TABLE IF NOT EXISTS \`${PROJECT_ID}.${SRC_DATASET}.citibike_trips_50k\` AS
   SELECT GENERATE_UUID() AS trip_id,
          tripduration, starttime, stoptime,
          start_station_id, start_station_name,
          end_station_id, end_station_name,
          bikeid, usertype, birth_year, gender
   FROM \`bigquery-public-data.new_york_citibike.citibike_trips\`
   WHERE tripduration IS NOT NULL
   LIMIT 50000"

run bq query --use_legacy_sql=false --location="${BQ_LOCATION}" --project_id="${PROJECT_ID}" \
  "CREATE TABLE IF NOT EXISTS \`${PROJECT_ID}.${SRC_DATASET}.hacker_news_50k\` AS
   SELECT id, type, \`by\`, title, text, url, score, descendants, \`timestamp\`
   FROM \`bigquery-public-data.hacker_news.full\`
   WHERE type = 'story' AND text IS NOT NULL AND \`by\` IS NOT NULL
   LIMIT 50000"

# --- DDL extraction + landing tables ----------------------------------------
stage_table() {  # <table_name>
  local table="$1"
  local ddl_gcs="gs://${DATAFLOW_BUCKET}/ddl/${table}_ddl.json"
  run uv run --no-sync python3 "${REPO_ROOT}/scripts/extract_ddl.py" \
    --project "${PROJECT_ID}" --dataset "${SRC_DATASET}" --table "${table}" \
    --output_base "${REPO_ROOT}/output"
  # extract_ddl.py writes {output_base}/{dataset}/ddl_metadata_{dataset}_{table}.json
  # (see sdfb_beam/ddl/pipeline.py get_output_path).
  local ddl_local="${REPO_ROOT}/output/${SRC_DATASET}/ddl_metadata_${SRC_DATASET}_${table}.json"
  if [[ "${DRY_RUN}" != "1" ]]; then
    [[ -f "${ddl_local}" ]] || die "extract_ddl.py did not produce ${ddl_local}"
  fi
  run gsutil cp "${ddl_local}" "${ddl_gcs}"
  run uv run --no-sync python3 "${REPO_ROOT}/scripts/derive_landing_schema.py" \
    "${ddl_local}" -o "${REPO_ROOT}/output/${table}_landing_schema.json"
  if probe bq show "${PROJECT_ID}:${LANDING_DATASET}.${table}"; then
    log "landing ${LANDING_DATASET}.${table} exists"
  else
    run bq mk --table --schema "${REPO_ROOT}/output/${table}_landing_schema.json" \
      "${PROJECT_ID}:${LANDING_DATASET}.${table}"
  fi
}
stage_table "citibike_trips_50k"
stage_table "hacker_news_50k"

log "storage + datasets + DQ tables + snapshots + landing tables done"
