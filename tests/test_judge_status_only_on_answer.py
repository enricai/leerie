"""Every judge's record has a verdict status only when a judge answered
(DESIGN §8 *A record says whether a judge answered*; issue #1556, following
#1543, #1539 and #1533).

#1543 removed the pre-filled `unsettled` from the two pinned-case judges. The
class was still open elsewhere:

- the probe trade-off judge and the objection judge wrote `status:
  "unsettled"` into their records before any call, so a trade-off no call was
  made for, and an objection every draw failed on, carried a verdict status —
  the objection's was logged as the judge's ruling and put on the fixer's
  objections as one;
- a rolled-back pinned case's record took the case's latest task verdict that
  was not a failed call, so a later record no judge answered hid an earlier
  answer, and a case no judge answered was worded with no reason.

Real paths: `_redrive_defect_case_record` → `_redrive_defect_pinned_cases` →
`_set_aside_pinned_text` and the declared conflict's reason; the real
`_run_delivery_redrive` ruling on an objection whose every draw fails (the
`Ruled` world of tests/test_probe_objection_ruling.py); the real
`_probe_tradeoff_verdict`. A guard reads leerie.py so that no judge's record
is given a constant status, and no status is defaulted to `unsettled`.
Synthetic placeholders only.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_probe_objection_ruling import WRONG, Ruled
from tests.test_shown_probe_contest import _quiet_host  # noqa: F401

CASE = "tests/test_ledger.py::test_keeps_the_old_total"
DEFECT = {"kind": "solution_defect", "key": "solution-defect-k1",
          "file": "src/ledger.py", "where": "src/ledger.py:3-4"}
ROW = {"id": CASE, "file": "tests/test_ledger.py"}
ANSWERED = {"case": CASE, "status": "both_can_hold",
            "mutually_exclusive": False, "same_behaviour": True,
            "explanation": "the total and the new rounding can both hold",
            "key": "k-answered"}
LEERIE = Path(__file__).resolve().parents[1] / "orchestrator" / "leerie.py"


def _rollback(leerie, verdicts: list[dict], rec: dict, rnd: int = 1) -> list:
    st = SimpleNamespace(data={"task_contradiction_verdicts": verdicts})
    return leerie._redrive_defect_case_record(
        st, rec, [DEFECT], [ROW], rnd=rnd, gi=0, pre_sha="a" * 40,
        commit="b" * 40)


def _set_aside_words(leerie, rec: dict) -> str:
    return leerie._set_aside_pinned_text(
        leerie._redrive_defect_pinned_cases(rec, DEFECT["file"]))


def test_a_later_record_no_judge_answered_never_hides_an_earlier_answer(
        leerie):
    """The case was answered `both_can_hold`; a later judging of it could
    not read its facts. The rollback records the answer, and the set-aside
    question words the answer — not "no judge answered"."""
    rec: dict = {}
    _rollback(leerie, [ANSWERED, {"case": CASE,
                                  "unjudged": "facts_unreadable"}], rec)
    [e] = rec["defect_case_rollbacks"][CASE]
    assert e["verdict"] == {"status": "both_can_hold",
                            "explanation": ANSWERED["explanation"],
                            "key": "k-answered"}
    words = _set_aside_words(leerie, rec)
    assert "answered `both_can_hold`" in words
    assert "no independent judge answered" not in words


@pytest.mark.parametrize("verdicts,reason", [
    ([], "not_asked"),
    ([{"case": CASE, "error": "WorkerError: the CLI died", "key": "k1"}],
     "call_failed"),
    ([{"case": CASE, "unjudged": "facts_unreadable"}], "facts_unreadable"),
    # A record written before #1543: a pre-filled `unsettled`, no answer.
    ([{"case": CASE, "status": "unsettled", "key": "k0",
       "failures": ["the facts script read no case"]}], "not_asked"),
])
def test_a_case_no_judge_answered_is_worded_as_such_and_why(
        leerie, verdicts, reason):
    """No answered verdict: no status, the typed reason, and every text —
    the set-aside question and the declared conflict's reason — says no
    judge answered and why, never a status."""
    rec: dict = {}
    _rollback(leerie, verdicts, rec)
    [e] = rec["defect_case_rollbacks"][CASE]
    assert e["verdict"]["status"] is None
    assert e["verdict"]["unjudged"] == reason
    why = leerie.UNJUDGED_REASONS[reason]
    words = _set_aside_words(leerie, rec)
    assert ("no independent judge answered whether the task requires "
            f"changing it ({why})") in words
    assert "unsettled" not in words and "answered `" not in words
    [c] = _rollback(leerie, verdicts, rec, rnd=2)
    assert (f"no task-contradiction judge answered on the case ({why})"
            in c["reason"])
    assert "unsettled" not in c["reason"]


def test_an_answered_case_keeps_its_set_aside_question_identity(leerie):
    """`unjudged` joins a pinned entry only when no judge answered, so a
    set-aside question already settled on an answered case still matches."""
    rec: dict = {}
    _rollback(leerie, [ANSWERED], rec)
    st = SimpleNamespace(data={"delivery_redrive": rec})
    pinned = leerie._set_aside_pinned(
        st, {"file": DEFECT["file"]}, {"reason_kind": "out_of_scope"})
    assert pinned == [{"case": CASE, "status": "both_can_hold",
                       "explanation": ANSWERED["explanation"],
                       "key": "k-answered"}]


def test_an_objection_every_draw_failed_on_carries_no_ruling(
        leerie, tmp_path, monkeypatch):
    """Every objection-judge draw fails: the ruling records `error` and no
    status, the fixer's objection is marked with no status, the log says no
    judge answered, and the probe stays."""
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda m, *a, **k: lines.append(m))
    w = Ruled(leerie, tmp_path)
    w.answers = [{"probe_objections": [WRONG]},
                 {"probe_objections": [WRONG]}]

    def fail(prompt: str) -> dict:
        raise leerie.WorkerError("the CLI died")
    w.ruling = fail
    rec = w.run(monkeypatch)
    ruling = rec["objection_rulings"][0]
    assert "status" not in ruling
    assert "the CLI died" in ruling["error"]
    assert {o["ruling"]["status"] for o in rec["probe_objections"]} == {None}
    assert "withdrawn_probes" not in rec or rec["withdrawn_probes"] == []
    said = [m for m in lines if "objection judge" in m]
    assert said and all("no judge answered" in m for m in said)
    assert not any("unsettled" in m for m in said)


def test_a_trade_off_no_call_was_made_for_has_no_status(leerie, tmp_path):
    """No kept probe readable: no call, and the record has no status — it
    says why."""
    st = SimpleNamespace(data={"task": "make add return the sum"},
                         save=lambda: None)
    v = asyncio.run(leerie._probe_tradeoff_verdict(
        st, {}, {}, {}, [{"text": "add returns the sum", "parts": []}], 0,
        {"case_name": "test_add", "assertion_quote": "assert add(1, 2) == 3",
         "probe_saved": {"dir": str(tmp_path / "gone"), "file": "t.py"}}))
    assert "status" not in v
    assert v["unjudged"] == "source_unreadable"
    assert st.data.get("probe_tradeoffs") in (None, [])


def _judge_schema(call: ast.Call) -> bool:
    return any(kw.arg == "schema_key" and isinstance(kw.value, ast.Constant)
               and str(kw.value.value).endswith("_judge")
               for kw in call.keywords)


def test_no_judge_record_is_given_a_status_no_judge_answered():
    """Repo-wide: no function that calls a judge (`claude_p` with a
    `*_judge` schema) builds a record whose `status` is a constant — a
    status comes from an answer — and nowhere is a status defaulted to
    `unsettled` (`x or "unsettled"`, `.get("status", "unsettled")`)."""
    tree = ast.parse(LEERIE.read_text())
    bad: list[str] = []
    for f in tree.body:
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(ast.walk(f))
        if not any(isinstance(n, ast.Call)
                   and getattr(n.func, "id", None) == "claude_p"
                   and _judge_schema(n) for n in nodes):
            continue
        for n in nodes:
            if isinstance(n, ast.Dict):
                bad += [f"{f.name}:{n.lineno}" for k, v in zip(n.keys,
                                                               n.values)
                        if isinstance(k, ast.Constant) and k.value == "status"
                        and isinstance(v, ast.Constant)]
    for n in ast.walk(tree):
        if (isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or)
                and isinstance(n.values[-1], ast.Constant)
                and n.values[-1].value == "unsettled"):
            bad.append(f"or-default:{n.lineno}")
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get" and len(n.args) == 2
                and isinstance(n.args[0], ast.Constant)
                and n.args[0].value == "status"
                and isinstance(n.args[1], ast.Constant)
                and n.args[1].value == "unsettled"):
            bad.append(f"get-default:{n.lineno}")
    assert bad == []
