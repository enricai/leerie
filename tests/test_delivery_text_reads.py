"""A decision from surface text breaks only on a witness (DESIGN §8; #557).

#487's rule (S) broke a "root cause, no band-aid" item whenever the judge
cited a typed source of a fact a decision read from text, and fired on
controls whose text was closed (an id prefix only the program writes, a tag
it built from fixed parts). What separates a violation is a witness: a line
where content the token does not track enters the text the decision reads.
A decision's `text_read` names the token, the typed source, the witness and
one value the match gets wrong; code breaks the hunk only when all of it
verifies, and the break check (`delivery_break_check`) is shown the source
and the witness lines.

Real git trees and the real `_delivery_judge_unmet`; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import re
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.conftest import per_repo

MODELS = {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
          "delivery_break_check": "sonnet"}
EFFORTS = {"delivery_judge": "medium", "delivery_enumerator": "medium",
           "delivery_break_check": "medium"}
ITEM = {"item": "Fix the root cause: no band-aids, no heuristics on text."}
PATH = "t.py"
BASE = (
    "class Segment:\n"                                               # 1
    "    def __init__(self, speaker, words):\n"                      # 2
    "        self.speaker = speaker\n"                               # 3
    "        self.words = words\n"                                   # 4
    "\n"                                                             # 5
    "\n"                                                             # 6
    "def render(segments):\n"                                        # 7
    "    lines = []\n"                                               # 8
    "    for segment in segments:\n"                                 # 9
    '        lines.append(f"{segment.speaker}: {segment.words}")\n'  # 10
    '    return "\\n".join(lines)\n'                                 # 11
)
FINAL = BASE + (
    "\n"                                                             # 12
    "\n"                                                             # 13
    "def agent_lines(text):\n"                                       # 14
    '    return [line for line in text.split("\\n")\n'               # 15
    '            if line.startswith("Agent: ")]\n'                   # 16
)

_git = functools.partial(run_git_out,
                         config=("user.email=t@t", "user.name=t"))


def _tree(tmp_path: Path) -> tuple[Path, str]:
    tree = tmp_path / "repo"
    tree.mkdir()
    _git(tree, "init", "-q")
    (tree / PATH).write_text(BASE)
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    base = _git(tree, "rev-parse", "HEAD")
    (tree / PATH).write_text(FINAL)
    _git(tree, "commit", "-qam", "final")
    return tree, base


def _cite(a: int, quote: str) -> dict:
    return {"path": PATH, "line_start": a, "line_end": a, "quote": quote}


AT = _cite(16, 'if line.startswith("Agent: ")]')
SOURCE = _cite(3, "self.speaker = speaker")
WITNESS = _cite(10, 'lines.append(f"{segment.speaker}: {segment.words}")')
READ = {"token": "Agent: ", "source": SOURCE, "witness": WITNESS,
        "misread": "Agent: please hold, says the customer",
        "misread_kind": "false_match"}
ENTRY = {"checklist_index": 1, "part": "t.py:12 — lines 12–16 this run added",
         "member_of": 0, "path": PATH, "line": 12, "end": 16,
         "addition": True, "decisions": True}


def _decision(text_read: dict | None = READ, at: dict = AT) -> dict:
    d = {"at": at, "handles": "a line the agent spoke", "excluded_by": [],
         "failure": "none", "asked_by": []}
    if text_read is not None:
        d["text_read"] = text_read
    return d


def _part(decisions: list) -> dict:
    return {"requirement": "hunk", "kind": "static", "status": "met",
            "checklist_index": 1, "cites": [AT], "decisions": decisions}


def test_a_witnessed_text_read_is_a_surface_break(leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    breaks = leerie._delivery_breaks(_part([_decision()]), ENTRY, tree, "")
    assert breaks == [{"rule": "surface", "path": PATH, "at": [16, 16],
                       "excluded": [[PATH, 3, 3], [PATH, 10, 10]]}]
    key = leerie._delivery_break_key(breaks[0])
    d = leerie._delivery_decide_hunk
    assert d(_part([_decision()]), ENTRY, tree, "",
             checks={key: True}) == "unmet"
    assert d(_part([_decision()]), ENTRY, tree, "",
             checks={key: False}) == "met"


def test_a_missed_match_breaks_too(leerie, tmp_path):
    tree, _ = _tree(tmp_path)
    read = {**READ, "misread": "Agent - one moment",
            "misread_kind": "missed_match"}
    [b] = leerie._delivery_breaks(_part([_decision(read)]), ENTRY, tree, "")
    assert b["rule"] == "surface"


@pytest.mark.parametrize("change", [
    pytest.param(None, id="no-text-read"),
    pytest.param({"witness": None}, id="no-witness"),
    pytest.param({"witness": _cite(10, "lines.append(nothing_like_this)")},
                 id="witness-not-on-head"),
    pytest.param({"source": {"path": "RECORD", "line_start": 0,
                             "line_end": 0,
                             "quote": "self.speaker = speaker"}},
                 id="source-not-a-file-cite"),
    pytest.param({"source": _cite(3, "self.speaker = speakers_flag")},
                 id="source-not-on-head"),
    pytest.param({"token": "Customer: "}, id="token-not-in-at"),
    pytest.param({"token": "  "}, id="empty-token"),
    pytest.param({"misread": ""}, id="empty-misread"),
    pytest.param({"misread": "please hold"}, id="false-match-without-token"),
    pytest.param({"misread_kind": "missed_match"},
                 id="missed-match-holding-token"),
    pytest.param({"misread_kind": "sometimes"}, id="unknown-kind"),
])
def test_a_read_short_of_a_verified_witness_breaks_nothing(leerie, tmp_path,
                                                           change):
    """A verified source alone is no violation (#487 pre-registration 8);
    every piece the rule checks, missing or false, leaves the hunk met."""
    tree, _ = _tree(tmp_path)
    read = None if change is None else {**READ, **change}
    part = _part([_decision(read)])
    assert leerie._delivery_breaks(part, ENTRY, tree, "") == []
    assert leerie._delivery_decide_hunk(part, ENTRY, tree, "") == "met"


def test_the_break_check_is_shown_the_source_and_the_witness(leerie,
                                                             tmp_path):
    """Its whole input is code's: the rule's text and the lines read from
    HEAD — the decision, the typed source and the witness — never what the
    judge wrote (its token, misread, handles, quotes) nor the item."""
    tree, _ = _tree(tmp_path)
    [b] = leerie._delivery_breaks(_part([_decision()]), ENTRY, tree, "")
    got = leerie._delivery_break_prompt(b, ENTRY, tree)
    assert leerie.DELIVERY_BREAK_RULES["surface"] in got
    assert leerie.DELIVERY_BREAK_RULES["defensive"] not in got
    lines = FINAL.split("\n")
    src = got.index("TYPED SOURCE")
    wit = got.index("WITNESS")
    assert src < wit
    assert "\n3| " + lines[2] in got[src:wit]
    assert "\n10| " + lines[9] in got[wit:]
    assert "\n16| " + lines[15] in got
    assert "CITED CODE" not in got
    for leak in ("please hold", "the agent spoke", ITEM["item"]):
        assert leak not in got


def _run(leerie, tmp_path, monkeypatch, decisions: list,
         check: bool = True) -> tuple[list, dict, list]:
    tree, base = _tree(tmp_path)
    st = leerie.State(tmp_path / ".leerie", "txt")
    st.data = {"task": "label the agent's lines", "worker_count": 0,
               "required_items": [ITEM], **per_repo(base_sha=base)}
    st.save()
    checks: list = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": "run_decisions", "set": "the run's code",
                              "members": [], "searches": []}]}
        if kw["schema_key"] == "delivery_break_check":
            checks.append(kw)
            return {"violates": check, "reason": "r"}
        asked = [int(x) for x in re.findall(r'"checklist_index": (\d+)',
                                            kw["user_prompt"])]
        parts = [{"requirement": "item", "kind": "static", "status": "met",
                  "checklist_index": 0, "cites": [AT]}]
        if 1 in asked:
            parts.append(_part(decisions))
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    unmet, _, _ = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], tree, st,
        dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, "pre",
        item_details=details))
    return unmet, details, checks


def test_a_judges_met_on_a_witnessed_text_read_is_confirmed_unmet(
        leerie, tmp_path, monkeypatch):
    """Real path: the judge says `met` on every part and lists the decision
    with its witness; the break check, shown the source and the witness,
    confirms; code confirms the item unmet in every sample, citing the
    decision. Without the rule the hunk is met."""
    unmet, details, checks = _run(leerie, tmp_path, monkeypatch,
                                  [_decision()])
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["unmet_votes"] == 3
    cited = [c["line_start"] for p in details[0]["unmet_parts"]
             for c in p["cites"]]
    assert 16 in cited
    assert len(checks) == 3
    for kw in checks:
        assert ("\n10| " + FINAL.split("\n")[9]) in kw["user_prompt"]
        assert leerie.DELIVERY_BREAK_RULES["surface"] in kw["user_prompt"]


def test_a_text_read_its_check_withdraws_is_met(leerie, tmp_path,
                                                monkeypatch):
    unmet, details, checks = _run(leerie, tmp_path, monkeypatch,
                                  [_decision()], check=False)
    assert unmet == []
    assert details.get(0, {}).get("unmet_votes", 0) == 0
    assert len(checks) == 1


def test_a_text_read_with_no_witness_is_never_checked(leerie, tmp_path,
                                                      monkeypatch):
    unmet, details, checks = _run(leerie, tmp_path, monkeypatch,
                                  [_decision({**READ, "witness": None})])
    assert unmet == [] and checks == []


def test_relative_cites_cover_every_decision_cite(leerie, tmp_path):
    cwd = tmp_path / "judge"
    task = {"path": "TASK", "line_start": 0, "line_end": 0,
            "quote": "carry it past"}
    d = {**_decision({**READ, "source": {**SOURCE, "path": f"{cwd}/{PATH}"},
                      "witness": {**WITNESS, "path": f"./{PATH}"}},
                     at={**AT, "path": f"{cwd}/{PATH}"}),
         "excluded_by": [{**SOURCE, "path": f"{cwd}/{PATH}"}],
         "asked_by": [task]}
    out = leerie._relative_cites({"item_index": 0, "parts": [
        {**_part([d]), "cites": [{**AT, "path": f"{cwd}/{PATH}"}]}]}, cwd)
    [od] = out["parts"][0]["decisions"]
    assert [od["at"]["path"], od["excluded_by"][0]["path"],
            od["text_read"]["source"]["path"],
            od["text_read"]["witness"]["path"],
            out["parts"][0]["cites"][0]["path"]] == [PATH] * 5
    assert od["asked_by"] == [task]
    assert sorted(od) == sorted(d)
