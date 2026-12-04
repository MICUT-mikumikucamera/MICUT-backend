"""Short-lived, owner-bound upload receipt. No additional deployment secret."""
import base64
import hashlib
import hmac
import json
import os
import time

from errors import AppError


def signature(payload):
    return hmac.new(os.environ["SUPABASE_KEY"].encode(),
                    b"micut-direct-upload-v1:" + payload.encode(), hashlib.sha256).hexdigest()


def issue(job, size):
    data = {"job": job.model_dump(mode="json"), "size": size, "expires": int(time.time()) + 900}
    payload = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
    return payload + "." + signature(payload)


def verify(ticket, owner_id):
    try:
        payload, mac = ticket.split(".")
        if not hmac.compare_digest(signature(payload), mac):
            raise ValueError()
        data = json.loads(base64.b64decode(payload, altchars=b"-_", validate=True))
        if data["expires"] < time.time() or data["job"]["device_id"] != owner_id:
            raise ValueError()
        return data
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise AppError("INVALID_REQUEST") from None
