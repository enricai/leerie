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

The rule: `_range_wrote_defect` says whether a range wrote a row — on the
range's net change, its typed lines, or a change of one of its
`cause_paths`; a row at no line only when the range wrote every line of
its file (#1598). Both attributions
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
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.base, world.head) is True
    # The group's later commit alone never changed the cause.
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.g1, world.head) is False


def test_a_lineless_rows_own_file_is_its_cause(leerie, world):
    row = _row(file="src/new.test.ts")
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.base, world.head) is True
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.g1, world.head) is False


def test_a_cause_changed_only_before_the_range_names_no_writer(leerie, world):
    """The group never changed `tsconfig.json` nor `src/old.test.ts` in its
    range: no writer — a cause path is read in the range, not in history."""
    row = _row(file="tsconfig.json", cause_paths=["ci.yml"])
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.base, world.head) is False
    row = _row(file="tsconfig.json", cause_paths=["src/old.test.ts"])
    assert leerie._range_wrote_defect(world.git, world.head, row,
                                      world.g1, world.head) is False


def test_typed_lines_still_decide_their_own_file(leerie, world):
    """A row at a line is the writer of that line: the group changed line 2
    of `src/a.ts`, not line 1, and the whole file is no cause of a row that
    has a line."""
    assert leerie._range_wrote_defect(world.git, world.head,
                                      _row(file="src/a.ts", line=2),
                                      world.base, world.head) is True
    assert leerie._range_wrote_defect(world.git, world.head,
                                      _row(file="src/a.ts", line=1),
                                      world.base, world.head) is False
    assert leerie._range_wrote_defect(world.git, world.head,
                                      _row(file="src/a.ts", line=2),
                                      world.g1, world.head) is False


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
    asked. A row at no line of `src/a.ts`, a file the group changed at one
    line, is `unlocated` too (#1598): no group wrote the whole file, so
    which wrote the defect leerie cannot tell — never "no group wrote it"
    (`ci.yml`, which no group touched, stays absent)."""
    rec = {"rounds": [{"round": 1, "groups": [
        {"group": 0, "pre_sha": world.base, "post_sha": world.head}]}]}
    caused = _row(file="tsconfig.json", cause_paths=["src/new.test.ts"],
                  case="caused")
    nobody = _row(file="ci.yml", case="nobody")
    unlocated = _row(file="", case="unlocated")
    partly = _row(file="src/a.ts", case="partly")
    standing = _row(file="src/new.test.ts", case="standing")
    key = leerie._solution_defect_key
    got = leerie._redecision_introduced_by(
        world.st, rec, [caused, nobody, unlocated, partly, standing],
        {key(standing)}, world.head)
    assert got == {key(caused): [{"round": 1, "group": 0, "keep_items": []}],
                   key(unlocated): "unlocated",
                   key(partly): "unlocated"}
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


@pytest.fixture
def churn(leerie, tmp_path):
    """#1565's shape: a range of two commits, the first reformatting every
    line of `src/big.ts` (a trailing blank each) along with a real edit of
    line 5, the second restoring the format; a later commit outside the
    range adds three lines above and rewrites another line."""
    repo = tmp_path / "churn"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    lines = [f"line {i}" for i in range(1, 21)]
    pre = _commit(repo, {"src/big.ts": "\n".join(lines) + "\n",
                         "src/other.ts": "x\n"}, "pre")
    edited = [*lines[:4], "line 5 fixed", *lines[5:]]
    _commit(repo, {"src/big.ts": "\n".join(f"{x}  " for x in edited) + "\n",
                   "src/other.ts": "x  \n"}, "reformat, with the fix")
    post = _commit(repo, {"src/big.ts": "\n".join(edited) + "\n",
                          "src/other.ts": "x\n"}, "restore the format")
    later_lines = ["a", "b", "c", *edited]
    later_lines[12] = "line 10 rewritten later"
    later = _commit(repo, {"src/big.ts": "\n".join(later_lines) + "\n"},
                    "later")
    return types.SimpleNamespace(repo=repo, pre=pre, post=post, later=later,
                                 git=leerie._git_at(repo))


def test_formatter_churn_writes_no_line_on_net(leerie, churn):
    """Each commit of the pair rewrote line 15; on net the range wrote only
    line 5. A row at line 15 is not the range's; one at line 5 is."""
    c = churn
    assert leerie._range_wrote_defect(c.git, c.post,
                                      _row(file="src/big.ts", line=15),
                                      c.pre, c.post) is False
    assert leerie._range_wrote_defect(c.git, c.post,
                                      _row(file="src/big.ts", line=5),
                                      c.pre, c.post) is True
    # A span holding line 5 is the range's; one ending just before is not.
    assert leerie._range_wrote_defect(
        c.git, c.post, _row(file="src/big.ts", line=3, line_end=5),
        c.pre, c.post) is True
    assert leerie._range_wrote_defect(
        c.git, c.post, _row(file="src/big.ts", line=1, line_end=4),
        c.pre, c.post) is False


def test_a_lineless_row_is_written_only_by_a_net_change_of_its_file(
        leerie, churn):
    """`src/other.ts` was reformatted and put back: no net change, so a row
    at no line of it (or naming it a cause) is not the range's. `src/big.ts`
    was changed on net at line 5 only: a row at no line of it is not the
    range's either — a change of some of a file's lines says nothing of
    where in it the defect is (#1598; before, any net change of the file
    credited it)."""
    c = churn
    for row in (_row(file="src/other.ts"),
                _row(file="src/big.ts", line=15,
                     cause_paths=["src/other.ts"]),
                _row(file="src/big.ts")):
        assert leerie._range_wrote_defect(c.git, c.post, row, c.pre,
                                          c.post) is False
    # A typed cause path changed on net still credits the range.
    assert leerie._range_wrote_defect(
        c.git, c.post, _row(file="src/other.ts", cause_paths=["src/big.ts"]),
        c.pre, c.post) is True


def test_a_lineless_row_is_the_ranges_when_it_wrote_all_of_its_file(
        leerie, tmp_path):
    """#1598: a row at no line is somewhere in its file. The range wrote it
    only when its net change wrote every line of that file as the judged
    commit has it — a file it made, or rewrote whole — and never when one
    of those lines is older, the case of a defect present and unchanged on
    the range's start."""
    repo = tmp_path / "whole"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    pre = _commit(repo, {"src/kept.ts": "a\nb\nc\n",
                         "src/whole.ts": "x\ny\n",
                         "src/part.ts": "p\nq\nr\n"}, "pre")
    post = _commit(repo, {"src/made.ts": "m\nn\n",
                          "src/whole.ts": "X\nY\nZ\n",
                          "src/part.ts": "p\nQ\nr\n"}, "range")
    later = _commit(repo, {"src/made.ts": "m\nn\nlater\n"}, "later")
    g = leerie._git_at(repo)

    def wrote(path: str, rev: str) -> bool:
        return leerie._range_wrote_defect(g, rev, _row(file=path), pre, post)
    assert {p: wrote(p, post) for p in (
        "src/made.ts", "src/whole.ts", "src/part.ts", "src/kept.ts")} == {
        "src/made.ts": True, "src/whole.ts": True, "src/part.ts": False,
        "src/kept.ts": False}
    # On a later commit a line the range did not write stands in the file:
    # no longer all the range's.
    assert wrote("src/made.ts", later) is False


def test_a_grouped_rows_cited_lines_locate_it(leerie, churn):
    """#1598's shape: the conformer's row names `src/big.ts` and no line;
    the review finding grouped into it cites line 15 with its code. The row
    takes those lines and that code, and is then not written by a range
    whose net change is line 5 — while the same row at no line of the file
    would be judged by the whole file only."""
    c = churn
    row = _row(file="src/big.ts")
    finding = {"file": "./src/big.ts", "line": 15, "line_end": 15,
               "quote": "line 15", "item": 2}
    got = leerie._fill_group_anchors(row, [
        {"file": "src/other.ts", "line": 1, "quote": "x"}, finding])
    assert (got["file"], got["line"], got["line_end"], got["quote"],
            got["item"]) == ("./src/big.ts", 15, 15, "line 15", 2)
    assert leerie._solution_defect_key(got) == \
        leerie._solution_defect_key(row)
    assert leerie._range_wrote_defect(c.git, c.post, got, c.pre,
                                      c.post) is False
    # Cited at the line the range did write, it is the range's.
    at5 = leerie._fill_group_anchors(row, [{**finding, "line": 5,
                                            "line_end": 5,
                                            "quote": "line 5 fixed"}])
    assert leerie._range_wrote_defect(c.git, c.post, at5, c.pre,
                                      c.post) is True
    # A row that has lines keeps them.
    own = _row(file="src/big.ts", line=3)
    assert leerie._fill_group_anchors(own, [finding])["line"] == 3


def test_net_lines_are_read_where_they_stand_on_a_later_commit(leerie, churn):
    """Judged on a later commit: the range's line 5 is line 8 there, line 13
    was rewritten after the range — the range wrote the first, not the
    second, nor line 18 (its churned line 15, shifted)."""
    c = churn
    wrote = {n: leerie._range_wrote_defect(c.git, c.later,
                                           _row(file="src/big.ts", line=n),
                                           c.pre, c.post)
             for n in (8, 13, 18)}
    assert wrote == {8: True, 13: False, 18: False}


def test_the_net_change_is_the_same_commits_every_time(leerie, churn):
    """A resume reads the same history: the synthetic commits are fixed."""
    c = churn
    once = leerie._net_change_commit(c.git, c.pre, c.post, c.later)
    assert once is not None and once == leerie._net_change_commit(
        c.git, c.pre, c.post, c.later)
    assert _git(c.repo, "rev-parse", f"{once[0]}^") == c.pre
    assert _git(c.repo, "rev-parse", f"{once[1]}^") == once[0]
    assert _git(c.repo, "rev-parse", f"{once[1]}^{{tree}}") == _git(
        c.repo, "rev-parse", f"{c.later}^{{tree}}")
