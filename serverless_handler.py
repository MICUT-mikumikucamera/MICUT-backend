"""One Runpod request consumes exactly one durable backend task."""
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field
from schemas import MAX_ATTEMPTS


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    attempt: int = Field(ge=1, le=MAX_ATTEMPTS)
    kind: str = Field(pattern=r"^(run|compose|reroll)$")
    start_before: datetime


def handler(event):
    request = Request.model_validate(event["input"])
    if request.start_before.tzinfo is None:
        raise ValueError("start_before requires a timezone")
    import store
    from worker import process_task
    if request.start_before <= datetime.now(timezone.utc):
        store.fail_task(request.job_id, request.attempt, request.kind, "DEMO_CLOSED", unclaimed_only=True)
        return {"job_id": request.job_id, "status": "demo_closed"}
    task = store.claim_task(request.job_id, request.attempt, request.kind)
    if task is None:
        return {"job_id": request.job_id, "status": "already_handled"}
    process_task(task)
    job = store.get_job(request.job_id)
    return {"job_id": request.job_id, "attempt": request.attempt,
            "status": job.status, "error": job.error.model_dump() if job.error else None,
            "result": job.result.model_dump() if job.result else None}


def main():
    import runpod
    from worker import preflight
    preflight()
    runpod.serverless.start({"handler": handler})


if __name__ == "__main__":
    main()
