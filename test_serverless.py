"""Demo gate, outbox recovery and idempotency; no paid requests in these tests."""
import os
from datetime import datetime, timedelta, timezone
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_worker as fixture
import ai_dispatch
import serverless_dispatch as dispatcher
import serverless_handler as remote
import store
import worker
from schemas import JobResult
from errors import AppError


class ServerlessTests(unittest.TestCase):
    create = fixture.WorkerTests.create

    def setUp(self):
        fixture.WorkerTests.setUp(self)
        store.run("DELETE FROM ai_deliveries")
        self.until = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    def request(self, **overrides):
        return {"input": dict(job_id="test", attempt=1, kind="run", start_before=self.until, **overrides)}

    def test_closed_demo_rejects_all_compute_routes_without_side_effects(self):
        self.create()
        with patch.dict(os.environ, {"AI_EXECUTION_MODE": "serverless", "AI_DEMO_UNTIL": ""}):
            for path, kwargs in (("/api/v1/jobs", dict(files={"photo": ("photo.jpg", fixture.JPG)},
                    data={"w":40,"h":30,"rotation":0,"crop":'{"x":0,"y":0,"width":40,"height":30}'})),
                    ("/api/v1/jobs/test/person", dict(json={"mode":"solo"})),
                    ("/api/v1/jobs/test/retry", {})):
                result = self.client.post(path, **kwargs)
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json()["error"]["code"], "DEMO_CLOSED")
            self.assertEqual(self.client.get("/api/v1/jobs/test").status_code, 200)
        self.assertEqual(len(store.run("SELECT * FROM jobs")), 1)
        self.assertEqual(store.get_job("test").attempt, 1)

    def test_window_expiry_and_timezone_validation(self):
        with patch.dict(os.environ, {"AI_EXECUTION_MODE":"serverless", "AI_DEMO_UNTIL":self.until}):
            ai_dispatch.require_demo()
        with patch.dict(os.environ, {"AI_EXECUTION_MODE":"serverless", "AI_DEMO_UNTIL":"2000-01-01T00:00:00Z"}):
            with self.assertRaises(AppError):
                ai_dispatch.require_demo()
        with patch.dict(os.environ, {"AI_DEMO_UNTIL":"2030-01-01T10:00:00"}), self.assertRaises(ValueError):
            ai_dispatch.demo_deadline()

    def test_restart_recovers_unsent_committed_task_and_does_not_resubmit(self):
        self.create()
        with patch.dict(os.environ, {"AI_DEMO_UNTIL":self.until}), \
             patch.object(dispatcher, "api", side_effect=[{"id":"request-1"}, {"status":"IN_QUEUE"}]) as api:
            dispatcher.reconcile()
            dispatcher.reconcile()
        self.assertEqual([call.args[0] for call in api.call_args_list], ["POST", "GET"])
        payload = api.call_args_list[0].kwargs["json"]["input"]
        self.assertEqual(payload["job_id"], "test")
        self.assertNotIn("SUPABASE_KEY", payload)

    def test_competing_dispatchers_submit_only_once(self):
        self.create()
        def answer(method, *args, **kwargs):
            return {"id":"request-1"} if method == "POST" else {"status":"IN_QUEUE"}
        with patch.dict(os.environ, {"AI_DEMO_UNTIL":self.until}), \
             patch.object(dispatcher, "api", side_effect=answer) as api:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: dispatcher.reconcile(), range(4)))
        self.assertEqual(sum(call.args[0] == "POST" for call in api.call_args_list), 1)

    def test_invalid_handler_input_does_not_claim_task(self):
        self.create()
        event = self.request()
        event["input"]["job_id"] = "../../other"
        with self.assertRaises(ValueError):
            remote.handler(event)
        self.assertIsNotNone(store.claim_task("test"))

    @unittest.skipUnless(store.DATABASE_URL, "PostgreSQL row-lock integration")
    def test_warm_worker_waits_for_dispatch_commit(self):
        self.create()
        futures = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def submit(method, path, **kwargs):
                futures.append(pool.submit(remote.handler, {"input":kwargs["json"]["input"]}))
                # The provider may start its worker before returning its ID.
                fixture.time.sleep(0.2)
                return {"id":"warm-request"}
            with patch.dict(os.environ, {"AI_DEMO_UNTIL":self.until}), \
                 patch.object(dispatcher,"api",side_effect=submit), \
                 patch.object(worker,"process_task",side_effect=store.complete_task) as process:
                dispatcher.reconcile_one("test")
                self.assertEqual(futures[0].result(timeout=5)["status"], "pending")
                self.assertEqual(process.call_count, 1)

    def test_closed_window_never_submits_pending_work(self):
        self.create()
        with patch.dict(os.environ, {"AI_DEMO_UNTIL":""}), patch.object(dispatcher,"api") as api:
            dispatcher.reconcile()
        api.assert_not_called()
        self.assertEqual(store.get_job("test").error.code, "DEMO_CLOSED")

    def test_duplicate_delivery_executes_once(self):
        self.create()
        with patch.object(worker,"process_task", side_effect=store.complete_task) as process:
            remote.handler(self.request())
            self.assertEqual(remote.handler(self.request())["status"], "already_handled")
        self.assertEqual(process.call_count, 1)

    def test_old_delivery_cannot_claim_new_kind_or_attempt(self):
        job = self.create()
        store.save_with_task(job, "compose", expected=job.model_copy(deep=True))
        with patch.object(worker,"process_task") as process:
            self.assertEqual(remote.handler(self.request())["status"], "already_handled")
        process.assert_not_called()
        self.assertIsNotNone(store.claim_task("test", 1, "compose"))

    def test_expired_duplicate_does_not_cancel_active_owner(self):
        self.create()
        task = store.claim_task("test")
        event = self.request()
        event["input"]["start_before"] = "2000-01-01T00:00:00Z"
        remote.handler(event)
        self.assertTrue(store.owns_task("test", task["token"]))

    def test_provider_failure_preserves_reroll_result_and_fences_worker(self):
        job = self.create()
        job.status = "processing"
        job.result = JobResult(image_url="/results/previous.png", tags=[], card_ids=[])
        store.save_job(job)
        task = store.claim_task("test")
        store.run("INSERT INTO ai_deliveries VALUES (?, ?, ?, ?)", ("test",1,"run","request-1"))
        with patch.object(dispatcher,"api",return_value={"status":"FAILED"}):
            dispatcher.reconcile()
        self.assertEqual(store.get_job("test").status, "done")
        self.assertEqual(store.get_job("test").result.image_url,"/results/previous.png")
        self.assertFalse(store.owns_task("test", task["token"]))

    def test_ambiguous_submission_is_not_repeated_automatically(self):
        self.create()
        with patch.dict(os.environ, {"AI_DEMO_UNTIL":self.until}), \
             patch.object(dispatcher,"api",side_effect=dispatcher.httpx.ReadTimeout("timed out")) as api:
            dispatcher.reconcile()
            dispatcher.reconcile()
        self.assertEqual(api.call_count, 1)
        self.assertEqual(store.get_job("test").status,"failed")

    def test_completed_duplicate_does_not_fence_original_worker(self):
        self.create()
        task = store.claim_task("test")
        store.run("INSERT INTO ai_deliveries VALUES (?, ?, ?, ?)", ("test",1,"run","duplicate"))
        with patch.object(dispatcher,"api",return_value={"status":"COMPLETED","output":{"status":"already_handled"}}):
            dispatcher.reconcile()
        self.assertTrue(store.owns_task("test",task["token"]))


if __name__ == "__main__":
    try:
        program = unittest.main(verbosity=2, exit=False)
    finally:
        if store.DATABASE_URL:
            store.pool.close()
        else:
            store.conn.close()
        os.chdir(fixture.ROOT)
        fixture.TEMP.cleanup()
    raise SystemExit(0 if program.result.wasSuccessful() else 1)
