#!/usr/bin/env bash
# Runpod resets the container filesystem on stop. Restore Chromium's OS libraries
# on every boot. Source/models and the runtime archive stay on /workspace.
set -euo pipefail
prefix="${MICUT_INSTALL_PREFIX:-/workspace/micut}"
runtime=/opt/micut-runtime
platform_pid=""
worker_pid=""
cleanup() {
    trap - EXIT TERM INT
    if [[ -n "$worker_pid" ]]; then
        kill -TERM "$worker_pid" 2>/dev/null || true
        wait "$worker_pid" 2>/dev/null || true
    fi
    if [[ -n "$platform_pid" ]]; then
        kill -TERM "$platform_pid" 2>/dev/null || true
        wait "$platform_pid" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT
/start.sh &
platform_pid=$!

if [[ ! -x "$runtime/tools/bin/python" ]]; then
    tar -xzf "$prefix/runtime.tar.gz" -C /opt
fi
node="$runtime/node-v22.16.0-linux-x64/bin/node"
"$node" "$prefix/pipeline/ai/engine/ik/node_modules/playwright/cli.js" install-deps chromium
apt-get install -y --no-install-recommends libegl1 libgles2
"$prefix/start-worker.sh" --check-runtime

missing=()
for name in DATABASE_URL SUPABASE_URL SUPABASE_KEY; do
    [[ -n "${!name:-}" ]] || missing+=("$name")
done
if (( ${#missing[@]} )); then
    printf 'MICUT runtime ready; worker waiting for Pod settings: %s\n' "${missing[*]}"
    wait "$platform_pid"
else
    "$runtime/tools/bin/supervisord" -n -c "$prefix/supervisord.conf" &
    worker_pid=$!
    wait -n "$platform_pid" "$worker_pid"
fi
