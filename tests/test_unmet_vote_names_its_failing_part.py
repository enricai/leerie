"""An unmet vote rests on a fact code checks (DESIGN §8 *Delivery
detection*; #669).

#669 (leerie 0.113.76): a required item "the fallback is removed from the
consult page only; two other paths are left untouched" was split by the
classifier into those two parts. The second is not the item's whole content,
so it was not `untouched_paths` and went to the delivery judge, which could
show it only by running `git diff` itself — a command no record code checks.
Two of three samples found both parts met and were rejected as uncited
(`judged_after.details`: `unmet_votes 2, rejected 2, unmet_parts []`), the
item was confirmed unmet with no location and no falsifier probe, the
re-drive spent both rounds on an implementer reporting the item already held,
and the run ended `unconverged`.

Two rules close it. An `UNCHANGED:<pathspec>` citation, which code checks
with `git diff --name-only <own start>..HEAD` (the check that settles an
`untouched_paths` item). And a verdict is the reading of its typed parts:
a `met: false` over parts that all hold is a `met` claim, checked as one —
in the judge's screen and in the ratchet.

These run the real `_delivery_record`, `_delivery_judge_unmet` (its screen,
vote and details) and `_ratchet_judge` over a real git tree, on a checkout of
the commit; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import (DELIVERY_CITED_FILE, DELIVERY_CITED_LINE,  # noqa: E402
                          _delivery_tree)
from tests.conftest import run_git_out  # noqa: E402

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

ITEM = ("The fallback is removed from the feature module only; the kept "
        "module is left untouched.")
KEPT = "kept/module.py"
# Verifies on the tree: the cited line is at HEAD.
ON_TREE = {"path": DELIVERY_CITED_FILE, "line_start": 1, "line_end": 1,
           "quote": DELIVERY_CITED_LINE}
# Verifies on the tree: nothing at HEAD matches the searched pattern.
GONE = {"path": "ABSENT", "line_start": 0, "line_end": 0,
        "quote": "FALLBACK_DEMO_KEY"}
# Refuted on the tree: the quote is in no line of the file.
MADE_UP = {"path": DELIVERY_CITED_FILE, "line_start": 1, "line_end": 1,
           "quote": "def delivered_feature(value, fallback_key):"}


def _unchanged(spec: str) -> dict:
    return {"path": f"UNCHANGED:{spec}", "line_start": 0, "line_end": 0,
            "quote": spec}


# What a judge that ran `git diff` itself could cite before: its own
# command, in no record code checks.
OWN_DIFF = {"path": "RECORD", "line_start": 0, "line_end": 0,
            "quote": "git diff --stat main HEAD -- kept/"}


def _part(status: str, cite: dict, what: str) -> dict:
    return {"requirement": what, "kind": "static", "status": status,
            "checklist_index": 0, "cites": [cite]}


def _verdict(met: bool, *parts: dict) -> dict:
    return {"item_index": 0, "met": met, "parts": list(parts),
            "evidence": "the fallback is gone; the kept module is untouched"}


REMOVED = _part("met", GONE, "no fallback key in the feature module")
AFFIRMED = (REMOVED, _part("met", ON_TREE, "the feature module is there"))


def _staging(leerie, tmp_path, touch_kept: bool = False):
    """A staging tree whose own start holds `KEPT`; the run's commit after it
    edits the feature module, and `KEPT` too when `touch_kept`."""
    st = leerie.State(tmp_path / "state", "r669")
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    (staging / "kept").mkdir()
    (staging / KEPT).write_text("KEPT = 1\n")
    # A bracketed directory beside one its glob class would match.
    for d in ("routes/[id]", "routes/i"):
        (staging / d).mkdir(parents=True)
        (staging / d / "page.py").write_text("PAGE = 1\n")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "own start")
    own_start = _git(staging, "rev-parse", "HEAD")
    feature = staging / DELIVERY_CITED_FILE
    feature.write_text(feature.read_text() + "\n# no fallback\n")
    (staging / "routes/i/page.py").write_text("PAGE = 2\n")
    # A directory the run created: it named nothing at the own start.
    (staging / "added").mkdir()
    (staging / "added/new.py").write_text("NEW = 1\n")
    if touch_kept:
        (staging / KEPT).write_text("KEPT = 2\n")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "the run's change")
    st.data = {"task": "remove the fallback", "worker_count": 0,
               "required_items": [{"item": ITEM}],
               "repo_state_before_planning": {"head": own_start}}
    return st, staging


def _judge(leerie, tmp_path, monkeypatch, verdict: dict,
           touch_kept: bool = False):
    st, staging = _staging(leerie, tmp_path, touch_kept)
    calls = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        calls.append(kw["sid"])
        return {"verdicts": [verdict]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    record = leerie._delivery_record(st.run_dir, st, None)
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], staging, st,
        {**leerie.DEFAULT_CAPS}, {}, {}, "final", exec_digest=record,
        item_details=details, routing=routing))
    return unmet, details, routing, calls


# --- an untouched part has a citation code checks --------------------------

def test_the_669_item_is_met_on_a_citation_of_the_untouched_paths(
        leerie, tmp_path, monkeypatch):
    """Before the fix: `UNCHANGED:kept/` verified nothing (`short`), the
    sample's met was rejected `part_uncited`, three rejections confirmed the
    item unmet with no unmet part — #669's record. Now the diff from the own
    start lists no file under `kept/`: met, and no dispute sample runs."""
    verdict = _verdict(True, REMOVED,
                       _part("met", _unchanged("kept/"),
                             "the kept module is unchanged"))
    unmet, details, routing, calls = _judge(leerie, tmp_path, monkeypatch,
                                            verdict)
    assert unmet == []
    d = details[0]
    assert (d["samples"], d["unmet_votes"], d["rejected"]) == (1, 0, 0)
    assert len(calls) == 1
    assert not routing.get("not_inspected")


def test_a_judge_s_own_diff_still_verifies_nothing(leerie, tmp_path,
                                                   monkeypatch):
    """The control on the citation, not the claim: the same part held only
    by the judge's own `git diff` is still rejected — that command is in no
    record code checks."""
    verdict = _verdict(True, REMOVED,
                       _part("met", OWN_DIFF, "the kept module is unchanged"))
    unmet, details, _r, _c = _judge(leerie, tmp_path, monkeypatch, verdict)
    assert [u["item_index"] for u in unmet] == [0]
    assert (details[0]["unmet_votes"], details[0]["rejected"]) == (3, 3)


def test_a_change_under_the_pathspec_refutes_the_citation(
        leerie, tmp_path, monkeypatch):
    """The diff lists `kept/module.py`: the citation is refuted, the met is
    rejected on every sample and the item is unmet."""
    verdict = _verdict(True, REMOVED,
                       _part("met", _unchanged("kept/"),
                             "the kept module is unchanged"))
    unmet, details, _r, _c = _judge(leerie, tmp_path, monkeypatch, verdict,
                                    touch_kept=True)
    assert [u["item_index"] for u in unmet] == [0]
    assert (details[0]["unmet_votes"], details[0]["rejected"]) == (3, 3)


def test_the_citation_statuses(leerie, tmp_path):
    """Values, not presence: what each claim verifies to, from the record
    `_delivery_record` builds (its own start is the run's)."""
    st, staging = _staging(leerie, tmp_path)
    record = leerie._delivery_record(st.run_dir, st, None)
    assert record.own_start == st.data["repo_state_before_planning"]["head"]

    def status(spec: str, rec: object = record) -> str:
        return leerie._verify_delivery_cite(_unchanged(spec), staging, rec, {})
    assert status("kept/") == "unchanged_ok"
    assert status(KEPT) == "unchanged_ok"
    # The feature module changed since the own start.
    assert status(DELIVERY_CITED_FILE) == "unchanged_found"
    # A literal path: `routes/[id]/` is that directory, unchanged, though
    # `routes/i/` — what its glob class would also match — changed.
    assert status("routes/[id]/") == "unchanged_ok"
    assert status("routes/i/") == "unchanged_found"
    # A path the run added files under was not left as it was, though it
    # named nothing at the own start.
    assert status("added/") == "unchanged_found"
    # A path naming nothing then or since shows nothing.
    assert status("absent_dir/") == "unchanged_unmeasured"
    assert status("kept/[xy]/") == "unchanged_unmeasured"
    # Unsafe, or no own start to diff from.
    assert status("../kept/") == "unchanged_unmeasured"
    assert status("kept/", "") == "unchanged_unmeasured"
    assert "unchanged_ok" in leerie._DELIVERY_CITE_OK
    assert "unchanged_unmeasured" in leerie._DELIVERY_CITE_SHOWS_NOTHING


def test_an_unmeasured_citation_leaves_the_part_uninspected(
        leerie, tmp_path, monkeypatch):
    """An `UNCHANGED` claim no diff checked shows nothing: the met part it
    alone holds is not inspected — unknown, never an unmet vote."""
    verdict = _verdict(True, REMOVED,
                       _part("met", _unchanged("absent_dir/"),
                             "the kept module is unchanged"))
    unmet, details, routing, _c = _judge(leerie, tmp_path, monkeypatch,
                                         verdict)
    assert unmet == []
    assert details[0]["unmet_votes"] == 0
    assert routing["not_inspected"] == [0]


def test_an_unchanged_cite_is_no_location(leerie):
    """It names no file, like `ABSENT`: never an offending location, and
    never rewritten relative to the judge's checkout."""
    parts = [{"cites": [_unchanged("kept/"), ON_TREE]}]
    assert leerie._delivery_unmet_locations(parts) == [
        {"path": DELIVERY_CITED_FILE, "start_line": 1, "end_line": 1}]
    v = leerie._relative_cites({"parts": parts}, "/checkout")
    assert v["parts"][0]["cites"][0]["path"] == "UNCHANGED:kept/"


# --- a verdict is the reading of its typed parts ----------------------------

def test_an_unmet_verdict_whose_every_part_is_met_is_no_unmet_vote(
        leerie, tmp_path, monkeypatch):
    """Before the fix: `unmet == [item 0]` on a 3-of-3 vote of `met: false`
    with no unmet part to hand anyone. Now its parts decide: every one is
    met with a citation that verifies, so it is a met vote, the first sample
    flags nothing and no dispute sample runs."""
    unmet, details, routing, calls = _judge(
        leerie, tmp_path, monkeypatch, _verdict(False, *AFFIRMED))
    assert unmet == []
    d = details[0]
    assert (d["samples"], d["unmet_votes"], d["rejected"]) == (1, 0, 0)
    assert d["unmet_parts"] == []
    assert len(calls) == 1
    assert not routing.get("not_inspected")


def test_a_named_failing_part_still_confirms_the_item(
        leerie, tmp_path, monkeypatch):
    """The control: the same verdict with the failing part typed `unmet` is
    an unmet vote on every sample, and that part is what the item carries."""
    verdict = _verdict(False, REMOVED,
                       _part("unmet", ON_TREE, "the feature module changed"))
    unmet, details, _r, calls = _judge(leerie, tmp_path, monkeypatch, verdict)
    assert [u["item_index"] for u in unmet] == [0]
    d = details[0]
    assert (d["samples"], d["unmet_votes"]) == (3, 3)
    assert [p["requirement"] for p in d["unmet_parts"]] == [
        "the feature module changed"]
    assert d["unmet_parts"][0]["cites"][0]["path"] == DELIVERY_CITED_FILE
    assert len(calls) == 3


def test_a_met_part_the_tree_refutes_is_still_an_unmet_vote(
        leerie, tmp_path, monkeypatch):
    """Reading the verdict from its parts buys no met: an all-met verdict
    whose citation the tree refutes is rejected, whatever its boolean said
    (before the fix it voted unmet on the boolean, `rejected 0`)."""
    verdict = _verdict(False, REMOVED,
                       _part("met", MADE_UP, "the feature module is there"))
    unmet, details, _r, _c = _judge(leerie, tmp_path, monkeypatch, verdict)
    assert [u["item_index"] for u in unmet] == [0]
    d = details[0]
    assert (d["samples"], d["unmet_votes"], d["rejected"]) == (3, 3, 3)


def test_a_part_left_uninspected_stays_unknown(leerie, tmp_path,
                                               monkeypatch):
    """A `not_inspected` part with no `unmet` one keeps its path: re-asked,
    then unknown — never confirmed unmet, never met."""
    verdict = _verdict(False, REMOVED,
                       _part("not_inspected", ON_TREE, "the kept module"))
    unmet, details, routing, _c = _judge(leerie, tmp_path, monkeypatch,
                                         verdict)
    assert unmet == []
    assert details[0]["not_inspected"] is True
    assert routing["not_inspected"] == [0]


def _ratchet(leerie, tmp_path, monkeypatch, verdict: dict) -> dict:
    st, staging = _staging(leerie, tmp_path)
    pre = _git(staging, "rev-parse", "HEAD")
    _git(staging, "commit", "-q", "--allow-empty", "-m", "group")
    post = _git(staging, "rev-parse", "HEAD")

    async def fake(**kw):
        return {"verdicts": [{**verdict, "evidence_files": [
            os.path.join(kw["cwd"], DELIVERY_CITED_FILE)]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    return asyncio.run(leerie._ratchet_judge(
        st, {**leerie.DEFAULT_CAPS}, {}, {}, staging, pre, post,
        {0: "prior evidence"}, [0], typed_evidence=[], label="t"))


def test_the_ratchet_reads_the_verdict_from_its_parts(leerie, tmp_path,
                                                      monkeypatch):
    """The ratchet re-verifies a met item with the delivery judge's schema:
    an all-met verdict is no regression vote either. Before the fix its
    `met: false` flagged the item and three samples confirmed it regressed."""
    out = _ratchet(leerie, tmp_path, monkeypatch, _verdict(False, *AFFIRMED))
    assert out["sample1_flags"] == []
    assert out["confirmed"] == []


def test_the_ratchet_still_confirms_a_named_regression(leerie, tmp_path,
                                                       monkeypatch):
    verdict = _verdict(False, REMOVED,
                       _part("unmet", ON_TREE, "the feature module changed"))
    out = _ratchet(leerie, tmp_path, monkeypatch, verdict)
    assert out["sample1_flags"] == [0]
    assert out["confirmed"] == [0]
