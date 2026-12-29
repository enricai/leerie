"""A ruling binds only the lines it rules on (DESIGN §8 *Reads that split
on unchanged lines*, rule 3; #1449).

A split question over three lines was answered `yes` for one of them
(`task_asks` `part`), and leerie stood the ruling on, carried and handed
all three, so re-drive fixers changed the two lines the ruling had
cleared. The resolver now names the lines a `yes` binds (`lines_required`)
and every reader of the ruling — its standing, its carry, the reads it
decides, the hand-off — reads only those. Driven through the real
`_delivery_judge_unmet` → `_settle_reading_splits` path, with only the
worker calls and the resolver's checkout stubbed.
"""
import asyncio
import contextlib
import subprocess

FILES = {"src/ruled.py": "from .lib import thing",
         "tests/cleared_a.py": "import data from '../../data.json'",
         "tests/cleared_b.py": "import more from '../../more.json'"}
ITEM = "imports of source modules use the alias"


def _commit(tree, files):
    for name, text in files.items():
        p = tree / name
        if text is None:
            subprocess.run(["git", "-C", str(tree), "rm", "-q", name],
                           check=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n")
        subprocess.run(["git", "-C", str(tree), "add", name], check=True)
    subprocess.run(["git", "-C", str(tree), "-c", "user.email=t@t", "-c",
                    "user.name=t", "commit", "-q", "--allow-empty", "-m",
                    "c"], check=True)


def _vote(met, files=tuple(FILES)):
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": f"{f} uses the alias",
                       "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0,
                       "cites": [{"path": f, "line_start": 1, "line_end": 1,
                                  "quote": FILES[f]}]}
                      for f in files]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, lines_required=(1,),
                 carried="no"):
        self.leerie = leerie
        self.tree = tmp_path / "t"
        self.tree.mkdir()
        subprocess.run(["git", "init", "-q", str(self.tree)], check=True)
        _commit(self.tree, FILES)
        self.st = leerie.State(tmp_path / "s", "r")
        self.st.data = {"task": "Use the alias for source imports.",
                        "worker_count": 0}
        self.prompts: list[str] = []
        self.draws: list[dict] = []
        self.n = 0

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                self.prompts.append(kw["user_prompt"])
                carry = "intent-carry-" in kw["sid"]
                ans = carried if carry else "yes"
                return {"decision": f"{ans}: only the source import",
                        "answer": ans, "task_asks": "part",
                        "base_has_it": False, "status": "settled",
                        "lines_required": ([] if ans == "no"
                                           else list(lines_required)),
                        "evidence": [{"source": "task",
                                      "quote": "Use the alias",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def read(self, votes, change=None):
        self.n += 1
        _commit(self.tree, change or {f"other{self.n}.txt": str(self.n)})
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        details: dict = {}
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            "task", [{"item": ITEM}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details=details))
        assert self.draws == []
        return unmet, details.get(0) or {}

    def questions(self, prefix):
        return {q: v for q, v in self.st.data["intent_questions"].items()
                if q.startswith(prefix)}


def _split(w):
    U, M = (lambda: _vote(False)), (lambda: _vote(True))
    assert [u["item_index"] for u in w.read([U(), U(), U()])[0]] == [0]
    return w.read([M()])


def test_a_part_ruling_hands_only_the_line_it_requires_changed(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    unmet, d = _split(w)
    # The question numbered its three lines for the resolver.
    assert "[1] src/ruled.py:\nfrom .lib import thing" in w.prompts[0]
    assert "[3] tests/cleared_b.py:" in w.prompts[0]
    (entry,) = unmet
    assert entry["item_index"] == 0
    assert "src/ruled.py: from .lib import thing" in entry["evidence"]
    assert "cleared" not in entry["evidence"]
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/ruled.py"]
    assert d["reading_split"]["verdict"] == "unmet"


def test_an_unmet_draw_is_handed_only_the_ruled_lines_and_its_new_ones(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    _split(w)
    extra = {"path": "src/extra.py", "line_start": 1, "line_end": 1,
             "quote": "from ..up import other"}
    vote = _vote(False)
    vote["parts"].append({"requirement": "src/extra.py uses the alias",
                          "kind": "static", "status": "unmet",
                          "checklist_index": 0, "cites": [extra]})
    unmet, d = w.read([vote] * 3,
                      change={"src/extra.py": "from ..up import other"})
    (entry,) = unmet
    assert "cleared" not in entry["evidence"]
    assert [c["path"] for p in d["unmet_parts"] for c in p["cites"]] == [
        "src/ruled.py", "src/extra.py"]
    assert d["reading_split"]["drawn"] == "unmet"


def test_a_verdict_naming_no_lines_binds_every_line_asked(
        leerie, tmp_path, monkeypatch):
    # A verdict recorded before the resolver typed the numbers, or a
    # person's answer: the whole question, as asked.
    w = World(leerie, tmp_path, monkeypatch)
    w.read([_vote(False)] * 3)
    w.read([_vote(True)])
    (qid, q), = w.questions("intent-split-").items()
    del q["verdict"]["lines_required"]
    assert leerie._ruled_scope(w.st, qid) is q["context"]
    q["verdict"]["lines_required"] = [1]
    w.st.data.setdefault("answers", {})[qid] = "yes"
    assert leerie._ruled_scope(w.st, qid) is q["context"]
    del w.st.data["answers"][qid]
    assert [x["path"] for x in leerie._ruled_scope(w.st, qid)["lines"]] == [
        "src/ruled.py"]


def test_cleared_lines_alone_are_not_decided_or_carried(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    _split(w)
    (ruling,) = w.questions("intent-split-")
    # The ruled line's file is gone; the cleared lines are untouched. A read
    # quoting only them is not decided by the ruling, and the ruling carries
    # nothing: they are unruled lines, so their split with the met read is
    # its own question, about them alone.
    unmet, d = w.read([_vote(False, files=("tests/cleared_a.py",
                                           "tests/cleared_b.py"))] * 3,
                      change={"src/ruled.py": None})
    assert w.questions("intent-carry-") == {}
    assert d["reading_split"]["qid"] != ruling
    new = w.questions("intent-split-")[d["reading_split"]["qid"]]
    assert [x["path"] for x in new["context"]["lines"]] == [
        "tests/cleared_a.py", "tests/cleared_b.py"]


def test_a_carried_ruling_asks_only_about_its_own_lines(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    _split(w)
    unmet, d = w.read([_vote(True)],
                      change={"src/ruled.py": "from .lib import thing  # x"})
    (cid, cq), = w.questions("intent-carry-").items()
    assert [x["path"] for x in cq["context"]["lines"]] == ["src/ruled.py"]
    assert "cleared" not in cq["question"]
    # Carried question answered `no`: the met read stands.
    assert unmet == [] and "reading_split" not in d


def test_lines_required_is_checked_against_the_lines_listed(leerie):
    f = leerie._lines_required_issues
    assert f({"answer": "yes", "lines_required": [1, 3]}, 3) == []
    assert f({"answer": "no", "lines_required": []}, 3) == []
    assert f({"answer": "no", "lines_required": []}, 0) == []
    assert f({"answer": "yes", "lines_required": []}, 0) == []
    assert f({"answer": "yes", "lines_required": [4]}, 3)[0].startswith(
        "LINES_REQUIRED: [4]")
    assert f({"answer": "yes", "lines_required": [0]}, 3)[0].startswith(
        "LINES_REQUIRED: [0]")
    assert "none named on a yes" in f(
        {"answer": "yes", "lines_required": []}, 3)[0]
    assert f({"answer": "yes"}, 3) == []


def test_lines_witness_is_checked_against_the_lines_listed(leerie):
    # Rule 3 (#1472): the lines that only show the item unmet elsewhere are
    # typed as the required ones are, and never both.
    f = leerie._lines_required_issues
    ok = {"answer": "no", "lines_required": [], "lines_witness": [2]}
    assert f(ok, 3) == []
    assert f({**ok, "lines_witness": [4]}, 3)[0].startswith(
        "LINES_WITNESS: [4]")
    assert f({**ok, "lines_witness": [0]}, 3)[0].startswith(
        "LINES_WITNESS: [0]")
    assert f({"answer": "yes", "lines_required": [1, 2],
              "lines_witness": [2, 3]}, 3)[0].startswith(
        "LINES_WITNESS: [2] — also in lines_required")


def test_a_no_settles_every_line_but_its_witnesses(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    w.read([_vote(False)] * 3)
    w.read([_vote(True)])
    (qid, q), = w.questions("intent-split-").items()
    asked = [x["path"] for x in q["context"]["lines"]]
    q["verdict"].update(answer="no", lines_required=[], lines_witness=[1])
    got = leerie._ruled_scope(w.st, qid)
    assert [x["path"] for x in got["lines"]] == asked[1:]
    assert [c["path"] for p in got["unmet_parts"] for c in p["cites"]] == (
        asked[1:])
    # No witnesses: the `no` is about every line, as asked.
    q["verdict"]["lines_witness"] = []
    assert leerie._ruled_scope(w.st, qid) is q["context"]
    # A person's `no` names no lines: every line.
    q["verdict"]["lines_witness"] = [1]
    w.st.data.setdefault("answers", {})[qid] = "no"
    assert leerie._ruled_scope(w.st, qid) is q["context"]


def test_the_resolver_is_told_to_type_witness_lines(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    _split(w)
    assert "In `lines_witness`, name the numbers of those lines that need " \
        "not change themselves but show the task's requirement unmet at " \
        "other code" in w.prompts[0]
