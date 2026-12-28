#!/usr/bin/env bash
# ==============================================================================
# Smoke test the AdCreativeBuddy E2B / AGS sandbox image as non-root user.
# Usage: bash docker/ags/smoke_test.sh [IMAGE_TAG]
# ==============================================================================
set -euo pipefail

IMAGE_TAG="${1:-adcreativebuddy-sandbox:latest}"
echo "=== Smoke testing ${IMAGE_TAG} ==="

EP="$(docker inspect --format='{{json .Config.Entrypoint}}' "${IMAGE_TAG}")"
echo "Entrypoint: ${EP}"
if [[ "${EP}" != '["/init"]' ]]; then
    echo "FAIL: Entrypoint must remain [\"/init\"] for E2B/AGS compatibility" >&2
    exit 1
fi

docker run --rm --user user -w /workspace --entrypoint /bin/bash "${IMAGE_TAG}" -euc '
echo "--- 1) User & Workspace ---"
id
ls -ld /workspace /workspace/outputs

echo "--- 2) CodeBuddy CLI ---"
if command -v codebuddy >/dev/null 2>&1; then
  codebuddy --version
elif [ -e /home/user/adcreativebuddy/cli/dist/codebuddy-headless.js ]; then
  node /home/user/adcreativebuddy/cli/dist/codebuddy-headless.js --version
fi

echo "--- 3) System Binaries ---"
ffmpeg -version | head -n 1
ffprobe -version | head -n 1

echo "--- 4) Python Packages + Playwright ---"
python3 - <<PY
import importlib
for pkg in ["PIL", "numpy", "scipy", "fontTools", "brotli", "playwright", "cairosvg", "openai"]:
    m = importlib.import_module(pkg)
    print(f"  OK {pkg} ({getattr(m, \"__version__\", \"?\")})")
PY

echo "--- 5) Node Packages ---"
node -e "
for (const pkg of [\"playwright-core\", \"three\", \"@resvg/resvg-js\", \"esbuild\"]) {
  require.resolve(pkg);
  console.log(\"  OK node:\", pkg);
}
"

echo "=== ALL SMOKE TESTS PASSED ==="
'
