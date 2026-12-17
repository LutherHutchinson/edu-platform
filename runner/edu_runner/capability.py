import base64
import binascii
import hashlib
import hmac
import json
import time

AUDIENCE = "runner"
ADMIN_AUDIENCE = "runner-admin"


class Rejected(Exception):
    pass


def sign(claims, key):
    body = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True).encode())
    return f"{body.decode()}.{_mac(body, key)}"


def verify(token, key, audience=AUDIENCE):
    """Подпись проверяется до разбора тела; причина отказа наружу не уходит."""
    body, _, mac = token.partition(".")
    if not hmac.compare_digest(mac.encode(), _mac(body.encode(), key).encode()):
        raise Rejected
    try:
        claims = json.loads(base64.urlsafe_b64decode(body))
    except (binascii.Error, ValueError) as err:
        raise Rejected from err
    if claims.get("aud") != audience or claims.get("expires_at", 0) <= time.time():
        raise Rejected
    return claims


def _mac(body, key):
    return hmac.new(key, body, hashlib.sha256).hexdigest()
