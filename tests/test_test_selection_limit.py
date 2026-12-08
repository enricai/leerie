"""A limit the task puts on which tests run binds leerie's own runs (DESIGN
§9 *A limit the task puts on which tests run binds leerie's own runs*, #826).

The task says "run only the specific added or touched test files; never a
broad multi-directory sweep". On origin/main that limit had no typed form,
so the forbidden suite's replacement ran every test referencing what the
change defined — 295 files across every test root, twice — while the item
was handed to a person as `external`.

The repository here has one module, `core.py`, every test imports: a change
to it couples the whole suite. These run the real `_process_constraints`,
`_measure_axes`, `_scoped_test_replacement`, `_record_command` and
`_test_selection_limit_check` over a real git repository; only the command
itself (`_measure_blt`) and the install are stubbed, to record what would
run.
"""
from __future__ import annotations

import asyncio
import json
import time
import types

import pytest

from tests.conftest import HAS_TREESITTER, measure_run_dir, measure_state_root
from tests.conftest import run_git_out as _git

pytestmark = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")

CMD = "python3 -m pytest tests -n 4 --timeout=600"
SCOPED = "python3 -m pytest {test_files} -q -n 4 --timeout=600"
SUITE = [{"command": CMD, "scope": "whole_suite", "test_roots": ["tests"],
          "evidence_quote": "never the whole suite"}]
QUOTE = ("run only the specific added or touched test files; never the "
         "whole suite or a broad multi-directory sweep")
TASK = f"Fix the area bug. {QUOTE}."
LIMIT = {"limit": "touched_only", "evidence_quote": QUOTE}

CORE = '''def area(w, h):
    return w * h


def perimeter(w, h):
    return 2 * (w + h)
'''

TESTS = {
    "tests/test_area.py": "from core import area\n\n"
                          "def test_area():\n    assert area(2, 3) == 6\n",
    "tests/test_area_more.py": "from core import area\n\n"
                               "def test_a():\n    assert area(1, 1) == 1\n",
    "tests/test_perimeter.py": "from core import perimeter\n\n"
                               "def test_p():\n"
                               "    assert perimeter(2, 3) == 10\n",
}
NEW = "tests/test_area_new.py"
NEW_TEXT = "from core import area\n\ndef test_n():\n    assert area(0, 5) == 0\n"
FIX = {"core.py": CORE.replace("return w * h", "return h * w")}


def _repo(tmp_path, change: dict[str, str]):
    root = tmp_path / "repo"
    files = {".leerie/config.toml": f'test = "{CMD}"\n'
                                    f'test_scoped = "{SCOPED}"\n',
             "core.py": CORE, **TESTS}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    for rel, text in change.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "change")
    return root, base


def _measure(leerie, tmp_path, monkeypatch, change: dict[str, str], *,
             entries=SUITE, limit=LIMIT, record=False):
    root, base = _repo(tmp_path, change)
    leerie._SOURCE_GRAPHS.clear()
    run_dir = measure_run_dir(root, beside=True)
    ran: list[str] = []

    async def fake_measure_blt(axis, cmd, tree, **kw):
        ran.append(cmd)
        # Where the real spawner writes its record: what the run declared
        # reaches it through the context, as from `_run_streaming`.
        leerie._record_command(cmd.split(), label=axis, facts={},
                               start=leerie.now(), t0=time.monotonic(),
                               outcome="exited", rc=0)
        return {"ran": True, "measured": True, "passed": True,
                "summary": "", "command": cmd}

    async def no_deps(*a, **k):
        return True

    monkeypatch.setattr(leerie, "_measure_blt", fake_measure_blt)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", no_deps)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN",
                        run_dir if record else None)
    pc = {"entries": entries}
    if limit is not None:
        pc["test_selection_limit"] = limit
    st = types.SimpleNamespace(
        data={"verbosity": "quiet",
              "conformance": {"_baseline": {"sha": base}},
              "process_constraints": pc},
        save=lambda: None, run_id="r1", repo_root=root, run_dir=run_dir,
        state_root=measure_state_root(root, beside=True))
    res = asyncio.run(leerie._measure_axes(
        str(root), {"tests": CMD}, st, dict(leerie.DEFAULT_CAPS),
        log_path=tmp_path / "l.log", verbosity="quiet", memo=False))
    return ran, res["tests"], st, root


def _files(cmd: str) -> set[str]:
    return {w for w in cmd.split() if w.startswith("tests/")}


# === typed and quote-checked (language→JSON) ===============================

def test_a_quoted_limit_is_kept_and_an_unquoted_one_dropped(leerie):
    res = {"process_constraints": {"forbidden_commands": [],
                                   "test_selection_limit": dict(LIMIT)}}
    pc = leerie._process_constraints(res, {}, sources=[TASK])
    assert pc["test_selection_limit"] == LIMIT
    bad = {"process_constraints": {"forbidden_commands": [],
                                   "test_selection_limit": {
                                       "limit": "touched_only",
                                       "evidence_quote": "only my tests"}}}
    pc = leerie._process_constraints(bad, {}, sources=[TASK])
    assert "test_selection_limit" not in pc
    assert leerie._test_selection_limit(
        {"process_constraints": pc}) is None
    assert pc["dropped"] == [{"limit": "touched_only",
                              "reason": "evidence_not_in_task",
                              "evidence_quote": "only my tests"}]


def test_an_extractor_draw_types_the_limit_the_classifier_missed(leerie):
    """Several draws, unioned: the first draw whose quote is in the task
    counts, whichever worker typed it."""
    res = {"process_constraints": {"forbidden_commands": []}}
    samples = [None, {"forbidden_commands": [],
                      "test_selection_limit": {"limit": "touched_only",
                                               "evidence_quote": "invented"}},
               {"forbidden_commands": [], "test_selection_limit": dict(LIMIT)}]
    union, _rec = leerie._forbidden_draw_union(res, samples)
    pc = leerie._process_constraints(union, {}, sources=[TASK])
    assert pc["test_selection_limit"] == LIMIT
    assert [d["evidence_quote"] for d in pc["dropped"]] == ["invented"]


def test_both_workers_schemas_carry_the_limit(leerie):
    cls = leerie.SCHEMAS["classifier"]
    assert cls["$defs"]["process_constraints"]["properties"][
        "test_selection_limit"]["properties"]["limit"]["enum"] == [
        "touched_only"]
    ext = leerie.SCHEMAS["forbidden_command_extractor"]
    assert ext["properties"]["test_selection_limit"]["properties"]["limit"][
        "enum"] == ["touched_only"]
    item = cls["properties"]["required_items"]["items"]["properties"]
    assert item["test_selection_limit"] == {"type": "boolean"}


# === the selection: only what the limit lets run ===========================

def test_under_the_limit_only_the_touched_test_files_run(
        leerie, tmp_path, monkeypatch):
    """`area` changed: name coupling selects every test naming it. The limit
    lets only the test file the run added run; the rest are listed."""
    ran, rec, st, _root = _measure(leerie, tmp_path, monkeypatch,
                                   {**FIX, NEW: NEW_TEXT})
    (cmd,) = ran
    assert cmd == f"python3 -m pytest {NEW} -q -n 4 --timeout=600"
    rep = rec["scoped_replacement"]
    assert rep["files"] == [NEW]
    assert rep["limit"] == "touched_only"
    # Every other test coupled to the change is counted and listed.
    assert rep["not_run"] == 3
    (entry,) = st.data["needs_human_verification"]
    assert entry["source"] == "regression_check"
    assert "ran only the 1 test file(s) the run added or touched" \
        in entry["detail"]
    assert entry["detail"].endswith(
        "Not run: tests/test_area.py, tests/test_area_more.py, "
        "tests/test_perimeter.py")


def test_the_limit_scopes_the_axis_when_no_command_is_forbidden(
        leerie, tmp_path, monkeypatch):
    """The limit binds the test axis by itself: with nothing forbidden,
    origin/main ran the whole command."""
    ran, rec, _st, _root = _measure(leerie, tmp_path, monkeypatch,
                                    {**FIX, NEW: NEW_TEXT}, entries=[])
    assert [_files(c) for c in ran] == [{NEW}]
    assert ran != [CMD]
    assert rec["scoped_replacement"]["forbidden"] is None


def test_without_the_limit_the_coupled_tests_still_run(
        leerie, tmp_path, monkeypatch):
    """The control: a forbidden suite alone keeps the name-coupled
    selection, which the limit narrows above."""
    ran, rec, _st, _root = _measure(leerie, tmp_path, monkeypatch,
                                    {**FIX, NEW: NEW_TEXT}, limit=None)
    (cmd,) = ran
    assert _files(cmd) == {"tests/test_area.py", "tests/test_area_more.py",
                           NEW}
    assert "limit" not in rec["scoped_replacement"]


def test_no_touched_test_file_runs_nothing_and_says_so(
        leerie, tmp_path, monkeypatch):
    ran, rec, st, _root = _measure(leerie, tmp_path, monkeypatch, FIX)
    assert ran == []
    assert rec["skip_kind"] == "forbidden_no_touched_tests"
    assert rec["measured"] is False
    (entry,) = st.data["needs_human_verification"]
    assert "the run added or touched no test file" in entry["detail"]
    assert leerie._axis_forbidden(rec) is True


# === leerie's own runs, held against the limit from its records ============

def test_the_records_declare_the_files_and_the_check_reads_them(
        leerie, tmp_path, monkeypatch):
    ran, _rec, st, root = _measure(leerie, tmp_path, monkeypatch,
                                   {**FIX, NEW: NEW_TEXT}, record=True)
    lines = [json.loads(x) for x in
             (st.run_dir / leerie.COMMANDS_RECORD_NAME).read_text()
             .splitlines()]
    assert [x["test_files"] for x in lines] == [[NEW]]
    check = asyncio.run(leerie._test_selection_limit_check(st, root))
    assert check == {"limit": "touched_only", "checked": 1,
                     "violations": []}
    leerie._set_test_selection_gap(st, check)
    assert all(e.get("source") != "test_selection_limit"
               for e in st.data.get("needs_human_verification") or [])

    # A run of the command whole, and one naming a file the run never
    # touched, are violations, reported with their commands.
    with leerie._command_tests(None):
        leerie._record_command(CMD.split(), label="t", facts={},
                               start=leerie.now(), t0=time.monotonic(),
                               outcome="exited", rc=0)
    with leerie._command_tests(["tests/test_perimeter.py", NEW]):
        leerie._record_command(["pytest", "tests/test_perimeter.py", NEW],
                               label="t", facts={}, start=leerie.now(),
                               t0=time.monotonic(), outcome="exited", rc=0)
    # A command declaring nothing (an install) is not a test run.
    leerie._record_command(["pip", "install"], label="i", facts={},
                           start=leerie.now(), t0=time.monotonic(),
                           outcome="exited", rc=0)
    check = asyncio.run(leerie._test_selection_limit_check(st, root))
    assert check["checked"] == 3
    assert check["violations"] == [
        {"argv": CMD, "whole": True},
        {"argv": f"pytest tests/test_perimeter.py {NEW}",
         "outside": ["tests/test_perimeter.py"]}]
    leerie._set_test_selection_gap(st, check)
    (entry,) = [e for e in st.data["needs_human_verification"]
                if e.get("source") == "test_selection_limit"]
    assert entry["detail"].startswith(
        f"Leerie's own test runs broke the task's limit (\"{QUOTE}\"): "
        "2 of 3 run(s) went outside it.")
    assert f"`{CMD}` ran the test command whole" in entry["detail"]
    assert leerie._needs_human_detail_groups()["test_selection_limit"] == \
        "Task constraints leerie's own runs broke"


def test_a_test_file_touched_then_reverted_is_within_the_limit(
        leerie, tmp_path, monkeypatch):
    """"Added or touched" is any commit of the run, not the final diff."""
    _ran, _rec, st, root = _measure(leerie, tmp_path, monkeypatch,
                                    {**FIX, NEW: NEW_TEXT}, record=True)
    (root / NEW).unlink()
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "revert")
    check = asyncio.run(leerie._test_selection_limit_check(st, root))
    assert check["violations"] == []


def test_without_a_limit_nothing_is_checked(leerie, tmp_path, monkeypatch):
    _ran, _rec, st, root = _measure(leerie, tmp_path, monkeypatch,
                                    {**FIX, NEW: NEW_TEXT}, limit=None,
                                    record=True)
    assert asyncio.run(leerie._test_selection_limit_check(st, root)) is None


def test_a_kept_limit_forbids_the_test_command_whole(leerie, tmp_path):
    """Only the touched files may run, so the suite may not: every layer
    refusing a forbidden suite (deny rules, hook, CI parity, measurements)
    reads this entry, with no forbidden command typed at all."""
    root, _base = _repo(tmp_path, FIX)
    res = {"process_constraints": {"forbidden_commands": [],
                                   "test_selection_limit": dict(LIMIT)}}
    pc = leerie._process_constraints(res, {}, sources=[TASK], repo_root=root)
    (entry,) = pc["entries"]
    assert entry == {"command": CMD, "scope": "whole_suite",
                     "evidence_quote": QUOTE, "test_roots": ["tests"],
                     "from_limit": True}
    assert leerie._forbidden_command_hit(CMD, pc["entries"]) == CMD
    assert leerie._forbidden_command_hit(
        "python3 -m pytest tests/test_area.py", pc["entries"]) is None
    # A task that also forbids the suite keeps its own entry, no twin.
    both = {"process_constraints": {
        "forbidden_commands": [{"command": CMD, "scope": "whole_suite",
                                "evidence_quote": "never the whole suite"}],
        "test_selection_limit": dict(LIMIT)}}
    pc = leerie._process_constraints(both, {}, sources=[TASK], repo_root=root)
    assert [(e["command"], e.get("from_limit")) for e in pc["entries"]] == [
        (CMD, None)]
    # Without a kept limit, nothing is forbidden.
    none = {"process_constraints": {"forbidden_commands": []}}
    assert leerie._process_constraints(none, {}, sources=[TASK],
                                       repo_root=root)["entries"] == []


def test_final_detection_hands_the_check_to_the_item_stating_the_limit(
        leerie, tmp_path, monkeypatch):
    _ran, _rec, st, root = _measure(leerie, tmp_path, monkeypatch,
                                    {**FIX, NEW: NEW_TEXT}, record=True)
    normalized = [{"item": "run only the touched tests",
                   "verifiability": "external", "test_selection_limit": True},
                  {"item": "area is commutative", "verifiability": "tree"}]
    rows = [{"item_index": 0, "verdict": "external", "by": []},
            {"item_index": 1, "verdict": "met", "by": []}]
    check = asyncio.run(leerie._settle_test_selection_limit(
        st, rows, normalized, root))
    assert rows[0]["command_records"] == check == {
        "limit": "touched_only", "checked": 1, "violations": []}
    assert rows[0]["verdict"] == "external"
    assert "command_records" not in rows[1]
    assert not any(e.get("source") == "test_selection_limit"
                   for e in st.data.get("needs_human_verification") or [])
    with leerie._command_tests(None):
        leerie._record_command(CMD.split(), label="t", facts={},
                               start=leerie.now(), t0=time.monotonic(),
                               outcome="exited", rc=0)
    check = asyncio.run(leerie._settle_test_selection_limit(
        st, rows, normalized, root))
    assert rows[0]["command_records"]["violations"] == [
        {"argv": CMD, "whole": True}]
    (entry,) = [e for e in st.data["needs_human_verification"]
                if e.get("source") == "test_selection_limit"]
    assert "1 of 2 run(s) went outside it" in entry["detail"]
