"""What the satisfied-probe is shown (DESIGN §8 *A no-op the base already
carries*, *A no-op a sibling already delivered is settled on evidence*;
#1196).

`_probe_criteria_satisfied_on_head` builds the probe's payload from three
optional inputs, each its own arm: the planner's per-criterion list
(`criteria`), the criteria a passing verify command already decided
(`decided_by_execution`) and the implementer's own no-op evidence
(`implementer_claim`). Each was reached only through settle-path tests that
asserted one of them at a time. This table executes the real function with
`claude_p` stubbed and reads the payload back out of the prompt it sent: each
key is present exactly when its input calls for it, with the exact value.
"""
from __future__ import annotations

import json

import pytest

from tests.conftest import _run
from tests.test_mid_run_satisfied_no_commits import (_CAPS, _EFFORTS, _MODELS,
                                                     _make_state)

A = {"criterion": "the page loads", "argv": ["make", "load"]}
B = {"criterion": "the form posts"}
PASS = {"verdict": "pass", "commands": [{"argv": ["make", "load"],
                                         "passed": True}]}
CLAIM = [{"criterion": "seed", "saw": "the guard is at line 3",
          "read": ["src.py"]}]

# (case, verify, executed, claimed, criteria, decided, claim)
ARMS = [
    ("nothing_optional", [], None, None, None, None, None),
    ("criteria_listed", [A, {"criterion": "  "}, {"argv": ["x"]}, B], None,
     None,
     [{"id": "criterion-1", "criterion": "the page loads"},
      {"id": "criterion-2", "criterion": "the form posts"}], None, None),
    ("decided_by_a_passing_command", [A, B], PASS, None,
     [{"id": "criterion-1", "criterion": "the page loads"},
      {"id": "criterion-2", "criterion": "the form posts"}],
     [{"id": "criterion-1", "criterion": "the page loads",
       "argv": ["make", "load"], "exit": 0}], None),
    ("execution_failed", [A], {**PASS, "verdict": "fail"}, None,
     [{"id": "criterion-1", "criterion": "the page loads"}], None, None),
    ("command_did_not_pass", [A],
     {"verdict": "pass", "commands": [{"argv": ["make", "load"],
                                       "passed": False}]}, None,
     [{"id": "criterion-1", "criterion": "the page loads"}], None, None),
    ("another_command_passed", [A],
     {"verdict": "pass", "commands": [{"argv": ["make", "other"],
                                       "passed": True}]}, None,
     [{"id": "criterion-1", "criterion": "the page loads"}], None, None),
    ("implementer_claim", [], None, CLAIM, None, None, CLAIM),
    ("empty_claim", [], None, [], None, None, None),
]


def _probe(leerie, monkeypatch) -> list[str]:
    prompts: list[str] = []

    async def claude_p(*, user_prompt, sid, cwd=None, **_kw):
        prompts.append(user_prompt)
        return {"satisfied": False, "evidence": "no"}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(leerie, "_load_prompt", lambda *_a, **_k: "SYS")
    return prompts


def _payload(prompt: str) -> dict:
    return json.loads(prompt.split("SUBTASK:\n", 1)[1]
                      .split("\n\nReturn only", 1)[0])


@pytest.mark.parametrize(
    "case, verify, executed, claimed, criteria, decided, claim", ARMS,
    ids=[a[0] for a in ARMS])
def test_payload_carries_each_input_only_when_it_applies(
        leerie, tmp_path, monkeypatch, case, verify, executed, claimed,
        criteria, decided, claim):
    prompts = _probe(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path / "run")
    sub = {"id": "s1", "title": "s1", "success_criteria_seed": "it works",
           "files_likely_touched": ["src.py"], "verify": verify}
    drop = _run(leerie._probe_criteria_satisfied_on_head(
        sub, str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS,
        executed=executed, claimed=claimed))
    assert drop is None
    [prompt] = prompts
    payload = _payload(prompt)
    assert payload.get("criteria") == criteria
    assert payload.get("decided_by_execution") == decided
    assert payload.get("implementer_claim") == claim
    # Each instruction about an input is given exactly when that input is.
    assert ("every entry of `criteria`" in prompt) is bool(criteria)
    assert ("Do not run it again" in prompt) is bool(decided)
    assert ("`implementer_claim` is the implementer's own account"
            in prompt) is bool(claim)


def test_a_blank_seed_asks_no_probe(leerie, tmp_path, monkeypatch):
    prompts = _probe(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path / "run")
    sub = {"id": "s1", "success_criteria_seed": "  ", "verify": [A]}
    assert _run(leerie._probe_criteria_satisfied_on_head(
        sub, str(tmp_path / "wt"), st, _CAPS, _MODELS, _EFFORTS,
        executed=PASS, claimed=CLAIM)) is None
    assert prompts == []
