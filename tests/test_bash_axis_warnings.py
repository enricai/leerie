"""Tests for the Fix C helpers in `_run_conformance_phase` /
`_run_final_conformance` — `_iter_log_tool_use` and
`_count_orphaned_bg_axis`.

These helpers parse the per-worker JSONL log (the same one the
orchestrator already writes to `<run-dir>/logs/transcripts/<sid>.log`) and
surface an advisory warning when the conformer worker fired a fresh
test/build command in response to a Bash-tool auto-backgrounded prior
one (the retry-instead-of-recover antipattern Fix A is designed to
prevent — see conformer.md §4). A whole build or lint run is not warned
about: it is denied before it runs (`_whole_axis_hit`;
tests/test_conformer_whole_axis_deny.py).

The helpers are advisory: a parsing failure on a single log line must
not break the run, so the tests cover malformed-line tolerance
explicitly.
"""
from __future__ import annotations

import json
import re

from tests.conftest import register_worker_transcript


def _write_log(path, events):
    """Write `events` as one-per-line JSONL. Each `event` is a dict that
    represents the `body` portion of a leerie per-worker log line — the
    helpers ignore the timestamp prefix lines the orchestrator writes
    above each body, so the test fixtures can be body-only."""
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    register_worker_transcript(path)


def _bash_event(tid, cmd, timeout=None):
    inp = {"command": cmd}
    if timeout is not None:
        inp["timeout"] = timeout
    return {"message": {"content": [
        {"type": "tool_use", "id": tid, "name": "Bash", "input": inp}
    ]}}


def _bash_output_event(tid, shell_id):
    return {"message": {"content": [
        {"type": "tool_use", "id": tid, "name": "BashOutput",
         "input": {"shell_id": shell_id}}
    ]}}


def _read_event(tid, file_path):
    return {"message": {"content": [
        {"type": "tool_use", "id": tid, "name": "Read",
         "input": {"file_path": file_path}}
    ]}}


def _result_event(tid, text):
    return {"message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text}
    ]}}


def _bash_commands(leerie, log):
    return [inp.get("command") for kind, inp, _r in
            leerie._iter_log_tool_use(log) if kind == "Bash"]


def _bg_text(bg_id):
    return (f"Command running in background with ID: {bg_id}. Output is "
            f"being written to: /tmp/leerie-test/{bg_id}.output")


def test_iter_log_tool_use_skips_non_dict_message(leerie, tmp_path):
    """A top-level event whose `message` is a string, not a dict, must
    not crash the tolerant two-pass scan."""
    log = tmp_path / "w.log"
    log.write_text(
        json.dumps({"message": "not a dict"}) + "\n"
        + json.dumps(_bash_event("a", "npm test")) + "\n")
    register_worker_transcript(log)
    assert _bash_commands(leerie, log) == ["npm test"]


def test_iter_log_tool_use_skips_non_list_content(leerie, tmp_path):
    """A `message.content` that isn't a list (e.g. a bare string) must
    not crash the tolerant scan."""
    log = tmp_path / "w.log"
    log.write_text(
        json.dumps({"message": {"content": "not a list"}}) + "\n"
        + json.dumps(_bash_event("a", "npm test")) + "\n")
    register_worker_transcript(log)
    assert _bash_commands(leerie, log) == ["npm test"]


def test_iter_log_tool_use_skips_non_dict_content_block(leerie, tmp_path):
    """A `content` list containing a non-dict entry alongside a real
    `tool_use` block must not crash the tolerant scan."""
    log = tmp_path / "w.log"
    log.write_text(json.dumps({"message": {"content": [
        "not a dict",
        {"type": "tool_use", "id": "a", "name": "Bash",
         "input": {"command": "npm test"}},
    ]}}) + "\n")
    register_worker_transcript(log)
    assert _bash_commands(leerie, log) == ["npm test"]


def test_iter_log_tool_use_joins_list_shaped_tool_result_content(leerie, tmp_path):
    """A `tool_result.content` shaped as a list of content blocks (rather
    than a bare string) is joined into one text, and orphan detection
    still finds the auto-background marker inside it."""
    log = tmp_path / "w.log"
    log.write_text(
        json.dumps(_bash_event("a", "npm test")) + "\n"
        + json.dumps({"message": {"content": [{
            "type": "tool_result", "tool_use_id": "a",
            "content": [
                {"type": "text", "text": _bg_text("b44wb370b")},
                "trailing raw string",
            ],
        }]}}) + "\n"
        + json.dumps(_bash_event("b", "npm test")) + "\n")
    register_worker_transcript(log)
    orphans = leerie._count_orphaned_bg_axis(log, leerie._BLT_AXIS_RES["test"])
    assert orphans == ["b44wb370b"]


# ---------------------------------------------------------------------------
# _count_orphaned_bg_axis
# ---------------------------------------------------------------------------

def test_orphan_when_bg_followed_by_another_same_axis_bash(leerie, tmp_path):
    """The pattern from the failing run: `npm test` auto-backgrounds,
    next Bash is another `pnpm test`. The bash_id of the orphaned bg
    job must be returned."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b44wb370b")),
        _bash_event("b", "pnpm test 2>&1"),  # retry
        _result_event("b", _bg_text("bzzwqb0b3")),
    ])
    orphans = leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"])
    assert orphans == ["b44wb370b"]


def test_not_orphan_when_polled_via_bashoutput(leerie, tmp_path):
    """Recovery path 1: model calls `BashOutput shell_id=<id>` after
    the auto-background. No orphan."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b44wb370b")),
        _bash_output_event("p1", "b44wb370b"),
        _result_event("p1", "<status>completed</status>"),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


def test_not_orphan_when_temp_file_read(leerie, tmp_path):
    """Recovery path 2 (the most common in the failing run telemetry —
    ~33% of recoveries): model uses `Read file_path=<tmp>/<bg_id>.output`
    to retrieve the result. No orphan."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b44wb370b")),
        _read_event("r1", "/tmp/leerie-test/b44wb370b.output"),
        _result_event("r1", "Tests passed"),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


def test_foreground_command_is_never_orphan(leerie, tmp_path):
    """A test command that ran in-band (no `Command running in
    background` result) cannot be an orphan."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1", timeout=600000),
        _result_event("a", "Tests: 100 passed, 0 failed"),
        _bash_event("b", "npm test 2>&1"),  # second test, also fg
        _result_event("b", "Tests: 100 passed, 0 failed"),
    ])
    # Two test invocations but neither backgrounded — no orphans
    # (the *count* helper would flag this case as a multi-invocation
    # warning; the *orphan* helper does not).
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


def test_bg_id_extraction_regex(leerie):
    """The bash_id extraction depends on the exact tool wording. If
    Claude Code changes the message, the helper silently underreports,
    so the wording is anchored by this test."""
    text = ("Command running in background with ID: b44wb370b. Output is "
            "being written to: /tmp/foo.output")
    m = leerie._BG_ID_RE.search(text)
    assert m is not None
    assert m.group(1) == "b44wb370b"


def test_not_orphan_when_killed_via_killbash(leerie, tmp_path):
    """Recovery path: model calls `KillBash shell_id=<id>` after the
    auto-background — a clean termination, not an orphan."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test"),
        _result_event("a", _bg_text("b44wb370b")),
        {"message": {"content": [
            {"type": "tool_use", "id": "b", "name": "KillBash",
             "input": {"shell_id": "b44wb370b"}}
        ]}},
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


def test_unrelated_read_between_bg_and_recovery_keeps_scanning(leerie, tmp_path):
    """A `Read` of a file that isn't this bg job's temp output (e.g. the
    model reads an unrelated source file) must not count as recovery —
    the scan keeps looking for the real recovery or the retry."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test"),
        _result_event("a", _bg_text("b44wb370b")),
        _read_event("b", "src/unrelated.ts"),
        _bash_event("c", "npm test"),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == ["b44wb370b"]


def test_unrelated_bash_with_no_bg_id_mention_keeps_scanning(leerie, tmp_path):
    """A Bash invocation that neither matches the axis nor mentions the
    bg_id (e.g. `git log`) must be skipped over — recovery or retry may
    still come later in the log."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test"),
        _result_event("a", _bg_text("b44wb370b")),
        _bash_event("b", "git log --oneline -5"),
        _bash_event("c", "npm test"),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == ["b44wb370b"]


def test_unrelated_bash_between_bg_and_recovery_doesnt_break_recovery(
        leerie, tmp_path):
    """Realistic shape: model fires test, sees bg, runs `cat` on the
    tmp file to inspect, then either retries or moves on. A `cat
    /tmp/.../<bg_id>.output` between the bg and a subsequent test
    invocation should count as recovery (shell-inspected the bg
    job output), not orphan."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b44wb370b")),
        _bash_event("b", "cat /tmp/leerie-test/b44wb370b.output"),
        _result_event("b", "Tests passed"),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


# ---------------------------------------------------------------------------
# _emit_bash_axis_warnings — the warning shapes
# ---------------------------------------------------------------------------

def test_emit_no_warnings_on_well_behaved_round(leerie, tmp_path):
    """A well-behaved round is now one where the conformer ran only TARGETED
    commands.

    The premise changed with the handover (DESIGN §9): the orchestrator
    measures the axes and supplies `BLT_RESULTS:`, so a bare `npm test` is a
    violation rather than the once-per-round allowance it used to be. Targeted
    falsifiers are the encouraged primary mode and must stay silent — this is
    the control that stops the retuned threshold from firing on every
    legitimate command.
    """
    log = tmp_path / "w-conformer.log"
    _write_log(log, [
        _bash_event("a", "npm test src/a.test.ts 2>&1", timeout=600000),
        _result_event("a", "Tests passed"),
    ])
    warnings: list[str] = []
    leerie._emit_bash_axis_warnings(log, "conformer round 0", warnings)
    assert warnings == []


def test_emit_does_not_report_a_whole_axis_call(leerie, tmp_path):
    """A whole build/lint/test call is not a warning: it is denied before it
    runs, and a denied call stays in the transcript as a Bash call whose
    result is the hook's refusal — counting calls would report the refused
    attempt as a run (DESIGN §9 *A conformer cannot re-run a whole axis, and
    code enforces it*)."""
    log = tmp_path / "w-conformer.log"
    _write_log(log, [
        _bash_event("a", "pnpm run lint --max-diagnostics=500 2>&1 | head"),
        _result_event("a", "PreToolUse:Bash hook error: whole lint run of "
                           "`pnpm run lint` — denied"),
        _bash_event("b", "npm test 2>&1", timeout=600000),
        _result_event("b", "Tests passed"),
    ])
    warnings: list[str] = []
    leerie._emit_bash_axis_warnings(log, "conformer round 0", warnings)
    assert warnings == []


def test_emit_warns_on_retry_after_background(leerie, tmp_path):
    log = tmp_path / "w-conformer.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("bxyz123")),
        _bash_event("b", "pnpm test 2>&1"),  # retry
        _result_event("b", _bg_text("bxyz456")),
    ])
    warnings: list[str] = []
    leerie._emit_bash_axis_warnings(log, "conformer round 0", warnings)
    assert any(
        "TEST_CMD auto-backgrounded (bash_id=bxyz123)" in w
        and "retry-instead-of-recover" in w
        and "timeout: 600000" in w
        for w in warnings), warnings


def test_emit_silently_skips_when_log_missing(leerie, tmp_path):
    """A missing log file does not raise — advisory by design."""
    warnings: list[str] = []
    leerie._emit_bash_axis_warnings(
        tmp_path / "no-such.log", "conformer round 0", warnings)
    assert warnings == []


def test_tolerates_non_dict_message_field(leerie, tmp_path):
    """A JSONL line where `message` is a non-dict value (e.g. a string
    or null) must be skipped silently. Without the isinstance(msg, dict)
    guard the helper crashed with AttributeError on `msg.get("content")`
    — breaking the docstring's malformed-line tolerance contract."""
    log = tmp_path / "w.log"
    log.write_text(
        json.dumps({"message": "this is a string, not a dict"}) + "\n"
        + json.dumps({"message": None}) + "\n"
        + json.dumps(_bash_event("a", "npm test")) + "\n"
        + json.dumps(_result_event("a", "ok")) + "\n"
    )
    register_worker_transcript(log)
    assert _bash_commands(leerie, log) == ["npm test"]


def test_bg_followed_by_end_of_log_is_not_orphan(leerie, tmp_path):
    """An auto-backgrounded TEST that the worker never recovers from
    AND never retries (the turn simply ended) is not flagged as an
    orphan-by-retry — the orphan warning targets the retry antipattern
    specifically, not abandonment."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b44wb370b")),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == []


def test_only_first_of_two_consecutive_bg_same_axis_is_orphan(
        leerie, tmp_path):
    """When two test commands both auto-background back-to-back with
    nothing between them, only the *first* is flagged as orphaned —
    the second is itself the retry that orphans the first, and isn't
    yet itself a retry of anything."""
    log = tmp_path / "w.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("b1")),
        _bash_event("b", "pnpm test 2>&1"),
        _result_event("b", _bg_text("b2")),
    ])
    assert leerie._count_orphaned_bg_axis(
        log, leerie._BLT_AXIS_RES["test"]) == ["b1"]


def test_warning_text_recommends_read_not_bashoutput(leerie, tmp_path):
    """The retry-after-backgrounded warning must recommend temp-file
    `Read` for recovery, not `BashOutput shell_id=<id>`. The conformer
    runs with `--allowedTools ACT_TOOLS`, and `ACT_TOOLS` does not
    include `BashOutput` — recommending it would tell the worker to
    call a tool it doesn't have. (Detection of BashOutput as recovery
    in `_count_orphaned_bg_axis` stays — it's forward-compatible with
    future tool-surface changes — but the recommendation does not.)"""
    log = tmp_path / "w-conformer.log"
    _write_log(log, [
        _bash_event("a", "npm test 2>&1"),
        _result_event("a", _bg_text("bxyz")),
        _bash_event("b", "pnpm test 2>&1"),
        _result_event("b", _bg_text("bxyz2")),
    ])
    warnings: list[str] = []
    leerie._emit_bash_axis_warnings(log, "conformer round 0", warnings)
    msg = next(w for w in warnings if "auto-backgrounded" in w)
    assert "Read file_path" in msg
    assert "BashOutput" not in msg
    assert "shell_id" not in msg
