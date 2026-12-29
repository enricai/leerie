"""A constraint's claim that moves past the lines a kept change fixed is a
reading question (DESIGN §8 *Reads that split on unchanged lines*, rule 7;
#1472), and a line cited as evidence of a break elsewhere is settled by no
`no` (rule 3's `lines_witness`).

A whole-change constraint was read unmet on every commit while what it
cited widened round over round, partly onto lines on the base the run never
wrote; it never split and nothing set it aside, so the resolver was never
asked whether the task reaches those lines, and the re-drive chased them.
Driven through the real `_delivery_judge_unmet` → `_settle_reading_splits`
path, with only the worker calls and the resolver's checkout stubbed.
"""
import asyncio
import contextlib
import json

from tests.conftest import run_git_out

ITEM = "functions declare their return types"


def _commit(tree, files):
    for name, text in files.items():
        p = tree / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n")
        run_git_out(tree, "add", name)
    run_git_out(tree, "commit", "-q", "--allow-empty", "-m", "c",
                config=("user.email=t@t", "user.name=t"))
    return run_git_out(tree, "rev-parse", "HEAD")


def _vote(met, cites):
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": f"{path} declares its return type",
                       "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0,
                       "cites": [{"path": path, "line_start": 1,
                                  "line_end": 1, "quote": quote}]}
                      for path, quote in cites]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, kind="process",
                 answer="no", lines_required=(), lines_witness=()):
        self.leerie = leerie
        self.tree = tmp_path / "t"
        self.tree.mkdir()
        run_git_out(self.tree, "init", "-q")
        self.base = _commit(self.tree, {"src/keep.ts": "const k = 1;"})
        self.st = leerie.State(tmp_path / "s", "r")
        self.st.data = {"task": "Every function declares its return type.",
                        "worker_count": 0,
                        "repos": {leerie._repo_alias(): {
                            "base_sha": self.base}}}
        (self.st.run_dir / "plan.json").write_text(json.dumps(
            {"subtasks": {"s1": {"claims": {"items": [
                {"item_index": 0, "kind": kind}]}}}}))
        self.prompts: list[str] = []
        self.draws: list[dict] = []
        self.answer = answer
        self.lines_required = list(lines_required)
        self.lines_witness = list(lines_witness)

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                self.prompts.append(kw["user_prompt"])
                ans = self.answer
                return {"decision": f"{ans}.", "answer": ans,
                        "task_asks": "part", "base_has_it": False,
                        "status": "settled",
                        "lines_required": ([] if ans == "no"
                                           else self.lines_required),
                        "lines_witness": self.lines_witness,
                        "evidence": [{"source": "task",
                                      "quote": "Every function declares",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, self.base
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def read(self, votes, change):
        _commit(self.tree, change)
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        details: dict = {}
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            "task", [{"item": ITEM}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details=details))
        assert self.draws == []
        return unmet, details.get(0) or {}

    def questions(self):
        return {q: v for q, v in
                (self.st.data.get("intent_questions") or {}).items()
                if v.get("source") == "split"}


A0 = "export function a() {}"
A1 = "export function a(): void {}"
B0 = "export function b() {}"
C0 = "export function c() {}"


def _widen(w, extra=()):
    """Read unmet on the run's `a`; a kept change fixes it and adds `b` (and
    `extra`); the next read is unmet on `b` (and `extra`) alone."""
    unmet, _d = w.read([_vote(False, [("src/a.ts", A0)])] * 3,
                       {"src/a.ts": A0})
    assert [u["item_index"] for u in unmet] == [0]
    assert w.prompts == []
    files = {"src/a.ts": A1, "src/b.ts": B0, **dict(extra)}
    return w.read([_vote(False, [("src/b.ts", B0), *extra])] * 3, files)


def test_a_claim_that_moves_past_fixed_lines_is_asked_and_its_no_settles(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    unmet, d = _widen(w)
    (q,) = w.questions().values()
    assert [x["path"] for x in q["context"]["lines"]] == ["src/b.ts"]
    assert [x["text"] for x in q["context"]["widened_from"]] == [A0]
    assert len(w.prompts) == 1
    assert "[1] was written by this run" in w.prompts[0]
    assert f"src/a.ts: {A0}" in w.prompts[0]
    assert "[1] src/b.ts:\n" + B0 in w.prompts[0]
    # The `no` keeps the item met: no further round is charged to it.
    assert unmet == []
    assert d["reading_split"]["decision"] == "no"
    assert d["reading_split"]["verdict"] == "met"


def test_a_yes_hands_only_the_lines_it_requires_changed(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="yes",
              lines_required=(2,))
    unmet, d = _widen(w, extra=[("src/c.ts", C0)])
    (entry,) = unmet
    assert "src/c.ts: " + C0 in entry["evidence"]
    assert "src/b.ts" not in entry["evidence"]
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/c.ts"]


def test_a_rolled_back_read_is_no_fixed_line(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    w.read([_vote(False, [("src/a.ts", A0)])] * 3, {"src/a.ts": A0})
    # The commit the earlier read was made on is rolled back.
    run_git_out(w.tree, "reset", "-q", "--hard", w.base)
    unmet, d = w.read([_vote(False, [("src/b.ts", B0)])] * 3,
                      {"src/b.ts": B0})
    assert w.questions() == {} and w.prompts == []
    assert [u["item_index"] for u in unmet] == [0]
    assert "reading_split" not in d


def test_a_claim_whose_lines_were_not_changed_is_not_asked(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    w.read([_vote(False, [("src/a.ts", A0)])] * 3, {"src/a.ts": A0})
    unmet, _d = w.read(
        [_vote(False, [("src/a.ts", A0), ("src/b.ts", B0)])] * 3,
        {"src/b.ts": B0})
    assert w.questions() == {} and w.prompts == []
    assert [u["item_index"] for u in unmet] == [0]


def test_a_deliverable_item_is_not_asked(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, kind="deliverable")
    unmet, _d = _widen(w)
    assert w.questions() == {} and w.prompts == []
    assert [u["item_index"] for u in unmet] == [0]


KEEP = "const k = 1;"  # on the base: the run never wrote it


def test_a_line_the_run_did_not_write_asks_nothing_by_itself(
        leerie, tmp_path, monkeypatch):
    # The first unmet read quotes only an unchanged base line, cited as the
    # evidence of a break elsewhere (an unchanged caller of what the run
    # changed). Nothing was fixed and moved past, so no question is asked
    # and the item stays unmet: a base line never by itself turns an unmet
    # item met (#1472 review).
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    unmet, d = w.read([_vote(False, [("src/keep.ts", KEEP)])] * 3,
                      {"src/a.ts": A0})
    assert w.questions() == {} and w.prompts == []
    assert [u["item_index"] for u in unmet] == [0]
    assert "reading_split" not in d
    assert [c["quote"] for p in d["unmet_parts"] for c in p["cites"]] == [
        KEEP]


def test_a_widening_marks_base_lines_and_does_not_steer(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _widen(w, extra=[("src/keep.ts", KEEP)])
    (prompt,) = w.prompts
    assert "[1] was written by this run" in prompt
    assert "[2] is on that commit, not written by this run" in prompt
    assert "Weigh" not in prompt and "the commit the run started from " \
        "writes" not in prompt
    (q,) = w.questions().values()
    assert q["question"].endswith(
        "The read above quotes lines outside them.\nDoes the task require "
        "the run not to do what these lines do, so the code must change?")


def test_a_no_whose_line_is_evidence_elsewhere_keeps_the_item_unmet(
        leerie, tmp_path, monkeypatch):
    # A widened read quotes the run's `b` and the unchanged base line; the
    # resolver answers `no` (neither line itself must change) but types the
    # base line a witness of a break at other code. The `no` settles `b`
    # only: the read stands unmet on the witness, which is still handed.
    w = World(leerie, tmp_path, monkeypatch, answer="no",
              lines_witness=(2,))
    unmet, d = _widen(w, extra=[("src/keep.ts", KEEP)])
    (q,) = w.questions().values()
    assert [x["path"] for x in q["context"]["lines"]] == [
        "src/b.ts", "src/keep.ts"]
    assert [u["item_index"] for u in unmet] == [0]
    assert "reading_split" not in d
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/keep.ts"]
    # A later read quoting only `b` is covered by the `no`; one quoting the
    # witness again is not.
    unmet, d = w.read([_vote(False, [("src/b.ts", B0)])] * 3, {"y.txt": "1"})
    assert unmet == [] and d["reading_split"]["verdict"] == "met"
    unmet, d = w.read([_vote(False, [("src/keep.ts", KEEP)])] * 3,
                      {"z.txt": "1"})
    assert [u["item_index"] for u in unmet] == [0]
    assert "reading_split" not in d


def test_a_no_typing_every_line_a_witness_settles_nothing(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no",
              lines_witness=(1,))
    unmet, d = _widen(w)
    assert len(w.questions()) == 1
    assert [u["item_index"] for u in unmet] == [0]
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/b.ts"]
    # No standing ruling: the next read of `b` is judged on its own.
    unmet, _d = w.read([_vote(False, [("src/b.ts", B0)])] * 3,
                       {"y.txt": "1"})
    assert [u["item_index"] for u in unmet] == [0]


def test_a_part_on_lines_a_no_settled_is_never_handed(
        leerie, tmp_path, monkeypatch):
    # A deliverable item, so only the split rule asks: unmet then met on
    # the same line splits, and the resolver settles `no`.
    w = World(leerie, tmp_path, monkeypatch, kind="deliverable",
              answer="no")
    w.read([_vote(False, [("src/a.ts", A0)])] * 3, {"src/a.ts": A0})
    w.read([_vote(True, [("src/a.ts", A0)])], {"x.txt": "1"})
    assert len(w.questions()) == 1
    # A draw quoting the settled line and one more stands on the new one.
    unmet, d = w.read(
        [_vote(False, [("src/a.ts", A0), ("src/b.ts", B0)])] * 3,
        {"src/b.ts": B0})
    assert [u["item_index"] for u in unmet] == [0]
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/b.ts"]


def test_a_split_no_on_a_witness_line_leaves_its_reads_unmet(
        leerie, tmp_path, monkeypatch):
    # Rule 3 holds for a split as well: unmet then met on the same base
    # line splits; the resolver answers `no` and types the line a witness of
    # a break elsewhere, so the `no` settles nothing and a later unmet read
    # of that line stands, its part handed.
    w = World(leerie, tmp_path, monkeypatch, kind="deliverable",
              answer="no", lines_witness=(1,))
    w.read([_vote(False, [("src/keep.ts", KEEP)])] * 3, {"x.txt": "0"})
    w.read([_vote(True, [("src/keep.ts", KEEP)])], {"x.txt": "1"})
    assert len(w.questions()) == 1
    unmet, d = w.read([_vote(False, [("src/keep.ts", KEEP)])] * 3,
                      {"x.txt": "2"})
    assert [u["item_index"] for u in unmet] == [0]
    assert "reading_split" not in d
    assert [c["quote"] for p in d["unmet_parts"] for c in p["cites"]] == [
        KEEP]


def test_the_same_text_at_another_line_is_still_handed(
        leerie, tmp_path, monkeypatch):
    # A line is its place, never its text (#1448): a `no` on line 1 settles
    # nothing about line 2 holding the same text.
    w = World(leerie, tmp_path, monkeypatch, kind="deliverable",
              answer="no")
    w.read([_vote(False, [("src/a.ts", A0)])] * 3, {"src/a.ts": A0})
    w.read([_vote(True, [("src/a.ts", A0)])], {"x.txt": "1"})
    vote = _vote(False, [("src/a.ts", A0)])
    vote["parts"].append({"requirement": "line 2 declares its return type",
                          "kind": "static", "status": "unmet",
                          "checklist_index": 0,
                          "cites": [{"path": "src/a.ts", "line_start": 2,
                                     "line_end": 2, "quote": A0}]})
    unmet, d = w.read([vote] * 3, {"src/a.ts": A0 + "\n" + A0})
    assert [u["item_index"] for u in unmet] == [0]
    assert [(c["path"], c["line_start"]) for p in d["unmet_parts"]
            for c in p["cites"]] == [("src/a.ts", 2)]


def _unbound_at_several(leerie, monkeypatch):
    """`_settle_reading_splits` reads as an unbound pass over several
    repositories: `_multi_repo` is true where it asks, and nothing binds a
    repository, so it has no one base."""
    import sys
    several = leerie._multi_repo
    monkeypatch.setattr(leerie, "_multi_repo", lambda: (
        sys._getframe(1).f_code.co_name == "_settle_reading_splits"
        or several()))
    assert leerie._BOUND_REPO.get() is None


def test_an_unbound_pass_at_several_repositories_still_asks_a_widening(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, answer="no")
    _unbound_at_several(leerie, monkeypatch)
    unmet, _d = _widen(w)
    assert len(w.questions()) == 1 and len(w.prompts) == 1
    # No base was read, so no line is said to be the run's or the base's.
    assert "written by this run" not in w.prompts[0]
    assert f"src/a.ts: {A0}" in w.prompts[0]
    assert unmet == []
