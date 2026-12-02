"""Persistent dispatch for all three AI entry points."""
import os


def validate_mode():
    mode = os.environ.get("AI_EXECUTION_MODE", "local")
    if mode not in ("local", "worker"):
        raise RuntimeError("AI_EXECUTION_MODE must be local or worker")
    if mode == "worker" and not all(os.environ.get(key) for key in (
        "DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY",
    )):
        raise RuntimeError("Worker mode requires shared PostgreSQL and Supabase Storage")
    return mode


def dispatch(background_tasks, job_id):
    if validate_mode() == "local":
        from worker import process_job
        background_tasks.add_task(process_job, job_id)
    # Worker mode consumes the already committed ai_tasks table.
