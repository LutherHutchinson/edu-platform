import math
import re

from modules.audit.exceptions import ValidationError

# ищутся в склеенном ключе, поэтому ловят new_password, accessToken, api-key
FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "totp",
    "apikey",
    "privatekey",
    "sessionkey",
    "cookie",
    "credential",
    "authorization",
    "solution",
    "answer",
    "sessionid",
    "passphrase",
    "jwt",
    "recoverycode",
    "пароль",
    "секрет",
    "токен",
)
# короткие только целым словом, иначе footprint содержит otp
WORDS = {"pass", "pwd", "otp", "sql"}


def check_text(name, value, limit=None):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} is required")
    if limit and len(value) > limit:
        raise ValidationError(f"{name} is longer than {limit}")
    if "\x00" in value:
        raise ValidationError(f"{name} contains a null character")


def is_secret(key):
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[А-ЯЁ]+(?![а-яё])|[А-ЯЁ]?[а-яё]+", key)]
    joined = "".join(words)
    return bool(WORDS & set(words)) or any(f in joined for f in FRAGMENTS)


def check_data(value, path="data"):
    """Только JSON-значения; секреты и тексты решений отсекаются по именам ключей."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or "\x00" in key:
                raise ValidationError(f"{path} has an invalid key")
            if is_secret(key):
                raise ValidationError(f"{path}.{key} is not allowed in audit")
            check_data(item, f"{path}.{key}")
    elif isinstance(value, list | tuple):
        for item in value:
            check_data(item, path)
    elif isinstance(value, str):
        if "\x00" in value:
            raise ValidationError(f"{path} contains a null character")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError(f"{path} is not a finite number")
    elif value is not None and not isinstance(value, int):
        raise ValidationError(f"{path} is not a JSON value")
