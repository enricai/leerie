"""Work the task names but makes optional is typed, asked once and disclosed,
never dropped silently (DESIGN §8 *Requirement coverage*, §6 *A PR that does
part of what its task names does not close the issue*, §11 source (g);
enricai/leerie#1405).

A run took a task whose report called its second gap "a recommendation"; the
classifier typed every gap-2 span `background`, the run did half the work and
its PR still said `Fixes <repo>#<n>`. Now such a span is `optional` with its
words quote-checked, the intent resolver is asked once whether the task
requires it, a `no` takes its item out and lists it in the PR, and the closing
section then references the issue without closing it.

Driven through the real `phase_classify` and the real renderers; only
`claude_p` and the resolver's checkout (`_intent_reading`) are stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import pytest

from tests.test_requirement_coverage import EFFORTS, MODELS, _state

TASK = """Fix the export issue reported in enricai/widgets#933.

1. Rows vanish when the file is large.

2. The progress log is noisy.

Gap 2 is a recommendation only.
"""
GAP2 = "2. The progress log is noisy."
QUOTE = "Gap 2 is a recommendation"


def _answer(quote: str = QUOTE, gap2: str = "optional") -> dict:
    disp = [
        {"span": "S1", "disposition": "no_requirement", "kind": "background",
         "reason": "intro"},
        {"span": "S2", "disposition": "items", "kind": "", "reason": "gap 1"},
        {"span": "S3", "disposition": gap2, "kind": "", "reason": "gap 2",
         "optional_quote": quote},
        {"span": "S4", "disposition": "no_requirement", "kind": "background",
         "reason": "note"},
    ]
    return {"categories": ["bug-fixing"], "span_dispositions": disp,
            "section_roles": [],
            "required_items": [
                {"span": "S2", "item": "large files keep every row",
                 "verifiability": "tree"},
                {"span": "S3", "item": "the progress log is quiet",
                 "verifiability": "tree"}],
            "fixes_issues": [{"reference": "enricai/widgets#933",
                              "repository": "enricai/widgets",
                              "number": 933}]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, answer="no",
                 status="settled", classifier=None):
        self.leerie = leerie
        self.st = _state(leerie, tmp_path, task=TASK)
        self.st.repo_root = tmp_path
        self.answer, self.status = answer, status
        self.classifier = list(classifier or [_answer()])
        self.classifier_prompts: list[str] = []
        self.resolver_prompts: list[str] = []

        async def fake(**kw):
            if kw["schema_key"] == "forbidden_command_extractor":
                return {"forbidden_commands": []}
            if kw["schema_key"] == "intent_resolver":
                self.resolver_prompts.append(kw["user_prompt"])
                return {"decision": f"{self.answer}: the report says so",
                        "answer": self.answer, "task_asks": "none",
                        "base_has_it": False, "status": self.status,
                        "evidence": [{"source": "task", "quote": QUOTE,
                                      "locator": "task"}]}
            self.classifier_prompts.append(kw["user_prompt"])
            return self.classifier[min(len(self.classifier_prompts),
                                       len(self.classifier)) - 1]
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield tmp_path, "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def classify(self):
        asyncio.run(self.leerie.phase_classify(
            TASK, self.st, dict(self.leerie.DEFAULT_CAPS), False, MODELS,
            EFFORTS))
        return self.st.data


def test_a_no_takes_the_item_out_lists_it_and_closes_nothing(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    data = w.classify()
    assert [i["span"] for i in data["required_items"]] == ["S2"]
    [rec] = data["optional_work"]
    qid = rec["qid"]
    assert qid.startswith("intent-optional-")
    assert rec == {"unit": "S3", "text": GAP2, "quote": QUOTE,
                   "item": "the progress log is quiet", "qid": qid}
    # The question carries the unit whole and the task's words.
    [prompt] = w.resolver_prompts
    assert f'"{GAP2}"' in prompt and f'"{QUOTE}"' in prompt
    assert data["intent_questions"][qid]["source"] == "optional"

    section = leerie._format_pr_end_state_section(data)
    named = section.index("## Named in the task, not done")
    closing = section.index("## Issues this PR fixes")
    assert named < closing
    assert f"> {GAP2}" in section[named:closing]
    assert f'The task\'s words: "{QUOTE}"' in section[named:closing]
    assert section.endswith(
        "## Issues this PR fixes\n\n" + leerie._PR_PARTIAL_FIX_LINE
        + "\n\nPart of enricai/widgets#933")
    assert "Fixes enricai/widgets#933" not in section
    # The host keeps exactly this text whole after a cut.
    assert leerie._format_pr_closing_section(data) == section[closing:]


def test_a_yes_keeps_the_item_and_the_issue_closes(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="yes")
    data = w.classify()
    assert [i["span"] for i in data["required_items"]] == ["S2", "S3"]
    assert data["optional_work"] == []
    section = leerie._format_pr_end_state_section(data)
    assert "## Named in the task, not done" not in section
    assert section.endswith(
        "## Issues this PR fixes\n\nFixes enricai/widgets#933")


def test_a_quote_the_task_does_not_hold_is_sent_back(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no",
              classifier=[_answer(quote="optional, the reporter said"),
                          _answer()])
    data = w.classify()
    assert len(w.classifier_prompts) == 2
    assert "D1_BAD_OPTIONAL_QUOTE: S3 —" in w.classifier_prompts[1]
    assert [r["unit"] for r in data["optional_work"]] == ["S3"]
    assert data["requirement_coverage"]["holes"] == {}


def test_the_quote_check_and_the_anchor_rule(leerie):
    units = {"spans": leerie._d1_split_spans(TASK), "sections": [],
             "reports": {}}
    good = _answer()
    assert leerie._d1_holes(good, units) == {}
    # The words may sit in another span of the task (S4 here).
    good["span_dispositions"][2]["optional_quote"] = " Gap 2  is a\nrecommendation "
    assert leerie._d1_holes(good, units) == {}
    for quote in ("", "a suggestion only"):
        bad = _answer(quote=quote)
        assert leerie._d1_holes(bad, units) == {
            "D1_BAD_OPTIONAL_QUOTE": ["S3"]}
    # An optional unit is an anchor: it needs exactly one item.
    bare = _answer()
    bare["required_items"].pop()
    assert leerie._d1_holes(bare, units) == {"D1_UNCOVERED": ["S3"]}
    # A `background` span with an item is still misanchored.
    bg = _answer(gap2="no_requirement")
    bg["span_dispositions"][2]["kind"] = "background"
    assert leerie._d1_holes(bg, units) == {"D1_MISANCHORED": ["S3"]}


def test_an_optional_report_section_is_settled_like_a_span(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    report = "# Finding\nRows vanish.\n## Later\nConsider quieting the log.\n"
    sections = leerie._d1_split_sections(report, "BUG.md", 1)
    units = {"spans": leerie._d1_split_spans(TASK), "sections": sections,
             "reports": {"BUG.md": [s["id"] for s in sections]}}
    result = {"section_roles": [
        {"section": "R1", "role": "requirement", "reason": "r"},
        {"section": "R2", "role": "optional", "reason": "r",
         "optional_quote": "Consider"}]}
    items = [{"span": "R1", "item": "rows kept"},
             {"span": "R2", "item": "quiet log"}]
    kept = asyncio.run(leerie._settle_optional_work(
        w.st, result, units, items, dict(leerie.DEFAULT_CAPS), MODELS,
        EFFORTS))
    assert kept == [{"span": "R1", "item": "rows kept"}]
    [rec] = w.st.data["optional_work"]
    assert (rec["unit"], rec["quote"], rec["item"]) == (
        "R2", "Consider", "quiet log")
    assert rec["text"] == sections[1]["text"]


def test_a_reclassify_asks_the_question_once(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    w.classify()
    w.classify()
    assert len(w.resolver_prompts) == 1
    assert [r["unit"] for r in w.st.data["optional_work"]] == ["S3"]


def test_an_open_question_stops_and_the_answer_applies_on_resume(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    w = World(leerie, tmp_path, monkeypatch, status="unsettled")
    with pytest.raises(SystemExit) as e:
        w.classify()
    assert e.value.code == leerie.EXIT_NEEDS_ANSWERS
    pending = json.loads(
        (w.st.path.parent / "pending-questions.json").read_text())
    [q] = pending["questions"]
    assert q["id"].startswith("intent-optional-")
    w.st.data.setdefault("answers", {})[q["id"]] = "yes"
    data = w.classify()
    assert [i["span"] for i in data["required_items"]] == ["S2", "S3"]
    assert data["optional_work"] == []


@pytest.mark.parametrize("optional_work,outcome,closes", [
    ([], "done", True),
    # An unconverged run's PR is a draft; it still closes (#759).
    ([], "unconverged", True),
    ([{"unit": "S3", "text": GAP2, "quote": QUOTE, "item": "x",
       "qid": "intent-optional-0"}], "done", False),
])
def test_the_closing_line_is_keyed_on_optional_work_alone(
        leerie, optional_work, outcome, closes):
    state = {"outcome": outcome, "optional_work": optional_work,
             "fixes_issues": [{"reference": "#5", "repository": None,
                               "number": 5}]}
    lines = leerie._pr_fixes_issue_lines(state)
    if closes:
        assert lines == ["Fixes #5"]
    else:
        assert lines == [leerie._PR_PARTIAL_FIX_LINE, "", "Part of #5"]


def test_a_question_the_next_draw_no_longer_asks_is_dropped(
        leerie, tmp_path, monkeypatch):
    """An open question of a draw that typed S3 optional, then a draw that
    types it `items`: the stale question is gone, so no later stop asks it
    and the PR does not list it."""
    monkeypatch.setattr(leerie, "_stop_for_intent_questions", lambda st: None)
    w = World(leerie, tmp_path, monkeypatch, status="unsettled",
              classifier=[_answer(), _answer(gap2="items")])
    data = w.classify()
    [qid] = [q for q, v in data["intent_questions"].items()
             if v["source"] == "optional"]
    assert [q["id"] for q in leerie._intent_open_questions(w.st)] == [qid]
    data = w.classify()
    assert [q for q, v in data["intent_questions"].items()
            if v["source"] == "optional"] == []
    assert leerie._intent_open_questions(w.st) == []
    assert [i["span"] for i in data["required_items"]] == ["S2", "S3"]
    assert data["optional_work"] == []
    assert "intent-optional-" not in leerie._format_pr_end_state_section(data)
