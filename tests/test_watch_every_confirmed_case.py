"""Every case of a confirmed probe is its evidence (DESIGN §8 *Every case of
a confirmed probe is its evidence*, §6 *What is still unmet when the run ends
is shown as tests the reader can run*; #1371).

The shape: an item states a requirement over a range, and its confirmed
probe fails on several values. Before, the confirmation kept only the case
the sample named, so the watch, the culprit search and the finished run's PR
held that one value: a kept repair that made the named value pass while
another confirmed value still failed was watched as holding, and the PR
showed only the item's first confirmed sample.

The confirm drives the real `_falsifier_gates` over a real pytest run in the
held-out sandbox (only the TS facts script is stood in, as the probe is
Python); the watch, the culprit search, the re-check and the PR evidence run
their real code with only the flip runner / the set evaluation stood in.
Synthetic text."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_delivery_detection import (_checkout, _facts_for, _placed,
                                           _repo, _st)
from tests.test_eval_tree_reuse import _commit
from tests.test_falsifier_checkout_reuse import env  # noqa: F401

ITEM = "add(a, b) returns a + b for every pair of numbers"
PROBE_REL = "falsify_probe/test_add_range.py"
# One parametrized case per value of the range, the same assertion line;
# 0 + 0 passes on the buggy `a - b`. The last case throws in its setup,
# before the quoted assertion: it fails, but is no evidence of the item.
PROBE = ("import pytest\n"
         "from calc import add\n\n\n"
         "@pytest.mark.parametrize('a,b', [(2, 3), (0, 0), (200, 300)])\n"
         "def test_add_returns_the_sum(a, b):\n"
         "    assert add(a, b) == a + b\n\n\n"
         "def test_add_setup_throws():\n"
         "    add(None, 3)\n"
         "    assert add(1, 1) == 2\n")
QUOTE = "assert add(a, b) == a + b"
# The runner's case IDs, as leerie reads pytest's report.
_MOD = "falsify_probe.test_add_range"
CASE_A = f"{_MOD} :: {_MOD}.test_add_returns_the_sum[2-3]"
CASE_B = f"{_MOD} :: {_MOD}.test_add_returns_the_sum[200-300]"


@pytest.fixture(autouse=True)
def _quiet_host(leerie, monkeypatch):
    # B*'s gate reads the host's PSI; pin it quiet so a loaded host cannot
    # stretch these tests by the gate's wait.
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


# === the confirm records every case B* confirmed =============================

def test_the_confirm_records_every_case_bstar_confirmed_at_the_assertion(
        leerie, tmp_path, monkeypatch):
    """A real pytest run of a probe failing on two values of the item's range
    and once in its own setup: the sample records both values' cases, the
    named one first, each with its own message, and not the setup failure
    nor the passing value; each is settled failing on the commit."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    lane = _checkout(leerie, st, "falsifier-lane0", head, writer="falsifier")
    confirm = _checkout(leerie, st, "falsifier-confirm", head, writer=None)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, probe, case, **_kw: _facts_for(Path(probe).read_text())))
    p = lane / PROBE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PROBE)
    res = {"verdict": "unmet_demonstrated", "probe_path": PROBE_REL,
           "case_name": "test_add_returns_the_sum[2-3]",
           "assertion_quote": QUOTE,
           "item_span_quote": "returns a + b for every pair",
           "entry_point": "add", "reason": "add subtracts"}
    out = asyncio.run(leerie._falsifier_gates(
        st, dict(leerie.DEFAULT_CAPS), res=res, lane=lane,
        confirm_tree=confirm, sha=head, item_text=ITEM, acc_paths=set(),
        label="t"))
    assert out["confirmed"] is True, out["gates"]
    assert out["case_id"] == CASE_A
    assert list(out["failing_cases"]) == [CASE_A, CASE_B]
    assert "-100" in out["failing_cases"][CASE_B], out["failing_cases"]
    assert "-1" in out["failing_cases"][CASE_A]
    # Each recorded case is settled failing on the commit.
    body = PROBE.encode()
    for c in (CASE_A, CASE_B):
        got = leerie._probe_result_get(st, leerie._probe_result_key(
            body, c, "tests", head))
        assert got and got["verdict"] == "fail" and got["settled"], c
    # Through `_probe_cases`, each case is a sample of its own.
    cases = leerie._probe_cases({**res, **out})
    assert [(c["case_id"], c.get("failure_line")) for c in cases] == [
        (CASE_A, 7), (CASE_B, 7)]
    assert all("failing_cases" not in c for c in cases)


# === the watch and the culprit search read every case =======================

SAMPLE = {"confirmed": True, "case_id": "p.py :: test_p[1]",
          "case_name": "test_p[1]",
          "probe_saved": {"dir": "/d", "file": "p.py"},
          "failure_message": "assert 0 == 1",
          "failing_cases": {"p.py :: test_p[1]": "assert 0 == 1",
                            "p.py :: test_p[9]": "assert 0 == 9"}}


def _state(leerie, tmp_path):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data = {"required_items": [{"item": "a"}, {"item": "b"}]}
    return st


def test_a_repair_that_keeps_the_named_value_and_breaks_another_is_a_flip(
        leerie, tmp_path, monkeypatch):
    """Both confirmed cases of item 1's probe join the watch, each its own
    entry; a later repair under which the named case still passes and the
    other case flips regresses the item, and only that case is reported."""
    st = _state(leerie, tmp_path)
    assert leerie._ratchet_watch_join(st, {1: SAMPLE}, "S", "s") == [1]
    assert [e["sample"]["case_id"] for e in leerie._ratchet_watch(st)[1]
            ] == ["p.py :: test_p[1]", "p.py :: test_p[9]"]
    # The same probe measured passing again joins nothing new.
    assert leerie._ratchet_watch_join(st, {1: SAMPLE}, "S", "s") == []
    seen: list[str] = []

    async def flips(st_, caps, smp, pre, post, *, label):
        seen.append(smp["case_id"])
        flip = smp["case_id"] == "p.py :: test_p[9]"
        return {"flip": flip, "pre": "pass", "post": "fail" if flip
                else "pass", "b_star": {}}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    rat = asyncio.run(leerie._ratchet_run_watch(st, {}, "A", "B", label="t"))
    assert seen == ["p.py :: test_p[1]", "p.py :: test_p[9]"]
    assert rat["watch_flipped"] == [1]
    assert [(w["case_id"], w["flip"]) for w in rat["watch"]] == [
        ("p.py :: test_p[1]", False), ("p.py :: test_p[9]", True)]
    assert leerie._ratchet_watch_accepted(rat) == {(1, "p.py :: test_p[1]")}
    # The flipped case's sample carries its own failure for the flip note.
    flipped = leerie._ratchet_flipped_samples(rat, leerie._ratchet_watch(st))
    assert [s_["failure_message"] for s_ in flipped[1]] == ["assert 0 == 9"]
    assert [s_["case_name"] for s_ in flipped[1]] == ["test_p[9]"]


def test_the_culprit_search_tries_every_confirmed_case(
        leerie, tmp_path, monkeypatch):
    """A kept group whose ratchet accepted the named case is still searched
    for the other case: its flip names the group and that case."""
    st = _state(leerie, tmp_path)
    accepted = {"watch": [{"item_index": 1, "case_id": "p.py :: test_p[1]",
                           "accepted": True}]}
    rec = {"rounds": [{"round": 1, "groups": [
        {"group": 0, "pre_sha": "a", "post_sha": "b",
         "ratchet": accepted}]}]}
    seen: list[tuple[str, str]] = []

    async def flips(st_, caps, smp, pre, post, *, label):
        seen.append((smp["case_id"], pre))
        flip = smp["case_id"] == "p.py :: test_p[9]"
        return {"flip": flip, "pre": "pass", "post": "fail",
                "b_star": {"new": [smp["case_id"]] if flip else []}}
    monkeypatch.setattr(leerie, "_redrive_probe_flips", flips)
    c = asyncio.run(leerie._redrive_flip_culprit(st, {}, rec, 1, SAMPLE))
    assert seen == [("p.py :: test_p[9]", "a")]
    assert (c["round"], c["group"], c["case_id"]) == (
        1, 0, "p.py :: test_p[9]")
    assert leerie._probe_case(SAMPLE, c["case_id"])["failure_message"] == (
        "assert 0 == 9")


@pytest.mark.real_planning_worktree
def test_the_next_case_of_a_probe_on_a_commit_runs_nothing(
        leerie, env, monkeypatch, tmp_path):
    """The real flip runner over real checkouts, only the probe's runner
    stood in: checking the first case of a two-case probe reads both cases
    passing on each side, so checking the second case on the same commits
    runs the probe again on neither (one check per case costs no run)."""
    st, staging, caps = env
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "probe.test").write_text("probe\n")
    a, b = "probe.test :: c[1]", "probe.test :: c[9]"
    smp = {"probe_saved": {"dir": str(probe), "file": "probe.test"},
           "case_id": a, "failing_cases": {a: "", b: ""}}
    runs: list[str] = []

    async def capture(tree, cmd, st_, caps_, **k):
        runs.append(Path(tree).name)
        return {"ids": [], "passed": [a, b], "messages": {}}
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a_, **k: ["x"])
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    pre = _commit(leerie, staging, {"src/a.txt": "2"})
    post = _commit(leerie, staging, {"src/a.txt": "3"})
    one, two = leerie._probe_cases(smp)
    got = asyncio.run(leerie._redrive_probe_flips(st, caps, one, pre, post,
                                                  label="w-i0"))
    assert (got["pre"], got["post"], len(runs)) == ("pass", "pass", 2)
    got = asyncio.run(leerie._redrive_probe_flips(st, caps, two, pre, post,
                                                  label="w-i0c1"))
    assert (got["pre"], got["post"], len(runs)) == ("pass", "pass", 2)


@pytest.mark.real_planning_worktree
def test_a_probe_that_timed_out_is_never_run_again_for_its_next_case(
        leerie, env, monkeypatch, tmp_path):
    """The flip runner's run is the whole probe file, so a timeout is the
    probe's on that commit under that budget, whichever case asked: the
    next case is served it and runs nothing (DESIGN §9 *A timeout is no
    verdict*)."""
    st, staging, caps = env
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "probe.test").write_text("probe\n")
    a, b = "probe.test :: c[1]", "probe.test :: c[9]"
    smp = {"probe_saved": {"dir": str(probe), "file": "probe.test"},
           "case_id": a, "failing_cases": {a: "", b: ""}}
    runs: list[str] = []

    async def capture(tree, cmd, st_, caps_, **k):
        runs.append(Path(tree).name)
        k["why"].update(reason="timed_out", budget_sec=1)
        return None
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a_, **k: ["x"])
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    pre = _commit(leerie, staging, {"src/a.txt": "2"})
    post = _commit(leerie, staging, {"src/a.txt": "3"})
    one, two = leerie._probe_cases(smp)
    got = asyncio.run(leerie._redrive_probe_flips(st, caps, one, pre, post,
                                                  label="w-i0"))
    assert got["post_unmeasured"]["reason"] == "timed_out"
    assert len(runs) == 2
    got = asyncio.run(leerie._redrive_probe_flips(st, caps, two, pre, post,
                                                  label="w-i0c1"))
    assert got["post_unmeasured"]["reason"] == "timed_out"
    assert got["pre_unmeasured"]["reason"] == "timed_out"
    assert len(runs) == 2


def test_a_sample_recorded_before_failing_cases_is_its_one_case(
        leerie, tmp_path):
    """A state written before this rule reads as before."""
    old = {k: v for k, v in SAMPLE.items() if k != "failing_cases"}
    assert leerie._probe_cases(old) == [old]
    st = _state(leerie, tmp_path)
    assert leerie._ratchet_watch_join(st, {0: old}, "S", "s") == [0]
    assert [e["sample"] for e in leerie._ratchet_watch(st)[0]] == [old]


def test_a_probe_is_shown_to_a_fixer_once_whatever_its_cases(
        leerie, tmp_path, monkeypatch):
    """The watch holds one entry per case; what a fixer is shown of it is
    one per probe."""
    st = _state(leerie, tmp_path)
    leerie._ratchet_watch_join(st, {1: SAMPLE}, "S", "s")
    monkeypatch.setattr(leerie, "_falsifier_shown_probe",
                        lambda row, shown, suite: {
                            "file": "p.py", "case_name": "c", "dir": "/d",
                            "assertion_quote": "q", "reason": "r"})
    got = leerie._redrive_item_earlier_probes(
        leerie._ratchet_watch(st)[1], [], set(), None)
    assert [g["test_file"] for g in got] == ["p.py"]


# === the re-check keeps the item unmet while any confirmed case fails ========

def test_the_recheck_keeps_the_item_unmet_while_another_case_fails(
        leerie, tmp_path, monkeypatch):
    """The named case passes on the re-checked tree and the other confirmed
    case still fails at the quoted assertion: the item stays unmet by the
    falsifier, and its probe never joins the watch."""
    st = _state(leerie, tmp_path)
    d = tmp_path / "probe"
    d.mkdir()
    (d / "p.py").write_text("def test_p(v):\n    assert f(v) == v\n")
    smp = {**SAMPLE, "probe_saved": {"dir": str(d), "file": "p.py"},
           "assertion_quote": "assert f(v) == v"}
    st.data["delivery_gate"] = {
        "items": [{"item_index": 1, "verdict": "unmet",
                   "falsifier": {"confirmed": True, "samples": [smp]}}],
        "unmet_final": [{"item_index": 1, "by": ["falsifier"],
                         "evidence": "probe fails"}]}

    async def evaluate(st_, caps, where, sets, label):
        return [{"passed": False, "failing_files": ["p.py"],
                 "failing_cases": {"p.py": ["p.py :: test_p[9]"]},
                 "failing_run_messages": {"p.py": {
                     "p.py :: test_p[9]": ["p.py:2: AssertionError"]}}}]

    async def facts(st_, tree, src, rel, case):
        return {"asserts": [{"start": 2, "end": 2}], "steps": []}

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", facts)
    monkeypatch.setattr(leerie, "_redrive_falsify_met", nothing)
    out = asyncio.run(leerie._redrive_recheck_items(
        tmp_path, st, {}, {}, {}, tmp_path, [1]))
    assert out[1]["unmet"] is True and out[1]["by"] == ["falsifier"]
    assert "probe_pass" not in out[1]


# === the PR shows every confirmed probe and case ============================

def test_the_pr_lists_every_confirmed_probe_and_case_of_an_unmet_item(
        leerie, tmp_path):
    """Item 4 unmet with two confirmed samples, each its own saved probe at
    the same path (as a run saves them), the first failing on two cases: the
    finished run shows both probes, the first with both cases, each copied
    to its own directory."""
    st = leerie.State(tmp_path / "state", "run-u", repo_root=tmp_path)
    dirs = []
    for n, src in enumerate(("def test_p(v):\n    assert f(v) == v\n",
                             "def test_one():\n    assert g(1) == 1\n")):
        d = tmp_path / f"probe{n}"
        d.mkdir()
        (d / "p.py").write_text(src)
        dirs.append(str(d))
    first = {**SAMPLE, "probe_saved": {"dir": dirs[0], "file": "p.py"},
             "assertion_quote": "assert f(v) == v"}
    second = {"confirmed": True, "case_id": "p.py :: test_one",
              "case_name": "test_one",
              "probe_saved": {"dir": dirs[1], "file": "p.py"},
              "assertion_quote": "assert g(1) == 1",
              "failure_message": "assert 0 == 1"}
    st.data = {"required_items": [{"item": f"i{k}"} for k in range(5)],
               "delivery_gate": {
                   "items": [{"item_index": 4, "verdict": "unmet",
                              "falsifier": {"confirmed": True, "samples": [
                                  first, {"confirmed": False,
                                          "case_id": "x"}, second]}}],
                   "unmet_final": [{"item_index": 4, "item": "i4",
                                    "by": ["falsifier"]}]}}
    rec = leerie._collect_unmet_evidence(st)
    fal = [e for e in rec["entries"] if e["kind"] == "falsifier"]
    assert [(e["label"], e["file"], [c["case"] for c in e["cases"]])
            for e in fal] == [
        ("Item 4", "p.py", ["test_p[1]", "test_p[9]"]),
        ("Item 4", "p.py", ["test_one"])]
    assert [c.get("message") for c in fal[0]["cases"]] == [
        "assert 0 == 1", "assert 0 == 9"]
    assert [Path(e["artifact"]).parent.name for e in fal] == [
        "item-4", "item-4-2"]
    st.data["unmet_evidence"] = rec
    text = "\n".join(leerie._pr_unmet_evidence_lines(st.data))
    for want in ("test_p[9]", "assert 0 == 9", "test_one"):
        assert want in text, text
