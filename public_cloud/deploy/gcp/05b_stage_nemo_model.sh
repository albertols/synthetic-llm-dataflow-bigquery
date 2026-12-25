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

# Stage the base model of `b5_nemo_safe_synthesizer` (ADR 0054) into the
# models bucket via Cloud Build: SmolLM3-3B at a pinned revision, sha256
# verified, under a path that names its family. One-off; 05_stage_models.sh
# is not needed for it and is not changed by it.
# Usage: ./05b_stage_nemo_model.sh [--dry-run]
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/env.sh"
source "${SCRIPT_DIR}/lib/common.sh" "$@"

require_env PROJECT_SUFFIX

run gcloud builds submit --no-source \
  --config "${SCRIPT_DIR}/cloudbuild/stage_nemo_model.yaml" \
  --substitutions "_MODELS_BUCKET=${MODELS_BUCKET}" \
  --service-account "projects/${PROJECT_ID}/serviceAccounts/${BUILD_SA}" \
  --project "${PROJECT_ID}" --region "${REGION}"

log "verify: gcloud storage ls -r ${NEMO_MODEL_URI}"
