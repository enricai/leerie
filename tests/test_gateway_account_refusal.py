"""A gateway refusal of the account is a refused login, read from the CLI's
typed `api_error_type` (DESIGN §6 *A gateway refusal of the account is a
refused login*, issue #1110).

In #1110 the gateway stopped accepting the subscription mid-run. Every
`claude -p` returned an `is_error` envelope with `api_error_status: 403`,
`api_error_type: permission_error`; no status in the numeric map and no
message marker matched, so each worker spent both attempts and raised
`WorkerError("worker failed schema-valid output twice: 403")`. Callers that
read a `WorkerError` as the worker's failure (the advisory review, final
conformance) carried on, and the runs were concluded unconverged and
finalized instead of stopping resumably.

These tests drive the real `claude_p` with a stubbed `_invoke` and assert the
raised type, the attempt count and the message, plus the telemetry tag; with
the login relay staging a later login, the refused worker is run again on it.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_refused_login_waits_for_relay import (  # noqa: F401 - fixture
    HOUR_MS,
    _VALID,
    _drive as _drive_with_relay,
    _login,
    _write,
    world,
)
from tests.test_terminal_auth_routing import _FakeState


_REFUSAL_TEXT = ("Claude Code can't use your Claude subscription, usually "
                 "because a payment is past due")

# The #1110 envelope, field for field (prose trimmed).
_ACCOUNT_REFUSAL = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "num_turns": 1,
    "api_error_status": 403,
    "api_error_type": "permission_error",
    "api_error_code": "oauth_not_allowed_for_organization",
    "api_error_origin": "first_party",
    "terminal_reason": "api_error",
    "result": _REFUSAL_TEXT,
    "structured_output": None,
}


def _drive(leerie, monkeypatch, tmp_path, envelope, caps=None):
    calls = []

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          **kwargs):
        calls.append(1)
        return dict(envelope)

    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)

    async def run():
        return await leerie.claude_p(
            "do the task", "you are a fit judge", schema_key="fit_judge",
            cwd="/work", allowed_tools="Read", max_turns=60,
            autonomous=False, caps=caps or dict(leerie.DEFAULT_CAPS),
            st=_FakeState(tmp_path), model="sonnet",
            sid="gateway-account-refusal")

    try:
        asyncio.run(run())
        exc = None
    except BaseException as e:  # noqa: BLE001 - TerminalAuthFailure is a BaseException
        exc = e
    return exc, len(calls)


@pytest.mark.parametrize("error_type,status", [
    ("permission_error", 403),
    ("authentication_error", 401),
])
def test_account_refusal_stops_resumably_not_as_schema_failure(
        leerie, monkeypatch, tmp_path, error_type, status):
    envelope = {**_ACCOUNT_REFUSAL, "api_error_type": error_type,
                "api_error_status": status}
    exc, n = _drive(leerie, monkeypatch, tmp_path, envelope)
    assert type(exc) is leerie.TerminalAuthFailure, repr(exc)
    assert not isinstance(exc, leerie.WorkerError)
    # One spawn: no schema re-prompt, no backoff loop.
    assert n == 1
    assert exc.raw_message == _REFUSAL_TEXT


def test_account_refusal_is_run_again_on_the_hosts_later_login(
        leerie, world, monkeypatch, model_time, tmp_path):
    """With the relay staging a later login, the refused worker is run again
    on it and its answer returned — no schema re-prompt on the refused login
    in between."""
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if token == "at-launch":
            asyncio.get_running_loop().call_later(
                0.3, _write, world["host"], renewed)
            return dict(_ACCOUNT_REFUSAL)
        return dict(_VALID)

    result, exc, seen, _ = _drive_with_relay(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert exc is None, f"the run stopped: {exc!r}"
    assert seen == ["at-launch", "at-renewed"]
    assert result == {"categories": ["feature-implementation"]}


def test_class_not_status_decides(leerie, monkeypatch, tmp_path):
    """The same 403 with no typed class keeps today's routing: the rule reads
    the error class, never the status."""
    envelope = {k: v for k, v in _ACCOUNT_REFUSAL.items()
                if k != "api_error_type"}
    exc, n = _drive(leerie, monkeypatch, tmp_path, envelope)
    assert type(exc) is leerie.WorkerError
    assert n == 2


def test_rate_limit_class_is_not_an_account_refusal(leerie):
    for cls, status in (("rate_limit_error", 429),
                        ("overloaded_error", 529)):
        env = {**_ACCOUNT_REFUSAL, "api_error_type": cls,
               "api_error_status": status, "result": "API Error"}
        assert leerie._gateway_account_refusal(env) is False
        assert leerie._is_terminal_auth_failure(env) is False
        assert leerie._is_auth_or_quota_failure(env) is True


def test_synthetic_and_successful_envelopes_never_match(leerie):
    assert leerie._gateway_account_refusal(
        {**_ACCOUNT_REFUSAL, "_leerie_synthetic": "no_result_event"}) is False
    assert leerie._gateway_account_refusal(
        {**_ACCOUNT_REFUSAL, "is_error": False}) is False


def test_telemetry_tags_account_refusal_as_auth(leerie):
    assert leerie._classify_failure_kind(
        dict(_ACCOUNT_REFUSAL), False) == "api_error:auth"
    assert leerie._classify_failure_kind(
        {k: v for k, v in _ACCOUNT_REFUSAL.items()
         if k != "api_error_type"}, False) == "api_error"
