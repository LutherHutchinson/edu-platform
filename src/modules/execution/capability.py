import base64
import hashlib
import hmac
import json
import time

AUDIENCE = "runner"
TTL = 30


def issue(key, *, db_name, generation, execution_id=None, session_id=None, ttl=TTL):
    """Подпись по формату runner; ключ общий, поэтому совместимость держит тест против edu_runner.capability."""
    claims = {"aud": AUDIENCE, "db_name": db_name, "generation": generation, "expires_at": time.time() + ttl}
    if execution_id:
        claims["execution_id"] = execution_id
    if session_id:
        claims["session_id"] = session_id
    body = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True).encode())
    return f"{body.decode()}.{hmac.new(key, body, hashlib.sha256).hexdigest()}"
