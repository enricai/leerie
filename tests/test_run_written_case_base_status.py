"""A run-written case counts as evidence only if it fails on the base (DESIGN
§8 *A run-written case counts as evidence only if it fails on the base*).

A test the run wrote that passes on the base code too proves nothing about the
change. So every case of a test file the run added or changed is run on the
base: the run's OWN version of the file, laid over the base's code in a commit
leerie makes in the run's repository, rerun under B* in a kept tree of the
run's measurement pool (`measure-<n>`, formerly `cases-base`) installed from
the run's stores, through the repository's own test command. A case is `fails` (ran and failed in every base rerun), `passes`,
`not_run` (its file did not load there, or it was never collected) or `flaky`.
Only `fails` counts: as covering the change (`_measure_subtask_coverage`) and
as a verified test citation of the delivery judge (`_verify_delivery_cite`) —
and one case more (pre-registration amendment 1): a case whose file failed to
load on the base in every base rerun counts when, in the same B* measurement,
its file loaded on the head and the case passed in every head rerun (a
subtask that adds a module and its tests). A file that loads nowhere counts
for nothing. And a case the run left as it was, in a file it touched, counts
as an existing test does, whatever it does on the base (pre-registration
amendment 2): the rule is about the cases the run wrote or changed. Nothing is
gated and no test is deleted.

Every test here drives the real functions over a real git repository and a real
pytest, confined as a measurement is; nothing but `claude_p` is ever reached
past, and nothing is stubbed. The coverage consumer runs on the coverage
detector's stand-in vitest (`tests/test_coverage_redrive.py`), the one runner
that measurement reads, here given per-case results.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, per_repo, worker_exit
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _st, _staging
from tests.vitest_stub import VITEST_CLI

BUGGY = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
OLD_TEST = ("from calc import add\n\n"
            "def test_identity():\n    assert add(0, 0) == 0\n")
# The run's tests. `test_adds_two_numbers` fails on the base (add subtracts)
# and passes on the fix; `test_zero_is_zero` passes on both; every case of
# `test_newmod.py` imports a module the run added, so on the base its file
# never loads.
RUN_TEST = ("from calc import add\n\n"
            "def test_adds_two_numbers():\n"
            "    assert add(2, 3) == 5\n\n"
            "def test_zero_is_zero():\n"
            "    assert add(0, 0) == 0\n")
NEWMOD = "def double(x):\n    return 2 * x\n"
NEWMOD_TEST = ("from newmod import double\n\n"
               "def test_doubles():\n    assert double(2) == 4\n")
# An existing test file the run changed: its old case kept, one case added
# that fails on the base.
OLD_TEST_CHANGED = (OLD_TEST + "\n"
                    "def test_adds_negative():\n"
                    "    assert add(-1, -1) == -2\n")


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


class World:
    """A base whose `add` subtracts, one existing test, and a run whose
    staging fixes `add` and writes tests, `base_sha` recorded as
    `phase_execute` does."""

    def __init__(self, leerie, tmp_path: Path):
        self.leerie = leerie
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@x")
        _git(repo, "config", "user.name", "t")
        (repo / "calc.py").write_text(BUGGY)
        (repo / "conftest.py").write_text(
            "import sys, pathlib\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
        (repo / ".leerie").mkdir()
        (repo / ".leerie" / "config.toml").write_text(
            'test = "python3 -m pytest -q -p no:cacheprovider tests"\n'
            'test_scoped = "python3 -m pytest -q -p no:cacheprovider'
            ' {test_files}"\n')
        (repo / ".gitignore").write_text("__pycache__/\n.leerie/\n")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_old.py").write_text(OLD_TEST)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        self.base = _git(repo, "rev-parse", "HEAD")
        self.st = _st(leerie, tmp_path, repo, self.base,
                      working_branch="main", base_sha=self.base)
        self.staging = _staging(self.st, repo)
        self.leerie_dir = self.st.run_dir
        caps = dict(leerie.DEFAULT_CAPS)
        caps.update(worker_timeout_sec=120, confirm_pairs=2,
                    confirm_intermittent_repeats=0)
        self.caps = caps

    def commit(self, files: dict[str, str]) -> str:
        for rel, text in files.items():
            p = self.staging / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        _git(self.staging, "add", "-A")
        _git(self.staging, "commit", "-qm", "run")
        return _git(self.staging, "rev-parse", "HEAD")

    def the_run(self, newmod: bool = True) -> str:
        files = {"calc.py": FIXED, "tests/test_run.py": RUN_TEST,
                 "tests/test_old.py": OLD_TEST_CHANGED}
        if newmod:
            files.update({"newmod.py": NEWMOD,
                          "tests/test_newmod.py": NEWMOD_TEST})
        return self.commit(files)

    def measure(self) -> dict:
        return asyncio.run(self.leerie._run_written_case_base_status(
            self.st, self.caps, str(self.staging), self.base, label="t",
            log_path=self.st.run_dir / "logs" / "t.log"))


def _by_name(rec: dict) -> dict[str, str]:
    """`{file::case: status}` with the case's bare test name."""
    out = {}
    for f, ent in rec["files"].items():
        for cid, status in ent["cases"].items():
            out[f"{f}::{cid.rsplit('.', 1)[-1]}"] = status
    return out


def _line_of(text: str, needle: str) -> int:
    return next(i + 1 for i, ln in enumerate(text.split("\n")) if needle in ln)


def _cite(world: World, rel: str, needle: str) -> dict:
    text = (world.staging / rel).read_text()
    ln = _line_of(text, needle)
    return {"path": rel, "line_start": ln, "line_end": ln + 1,
            "quote": text.split("\n")[ln - 1].strip()}


# --- the measurement ----------------------------------------------------------

def test_each_run_written_case_gets_its_status_on_the_base(leerie, tmp_path):
    w = World(leerie, tmp_path)
    head = w.the_run()
    rec = w.measure()
    assert rec["measured"] is True, rec
    assert rec["base"] == w.base
    assert _by_name(rec) == {
        # Fails on the base, passes on the fix: the only evidence.
        "tests/test_run.py::test_adds_two_numbers": "fails",
        # Passes on the base too: proves nothing about the change.
        "tests/test_run.py::test_zero_is_zero": "passes",
        # Its file imports a module the base lacks: a load error is never
        # `fails`.
        "tests/test_newmod.py::test_doubles": "not_run",
        # A changed existing file: the run's version ran on the base, so
        # its added case is measured too, not only the base's own copy.
        "tests/test_old.py::test_adds_negative": "fails",
    }
    # Its old case the run left as it was counts as an existing test does,
    # so it is not measured on the base at all (#610).
    assert rec["files"]["tests/test_old.py"]["unchanged"] == [
        "tests/test_old.py :: tests.test_old.test_identity"]
    # The commit measured is the base's tree with the run's test files laid
    # over it — the base's code, the run's tests — in the run's repository.
    repo = leerie._run_repo_path(w.st.run_dir)
    assert _git(repo, "rev-parse", f"{rec['commit']}^") == w.base
    assert _git(repo, "show", f"{rec['commit']}:calc.py") + "\n" == BUGGY
    assert _git(repo, "show", f"{rec['commit']}:tests/test_run.py") + "\n" \
        == RUN_TEST
    # Only test files are laid over: the run's new module is not there.
    assert subprocess.run(
        ["git", "--git-dir", str(repo), "cat-file", "-e",
         f"{rec['commit']}:newmod.py"], capture_output=True).returncode != 0
    for rel in ("tests/test_run.py", "tests/test_newmod.py",
                "tests/test_old.py"):
        assert rec["files"][rel]["blob"] == _git(
            w.staging, "rev-parse", f"HEAD:{rel}")
    # Staging is untouched, still at the run's commit.
    assert _git(w.staging, "rev-parse", "HEAD") == head
    assert _git(w.staging, "status", "--porcelain") == ""


def test_each_status_rests_on_every_base_rerun(leerie, tmp_path, monkeypatch):
    """B* side A is rerun `confirm_pairs` times against the commit, the
    tree's own observation standing for side B: each status reads every
    base report. (With a file that fails to load there, the others are
    confirmed once more without it: the first test.)"""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    calls: list[str] = []
    real = leerie._capture_failing_test_ids

    async def counted(tree, cmd, st, caps, **kw):
        calls.append(os.path.basename(str(tree)))
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", counted)
    rec = w.measure()
    assert rec["measured"] is True
    assert _by_name(rec)["tests/test_run.py::test_adds_two_numbers"] == "fails"
    # Side A runs in a tree of the run's measurement pool (`measure-<n>`,
    # formerly the `cases-base` tree), at the commit leerie made.
    pool = {e["path"].name for p in leerie._MEASURE_POOLS.values() for e in p}
    assert pool
    base_runs = [c for c in calls if c in pool]
    assert len(base_runs) == w.caps["confirm_pairs"]
    # One run of the tree's own files, never rerun.
    assert len(calls) - len(base_runs) == 1


def test_the_tree_run_is_the_command_as_written_and_only_reruns_are_serial(
        leerie, tmp_path, monkeypatch):
    """#589: the tree's own run only names the cases, which the base's
    reruns then read, so it is the repository's scoped command exactly as
    written — its own parallelism and per-test timeout kept — and never the
    serial form, which made a 131-file run take the files one at a time for
    over an hour. Each base rerun is B*'s, and serial (DESIGN §9 *Which
    failures are new*, step 2). Read from the commands that really ran."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    ran: list[str] = []
    real = leerie._run_streaming

    async def spy(argv, *a, **kw):
        ran.append(str(kw.get("label")))
        return await real(argv, *a, **kw)
    monkeypatch.setattr(leerie, "_run_streaming", spy)
    rec = w.measure()
    assert rec["measured"] is True, rec
    written = ("python3 -m pytest -q -p no:cacheprovider "
               "tests/test_old.py tests/test_run.py")
    tree = [r.split(": ", 1)[1] for r in ran if r.startswith("t-cases-ids: ")]
    base = [r.split(": ", 1)[1] for r in ran
            if r.startswith("t-cases-base")]
    assert tree == [written]
    # Each base rerun is that command over the same files, serial; the
    # files' order is B*'s shortest-first sizing, by recorded duration.
    head, _, _ = written.partition(" tests/")
    assert len(base) == w.caps["confirm_pairs"]
    for b in base:
        assert b.startswith(head + " ") and b.endswith(" -p no:xdist")
        assert sorted(b[len(head) + 1:-len(" -p no:xdist")].split()) == [
            "tests/test_old.py", "tests/test_run.py"]
    # The statuses are the base reruns', as before.
    assert _by_name(rec)["tests/test_run.py::test_adds_two_numbers"] == "fails"
    assert _by_name(rec)["tests/test_run.py::test_zero_is_zero"] == "passes"


def test_no_kept_base_rerun_stands_in_for_a_measured_one(leerie, tmp_path,
                                                         monkeypatch):
    """Each status reads a real base rerun's report (which cases ran, which
    file failed to load); a kept rerun has none, so the run's history of
    base reruns is neither read nor written here."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)

    def refuse(*a, **k):
        raise AssertionError("the kept rerun history was used")
    monkeypatch.setattr(leerie, "_base_rerun_served", refuse)
    monkeypatch.setattr(leerie, "_record_base_rerun", refuse)
    rec = w.measure()
    assert rec["measured"] is True, rec
    assert _by_name(rec)["tests/test_run.py::test_adds_two_numbers"] == "fails"
    assert _by_name(rec)["tests/test_run.py::test_zero_is_zero"] == "passes"
    assert "base_rerun_memo" not in w.st.data


def test_a_second_measurement_of_the_same_files_is_reused(leerie, tmp_path,
                                                         monkeypatch):
    w = World(leerie, tmp_path)
    w.the_run()
    first = w.measure()
    ran: list[str] = []

    async def none(*a, **k):
        ran.append("run")
        return None
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", none)
    assert w.measure() == first
    assert ran == []
    # A changed test file is a different commit: measured again.
    w.commit({"tests/test_run.py": RUN_TEST + "\n# more\n"})
    again = w.measure()
    assert ran and again["measured"] is False


def _spy_files(leerie, monkeypatch) -> list[list[str]]:
    """The test files each runner call (the tree's own run and every base
    rerun) is handed, in order."""
    calls: list[list[str]] = []
    real = leerie._capture_failing_test_ids

    async def spy(tree, cmd, st, caps, **kw):
        calls.append(sorted(kw.get("files") or []))
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", spy)
    return calls


def test_a_file_measured_for_one_set_is_not_measured_again_for_a_larger_one(
        leerie, tmp_path, monkeypatch):
    """#946: a subtask's coverage gate measures its own test file, then the
    delivery gate asks about every file of the run. The file already
    measured, unchanged on the same base, is read from the memo: no runner
    call of the second measurement names it, and its statuses are the
    first's. Only the file with no measurement is run."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST})
    first = w.measure()
    assert first["measured"] is True, first
    calls = _spy_files(leerie, monkeypatch)
    w.commit({"newmod.py": NEWMOD, "tests/test_newmod.py": NEWMOD_TEST})
    second = w.measure()
    assert second["measured"] is True, second
    assert calls, "the new file was not measured"
    assert all(c == ["tests/test_newmod.py"] for c in calls), calls
    assert (second["files"]["tests/test_run.py"]
            == first["files"]["tests/test_run.py"])
    assert _by_name(second) == {
        "tests/test_run.py::test_adds_two_numbers": "fails",
        "tests/test_run.py::test_zero_is_zero": "passes",
        "tests/test_newmod.py::test_doubles": "not_run"}
    assert second["files"]["tests/test_newmod.py"]["base_load_error"] is True
    # Asked again about the whole set: nothing left to run.
    calls.clear()
    assert w.measure()["files"] == second["files"]
    assert calls == []


def test_a_changed_test_helper_measures_the_file_again(leerie, tmp_path,
                                                       monkeypatch):
    """A file's base status is of what it runs on, the test helpers laid
    over the base with it among them: a helper the run changed since the
    file was measured makes it a different measurement."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST})
    first = w.measure()
    assert first["measured"] is True, first
    calls = _spy_files(leerie, monkeypatch)
    w.commit({"tests/helpers.py": "ANSWER = 42\n"})
    again = w.measure()
    assert again["measured"] is True, again
    assert calls and calls[0] == ["tests/test_run.py"], calls
    assert _by_name(again) == _by_name(first)


def test_no_scoped_test_command_is_unmeasured(leerie, tmp_path):
    w = World(leerie, tmp_path)
    (w.st.repo_root / ".leerie" / "config.toml").write_text("")
    w.the_run()
    rec = w.measure()
    assert rec["measured"] is False
    assert "scoped test command" in rec["why"]
    assert rec["files"] == {}


# --- the delivery judge's citations -----------------------------------------

def test_a_cite_of_a_base_passing_case_verifies_nothing(leerie, tmp_path):
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    assert set(record.base_status) == {"tests/test_run.py",
                                       "tests/test_newmod.py",
                                       "tests/test_old.py"}

    def verify(rel: str, needle: str) -> str:
        return leerie._verify_delivery_cite(_cite(w, rel, needle), w.staging,
                                            record, {})
    assert verify("tests/test_run.py", "def test_adds_two_numbers") == "ok"
    assert verify("tests/test_run.py", "add(2, 3) == 5") == "ok"
    assert verify("tests/test_run.py",
                  "def test_zero_is_zero") == "test_passes_on_base"
    assert verify("tests/test_run.py",
                  "add(0, 0) == 0") == "test_passes_on_base"
    # Its file cannot load on the base (the module is new) and it passed in
    # every head rerun beside the base's: evidence (amendment 1).
    assert verify("tests/test_newmod.py", "def test_doubles") == "ok"
    assert verify("tests/test_old.py",
                  "def test_adds_negative") == "ok"
    # The file's own case the run left as it was counts as an existing test
    # does, though it passes on the base (amendment 2).
    assert verify("tests/test_old.py", "def test_identity") == "ok"
    # An import above every case is in no case.
    assert verify("tests/test_run.py",
                  "from calc import add") == "test_outside_case"
    # A production file and a file the run did not write are as before.
    assert verify("calc.py", "return a + b") == "ok"
    assert not set(leerie._DELIVERY_CITE_NOT_BASE_FAILING) \
        & leerie._DELIVERY_CITE_OK


def test_a_met_resting_only_on_a_base_passing_case_is_unverified_not_unmet(
        leerie, tmp_path):
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)

    def verdict(*cites: dict) -> dict:
        return {"met": True, "parts": [{"status": "met",
                                        "requirement": "add adds",
                                        "cites": list(cites)}]}
    passing = _cite(w, "tests/test_run.py", "def test_zero_is_zero")
    failing = _cite(w, "tests/test_run.py", "def test_adds_two_numbers")
    assert leerie._delivery_verdict_check(
        verdict(passing), w.staging, record, {}) == ("unverified",
                                                     "part_uncited")
    assert leerie._delivery_verdict_check(
        verdict(failing), w.staging, record, {}) == ("met", "")
    assert leerie._delivery_verdict_check(
        verdict(passing, failing), w.staging, record, {}) == ("met", "")
    # A real test, only no evidence: never a refutation of the part.
    part = verdict(passing)["parts"][0]
    assert leerie._part_is_mechanical_unmet(part, w.staging, record,
                                            {}) is False
    # ... whereas a fabricated quote still is.
    fake = {**passing, "quote": "assert add(9, 9) == 1234"}
    assert leerie._part_is_mechanical_unmet(
        {**part, "cites": [fake]}, w.staging, record, {}) is True


def test_a_decision_in_a_run_written_test_file_is_located_not_gated(
        leerie, tmp_path):
    """DESIGN §8 *A run-written case counts as evidence only if it fails on
    the base*: a citation that locates a decision's code — its `at`, the
    code its `excluded_by` says rules the case out — is checked for its
    file, lines and content only. Lines of a run-written test file outside
    any case or in a case passing on the base still locate code there, so
    the hunk is answered and the break it shows stands on its check; the
    same lines offered as evidence stay no evidence."""
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    rel = "tests/test_run.py"
    at = _cite(w, rel, "from calc import add")              # in no case
    at["line_end"] = at["line_start"]
    rule_out = _cite(w, rel, "def test_zero_is_zero")       # base-passing
    rule_out["line_end"] = rule_out["line_start"]
    assert leerie._verify_delivery_cite(at, w.staging, record,
                                        {}) == "test_outside_case"
    assert leerie._verify_delivery_cite(rule_out, w.staging, record,
                                        {}) == "test_passes_on_base"
    n = len(RUN_TEST.rstrip("\n").split("\n"))
    entry = {"checklist_index": 1, "member_of": 0, "path": rel, "line": 1,
             "end": n, "addition": True, "decisions": True,
             "part": f"{rel}:1 — lines 1–{n} this run added"}
    part = {"requirement": "hunk", "kind": "static", "status": "met",
            "checklist_index": 1, "cites": [],
            "decisions": [{"at": at, "handles": "an import",
                           "excluded_by": [rule_out], "failure": "none",
                           "asked_by": []}]}
    a = at["line_start"]
    r = rule_out["line_start"]
    breaks = leerie._delivery_breaks(part, entry, w.staging, record, {})
    assert breaks == [{"rule": "defensive", "path": rel, "at": [a, a],
                       "excluded": [[rel, r, r]]}]
    key = leerie._delivery_break_key(breaks[0])
    decide = leerie._delivery_decide_hunk
    assert decide(part, entry, w.staging, record, {},
                  checks={key: True}) == "unmet"
    assert decide(part, entry, w.staging, record, {},
                  checks={key: False}) == "met"


# --- a part's citation of its own entry's hunk (#612) ------------------------

def _first_added_cite(w: World, entry_part: str) -> dict:
    """A cite of the first non-blank line a checklist entry's hunk adds,
    read from the entry's `<path>:<line> — lines A–B this run added`."""
    m = re.match(r"(\S+?):(\d+)", entry_part)
    rel, ln = m.group(1), int(m.group(2))
    lines = (w.staging / rel).read_text().split("\n")
    while not lines[ln - 1].strip():
        ln += 1
    return {"path": rel, "line_start": ln, "line_end": ln,
            "quote": lines[ln - 1]}


@pytest.mark.parametrize("over", ["run_additions", "run_decisions"])
def test_a_whole_diff_item_is_answered_by_its_hunks_own_lines(
        leerie, tmp_path, monkeypatch, over):
    """#612, real path (real git, the real base measurement, the real
    `_delivery_judge_unmet`; only `claude_p` stubbed). An item over the
    run's whole diff is judged hunk by hunk, and the judge answers each
    hunk `met` citing the first line it adds — as its prompt asks. Two
    hunks are whole run-written test files whose first line is an import
    above every case: as evidence that cite verifies nothing
    (`test_outside_case`), but it is the hunk's own line, the very thing
    the entry asks about (DESIGN §8 *A part's citation of the hunk its own
    entry lists locates code too*). Every hunk is answered by the first
    call, the item is judged met in one sample — not re-asked over
    `d1_pack_items` rounds and left unknown in every sample."""
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    item = {"item": "Never name the word zeta anywhere in the change."}
    shown: list[list[int]] = []
    header = {"tests/test_run.py": "from calc import add",
              "tests/test_newmod.py": "from newmod import double"}

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": [{"item_index": 0, "checklist_index": 0,
                              "over": over, "set": "the run's code",
                              "members": [], "searches": []}]}
        assert kw["schema_key"] == "delivery_judge", kw["schema_key"]
        ents = re.findall(r'"checklist_index": (\d+),\s*"part": "([^"]*)"',
                          kw["user_prompt"])
        shown.append([int(a) for a, _ in ents])
        parts = []
        for a, text in ents:
            a = int(a)
            if a == 0:
                parts.append({"requirement": "item", "kind": "static",
                              "status": "met", "checklist_index": 0,
                              "cites": [_cite(w, "calc.py", "return a + b")]})
                continue
            c = _first_added_cite(w, text)
            # The header import verifies nothing as evidence: the scenario.
            if c["path"] in header:
                assert c["quote"] == header[c["path"]]
                assert leerie._verify_delivery_cite(
                    c, w.staging, record, {}) == "test_outside_case"
            # On an item over the run's decisions, one hunk is answered by a
            # decision on its header line: code decides it, and its `at` is
            # what shows the hunk answered.
            decisions = ([{"at": c, "handles": "an import",
                           "excluded_by": [], "failure": "none",
                           "asked_by": []}]
                         if over == "run_decisions"
                         and c["path"] == "tests/test_run.py" else [])
            parts.append({"requirement": "hunk", "kind": "static",
                          "status": "met", "checklist_index": a,
                          "cites": [c] if not decisions else [],
                          "decisions": decisions})
        return {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                              "parts": parts}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    unmet, samples, _ = asyncio.run(leerie._delivery_judge_unmet(
        "t", [item], w.staging, w.st, dict(w.caps),
        {"delivery_judge": "sonnet", "delivery_enumerator": "sonnet",
         "delivery_break_check": "sonnet"},
        dict.fromkeys(("delivery_judge", "delivery_enumerator",
                       "delivery_break_check"), "medium"),
        "pre", exec_digest=record, item_details=details, routing=routing))
    # The declared part, then one entry per hunk: calc.py, newmod.py and
    # the three test files.
    assert shown == [[0, 1, 2, 3, 4, 5]]
    assert unmet == []
    assert samples == 1
    assert routing.get("not_inspected") is None
    assert details[0]["unmet_votes"] == 0
    assert details[0].get("not_inspected") is None
    assert details[0].get("uninspected") is None


def test_the_base_status_rule_still_holds_off_the_entrys_own_hunk(
        leerie, tmp_path):
    """The hunk's own lines locate code only for the part answering that
    hunk's entry: the same header import answering a declared entry, and a
    base-passing case cited for another file's hunk, still verify nothing;
    a fabricated quote inside the hunk still refutes it; and a decided
    part whose decision sits on a run-written test file's header answers
    its hunk."""
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    rel = "tests/test_run.py"
    n = len(RUN_TEST.rstrip("\n").split("\n"))
    declared = {"checklist_index": 0, "part": "never name zeta"}
    calc = {"checklist_index": 1, "member_of": 0, "path": "calc.py",
            "line": 2, "end": 2, "addition": True, "part": "calc.py:2"}
    run = {"checklist_index": 2, "member_of": 0, "path": rel, "line": 1,
           "end": n, "addition": True, "part": f"{rel}:1"}
    entries = [declared, calc, run]
    header = _cite(w, rel, "from calc import add")
    header["line_end"] = header["line_start"]
    passing = _cite(w, rel, "def test_zero_is_zero")
    passing["line_end"] = passing["line_start"]
    status = leerie._delivery_entry_cite_status
    assert status(header, run, w.staging, record, {}) == "ok"
    assert status(passing, run, w.staging, record, {}) == "ok"
    assert status(header, declared, w.staging, record,
                  {}) == "test_outside_case"
    assert status(header, None, w.staging, record, {}) == "test_outside_case"
    assert status(passing, calc, w.staging, record,
                  {}) == "test_passes_on_base"
    fake = {**header, "quote": "from calc import subtract_everything"}
    assert status(fake, run, w.staging, record, {}) == "absent"

    def part(ci: int, *cites: dict) -> dict:
        return {"requirement": "p", "kind": "static", "status": "met",
                "checklist_index": ci, "cites": list(cites)}
    v = {"item_index": 0, "met": True,
         "parts": [part(0, header), part(1, passing), part(2, header)]}
    assert leerie._delivery_answered_entries(v, w.staging, record, {},
                                             entries) == {2}
    screened = leerie._delivery_screen_sample(
        {"verdicts": [v]}, w.staging, record, {}, {0: entries})["verdicts"][0]
    assert [p["status"] for p in screened["parts"]] == [
        "not_inspected", "not_inspected", "met"]
    assert leerie._part_is_mechanical_unmet(part(2, fake), w.staging, record,
                                            {}, run) is True

    decided = {**run, "decisions": True}
    v = {"item_index": 0, "met": True, "parts": [
        {"requirement": "h", "kind": "static", "status": "met",
         "checklist_index": 2, "cites": [],
         "decisions": [{"at": header, "handles": "an import",
                        "excluded_by": [], "failure": "none",
                        "asked_by": []}]}]}
    got = leerie._delivery_decide_verdict(v, [declared, calc, decided], [2],
                                          w.staging, record, {}, "", {})
    assert [p["status"] for p in got["parts"]] == ["met"]
    assert leerie._delivery_answered_entries(
        got, w.staging, record, {}, [declared, calc, decided]) == {2}


def test_a_hunk_answered_by_its_own_lines_leaves_a_worker_only_met_to_a_person(
        leerie, tmp_path):
    """A met whose one part is answered by its hunk's own lines and whose
    other rests only on a command a worker ran is a worker-only met — to
    human verification, never an unmet vote to re-drive: the screen and
    `_mark_worker_only` read the hunk's own lines alike."""
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    measured = leerie._delivery_record(w.leerie_dir, w.st, None)
    cmd = "python3 -m pytest -q tests/test_run.py"
    entry = f"[worker t1] {cmd}\n  2 passed in 0.01s"
    record = leerie._ExecutedRecord(entry, "", [(entry, cmd)],
                                    measured.base_status)
    rel = "tests/test_run.py"
    n = len(RUN_TEST.rstrip("\n").split("\n"))
    entries = [{"checklist_index": 0, "part": "the suite passes"},
               {"checklist_index": 1, "member_of": 0, "path": rel,
                "line": 1, "end": n, "addition": True, "part": f"{rel}:1"}]
    header = _cite(w, rel, "from calc import add")
    header["line_end"] = header["line_start"]
    ran = {"path": "RECORD", "line_start": 0, "line_end": 0,
           "quote": "2 passed in 0.01s"}
    raw = {"verdicts": [{"item_index": 0, "met": True, "evidence": "e",
                         "parts": [
                             {"requirement": "suite", "kind": "static",
                              "status": "met", "checklist_index": 0,
                              "cites": [ran]},
                             {"requirement": "hunk", "kind": "static",
                              "status": "met", "checklist_index": 1,
                              "cites": [header]}]}]}
    assert leerie._verify_delivery_cite(ran, w.staging, record,
                                        {}) == "record_worker"
    screened = leerie._delivery_screen_sample(raw, w.staging, record, {},
                                              {0: entries})
    assert screened["verdicts"][0]["rejected"] == "part_uncited"
    got = leerie._mark_worker_only(screened, raw, w.staging, record, {},
                                   {0: entries})["verdicts"][0]
    assert got["rejected"] == "record_worker_only"
    assert got["commands"] == [cmd]


def test_a_quote_with_a_backslash_finds_the_line_it_matched(leerie):
    """`_quote_span` normalises each line as the quote is
    (`_delivery_cite_norm`, backslashes removed), so a quote whose text
    carries a backslash finds its own line, not the window's start."""
    lines = ["def test_a():", "    pass", "", "def test_b():",
             '    assert "a\\\\b".count("\\\\") == 1']
    q = leerie._delivery_cite_norm(lines[4].strip())
    assert leerie._quote_span(lines, q, 0, len(lines)) == (4, 5)
    decl = {0: ["passes"], 3: ["fails"]}
    assert leerie._case_base_status_at(
        decl, leerie._quote_span(lines, q, 0, len(lines))[0]) == "fails"


def test_a_test_file_changed_since_its_measurement_is_measured_again(
        leerie, tmp_path):
    """The status is of the blob measured: a later commit that makes the
    passing case fail on the base is measured afresh at the next judge."""
    w = World(leerie, tmp_path)
    w.the_run()
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    w.commit({"tests/test_run.py": RUN_TEST.replace(
        "assert add(0, 0) == 0", "assert add(0, 1) == 1 and add(0, 0) == 0")})
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    assert leerie._verify_delivery_cite(
        _cite(w, "tests/test_run.py", "def test_zero_is_zero"), w.staging,
        record, {}) == "ok"


# --- a file the base cannot load (amendment 1) --------------------------------

# A module the run added whose test fails on the head: its file cannot load
# on the base either, and that alone is no evidence.
NEWMOD_WRONG = "def double(x):\n    return 2 * x + 1\n"
# A run-written test of a dependency neither side has: it loads nowhere.
BROKEN_TEST = ("import leerie_absent_dependency\n\n"
               "def test_uses_the_dependency():\n"
               "    assert leerie_absent_dependency.answer() == 42\n")


def _spy_runs(leerie, monkeypatch) -> list[str]:
    labels: list[str] = []
    real = leerie._capture_failing_test_ids

    async def spy(tree, cmd, st, caps, **kw):
        labels.append(str(kw.get("label")))
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", spy)
    return labels


def test_a_case_whose_file_the_base_cannot_load_counts_when_the_head_passes_it(
        leerie, tmp_path, monkeypatch):
    """The base fails to load `test_newmod.py` (its module is new); in one
    more B* pass over its case alone, base and head reruns interleaved, the
    base fails to load it every time and the head passes it every time:
    evidence, while its base status stays `not_run`."""
    w = World(leerie, tmp_path)
    w.the_run()
    labels = _spy_runs(leerie, monkeypatch)
    rec = w.measure()
    assert rec["measured"] is True, rec
    new = rec["files"]["tests/test_newmod.py"]
    cid = "tests/test_newmod.py :: tests.test_newmod.test_doubles"
    assert new["cases"] == {cid: "not_run"}
    assert new["base_load_error"] is True
    assert new["head"] == {cid: "passes"}
    assert leerie._case_evidence_view(new) == {cid: "new_on_head"}
    # The other files loaded on the base: no head pass, nothing admitted.
    for rel in ("tests/test_run.py", "tests/test_old.py"):
        assert "base_load_error" not in rec["files"][rel]
        # Each case reads its base status but the one the run left as it
        # was (amendment 2): no case is admitted by the head.
        ent = rec["files"][rel]
        assert leerie._case_evidence_view(ent) == {
            **ent["cases"], **{c: "unchanged" for c in ent["unchanged"]}}
        # A case the run left as it was has no base status: never rerun.
        assert not set(ent["cases"]) & set(ent["unchanged"])
    assert rec["files"]["tests/test_run.py"]["unchanged"] == []
    assert rec["files"]["tests/test_old.py"]["unchanged"] == [
        "tests/test_old.py :: tests.test_old.test_identity"]
    k = w.caps["confirm_pairs"]
    pass2 = [x for x in labels if x.startswith("t-unloaded-")]
    # k pairs, the head really rerun and interleaved with the base.
    assert pass2 == [f"t-unloaded-{side}{i}" for i in range(1, 2 * k + 1)
                     for side in [("base", "final")[(i - 1) % 2]]]


def test_a_new_module_case_the_head_fails_is_no_evidence(leerie, tmp_path):
    """Its file cannot load on the base, but the head fails it: a load
    error on the base is never evidence by itself."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "newmod.py": NEWMOD_WRONG,
              "tests/test_newmod.py": NEWMOD_TEST})
    rec = w.measure()
    new = rec["files"]["tests/test_newmod.py"]
    cid = "tests/test_newmod.py :: tests.test_newmod.test_doubles"
    assert new["base_load_error"] is True
    assert new["head"] == {cid: "fails"}
    assert leerie._case_evidence_view(new) == {cid: "not_run"}
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    assert leerie._verify_delivery_cite(
        _cite(w, "tests/test_newmod.py", "def test_doubles"), w.staging,
        record, {}) == "test_not_run_on_base"


def test_a_file_that_loads_nowhere_is_evidence_of_nothing(leerie, tmp_path):
    """A run-written file importing a dependency neither side has fails to
    load on the base and on the head: none of its quotes verifies anything
    (before amendment 1 it carried no case at all, and a quote into it
    verified as `ok`)."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_broken.py": BROKEN_TEST})
    rec = w.measure()
    assert rec["files"]["tests/test_broken.py"]["head_load_error"] is True
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    for needle in ("def test_uses_the_dependency",
                   "assert leerie_absent_dependency.answer() == 42"):
        assert leerie._verify_delivery_cite(
            _cite(w, "tests/test_broken.py", needle), w.staging, record,
            {}) == "test_not_run_on_base"
    # Production code is checked as before.
    assert leerie._verify_delivery_cite(
        _cite(w, "calc.py", "return a + b"), w.staging, record, {}) == "ok"


def test_a_load_error_naming_no_file_admits_nothing(leerie):
    """A report's load error names its file or is tied to none: one that
    names no file of the run (a run-wide error) belongs to no file."""
    f = leerie._load_error_files
    assert f({"tests/a.py :: (file failed to load)": "load_error",
              "tests/b.py :: tests.b.test_x": "passed"},
             {"tests/a.py :: (file failed to load)": "tests/a.py",
              "tests/b.py :: tests.b.test_x": "tests/b.py"}) == {"tests/a.py"}
    assert f({"(rspec) :: (file failed to load)": "load_error"},
             {}) & {"spec/a_spec.rb"} == set()
    view = leerie._case_evidence_view
    # Admitted only when all three hold: the base never loaded the file,
    # the case was not run there, and the head passed it every time.
    entry = {"cases": {"c": "not_run"}, "base_load_error": True,
             "head": {"c": "passes"}}
    assert view(entry) == {"c": "new_on_head"}
    assert view({**entry, "base_load_error": False}) == {"c": "not_run"}
    assert view({**entry, "head": {"c": "flaky"}}) == {"c": "not_run"}
    assert view({**entry, "cases": {"c": "passes"}}) == {"c": "passes"}


# --- the coverage detector ----------------------------------------------------

# The coverage detector's stand-in vitest (`tests/test_coverage_redrive.py`),
# given cases: a test file's line `case <name> needs <token> covers
# <file>:<line>` is one case, passing when its tree's `src/a.ts` holds
# `<token>`; a passing case executes `<file>:<line>`. `-t` selects cases by
# full name, as vitest's does.
FAKE_VITEST = VITEST_CLI + r'''
import json, os, pathlib, re
hits = {}
for f in inc:
    p = pathlib.Path(f)
    if p.is_file():
        hits[f] = {i + 1: 0 for i, l in enumerate(p.read_text().splitlines())
                   if "STMT" in l}
prod = pathlib.Path("src/a.ts").read_text() if pathlib.Path(
    "src/a.ts").is_file() else ""
results, ok_all = [], True
for t in tests:
    p = pathlib.Path(t)
    text = p.read_text() if p.is_file() else ""
    # `loads with <file>`: the file imports <file>, and does not load
    # without it (a suite failed with no case run, as vitest reports one).
    if any(not pathlib.Path(m).is_file()
           for m in re.findall(r"loads with (\S+)", text)):
        ok_all = False
        results.append({"name": os.path.abspath(t), "status": "failed",
                        "message": "Failed to load", "assertionResults": []})
        continue
    rows, ok_file = [], True
    for name, need, f, ln in re.findall(
            r"case (\S+) needs (\S+) covers (\S+):(\d+)", text):
        if pat and not re.search(pat, name):
            continue
        ok = need in prod
        ok_file = ok_file and ok
        rows.append({"fullName": name, "title": name,
                     "status": "passed" if ok else "failed"})
        if ok and f in hits and int(ln) in hits[f]:
            hits[f][int(ln)] += 1
    ok_all = ok_all and ok_file
    results.append({"name": os.path.abspath(t),
                    "status": "passed" if ok_file else "failed",
                    "assertionResults": rows})
if out:
    pathlib.Path(out).write_text(json.dumps({"testResults": results}))
if covon and cov:
    os.makedirs(cov, exist_ok=True)
    final = {}
    for f, lh in hits.items():
        ids = sorted(lh)
        final[os.path.abspath(f)] = {
            "statementMap": {str(i): {"start": {"line": ln}}
                             for i, ln in enumerate(ids)},
            "s": {str(i): lh[ln] for i, ln in enumerate(ids)}}
    pathlib.Path(cov, "coverage-final.json").write_text(json.dumps(final))
sys.exit(0 if ok_all else 1)
'''

A_BASE = "export function f(x) { // function_f\n  return x; // STMT\n}\n"
A_NEW = ("export function f(x) { // function_f\n  return x; // STMT\n}\n"
         "export function g(x) { // function_g\n  if (x) { // STMT\n"
         "    return 1; // STMT\n"
         "  }\n  return 2; // STMT\n}\n")
# Changed executable lines of A_NEW: 5, 6, 8.


@pytest.fixture
def cov(leerie, tmp_path, monkeypatch):
    return _cov_world(leerie, tmp_path, monkeypatch, {})


def _cov_world(leerie, tmp_path: Path, monkeypatch,
               base_files: dict[str, str]) -> dict:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "src").mkdir()
    (repo / "src" / "a.ts").write_text(A_BASE)
    for rel, text in base_files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    (repo / ".gitignore").write_text(".leerie/\nnode_modules/\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test = "node_modules/.bin/vitest run"\n'
        'test_scoped = "node_modules/.bin/vitest run {test_files}"\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    run_id = "cov-001-abcdef"
    leerie_root = tmp_path / "state"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    st = leerie.State(leerie_root, run_id, repo_root=repo)
    st.data = per_repo(working_branch="main")
    run_repo = leerie._ensure_run_repo(st)
    _git(run_repo, "branch", f"leerie/runs/{run_id}", "main")
    made = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "new-worktree.sh"), "feat-001",
         run_id], cwd=run_repo, capture_output=True, text=True, check=True,
        env={**os.environ, "LEERIE_STATE_DIR": str(leerie_root),
             "LEERIE_GIT_DIR": str(run_repo)})
    tree = Path(made.stdout.strip().splitlines()[-1])
    fake = tmp_path / "fake-vitest"
    fake.write_text(FAKE_VITEST)
    install = [sys.executable, "-c",
               "import os, shutil, sys; "
               "os.makedirs('node_modules/.bin', exist_ok=True); "
               "shutil.copy(sys.argv[1], 'node_modules/.bin/vitest'); "
               "os.chmod('node_modules/.bin/vitest', 0o755); "
               "os.makedirs('node_modules/@vitest/coverage-v8', "
               "exist_ok=True)", str(fake)]
    st.data = {"task": "x", "run_repo": "repo",
               "subtask_status": {"feat-001": "complete"},
               "provision": {"recipe": [{"kind": "install",
                                         "command": install,
                                         "working_dir": "."}]}}
    st.save()
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(worker_timeout_sec=60, confirm_pairs=2,
                confirm_intermittent_repeats=0)
    monkeypatch.setattr(leerie, "_cgroup_create", lambda *a, **k: None)
    return {"tree": tree, "st": st, "caps": caps,
            "base": f"leerie/runs/{run_id}"}


def _cov_commit(tree: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "work")
    worker_exit(tree)


def _cov_measure(leerie, cov) -> dict:
    return asyncio.run(leerie._measure_subtask_coverage(
        "feat-001", cov["tree"], cov["base"], cov["st"], cov["caps"]))


def test_only_base_failing_cases_cover_the_change(leerie, cov):
    """`new_g` needs `g`, which the base lacks: it fails there and its line
    counts. `keeps_f` passes on the base too: the line only it executes
    stays uncovered, though the case still passes."""
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ("// case new_g needs function_g covers "
                          "src/a.ts:5\n"
                          "// case keeps_f needs function_f covers "
                          "src/a.ts:6\n")})
    rec = _cov_measure(leerie, cov)
    statuses = rec["base_status"]["files"]["src/a.test.ts"]["cases"]
    assert statuses == {"src/a.test.ts :: new_g": "fails",
                        "src/a.test.ts :: keeps_f": "passes"}
    assert rec["uncovered"] == {"src/a.ts": [6, 8]}
    assert rec["own_uncounted"] == {}


def test_a_file_with_no_base_failing_case_counts_for_nothing(leerie, cov):
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ("// case keeps_f needs function_f covers "
                          "src/a.ts:5\n")})
    rec = _cov_measure(leerie, cov)
    assert rec["base_status"]["files"]["src/a.test.ts"]["cases"] == {
        "src/a.test.ts :: keeps_f": "passes"}
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["own_uncounted"] == {"src/a.test.ts": ["passes"]}
    # Nothing is gated or deleted: the file stays, and the note says why it
    # does not count.
    assert (cov["tree"] / "src" / "a.test.ts").is_file()
    note = leerie._coverage_note(rec, 1, 2, None)
    assert "src/a.test.ts (passes)" in note
    assert "fails without your change" in note


B_NEW = "export function h(x) { // function_h\n  return 2 * x; // STMT\n}\n"


def test_a_new_modules_own_test_covers_it(leerie, cov):
    """A module the subtask added, with its own test: the test cannot load
    on the base (no module there) and passes on the head in the same
    measurement, so it covers the module (amendment 1, bar 5: no
    uncovered share, nothing for a re-drive)."""
    _cov_commit(cov["tree"], {
        "src/b.ts": B_NEW,
        "src/b.test.ts": ("// loads with src/b.ts\n"
                          "// case doubles needs function_f covers "
                          "src/b.ts:2\n")})
    rec = _cov_measure(leerie, cov)
    ent = rec["base_status"]["files"]["src/b.test.ts"]
    assert ent["cases"] == {"src/b.test.ts :: doubles": "not_run"}
    assert ent["base_load_error"] is True
    assert ent["head"] == {"src/b.test.ts :: doubles": "passes"}
    assert rec["exec_changed"] == {"src/b.ts": 1}
    assert rec["uncovered"] == {}
    assert rec["share"] == 0.0
    assert rec["own_uncounted"] == {}


def test_an_own_test_that_loads_nowhere_covers_nothing(leerie, cov):
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/c.test.ts": ("// loads with src/not-there.ts\n"
                          "// case new_g needs function_g covers "
                          "src/a.ts:5\n")})
    rec = _cov_measure(leerie, cov)
    assert rec["base_status"]["files"]["src/c.test.ts"][
        "head_load_error"] is True
    assert rec["own_uncounted"] == {"src/c.test.ts": ["not_run"]}
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}


# --- a typed test gap settles only on evidence (#1396) -------------------------
#
# DESIGN §8 *A run-written case counts as evidence only if it fails on the
# base*, §9 `test_missing` / `test_weak`: a coverage re-drive added three cases
# that all passed on the base, and its `test_weak` gap settled on them.

def _typed_gap(gap: str) -> dict:
    return {"kind": "untested_change", "detail": f"{gap} on a", "gap": gap,
            "source": "implementer", "where_paths": ["src/a.ts"],
            "settle_by": "test", "addressed": False}


def _settle(leerie, cov, *gaps: str) -> list[dict]:
    """The evaluation's own order: the line count, then the settle, sharing
    one record of what was measured."""
    cov["st"].data["risk_register"] = {"feat-001": [_typed_gap(g)
                                                    for g in gaps]}
    measured: dict = {}
    asyncio.run(leerie._measure_subtask_coverage(
        "feat-001", cov["tree"], cov["base"], cov["st"], cov["caps"],
        measured=measured))
    return asyncio.run(leerie._settle_typed_gaps(
        "feat-001", cov["tree"], cov["st"], cov["caps"], base_ref=cov["base"],
        redrive_changed={"src/a.test.ts"}, measured=measured))


def test_a_gap_stays_open_on_a_test_that_passes_on_the_base(leerie, cov):
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ('import { g } from "./a";\n'
                          "// case keeps_f needs function_f covers "
                          "src/a.ts:5\n")})
    weak, missing = _settle(leerie, cov, "test_weak", "test_missing")
    for row in (weak, missing):
        assert (row["settled"], row["how"]) == (False, "")
        assert row["uncounted"] == {"src/a.test.ts": ["passes"]}
    note = leerie._coverage_note({"gaps": [weak]}, 2, 2, None)
    assert ("src/a.test.ts does not count: no case you wrote in it fails "
            "on the code before your change (passes)") in note


def test_a_base_failing_case_settles_the_gap(leerie, cov):
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ('import { g } from "./a";\n'
                          "// case new_g needs function_g covers "
                          "src/a.ts:5\n"
                          "// case keeps_f needs function_f covers "
                          "src/a.ts:6\n")})
    weak, missing = _settle(leerie, cov, "test_weak", "test_missing")
    for row in (weak, missing):
        assert (row["settled"], row["how"], row["uncounted"]) == (
            True, "src/a.test.ts imports it and passes", {})


def test_a_weak_gap_is_not_settled_by_the_cases_left_as_they_were(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: an existing test file, cases the run left as they
    were, and new cases that pass on the base. The kept cases count as an
    existing test does — enough for `test_missing` — but `test_weak` says
    that existing test does not assert the change."""
    old = ('import { f } from "./a";\n'
           "// case old_f needs function_f covers src/a.ts:1\n")
    cov = _cov_world(leerie, tmp_path, monkeypatch, {"src/a.test.ts": old})
    _cov_commit(cov["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": old + ("// case keeps_f needs function_f covers "
                                "src/a.ts:5\n")})
    weak, missing = _settle(leerie, cov, "test_weak", "test_missing")
    assert (weak["settled"], weak["uncounted"]) == (
        False, {"src/a.test.ts": ["passes", "unchanged"]})
    assert (missing["settled"], missing["uncounted"]) == (True, {})


# --- which case a cited line is in --------------------------------------------

VITEST_FILE = '''import { describe, it, expect } from "vitest";
describe("guard — around dispatch", () => {
  it("runs once", () => {
    expect(run()).toBe(1);
  });
  it("runs once more", () => {
    expect(run()).toBe(2);
  });
});
'''


def test_a_cited_line_is_in_the_nearest_case_declared_above_it(leerie):
    """A runner's full name joins its describe titles (`guard — around
    dispatch runs once`); the line declaring the case holds its trailing
    part, and a longer part found on a line wins it (`runs once more`)."""
    cases = {"src/g.test.ts :: guard — around dispatch runs once": "passes",
             "src/g.test.ts :: guard — around dispatch runs once more":
                 "fails"}
    lines = VITEST_FILE.split("\n")
    decl = leerie._case_declarations(cases, lines)
    assert decl == {2: ["passes"], 5: ["fails"]}
    at = leerie._case_base_status_at
    assert at(decl, 3) == "passes"          # the body of `runs once`
    assert at(decl, 5) == "fails"
    assert at(decl, 6) == "fails"           # the body of `runs once more`
    assert at(decl, 0) is None              # the import: in no case


def test_case_names_of_other_runners_find_their_declarations(leerie):
    py = ("import pytest\n\n"
          "class TestAdd:\n"
          "    def test_add(self):\n        assert True\n\n"
          "    @pytest.mark.parametrize('x', [1, 2])\n"
          "    def test_add_many(self, x):\n        assert x\n").split("\n")
    decl = leerie._case_declarations(
        {"tests/test_a.py :: tests.test_a.TestAdd.test_add": "fails",
         "tests/test_a.py :: tests.test_a.TestAdd.test_add_many[1]":
             "passes"}, py)
    # `test_add` is not found inside `test_add_many` (identifier bounds), and
    # a parameter group is not part of the declared name.
    assert decl == {3: ["fails"], 7: ["passes"]}
    rb = ('describe "a cart" do\n  it "adds an item" do\n'
          '    expect(1).to eq 1\n  end\nend\n').split("\n")
    assert leerie._case_declarations(
        {"spec/cart_spec.rb :: a cart adds an item": "fails"}, rb) == {
            1: ["fails"]}


# --- a case the run left as it was (amendment 2) -----------------------------

# `f`'s one statement re-indented, its behaviour kept: a change only a case
# that passes on the base can execute.
A_REINDENTED = A_BASE.replace("  return x; // STMT", "    return x; // STMT")
OLD_A_TEST = "// case keeps_f needs function_f covers src/a.ts:2\n"


def test_a_reindent_executed_by_the_files_own_cases_spends_no_round(
        leerie, tmp_path, monkeypatch):
    """Bar 8: a subtask that only re-indents a line its test file's
    pre-existing, base-passing case executes, and adds a case to that file,
    is covered — no coverage re-drive round, no untested line. Before
    amendment 2 every case of the touched file had to fail on the base, so
    the line was uncoverable and both rounds were spent."""
    cov = _cov_world(leerie, tmp_path, monkeypatch,
                     {"src/a.test.ts": OLD_A_TEST})
    # Measured against the run branch the subtask was cut from, which has
    # the base's test file.
    _cov_commit(cov["tree"], {
        "src/a.ts": A_REINDENTED,
        "src/a.test.ts": (OLD_A_TEST + "// case also_f needs function_f "
                          "covers src/a.ts:2\n")})
    settled: list[str] = []

    async def settle(sid, note):
        settled.append(note)
        return {"subtask_id": sid, "status": "complete", "summary": "x"}

    results = {"feat-001": {"subtask_id": "feat-001", "status": "complete",
                            "summary": "done"}}
    asyncio.run(leerie._redrive_uncovered_subtasks(
        results, settle, cov["st"], cov["caps"], cov["st"].run_dir))
    rec = cov["st"].data["coverage_redrive"]["feat-001"]
    assert settled == []
    assert rec["rounds"] == []
    assert rec["final"] == "covered"
    assert rec["uncovered"] == {}
    assert (cov["st"].data.get("redrive_rounds") or {}).get("feat-001",
                                                            0) == 0
    last = rec["last"]
    assert last["exec_changed"] == {"src/a.ts": 1}
    assert last["share"] == 0.0
    assert last["own_uncounted"] == {}
    ent = last["base_status"]["files"]["src/a.test.ts"]
    # The case the run added passes on the base and is no evidence; the
    # one it left as it was counts, and is never rerun there (#610).
    assert ent["cases"] == {"src/a.test.ts :: also_f": "passes"}
    assert ent["unchanged"] == ["src/a.test.ts :: keeps_f"]
    assert leerie._case_evidence_view(ent) == {
        "src/a.test.ts :: keeps_f": "unchanged",
        "src/a.test.ts :: also_f": "passes"}


def test_a_case_the_run_edited_is_still_judged_on_the_base(
        leerie, tmp_path, monkeypatch):
    """The same re-indent, but the run rewrote the pre-existing case: it is
    one the run changed, passes on the base, and counts for nothing."""
    cov = _cov_world(leerie, tmp_path, monkeypatch,
                     {"src/a.test.ts": OLD_A_TEST})
    _cov_commit(cov["tree"], {
        "src/a.ts": A_REINDENTED,
        "src/a.test.ts": OLD_A_TEST.replace("needs function_f",
                                         "needs function")})
    rec = _cov_measure(leerie, cov)
    ent = rec["base_status"]["files"]["src/a.test.ts"]
    assert ent["cases"] == {"src/a.test.ts :: keeps_f": "passes"}
    assert ent["unchanged"] == []
    assert rec["uncovered"] == {"src/a.ts": [2]}
    assert rec["own_uncounted"] == {"src/a.test.ts": ["passes"]}


def test_the_measurement_lists_the_cases_the_run_left_as_they_were(
        leerie, tmp_path):
    w = World(leerie, tmp_path)
    w.the_run()
    rec = w.measure()
    old = rec["files"]["tests/test_old.py"]
    identity = "tests/test_old.py :: tests.test_old.test_identity"
    assert old["unchanged"] == [identity]
    # Only the case the run added is measured on the base (#610).
    assert old["cases"] == {
        "tests/test_old.py :: tests.test_old.test_adds_negative": "fails"}
    # A file the run added has no case it left as it was.
    assert rec["files"]["tests/test_run.py"]["unchanged"] == []
    assert rec["files"]["tests/test_newmod.py"]["unchanged"] == []


def test_a_cite_of_an_edited_pre_existing_case_verifies_nothing(leerie,
                                                                tmp_path):
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_old.py": OLD_TEST.replace(
        "    assert add(0, 0) == 0\n",
        "    assert add(0, 0) == 0\n    assert add(1, 0) == 1\n")})
    asyncio.run(leerie._refresh_delivery_case_status(w.leerie_dir, w.st,
                                                     w.caps))
    record = leerie._delivery_record(w.leerie_dir, w.st, None)
    assert record.base_status["tests/test_old.py"]["unchanged"] == []
    assert leerie._verify_delivery_cite(
        _cite(w, "tests/test_old.py", "def test_identity"), w.staging,
        record, {}) == "test_passes_on_base"


def _unchanged(leerie, ids, base, head) -> set[str]:
    return leerie._unchanged_case_ids(
        ids, None if base is None else base.split("\n"), head.split("\n"))


JS_BASE = (
    'describe("store", () => {\n'
    '  it("gets and deletes", () => {\n'
    '    expect(get()).toBe(1);\n'
    '  });\n'
    '  it("expires", () => {\n'
    '    expect(expired()).toBe(true);\n'
    '  });\n'
    '});\n')
GETS = "f.test.ts :: store gets and deletes"
EXPIRES = "f.test.ts :: store expires"


def test_an_unchanged_case_reads_the_same_in_both_versions(leerie):
    assert _unchanged(leerie, [GETS, EXPIRES], JS_BASE, JS_BASE) == {
        GETS, EXPIRES}
    # The file absent at the base: nothing in it pre-exists.
    assert _unchanged(leerie, [GETS], None, JS_BASE) == set()


def test_an_edited_body_is_a_changed_case(leerie):
    head = JS_BASE.replace("toBe(true)", "toBe(false)")
    assert _unchanged(leerie, [GETS, EXPIRES], JS_BASE, head) == {GETS}


def test_a_case_appended_after_the_last_one_leaves_it_unchanged(leerie):
    """Not "up to the next declaration": a describe appended after the last
    case would otherwise read that case as changed."""
    new = "f.test.ts :: refusal remaps errors"
    head = JS_BASE + ('\ndescribe("refusal", () => {\n'
                      '  it("remaps errors", () => {\n'
                      '    expect(remap()).toBe(2);\n'
                      '  });\n'
                      '});\n')
    assert _unchanged(leerie, [GETS, EXPIRES, new], JS_BASE, head) == {
        GETS, EXPIRES}


def test_a_new_cases_short_name_inside_an_old_body_moves_nothing(leerie):
    """A new case found, on the base, by a short trailing word that an old
    case's body holds does not cut that old case's block."""
    new = "f.test.ts :: store toBe"
    head = JS_BASE.replace('  it("expires"', '  it("toBe", () => {\n'
                           '    expect(1).toBe(1);\n'
                           '  });\n'
                           '  it("expires"')
    assert _unchanged(leerie, [GETS, EXPIRES, new], JS_BASE, head) == {
        GETS, EXPIRES}
    # A one-line case put directly above an old one is in its unbroken
    # lines above: the old case reads changed — the side uncertainty takes.
    oneline = JS_BASE.replace('  it("expires"', '  it("toBe", () => {});\n'
                              '  it("expires"')
    assert _unchanged(leerie, [GETS, EXPIRES, new], JS_BASE, oneline) == {
        GETS}


def test_a_name_found_twice_is_a_changed_case(leerie):
    head = JS_BASE.replace('  it("expires"',
                           '  // gets and deletes, again\n  it("expires"')
    assert GETS not in _unchanged(leerie, [GETS], JS_BASE, head)


def test_an_indented_language_with_no_closer(leerie):
    base = ("def test_one():\n    assert one() == 1\n\n"
            "def test_two():\n    assert two() == 2\n")
    head = base.replace("two() == 2", "two() == 3") + (
        "\ndef test_three():\n    assert three() == 3\n")
    ids = ["t.py :: test_one", "t.py :: test_two", "t.py :: test_three"]
    assert _unchanged(leerie, ids, base, head) == {"t.py :: test_one"}


# A title on its own line, its parameter table and its body at the title's
# indentation: the declaration continues a statement begun above it.
EACH_BASE = (
    'describe("shrink", () => {\n'
    '  it.each([-900, -1654])(\n'
    '    "labels a %iB shrink as removal",\n'
    '    (delta) => {\n'
    '      expect(label(delta)).toBe("removal");\n'
    '    }\n'
    '  );\n'
    '});\n')
EACH = ["s.test.ts :: shrink labels a -900B shrink as removal",
        "s.test.ts :: shrink labels a -1654B shrink as removal"]


def test_a_continued_declaration_is_judged_by_its_whole_statement(leerie):
    assert _unchanged(leerie, EACH, EACH_BASE, EACH_BASE) == set(EACH)
    body = EACH_BASE.replace('toBe("removal")', 'toBe("gone")')
    assert _unchanged(leerie, EACH, EACH_BASE, body) == set()
    # A value added to the table: the new case shares the old ones' title.
    table = EACH_BASE.replace("[-900, -1654]", "[-900, -1654, -3200]")
    ids = EACH + ["s.test.ts :: shrink labels a -3200B shrink as removal"]
    assert _unchanged(leerie, ids, EACH_BASE, table) == set()


def test_the_lines_just_above_a_declaration_belong_to_it(leerie):
    base = ("@parametrize('n', [1, 2])\n"
            "def test_square(n):\n    assert square(n) == n * n\n")
    ids = ["t.py :: test_square[1]", "t.py :: test_square[2]"]
    assert _unchanged(leerie, ids, base, base) == set(ids)
    head = base.replace("[1, 2]", "[1, 2, 3]")
    assert _unchanged(leerie, ids + ["t.py :: test_square[3]"], base,
                      head) == set()


# --- a real vitest, where one is installed (`LEERIE_TEST_VITEST_DIR`) ---------

VITEST_DIR = os.environ.get("LEERIE_TEST_VITEST_DIR", "")
HAS_VITEST = bool(VITEST_DIR) and os.access(
    os.path.join(VITEST_DIR, "node_modules", ".bin", "vitest"), os.X_OK)

PARSE_BUGGY = ("export const parse = (s: string): string[] =>\n"
               "  s.split(',');\n"
               "export const reparse = (s: string): string[] =>\n"
               "  s === '' ? [] : s.split(',');\n")
PARSE_FIXED = ("export const parse = (s: string): string[] =>\n"
               "  s === '' ? [] : s.split(',');\n"
               "export const reparse = (s: string): string[] =>\n"
               "  s === '' ? [] : s.split(',');\n")
# Two case names, one ending the other: `-t` is a search, so a pattern for
# `parse handles empty input` that is not anchored at its start also selects
# `reparse handles empty input` — which passes on the base.
# At top level, so each full name is the case's own (a `describe` title
# would begin both, and `text parse …` does not occur in `text reparse …`).
PARSE_TEST = ("import { expect, test } from 'vitest';\n"
              "import { parse, reparse } from './parse';\n\n"
              "test('parse handles empty input', () => {\n"
              "  expect(parse('')).toEqual([]);\n});\n"
              "test('reparse handles empty input', () => {\n"
              "  expect(reparse('')).toEqual([]);\n});\n")


def _vitest_report(leerie, tree: Path, files: list[str],
                   pattern: str | None = None) -> dict[str, str]:
    """A real vitest's JSON report over `files`, asked for as leerie's
    coverage runs ask and read by leerie's own report reader: `{case id:
    status}`."""
    out = tree / ".leerie-report.json"
    argv = leerie._vitest_argv(
        tree / "node_modules" / ".bin" / "vitest", files, [], report=out,
        covdir="", coverage=False, name_pattern=pattern)
    subprocess.run(argv, cwd=tree, capture_output=True, text=True,
                   env={**os.environ, "CI": "1"}, timeout=120)
    cases = leerie._runner_report_cases("jest-json", out.read_bytes(), str(tree))
    out.unlink()
    return {c["id"]: c["status"] for c in cases}


@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
def test_a_real_vitest_runs_exactly_the_base_failing_case_by_name(
        leerie, tmp_path):
    """On a real vitest: the run's file holds a case that fails on the base
    and one that passes there, whose name ends the first's. The base status
    tells them apart, and the coverage step's name pattern built from the
    failing one selects that case alone — not its prefix-colliding
    neighbour, which an unanchored pattern also runs."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    mods = Path(VITEST_DIR) / "node_modules"
    (repo / "node_modules" / ".bin").mkdir(parents=True)
    (repo / "node_modules" / "vitest").symlink_to(mods / "vitest")
    (repo / "node_modules" / ".bin" / "vitest").symlink_to(
        os.path.realpath(mods / ".bin" / "vitest"))
    (repo / "package.json").write_text('{"type": "module"}\n')
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test = "npx vitest run"\n'
        'test_scoped = "npx vitest run {test_files}"\n')
    (repo / ".gitignore").write_text(
        ".leerie/\nnode_modules/.vite/\nnode_modules/.vitest/\n"
        ".leerie-report.json\n")
    (repo / "src" / "parse.ts").write_text(PARSE_BUGGY)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, base, working_branch="main",
             base_sha=base)
    staging = _staging(st, repo)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update(worker_timeout_sec=120, confirm_pairs=2,
                confirm_intermittent_repeats=0)
    (staging / "src" / "parse.ts").write_text(PARSE_FIXED)
    (staging / "src" / "parse.test.ts").write_text(PARSE_TEST)
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "run")

    rec = asyncio.run(leerie._run_written_case_base_status(
        st, caps, str(staging), base, label="t",
        log_path=st.run_dir / "logs" / "t.log"))
    assert rec["measured"] is True, rec
    cases = rec["files"]["src/parse.test.ts"]["cases"]
    by_tail = {cid.partition(" :: ")[2]: v for cid, v in cases.items()}
    assert by_tail == {"parse handles empty input": "fails",
                       "reparse handles empty input": "passes"}

    fails = [c for c, v in cases.items() if v == "fails"]
    pattern = leerie._vitest_case_pattern(fails)
    ran = _vitest_report(leerie, staging, ["src/parse.test.ts"], pattern)
    ran = {cid.partition(" :: ")[2]: v for cid, v in ran.items()}
    assert ran == {"parse handles empty input": "passed",
                   "reparse handles empty input": "skipped"}
    # The collision is real here: the same name unanchored runs both.
    loose = _vitest_report(leerie, staging, ["src/parse.test.ts"],
                           pattern.replace("^", "", 1))
    loose = {cid.partition(" :: ")[2]: v for cid, v in loose.items()}
    assert loose == {"parse handles empty input": "passed",
                     "reparse handles empty input": "passed"}


# --- only what can change a verdict, and every rerun that finished (#610) ----

def _commands(leerie, monkeypatch) -> list[str]:
    """The labels of the commands that really ran (`<label>: <command>`),
    as the #589 test reads them."""
    ran: list[str] = []
    real = leerie._run_streaming

    async def spy(argv, *a, **kw):
        ran.append(str(kw.get("label")))
        return await real(argv, *a, **kw)
    monkeypatch.setattr(leerie, "_run_streaming", spy)
    return ran


def _withhold(leerie, monkeypatch,
              suffix: str | tuple[str, ...]) -> list[str]:
    """Every run whose label ends with `suffix` gives no report, as a rerun
    the budget cut does; the rest run for real. Returns the labels run."""
    labels: list[str] = []
    real = leerie._capture_failing_test_ids

    async def cut(tree, cmd, st, caps, **kw):
        labels.append(str(kw.get("label")))
        if str(kw.get("label")).endswith(suffix):
            return None
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", cut)
    return labels


def test_a_case_the_run_left_as_it_was_is_never_rerun_on_the_base(
        leerie, tmp_path, monkeypatch):
    """#610: a test file whose only change is a comment outside every case
    has no case the run wrote; nothing the base does changes how its cases
    count, so its file is never rerun there — only the file with cases the
    run wrote is. Read from the commands that really ran."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST,
              "tests/test_old.py": OLD_TEST + "\n# a note on the cases\n"})
    ran = _commands(leerie, monkeypatch)
    rec = w.measure()
    assert rec["measured"] is True, rec
    base = [r.split(": ", 1)[1] for r in ran if r.startswith("t-cases-base")]
    assert base == ["python3 -m pytest -q -p no:cacheprovider "
                    "tests/test_run.py -p no:xdist"] * w.caps["confirm_pairs"]
    identity = "tests/test_old.py :: tests.test_old.test_identity"
    old = rec["files"]["tests/test_old.py"]
    assert old["cases"] == {}
    assert old["unchanged"] == [identity]
    assert leerie._case_evidence_view(old) == {identity: "unchanged"}
    assert _by_name(rec) == {
        "tests/test_run.py::test_adds_two_numbers": "fails",
        "tests/test_run.py::test_zero_is_zero": "passes"}


def test_a_run_that_changed_no_case_reruns_nothing_on_the_base(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED,
              "tests/test_old.py": OLD_TEST + "\n# a note on the cases\n"})
    ran = _commands(leerie, monkeypatch)
    rec = w.measure()
    assert rec["measured"] is True, rec
    # The tree's own run names the cases; the base runs nothing.
    assert [r.split(": ", 1)[0] for r in ran] == ["t-cases-ids"]
    assert rec["files"]["tests/test_old.py"]["cases"] == {}
    assert rec["files"]["tests/test_old.py"]["unchanged"] == [
        "tests/test_old.py :: tests.test_old.test_identity"]


def test_a_base_rerun_with_no_report_takes_nothing_from_the_ones_that_finished(
        leerie, tmp_path, monkeypatch):
    """#610: one base rerun ended with no report (the budget cut it); the
    rerun that finished still reads every case. Requiring the full pair
    count voided every status: 32 minutes for no verdict."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    labels = _withhold(leerie, monkeypatch, "-cases-base2")
    rec = w.measure()
    assert rec["measured"] is True, rec
    assert [x for x in labels if "-cases-base" in x] == [
        "t-cases-base1", "t-cases-base2"]
    assert _by_name(rec) == {
        "tests/test_run.py::test_adds_two_numbers": "fails",
        "tests/test_run.py::test_zero_is_zero": "passes",
        "tests/test_old.py::test_adds_negative": "fails"}


def _memo_files(w: World) -> dict[str, dict]:
    """The memoised entries by the file they are of, read off the blob."""
    tree = {ln.split()[2]: ln.split("\t")[1] for ln in
            _git(w.staging, "ls-tree", "-r", "HEAD").splitlines()}
    return {tree[r["blob"]]: r for r in
            w.st.data["run_written_base_status"]["memo"].values()}


def test_a_file_no_base_run_measured_has_no_entry_and_is_asked_again(
        leerie, tmp_path, monkeypatch):
    """#1313: a file no run on the base reached was memoised as measured,
    its cases read nothing for the rest of the run ("reused for 750 of
    750"), and a case of it that does fail there could never be shown to.
    It has no entry, its reason is said, and a resume measures it."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    both = ["tests/test_old.py", "tests/test_run.py"]
    with monkeypatch.context() as m:
        labels = _withhold(leerie, m, "-cases-base1")
        rec = w.measure()
        assert rec["measured"] is True and rec["files"] == {}, rec
        assert rec["unmeasured"] == {f: "no report" for f in both}
        assert w.st.data["run_written_base_status"]["memo"] == {}
        # With no measurement there is nothing for B* to confirm.
        assert labels == ["t-cases", "t-cases-base1"]
        # The same process does not repeat the run on the same commit.
        assert w.measure()["unmeasured"] == rec["unmeasured"]
        assert labels == ["t-cases", "t-cases-base1"]
    leerie._BASE_FILE_MISSES.clear()    # a resume
    rec = w.measure()
    assert "unmeasured" not in rec
    assert _by_name(rec) == {
        "tests/test_run.py::test_adds_two_numbers": "fails",
        "tests/test_run.py::test_zero_is_zero": "passes",
        "tests/test_old.py::test_adds_negative": "fails"}
    assert sorted(_memo_files(w)) == both


def test_an_unmeasured_file_excludes_nothing(leerie, tmp_path, monkeypatch):
    """No verdict on the base says nothing about a citation into the file,
    a file it changed some cases of included: it reads as before the rule."""
    w = World(leerie, tmp_path)
    # The added case stands above the one the run left as it was.
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST,
              "tests/test_old.py": OLD_TEST.replace(
                  "def test_identity", "def test_one():\n"
                  "    assert add(1, 0) == 1\n\ndef test_identity")})

    def cite(needle: str, rel: str) -> str:
        rec = w.measure()
        w.st.data["run_written_base_status"]["delivery"] = rec
        return leerie._verify_delivery_cite(
            _cite(w, rel, needle), w.staging,
            leerie._delivery_record(w.leerie_dir, w.st, None), {})
    with monkeypatch.context() as m:
        _withhold(leerie, m, "-cases-base1")
        assert cite("add(0, 0) == 0", "tests/test_run.py") == "ok"
        assert cite("add(1, 0) == 1", "tests/test_old.py") == "ok"
    leerie._BASE_FILE_MISSES.clear()
    # Measured, the same two citations are of cases that pass on the base.
    assert cite("add(0, 0) == 0", "tests/test_run.py") \
        == "test_passes_on_base"
    assert cite("add(1, 0) == 1", "tests/test_old.py") \
        == "test_passes_on_base"


def test_the_first_base_run_is_a_measurement_outside_the_confirm_budget(
        leerie, tmp_path, monkeypatch):
    """#1313: the base's first run of the run's test files gets a
    measurement's budget. With no confirm budget at all every case still has
    its status, read from that one run; on main none had."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    w.caps["confirm_budget_sec"] = 0
    given: list[tuple[str, float]] = []
    real = leerie._capture_failing_test_ids

    async def spy(tree, cmd, st, caps, **kw):
        given.append((kw["label"], kw["timeout"]))
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", spy)
    rec = w.measure()
    assert _by_name(rec) == {
        "tests/test_run.py::test_adds_two_numbers": "fails",
        "tests/test_run.py::test_zero_is_zero": "passes",
        "tests/test_old.py::test_adds_negative": "fails"}
    assert given[1:] == [("t-cases-base1", float(
        leerie.DEFAULT_CAPS["measurement_budget_floor_sec"]))]
    assert rec["files"]["tests/test_run.py"]["runs"] == {
        "tests/test_run.py :: tests.test_run.test_adds_two_numbers": "f"}


def test_only_a_file_failing_on_its_first_base_run_is_rerun(
        leerie, tmp_path, monkeypatch):
    """A pass on the base can never be evidence, so it is settled by the run
    that shows it; the confirm reruns only the files with a failing case."""
    w = World(leerie, tmp_path)
    w.caps["confirm_pairs"] = 3
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST,
              "tests/test_same.py": "from calc import add\n\n"
              "def test_same():\n    assert add(1, 0) == 1\n"})
    calls = _spy_files(leerie, monkeypatch)
    rec = w.measure()
    both = ["tests/test_run.py", "tests/test_same.py"]
    assert calls == [both, both, ["tests/test_run.py"],
                     ["tests/test_run.py"]]
    assert _by_name(rec)["tests/test_same.py::test_same"] == "passes"
    assert "runs" not in rec["files"]["tests/test_same.py"]
    assert rec["files"]["tests/test_run.py"]["runs"] == {
        "tests/test_run.py :: tests.test_run.test_adds_two_numbers": "fff"}


def test_a_rerun_confirms_only_the_cases_the_measurement_shows_failing(
        leerie, tmp_path, monkeypatch):
    """The rerun disagrees on both cases of one file: the one that failed
    first is `flaky`, no evidence, its two outcomes kept in order; the one
    that passed first was settled then."""
    w = World(leerie, tmp_path)
    w.commit({"calc.py": FIXED, "tests/test_run.py": RUN_TEST})
    adds, zero = ("tests/test_run.py :: tests.test_run." + n
                  for n in ("test_adds_two_numbers", "test_zero_is_zero"))
    real = leerie._capture_failing_test_ids

    async def swapped(tree, cmd, st, caps, **kw):
        got = await real(tree, cmd, st, caps, **kw)
        if kw["label"] == "t-cases-base2":
            assert got["cases"] == {adds: "failed", zero: "passed"}
            got.update(cases={adds: "passed", zero: "failed"}, ids=[zero],
                       passed=[adds])
        return got
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", swapped)
    ent = w.measure()["files"]["tests/test_run.py"]
    assert ent["cases"] == {adds: "flaky", zero: "passes"}
    assert ent["runs"] == {adds: "fp"}


def test_a_base_measurement_that_timed_out_is_not_repeated_under_its_budget(
        leerie, tmp_path, monkeypatch):
    """DESIGN §9 *A timeout is no verdict*: a later process runs it again
    only under a larger budget, and one that timed out at the ceiling is
    answered from its record."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    floor, ceiling = (leerie.DEFAULT_CAPS[k] for k in (
        "measurement_budget_floor_sec", "measurement_budget_max_sec"))
    given: list[float] = []
    real = leerie._capture_failing_test_ids

    async def slow(tree, cmd, st, caps, **kw):
        if not kw["label"].endswith("-cases-base1"):
            return await real(tree, cmd, st, caps, **kw)
        given.append(kw["timeout"])
        kw["why"].update(reason="timed_out", budget_sec=int(kw["timeout"]))
        return None
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", slow)
    for budgets in ([floor], [floor, ceiling], [floor, ceiling]):
        leerie._BASE_FILE_MISSES.clear()    # a resume
        rec = w.measure()
        assert given == budgets
        assert set(rec["unmeasured"].values()) == {
            f"timed out within the {budgets[-1]}s budget"}
        assert rec["files"] == {}


def test_one_files_measurement_stands_when_the_rest_have_none(
        leerie, tmp_path, monkeypatch):
    """A file the base cannot load ends pytest's whole run there, so the
    others are run again without it. That run gives no report: they are
    unmeasured — the first run never reached them, so its `not_run` is no
    reading of theirs — and the file that failed to load keeps its own."""
    w = World(leerie, tmp_path)
    w.the_run()
    n = {"base1": 0}
    real = leerie._capture_failing_test_ids

    async def second_lost(tree, cmd, st, caps, **kw):
        if kw["label"] == "t-cases-base1":
            n["base1"] += 1
            if n["base1"] == 2:
                assert kw["files"] == ["tests/test_old.py",
                                       "tests/test_run.py"]
                return None
        return await real(tree, cmd, st, caps, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", second_lost)
    rec = w.measure()
    assert n["base1"] == 2
    assert _by_name(rec) == {"tests/test_newmod.py::test_doubles": "not_run"}
    assert rec["files"]["tests/test_newmod.py"]["base_load_error"] is True
    assert rec["unmeasured"] == {"tests/test_old.py": "no report",
                                 "tests/test_run.py": "no report"}
    assert list(_memo_files(w)) == ["tests/test_newmod.py"]


def test_a_file_the_base_cannot_load_is_unmeasured_with_no_head_run(
        leerie, tmp_path, monkeypatch):
    """The head decides such a file; with none of its head runs finished
    nothing was decided, so it is not kept as no evidence."""
    w = World(leerie, tmp_path)
    w.the_run()
    _withhold(leerie, monkeypatch, tuple(
        f"-unloaded-final{i}" for i in range(1, 10)))
    rec = w.measure()
    assert list(rec["unmeasured"]) == ["tests/test_newmod.py"]
    assert sorted(rec["files"]) == sorted(_memo_files(w)) == [
        "tests/test_old.py", "tests/test_run.py"]
    assert _by_name(rec)["tests/test_run.py::test_adds_two_numbers"] \
        == "fails"


def test_an_entry_of_an_earlier_build_is_measured_again(
        leerie, tmp_path, monkeypatch):
    """A saved run holds files an earlier build memoised with no case
    status though no run reached them: they are not read as measured."""
    w = World(leerie, tmp_path)
    w.the_run(newmod=False)
    memo = w.st.data.setdefault("run_written_base_status", {}).setdefault(
        "memo", {})
    cmd = 'python3 -m pytest -q -p no:cacheprovider tests'
    with monkeypatch.context() as m:
        m.setattr(leerie, "_CASES_BASE_RULE", 4)
        for rel in ("tests/test_old.py", "tests/test_run.py"):
            blob = _git(w.staging, "rev-parse", f"HEAD:{rel}")
            memo[leerie._cases_base_file_key(w.base, rel, blob, {}, cmd)] = {
                "blob": blob, "cases": {}, "unchanged": []}
        # Those are the keys that build read.
        assert _by_name(w.measure()) == {}
    assert _by_name(w.measure())[
        "tests/test_run.py::test_adds_two_numbers"] == "fails"


def test_a_head_rerun_with_no_report_leaves_the_finished_ones_their_say(
        leerie, tmp_path, monkeypatch):
    """The pass over a file the base cannot load: its last head rerun ended
    with no report; the head rerun that finished passed the case, and every
    base rerun failed to load the file, so the case is evidence."""
    w = World(leerie, tmp_path)
    w.the_run()
    k = w.caps["confirm_pairs"]
    labels = _withhold(leerie, monkeypatch, f"-unloaded-final{2 * k}")
    rec = w.measure()
    assert f"t-unloaded-final{2 * k}" in labels
    new = rec["files"]["tests/test_newmod.py"]
    cid = "tests/test_newmod.py :: tests.test_newmod.test_doubles"
    assert new["base_load_error"] is True
    assert new["head"] == {cid: "passes"}
    assert leerie._case_evidence_view(new) == {cid: "new_on_head"}
