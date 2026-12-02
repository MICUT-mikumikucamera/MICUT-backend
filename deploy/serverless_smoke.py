"""Temporary deployment harness: real handler/AI, isolated SQLite and local files.

Enable only with MICUT_DEPLOYMENT_CHECK=1 for the deployment test. It does not
exercise production PostgreSQL/Supabase. The production handler has no test action.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
from datetime import datetime, timedelta, timezone

if os.environ.get("MICUT_DEPLOYMENT_CHECK") != "1":
    raise RuntimeError("Deployment harness is disabled")
if any(os.environ.get(name) for name in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY")):
    raise RuntimeError("Never run the harness against production services")

ROOT = Path(__file__).resolve().parent.parent
WORK = Path("/runpod-volume/micut/serverless-check-3987ea4")
WORK.mkdir(exist_ok=True)
shutil.copytree(ROOT / "contracts", WORK / "contracts", dirs_exist_ok=True)
os.chdir(WORK)

import files
import store
from schemas import Capture, Job, Person
from serverless_handler import handler
from worker import preflight

JOB_ID = "serverless-smoke-person-3987ea4"


def smoke(event):
    phase = event["input"].get("phase")
    now = datetime.now(timezone.utc)
    if phase == "people":
        # Only this fixed fixture is consumed; callers cannot supply paths/URLs.
        if store.get_job(JOB_ID):
            raise ValueError("Fixture already exists; use compose or reroll")
        files.save("uploads", JOB_ID + ".jpg", Path("/runpod-volume/smoke-person.jpg").read_bytes())
        job = Job(job_id=JOB_ID, photo="/uploads/" + JOB_ID + ".jpg",
                  capture=Capture(w=1000, h=667, rotation=0, fx=None), status="pending",
                  attempt=1, result=None, error=None, created_at=now, updated_at=now)
        store.save_with_task(job, "run")
        kind = "run"
    elif phase in ("compose", "reroll"):
        job = store.get_job(JOB_ID)
        expected = job.model_copy(deep=True)
        if phase == "compose":
            assert job.status == "awaiting_person"
            job.person = Person(mode="human", person_id="p0")
            job.status = "processing"
            store.save_with_task(job, "compose", expected=expected)
            kind = "compose"
        else:
            assert job.status == "done" and job.retries_left > 0
            candidate = job.candidates.pop(0)
            job.attempt += 1
            job.status = "processing"
            store.save_with_task(job, "reroll", candidate, expected)
            kind = "reroll"
    else:
        raise ValueError("phase must be people, compose or reroll")
    result = handler({"input": {"job_id": JOB_ID, "attempt": job.attempt, "kind": kind,
                                "start_before": (now + timedelta(minutes=30)).isoformat()}})
    saved = store.get_job(JOB_ID)
    if saved.error:
        raise RuntimeError(saved.error.model_dump_json())
    result["people"] = saved.people.model_dump() if saved.people else None
    if saved.result:
        output = WORK / saved.result.image_url.lstrip("/")
        data = output.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        result.update(png_bytes=len(data), png_sha256=hashlib.sha256(data).hexdigest(), output_path=str(output))
    (WORK / (phase + "-proof.json")).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


if __name__ == "__main__":
    import runpod
    # The reference photo has no focal EXIF; 35 mm is for this fixture only.
    os.environ["MICUT_DEFAULT_FOCAL35"] = "35"
    preflight(require_shared=False)
    runpod.serverless.start({"handler": smoke})
