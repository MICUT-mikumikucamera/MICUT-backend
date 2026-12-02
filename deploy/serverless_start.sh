#!/usr/bin/env bash
# Official Runpod PyTorch image + the versioned runtime on the existing volume.
# No SSH/Jupyter or database polling daemon is started in Serverless.
set -euo pipefail
volume=/runpod-volume
runtime=/opt/micut-runtime
release="$volume/MICUT-serverless"
[[ -d "$volume/micut" && -f "$release/serverless_handler.py" ]]
mkdir -p /workspace
if [[ ! -e /workspace/micut ]]; then
    ln -s "$volume/micut" /workspace/micut
fi
[[ "$(readlink -f /workspace/micut)" == "$(readlink -f "$volume/micut")" ]]
if [[ ! -x "$runtime/worker/bin/python" || "$(cat "$runtime/ai-v2-ready" 2>/dev/null || true)" != '3987ea4-ort126' ]]; then
    tar -xzf "$volume/micut/runtime-serverless-v2-cuda12.tar.gz" -C /opt
fi
export PATH="$runtime/node-v22.16.0-linux-x64/bin:$runtime/tools/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="$runtime/chromium"
export MICUT_RUN_SCRIPT=/workspace/micut/pipeline/ai/run.py
export MICUT_PYTHON="$runtime/geo/bin/python"
export MICUT_GEO_PYTHON="$MICUT_PYTHON"
export MICUT_ENGINE_PYTHON="$MICUT_PYTHON"
export MICUT_HUMAN_PYTHON="$runtime/human/bin/python"
export MICUT_REQUIRE_CUDA=1
export MICUT_WORK_DIR=/tmp/micut-jobs
export HF_HOME=/workspace/micut/huggingface
export TORCH_HOME=/workspace/micut/torch
export U2NET_HOME=/workspace/micut/u2net
export UV_CACHE_DIR=/workspace/micut/uv-cache
export UV_PYTHON_INSTALL_DIR="$runtime/python"
export UV_PYTHON="$MICUT_PYTHON"
export AI_TIMEOUT_SECONDS="${AI_TIMEOUT_SECONDS:-900}"
export PYTHONPATH="$release"
mkdir -p "$MICUT_WORK_DIR"
node /workspace/micut/pipeline/ai/engine/ik/node_modules/playwright/cli.js install-deps chromium
apt-get install -y --no-install-recommends libegl1 libgles2
cd "$release"
if [[ "${MICUT_DEPLOYMENT_CHECK:-0}" == "1" ]]; then
    # Explicit deployment-only fixture, never used by the normal handler.
    exec "$runtime/worker/bin/python" deploy/serverless_smoke.py
fi
exec "$runtime/worker/bin/python" serverless_handler.py
