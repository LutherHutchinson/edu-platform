import secrets

from django.utils.crypto import salted_hmac

# без I, L, O, U: их путают при переписывании с доски
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
LENGTH = 12


def new_code():
    value = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    return "-".join(value[i : i + 4] for i in range(0, LENGTH, 4))


def code_hash(typed):
    """Хеш введённого кода или None, если это заведомо не код."""
    if not isinstance(typed, str) or len(typed) > 100:
        return None
    value = "".join(typed.split()).replace("-", "").upper()
    if len(value) != LENGTH or not set(value) <= set(ALPHABET):
        return None
    return salted_hmac("courses.invite", value, algorithm="sha256").hexdigest()
