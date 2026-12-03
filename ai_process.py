"""Bound subprocess lifetime and propagate the worker's ownership context."""
from contextvars import ContextVar
import os
import signal
import subprocess
import time

task_context = ContextVar("ai_task", default=None)
deadline = ContextVar("ai_deadline", default=None)


def timeout_seconds():
    value = int(os.environ.get("AI_TIMEOUT_SECONDS", "900"))
    if value < 1:
        raise ValueError("AI_TIMEOUT_SECONDS must be positive")
    return value


def execute(command):
    remaining = deadline.get()
    limit = max(0.01, remaining - time.monotonic()) if remaining else timeout_seconds()
    task = task_context.get()
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1")
    if task:
        env["MICUT_CACHE_NAMESPACE"] = task["job_id"]
    with subprocess.Popen([str(x) for x in command], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                          env=env, start_new_session=os.name != "nt") as process:
        try:
            stdout, stderr = process.communicate(timeout=limit)
        except BaseException:
            if os.name == "nt":
                killed = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                if killed.returncode and process.poll() is None:
                    process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.communicate()
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
