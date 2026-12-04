"""User-triggered, globally deduplicated warmup. Never creates photo tasks."""
import logging
from datetime import datetime, timedelta, timezone
import uuid

import httpx

import store
from ai_dispatch import demo_deadline, require_demo
from serverless_dispatch import api

logger = logging.getLogger("micut.warmup")
COOLDOWN_SECONDS = 60
TTL_SECONDS = 180


def reserve(now):
    with store.atomic():
        if store.run("SELECT 1 FROM ai_tasks LIMIT 1"):
            return {"status": "busy"}
        store.run("INSERT INTO ai_warmup_state VALUES ('gpu', NULL, ?, NULL) ON CONFLICT DO NOTHING",
                  (now.isoformat(),))
        suffix = " FOR UPDATE" if store.DATABASE_URL else ""
        request_id, next_allowed = store.run(
            "SELECT request_id, next_allowed_at FROM ai_warmup_state WHERE name = 'gpu'" + suffix)[0]
        if datetime.fromisoformat(next_allowed) > now:
            return {"status": "warming", **({"request_id": request_id} if request_id else {})}
        lease = uuid.uuid4().hex
        # Survives a Render restart or an ambiguous provider timeout. Do not
        # submit again until the preceding request's entire TTL has elapsed.
        store.run("UPDATE ai_warmup_state SET lease = ?, next_allowed_at = ? WHERE name = 'gpu'",
                  (lease, (now + timedelta(seconds=TTL_SECONDS + 30)).isoformat()))
        return {"lease": lease, "request_id": request_id}


def finish(lease, request_id):
    store.run("UPDATE ai_warmup_state SET lease = NULL, request_id = ?, next_allowed_at = ? "
              "WHERE name = 'gpu' AND lease = ?",
              (request_id, (datetime.now(timezone.utc) + timedelta(seconds=COOLDOWN_SECONDS)).isoformat(), lease))


def prepare():
    require_demo()
    reservation = reserve(datetime.now(timezone.utc))
    if "lease" not in reservation:
        return reservation
    lease, previous = reservation["lease"], reservation["request_id"]
    try:
        if previous:
            try:
                result = api("GET", f"status/{previous}")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
            else:
                if result.get("status") in ("IN_QUEUE", "IN_PROGRESS"):
                    finish(lease, previous)
                    return {"status": "warming", "request_id": previous}
                if result.get("status") not in ("COMPLETED", "FAILED", "TIMED_OUT", "CANCELLED"):
                    return {"status": "unavailable"}
        # A photo may have arrived while we checked the previous warmup.
        if store.run("SELECT 1 FROM ai_tasks LIMIT 1"):
            finish(lease, previous)
            return {"status": "busy"}
        require_demo()
        now = datetime.now(timezone.utc)
        until = min(demo_deadline(), now + timedelta(seconds=TTL_SECONDS))
        ttl = int((until - now).total_seconds() * 1000)
        # Runpod rejects TTLs below ten seconds. Do not wake a GPU for a demo
        # that is already ending.
        if ttl < 10000:
            return {"status": "unavailable"}
        result = api("POST", "run", json={
            "input": {"kind": "warmup", "start_before": until.isoformat()},
            # lowPriority=True never scales workers up, so it cannot wake a
            # scale-to-zero endpoint. Existing photo work is checked above.
            "policy": {"executionTimeout": 60000, "ttl": ttl, "lowPriority": False},
        })
        request_id = result["id"]
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("Missing provider request ID")
        finish(lease, request_id)
        return {"status": "warming", "request_id": request_id}
    except (httpx.HTTPError, ValueError, KeyError):
        # No automatic retry: the request may already have reached Runpod.
        logger.warning("GPU warmup was not confirmed")
        return {"status": "unavailable"}
