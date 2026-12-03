"""Backend outbox: wake scale-to-zero GPUs and recover after backend restarts.

Only job identifiers cross the Runpod queue. Photos/results stay in Supabase.
The transaction serializes competing dispatchers; exact task claims fence an
ambiguous HTTP delivery or an old Runpod request arriving after a retry.
"""
import logging
import os
from datetime import datetime, timezone
from threading import Event, Thread

import httpx

import store
from ai_dispatch import demo_deadline
from ai_process import timeout_seconds

logger = logging.getLogger("micut.serverless")


def api(method, path, **kwargs):
    url = f"https://api.runpod.ai/v2/{os.environ['RUNPOD_ENDPOINT_ID']}/{path}"
    response = httpx.request(method, url, headers={
        "Authorization": "Bearer " + os.environ["RUNPOD_API_KEY"],
    }, timeout=15, **kwargs)
    response.raise_for_status()
    return response.json()


def reconcile_one(job_id):
    # Keep the row locked until the delivery ID is committed. Other dispatchers
    # cannot submit it and a very fast worker waits for the same commit.
    with store.atomic():
        suffix = " FOR UPDATE" if store.DATABASE_URL else ""
        rows = store.run("SELECT attempt, kind, token FROM ai_tasks WHERE job_id = ?" + suffix, (job_id,))
        if not rows:
            return
        attempt, kind, token = rows[0]
        deliveries = store.run("SELECT request_id FROM ai_deliveries WHERE job_id = ? AND attempt = ? AND kind = ?",
                               (job_id, attempt, kind))
        if deliveries:
            request_id = deliveries[0][0]
        else:
            if token:  # A legacy worker already owns this task.
                return
            until = demo_deadline()
            now = datetime.now(timezone.utc)
            if until is None or until <= now:
                store.fail_task(job_id, attempt, kind, "DEMO_CLOSED")
                return
            try:
                result = api("POST", "run", json={"input": {
                    "job_id": job_id, "attempt": attempt, "kind": kind,
                    "start_before": until.isoformat(),
                }, "policy": {"executionTimeout": (timeout_seconds() + 30) * 1000,
                              "ttl": min(86400000, int((until - now).total_seconds() * 1000)
                                         + (timeout_seconds() + 60) * 1000)}})
                request_id = result["id"]
                if not isinstance(request_id, str) or not request_id:
                    raise ValueError("Missing provider request ID")
            except (httpx.HTTPError, ValueError, KeyError):
                # Do not automatically repeat ambiguous paid requests. A late
                # delivery cannot claim the failed task; the user may retry.
                logger.warning("GPU submission failed for %s", job_id)
                store.fail_task(job_id, attempt, kind, "INTERNAL_ERROR")
                return
            store.run("INSERT INTO ai_deliveries VALUES (?, ?, ?, ?)", (job_id, attempt, kind, request_id))
            return
    # Network status checks do not hold the database transaction.
    try:
        result = api("GET", f"status/{request_id}")
        status = result["status"]
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            store.fail_task(job_id, attempt, kind)
        return
    except (httpx.HTTPError, ValueError, KeyError):
        return
    if status in ("FAILED", "TIMED_OUT", "CANCELLED", "COMPLETED"):
        if status == "COMPLETED" and (result.get("output") or {}).get("status") in ("already_handled", "demo_closed"):
            # A duplicate can finish before the original lease owner. Let the
            # original finish (or let lease recovery fence a dead worker).
            return
        # A successful handler removes its task before returning COMPLETED.
        # If the same task still exists, the provider died or rejected it.
        store.fail_task(job_id, attempt, kind)


def reconcile(job_id=None):
    try:
        store.recover_expired(timeout_seconds())
        ids = [job_id] if job_id else [row[0] for row in store.run("SELECT job_id FROM ai_tasks")]
        for current in ids:
            reconcile_one(current)
    except Exception as exc:
        logger.error("GPU dispatch check failed (%s)", type(exc).__name__)


def start_dispatcher():
    stop = Event()

    def loop():
        while not stop.is_set():
            reconcile()
            stop.wait(5)

    thread = Thread(target=loop, name="micut-serverless-dispatch", daemon=True)
    thread.start()
    return stop, thread
