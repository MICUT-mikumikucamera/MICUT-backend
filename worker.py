"""Run AI v1 tasks serially, using the backend's durable PostgreSQL queue."""
import argparse
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
import time

from ai_process import deadline, task_context, timeout_seconds

logger = logging.getLogger("micut.worker")


def process_task(task):
    import fake_ai
    import store
    from schemas import JobError
    context_token = task_context.set(task)
    deadline_token = deadline.set(time.monotonic() + timeout_seconds())
    try:
        job = store.get_job(task["job_id"])
        if not job or job.attempt != task["attempt"]:
            store.complete_task(task)
            return
        if task["kind"] == "run":
            fake_ai.run(task["job_id"])
        elif task["kind"] == "compose":
            fake_ai.compose(task["job_id"], task["attempt"])
        elif task["kind"] == "reroll":
            fake_ai.reroll(task["job_id"], task["attempt"], task["candidate"])
        else:
            raise ValueError("Unknown AI task")
    except Exception as exc:
        logger.error("Task %s failed (%s)", task["job_id"], type(exc).__name__)
        code = "AI_TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "INTERNAL_ERROR"
        fake_ai.finish(task["job_id"], task["attempt"], JobError(
            code=code, message="처리가 오래 걸렸어요" if code == "AI_TIMEOUT" else "AI 작업을 실행할 수 없어요.",
            retryable=True))
    finally:
        task_context.reset(context_token)
        deadline.reset(deadline_token)
    store.complete_task(task)


def process_job(job_id):
    import store
    task = store.claim_task(job_id)
    if task:
        process_task(task)


def run_once():
    import store
    store.recover_expired(timeout_seconds())
    task = store.claim_task()
    if task is None:
        return False
    process_task(task)
    return True


def preflight(require_shared=True):
    required = ("MICUT_RUN_SCRIPT", "MICUT_PYTHON", "MICUT_HUMAN_PYTHON")
    if require_shared:
        required += ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError("Missing settings: " + ", ".join(missing))
    ai = Path(os.environ["MICUT_RUN_SCRIPT"]).resolve().parent
    for path in (ai / "run.py", ai / "model/miku.vrm",
                 ai / "human/models/pose_landmarker_heavy.task",
                 ai / "human/models/gesture_recognizer.task",
                 ai / "human/models/face_landmarker.task"):
        if not path.is_file():
            raise RuntimeError(f"Missing AI asset: {path}")
    subprocess.run([os.environ["MICUT_PYTHON"], "-c",
        "import torch; assert torch.cuda.is_available(), 'CUDA unavailable'; "
        "x=torch.ones(1,device='cuda'); print(torch.cuda.get_device_name(0))"], check=True, timeout=60)
    subprocess.run([os.environ["MICUT_HUMAN_PYTHON"], "-c",
        "import sys, open_clip; from mediapipe.tasks import python as p; "
        "from mediapipe.tasks.python import vision as v; "
        "opts=v.PoseLandmarkerOptions(base_options=p.BaseOptions(model_asset_path=sys.argv[1])); "
        "v.PoseLandmarker.create_from_options(opts).close()",
        str(ai / "human/models/pose_landmarker_heavy.task")],
                   check=True, timeout=60)
    subprocess.run(["node", str(Path(__file__).parent / "deploy/check_webgl.mjs"),
                    str(ai / "engine/ik")], check=True, timeout=60)
    Path(os.environ.get("MICUT_WORK_DIR", ".")).mkdir(parents=True, exist_ok=True)
    timeout_seconds()
    if require_shared:
        import store
        store.run("SELECT 1 FROM ai_tasks LIMIT 1")


def main():
    parser = argparse.ArgumentParser()
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", action="store_true")
    checks.add_argument("--check-runtime", action="store_true",
                        help="Check the AI runtime before shared DB/Storage credentials are available")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    preflight(require_shared=not args.check_runtime)
    if args.check or args.check_runtime:
        logger.info("GPU runtime checks passed" if args.check_runtime else "GPU worker preflight passed")
        return
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    logger.info("AI v1 worker ready")
    while not stop.is_set():
        try:
            if run_once():
                continue
        except Exception as exc:
            logger.error("Worker cycle failed (%s); retrying", type(exc).__name__)
        stop.wait(5)


if __name__ == "__main__":
    main()
