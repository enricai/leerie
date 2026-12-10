"""A cut never decides whether a case names a failing line (DESIGN §8 *An
excuse needs evidence code ties to that case*; issue #1112).

A runner's failure message per case is stored cut to `_CASE_MESSAGE_MAX`
characters. A jest/vitest/pytest message puts an assertion's own message
ahead of the runner's frame, so a long custom message (a spawned command's
whole output) pushed `<file>:<N>` past the cut: the base-form row recorded
`line: null`, and the task-contradiction judge was never asked about a case
whose runner did name its line. Every reader of a case's failing line read
the cut copy.

The first test drives the real `_base_form_regressions` over a real git
repository and a real pytest (the `World` of
`tests/test_existing_behaviour_base_form.py`); the rest drive the real
report readers on each report kind's fixed format.
"""
from __future__ import annotations

import json

from tests.test_existing_behaviour_base_form import LIB, World

# A command's JSON log, as a test passes it as its assertion's message.
LOG = "\n".join(json.dumps({"level": 30, "time": i,
                            "msg": "reading the build artifacts from disk"})
                for i in range(120))

LONG = ("from lib import settle_rounds\n\n"
        "def test_cli_rounds():\n"
        f"    out = {LOG!r}\n"
        "    assert settle_rounds() == 5, out\n")


def test_a_base_form_case_with_a_long_message_keeps_its_line(leerie,
                                                             tmp_path):
    """The run changes `settle_rounds` and loosens the case pinning it; the
    case's base form fails at line 5 with the whole log as its message."""
    assert len(LOG) > leerie._CASE_MESSAGE_MAX
    w = World(leerie, tmp_path, extra={"tests/test_long.py": LONG})
    w.commit({"lib.py": LIB.replace("return 5", "return 2", 1),
              "tests/test_long.py": LONG.replace("== 5", ">= 1")})
    rec = w.check()
    rows = {r["id"]: r for r in rec["changed"]
            if r["file"] == "tests/test_long.py"}
    assert len(rows) == 1, rec["changed"]
    (row,) = rows.values()
    assert "test_cli_rounds" in row["id"]
    assert row["line"] == 5


def _jest(message: str) -> bytes:
    return json.dumps({"testResults": [{
        "name": "/tree/src/cli.test.ts", "status": "failed",
        "assertionResults": [{"fullName": "cli rounds", "status": "failed",
                              "failureMessages": [message]}]}]}).encode()


JEST = ("AssertionError: " + LOG
        + "\n    at /tree/src/cli.test.ts:203:20\n    at runTest (x.js:1:1)")


def test_a_jest_case_keeps_the_frame_past_the_cut(leerie):
    (case,) = leerie._runner_report_cases("jest-json", _jest(JEST), "/tree")
    msg = case["message"]
    assert len(JEST) > leerie._CASE_MESSAGE_MAX >= len(msg)
    assert leerie._evidence_line(JEST, "src/cli.test.ts") == 203
    assert leerie._evidence_line(msg, "src/cli.test.ts") == 203
    # The assertion leads, as the runner wrote it; the frame ends the copy.
    assert msg.startswith('AssertionError: {"level": 30, "time": 0')
    assert msg.endswith("\n/tree/src/cli.test.ts:203")


def test_the_held_out_reader_keeps_the_line_too(leerie):
    got = leerie._parse_runner_report("jest-json", _jest(JEST), "/tree")
    (msg,) = got["messages"].values()
    assert leerie._evidence_line(msg, "src/cli.test.ts") == 203


def test_a_junit_case_keeps_its_file_line_prefix(leerie):
    text = "E   AssertionError: " + LOG + "\ntests/test_cli.py:57: AssertionError"
    report = ("<testsuite><testcase classname='tests.test_cli' name='test_x' "
              "file='tests/test_cli.py'><failure message='assert'>"
              + text.replace("&", "&amp;").replace("<", "&lt;")
              + "</failure></testcase></testsuite>").encode()
    (case,) = leerie._runner_report_cases("junit", report, "/tree")
    assert len(case["message"]) <= leerie._CASE_MESSAGE_MAX
    assert leerie._evidence_line(case["message"], "tests/test_cli.py") == 57


def test_a_held_out_junit_case_with_no_file_keeps_its_line(leerie):
    """pytest's default JUnit (xunit2) names no file; the held-out reader
    never looks a class up on disk (`class_files=False`), so the frame's
    file comes from the runner's output and the case's ID is unchanged."""
    text = ("E   AssertionError: " + LOG
            + "\nlib/run.py:12: in helper\n"
            + "tests/heldout/test_cli.py:57: AssertionError")
    report = ("<testsuite><testcase classname='tests.heldout.test_cli.TestX'"
              " name='test_x'><failure message='assert'>"
              + text.replace("&", "&amp;").replace("<", "&lt;")
              + "</failure></testcase></testsuite>").encode()
    got = leerie._parse_runner_report("junit", report, "/tree")
    (cid,) = got["cases"]
    assert cid == ("tests.heldout.test_cli.TestX :: "
                   "tests.heldout.test_cli.TestX.test_x")
    msg = got["messages"][cid]
    assert len(msg) <= leerie._CASE_MESSAGE_MAX
    assert leerie._evidence_line(msg, "tests/heldout/test_cli.py") == 57
    assert msg.endswith("\ntests/heldout/test_cli.py:57")


def test_a_playwright_case_merged_across_projects_keeps_its_line(leerie):
    """The second project's failure fills a case the first passed: stored
    through the same cut."""
    def spec(status: str, error: dict | None) -> dict:
        return {"status": status,
                "results": [{"error": error}] if error else []}
    err = {"message": LOG + "\n    at /tree/e2e/a.spec.ts:31:7"}
    report = json.dumps({"config": {"rootDir": "/tree"}, "suites": [{
        "file": "e2e/a.spec.ts", "title": "e2e/a.spec.ts",
        "specs": [{"title": "loads", "file": "e2e/a.spec.ts",
                   "tests": [spec("expected", None),
                             spec("unexpected", err)]}]}]}).encode()
    (case,) = leerie._runner_report_cases("playwright-json", report, "/tree")
    assert case["status"] == "failed"
    assert len(case["message"]) <= leerie._CASE_MESSAGE_MAX
    assert leerie._evidence_line(case["message"], "e2e/a.spec.ts") == 31


def test_a_frame_in_a_one_line_blob_is_its_path_token_alone(leerie):
    blob = '{"stack":"' + "z" * 5000 + ' (/abs/src/a.test.ts:9:1)"}'
    kept = leerie._case_message(blob, "src/a.test.ts")
    assert len(kept) == leerie._CASE_MESSAGE_MAX
    assert kept.endswith("z\n/abs/src/a.test.ts:9")


def test_otherwise_the_cut_is_the_plain_cut(leerie):
    cap = leerie._CASE_MESSAGE_MAX
    short = "AssertionError: x\n    at /tree/src/a.test.ts:3:1"
    assert leerie._case_message(short, "src/a.test.ts") == short
    within = "at /tree/src/a.test.ts:3:1\n" + "y" * 6000
    assert leerie._case_message(within, "src/a.test.ts") == within[:cap]
    none = "no frame " * 900
    assert leerie._case_message(none, "src/a.test.ts") == none[:cap]
    # A frame of another file is not the case's line.
    other = "y" * 6000 + "\n    at /tree/src/other.ts:4:1"
    assert leerie._case_message(other, "src/a.test.ts") == other[:cap]
    assert leerie._case_message(other, None) == other[:cap]
