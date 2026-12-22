"""A quoted line is a place, not a string (DESIGN §8 *Reads that split on
unchanged lines are a reading of the task, asked once*, rules 1, 2, 4 and 5;
#1448).

An import-style item was read unmet on one relative import the run added to a
test file that already held eight base cases with the byte-identical line. A
later round rewrote the run's line, and the recheck read the item met. Leerie
read the quoted line as present because the base's copies held its text, so
the two reads "split", the question told the resolver the lines were
unchanged, and its `yes` vetoed every later met read: the run ended
`unconverged` on a tree that met the item.

Each test here builds that shape: the ruled construct at one place, and an
untouched copy of the same text at another place in the same file. They drive
the real `_delivery_judge_unmet` over a real run tree, with only the worker
calls (`claude_p`) and the resolver's checkout stubbed.
"""
from __future__ import annotations

from tests.stub_helpers import DELIVERY_CITED_FILE
from tests.test_split_ruling_follows_its_code import (BARE, RULED, SWALLOW,
                                                      World, _vote)

# The untouched copy: the same construct, byte for byte, in another function
# of the same file.
LEGACY = SWALLOW.replace("delivered_feature", "legacy_feature")
BOTH = SWALLOW + "\n\n" + LEGACY          # ruled place lines 4-5, copy 11-12
REWRITTEN = BARE + "\n\n" + LEGACY        # ruled place gone, copy at 8-9


def _base(w: World) -> None:
    w.commit(DELIVERY_CITED_FILE, BOTH)


def test_a_rewritten_ruled_line_is_not_kept_standing_by_its_copy(
        leerie, tmp_path, monkeypatch):
    """The `yes` ruling's own place was rewritten; the copy elsewhere holds
    its text. The next met read goes to the carried question about what is
    now in the ruled place, never to the old ruling."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes", carried="no")
    _base(w)
    root = w.ruled()
    w.commit(DELIVERY_CITED_FILE, REWRITTEN)
    unmet, d = w.judge([_vote(True, "    return lookup(value)", 2)])
    assert unmet == [] and "reading_split" not in d
    (cid, q), = w.questions(carried=True).items()
    assert q["context"]["carries"] == root
    # The carried lines are what replaced the ruled place, not the copy.
    assert [x["text"] for x in q["context"]["lines"]] == [
        "    return lookup(value)"]
    assert len(w.carries) == leerie.INTENT_CODE_CLAIM_SAMPLES
    assert len(w.rulings) == 1


def test_no_split_is_registered_on_a_line_the_diff_changed(
        leerie, tmp_path, monkeypatch):
    """An unmet read on the construct's place, the place rewritten, a met read
    quoting the untouched copy: the reads are of different lines, so no
    question claims they are unchanged and the met read stands."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes")
    _base(w)
    assert w.judge([_vote(False)] * 3)[0] == [0]
    w.commit(DELIVERY_CITED_FILE, REWRITTEN)
    unmet, d = w.judge([_vote(True, RULED, 8)])
    assert unmet == [] and "reading_split" not in d
    assert w.questions() == {} and w.rulings == []


def test_a_no_ruling_does_not_cover_the_same_text_at_another_place(
        leerie, tmp_path, monkeypatch):
    """A `no` settles the lines it ruled on. An unmet read quoting only the
    copy elsewhere is new evidence and stands."""
    w = World(leerie, tmp_path, monkeypatch, ruling="no")
    _base(w)
    w.ruled()
    w.commit("later.txt", "2\n")
    # The ruled place still stands, so the ruling does too.
    assert w.judge([_vote(False)] * 3)[0] == []
    unmet, d = w.judge([_vote(False, RULED, 11)] * 3)
    assert unmet == [0] and "reading_split" not in d
    assert len(w.rulings) == 1


def test_a_split_question_states_only_what_the_diff_shows(
        leerie, tmp_path, monkeypatch):
    """The ruled place unchanged, the code above it shifted by an unrelated
    edit: the reads split on the same line, carried through the diff to its
    new number, and the question says the diff leaves it in place."""
    w = World(leerie, tmp_path, monkeypatch, ruling="yes")
    _base(w)
    assert w.judge([_vote(False)] * 3)[0] == [0]
    w.commit(DELIVERY_CITED_FILE, "import log\n\n" + BOTH)
    unmet, _d = w.judge([_vote(True, RULED, 6)])
    assert unmet == [0]
    (_qid, q), = w.questions().items()
    assert "leaves every unmet line quoted above in its place, unchanged" \
        in q["question"]
    (x,) = q["context"]["lines"]
    assert (x["text"], x["first"], x["last"]) == (RULED, 4, 5)
