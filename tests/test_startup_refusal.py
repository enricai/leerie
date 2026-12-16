"""A start the CLI refused is no worker output, and a refused sign-in is read
from the CLI's typed fields (DESIGN §6 *Credential strategy*, *A start the CLI
refused is no worker output*; issue #1095).

When the CLI refuses to start a session it writes a zeroed
`error_during_execution` result: `is_error`, `num_turns == 0`, no `result`,
its message in `errors`, and a typed `startup_failure_reason`. In #1095 a host
login refresh produced six of them (`org_config_refused`, "Your Claude session
has expired"). `_is_terminal_auth_failure` read only `result`, so the relay was
never tried: each went through the 2-attempt "conform to the schema" loop and
was charged to the subtask as a worker that produced no schema-valid result.

Pinned on the real `claude_p` (only `_invoke`, the CLI process, stubbed): the
verbatim envelope is run again on the host's later login; with none it stops
the run with the CLI's own sentence after a single spawn; a refused start for
another cause raises at once, naming it, never as a schema failure. And the
telemetry tag names it.
"""
from __future__ import annotations

import asyncio

from tests.test_refused_login_waits_for_relay import (  # noqa: F401 - fixture
    HOUR_MS,
    _VALID,
    _drive,
    _login,
    _write,
    world,
)

_SENTENCE = ("Your Claude session has expired. Sign in again to continue "
             "(claude auth login).")

# Verbatim from the #1095 worker transcript, apart from the usage block.
_REFUSED_START = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "num_turns": 0,
    "duration_ms": 0,
    "total_cost_usd": 0,
    "stop_reason": None,
    "errors": [_SENTENCE],
    "startup_failure_reason": "org_config_refused",
    "result_index": 0,
}

_CWD_GONE = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "num_turns": 0,
    "errors": ["The working directory /work no longer exists."],
    "startup_failure_reason": "cwd_unavailable",
}


def test_a_refused_start_is_run_again_on_the_hosts_later_login(
        leerie, world, monkeypatch, model_time, tmp_path):
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if token == "at-launch":
            asyncio.get_running_loop().call_later(
                0.3, _write, world["host"], renewed)
            return dict(_REFUSED_START)
        return dict(_VALID)

    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert exc is None, f"the run stopped: {exc!r}"
    # One refusal, then the worker on the later login — no schema re-prompt
    # on the dead login in between.
    assert seen == ["at-launch", "at-renewed"]
    assert result == {"categories": ["feature-implementation"]}


def test_a_refused_start_with_no_later_login_pauses_with_the_clis_sentence(
        leerie, world, monkeypatch, model_time, tmp_path):
    monkeypatch.delenv(leerie.LOGIN_RELAY_EVERY_ENV)
    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path,
        lambda n, t, c: dict(_REFUSED_START))
    assert isinstance(exc, leerie.TerminalAuthFailure), repr(exc)
    assert exc.raw_message == _SENTENCE
    # Spawned once: on main it was spawned twice and raised a schema
    # WorkerError ("worker failed schema-valid output twice").
    assert seen == ["at-launch"]


def test_a_refused_start_for_another_cause_raises_at_once_naming_it(
        leerie, world, monkeypatch, model_time, tmp_path):
    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path,
        lambda n, t, c: dict(_CWD_GONE))
    assert type(exc) is leerie.WorkerError, repr(exc)
    assert str(exc) == ("claude refused to start the session "
                        "(cwd_unavailable): The working directory /work no "
                        "longer exists.")
    assert seen == ["at-launch"]


def test_telemetry_names_a_refused_start(leerie):
    kind = leerie._classify_failure_kind
    assert kind(dict(_REFUSED_START), False) == "startup:auth"
    assert kind(dict(_CWD_GONE), False) == "startup:cwd_unavailable"
    # A producer older than the typed field: errors, no result, no turns.
    older = {"type": "result", "subtype": "error_during_execution",
             "is_error": True, "num_turns": 0,
             "errors": ["something went wrong before the session"]}
    assert kind(older, False) == "startup:unknown"
    # A session that ran is no refused start, though it has no `result`.
    ran = {**older, "num_turns": 7, "subtype": "error_max_turns"}
    assert kind(ran, False) == "api_error"
    # leerie's own synthetic envelope is never the CLI's refusal.
    synthetic = {**older, "_leerie_synthetic": "no_result_event"}
    assert kind(synthetic, False) == "api_error"


def test_the_refused_login_is_read_from_the_typed_cause_not_only_the_text(
        leerie):
    """The typed cause decides even when the message is one no marker
    knows; the message is still read from `errors` when `result` is absent."""
    unworded = {**_REFUSED_START, "errors": ["Sign-in needed."]}
    assert leerie._is_terminal_auth_failure(unworded) is True
    other = {**_CWD_GONE}
    assert leerie._is_terminal_auth_failure(other) is False
    older = {"type": "result", "is_error": True, "num_turns": 0,
             "errors": [_SENTENCE]}
    assert leerie._is_terminal_auth_failure(older) is True
