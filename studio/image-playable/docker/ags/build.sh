#!/usr/bin/env bash
# ==============================================================================
# Build (and optionally push) the AdCreativeBuddy E2B / AGS sandbox image.
#
# Usage:
#   bash docker/ags/build.sh
#   bash docker/ags/build.sh -t ghcr.io/your-org/adcreativebuddy-sandbox:v1
#   bash docker/ags/build.sh -t ghcr.io/your-org/adcreativebuddy-sandbox:v1 --push
#   bash docker/ags/build.sh --no-heavy
#
# Optional environment variables:
#   BASE_IMAGE       Default: e2bdev/base:latest
#   IMAGE_TAG        Default: adcreativebuddy-sandbox:latest
#   PIP_INDEX_URL    Default: https://pypi.org/simple
#   NPM_REGISTRY     Default: https://registry.npmjs.org/
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE_TAG="${IMAGE_TAG:-adcreativebuddy-sandbox:latest}"
BASE_IMAGE="${BASE_IMAGE:-e2bdev/base:latest}"
PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.org/simple}"
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmjs.org/}"
INSTALL_HEAVY_DEPS=1
DO_PUSH=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        -t|--tag)
            IMAGE_TAG="$2"; shift 2 ;;
        --base)
            BASE_IMAGE="$2"; shift 2 ;;
        --no-heavy)
            INSTALL_HEAVY_DEPS=0; shift ;;
        --push)
            DO_PUSH=1; shift ;;
        -h|--help)
            sed -n '2,18p' "$0"; exit 0 ;;
        *)
            echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

echo "============================================================"
echo "Base image  : ${BASE_IMAGE}"
echo "Target tag  : ${IMAGE_TAG}"
echo "PIP index   : ${PIP_INDEX_URL}"
echo "NPM registry: ${NPM_REGISTRY}"
echo "Heavy deps  : ${INSTALL_HEAVY_DEPS}"
echo "============================================================"

docker build \
    --build-arg "BASE_IMAGE=${BASE_IMAGE}" \
    --build-arg "PIP_INDEX_URL=${PIP_INDEX_URL}" \
    --build-arg "NPM_REGISTRY=${NPM_REGISTRY}" \
    --build-arg "INSTALL_HEAVY_DEPS=${INSTALL_HEAVY_DEPS}" \
    -t "${IMAGE_TAG}" \
    "${SCRIPT_DIR}"

echo ""
echo "Build succeeded: ${IMAGE_TAG}"
docker images "${IMAGE_TAG}" --format "Image: {{.Repository}}:{{.Tag}} | Size: {{.Size}} | ID: {{.ID}}"

if [[ "${DO_PUSH}" == "1" ]]; then
    echo "Pushing ${IMAGE_TAG} ..."
    docker push "${IMAGE_TAG}"
fi
