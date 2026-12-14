"""Who wrote a solution defect is read from its typed paths, at a line or not
(DESIGN §8 *Delivery re-drive* rule 1 *A defect a kept fix wrote is handed
with that fix*, *A defect the group's own lines introduce is judged, and
given back, in the round*; §9 *A defect's location is typed*; #1176).

Before this rule both attributions — `_redrive_defect_introduced_by` (#980)
and `_redrive_own_defects` (#1121) — blamed a row's typed lines and nothing
else, so a row with no `line` was no group's. Measured (#1176): 37 of one
run's 45 solution-defect rows had no line; a re-drive group's repair wrote 4
new defects (a build configuration, a CI workflow, a test file, each made a
defect by test files the repair created), none was traced to it, no
conflict was recorded, and they came back as anonymous standing defects.

The rule: `_defect_writers` names the commits of a range that wrote a row —
those git blame names for its typed lines, and those that changed one of
its `cause_paths` (or its `file`, when it has no line). Both attributions
read it. A shipping-tree re-decision's row must name files of the commit it
judged (`_validate_conformance_result(judged=)`), and a new row with no
typed path is recorded `unlocated`.

Real git, the real functions; only the run repository's location is
pointed at the test's repository.
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest

from tests.conftest import register_worker_transcript, run_git_at as _git
from tests.test_run_final_conformance import env  # noqa: F401


def _commit(repo: Path, files: dict[str, str | None], msg: str) -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """A repository: an early commit, the run's base, then one re-drive
    group's two commits — one that adds a test file and edits line 2 of
    `src/a.ts`, one that edits the CI workflow's other job."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    early = _commit(repo, {"tsconfig.json": '{"include": ["src"]}\n',
                           "ci.yml": "jobs:\n  shard: npm test\n",
                           "src/old.test.ts": "it('old')\n",
                           "src/a.ts": "one\ntwo\nthree\n"}, "early")
    base = _commit(repo, {"src/old.test.ts": "it('old', () => {})\n"},
                   "base: before the group")
    g1 = _commit(repo, {"src/new.test.ts": "it('new')\n",
                        "src/a.ts": "one\nTWO\nthree\n"},
                 "group: add a test file")
    head = _commit(repo, {"docs.md": "notes\n"}, "group: docs")
    st = types.SimpleNamespace(data={}, run_dir=tmp_path / "run")
    monkeypatch.setattr(leerie, "_run_repo", lambda _st: repo)
    return types.SimpleNamespace(repo=repo, st=st, early=early, base=base,
                                 g1=g1, head=head,
                                 git=leerie._git_at(repo))


def _row(**kw) -> dict:
    return {"kind": "unhandled_path", "where": kw.pop("where", "somewhere"),
            "concrete_case": kw.pop("case", "a case"),
            "why_ships_a_defect": "it fails", **kw}


def test_a_lineless_row_is_written_by_the_commit_that_changed_its_cause(
        leerie, world):
    """#1176's shape: the defect sits in a configuration the group never
    touched, made a defect by the test file the group created."""
    row = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"])
    assert leerie._defect_writers(world.git, world.head, row,
                                  f"{world.base}..{world.head}") == {world.g1}


def test_a_lineless_rows_own_file_is_its_cause(leerie, world):
    row = _row(file="src/new.test.ts")
    assert leerie._defect_writers(world.git, world.head, row,
                                  f"{world.base}..{world.head}") == {world.g1}


def test_a_cause_changed_only_before_the_range_names_no_writer(leerie, world):
    """The group never changed `tsconfig.json` nor `src/old.test.ts` in its
    range: no writer — a cause path is read in the range, not in history."""
    row = _row(file="tsconfig.json", cause_paths=["ci.yml"])
    assert leerie._defect_writers(world.git, world.head, row,
                                  f"{world.base}..{world.head}") == set()
    row = _row(file="tsconfig.json", cause_paths=["src/old.test.ts"])
    assert leerie._defect_writers(world.git, world.head, row,
                                  f"{world.g1}..{world.head}") == set()


def test_typed_lines_still_decide_their_own_file(leerie, world):
    """A row at a line is the writer of that line: the group changed line 2
    of `src/a.ts`, not line 1, and the whole file is no cause of a row that
    has a line."""
    rng = f"{world.base}..{world.head}"
    assert leerie._defect_writers(world.git, world.head,
                                  _row(file="src/a.ts", line=2),
                                  rng) == {world.g1}
    assert leerie._defect_writers(world.git, world.head,
                                  _row(file="src/a.ts", line=1),
                                  rng) == set()


def test_introduced_by_names_the_group_for_a_lineless_row(leerie, world):
    rec = {"rounds": [{"round": 1, "groups": [
        {"group": 0, "pre_sha": world.base, "post_sha": world.head,
         "probes_after": {"3": "pass"}}]}]}
    row = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"])
    got = leerie._redrive_defect_introduced_by(world.st, rec, row,
                                               world.head)
    assert [(a["round"], a["group"], a["pre_sha"], a["post_sha"],
             a["keep_items"]) for a in got] == [
        (1, 0, world.base, world.head, [3])]
    # A group whose range holds none of the row's writers is not named.
    rec["rounds"][0]["groups"][0]["pre_sha"] = world.g1
    assert leerie._redrive_defect_introduced_by(world.st, rec, row,
                                                world.head) == []


def test_own_defects_include_a_lineless_row_the_round_caused(leerie, world):
    caused = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"],
                  case="the new test is type-checked")
    elsewhere = _row(file="ci.yml", case="the shard job")
    world.st.data["conformance"] = {"_shipped": {
        "sha": world.head, "residual_defects": [caused, elsewhere]}}
    own, reported = leerie._redrive_own_defects(world.st, set(), world.base,
                                                world.head)
    assert [d["concrete_case"] for d in own] == [
        "the new test is type-checked"]
    assert reported == {leerie._solution_defect_key(caused),
                        leerie._solution_defect_key(elsewhere)}


def test_the_row_keeps_its_cause_paths(leerie):
    row = leerie._residual_defect_row(
        _row(file="a.ts", cause_paths=[" ./src/new.test.ts ", "",
                                       "src/new.test.ts", "ci.yml"]))
    assert row["cause_paths"] == ["src/new.test.ts", "ci.yml"]
    assert "cause_paths" not in leerie._residual_defect_row(_row(file="a"))


def _result(*defects: dict) -> dict:
    return {"rules_files_read": [], "solution_defects": list(defects)}


def test_a_row_names_files_of_the_tree_judged(leerie, world):
    """The shipping-tree re-decision's round moved `src/new.test.ts` in its
    own checkout; a row naming the moved path is not of the judged
    commit."""
    def judged(p: str) -> bool:
        return (leerie._blob_at(world.st, world.head, p) is not None
                or leerie._blob_at(world.st, world.base, p) is not None)

    ok = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"])
    assert leerie._validate_conformance_result(
        _result(ok), str(world.repo), deleted=frozenset(),
        judged=judged) is None
    moved = _row(file="scripts/new.test.ts")
    err = leerie._validate_conformance_result(
        _result(ok, moved), str(world.repo), deleted=frozenset(),
        judged=judged)
    assert err is not None and "'scripts/new.test.ts'" in err
    err = leerie._validate_conformance_result(
        _result(_row(file="tsconfig.json",
                     cause_paths=["scripts/new.test.ts"])),
        str(world.repo), deleted=frozenset(), judged=judged)
    assert err is not None and "'scripts/new.test.ts'" in err
    # Absent from the judged commit but on the run's base: a deletion the
    # run made, which is a location of the tree judged.
    _commit(world.repo, {"ci.yml": None}, "delete")
    gone = _row(file="tsconfig.json", cause_paths=["ci.yml"])
    assert leerie._validate_conformance_result(
        _result(gone), str(world.repo), deleted=frozenset(),
        judged=lambda p: (
            leerie._blob_at(world.st, "HEAD", p) is not None
            or leerie._blob_at(world.st, world.base, p) is not None)) is None


def test_cause_paths_are_typed_paths(leerie, world):
    v = leerie._validate_conformance_result
    assert v(_result(_row(file="a.ts", cause_paths=["src/new.test.ts"])),
             str(world.repo), deleted=frozenset()) is None
    for bad in ("src/new.test.ts", [""], [3]):
        err = v(_result(_row(file="a.ts", cause_paths=bad)),
                str(world.repo), deleted=frozenset())
        assert err is not None and "cause_paths" in err
    schema = leerie.SCHEMAS["conformer"]["properties"]["solution_defects"]
    assert schema["items"]["properties"]["cause_paths"] == {
        "type": "array", "items": {"type": "string"}}
    assert schema["items"]["properties"]["kind"]["enum"] == list(
        leerie._SOLUTION_DEFECT_KINDS)


def test_the_redecision_records_unlocated_apart_from_no_writer(leerie,
                                                               world):
    """A new row with no typed path is `unlocated`; one with a path no group
    wrote is absent; one the group caused names it; a standing row is not
    asked."""
    rec = {"rounds": [{"round": 1, "groups": [
        {"group": 0, "pre_sha": world.base, "post_sha": world.head}]}]}
    caused = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"],
                  case="caused")
    nobody = _row(file="ci.yml", case="nobody")
    unlocated = _row(file="", case="unlocated")
    standing = _row(file="src/new.test.ts", case="standing")
    key = leerie._solution_defect_key
    got = leerie._redecision_introduced_by(
        world.st, rec, [caused, nobody, unlocated, standing],
        {key(standing)}, world.head)
    assert got == {key(caused): [{"round": 1, "group": 0, "keep_items": []}],
                   key(unlocated): "unlocated"}
    assert [a["group"] for a in rec["defects_introduced"][key(caused)]] == [0]


def test_a_shipping_tree_row_off_the_judged_tree_is_restated_by_its_round(
        env, monkeypatch):  # noqa: F811
    """#1176's row: the re-decision's round moved a file in its own checkout
    (a change that never ships) and named the moved path. The real
    re-decision asks that round's session once to restate it; the restated
    row, naming the file of the judged commit, is the one recorded."""
    from tests.test_final_defects_of_the_shipping_tree import (
        DEFECT, _commit as _ship_commit, _final_pass, _redecide)
    from tests.test_defect_standing_from_shipped_tree import (
        restatement_reply)
    from tests.test_run_final_conformance import _clean_result
    import json

    leerie, st = env["leerie"], env["st"]
    _final_pass(env, monkeypatch)
    _ship_commit(env["staging"], "lib.test.py", "x = 1\n",
                 "re-drive: a test file")
    moved = {**DEFECT, "file": "tests/lib_test.py", "line": None,
             "concrete_case": "the moved test is not run"}
    moved.pop("line")
    restated = {**moved, "file": "src.py",
                "cause_paths": ["lib.test.py"]}
    calls: list[dict] = []
    log = leerie._worker_log_path(st.run_dir, "final-conformer-shipped",
                                  "conformer")

    async def fake(**kw):
        if kw["schema_key"] == "restatement_judge":
            return restatement_reply(kw["user_prompt"])
        calls.append({"sid": kw["sid"], "resume": kw.get("resume_session"),
                      "prompt": kw["user_prompt"]})
        if kw.get("resume_session") is None:
            cwd = Path(kw["cwd"])
            (cwd / "tests").mkdir(exist_ok=True)
            _git(cwd, "mv", "lib.test.py", "tests/lib_test.py")
            _git(cwd, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
                 "-qm", "conformer: move the test")
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(json.dumps({"type": "system",
                                       "session_id": "S-1"}) + "\n")
            register_worker_transcript(log)
            return _clean_result(solution_defects=[{**moved, "fixed": True}])
        return _clean_result(solution_defects=[{**restated, "fixed": True}])
    monkeypatch.setattr(leerie, "claude_p", fake)
    rec = _redecide(env)
    assert "error" not in rec, rec.get("error")
    assert [(c["sid"], c["resume"]) for c in calls] == [
        ("final-conformer-shipped", None),
        ("final-conformer-shipped-malformed1", "S-1")]
    assert "'tests/lib_test.py'" in calls[1]["prompt"]
    assert [(d["file"], d.get("cause_paths")) for d in
            rec["residual_defects"]
            if d["concrete_case"] == moved["concrete_case"]] == [
        ("src.py", ["lib.test.py"])]
