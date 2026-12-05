import base64
import hashlib
import re
import time

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.utils.crypto import constant_time_compare

ISSUER = "edu-platform"


def _cipher():
    key = hashlib.sha256(settings.TOTP_ENCRYPTION_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def new_secret():
    return pyotp.random_base32()


def uri(secret, email):
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER)


def encrypt(secret):
    return _cipher().encrypt(secret.encode()).decode()


def decrypt(value):
    return _cipher().decrypt(value.encode()).decode()


def match_step(secret, code):
    """Номер шага, которому соответствует код, с допуском в один шаг на расхождение часов."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        return None
    totp = pyotp.TOTP(secret)
    now = int(time.time()) // totp.interval
    for step in (now - 1, now, now + 1):
        if constant_time_compare(totp.at(step * totp.interval), code):
            return step
    return None
