from __future__ import annotations

import pytest
from docuparse_auth import (
    InternalTokenDecision as D,
)
from docuparse_auth import (
    check_internal_bearer,
    internal_endpoints_open_without_token,
    internal_token_mode,
)

TOKEN = "s3cr3t-token"


def _check(authorization, *, token=TOKEN, env=None, mode="enforce"):
    return check_internal_bearer(
        authorization, configured_token=token, environment=env, mode=mode
    )


def test_correct_bearer_passes():
    assert _check(f"Bearer {TOKEN}") is D.OK
    assert _check(f"bearer {TOKEN}") is D.OK


@pytest.mark.parametrize("mode", ["enforce", "warn"])
def test_wrong_bearer_is_rejected_in_any_mode(mode):
    assert _check("Bearer outro", mode=mode) is D.UNAUTHORIZED
    assert _check(f"Bearer {TOKEN}x", mode=mode) is D.UNAUTHORIZED


@pytest.mark.parametrize("header", [None, "", "Basic abc", "Bearer ", TOKEN])
def test_missing_bearer_rejected_in_enforce(header):
    assert _check(header) is D.UNAUTHORIZED


@pytest.mark.parametrize("header", [None, "", "Basic abc"])
def test_missing_bearer_tolerated_in_warn(header):
    assert _check(header, mode="warn") is D.MISSING_TOLERATED


@pytest.mark.parametrize("env", [None, "", "production", "staging"])
def test_unconfigured_token_fails_closed_outside_dev(env):
    assert _check(None, token="", env=env) is D.NOT_CONFIGURED
    assert _check(None, token="   ", env=env, mode="warn") is D.NOT_CONFIGURED


@pytest.mark.parametrize("env", ["development", "dev", "LOCAL", " test "])
def test_unconfigured_token_open_in_dev(env):
    assert _check(None, token="", env=env) is D.OK


def test_helpers():
    assert internal_endpoints_open_without_token("dev")
    assert not internal_endpoints_open_without_token(None)
    assert internal_token_mode("WARN") == "warn"
    assert internal_token_mode(None) == "enforce"
    assert internal_token_mode("qualquer") == "enforce"
