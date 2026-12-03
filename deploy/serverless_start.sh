#!/usr/bin/env bash
# Official Runpod PyTorch image + the versioned runtime on the existing volume.
# No SSH/Jupyter or database polling daemon is started in Serverless.
set -euo pipefail
volume=/runpod-volume
runtime=/opt/micut-runtime
release="$(cd -- "$(dirname -- "$0")/.." && pwd)"
[[ -d "$volume/micut" && -f "$release/serverless_handler.py" ]]
mkdir -p /workspace
if [[ ! -e /workspace/micut ]]; then
    ln -s "$volume/micut" /workspace/micut
fi
[[ "$(readlink -f /workspace/micut)" == "$(readlink -f "$volume/micut")" ]]
# Keep the established CUDA 12 environment on 4090; Blackwell needs sm_120.
runtime_archive="$volume/micut/runtime-serverless-v2-cuda12.tar.zst"
runtime_marker='3987ea4-ort126'
if nvidia-smi --query-gpu=name --format=csv,noheader | grep -q 'RTX 5090'; then
    runtime_archive="$volume/micut/runtime-serverless-v2-blackwell-offline.tar.zst"
    runtime_marker='3987ea4-ort126-cu130-offline'
fi
if [[ ! -x "$runtime/worker/bin/python" || "$(cat "$runtime/ai-v2-ready" 2>/dev/null || true)" != "$runtime_marker" ]]; then
    tar --zstd -xf "$runtime_archive" -C /opt
fi
export PATH="$runtime/node-v22.16.0-linux-x64/bin:$runtime/tools/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="$runtime/chromium"
export MICUT_RUN_SCRIPT=/workspace/micut/pipeline-2bd6c27/ai/run.py
export MICUT_PYTHON="$runtime/geo/bin/python"
export MICUT_GEO_PYTHON="$MICUT_PYTHON"
export MICUT_ENGINE_PYTHON="$MICUT_PYTHON"
export MICUT_HUMAN_PYTHON="$runtime/human/bin/python"
export MICUT_REQUIRE_CUDA=1
export MICUT_WORK_DIR=/tmp/micut-jobs
export HF_HOME=/workspace/micut/huggingface
export TORCH_HOME=/workspace/micut/torch
export U2NET_HOME=/workspace/micut/u2net
export CUDA_CACHE_PATH="$volume/micut/cuda-cache"
mkdir -p "$CUDA_CACHE_PATH"
# CLIP/ONNX CPU work slows down when it uses every core on a large GPU host.
export OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4
export UV_CACHE_DIR=/workspace/micut/uv-cache
export UV_PYTHON_INSTALL_DIR="$runtime/python"
export UV_PYTHON="$MICUT_PYTHON"
export AI_TIMEOUT_SECONDS="${AI_TIMEOUT_SECONDS:-900}"
export PYTHONPATH="$release"
mkdir -p "$MICUT_WORK_DIR"
if [[ ! -f "$runtime/.os-deps-installed" ]]; then
    # The packages were resolved/downloaded in the same base image at build time.
    # Do not depend on apt mirrors while a request waits for a cold worker.
    dpkg --auto-deconfigure --install "$volume"/micut/serverless-os-packages/*.deb
    touch "$runtime/.os-deps-installed"
fi
cd "$release"
if [[ "${MICUT_DEPLOYMENT_CHECK:-0}" == "1" ]]; then
    # Explicit deployment-only fixture, never used by the normal handler.
    exec "$runtime/worker/bin/python" deploy/serverless_smoke.py
fi
exec "$runtime/worker/bin/python" serverless_handler.py
