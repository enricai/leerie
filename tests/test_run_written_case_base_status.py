"""A run-written case counts as evidence only if it fails on the base (DESIGN
§8 *A run-written case counts as evidence only if it fails on the base*).

A test the run wrote that passes on the base code too proves nothing about the
change. So every case of a test file the run added or changed is run on the
base: the run's OWN version of the file, laid over the base's code in a commit
leerie makes in the run's repository, rerun under B* in the kept `cases-base`
tree installed from the run's stores, through the repository's own test
command. A case is `fails` (ran and failed in every base rerun), `passes`,
`not_run` (its file did not load there, or it was never collected) or `flaky`.
Only `fails` counts: as covering the change (`_measure_subtask_coverage`) and
as a verified test citation of the delivery judge (`_verify_delivery_cite`).
Nothing is gated and no test is deleted.

Every test here drives the real functions over a real git repository and a real
pytest, confined as a measurement is; nothing but `claude_p` is ever reached
past, and nothing is stubbed. The coverage consumer runs on the coverage
detector's stand-in vitest (`tests/test_coverage_redrive.py`), the one runner
that measurement reads, here given per-case results.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, worker_exit
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _st, _staging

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
        "tests/test_old.py::test_identity": "passes",
        "tests/test_old.py::test_adds_negative": "fails",
    }
    # The commit measured is the base's tree with the run's test files laid
    # over it — the base's code, the run's tests — in the run's repository.
    repo = w.st.run_dir / "repo"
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
    base_runs = [c for c in calls if c.endswith("-cases-base")]
    assert len(base_runs) == w.caps["confirm_pairs"]
    # One run of the tree's own files, never rerun.
    assert len(calls) - len(base_runs) == 1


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
    assert verify("tests/test_newmod.py",
                  "def test_doubles") == "test_not_run_on_base"
    assert verify("tests/test_old.py",
                  "def test_adds_negative") == "ok"
    assert verify("tests/test_old.py",
                  "def test_identity") == "test_passes_on_base"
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


# --- the coverage detector ----------------------------------------------------

# The coverage detector's stand-in vitest (`tests/test_coverage_redrive.py`),
# given cases: a test file's line `case <name> needs <token> covers
# <file>:<line>` is one case, passing when its tree's `src/a.ts` holds
# `<token>`; a passing case executes `<file>:<line>`. `-t` selects cases by
# full name, as vitest's does.
FAKE_VITEST = r'''#!/usr/bin/env python3
import json, os, pathlib, re, sys
args = sys.argv[1:]
if args and args[0] == "run":
    args = args[1:]
out = cov = pat = None
inc, tests, covon = [], [], False
it = iter(args)
for a in it:
    if a.startswith("--outputFile="):
        out = a.split("=", 1)[1]
    elif a.startswith("--coverage.reportsDirectory="):
        cov = a.split("=", 1)[1]
    elif a.startswith("--coverage.include="):
        inc.append(a.split("=", 1)[1])
    elif a == "--coverage.enabled=true":
        covon = True
    elif a == "-t":
        pat = next(it)
    elif not a.startswith("-"):
        tests.append(a)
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
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "src").mkdir()
    (repo / "src" / "a.ts").write_text(A_BASE)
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
    st.data = {"working_branch": "main"}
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
    """A real vitest's JSON report over `files`, read by leerie's own
    report reader: `{case id: status}`."""
    out = tree / ".leerie-report.json"
    argv = [str(tree / "node_modules" / ".bin" / "vitest"), "run",
            "--reporter=json", f"--outputFile={out}", *files]
    if pattern is not None:
        argv += ["-t", pattern]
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
