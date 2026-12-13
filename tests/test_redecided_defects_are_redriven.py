"""A solution defect the final conformance's re-decision finds is driven
while re-drive budget remains (DESIGN §8 *Delivery re-drive* rules 1 and
8, §9 *Where it runs, and what it starts from*; #608).

Before this rule the re-decision on the tree that ships ran once, after the
delivery re-drive was over, and nothing that fixes read it. In all four
`unconverged` runs of one audit the outcome was "solution defect(s) on the
tree that ships, found by the final conformance decided again there after a
later step moved the run branch". The pass had left 1, 1, 0 and 0 defects,
the re-decision found 4, 5, 1 and 4, no worker was handed any of them, and
three runs ended with re-drive budget unspent. In one of them the re-drive's
last round had nothing left, so it ended, and the re-decision then found the
run's one remaining defect.

The rule: the re-decision is the re-drive's judgment of solution defects. It
runs at the re-drive's start and after each pass, on the tree there. A
defect it reports that no worker was handed is driven. One handed and
reported again stays in the outcome, and grants no further pass.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` (the real re-decision inside it),
`_redecide_final_defects`, `_run_shipping_pr_review`, `_decide_outcome`.
Real git, State and run repository; only `claude_p` is stubbed: the reviewer
returns a queued list, the conformer reports what the checkout holds, and
the re-drive's implementer fixes what its note names.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import (
    LATE, NEW, _commit, _finalize_tail, _reported, _restamp,
    resolver_reply, restatement_reply)
from tests.test_delivery_redrive import World
from tests.test_run_final_conformance import _clean_result

GOOD_B = "export const b = 2; // keeps late results"
FILLER = "export const e = 0; // handles an empty list"
GOOD_N = "export const n = 0; // in range"


class Workers:
    """`reviews` is the reviewer's queue. The conformer, pass and re-judge
    alike, reports each of `LATE`/`NEW` it is shown whose code the checkout
    holds. A re-drive implementer's round runs `fixes[case]` for each
    defect case its prompt names."""

    def __init__(self, leerie, monkeypatch):
        self.calls: list[dict] = []
        self.reviews: list[list[dict]] = []
        self.fixes: dict[str, Callable[[], None]] = {}
        self.answer: dict[str, str] = {}

        async def fake(**kw):
            sk, sid = kw.get("schema_key"), kw.get("sid") or ""
            prompt = kw.get("user_prompt", "")
            self.calls.append({"schema_key": sk, "sid": sid,
                               "prompt": prompt,
                               "resume": kw.get("resume_session")})
            if sk == "pr_reviewer":
                return {"findings": self.reviews.pop(0)}
            if sk == "conformer":
                # An honest reader of what it is shown: a finding or a
                # standing defect whose code the checkout still holds.
                text = (Path(kw["cwd"]) / "src/b.ts").read_text()
                return _clean_result(solution_defects=[
                    _reported(f) for f in (LATE, NEW)
                    if f["explanation"] in prompt and f["quote"] in text])
            if sk == "restatement_judge":
                return restatement_reply(prompt)
            if sk == "intent_resolver":
                # A fixer's claim that the code no longer has a defect is
                # adjudicated (DESIGN §9 *One claim, one decision*; #979): an
                # honest reader of the checkout it is about — `yes` while
                # the defect's code is still there.
                text = (Path(kw["cwd"]) / "src/b.ts").read_text()
                task = prompt.split("THE TASK (verbatim):", 1)[1].strip()
                return resolver_reply(
                    "yes" if any(f["explanation"] in prompt
                                 and f["quote"] in text
                                 for f in (LATE, NEW)) else "no", task)
            if sid.startswith("delivery-redrive"):
                for case, fix in self.fixes.items():
                    if case in prompt:
                        fix()
                # Answers every defect it was handed, by its key, as it
                # worked on it (DESIGN §8 rule 1; #979): `fixed` for one it
                # ran a fix for, else `not_attempted` — or `answer[case]`.
                return {"status": "complete", "summary": "fixed",
                        "defect_answers": [
                            {"defect_key": leerie._solution_defect_key(
                                _reported(f)),
                             "answer": self.answer.get(
                                 f["explanation"],
                                 "fixed" if f["explanation"] in self.fixes
                                 else "not_attempted")}
                            for f in (LATE, NEW)
                            if f["explanation"] in prompt]}
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)

    def redrives(self) -> list[str]:
        """Each re-drive group's note: its session's first call, never a
        re-ask of it (a resumed session)."""
        return [c["prompt"] for c in self.calls
                if c["sid"].startswith("delivery-redrive")
                and not c["resume"]]


def _world(leerie, tmp_path, monkeypatch, lines: list[str],
           first_review: list[dict]):
    w = World(leerie, tmp_path, n_sets=0)
    w.st.data["task"] = "make b handle late results and stay in range"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = Workers(leerie, monkeypatch)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: b")
    wk.reviews.append(first_review)
    asyncio.run(leerie._run_pr_review(w.dir, w.st, w.caps, models, efforts))
    _restamp(w)
    return w, wk, models, efforts


def _edit_line(w: World, n: int, text: str, msg: str) -> Callable[[], None]:
    def fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[n] = text
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", msg)
    return fix


def _pass_and_redrive(leerie, w: World, models, efforts) -> None:
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, models,
                                              efforts,
                                              unmet_required_items=[]))
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, models,
                                             efforts))


def test_a_defect_found_only_on_the_moved_tree_is_driven_not_left(
        leerie, tmp_path, monkeypatch):
    """The audit's shape: the pass leaves no defect, a later step moves the
    tree, and only the review of that tree finds one. The re-drive had
    nothing open, so before this rule it ended with no round, and the
    re-decision after it made the run `unconverged` on that one defect."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [GOOD_B, FILLER, GOOD_N], first_review=[])
    # The later step writes NEW's line, so the review of the moved tree is
    # the first to read it (DESIGN §9 *A review made again on a later tree
    # judges only code that changed*; #1148).
    _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
            "later step")
    _restamp(w)
    # The pass is clean; the review of the moved tree finds NEW.
    wk.reviews += [[dict(NEW)], []]
    wk.fixes[NEW["explanation"]] = _edit_line(w, 2, GOOD_N, "s2: n in range")
    _pass_and_redrive(leerie, w, m, e)
    assert w.st.data["conformance"]["_final"].get("residual_defects",
                                                   []) == []
    [prompt] = wk.redrives()
    assert '"kind": "solution_defect"' in prompt
    assert NEW["explanation"] in prompt
    assert GOOD_N in (w.staging / "src/b.ts").read_text()
    rec = w.st.data["delivery_redrive"]
    assert rec["done"]
    assert rec["defects_handed"] == [leerie._solution_defect_key(
        _reported(NEW))]
    out, reasons, after = _finalize_tail(leerie, w, wk, m, e)
    # Nothing moved since the re-drive's last judgment: it is reused.
    assert after == []
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_defect_the_last_pass_left_behind_is_driven_in_another_pass(
        leerie, tmp_path, monkeypatch):
    """The re-drive's fix of the pass's defect leaves a new one, which only
    the re-decision of the tree it left finds. No worker was handed it, so
    the re-drive goes round again for it, while wall time is left."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])

    def fix_late_break_n() -> None:
        # Round 2's note names LATE's case too, as a case NEW's author fixed
        # and that must keep holding (#980): the stub fixes only what the
        # checkout still holds.
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]])
                    + "\n", "s2: keep late results")
    wk.fixes[LATE["explanation"]] = fix_late_break_n
    wk.fixes[NEW["explanation"]] = _edit_line(w, 2, GOOD_N, "s2: n in range")
    wk.reviews += [[dict(NEW)], []]
    _pass_and_redrive(leerie, w, m, e)
    [late] = w.st.data["conformance"]["_final"]["residual_defects"]
    assert late["concrete_case"] == LATE["explanation"]
    first, second = wk.redrives()
    assert LATE["explanation"] in first and NEW["explanation"] not in first
    assert NEW["explanation"] in second
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"
    out, reasons, after = _finalize_tail(leerie, w, wk, m, e)
    assert after == []
    assert reasons == [] and out == "done", w.st.data["outcome_reasons"]


def test_a_handed_defect_reported_again_grants_no_further_pass(
        leerie, tmp_path, monkeypatch):
    """The bound: a defect a worker was handed, judged again and still
    there, is open again, but grants no further pass of its own — the run
    is `unconverged` on it, after one hand."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    # Its fixer attempts it and changes nothing: one left untried would be
    # handed back (#1088).
    wk.answer[LATE["explanation"]] = "not_reproduced"
    _pass_and_redrive(leerie, w, m, e)
    [prompt] = wk.redrives()
    assert LATE["explanation"] in prompt
    rec = w.st.data["delivery_redrive"]
    key = leerie._solution_defect_key(_reported(LATE))
    assert rec["defects_handed"] == [key]
    # Reported again by the judgment after the pass: open again.
    assert key not in rec["defects_driven"]
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    [why] = reasons
    assert why.startswith("1 solution defect(s) on the tree that ships")
    assert LATE["explanation"] in why
