import base64
import hashlib
import hmac
import json
import time

AUDIENCE = "runner"


class Rejected(Exception):
    pass


def sign(claims, key):
    body = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True).encode())
    return f"{body.decode()}.{_mac(body, key)}"


def verify(token, key, expected):
    body, _, mac = token.partition(".")
    if not hmac.compare_digest(mac.encode(), _mac(body.encode(), key).encode()):
        raise Rejected("signature")
    claims = json.loads(base64.urlsafe_b64decode(body))
    if claims.get("expires_at", 0) <= time.time():
        raise Rejected("expired")
    for name, value in expected.items():
        if claims.get(name) != value:
            raise Rejected(name)
    return claims


def _mac(body, key):
    return hmac.new(key, body, hashlib.sha256).hexdigest()
