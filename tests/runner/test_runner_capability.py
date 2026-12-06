import time

import pytest

from edu_runner.capability import AUDIENCE, Rejected, sign, verify

KEY = b"k" * 32
CLAIMS = {"aud": AUDIENCE, "execution_id": "e1", "db_name": "env_0123456789abcdef", "generation": 1}


def token(**over):
    return sign({**CLAIMS, "expires_at": time.time() + 30, **over}, KEY)


def test_valid_token_returns_claims():
    claims = verify(token(), KEY)

    assert claims["db_name"] == CLAIMS["db_name"]
    assert claims["generation"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        lambda: token(expires_at=time.time() - 1),
        lambda: token(aud="other"),
        lambda: sign({**CLAIMS}, KEY),
        lambda: sign({**CLAIMS, "expires_at": time.time() + 30}, b"x" * 32),
        lambda: token()[:-2] + "00",
        lambda: "",
        lambda: "no-dot",
        lambda: "!!!.abc",
    ],
)
def test_bad_tokens_are_rejected(bad):
    with pytest.raises(Rejected):
        verify(bad(), KEY)


def test_tampered_claims_are_rejected():
    body, _, mac = token().partition(".")
    other = token(generation=2).partition(".")[0]

    with pytest.raises(Rejected):
        verify(f"{other}.{mac}", KEY)
    assert body != other
