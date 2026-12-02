"""Prepare a Runpod Linux x86_64 Pod without nested Docker or a registry account.

Run as root in a PyTorch Pod: python deploy/bootstrap_runpod.py /workspace/micut
Secrets are read only at worker startup, never included in generated files.
"""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from prepare_ai import prepare

NODE_VERSION = "22.16.0"
ROOT = Path(__file__).resolve().parent.parent


def download(url, target):
    print(f"Downloading {url}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as response, target.open("wb") as output:
        while block := response.read(1024 * 1024):
            output.write(block)


def setup(prefix):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("This installer requires a Linux x86_64 GPU Pod")
    prefix.mkdir(parents=True, exist_ok=True)
    # Python/npm contain thousands of tiny files. Install them on local disk and
    # persist a sequential archive, instead of extracting directly onto MooseFS.
    runtime = Path("/opt/micut-runtime")
    runtime.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(runtime / "python"),
               UV_CACHE_DIR="/opt/micut-build-cache", PLAYWRIGHT_BROWSERS_PATH=str(runtime / "chromium"))
    def run(*command, cwd=None):
        print("Installing: " + shlex.join(str(x) for x in command), flush=True)
        subprocess.run([str(x) for x in command], env=env, cwd=cwd, check=True)
    run("apt-get", "update")
    run("apt-get", "install", "-y", "git", "ca-certificates", "libegl1", "libgles2")
    tools_env = runtime / "tools"
    if not (tools_env / "bin/python").exists():
        run(sys.executable, "-m", "venv", tools_env)
    run(tools_env / "bin/python", "-m", "pip", "install", "uv", "supervisor")
    uv = tools_env / "bin/uv"
    env["PATH"] = str(tools_env / "bin") + os.pathsep + env["PATH"]
    interpreter = sys.executable if sys.version_info[:2] == (3, 12) else "3.12"
    if interpreter == "3.12":
        run(uv, "python", "install", "3.12")
    for name in ("worker", "geo", "human"):
        if not (runtime / name / "bin/python").exists():
            run(uv, "venv", "--python", interpreter, runtime / name)

    node_dir = runtime / f"node-v{NODE_VERSION}-linux-x64"
    if not (node_dir / "bin/node").exists():
        base = f"https://nodejs.org/dist/v{NODE_VERSION}/"
        archive_name = node_dir.name + ".tar.xz"
        checksums = urllib.request.urlopen(base + "SHASUMS256.txt", timeout=60).read().decode()
        expected = next(line.split()[0] for line in checksums.splitlines() if line.split()[-1] == archive_name)
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / archive_name
            download(base + archive_name, archive)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
                raise RuntimeError("Node checksum mismatch")
            with tarfile.open(archive) as package:
                package.extractall(temporary, filter="data")
            (Path(temporary) / node_dir.name).rename(node_dir)
    env["PATH"] = str(node_dir / "bin") + os.pathsep + env["PATH"]
    prepare(prefix / "pipeline")
    ai = prefix / "pipeline/ai"
    def pip(name, *args):
        run(uv, "pip", "install", "--python", runtime / name / "bin/python", *args)
    pip("worker", "-r", ROOT / "requirements.txt")
    pip("geo", "torch==2.14.1", "torchvision==0.29.1", "--index-url", "https://download.pytorch.org/whl/cu126")
    pip("geo", "-r", ai / "requirements-engine.txt")
    pip("human", "torch==2.15.0", "torchvision==0.29.2", "--index-url", "https://download.pytorch.org/whl/cpu")
    pip("human", "-r", ai / "human/requirements.txt")
    for folder in (ai / "engine/ik", ai / "engine/presets/tools/combo-to-pose"):
        run("npm", "install", "--omit=dev", cwd=folder)
    run("npx", "playwright", "install", "--with-deps", "chromium", cwd=ai / "engine/ik")
    env["UV_CACHE_DIR"] = str(prefix / "uv-cache")
    run(uv, "run", "--python", interpreter, "--no-project", "--with", "numpy", "--with", "pillow",
        "--with", "OpenEXR", "python", "-c", "import numpy, PIL, OpenEXR")
    for name in ("worker", "geo", "human"):
        run(uv, "pip", "check", "--python", runtime / name / "bin/python")
    work = prefix / "jobs"
    work.mkdir(exist_ok=True)
    settings = {
        "MICUT_RUN_SCRIPT": str(ai / "run.py"), "MICUT_PYTHON": str(runtime / "geo/bin/python"),
        "MICUT_GEO_PYTHON": str(runtime / "geo/bin/python"), "MICUT_ENGINE_PYTHON": str(runtime / "geo/bin/python"),
        "MICUT_HUMAN_PYTHON": str(runtime / "human/bin/python"), "MICUT_REQUIRE_CUDA": "1",
        "MICUT_WORK_DIR": str(work), "HF_HOME": str(prefix / "huggingface"),
        "UV_CACHE_DIR": env["UV_CACHE_DIR"], "UV_PYTHON_INSTALL_DIR": env["UV_PYTHON_INSTALL_DIR"],
        "UV_PYTHON": str(runtime / "geo/bin/python"),
        "PLAYWRIGHT_BROWSERS_PATH": env["PLAYWRIGHT_BROWSERS_PATH"],
    }
    launcher = prefix / "start-worker.sh"
    content = "#!/bin/sh\nset -eu\n"
    content += "\n".join(f"export {key}={shlex.quote(value)}" for key, value in settings.items()) + "\n"
    content += f"export PATH={shlex.quote(str(node_dir / 'bin') + ':' + str(tools_env / 'bin'))}:\"$PATH\"\n"
    content += f"cd {shlex.quote(str(ROOT))}\n"
    content += f"exec {shlex.quote(str(runtime / 'worker/bin/python'))} worker.py \"$@\"\n"
    launcher.write_text(content, encoding="utf-8")
    launcher.chmod(0o700)
    (prefix / "supervisord.conf").write_text(
        f"[unix_http_server]\nfile={prefix}/supervisor.sock\nchmod=0700\n"
        f"[supervisord]\nlogfile={prefix}/supervisor.log\npidfile={prefix}/supervisor.pid\n"
        "[rpcinterface:supervisor]\nsupervisor.rpcinterface_factory=supervisor.rpcinterface:make_main_rpcinterface\n"
        f"[supervisorctl]\nserverurl=unix://{prefix}/supervisor.sock\n"
        f"[program:micut-worker]\ncommand={launcher}\nautostart=true\nautorestart=true\n"
        "stopwaitsecs=960\nstopasgroup=true\nkillasgroup=true\n"
        f"redirect_stderr=true\nstdout_logfile={prefix}/worker.log\n"
        "stdout_logfile_maxbytes=10MB\nstdout_logfile_backups=3\n", encoding="utf-8")
    archive = prefix / "runtime.tar.gz.partial"
    run("tar", "-I", "gzip -1", "-cf", archive, "-C", runtime.parent, runtime.name)
    archive.replace(prefix / "runtime.tar.gz")
    print(f"Prepared {launcher} and runtime.tar.gz. Set shared DB/Storage environment variables, then run --check.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("prefix", type=Path)
    setup(parser.parse_args().prefix.resolve())
