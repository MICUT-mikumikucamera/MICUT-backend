"""Persistent dispatch for all three AI entry points."""
import os
from datetime import datetime, timezone


def demo_deadline():
    value = os.environ.get("AI_DEMO_UNTIL", "").strip()
    if not value:
        return None
    until = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if until.tzinfo is None:
        raise ValueError("AI_DEMO_UNTIL requires a timezone, e.g. +09:00")
    return until


def require_demo():
    """Serverless is closed by default; a demo window expires automatically."""
    if os.environ.get("AI_EXECUTION_MODE", "local") != "serverless":
        return
    until = demo_deadline()
    if until is None or until <= datetime.now(timezone.utc):
        from errors import AppError
        raise AppError("DEMO_CLOSED")


def validate_mode():
    mode = os.environ.get("AI_EXECUTION_MODE", "local")
    if mode not in ("local", "worker", "serverless"):
        raise RuntimeError("AI_EXECUTION_MODE must be local, worker or serverless")
    if mode in ("worker", "serverless") and not all(os.environ.get(key) for key in (
        "DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY",
    )):
        raise RuntimeError("Worker mode requires shared PostgreSQL and Supabase Storage")
    if mode == "serverless":
        import re
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", os.environ.get("RUNPOD_ENDPOINT_ID", "")):
            raise RuntimeError("RUNPOD_ENDPOINT_ID is required")
        if not os.environ.get("RUNPOD_API_KEY"):
            raise RuntimeError("RUNPOD_API_KEY is required on the backend")
        demo_deadline()
    return mode


def dispatch(background_tasks, job_id):
    mode = validate_mode()
    if mode == "local":
        from worker import process_job
        background_tasks.add_task(process_job, job_id)
    elif mode == "serverless":
        from serverless_dispatch import reconcile
        background_tasks.add_task(reconcile, job_id)
    # Worker mode consumes the already committed ai_tasks table.
