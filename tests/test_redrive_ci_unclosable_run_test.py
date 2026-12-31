"""A red merge check located only in a test the run added, whose fix is not
layout, is handed to one re-drive worker and then settled: recorded once
with a typed reason, handed to no later group, charging no draw (#958;
DESIGN §8 *A red check no kept change can close is handed once, then
settled*).

Before the fix the note went to every group of every round: on this world
four worker calls over two rounds, two draws from each subtask, and the
third round skipped for budget — no change any of them could keep closes a
lint fault in the run's own test that is not layout.

The run-path tests drive the real `_run_ci_parity_final` (a real lint gate,
run as a process over the run's tree) and the real `_run_delivery_redrive`
on a real git repository, through `tests/test_delivery_redrive.py`'s World
(the real routing, group loop, commit-breach gate and rollback). Stubbed:
`claude_p` (the round's edit) and the held-out evaluation, as World stubs
them. Synthetic text.
"""
from __future__ import annotations

import asyncio
import sys

from tests.test_delivery_redrive import World, _git
from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci

ADDED = "tests/test_added.py"
RUN_ADDED = ("LIMIT = 1\nLIMIT = 2\n\n"
             "def test_added():\n    assert LIMIT == 2\n")
# The lint fault's own fix: a token of the run's test removed, not layout.
FIXED = "LIMIT = 2\n\ndef test_added():\n    assert LIMIT == 2\n"
DIAG = f"{ADDED}\tlint/noRedeclare: LIMIT is declared twice"
TODO = "src/a.ts\tlint/noTodo: a TODO"
LINT = r'''
import pathlib, sys
bad = 0
p = pathlib.Path("tests/test_added.py")
if p.exists() and p.read_text().count("LIMIT = ") > 1:
    print("tests/test_added.py:2:1 lint/noRedeclare: LIMIT is declared twice")
    bad = 1
if "TODO" in pathlib.Path("src/a.ts").read_text():
    print("src/a.ts:1:1 lint/noTodo: a TODO")
    bad = 1
sys.exit(bad)
'''


def _world(leerie, tmp_path, monkeypatch, *, todo: bool = False) -> World:
    """The run added `tests/test_added.py`, which redeclares a name; the
    `lint` gate, green at the base, is red on it (and, with `todo`, on a
    TODO in `src/a.ts` too) when the re-drive starts."""
    real = leerie._run_ci_parity_final
    w = World(leerie, tmp_path, n_sets=0)
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real)
    _quiet_ci(leerie, monkeypatch, w.caps)
    (w.staging / "tests").mkdir(exist_ok=True)
    (w.staging / ADDED).write_text(RUN_ADDED)
    if todo:
        (w.staging / "src" / "a.ts").write_text(
            "export const a = 1; // TODO\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's test")
    w.st.data["delivery_gate"].update(
        final_sha=_git(w.staging, "rev-parse", "HEAD"),
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
    script = tmp_path / "lint.py"
    script.write_text(LINT)
    w.st.data["ci_parity"] = {
        "baseline_done": True, "base_sha": w.base,
        "checks": [{"id": "lint", "kind": "lint", "cwd": ".", "env": [],
                    "prerequisites": [], "requires": [], "strict_argv": [],
                    "argv": [sys.executable, str(script)], "selected": True,
                    "gate": "plain", "base": {"rc": 0}}]}
    w.st.save()
    start = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    assert [(u["id"], u["why"], u["diagnostics"]) for u in start] == [
        ("lint", "red", sorted([DIAG] + ([TODO] if todo else [])))]
    return w


def _groups(w) -> list[tuple[int, dict]]:
    return [(r["round"], g) for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"]]


def _assert_settled_after_one(leerie, w, start: str) -> None:
    rec = w.st.data["delivery_redrive"]
    # One worker was handed the check; no other group, in its round or a
    # later one, was handed it or drew a round for it.
    assert [c["sid"] for c in w.calls if "lint" in c["prompt"]] == [
        "delivery-redrive-r1-g0"]
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert rec["ci_handed"] == {"lint": [DIAG]}
    assert rec["ci_unclosable"] == {"lint": {
        "reason": "diagnostics_only_in_run_added_tests",
        "diagnostics": [DIAG], "files": [ADDED], "round": 1, "group": 1,
        "sha": start}}
    later = [g for _r, g in _groups(w)][1:]
    assert later and all(g["checks_settled"] == ["lint"]
                         and g["skipped"] == "nothing_left"
                         and "pre_sha" not in g for g in later)
    # The run's test ships as the run wrote it, the check still red on it,
    # and the run is unconverged on it, its reason typed.
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == RUN_ADDED.rstrip("\n")
    fin = w.st.data["ci_parity"]["final"]
    assert [(u["id"], u["diagnostics"]) for u in fin["unmet"]] == [
        ("lint", [DIAG])]
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    reasons = w.st.data["outcome_reasons"]
    assert (f"merge check lint is red only in test file(s) this run added "
            f"({ADDED}), which no change a re-drive round may keep can "
            "close: it was handed to a re-drive worker once, then settled "
            "(diagnostics_only_in_run_added_tests)") in reasons


def test_a_check_red_only_in_the_run_s_test_is_handed_once_then_settled(
        leerie, tmp_path, monkeypatch):
    # Its worker finds no change it may keep and commits nothing.
    w = _world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    _assert_settled_after_one(leerie, w, start)
    assert _git(w.staging, "rev-parse", "HEAD") == start
    # A final tree red on a diagnostic outside what was settled is not
    # named as settled.
    w.st.data["ci_parity"]["final"]["unmet"][0]["diagnostics"] = [DIAG, TODO]
    leerie._decide_outcome(w.st, any_commits=True)
    assert not any("then settled" in r for r in w.st.data["outcome_reasons"])


def test_the_fix_that_changes_the_run_s_test_is_rolled_back_and_settled(
        leerie, tmp_path, monkeypatch):
    # Its worker fixes the lint fault in the run's test: a breach, given
    # back to it, still there, so the round is rolled back — and no later
    # group is handed the same note.
    w = _world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")

    def fix(w):
        (w.staging / ADDED).write_text(FIXED)
        _git(w.staging, "commit", "-qam", "lint the test")
    w.edits = [fix]
    w.run()
    g0 = _groups(w)[0][1]
    assert g0["rolled_back"] and g0["added_test_breach"] == [
        f"{ADDED} (a test this run added)"]
    _assert_settled_after_one(leerie, w, start)
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_worker_that_errors_hands_nothing(leerie, tmp_path, monkeypatch):
    # The first worker fails before any attempt (a worker error; a timeout
    # is classified with it): no worker was handed the check, so the next
    # group still is, and the check is settled only after that one ran.
    w = _world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    seen: list[dict] = []

    def boom(w):
        raise leerie.WorkerError("claude -p exited 1")

    def second(w):
        # Nothing was recorded handed by the errored group.
        seen.append({"ci_handed": dict(w.st.data["delivery_redrive"]
                                       .get("ci_handed") or {})})
    w.edits = [boom, second]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert [c["sid"] for c in w.calls if "lint" in c["prompt"]] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g1"]
    assert seen == [{"ci_handed": {}}]
    g0 = _groups(w)[0][1]
    assert g0["implementer"]["error"].endswith("claude -p exited 1")
    assert rec["ci_handed"] == {"lint": [DIAG]}
    assert rec["ci_unclosable"] == {"lint": {
        "reason": "diagnostics_only_in_run_added_tests",
        "diagnostics": [DIAG], "files": [ADDED], "round": 2, "group": 0,
        "sha": start}}
    assert all(g["checks_settled"] == ["lint"] for r, g in _groups(w)
               if r == 2)


def test_a_check_also_red_in_the_code_keeps_being_handed(
        leerie, tmp_path, monkeypatch):
    # A diagnostic in `src/a.ts` too: a change to the code may close it, so
    # it is never settled and reaches its owner every round, as before.
    w = _world(leerie, tmp_path, monkeypatch, todo=True)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert [c["sid"] for c in w.calls] == ["delivery-redrive-r1-g0",
                                          "delivery-redrive-r2-g0"]
    assert w.st.data["redrive_rounds"] == {"s1": 2}
    assert rec["ci_unclosable"] == {}
    assert rec["ci_handed"] == {"lint": sorted([DIAG, TODO])}
    assert not any(g.get("checks_settled") for _r, g in _groups(w))


# --- the rule, by value -----------------------------------------------------

def _repo(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "a.py").write_text("A = 1\n")
    (repo / "tests" / "test_old.py").write_text("def test_old():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "tests" / "test_new.py").write_text("def test_new():\n    pass\n")
    (repo / "src" / "b.py").write_text("B = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "run")
    return repo, base, _git(repo, "rev-parse", "HEAD")


NEW = "tests/test_new.py\tlint/x: bad"
OLD = "tests/test_old.py\tlint/x: bad"
CODE = "src/b.py\tlint/x: bad"


def _red(*diags: str) -> dict:
    return {"green": False, "diagnostics": sorted(diags)}


def test_only_a_handed_red_check_located_in_run_added_tests_is_settled(
        leerie, tmp_path):
    repo, base, head = _repo(tmp_path)
    note = {"kind": "ci_check", "key": "ci-lint", "id": "lint", "why": "red",
            "cwd": "."}

    def got(n=note, reading=None, handed=(NEW,)):
        return leerie._redrive_ci_unclosable(repo, base, head, n, reading,
                                             handed)
    assert got(reading=_red(NEW)) == ["tests/test_new.py"]
    assert got(n={**note, "why": "new_diagnostics"},
               reading=_red(NEW)) == ["tests/test_new.py"]
    # A diagnostic no group was handed yet: its first group may close it.
    assert got(reading=_red(NEW), handed=()) == []
    # A test the repository already had, or the code: not the run's test.
    assert got(reading=_red(OLD), handed=(OLD,)) == []
    assert got(reading=_red(NEW, CODE), handed=(NEW, CODE)) == []
    # Green, unread, or located nowhere: nothing to settle.
    assert got(reading={"green": True, "diagnostics": []}) == []
    assert got(reading=None) == []
    assert got(reading=_red()) == []
    assert got(n={**note, "why": "coverage_ratchet"}, reading=_red(NEW)) == []
    # Under the check's cwd.
    sub = {**note, "cwd": "tests"}
    assert got(n=sub, reading=_red("test_new.py\tlint/x: bad"),
               handed=("test_new.py\tlint/x: bad",)) == ["tests/test_new.py"]


def test_what_a_group_was_handed_is_accumulated_by_check(leerie):
    rec: dict = {}
    leerie._redrive_ci_record_handed(rec, [
        {"kind": "ci_check", "id": "lint", "diagnostics": [NEW]},
        {"kind": "unmet_item", "id": "lint", "diagnostics": [CODE]},
        {"kind": "ci_check", "id": "cov", "diagnostics": []}])
    leerie._redrive_ci_record_handed(rec, [
        {"kind": "ci_check", "id": "lint", "diagnostics": [OLD, NEW]}])
    assert rec == {"ci_handed": {"lint": sorted([NEW, OLD])}}


HIDDEN = "src/a.ts\tlint/noTodo: a TODO"


def test_a_check_both_red_and_narrowed_is_two_open_checks(
        leerie, tmp_path, monkeypatch):
    """The final tree's `lint` is red in the run's own test and also
    narrowed: a change hid a diagnostic in code (DESIGN §8 *A merge check's
    coverage on the shipped tree is never narrower than on the base*). The
    two are two open checks: the red one is handed once and settled; the
    narrowed one, in code, keeps being handed — settling the red one never
    closes the narrowing — and each has its own handed and settled record."""
    w = _world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["ci_parity"]["final"]["unmet"].append({
        "id": "lint", "kind": "lint", "why": "narrowed",
        "argv": [sys.executable, "lint.py"], "cwd": ".",
        "paths": [{"path": "lint.cfg", "undo": "restore",
                   "how": "skips the TODO rule"}],
        "diagnostics": [HIDDEN],
        "lines": ["`lint.cfg` stops it reporting: src/a.ts: a TODO"],
        "since": w.base})
    w.st.save()
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert rec["ci_handed"] == {"lint": [DIAG], "lint:narrowed": [HIDDEN]}
    assert rec["ci_unclosable"] == {"lint": {
        "reason": "diagnostics_only_in_run_added_tests",
        "diagnostics": [DIAG], "files": [ADDED], "round": 1, "group": 1,
        "sha": start}}
    later = [g for _r, g in _groups(w)][1:]
    assert later and all(g.get("checks_settled") == ["lint"] for g in later)
    # Every group after the first is still handed the narrowing.
    narrowed = [c["sid"] for c in w.calls if "lint.cfg" in c["prompt"]]
    assert len(narrowed) == len([g for g in later if "pre_sha" in g]) + 1
    assert len(narrowed) >= 2
    # The outcome names the narrowing as one, never as red, and only the red
    # check as settled.
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    reasons = w.st.data["outcome_reasons"]
    assert any(r.endswith("2 of the repository's own merge check(s) red or "
                          "narrowed on the final tree: lint, lint (narrowed)")
               for r in reasons), reasons
    assert [r for r in reasons if "then settled" in r] == [
        f"merge check lint is red only in test file(s) this run added "
        f"({ADDED}), which no change a re-drive round may keep can close: it "
        "was handed to a re-drive worker once, then settled "
        "(diagnostics_only_in_run_added_tests)"]


def test_a_red_and_a_narrowed_note_of_one_check_write_their_own_files(
        leerie, tmp_path):
    many = leerie._CI_DIAG_LIMIT + 1
    red = [f"src/r{i}.ts\tlint/x: red" for i in range(many)]
    hid = [f"src/h{i}.ts\tlint/x: hidden" for i in range(many)]
    notes = [{"kind": "ci_check", "key": "ci-lint", "id": "lint",
              "why": "red", "diagnostics": red},
             {"kind": "ci_check", "key": "ci-lint:narrowed", "id": "lint",
              "why": "narrowed", "diagnostics": hid}]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    got = leerie._redrive_ci_diag_files(notes, run_dir, run_dir / "notes")
    assert sorted(got) == ["ci-lint", "ci-lint:narrowed"]
    assert got["ci-lint"] != got["ci-lint:narrowed"]
    assert open(got["ci-lint"]).read().splitlines() == [
        k.replace("\t", ": ") for k in red]
    assert open(got["ci-lint:narrowed"]).read().splitlines() == [
        k.replace("\t", ": ") for k in hid]
