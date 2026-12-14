"""`gather_answers` at a terminal (DESIGN §11 *The clarification
procedure*): each question nobody has answered yet is asked once, an intent
question re-asked until its answer is one of its choices, and the answers
are stored in the run's state on disk — what a resume reads.

Every other test of `gather_answers` supplies the answers or has no
terminal (the deferral path); this one drives the asking path with
`sys.stdin.isatty()` true and `input` answering.
"""
from __future__ import annotations

import json
import sys

import pytest


@pytest.fixture
def state(leerie, tmp_path):
    root = tmp_path / ".leerie"
    (root / "runs" / "ask-run").mkdir(parents=True)
    st = leerie.State(root, "ask-run")
    st.data = {
        "task": "t",
        "source_of_truth_pref": "research",
        "classifier_questions": [
            {"id": "store", "question": "Which store backs the cache?"},
            {"id": "scope", "question": "Change the public API too?",
             "choices": ["yes", "no"],
             "why_underivable": "the task names both readings",
             "evidence": [{"source": "task", "locator": "line 2",
                           "quote": "keep callers working"}]},
            {"id": "known", "question": "Already answered?"},
        ],
    }
    yield st
    st.release_lock()


def _answer_with(monkeypatch, replies: list[str]) -> list[str]:
    prompts: list[str] = []
    it = iter(replies)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def _input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(it)
    monkeypatch.setattr("builtins.input", _input)
    return prompts


def test_each_unanswered_question_is_asked_and_its_answer_saved(
        leerie, state, monkeypatch, capsys):
    prompts = _answer_with(monkeypatch,
                           ["  redis  ", "maybe", "YES"])
    got = leerie.gather_answers(state, {"known": "already"})

    want = {"known": "already", "source_of_truth": "research",
            "store": "redis", "scope": "yes"}
    assert got == want
    # Saved, as a resume reads it: the state file on disk.
    on_disk = json.loads(state.path.read_text())
    assert on_disk["answers"] == want
    # Asked in order; the supplied one never; the intent question re-asked
    # once for its answer outside its choices.
    assert prompts == ["  > ", "  (yes/no) > ", "  (yes/no) > "]
    out = capsys.readouterr().out
    assert out.index("Which store backs the cache?") < out.index(
        "Change the public API too?")
    assert "Already answered?" not in out
    assert "answer one of: yes, no" in out
    assert "(underivable: the task names both readings)" in out
    assert '[task] line 2: "keep callers working"' in out


def test_nothing_is_asked_when_every_question_is_answered(
        leerie, state, monkeypatch):
    prompts = _answer_with(monkeypatch, [])
    got = leerie.gather_answers(
        state, {"store": "s", "scope": "no", "known": "k"})
    assert prompts == []
    assert got["source_of_truth"] == "research"
    assert json.loads(state.path.read_text())["answers"] == got
