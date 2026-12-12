"""A base-form case whose subject the run deleted is a cause, not a
regression to restore (#1137; DESIGN §8 *A broken base-form case whose cause
is a change the run made is a question first*, `removed_module`).

A task that removes dead code deletes modules whose only users were their
own tests, and those tests with them. Run in its base form against the run's
tree, each such test fails to load (`<file> :: (file failed to load)`). A
load failure has no failing assertion line, so the task-contradiction judge
is never asked, and until this cause the case stayed in
`existing_behaviour.changed`: every conformer round was told to restore the
modules the task required removing. These tests drive the real
classification (real git, real `_base_form_classify`), the rulings and the
conformer brief, with only the intent resolver (a model call) left out.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git


BASE = {
    # JS: a component only its own test used.
    "src/widget.tsx": "export const Widget = () => null;\n",
    "src/widget.test.tsx": "import { Widget } from './widget';\n"
                           "it('renders', () => { Widget(); });\n",
    # Python: a package removed whole, and one that stays.
    "pkg/__init__.py": "",
    "pkg/kept.py": "VALUE = 1\n",
    "pkg/legacy/__init__.py": "from pkg.legacy.core import thing\n",
    "pkg/legacy/core.py": "thing = 1\n",
    "tests/test_legacy.py": "from pkg.legacy import thing\n\n"
                            "def test_thing():\n    assert thing == 1\n",
    "tests/test_kept.py": "from pkg.kept import VALUE\n\n"
                          "def test_value():\n    assert VALUE == 1\n",
    # A module the run renamed: moved, not removed.
    "src/old_name.ts": "export const o = 1;\n",
}
HEAD = {
    "src/widget.tsx": None, "src/widget.test.tsx": None,
    "pkg/legacy/__init__.py": None, "pkg/legacy/core.py": None,
    "tests/test_legacy.py": None,
    "pkg/kept.py": "VALUE = 2\n",
}

JS_CASE = "src/widget.test.tsx :: (file failed to load)"
PY_CASE = "tests/test_legacy.py :: (file failed to load)"
KEPT_CASE = "tests/test_kept.py :: tests.test_kept.test_value"
JS_MSG = ('Failed to resolve import "./widget" from "src/widget.test.tsx". '
          "Does the file exist?")
# pytest's collection failure as its junit report gives it: the module it
# could not import is named last, past the first 400 characters.
PY_MSG = ("ImportError while importing test module '/work/repo/tests/"
          "test_legacy.py'.\nHint: make sure your test modules/packages have "
          "valid Python names.\nTraceback:\n/usr/lib/python3.14/importlib/"
          "__init__.py:88: in import_module\n    return _bootstrap._gcd_import"
          "(name[level:], package, level)\n           "
          + "^" * 52 + "\n<frozen importlib._bootstrap>:1387: in _gcd_import"
          "\n    ???\n<frozen importlib._bootstrap>:1360: in _find_and_load"
          "\n    ???\n<frozen importlib._bootstrap>:1331: in "
          "_find_and_load_unlocked\n    ???\n<frozen importlib._bootstrap>:"
          "935: in _load_unlocked\n    ???\n"
          "tests/test_legacy.py:1: in <module>\n    from "
          "pkg.legacy import thing\nE   ModuleNotFoundError: No module named "
          "'pkg.legacy'")
KEPT_MSG = "assert 2 == 1"
QID_JS = "intent-base-form-removed-src-widget.tsx"
QID_PY = "intent-base-form-removed-pkg-legacy"


def _repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@x")
    _git(r, "config", "user.name", "t")
    for rel, text in BASE.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    for rel, text in HEAD.items():
        if text is None:
            (r / rel).unlink()
        else:
            (r / rel).write_text(text)
    _git(r, "mv", "src/old_name.ts", "src/new_name.ts")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "remove dead code")
    return r, base, _git(r, "rev-parse", "HEAD")


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    r, base, head = _repo(tmp_path)
    st = leerie.State(tmp_path / "state", "run-1137", repo_root=r)
    st.data = {"task": "Remove proven-dead and legacy code."}
    monkeypatch.setattr(leerie, "_run_repo", lambda _st: r)

    async def no_view(*_a, **_k):
        raise RuntimeError("no committed view in this test")
    # A removed module's case needs no case facts: no view is ever built for
    # it (a JS row's moved-literal pass catches this and classifies nothing).
    monkeypatch.setattr(leerie, "_measured_tree", no_view)

    async def tree_sha(_st, _tree):
        return "T"
    monkeypatch.setattr(leerie, "_view_tree_sha", tree_sha)
    asked: list[str] = []

    async def resolver(_st, qid, *_a, **_k):
        asked.append(qid)
        return _st.data["intent_questions"][qid]
    monkeypatch.setattr(leerie, "_settle_intent_question", resolver)
    rows = [{"id": JS_CASE, "file": "src/widget.test.tsx",
             "message": leerie._base_form_row_message(JS_CASE, JS_MSG),
             "line": None},
            {"id": PY_CASE, "file": "tests/test_legacy.py",
             "message": leerie._base_form_row_message(PY_CASE, PY_MSG),
             "line": 1},
            {"id": KEPT_CASE, "file": "tests/test_kept.py",
             "message": KEPT_MSG, "line": 4}]
    rec = {"base": base, "after": head, "tree_sha": "T", "changed": rows}
    leerie._repo_record(st.data)["existing_behaviour"] = rec
    return leerie, st, r, rec, asked


def _classify(world, answers: dict[str, str]):
    leerie, st, r, rec, asked = world
    asyncio.run(leerie._base_form_classify(st, {}, r, rec))
    asyncio.run(leerie._base_form_questions(st, {}, rec, {}, {}))
    st.data.setdefault("answers", {}).update(answers)
    leerie._apply_base_form_rulings(st, rec)
    notes = asyncio.run(leerie._redrive_base_form_notes(st, r))
    return rec, leerie._format_base_form_feedback(notes) if notes else ""


def test_a_load_failure_of_a_deleted_module_is_its_cause(world):
    leerie, st, *_ = world
    rec, _brief = _classify(world, {})
    assert rec["causes"] == {
        JS_CASE: [{"kind": "removed_module", "file": "src/widget.tsx"}],
        PY_CASE: [{"kind": "removed_module", "file": "pkg/legacy"}]}
    assert rec["run_form"] == {JS_CASE: "", PY_CASE: ""}
    qs = st.data["intent_questions"]
    assert sorted(qs) == [QID_PY, QID_JS]
    assert qs[QID_JS]["source"] == "base_form"
    assert qs[QID_JS]["question"] == (
        "The run deleted `src/widget.tsx`, which the repository had at the "
        "run's base. 1 existing test case(s) whose base form refers to it "
        f"fail to load on the run's tree (for example `{JS_CASE}`); they can "
        "pass only if `src/widget.tsx` exists again. Does the task ask for "
        "`src/widget.tsx` to be removed?")
    assert "`pkg/legacy` to be removed?" in qs[QID_PY]["question"]


def test_an_open_question_keeps_the_case_out_of_the_conformer_brief(world):
    """No round is told to restore what the task may require removing: the
    case is held open (asked before finalize), and the brief carries only
    the real regression."""
    rec, brief = _classify(world, {})
    assert rec["cause_open"] == {JS_CASE: [QID_JS], PY_CASE: [QID_PY]}
    assert [r["id"] for r in rec["changed"]] == [JS_CASE, PY_CASE, KEPT_CASE]
    assert KEPT_CASE in brief
    assert JS_CASE not in brief and PY_CASE not in brief
    assert "src/widget.test.tsx" not in brief
    assert "tests/test_legacy.py" not in brief


def test_a_removal_the_task_asks_for_is_task_required(world):
    rec, brief = _classify(world, {QID_JS: "yes", QID_PY: "yes"})
    assert [r["id"] for r in rec["changed"]] == [KEPT_CASE]
    assert [(t["id"], t["cause"], t["qids"]) for t in rec["task_required"]] \
        == [(JS_CASE, ["removed_module"], [QID_JS]),
            (PY_CASE, ["removed_module"], [QID_PY])]
    assert rec["cause_open"] == {} and rec["cause_unkept"] == {}
    assert KEPT_CASE in brief and JS_CASE not in brief


def test_a_removal_the_task_did_not_ask_for_is_restored(world):
    """`no`: the module should not have gone, so the case is a regression
    and its round restores it — the old rule exactly."""
    rec, brief = _classify(world, {QID_JS: "no", QID_PY: "yes"})
    assert [r["id"] for r in rec["changed"]] == [JS_CASE, KEPT_CASE]
    assert JS_CASE in brief and PY_CASE not in brief


def test_a_module_back_on_the_tree_measured_is_not_excused(world):
    """The run's form of such a case is checked at the commit measured: a
    module put back there is no longer the run's removal."""
    leerie, st, r, rec, _asked = world
    (r / "src" / "widget.tsx").write_text("export const Widget = 1;\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "restore")
    head = _git(r, "rev-parse", "HEAD")
    causes = [{"kind": "removed_module", "file": "src/widget.tsx"}]
    assert leerie._removed_module_run_form(r, head, causes) == (
        "the run's tree has `src/widget.tsx` again")
    assert leerie._removed_module_run_form(r, rec["after"], causes) == ""


def test_what_is_not_a_removed_module(world):
    leerie, _st, r, rec, _asked = world
    deleted = leerie._base_form_deleted_sources(r, rec["base"], rec["after"])
    # Renamed is moved, not removed; a deleted test file is no subject.
    assert deleted == ["pkg/legacy/__init__.py", "pkg/legacy/core.py",
                       "src/widget.tsx"]
    names = leerie._removed_module_names(r, rec["after"], deleted)
    # `__init__.py` is a basename the tree still has: it names nothing.
    assert names == {"pkg/legacy": "legacy", "pkg/legacy/core.py": "core",
                     "src/widget.tsx": "widget"}
    base_src = "import { Widget } from './widget';\n"
    # Not a load failure: a case that ran and failed is not this cause.
    assert leerie._removed_module_evidence(
        "src/widget.test.tsx :: renders", base_src, JS_MSG, names) == []
    # A load failure whose message names no removed path.
    assert leerie._removed_module_evidence(
        JS_CASE, base_src, "SyntaxError: Unexpected token", names) == []
    # Whole names only: `widget` inside `widgets` is not `widget`.
    assert leerie._removed_module_evidence(
        JS_CASE, "import { W } from './widgets';\n",
        'Failed to resolve import "./widgets"', names) == []
    # The test file the base did not have names nothing.
    assert leerie._removed_module_evidence(JS_CASE, None, JS_MSG,
                                           names) == []


def test_a_load_failure_keeps_the_end_of_its_message(leerie):
    kept = leerie._base_form_row_message(PY_CASE, PY_MSG)
    # The removed package's name is nowhere in the first 400 characters.
    assert "pkg.legacy" not in PY_MSG[:400]
    assert kept.endswith("No module named 'pkg.legacy'")
    assert kept.startswith("ImportError while importing test module")
    assert len(kept) == 200 + len("\n…\n") + 200
    # Any other case keeps its first 400 characters, as before.
    assert leerie._base_form_row_message(KEPT_CASE, PY_MSG) == PY_MSG[:400]
