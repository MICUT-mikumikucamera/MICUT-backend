"""Temporary deployment harness: real handler/AI, isolated SQLite and local files.

Enable only with MICUT_DEPLOYMENT_CHECK=1 for the deployment test. It does not
exercise production PostgreSQL/Supabase. The production handler has no test action.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

if os.environ.get("MICUT_DEPLOYMENT_CHECK") != "1":
    raise RuntimeError("Deployment harness is disabled")
if any(os.environ.get(name) for name in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY")):
    raise RuntimeError("Never run the harness against production services")

ROOT = Path(__file__).resolve().parent.parent
WORK = Path("/runpod-volume/micut/serverless-check-v2-2bd6c27")
WORK.mkdir(exist_ok=True)
shutil.copytree(ROOT / "contracts", WORK / "contracts", dirs_exist_ok=True)
os.chdir(WORK)

import files
import fake_ai
import store
from schemas import Capture, Job, Person
from serverless_handler import handler
from worker import preflight

JOB_ID = "serverless-smoke-v2-2bd6c27"

# Preserve the real pipeline's metadata/log before the backend removes its temp
# directory. This only records evidence; inference and its return value are intact.
_run_ai = fake_ai.run_ai


def run_ai_with_evidence(out, *args):
    phase = "reroll" if "--candidate" in args else "compose"
    try:
        return _run_ai(out, *args)
    finally:
        for name in ("result.json", "v2.log"):
            source = out / name
            if source.is_file():
                shutil.copyfile(source, WORK / (phase + "-" + name))


fake_ai.run_ai = run_ai_with_evidence


def smoke(event):
    phase = event["input"].get("phase")
    if phase == "matte":
        # Exercise the exact rembg model used by v2 and reject CPU fallback.
        program = """
import hashlib, json
from pathlib import Path
from PIL import Image
from rembg import new_session, remove
session = new_session("u2net_human_seg")
providers = session.inner_session.get_providers()
assert "CUDAExecutionProvider" in providers, providers
mask = remove(Image.open("/runpod-volume/smoke-person.jpg").convert("RGB"), session=session, only_mask=True)
target = Path("matte-gpu.png")
mask.save(target)
data = target.read_bytes()
print(json.dumps(dict(providers=providers, png_bytes=len(data), png_sha256=hashlib.sha256(data).hexdigest())))
"""
        checked = subprocess.run([os.environ["MICUT_PYTHON"], "-c", program],
                                 capture_output=True, text=True, timeout=120)
        if checked.returncode:
            raise RuntimeError(checked.stderr[-4000:])
        result = json.loads(checked.stdout.strip().splitlines()[-1])
        (WORK / "matte-proof.json").write_text(json.dumps(result), encoding="utf-8")
        return result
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
        raise ValueError("phase must be people, compose, reroll or matte")
    result = handler({"input": {"job_id": JOB_ID, "attempt": job.attempt, "kind": kind,
                                "start_before": (now + timedelta(minutes=30)).isoformat()}})
    saved = store.get_job(JOB_ID)
    if saved.error:
        raise RuntimeError(saved.error.model_dump_json())
    result["people"] = saved.people.model_dump() if saved.people else None
    if saved.result:
        metadata = json.loads((WORK / (phase + "-result.json")).read_text(encoding="utf-8"))
        assert metadata["engine"] == "ai-v2 (person follow)", metadata["engine"]
        assert metadata["pose"]["pose_id"].startswith("v2-cand_")
        result.update(ai_engine=metadata["engine"], pose_id=metadata["pose"]["pose_id"])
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
