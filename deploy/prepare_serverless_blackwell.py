"""Prepare fast startup and CUDA 13 in a fresh copy of the deployed Ubuntu image.

Run on a temporary build Pod with the existing network volume at /runpod-volume.
The working CUDA 12 archive and model files are retained for rollback.
"""
import hashlib
from pathlib import Path
import re
import subprocess


VOLUME = Path("/runpod-volume")
RUNTIME = Path("/opt/micut-runtime")
TARGET = VOLUME / "micut/runtime-serverless-v2-blackwell-offline.tar.zst"
BASE_TARGET = VOLUME / "micut/runtime-serverless-v2-cuda12.tar.zst"


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def pack(target, checksum_name):
    partial = target.with_suffix(target.suffix + ".partial")
    run("tar", "-I", "zstd -T4 -3", "-cf", partial, "-C", "/opt", "micut-runtime")
    partial.replace(target)
    with target.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    target.with_name(checksum_name).write_text(f"{checksum}  {target}\n")


def main():
    if RUNTIME.exists() or TARGET.exists():
        raise RuntimeError("Use a fresh build container and a new archive target")
    run("tar", "-xzf", VOLUME / "micut/runtime-serverless-v2-cuda12.tar.gz", "-C", "/opt")
    if not BASE_TARGET.exists():
        pack(BASE_TARGET, "runtime-serverless-v2-cuda12-zstd.sha256")
    uv = RUNTIME / "tools/bin/uv"
    python = RUNTIME / "geo/bin/python"
    run(uv, "pip", "install", "--python", python,
        "torch==2.14.1+cu130", "torchvision==0.29.1+cu130",
        "--index-url", "https://download.pytorch.org/whl/cu130")
    run(uv, "pip", "check", "--python", python)
    run(python, "-c", "import torch; assert 'sm_120' in torch._C._cuda_getArchFlags()")

    # Resolve Chromium dependencies against the exact deployed base image.
    # Downloads happen here, never while a user request waits for a worker.
    run("apt-get", "update")
    result = subprocess.run([
        str(RUNTIME / "node-v22.16.0-linux-x64/bin/node"),
        str(VOLUME / "micut/pipeline/ai/engine/ik/node_modules/playwright/cli.js"),
        "install-deps", "--dry-run", "chromium",
    ], capture_output=True, text=True)
    packages = [line.strip() for line in result.stdout.splitlines()
                if re.fullmatch(r"  [a-z0-9][a-z0-9+.-]*", line)]
    if result.returncode not in (0, 1) or not packages:
        raise RuntimeError("Could not resolve browser dependencies: " + result.stdout + result.stderr)
    archive_dir = VOLUME / "micut/serverless-os-packages"
    archive_dir.mkdir(exist_ok=True)
    run("apt-get", "-y", "--download-only", "--no-install-recommends",
        "-o", f"Dir::Cache::archives={archive_dir}", "install",
        *packages, "libegl1", "libgles2")
    if not list(archive_dir.glob("*.deb")):
        raise RuntimeError("No offline system packages were downloaded")

    (RUNTIME / "ai-v2-ready").write_text("3987ea4-ort126-cu130-offline\n")
    pack(TARGET, "runtime-serverless-v2-blackwell-offline.sha256")
    print(f"Prepared {TARGET}; verify on a separate endpoint before production.")


if __name__ == "__main__":
    main()
