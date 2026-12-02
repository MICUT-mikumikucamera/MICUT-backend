#!/usr/bin/env bash
# Run in the same official Ubuntu/PyTorch image used by serverless_start.sh.
# Reuses the AI runtime prepared by bootstrap_runpod.py; no GPU is required.
set -euo pipefail
volume="${1:-/workspace}"
release="${2:-$volume/MICUT-serverless}"
runtime=/opt/micut-runtime
target="$volume/micut/runtime-serverless-v1.tar.gz"
[[ -f "$volume/micut/runtime.tar.gz" && ! -e "$target" ]]
tar -xzf "$volume/micut/runtime.tar.gz" -C /opt
"$runtime/tools/bin/uv" pip install --python "$runtime/worker/bin/python" \
    -r "$release/deploy/requirements-serverless.txt"
"$runtime/tools/bin/uv" pip check --python "$runtime/worker/bin/python"
tar -I 'gzip -1' -cf "$target.partial" -C /opt micut-runtime
mv "$target.partial" "$target"
sha256sum "$target" > "$volume/micut/runtime-serverless-v1.sha256"
