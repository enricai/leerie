"""A decision the fix adds is decided by code from typed facts (DESIGN §8),
and every hunk the run adds is answered.

#487: asked to vote on a hunk of an item about how the fix is made, the
delivery judge rated the hunk by the fix it carries and answered `met` on a
guard inside it for a case the program already rules out. Here the judge
lists each decision a hunk adds with typed facts, and code decides the
hunk — never the judge's own `status` — on a violation a citation shows,
never on a cite that is missing — and a break stands only when an
independent second judgement of the code shown (`delivery_break_check`)
confirms it.

Real git trees and the real `_delivery_judge_unmet`; only `claude_p` is
stubbed."""
from __future__ import annotations

import asyncio
import functools
import re
from pathlib import Path

from tests.conftest import run_git_out
from tests.conftest import per_repo

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {"delivery_judge": "medium", "delivery_enumerator": "medium",
           "delivery_break_check": "medium"}

BASE = 'def make():\n    return {"kind": "a"}\n'
FINAL = (BASE + "\n\ndef use(x):\n"
         '    if x.get("kind") == "b":\n'        # line 6: make() never yields "b"
         "        return 1\n"
         '    if x.get("kind") == "a":\n'        # line 8: produced at line 2
         "        return 2\n"
         "    return 0\n")
ITEM = {"item": "Fix the root cause with no band-aids or defensive guards."}


_git = functools.partial(run_git_out,
                         config=("user.email=t@t", "user.name=t"))


def _tree(tmp_path: Path) -> tuple[Path, str]:
    tree = tmp_path / "repo"
    tree.mkdir()
    _git(tree, "init", "-q")
    (tree / "m.py").write_text(BASE)
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "m.py").write_text(FINAL)
    _git(tree, "commit", "-qam", "final")
    return tree, base


def _cite(a: int, quote: str) -> dict:
    return {"path": "m.py", "line_start": a, "line_end": a, "quote": quote}


GUARD = _cite(6, 'if x.get("kind") == "b":')
KEPT = _cite(8, 'if x.get("kind") == "a":')
PRODUCER = _cite(2, 'return {"kind": "a"}')


def _decision(at: dict, **kw) -> dict:
    return {"at": at, "handles": "a kind", "excluded_by": [],
            "failure": "none", "asked_by": [], **kw}


ENTRY = {"checklist_index": 1, "part": "m.py:3 — lines 3–10 this run added",
         "member_of": 0, "path": "m.py", "line": 3, "end": 10,
         "addition": True, "decisions": True}


def _part(decisions: list | None, status: str = "met") -> dict:
    p = {"requirement": "hunk", "kind": "static", "status": status,
         "checklist_index": 1, "cites": [KEPT]}
    if decisions is not None:
        p["decisions"] = decisions
    return p


def _decide(leerie, part: dict, entry: dict, tree: Path, *,
            answer: bool = True, **kw) -> str | None:
    """`_delivery_decide_hunk` with every break the part makes answered
    `answer` by its check."""
    breaks = leerie._delivery_breaks(part, entry, tree, "", None,
                                     kw.get("texts", ""), kw.get("added", ()))
    checks = {leerie._delivery_break_key(b): answer for b in breaks or ()}
    return leerie._delivery_decide_hunk(part, entry, tree, "", checks=checks,
                                        **kw)


def test_a_guard_whose_case_cited_code_rules_out_is_unmet(leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    got = _decide(leerie, _part([_decision(GUARD, excluded_by=[PRODUCER])]),
                  ENTRY, tree)
    assert got == "unmet"


def test_a_break_stands_only_on_a_confirming_check(leerie, tmp_path):
    """DESIGN §8 *A break stands only when a second judgement of the code
    shown confirms it*: the same ruled-out guard is unmet when its check
    answers `violates: true`, met when it answers false (the decision is
    kept as evidence), and no answer while its check has not answered."""
    tree, _ = _tree(tmp_path)
    part = _part([_decision(GUARD, excluded_by=[PRODUCER])])
    breaks = leerie._delivery_breaks(part, ENTRY, tree, "")
    assert breaks == [{"rule": "defensive", "path": "m.py", "at": [6, 6],
                       "excluded": [["m.py", 2, 2]]}]
    key = leerie._delivery_break_key(breaks[0])
    d = leerie._delivery_decide_hunk
    assert d(part, ENTRY, tree, "", checks={key: True}) == "unmet"
    assert d(part, ENTRY, tree, "", checks={key: False}) == "met"
    assert d(part, ENTRY, tree, "", checks={}) is None
    assert d(part, ENTRY, tree, "") is None
    # A swallowed failure the same way.
    sw = _part([_decision(KEPT, failure="carried_past")])
    [b] = leerie._delivery_breaks(sw, ENTRY, tree, "", added=[ENTRY])
    assert b["rule"] == "swallowed" and b["at"] == [8, 8]
    k = leerie._delivery_break_key(b)
    assert d(sw, ENTRY, tree, "", added=[ENTRY], checks={k: False}) == "met"
    assert d(sw, ENTRY, tree, "", added=[ENTRY], checks={k: True}) == "unmet"
    # One confirmed break is enough, whatever another's answer.
    both = _part([_decision(GUARD, excluded_by=[PRODUCER]),
                  _decision(KEPT, failure="carried_past")])
    assert d(both, ENTRY, tree, "", added=[ENTRY],
             checks={key: False, k: True}) == "unmet"
    assert d(both, ENTRY, tree, "", added=[ENTRY],
             checks={key: False, k: False}) == "met"


def test_the_break_check_is_shown_only_the_rule_hunk_and_cited_lines(
        leerie, tmp_path):
    """The check's whole input is code's: the rule's fixed text and the
    lines read from HEAD, numbered — never what the judge wrote about the
    decision (its `handles`, its quotes), nor the task or the item."""
    tree, _ = _tree(tmp_path)
    spaced = 'if   x.get("kind")   ==   "b":'
    judged = {**_decision({**GUARD, "quote": spaced},
                          excluded_by=[PRODUCER]),
              "handles": "JUDGE SAYS kind b never happens"}
    [b] = leerie._delivery_breaks(_part([judged]), ENTRY, tree, "")
    assert b["rule"] == "defensive"
    got = leerie._delivery_break_prompt(b, ENTRY, tree)
    assert leerie.DELIVERY_BREAK_RULES["defensive"] in got
    assert leerie.DELIVERY_BREAK_RULES["swallowed"] not in got
    assert '\n6| ' + FINAL.split("\n")[5] in got        # the decision
    assert '\n2| ' + BASE.split("\n")[1] in got         # the cited rule-out
    assert '10|     return 0' in got                      # the hunk's end
    for leak in ("JUDGE", "band-aids", ITEM["item"], "a kind", spaced):
        assert leak not in got


def test_the_break_check_is_its_own_typed_worker(leerie):
    schema = leerie.SCHEMAS["delivery_break_check"]
    assert schema["required"] == ["violates", "reason"]
    assert schema["properties"]["violates"] == {"type": "boolean"}
    assert "delivery_break_check" in leerie.WORKER_TYPES
    assert "delivery_break_check" in leerie.PLANNING_WORKER_TYPES
    assert "delivery_break_check" not in leerie.MODEL_DEFAULT_PER_WORKER
    assert leerie.EFFORT_DEFAULT_PER_WORKER["delivery_break_check"] == "medium"


def test_a_guard_with_no_rule_out_cited_is_no_violation(leerie, tmp_path):
    """#487 pre-registration 7: a case whose producer the judge does not
    cite (input, a model's output, the filesystem) was read as one that
    cannot happen. A violation is shown, never inferred from a missing
    cite: nothing cited rules the case out, so the hunk is met, whatever
    the judge's own status."""
    tree, _ = _tree(tmp_path)
    got = _decide(leerie, _part([_decision(GUARD)], status="unmet"), ENTRY,
                  tree)
    assert got == "met"


def test_a_rule_out_on_its_own_line_or_unverified_is_no_violation(
        leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    own = _decision(GUARD, excluded_by=[GUARD])
    assert leerie._delivery_decide_hunk(_part([own]), ENTRY, tree, "") == "met"
    forged = _decision(GUARD, excluded_by=[_cite(2, "return {\"kind\": \"z\"}")])
    assert leerie._delivery_decide_hunk(
        _part([forged]), ENTRY, tree, "") == "met"


def test_a_decision_from_surface_text_with_a_source_alone_is_no_violation(
        leerie, tmp_path):
    """#487 pre-registration 9: a decision that reads surface text with a
    structured source cited broke as many controls as positives, so a
    source alone is no violation code can show. Facts not in the schema
    are not read: the hunk is met. A surface-text decision breaks only on a
    witness (`text_read`, #557; `tests/test_delivery_text_reads.py`)."""
    tree, _ = _tree(tmp_path)
    surface = {**_decision(KEPT), "reads": "surface", "source": [PRODUCER]}
    assert leerie._delivery_decide_hunk(
        _part([surface], status="unmet"), ENTRY, tree, "") == "met"
    decision = leerie.SCHEMAS["delivery_judge"]["$defs"]["decision"]
    assert sorted(decision["properties"]) == [
        "asked_by", "at", "excluded_by", "failure", "handles", "text_read"]
    assert "text_read" not in decision["required"]


def test_a_failure_carried_past_is_met_only_when_something_asks(
        leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    task = {"path": "TASK", "line_start": 0, "line_end": 0,
            "quote": "keep going when the cache is missing"}
    d = _decision(KEPT, failure="carried_past", asked_by=[task])
    assert _decide(leerie, _part([d]), ENTRY, tree, texts="fix the loader",
                   added=[ENTRY]) == "unmet"
    assert leerie._delivery_decide_hunk(
        _part([d]), ENTRY, tree, "",
        texts="Fix it; keep going when the cache is missing.",
        added=[ENTRY]) == "met"
    # A quote of the task is matched as every cite is: its backslashes,
    # dropped or doubled by the judge's JSON copy, are not content.
    escaped = {**d, "asked_by": [{**task, "quote":
                                  r"skip a path matching C:\\tmp\\*.log"}]}
    assert leerie._delivery_decide_hunk(
        _part([escaped]), ENTRY, tree, "",
        texts=r"Fix it; skip a path matching C:\tmp\*.log quietly.",
        added=[ENTRY]) == "met"
    empty = {**d, "asked_by": []}
    assert _decide(leerie, _part([empty]), ENTRY, tree, texts="anything",
                   added=[ENTRY]) == "unmet"
    # Text the project held before the run asks for it: met.
    before = {**d, "asked_by": [_cite(1, "def make():")]}
    assert leerie._delivery_decide_hunk(
        _part([before]), ENTRY, tree, "", added=[ENTRY]) == "met"
    # The run's own added lines never excuse its own failure handling.
    own = {**d, "asked_by": [_cite(10, "return 0")]}
    assert _decide(leerie, _part([own]), ENTRY, tree,
                   added=[ENTRY]) == "unmet"


def test_no_facts_or_an_unverified_decision_is_no_answer(
        leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    assert leerie._delivery_decide_hunk(_part(None), ENTRY, tree, "") is None
    forged = _cite(6, "if this line is not there")
    assert leerie._delivery_decide_hunk(
        _part([_decision(forged)]), ENTRY, tree, "") is None
    assert leerie._delivery_decide_hunk(
        {**_part([]), "cites": []}, ENTRY, tree, "") is None
    assert leerie._delivery_decide_hunk(_part([]), ENTRY, tree, "") == "met"


def test_a_decision_is_the_hunks_when_its_at_overlaps_it(leerie, tmp_path):
    """#487 pre-registration 8, B4: a decision cited one line past its
    hunk's edge, or on the unchanged line above it, left its entry with no
    answer in every round. A decision whose `at` shares a line with the
    hunk is the hunk's; one that shares none is set aside — it neither
    breaks the item nor withholds the answer."""
    tree, _ = _tree(tmp_path)
    crossing = _cite(6, 'if x.get("kind") == "b":')
    crossing = {**crossing, "line_end": 7,
                "quote": 'if x.get("kind") == "b":\n        return 1'}
    upto6 = {**ENTRY, "line": 3, "end": 6}
    ruled = _decision(crossing, excluded_by=[PRODUCER])
    assert _decide(leerie, _part([ruled]), upto6, tree) == "unmet"
    from7 = {**ENTRY, "line": 7, "end": 10}
    assert _decide(leerie, _part([ruled]), from7, tree) == "unmet"
    # The guard at line 6, cited on its own line, is not a decision the
    # hunk at 7-10 adds: set aside, the hunk is answered met.
    beside = _decision(GUARD, excluded_by=[PRODUCER])
    assert leerie._delivery_decide_hunk(
        _part([beside]), from7, tree, "") == "met"
    assert _decide(leerie, _part([beside, _decision(
        KEPT, excluded_by=[PRODUCER])]), from7, tree) == "unmet"
    # Above the hunk's first line: set aside too.
    assert leerie._delivery_decide_hunk(
        _part([_decision(PRODUCER, excluded_by=[GUARD])]), ENTRY, tree,
        "") == "met"


def test_a_backslash_is_not_content_when_a_quote_is_matched(
        leerie, tmp_path):
    """#487 pre-registration 8, B4: the judge's own output quoted
    `caps\\["max_parallel"\\]` as `caps["max_parallel"]`, so the entry it
    answered never verified. The text as the file holds it verifies
    whether its backslashes were kept, dropped or doubled; other text does
    not."""
    tree, _ = _tree(tmp_path)
    (tree / "r.py").write_text(
        'import re\nPAT = r\'caps\\["max_parallel"\\],\\s*x\'\n')
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "re")
    v = leerie._verify_delivery_cite

    def c(q: str) -> dict:
        return {"path": "r.py", "line_start": 2, "line_end": 2, "quote": q}
    held = 'PAT = r\'caps\\["max_parallel"\\],\\s*x\''
    assert held in (tree / "r.py").read_text()
    assert v(c(held), tree, "") == "ok"
    assert v(c(held.replace("\\", "")), tree, "") == "ok"
    assert v(c(held.replace("\\", "\\\\")), tree, "") == "ok"
    assert v(c('caps["max_parallel"],'), tree, "") == "ok"
    assert v(c('caps["min_parallel"],'), tree, "") == "absent"
    # A `decisions: []` part whose only cite dropped the escapes answers
    # its entry.
    entry = {**ENTRY, "path": "r.py", "line": 1, "end": 2}
    part = {**_part([]), "cites": [c('caps["max_parallel"],')]}
    assert leerie._delivery_decide_hunk(part, entry, tree, "") == "met"


def test_a_short_line_is_cited_by_its_line_and_whole_text(leerie, tmp_path):
    """A quote shorter than `_DELIVERY_CITE_MIN_QUOTE` verifies only as
    the whole text of exactly the lines it cites — so a decision on a
    short line can be cited, and a short fragment still cannot."""
    tree, _ = _tree(tmp_path)
    (tree / "m.py").write_text(FINAL + "\n\ndef w(y):\n    if y:\n"
                               "        return 3\n")
    _git(tree, "commit", "-qam", "short")
    v = leerie._verify_delivery_cite
    assert len("if y:") < leerie._DELIVERY_CITE_MIN_QUOTE
    assert v(_cite(14, "if y:"), tree, "") == "ok"
    assert v(_cite(14, "  if   y:  "), tree, "") == "ok"
    assert v(_cite(15, "if y:"), tree, "") == "short"
    assert v(_cite(14, "if"), tree, "") == "short"
    assert v(_cite(14, ""), tree, "") == "short"
    assert v({"path": "RECORD", "line_start": 0, "line_end": 0,
              "quote": "if y:"}, tree, "") == "short"
    entry = {**ENTRY, "line": 13, "end": 15}
    part = {**_part([_decision(_cite(14, "if y:"))]), "cites": []}
    assert leerie._delivery_decide_hunk(part, entry, tree, "") == "met"


def test_the_verdict_takes_codes_status_and_drops_unfounded_extras(
        leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    entries = [{"checklist_index": 0, "part": ITEM["item"]}, ENTRY]
    ruled_out = _decision(GUARD, excluded_by=[PRODUCER])
    v = {"item_index": 0, "met": True, "evidence": "e", "parts": [
        {**_part(None), "checklist_index": 0},
        _part([ruled_out], status="met"),
        {**_part([_decision(KEPT)], status="unmet"),
         "checklist_index": -1},
        {**_part([ruled_out]), "checklist_index": -1}]}
    breaks = leerie._delivery_verdict_breaks(v, entries, [0, 1], tree, "")
    assert [(b["rule"], b["at"], e["checklist_index"]) for b, e in breaks] == [
        ("defensive", [6, 6], 1)]
    yes = {leerie._delivery_break_key(b): True for b, _ in breaks}
    got = leerie._delivery_decide_verdict(v, entries, [0, 1], tree, "",
                                          checks=yes)
    assert [(p["checklist_index"], p["status"]) for p in got["parts"]] == [
        (0, "met"), (1, "unmet"), (-1, "unmet")]
    assert got["met"] is False
    assert GUARD in got["parts"][1]["cites"]
    # Withdrawn by its check: the hunk is met and the extra part dropped.
    no = {k: False for k in yes}
    got = leerie._delivery_decide_verdict(v, entries, [0, 1], tree, "",
                                          checks=no)
    assert [(p["checklist_index"], p["status"]) for p in got["parts"]] == [
        (0, "met"), (1, "met")]
    assert got["met"] is True


def test_the_enumerator_lists_each_hunk_as_a_decisions_entry(
        leerie, tmp_path):
    tree, base = _tree(tmp_path)
    lists = {0: leerie._delivery_checklist(ITEM)}
    raw = {"sets": [{"item_index": 0, "checklist_index": 0,
                     "over": "run_decisions", "set": "the run's code",
                     "members": [], "searches": []}]}
    got = leerie._delivery_enumeration(raw, tree, lists, base=base)
    cl = leerie._delivery_checklist(ITEM, got[0])
    assert [(e["path"], e["line"], e["end"], e.get("decisions"))
            for e in cl if e.get("addition")] == [("m.py", 3, 10, True)]


def _run(leerie, tmp_path, monkeypatch, judge, check=True,
         checks: list | None = None) -> tuple[list, dict, list]:
    tree, base = _tree(tmp_path)
    root = tmp_path / ".leerie"
    st = leerie.State(root, "dec")
    st.data = {"task": "fix the kind dispatch", "worker_count": 0,
               "required_items": [ITEM], **per_repo(base_sha=base)}
    st.save()
    prompts: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "the run's code",
                              "members": [], "searches": []}]}
        if kw["schema_key"] == "delivery_break_check":
            if checks is not None:
                checks.append(kw)
            if isinstance(check, BaseException):
                raise check
            return {"violates": check, "reason": "r"}
        if kw["schema_key"] == "verifiability_classifier":
            # The item is typed in the tree: an unread one is asked again.
            return {"items": [{"item_index": 0, "verifiability": "in_tree",
                               "reason": "r"}]}
        prompts.append(kw["user_prompt"])
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": judge(asked)}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, n, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], tree, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "pre",
        item_details=details))
    return unmet, details, prompts


def test_a_judges_met_on_a_ruled_out_guard_is_confirmed_unmet(
        leerie, tmp_path, monkeypatch):
    """Real path: the judge says `met` on every part, and lists the guard
    with the code that rules its case out; code confirms the item unmet in
    every sample, citing the guard."""
    def judge(asked):
        return [{"requirement": "item", "kind": "static", "status": "met",
                 "checklist_index": 0, "cites": [KEPT]},
                {**_part([_decision(GUARD, excluded_by=[PRODUCER]),
                          _decision(KEPT)]),
                 "status": "met"}]
    checks: list = []
    unmet, details, _ = _run(leerie, tmp_path, monkeypatch, judge,
                             checks=checks)
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["unmet_votes"] == 3
    cited = [c["line_start"] for p in details[0]["unmet_parts"]
             for c in p["cites"]]
    assert 6 in cited
    # One check per judge call (three samples), never reused, each run in
    # an empty directory and shown the guard and the line ruling it out.
    assert len(checks) == 3
    for kw in checks:
        assert kw["allowed_tools"] == "Read" and kw["max_turns"] == 3
        assert kw["autonomous"] is False
        assert list(Path(kw["cwd"]).iterdir()) == []
        assert '\n6| ' + FINAL.split("\n")[5] in kw["user_prompt"]
        assert '\n2| ' + BASE.split("\n")[1] in kw["user_prompt"]
        assert "a kind" not in kw["user_prompt"]
        assert "fix the kind dispatch" not in kw["user_prompt"]


def test_a_break_its_check_withdraws_is_met(leerie, tmp_path, monkeypatch):
    """Real path, the attempt-9 control shape: the judge lists a guard with
    a verified rule-out cite, so code would break the item — but the
    second judgement, shown that code, answers the rule is not violated.
    The break is withdrawn in every sample, and the item is met."""
    def judge(asked):
        return [{"requirement": "item", "kind": "static", "status": "met",
                 "checklist_index": 0, "cites": [KEPT]},
                {**_part([_decision(GUARD, excluded_by=[PRODUCER]),
                          _decision(KEPT)]),
                 "status": "unmet"}]
    checks: list = []
    unmet, details, prompts = _run(leerie, tmp_path, monkeypatch, judge,
                                   check=False, checks=checks)
    assert unmet == []
    assert details.get(0, {}).get("unmet_votes", 0) == 0
    # Answered met, not left unknown: one judge call answered every entry,
    # and its one break was checked once.
    assert details.get(0, {}).get("not_inspected") is not True
    assert len(prompts) == 1 and len(checks) == 1


def test_a_failed_check_is_no_answer(leerie, tmp_path, monkeypatch):
    """A break check that fails answers nothing: the break neither stands
    nor is withdrawn, the entry is asked again, and with every check
    failing the item ends unknown — never met, never an unmet vote."""
    def judge(asked):
        parts = []
        if asked is None or 0 in asked:
            parts.append({"requirement": "item", "kind": "static",
                          "status": "met", "checklist_index": 0,
                          "cites": [KEPT]})
        if asked is None or 1 in asked:
            parts.append({**_part([_decision(GUARD,
                                             excluded_by=[PRODUCER])]),
                          "status": "met"})
        return parts
    checks: list = []
    unmet, details, prompts = _run(
        leerie, tmp_path, monkeypatch, judge,
        check=leerie.WorkerError("check failed"), checks=checks)
    assert unmet == []
    assert details[0]["unmet_votes"] == 0
    assert details[0]["not_inspected"] is True
    # The hunk was asked again after its check failed.
    assert len(prompts) > 1 and len(checks) == len(prompts)


def test_the_same_hunk_with_no_rule_out_shown_is_met(
        leerie, tmp_path, monkeypatch):
    """Real path, the attempt-7 control shape: the judge says `unmet` and
    lists the guard with no rule-out cited. No violation is shown, so the
    item is met, never an unmet vote."""
    def judge(asked):
        return [{"requirement": "item", "kind": "static", "status": "met",
                 "checklist_index": 0, "cites": [KEPT]},
                {**_part([_decision(GUARD), _decision(KEPT)]),
                 "status": "unmet"}]
    checks: list = []
    unmet, details, _ = _run(leerie, tmp_path, monkeypatch, judge,
                             checks=checks)
    assert unmet == []
    assert details.get(0, {}).get("unmet_votes", 0) == 0
    assert checks == []


def test_a_decision_cited_beside_its_hunk_still_answers_it(
        leerie, tmp_path, monkeypatch):
    """Real path, #487 pre-registration 8's B4 shape: in every call the
    judge lists, for the hunk, a decision cited on an unchanged line above
    it. That decision is not one the hunk adds; set aside, the hunk is
    answered, and the item is judged instead of left unknown."""
    def judge(asked):
        return [{"requirement": "item", "kind": "static", "status": "met",
                 "checklist_index": 0, "cites": [KEPT]},
                {**_part([_decision(PRODUCER, excluded_by=[KEPT])]),
                 "status": "unmet", "cites": []}]
    routing: dict = {}
    tree, base = _tree(tmp_path)
    st = leerie.State(tmp_path / ".leerie", "beside")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM],
               **per_repo(base_sha=base)}
    st.save()

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "s",
                              "members": [], "searches": []}]}
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": judge(None)}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], tree, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        "pre", item_details=details, routing=routing))
    assert unmet == []
    assert (routing.get("not_inspected") or []) == []
    assert details.get(0, {}).get("unmet_votes", 0) == 0


def test_entries_a_round_leaves_are_asked_in_smaller_calls(
        leerie, tmp_path, monkeypatch):
    """A judge that answers no hunk of a call showing it more than one:
    the hunks round 0 left are asked again in halved calls, down to one a
    call, and every one is answered — none is left for the item to end
    uninspected on."""
    tree = tmp_path / "two"
    tree.mkdir()
    _git(tree, "init", "-q")
    (tree / "n.py").write_text("alpha_one = 1\nbeta_two = 2\ncharlie_three = 3\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "n.py").write_text("alpha_one = 1\nxray_nine = 9\nbeta_two = 2\n"
                              "charlie_three = 3\nyankee_eight = 8\n")
    _git(tree, "commit", "-qam", "final")
    root = tmp_path / ".leerie"
    st = leerie.State(root, "two")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM],
               **per_repo(base_sha=base)}
    st.save()
    shown: list[list[int]] = []
    lines = {1: (2, "xray_nine = 9"), 2: (5, "yankee_eight = 8")}

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "s",
                              "members": [], "searches": []}]}
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        shown.append(asked)
        parts = []
        if 0 in asked:
            parts.append({"requirement": "item", "kind": "static",
                          "status": "met", "checklist_index": 0,
                          "cites": [{"path": "n.py", "line_start": 1,
                                     "line_end": 1, "quote": "alpha_one = 1"}]})
        hunks = [j for j in asked if j in lines]
        if len(hunks) == 1 and 0 not in asked:
            ln, q = lines[hunks[0]]
            parts.append({"requirement": "h", "kind": "static",
                          "status": "met", "checklist_index": hunks[0],
                          "cites": [{"path": "n.py", "line_start": ln,
                                     "line_end": ln, "quote": q}],
                          "decisions": []})
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], tree, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        "pre", item_details=details, routing=routing))
    assert shown[:2] == [[0, 1, 2], [1, 2]]
    assert [1] in shown and [2] in shown
    assert unmet == []
    assert 0 not in (routing.get("not_inspected") or [])
    assert details.get(0, {}).get("unmet_votes", 0) == 0


def _outcome_typed_run(leerie, tmp_path, monkeypatch, outcome_on,
                       ) -> tuple[list[list[int]], list, dict]:
    """#1046's shape on the real `_delivery_judge_unmet`, only `claude_p`
    stubbed: an item with no declared parts (its text is checklist entry 0)
    and one hunk (entry 1). The judge answers every entry it is shown
    `met` with a citation that verifies; entry 0's part is typed
    `test_outcome` whenever `outcome_on(asked)` says so."""
    tree = tmp_path / "one"
    tree.mkdir()
    _git(tree, "init", "-q")
    (tree / "n.py").write_text("alpha_one = 1\nbeta_two = 2\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    (tree / "n.py").write_text("alpha_one = 1\nxray_nine = 9\nbeta_two = 2\n")
    _git(tree, "commit", "-qam", "final")
    st = leerie.State(tmp_path / ".leerie", "one")
    st.data = {"task": "t", "worker_count": 0, "required_items": [ITEM],
               **per_repo(base_sha=base)}
    st.save()
    shown: list[list[int]] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "s",
                              "members": [], "searches": []}]}
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        shown.append(asked)
        parts = []
        if 0 in asked:
            parts.append({"requirement": "item",
                          "kind": ("test_outcome" if outcome_on(asked)
                                   else "static"),
                          "status": "met", "checklist_index": 0,
                          "cites": [{"path": "n.py", "line_start": 1,
                                     "line_end": 1, "quote": "alpha_one = 1"}]})
        if 1 in asked:
            parts.append({"requirement": "h", "kind": "static",
                          "status": "met", "checklist_index": 1,
                          "cites": [{"path": "n.py", "line_start": 2,
                                     "line_end": 2, "quote": "xray_nine = 9"}],
                          "decisions": []})
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    routing: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [ITEM], tree, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        "pre", item_details={}, routing=routing))
    return shown, unmet, routing


def test_an_entry_answered_only_by_a_test_outcome_part_is_asked_again(
        leerie, tmp_path, monkeypatch):
    """#1046: the judge answers the item's own entry only with a part typed
    `test_outcome`, which the screen drops. The asking must count that
    entry unanswered too, so it asks it again — here alone, where the judge
    answers it with a part it owns — and the item is judged, never left
    uninspected for want of a re-ask."""
    shown, unmet, routing = _outcome_typed_run(
        leerie, tmp_path, monkeypatch, lambda asked: asked != [0])
    assert shown[:2] == [[0, 1], [0]]
    assert unmet == []
    assert 0 not in (routing.get("not_inspected") or [])


def test_an_entry_only_ever_answered_as_a_test_outcome_is_asked_to_the_bound(
        leerie, tmp_path, monkeypatch, capsys):
    """#1046: a judge that types the item's own entry `test_outcome` every
    time is asked it again round after round, and the sample's log names it
    still unanswered — the asking and the vote agree — before the item is
    left `unknown` for a person."""
    shown, unmet, routing = _outcome_typed_run(
        leerie, tmp_path, monkeypatch, lambda asked: True)
    out = capsys.readouterr()
    out = out.out + out.err
    said = re.findall(r"sample \d+: item 0's 2 entries asked over (\d+) "
                      r"round\(s\), (\d+) still unanswered", out)
    assert len(said) == 3 and all(u == "1" for _, u in said)
    rounds = int(said[0][0])
    assert 1 < rounds <= int(leerie.DEFAULT_CAPS["d1_pack_items"])
    assert shown[:rounds] == [[0, 1]] + [[0]] * (rounds - 1)
    assert unmet == []
    assert routing.get("not_inspected") == [0]


def test_a_test_outcome_part_answers_no_entry(leerie, tmp_path):
    """The one definition of an answered entry (#1046): a verified `met` or
    an `unmet` part answers its entry; a part typed `test_outcome` answers
    none, whatever its status or citations."""
    tree, _ = _tree(tmp_path)
    cite = _cite(1, "def make():")
    v = {"item_index": 0, "met": True, "parts": [
        {"kind": "test_outcome", "status": "met", "checklist_index": 0,
         "cites": [cite]},
        {"kind": "test_outcome", "status": "unmet", "checklist_index": 1,
         "cites": []},
        {"kind": "static", "status": "met", "checklist_index": 2,
         "cites": [cite]},
        {"kind": "behavioral", "status": "unmet", "checklist_index": 3,
         "cites": []}]}
    entries = [{"checklist_index": j, "part": "p"} for j in range(4)]
    assert leerie._delivery_answered_entries(v) == {2, 3}
    assert leerie._delivery_answered_entries(
        v, tree, "", {}, entries) == {2, 3}
    assert [p["checklist_index"] for p in
            leerie._drop_test_outcome_parts(v, owns=True)["parts"]] == [2, 3]
