"""A `yes` ruling follows its code (DESIGN §8 *Reads that split on unchanged
lines are a reading of the task, asked once*, rule 5; #1404).

A constraint item forbidding defensive handling was read unmet 3 of 3 on a
lookup wrapped in a catch that swallowed its error; a later draw split it and
the resolver ruled `yes`: the task requires the run not to do what those lines
do. A repair round then moved the same lookup into a helper whose catch logs a
warning and swallows the error just the same. The ruling's bytes were gone, so
it no longer applied; the next read's break checks withdrew every decision
because the catch logs, and the item shipped met on the construct the ruling
forbade.

These drive the real `_delivery_judge_unmet` and `_ratchet_judge` over a real
run tree, with only the worker calls (`claude_p`) and the resolver's checkout
stubbed.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools

from tests.conftest import run_git_out
from tests.stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,
                                _delivery_tree)

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

ITEM = "Fix the root cause, with no defensive handling."
# The ruled construct, and two rewrites of it: the same swallow moved into a
# helper with a log line, and the swallow removed.
SWALLOW = ("def delivered_feature(value):\n"
           "    try:\n"
           "        return lookup(value)\n"
           "    except Exception:\n"
           "        return None\n")
RULED = "    except Exception:\n        return None"
LOGGED = ("def resolve(value):\n"
          "    try:\n"
          "        return lookup(value)\n"
          "    except Exception as err:\n"
          "        log.warning('lookup failed: %s', err)\n"
          "        return None\n\n\n"
          "def delivered_feature(value):\n"
          "    return resolve(value)\n")
BARE = "def delivered_feature(value):\n    return lookup(value)\n"
CARRIED = "still do what the ruling forbade"


def _vote(met: bool, quote: str = RULED, line: int = 4,
          path: str = DELIVERY_CITED_FILE) -> dict:
    return {"item_index": 0, "met": met, "evidence": f"met={met}",
            "parts": [{"requirement": "no defensive handling",
                       "kind": "static",
                       "status": "met" if met else "unmet",
                       "checklist_index": 0,
                       "cites": [{"path": path,
                                  "line_start": line,
                                  "line_end": line + quote.count("\n"),
                                  "quote": quote}]}]}


class World:
    def __init__(self, leerie, tmp_path, monkeypatch, ruling: str = "yes",
                 carried: str = "yes"):
        self.leerie = leerie
        self.st = leerie.State(tmp_path / "state", "r1404")
        self.tree = _delivery_tree(leerie._staging_path(self.st.run_dir))
        self.st.data = {"task": "Never fix it using defensive coding.",
                        "worker_count": 0,
                        "required_items": [{"item": ITEM}]}
        self.draws: list[dict] = []
        self.rulings: list[str] = []
        self.carries: list[str] = []
        self.commit(DELIVERY_CITED_FILE, SWALLOW)

        async def fake(**kw):
            if kw["schema_key"] == "delivery_enumerator":
                return {"sets": []}
            if kw["schema_key"] == "intent_resolver":
                is_carry = CARRIED in kw["user_prompt"]
                (self.carries if is_carry else self.rulings).append(
                    kw["user_prompt"])
                answer = carried if is_carry else ruling
                return {"decision": f"{answer}: the task forbids it",
                        "answer": answer, "task_asks": "all",
                        "base_has_it": False, "status": "settled",
                        "evidence": [{"source": "task",
                                      "quote": "Never fix it",
                                      "locator": "task"}]}
            return self.draws.pop(0)
        monkeypatch.setattr(leerie, "claude_p", fake)

        @contextlib.asynccontextmanager
        async def reading(st, at=None):
            yield self.tree, at or "HEAD"
        monkeypatch.setattr(leerie, "_intent_reading", reading)

    def commit(self, name: str, text: str) -> str:
        (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
        (self.tree / name).write_text(text)
        _git(self.tree, "add", "-A")
        _git(self.tree, "commit", "-qm", name)
        return _git(self.tree, "rev-parse", "HEAD")

    def judge(self, votes: list[dict]) -> tuple[list[int], dict]:
        self.draws[:] = [{"verdicts": [v]} for v in votes]
        details: dict = {}
        unmet, _n, _c = asyncio.run(self.leerie._delivery_judge_unmet(
            "t", [{"item": ITEM}], self.tree, self.st,
            dict(self.leerie.DEFAULT_CAPS), {}, {}, phase_label="final",
            item_details=details))
        assert self.draws == []
        return [u["item_index"] for u in unmet], details.get(0) or {}

    def ratchet(self, votes: list[dict], pre: str, post: str) -> dict:
        self.draws[:] = [{"verdicts": [{**v, "evidence_files": [
            DELIVERY_CITED_FILE]}]} for v in votes]
        out = asyncio.run(self.leerie._ratchet_judge(
            self.st, dict(self.leerie.DEFAULT_CAPS), {}, {}, self.tree, pre,
            post, {0: "prior"}, [0], typed_evidence=[], label="g1"))
        assert self.draws == []
        return out

    def ruled(self) -> str:
        """Unmet 3 of 3 on the swallow, then a met draw on the same code:
        the split, ruled `yes` or `no`. Returns the ruling's id."""
        assert self.judge([_vote(False)] * 3)[0] == [0]
        self.commit("other.txt", "1\n")
        self.judge([_vote(True)])
        (qid, _q), = self.questions().items()
        return qid

    def questions(self, carried: bool = False) -> dict:
        return {q: v for q, v in
                (self.st.data.get("intent_questions") or {}).items()
                if v.get("source") == "split"
                and bool((v.get("context") or {}).get("carries")) == carried}


def test_a_ruled_swallow_moved_into_a_helper_with_a_log_stays_unmet(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="yes")
    root = w.ruled()
    head = w.commit(DELIVERY_CITED_FILE, LOGGED)
    unmet, d = w.judge([_vote(True, "    return resolve(value)", 10)])
    assert unmet == [0]
    (cid, q), = w.questions(carried=True).items()
    ctx = q["context"]
    assert ctx["carries"] == root and ctx["at"] == head
    # A claim about the code: decided by a strict majority of draws.
    assert len(w.carries) == leerie.INTENT_CODE_CLAIM_SAMPLES
    assert RULED in w.carries[0] and "log.warning" in w.carries[0]
    assert d["reading_split"]["qid"] == cid
    assert (d["reading_split"]["drawn"], d["reading_split"]["verdict"]) == (
        "met", "unmet")
    # The target is the code in the ruled lines' place, cited where it is.
    quotes = [c["quote"] for p in d["unmet_parts"] for c in p["cites"]]
    assert quotes and all("log.warning" in x for x in quotes)
    lines = (w.tree / DELIVERY_CITED_FILE).read_text().split("\n")
    for p in d["unmet_parts"]:
        for c in p["cites"]:
            assert "\n".join(lines[c["line_start"] - 1:c["line_end"]]) == \
                c["quote"]
    # The same replacement on a later commit is not asked again.
    w.commit("later.txt", "2\n")
    assert w.judge([_vote(True, "    return resolve(value)", 10)])[0] == [0]
    assert len(w.carries) == leerie.INTENT_CODE_CLAIM_SAMPLES
    assert len(w.rulings) == 1


def test_a_replacement_that_removes_the_swallow_is_met(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="no")
    w.ruled()
    w.commit(DELIVERY_CITED_FILE, BARE)
    unmet, d = w.judge([_vote(True, "    return lookup(value)", 2)])
    assert unmet == [] and "reading_split" not in d
    assert len(w.carries) == leerie.INTENT_CODE_CLAIM_SAMPLES
    # A carried `no` is no ruling that the task allows those lines: an
    # unmet draw quoting exactly them is not settled met by it (it splits
    # with the met read on the same lines, a question of its own).
    (cid, _q), = w.questions(carried=True).items()
    w.commit("later.txt", "2\n")
    unmet, d = w.judge([_vote(False, "    return lookup(value)", 2)] * 3)
    assert unmet == [0]
    assert d["reading_split"]["qid"] not in (cid, *w.questions(carried=True))


def test_a_second_rewrite_is_carried_from_the_ruling_again(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="yes")
    root = w.ruled()
    w.commit(DELIVERY_CITED_FILE, LOGGED)
    assert w.judge([_vote(True, "    return resolve(value)", 10)])[0] == [0]
    w.commit(DELIVERY_CITED_FILE, LOGGED.replace("log.warning", "log.error"))
    assert w.judge([_vote(True, "    return resolve(value)", 10)])[0] == [0]
    carried = w.questions(carried=True)
    assert len(carried) == 2
    assert {q["context"]["carries"] for q in carried.values()} == {root}
    assert len(w.carries) == 2 * leerie.INTENT_CODE_CLAIM_SAMPLES


def test_a_partly_rewritten_ruling_is_carried_only_from_the_ruling(
        leerie, tmp_path, monkeypatch):
    """A ruling on two places, one of which survives the rewrites: each
    rewrite is one question carried from the ruling, never a second one
    carried from the first carried question (whose surviving line also
    stands at the ruling's commit)."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="yes")
    head_line = SWALLOW.split("\n")[0]

    def two(met: bool) -> dict:
        v = _vote(met)
        v["parts"][0]["cites"].append({"path": DELIVERY_CITED_FILE,
                                       "line_start": 1, "line_end": 1,
                                       "quote": head_line})
        return v
    assert w.judge([two(False)] * 3)[0] == [0]
    w.commit("other.txt", "1\n")
    w.judge([two(True)])
    (root, _q), = w.questions().items()
    for n, swallow in enumerate(("    except ValueError:\n        return None",
                                 "    except KeyError:\n        return None")):
        w.commit(DELIVERY_CITED_FILE, SWALLOW.replace(RULED, swallow))
        assert w.judge([_vote(True, head_line, 1)])[0] == [0]
        carried = w.questions(carried=True)
        assert len(carried) == n + 1
        assert {q["context"]["carries"] for q in carried.values()} == {root}


def test_a_ruling_whose_file_is_gone_carries_nothing(
        leerie, tmp_path, monkeypatch):
    """Nothing is in the ruled lines' place: the read stands, and no
    question is asked."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="yes")
    w.ruled()
    _git(w.tree, "rm", "-q", DELIVERY_CITED_FILE)
    _git(w.tree, "commit", "-qm", "rm")
    w.commit("src/other.py", BARE)
    unmet, d = w.judge([_vote(True, "    return lookup(value)", 2,
                              "src/other.py")])
    assert unmet == [] and "reading_split" not in d
    assert w.carries == [] and w.questions(carried=True) == {}


def test_a_no_ruling_is_not_carried(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch, ruling="no")
    w.ruled()
    w.commit(DELIVERY_CITED_FILE, LOGGED)
    unmet, d = w.judge(
        [_vote(False, "        log.warning('lookup failed: %s', err)", 5)] * 3)
    assert unmet == [0] and "reading_split" not in d
    assert w.carries == [] and w.questions(carried=True) == {}


def test_a_round_that_only_rewrites_ruled_code_is_not_its_regression(
        leerie, tmp_path, monkeypatch):
    """The ruling stood at the round's start, so the item was unmet there
    under it: the round that moved the swallow into a helper brought nothing
    in, and is not rolled back for it."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="yes")
    w.ruled()
    pre = _git(w.tree, "rev-parse", "HEAD")
    post = w.commit(DELIVERY_CITED_FILE, LOGGED)
    out = w.ratchet([_vote(True, "    return resolve(value)", 10)] * 3,
                    pre, post)
    assert out["reading_split"]["0"]["verdict"] == "unmet"
    assert out["confirmed"] == []
    assert out["met_evidence"] == {}
