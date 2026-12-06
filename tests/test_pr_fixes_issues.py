"""The PR closes the issues its task says it fixes (DESIGN §6 *The PR closes
the issues its task says it fixes*; enricai/leerie#759).

Which issue a task asks to fix is the classifier's typed `fixes_issues`
field; `phase_classify` keeps an entry only when its reference is the task's
own (`_fixes_issues`), and the end-state section — appended on every PR
composition path — renders one closing line per kept issue
(`_pr_fixes_issue_lines`). Driven through the real `phase_classify` (only
`claude_p` stubbed) and the real renderers.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import HAS_JSONSCHEMA

TASK = ("Fix the issue reported in enricai/widgets#933. The same symptom was "
        "discussed in #12, which is background only. Also fixes "
        "https://github.com/enricai/gears/issues/41 and #7. See #71 and "
        "enricai/widgets-x#5.")


def _issue(ref, number, repository=None):
    return {"reference": ref, "repository": repository, "number": number}


def _classify(leerie, tmp_path, monkeypatch, fixes):
    from tests.stub_helpers import _d1_covered
    from tests.test_phase_classify_satisfied_or_preserve import (
        EFFORTS, MODELS, _caps, _minimal_state)
    st = _minimal_state(leerie, tmp_path)
    extra = {} if fixes is None else {"fixes_issues": fixes}

    async def fake_claude_p(**kwargs):
        return {**_d1_covered(), "categories": ["bug-fixing"], **extra}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie.phase_classify(TASK, st, _caps(leerie), False,
                                      MODELS, EFFORTS))
    return st


def test_phase_classify_keeps_only_the_tasks_own_references(
        leerie, tmp_path, monkeypatch):
    """Inputs disagree: three well-formed fixes are kept, each with the
    repository its reference names (none for a bare `#7`); dropped are a
    reference absent from the task, a number its reference does not hold,
    a number that is only part of the reference's digits (`#71` as 1), a
    repository the reference does not name, a repository the reference
    names only as the prefix of a longer one, a repository not `owner/name`,
    and a duplicate. The cited #12 is never kept, since the classifier did
    not list it."""
    st = _classify(leerie, tmp_path, monkeypatch, [
        _issue("enricai/widgets#933", 933, "enricai/widgets"),
        _issue("https://github.com/enricai/gears/issues/41", 41,
               "enricai/gears"),
        _issue("#7", 7),
        _issue("enricai/widgets#934", 934, "enricai/widgets"),  # not in task
        _issue("#7", 8),                                         # wrong number
        _issue("#71", 1),                                        # 1 not a run
        _issue("#7", 7, "enricai/other"),                        # repo unnamed
        _issue("enricai/widgets-x#5", 5, "enricai/widgets"),     # repo prefix
        _issue("#7", 7, "not a repo"),                           # bad repo
        _issue("enricai/widgets#933", 933, "enricai/widgets"),   # duplicate
    ])
    assert st.data["fixes_issues"] == [
        _issue("enricai/widgets#933", 933, "enricai/widgets"),
        _issue("https://github.com/enricai/gears/issues/41", 41,
               "enricai/gears"),
        _issue("#7", 7),
    ]
    section = leerie._format_pr_end_state_section(st.data)
    assert section == ("\n## Issues this PR fixes\n\n"
                       "Fixes enricai/widgets#933\n"
                       "Fixes enricai/gears#41\n"
                       "Fixes #7")
    assert "#12" not in section


@pytest.mark.parametrize("fixes", [None, []])
def test_a_task_that_names_no_issue_to_fix_renders_nothing(
        leerie, tmp_path, monkeypatch, fixes):
    st = _classify(leerie, tmp_path, monkeypatch, fixes)
    assert st.data["fixes_issues"] == []
    assert leerie._pr_fixes_issue_lines(st.data) == []
    assert "Issues this PR fixes" not in leerie._format_pr_end_state_section(
        st.data)


def test_closing_lines_follow_the_other_end_state_sections(leerie):
    """A run with something unconverged still closes the issues (the PR
    stays a draft until a person merges it); the closing section is last."""
    state = {"outcome": "unconverged", "outcome_reasons": ["ran out"],
             "subtask_status": {"st-1": "unconverged"},
             "fixes_issues": [_issue("#5", 5)]}
    section = leerie._format_pr_end_state_section(state)
    assert section.index("## Unconverged") < section.index(
        "## Issues this PR fixes")
    assert section.endswith("## Issues this PR fixes\n\nFixes #5")


def test_the_fallback_body_carries_the_closing_line(leerie):
    """`compose_pr_body`, the LLM-less fallback's canonical shape, appends
    the same end-state text; so does the bash fallback, from `pr_end_state`."""
    body = leerie.compose_pr_body(
        {"task": TASK, "fixes_issues": [
            _issue("enricai/widgets#933", 933, "enricai/widgets")]}, "r1")
    assert body.rstrip().endswith(
        "## Issues this PR fixes\n\nFixes enricai/widgets#933")


def test_a_worker_written_copy_of_the_heading_is_stripped(leerie):
    body = ("Summary.\n\n## Issues this PR fixes\n\nFixes #99\n\n"
            "## Notes\n\nkept")
    out, stripped = leerie._strip_worker_risk_sections(body)
    assert stripped is True
    assert "Fixes #99" not in out and "## Notes\n\nkept" in out


@pytest.mark.skipif(not HAS_JSONSCHEMA, reason="jsonschema not installed")
def test_classifier_schema_takes_the_field_and_does_not_require_it(leerie):
    import jsonschema
    from tests.stub_helpers import _d1_covered
    schema = leerie.SCHEMAS["classifier"]
    assert "fixes_issues" not in schema["required"]
    ok = {**_d1_covered(), "categories": ["bug-fixing"],
          "fixes_issues": [_issue("#7", 7)]}
    jsonschema.validate(ok, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**ok, "fixes_issues": [
            {"reference": "#7", "repository": None, "number": 0}]}, schema)
