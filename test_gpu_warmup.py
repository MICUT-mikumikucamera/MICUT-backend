"""Warmup admission/deduplication against the isolated test DB; no Runpod calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
import os
import unittest
from unittest.mock import patch

import test_worker as fixture
import gpu_warmup as warmup
import store


class WarmupTests(unittest.TestCase):
    def setUp(self):
        fixture.WorkerTests.setUp(self)
        store.run("DELETE FROM ai_warmup_state")
        store.run("DELETE FROM ai_deliveries")
        self.env = patch.dict(os.environ, {
            "AI_EXECUTION_MODE": "serverless",
            "AI_DEMO_UNTIL": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def post(self, identity=True):
        return self.client.post("/api/v1/ai/warmup",
            headers={"X-Device-Id": "warmup-test-device"} if identity else {})

    def expire_cooldown(self):
        store.run("UPDATE ai_warmup_state SET next_allowed_at = ?",
                  ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))

    def test_demo_off_and_missing_identity_never_submit(self):
        with patch.object(warmup, "api") as api:
            self.assertEqual(self.post(False).status_code, 401)
            with patch.dict(os.environ, AI_DEMO_UNTIL=""):
                response = self.post()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["error"]["code"], "DEMO_CLOSED")
            with patch.dict(os.environ, AI_EXECUTION_MODE="local"):
                self.assertEqual(self.post().json()["status"], "disabled")
        api.assert_not_called()
        self.assertFalse(store.run("SELECT * FROM ai_warmup_state"))

    def test_warmup_has_bounded_policy_and_no_photo_or_task_side_effects(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}) as api, \
                patch.object(fixture.files, "save") as save:
            response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"status": "warming", "request_id": "warm-1"})
        payload = api.call_args.kwargs["json"]
        self.assertEqual(set(payload["input"]), {"kind", "start_before"})
        self.assertEqual(payload["input"]["kind"], "warmup")
        self.assertFalse(payload["policy"]["lowPriority"])
        self.assertLessEqual(payload["policy"]["ttl"], 180000)
        self.assertEqual(payload["policy"]["executionTimeout"], 60000)
        save.assert_not_called()
        for table in ("jobs", "ai_tasks", "ai_deliveries", "acquisitions"):
            self.assertFalse(store.run(f"SELECT * FROM {table}"))

    def test_concurrent_clients_submit_one_request_globally(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}) as api:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: warmup.prepare(), range(8)))
        self.assertEqual(api.call_count, 1)
        self.assertTrue(all(r["status"] == "warming" for r in results))

    def test_expiring_demo_does_not_submit_a_too_short_ttl(self):
        with patch.dict(os.environ, AI_DEMO_UNTIL=(datetime.now(timezone.utc) + timedelta(seconds=9)).isoformat()), \
                patch.object(warmup, "api") as api:
            self.assertEqual(self.post().json()["status"], "unavailable")
        api.assert_not_called()

    def test_cooldown_survives_module_restart(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}):
            warmup.prepare()
        importlib.reload(warmup)
        with patch.object(warmup, "api") as api:
            self.assertEqual(warmup.prepare()["request_id"], "warm-1")
        api.assert_not_called()

    def test_pending_warmup_is_not_submitted_again_after_cooldown(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}):
            warmup.prepare()
        self.expire_cooldown()
        with patch.object(warmup, "api", return_value={"status": "IN_QUEUE"}) as api:
            self.assertEqual(warmup.prepare()["request_id"], "warm-1")
        api.assert_called_once_with("GET", "status/warm-1")

    def test_real_photo_work_takes_precedence(self):
        fixture.WorkerTests.create(self)
        with patch.object(warmup, "api") as api:
            self.assertEqual(self.post().json()["status"], "busy")
        api.assert_not_called()

    def test_ambiguous_submission_is_blocked_past_the_job_ttl(self):
        with patch.object(warmup, "api", side_effect=warmup.httpx.ReadTimeout("timeout")) as api:
            self.assertEqual(warmup.prepare()["status"], "unavailable")
            self.assertEqual(warmup.prepare()["status"], "warming")
        self.assertEqual(api.call_count, 1)
        until = datetime.fromisoformat(store.run("SELECT next_allowed_at FROM ai_warmup_state")[0][0])
        self.assertGreater((until - datetime.now(timezone.utc)).total_seconds(), 180)

    def test_unknown_previous_status_never_submits_another_job(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}):
            warmup.prepare()
        self.expire_cooldown()
        with patch.object(warmup, "api", return_value={"status": "UNKNOWN"}) as api:
            self.assertEqual(warmup.prepare()["status"], "unavailable")
        self.assertEqual(api.call_count, 1)

    def test_demo_expiry_during_status_check_blocks_submission(self):
        with patch.object(warmup, "api", return_value={"id": "warm-1"}):
            warmup.prepare()
        self.expire_cooldown()
        def expired(*_args, **_kwargs):
            os.environ["AI_DEMO_UNTIL"] = "2000-01-01T00:00:00Z"
            return {"status": "COMPLETED"}
        with patch.object(warmup, "api", side_effect=expired) as api:
            self.assertEqual(self.post().status_code, 503)
        self.assertEqual(api.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
