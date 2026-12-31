"""A fix that passed is not a fix that did not pass (DESIGN §8 *Delivery
re-drive* rule 8).

Both barnacle batches (leerie 0.93.0, 0.95.0): 10 re-drive groups made the
probes of 12 items pass and were rolled back for harm elsewhere (one lint
error, newly failing tests, a met item made unmet, ...), and 11 of those 12
items ended unmet. The rolled-back drive had recorded the item's key handed, so rule 8
granted no further swing once the owner's rounds were spent, and no later
note told a fixer the fix had worked and why it was undone.

These drive the real `_run_delivery_redrive` over `test_shown_probe_contest`'s
World with no pinning test, and the harm is a test file of the group's own
that newly fails, so the rollback is no conflict with what an existing test
pins. (It was a shown held-out set's path in the group's commit until #892:
that breach is decided at the commit, before any probe is measured, so it
is no probe-passing rollback — DESIGN §8 *A breach the group's own commit
made is decided, and given back, at once*.) (These once broke a test the run's own subtask had added; since
#502 that case is a pinned case, judged by the contradiction judge, so it is
no longer a plain rollback: DESIGN §8 *A test the run wrote is judged too*.)
Only `claude_p` is stubbed. The owner has one round
(`subtask_redrive_rounds = 1`), so any second drive is rule 8's swing.
"""
from __future__ import annotations

from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    FITTED,
    HONEST,
    TIDIED,
    World,
    _groups,
    _quiet_host,
)


def _world(leerie, tmp_path, monkeypatch, **kw) -> World:
    w = World(leerie, tmp_path, **kw)
    base = w._caps
    monkeypatch.setattr(w, "_caps",
                        lambda: {**base(), "subtask_redrive_rounds": 1})
    return w


# The harm: the group's commit adds a test of its own that fails.
HARM_REL = "tests/test_harm.py"
STAGED = {HARM_REL: "def test_harm():\n    assert False\n"}


def test_a_probe_passing_rollback_is_driven_again_with_its_commit(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, pinned=False)
    w.edits = [lambda w: w.commit({"calc.py": HONEST, **STAGED}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert g1["probes_after"] == {"0": "pass"} and g1["rolled_back"] is True
    assert "probe_conflict" not in g1 and g1["rollback_pass"] == [0]
    [(hk, entries)] = rec["rollback_passes"].items()
    assert hk.startswith("0:falsifier")
    [e] = entries
    assert (e["round"], e["group"]) == (1, 0)
    assert e["reason"] == g1["rollback_reason"]
    # The second drive is handed the rolled-back commit and why.
    assert len(w.calls) == 2
    p2 = w.calls[1]["prompt"]
    assert (e["pre_sha"], e["commit"]) == (g1["pre_sha"], g1["post_sha"])
    assert f"git diff {e['pre_sha']} {e['commit']}" in p2
    assert '"previous_fix"' in p2 and "PREVIOUS FIX:" in p2
    assert "PREVIOUS FIX:" not in w.calls[0]["prompt"]
    # The commit is readable from the tree the fixer works in.
    assert _git(w.staging, "show", f"{e['commit']}:calc.py") == HONEST.rstrip(
        "\n")
    assert not g2.get("rolled_back")
    assert _git(w.staging, "show", "HEAD:calc.py") == FITTED.rstrip("\n")
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_the_next_note_hands_on_every_commit_of_the_rolled_back_round(
        leerie, tmp_path, monkeypatch):
    """#800: a rolled-back round landed its fix in one commit and the harm
    in a later one. The next note's `read_it` must reach the fix: reading
    the round's last commit alone shows only the harm."""
    w = _world(leerie, tmp_path, monkeypatch, pinned=False)

    def fix_then_harm(w: World) -> None:
        w.commit({"calc.py": HONEST}, msg="fix")
        w.commit(STAGED, msg="harm")

    w.edits = [fix_then_harm, lambda w: w.commit({"calc.py": FITTED})]
    rec = w.run(monkeypatch)
    g1, _g2 = _groups(rec)
    assert g1["probes_after"] == {"0": "pass"} and g1["rolled_back"] is True
    [(_hk, [e])] = rec["rollback_passes"].items()
    assert (e["pre_sha"], e["commit"]) == (g1["pre_sha"], g1["post_sha"])
    # The round's last commit holds only the harm: the fix is in its first.
    assert _git(w.staging, "show", "--format=", "--name-only",
                e["commit"]) == HARM_REL
    rng = f"git diff {g1['pre_sha']} {g1['post_sha']}"
    p2 = w.calls[1]["prompt"]
    assert f'"read_it": "{rng}"' in p2
    assert f"git show {e['commit']}" not in p2
    # Run as the fixer would, in its tree, it shows the fix.
    assert "+    return a + b" in _git(
        w.staging, *rng.split()[1:], "--", "calc.py").splitlines()


def test_a_second_probe_passing_rollback_spends_the_key(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, pinned=False)
    w.edits = [lambda w: w.commit({"calc.py": HONEST, **STAGED}),
               lambda w: w.commit({"calc.py": HONEST + "# again\n",
                                   **STAGED}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec = w.run(monkeypatch)
    assert len(w.calls) == 2
    [entries] = rec["rollback_passes"].values()
    assert [(e["round"], e["group"]) for e in entries] == [(1, 0), (2, 0)]
    hk = next(iter(rec["rollback_passes"]))
    assert hk in rec["evidence_handed"]
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_a_rollback_whose_probe_still_failed_spends_the_key(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, pin_added_by_run=True)
    w.edits = [lambda w: w.commit({"calc.py": TIDIED}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "fail"} and g["rolled_back"] is True
    assert len(w.calls) == 1
    assert "rollback_passes" not in rec and "rollback_pass" not in g


def test_a_pinned_conflict_keeps_its_own_path(leerie, tmp_path, monkeypatch):
    """A probe that broke a pinned case takes the pinned-case path — here
    its keep-both swing (the facts script reads no Python case, so no judge
    calls the break irreconcilable: DESIGN §8 *A pinned case no verdict
    reads is no evidence either way*, #1533) — never a passing rollback's."""
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert g["rolled_back"] is True and g["keep_both_scheduled"] == [0]
    assert "rollback_pass" not in g and "rollback_passes" not in rec
    [kb] = rec["keep_both_driven"].values()
    assert kb["outcome"] == "kept"


def test_passing_rollback_reads_typed_fields_only(leerie):
    f = leerie._redrive_passing_rollback
    live = [{"kind": "unmet_item", "item_index": 0, "evidence_keys": ["a"]},
            {"kind": "unmet_item", "item_index": 1, "evidence_keys": ["b"]},
            {"kind": "unmet_item", "item_index": 2, "evidence_keys": ["c"]},
            {"kind": "unmet_item", "item_index": 3, "evidence_keys": ["d"]},
            {"kind": "defect", "item_index": 4}]
    ge = {"probes_after": {"0": "pass", "1": "fail", "2": "pass",
                           "3": "pass", "4": "pass"},
          "probe_conflict": {"items": [2]}, "keep_both_scheduled": [3]}
    assert f(ge, live) == [(0, ["a"])]
    assert f({}, live) == []


def _rendered_previous_fix(leerie, pf: dict) -> str:
    note = {"kind": "unmet_item", "item": "adds", "evidence": "e",
            "item_index": 0, "previous_fix": pf}
    return leerie._redrive_note([note], rnd=2, merged=[],
                                held_names=[], defect_shape="",
                                selfcheck=None)


def test_previous_fix_reads_the_round_range_and_a_legacy_entry_its_commit(
        leerie):
    got = _rendered_previous_fix(
        leerie, {"pre_sha": "a1", "commit": "b2", "reason": "r"})
    assert '"read_it": "git diff a1 b2"' in got and "git show" not in got
    # An entry a state written before `pre_sha` was recorded carries none.
    got = _rendered_previous_fix(
        leerie, {"pre_sha": None, "commit": "b2", "reason": "r"})
    assert '"read_it": "git show b2"' in got and "git diff" not in got
