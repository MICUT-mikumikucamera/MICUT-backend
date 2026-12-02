"""Durable queue integration tests, isolated from deployed DB/storage and GPUs."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
test_database = os.environ.get("MICUT_TEST_DATABASE_URL")
for key in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_KEY", "AI_EXECUTION_MODE"):
    os.environ.pop(key, None)
if test_database:
    from psycopg.conninfo import conninfo_to_dict
    config = conninfo_to_dict(test_database)
    if config.get("host") not in ("localhost", "127.0.0.1", "::1") or not config.get("dbname", "").startswith("micut_test_"):
        raise RuntimeError("PostgreSQL tests require a local disposable micut_test_* database")
    os.environ["DATABASE_URL"] = test_database
TEMP = tempfile.TemporaryDirectory()
os.chdir(TEMP.name)
shutil.copytree(ROOT / "contracts", "contracts")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from PIL import Image
import ai_dispatch
import ai_process
import fake_ai
import files
import store
import worker
from main import app
from schemas import Capture, Job, JobError, JobResult, People

buffer = io.BytesIO()
Image.new("RGB", (40, 30)).save(buffer, "JPEG")
JPG = buffer.getvalue()
PNG = (ROOT / "samples/cafe-composite.png").read_bytes()


def pipeline(photo, out, person):
    assert photo.read_bytes() == JPG
    image = out / "composite/composite_depth.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG)
    (out / "result.json").write_text(json.dumps({"tags": ["indoor"], "card_id": "kiss",
        "retry": {"remaining_candidates": ["D01_0", "A5_0"]}}), encoding="utf-8")


class WorkerTests(unittest.TestCase):
    def setUp(self):
        for table in ("jobs", "ai_tasks", "acquisitions"):
            store.run(f"DELETE FROM {table}")
        self.client = TestClient(app)

    def create(self):
        now = datetime.now(timezone.utc)
        job = Job(job_id="test", photo="/uploads/test.jpg",
                  capture=Capture(w=40, h=30, rotation=0, fx=None), status="pending",
                  attempt=1, result=None, error=None, created_at=now, updated_at=now)
        files.save("uploads", "test.jpg", JPG)
        store.save_with_task(job, "run")
        return job

    def submit(self):
        with patch.object(ai_dispatch, "validate_mode", return_value="worker"):
            result = self.client.post("/api/v1/jobs",
                files={"photo": ("photo.jpg", JPG, "image/jpeg")},
                data={"w": 40, "h": 30, "rotation": 0,
                      "crop": '{"x":0,"y":0,"width":40,"height":30}'})
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json()["status"], "pending")
        return result.json()["job_id"]

    def test_upload_people_selection_compose_and_reroll(self):
        job_id = self.submit()
        with patch.object(fake_ai, "detect_people", return_value=People.model_validate(fake_ai.FAKE_PEOPLE)):
            self.assertTrue(worker.run_once())
        self.assertEqual(store.get_job(job_id).status, "awaiting_person")
        with patch.object(ai_dispatch, "validate_mode", return_value="worker"):
            selected = self.client.post(f"/api/v1/jobs/{job_id}/person", json={"mode": "human", "person_id": "p0"})
        self.assertEqual(selected.status_code, 200)
        with patch.object(fake_ai, "run_pipeline", pipeline):
            worker.run_once()
        result = self.client.get(f"/api/v1/jobs/{job_id}").json()
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["result"]["tags"], ["indoor"])
        self.assertEqual(result["result"]["card_ids"], ["kiss"])
        self.assertEqual(self.client.get(result["result"]["image_url"]).content, PNG)
        with patch.object(ai_dispatch, "validate_mode", return_value="worker"):
            retried = self.client.post(f"/api/v1/jobs/{job_id}/retry")
        self.assertEqual(retried.json()["attempt"], 2)
        with patch.object(fake_ai, "run_retry", side_effect=lambda photo, out, candidate: pipeline(photo, out, None)) as retry:
            worker.run_once()
        self.assertEqual(retry.call_args.args[2], "D01_0")
        self.assertEqual(store.get_job(job_id).status, "done")

    def test_no_person_goes_directly_to_composition(self):
        job_id = self.submit()
        with patch.object(fake_ai, "detect_people", return_value=People(status="no_person", people=[])), \
             patch.object(fake_ai, "run_pipeline", pipeline):
            worker.run_once()
        self.assertEqual(store.get_job(job_id).status, "done")

    def test_concurrent_workers_claim_once(self):
        self.create()
        with ThreadPoolExecutor(max_workers=8) as executor:
            claims = list(executor.map(lambda _: store.claim_task(), range(8)))
        self.assertEqual(sum(task is not None for task in claims), 1)

    def test_separate_process_can_claim_committed_task(self):
        self.create()
        child = subprocess.run([sys.executable, "-c",
            "import store; task=store.claim_task(); assert task; print(task['job_id'])"],
            env=dict(os.environ, PYTHONPATH=str(ROOT)), check=True, capture_output=True, text=True)
        self.assertEqual(child.stdout.strip(), "test")
        self.assertIsNone(store.claim_task())

    def test_queue_insert_failure_rolls_back_job(self):
        job = self.create()
        old = job.model_copy(deep=True)
        job.attempt = 2
        original = store.run
        def broken(sql, params=()):
            if sql.startswith("INSERT INTO ai_tasks"):
                raise RuntimeError("simulated queue failure")
            return original(sql, params)
        with patch.object(store, "run", side_effect=broken), self.assertRaises(RuntimeError):
            store.save_with_task(job, "run", expected=old)
        self.assertEqual(store.get_job("test").attempt, 1)

    def test_expired_worker_failure_and_late_result_fencing(self):
        self.create()
        task = store.claim_task()
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        store.run("UPDATE ai_tasks SET started_at = ?", (old,))
        self.assertEqual(store.recover_expired(900), 1)
        self.assertEqual(store.get_job("test").error.code, "AI_TIMEOUT")
        context = ai_process.task_context.set(task)
        try:
            fake_ai.finish("test", 1, None, JobResult(image_url="/results/late.png", tags=[], card_ids=[]), "kiss")
        finally:
            ai_process.task_context.reset(context)
        self.assertEqual(store.get_job("test").status, "failed")
        self.assertEqual(store.run("SELECT * FROM acquisitions"), [])

    def test_expired_reroll_keeps_previous_result(self):
        job = self.create()
        job.status = "processing"
        job.result = JobResult(image_url="/results/previous.png", tags=[], card_ids=[])
        store.save_job(job)
        store.claim_task()
        store.run("UPDATE ai_tasks SET started_at = ?", ((datetime.now(timezone.utc)-timedelta(hours=1)).isoformat(),))
        store.recover_expired(900)
        result = store.get_job("test")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.result.image_url, "/results/previous.png")

    def test_real_subprocess_timeout(self):
        start = time.monotonic()
        with patch.dict(os.environ, {"AI_TIMEOUT_SECONDS": "1"}):
            with self.assertRaises(subprocess.TimeoutExpired):
                ai_process.execute([sys.executable, "-c", "import time; time.sleep(60)"])
        self.assertLess(time.monotonic() - start, 10)

    def test_people_stage_reads_real_runner_output(self):
        output = json.dumps(fake_ai.FAKE_PEOPLE)
        result = subprocess.CompletedProcess([], 0, "people\n" + output, "")
        with patch.dict(os.environ, {"MICUT_RUN_SCRIPT": "run.py", "MICUT_PYTHON": "geo-python"}), \
             patch.object(fake_ai, "execute_process", return_value=result) as execute:
            people = fake_ai.detect_people(JPG)
        self.assertEqual(people.recommended_person_id, "p0")
        self.assertIn("--stage", execute.call_args.args[0])
        self.assertEqual(execute.call_args.args[0][0], "geo-python")

    def test_composition_passes_job_id_and_selected_person(self):
        token = ai_process.task_context.set(dict(job_id="job-123"))
        try:
            with patch.object(fake_ai, "run_ai", return_value=None) as run:
                from schemas import Person
                fake_ai.run_pipeline(Path("photo.jpg"), Path("out"), Person(mode="human", person_id="p2"))
            self.assertIn("job-123", run.call_args.args)
            self.assertIn("p2", run.call_args.args)
        finally:
            ai_process.task_context.reset(token)

    def test_worker_mode_requires_shared_storage(self):
        with patch.dict(os.environ, {"AI_EXECUTION_MODE": "worker"}), self.assertRaises(RuntimeError):
            ai_dispatch.validate_mode()


if __name__ == "__main__":
    try:
        program = unittest.main(exit=False, verbosity=2)
        success = program.result.wasSuccessful()
    finally:
        if store.DATABASE_URL:
            store.pool.close()
        else:
            store.conn.close()
        os.chdir(ROOT)
        TEMP.cleanup()
    sys.exit(0 if success else 1)
