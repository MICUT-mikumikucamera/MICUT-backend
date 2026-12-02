#!/usr/bin/env bash
# Run in the same official Ubuntu/PyTorch image used by serverless_start.sh.
# Reuses the AI runtime prepared by bootstrap_runpod.py; no GPU is required.
set -euo pipefail
volume="${1:-/workspace}"
release="${2:-$volume/MICUT-serverless}"
runtime=/opt/micut-runtime
target="$volume/micut/runtime-serverless-v2-cuda12.tar.gz"
[[ -f "$volume/micut/runtime.tar.gz" && ! -e "$target" ]]
tar -xzf "$volume/micut/runtime.tar.gz" -C /opt
"$runtime/tools/bin/uv" pip install --python "$runtime/worker/bin/python" \
    -r "$release/deploy/requirements-serverless.txt"
"$runtime/tools/bin/uv" pip check --python "$runtime/worker/bin/python"
"$runtime/tools/bin/uv" pip freeze --python "$runtime/geo/bin/python" > /tmp/micut-geo-base.txt
"$runtime/tools/bin/uv" pip install --python "$runtime/geo/bin/python" \
    --constraint /tmp/micut-geo-base.txt -r "$release/deploy/requirements-ai-v2.txt"
"$runtime/tools/bin/uv" pip check --python "$runtime/geo/bin/python"
export HF_HOME="$volume/micut/huggingface"
export TORCH_HOME="$volume/micut/torch"
export U2NET_HOME="$volume/micut/u2net"
"$runtime/geo/bin/python" "$release/deploy/prepare_ai_v2.py" "$volume/micut/pipeline/ai"
printf '%s\n' '3987ea4-ort126' > "$runtime/ai-v2-ready"
tar -I 'gzip -1' -cf "$target.partial" -C /opt micut-runtime
mv "$target.partial" "$target"
sha256sum "$target" > "$volume/micut/runtime-serverless-v2-cuda12.sha256"
