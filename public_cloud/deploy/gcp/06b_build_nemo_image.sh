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

# Build + push the `b5_nemo_safe_synthesizer` worker image via Cloud Build
# (ADR 0054): docker/nemo/Dockerfile on top of the image 06_build_image.sh
# pushed, under its own image NAME so the keep-newest-1 cleanup policy (01)
# keeps one version of each. Only b5 launches pull it.
# Usage: ./06b_build_nemo_image.sh [--dry-run]    (after 06_build_image.sh)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
source "${SCRIPT_DIR}/env.sh"
source "${SCRIPT_DIR}/lib/common.sh" "$@"

require_env PROJECT_SUFFIX

# The base image must be in the registry: this build pulls it.
if ! probe gcloud artifacts docker images describe "${IMAGE_URI}" \
    --project "${PROJECT_ID}"; then
  MSG="base image ${IMAGE_URI} is not in the registry: run 06_build_image.sh first"
  if [[ "${DRY_RUN}" == "1" ]]; then log "WOULD REQUIRE: ${MSG}"; else die "${MSG}"; fi
fi

cd "${REPO_ROOT}"
run gcloud builds submit . \
  --config "${SCRIPT_DIR}/cloudbuild/build_nemo_image.yaml" \
  --substitutions "_IMAGE_URI=${IMAGE_URI},_NEMO_IMAGE_URI=${NEMO_IMAGE_URI}" \
  --service-account "projects/${PROJECT_ID}/serviceAccounts/${BUILD_SA}" \
  --project "${PROJECT_ID}" --region "${REGION}"

log "nemo image: ${NEMO_IMAGE_URI}"
